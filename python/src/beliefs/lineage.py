"""Lineage snapshot values and independence certification.

Consumes a **supplied** snapshot only. The walk that *produces* a snapshot from
a store — resolving refs against `nodes`, following the boundary-minted basis
across a live corpus — is the store's and the write API's, and stays out of
this module. What lives here is the pure computation once a snapshot is in hand: the tagged basis,
the divergence test, and the certification procedure over it.

**Orientation and the basis.** `derived_from` is a *view* over a run's
`produces ∘ transforms`, not a stored edge, so what is durable is the
**lineage basis** stamped on the descendant: a producing-run ref and its
resolved ancestor, tagged `single(route)` when the boundary minted it, or
`conflict([route, ...])` — at least two, sorted — when two records at one
content address disagree. `Basis` enforces the tagging at construction: a
`single` holding more than one route, or a `conflict` holding fewer than two
distinct sorted routes, is refused (`MalformedSnapshot`) so that a conflict
that never occurred cannot be spelled (one representation per fact).

**Certification (condensed to the supplied-snapshot form).** For each side's roots: the inspected
set is `{root} ∪ closure`, walked through basis routes' resolved ancestors — start-excluding traversal
plus the explicit root, because deleting the root's own immediate parent must
still be seen. Then, in order: any `conflict` basis in the
inspected set decides `lineage-divergent` on the **tag alone**, before any
resolution or comparison (short-circuit); any unresolved basis
entry, absent input, or cycle decides `lineage-incomplete`; any
remaining `single` basis whose producer set holds a `transforms` divergence
from the route decides `lineage-divergent` (*only* against
`single` — a conflict has no one route to diverge from, already decided). Only
complete, undiverged, **disjoint** closures certify
`independent`; complete, undiverged, overlapping closures certify
`shared-source`; anything else is `not-certified` — never a synonym for
`shared-source`, which asserts *demonstrated* common ancestry.

**The projection.** `snapshot_projection` renders the snapshot
as content the identity contract can digest: roots, basis tuples with the tag
inside, producer sets, and derived divergence states. Every stored ref and its
resolution are recorded **separately** — `{"stored": ref, "resolved": [] |
[uid]}` — because that pair is what makes a deletion visible in the digest:
the stored ref is unchanged, the resolution flips to the empty list, and the
digest moves. Recording either half alone loses the deletion. The identity
contract refuses `None`, so the unresolved half is spelled as an empty list,
never a null.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from types import MappingProxyType
from typing import Literal, final

from beliefs.errors import BasisTagMismatch, MalformedSnapshot
from beliefs.sealed import sealed

__all__ = [
    "BASIS_TAGS",
    "CERTIFICATION_FINDINGS",
    "CERTIFICATION_STATES",
    "DIVERGENCE_STATES",
    "Absence",
    "Basis",
    "Certification",
    "LineageResolution",
    "LineageSnapshot",
    "PairWalk",
    "Producer",
    "Route",
    "absences",
    "certify",
    "divergence_state",
    "effective_routes",
    "effective_tag",
    "resolve_ancestor",
    "retire",
    "snapshot_projection",
    "walk_pair",
]

BASIS_TAGS = ("conflict", "single")
CERTIFICATION_FINDINGS = ("lineage-divergent", "lineage-incomplete", "no-roots")
CERTIFICATION_STATES = ("independent", "not-certified", "shared-source")
DIVERGENCE_STATES = ("divergent", "incomplete", "undiverged")


@sealed
@final
@dataclass(frozen=True)
class Absence:
    """One reference the world records in a covered corpus that has no carrier."""

    ref: str
    corpus_id: str


@sealed
@final
@dataclass(frozen=True)
class Route:
    """One basis route: a producing run and the ancestor it names, each as a
    stored ref plus its resolution — `None` when the referent is gone. The
    identity is what the stamped basis records for this route, or `None` when
    it records none — what a route-arm retraction names; a route without one
    is never retired."""

    dataset: str
    stored_run: str
    resolved_run: str | None
    stored_ancestor: str
    resolved_ancestor: str | None
    transforms: tuple[str, ...]
    identity: str | None = None


def _route_sort_key(route: Route) -> tuple[object, ...]:
    """A total order over routes for `conflict`'s sortedness check and the
    projection: `None` sorts after every string, at its own field, rather
    than being coerced into one — coercion could make two genuinely different
    routes compare equal."""
    return (
        route.dataset,
        route.stored_run,
        route.resolved_run is None,
        route.resolved_run or "",
        route.stored_ancestor,
        route.resolved_ancestor is None,
        route.resolved_ancestor or "",
        route.transforms,
        route.identity is None,
        route.identity or "",
    )


@sealed
@final
@dataclass(frozen=True)
class Basis:
    """`single` (exactly one route) or `conflict` (at least two, distinct,
    sorted) — anything else is refused at construction, so a conflict that
    never occurred cannot be spelled."""

    tag: str
    routes: tuple[Route, ...]

    def __post_init__(self) -> None:
        if not all(isinstance(r, Route) for r in self.routes):
            raise MalformedSnapshot("a basis holds Route values only")
        if self.tag == "single":
            if len(self.routes) != 1:
                raise MalformedSnapshot("a `single` basis holds exactly one route")
        elif self.tag == "conflict":
            if len(self.routes) < 2:
                raise MalformedSnapshot("a `conflict` basis holds at least two routes")
            if len({*self.routes}) != len(self.routes):
                raise MalformedSnapshot("a `conflict` basis holds distinct routes")
            if list(self.routes) != sorted(self.routes, key=_route_sort_key):
                raise MalformedSnapshot("a `conflict` basis holds its routes sorted")
        else:
            raise MalformedSnapshot(f"basis tag {self.tag!r} is outside the closed set {BASIS_TAGS}")


@sealed
@final
@dataclass(frozen=True)
class Producer:
    """One run holding a `produces` edge to a dataset — the input to the
    divergence test, and (with its resolution) a projected producer-set
    member."""

    stored_run: str
    resolved_run: str | None
    transforms: tuple[str, ...]
    absent: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if not isinstance(self.absent, tuple) or len(self.absent) > 1:
            raise MalformedSnapshot("a producer names at most one absent corpus")


@sealed
@final
@dataclass(frozen=True)
class LineageSnapshot:
    """The supplied snapshot: observed roots, one basis per dataset that has
    one, and the producer set per dataset. A root absent from `bases` is a
    root whose own basis names nothing — not an error, and not incompleteness
    on its own (the walk still inspects it)."""

    roots: tuple[str, ...]
    bases: Mapping[str, Basis]
    producers: Mapping[str, tuple[Producer, ...]]
    not_present: Mapping[str, str] = field(default_factory=dict)
    retired: Mapping[str, tuple[str, ...]] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not all(isinstance(b, Basis) for b in self.bases.values()):
            raise MalformedSnapshot("a snapshot's bases map holds Basis values only")
        if not all(
            isinstance(entries, tuple) and all(isinstance(p, Producer) for p in entries)
            for entries in self.producers.values()
        ):
            raise MalformedSnapshot("a snapshot's producers map holds tuples of Producer values only")
        for dataset, identities in self.retired.items():
            if (
                type(dataset) is not str
                or type(identities) is not tuple
                or not all(type(identity) is str and identity for identity in identities)
                or list(identities) != sorted(set(identities))
            ):
                raise MalformedSnapshot("a snapshot's retired map holds sorted, distinct route identities per dataset")
        object.__setattr__(self, "bases", MappingProxyType(dict(self.bases)))
        object.__setattr__(self, "producers", MappingProxyType(dict(self.producers)))
        object.__setattr__(self, "not_present", MappingProxyType(dict(self.not_present)))
        object.__setattr__(self, "retired", MappingProxyType(dict(self.retired)))


def retire(snapshot: LineageSnapshot, retired: Mapping[str, Iterable[str]]) -> LineageSnapshot:
    """Return the snapshot with canonical retirements for datasets carrying a basis."""
    kept = {
        dataset: tuple(sorted(set(identities))) for dataset, identities in retired.items() if dataset in snapshot.bases
    }
    return LineageSnapshot(
        roots=snapshot.roots,
        bases=snapshot.bases,
        producers=snapshot.producers,
        not_present=snapshot.not_present,
        retired=kept,
    )


def effective_routes(snapshot: LineageSnapshot, dataset: str) -> tuple[Route, ...]:
    """Return the basis routes that have not been retired."""
    retired = frozenset(snapshot.retired.get(dataset, ()))
    return tuple(route for route in snapshot.bases[dataset].routes if route.identity not in retired)


def effective_tag(snapshot: LineageSnapshot, dataset: str) -> Literal["single", "conflict", "retired"]:
    """Return the basis tag implied by its surviving routes."""
    count = len(effective_routes(snapshot, dataset))
    return "conflict" if count >= 2 else "single" if count == 1 else "retired"


@sealed
@final
@dataclass(frozen=True)
class Certification:
    state: str
    """`independent` | `shared-source` | `not-certified` — computed, never
    authored, and `not-certified` is never a synonym for `shared-source`."""

    findings: tuple[str, ...]
    absent: tuple[Absence, ...] = ()

    def __post_init__(self) -> None:
        if self.state not in CERTIFICATION_STATES:
            raise MalformedSnapshot(
                f"certification state {self.state!r} is outside the closed set {CERTIFICATION_STATES}"
            )
        if not all(f in CERTIFICATION_FINDINGS for f in self.findings):
            raise MalformedSnapshot(f"a finding is outside the closed set {CERTIFICATION_FINDINGS}")
        if not all(isinstance(a, Absence) for a in self.absent):
            raise MalformedSnapshot("a certification's absent tuple holds Absence values only")


def divergence_state(snapshot: LineageSnapshot, dataset: str) -> str:
    """`"divergent"` if any producer's `transforms` differ from the dataset's
    `single` basis route; `"incomplete"` if an input is absent; `"undiverged"`
    otherwise. A replay whose transforms equal the route's is not divergence.

    Defined **only** against an effectively single basis — one surviving route. An unresolved
    producer's `transforms` are still literal, stored data and participate in the comparison unless the producer is
    explicitly absent, when its empty transforms are unknown.

    Raises `BasisTagMismatch` for a `conflict` basis: the snapshot itself is
    well-formed, this is a call outside the domain the comparison is defined
    over, and it stays inside the package's error hierarchy rather than a
    bare `ValueError` — see that class's docstring.
    """
    snapshot.bases[dataset]  # preserve KeyError for an unknown dataset
    tag = effective_tag(snapshot, dataset)
    if tag != "single":
        raise BasisTagMismatch(
            f"divergence_state is defined only against an effectively single basis; {dataset!r} is {tag!r}"
        )
    route = effective_routes(snapshot, dataset)[0]
    producers = snapshot.producers.get(dataset, ())
    if (
        route.stored_run in snapshot.not_present
        or route.stored_ancestor in snapshot.not_present
        or any(producer.absent for producer in producers)
    ):
        return "incomplete"
    for producer in producers:
        if producer.transforms != route.transforms:
            return "divergent"
    return "undiverged"


def _closure(snapshot: LineageSnapshot, root: str) -> tuple[frozenset[str], tuple[str, ...]]:
    """Inspected set and findings for one root: `{root} ∪` transitive
    ancestors through basis routes. Start-excluding traversal plus the
    explicit root — a root whose own parent is gone must still be inspected
    (the walk always inspects the root).

    A `single` basis gives each dataset exactly one route, so one root's walk
    through `single` bases is a single chain: a dataset reached a second time
    within this walk can only mean the chain looped back on itself, which is
    a cycle. (A diamond would need two routes out of one dataset, which
    `single` cannot spell; two different roots meeting at one ancestor is the
    shared-source case, and that is caught by intersecting two *separate*
    closures, not by this one walk repeating a dataset.) So the plain
    "seen twice" check below is exact, and no path-coloring is needed.
    """
    findings: list[str] = []
    inspected: set[str] = set()
    stack = [root]
    while stack:
        dataset = stack.pop()
        if dataset in inspected:
            findings.append("lineage-incomplete")  # a cycle: see the docstring's argument
            continue
        inspected.add(dataset)
        if dataset in snapshot.not_present:
            findings.append("lineage-incomplete")
        basis = snapshot.bases.get(dataset)
        if basis is None:
            if any(producer.absent for producer in snapshot.producers.get(dataset, ())):
                findings.append("lineage-incomplete")
            continue  # a root whose basis names nothing
        tag = effective_tag(snapshot, dataset)
        if tag == "conflict":
            findings.append("lineage-divergent")
            continue  # decided on the tag alone, before resolution or comparison
        if tag == "retired":
            findings.append("lineage-incomplete")  # every route retired: no standing ancestry
            continue
        for r in effective_routes(snapshot, dataset):
            if r.resolved_run is None or r.resolved_ancestor is None:
                findings.append("lineage-incomplete")
                continue
            stack.append(r.resolved_ancestor)
        state = divergence_state(snapshot, dataset)
        if state == "divergent":
            findings.append("lineage-divergent")
        elif state == "incomplete":
            findings.append("lineage-incomplete")
    return frozenset(inspected), tuple(findings)


@sealed
@final
@dataclass(frozen=True)
class LineageResolution:
    """Where one root's basis chain ends. `terminal` is the unique inspected
    dataset carrying no basis when the walk is complete and undiverged, else
    `None`; `findings` are `_closure`'s, deduplicated order-stably; `unresolved`
    names the references whose absence made an `incomplete` walk incomplete —
    empty when the walk is divergent, or incomplete only through retirement
    or a cycle over references that all resolve."""

    terminal: str | None
    findings: tuple[str, ...]
    unresolved: tuple[str, ...] = ()


def resolve_ancestor(snapshot: LineageSnapshot, root: str) -> LineageResolution:
    """The terminal ancestor `root` inherits from, decided by the same walk
    `certify` uses, so standing and certification never disagree on what a
    complete, undiverged chain is."""
    inspected, raw_findings = _closure(snapshot, root)
    findings = tuple(dict.fromkeys(raw_findings))
    if not findings:
        (terminal,) = inspected - set(snapshot.bases)  # a complete single chain ends at exactly one
        return LineageResolution(terminal=terminal, findings=(), unresolved=())
    if "lineage-divergent" in findings:
        return LineageResolution(terminal=None, findings=findings, unresolved=())
    unresolved: set[str] = set()
    if root in snapshot.not_present:
        unresolved.add(root)
    for dataset in inspected:
        if dataset in snapshot.bases and effective_tag(snapshot, dataset) == "single":
            for r in effective_routes(snapshot, dataset):
                if r.resolved_run is None or r.stored_run in snapshot.not_present:
                    unresolved.add(r.stored_run)
                if r.resolved_ancestor is None or r.stored_ancestor in snapshot.not_present:
                    unresolved.add(r.stored_ancestor)
        for producer in snapshot.producers.get(dataset, ()):
            if producer.absent or producer.resolved_run is None:
                unresolved.add(producer.stored_run)
    return LineageResolution(terminal=None, findings=findings, unresolved=tuple(sorted(unresolved)))


def _walk_all(snapshot: LineageSnapshot, roots: tuple[str, ...]) -> tuple[frozenset[str], tuple[str, ...]]:
    """`_closure` unioned over a root tuple: the closure is the union of
    reached sets, and findings are concatenated in root order (deduplicated
    later, order-stable)."""
    closure: frozenset[str] = frozenset()
    findings: list[str] = []
    for root in roots:
        reached, root_findings = _closure(snapshot, root)
        closure |= reached
        findings.extend(root_findings)
    return closure, tuple(findings)


@sealed
@final
@dataclass(frozen=True)
class PairWalk:
    """One pair's certification and the two inspected sets it was decided
    over: each side's roots and the ancestors its walk reached through
    effective (unretired) routes, stopping where the walk stops — at a
    conflict tag, a missing link or a cycle."""

    certification: Certification
    inspected_a: frozenset[str]
    inspected_b: frozenset[str]


def walk_pair(snapshot: LineageSnapshot, roots_a: tuple[str, ...], roots_b: tuple[str, ...]) -> PairWalk:
    """The certification procedure over the supplied snapshot: walk each side's
    roots, and decide in order — conflict (tag alone), then
    incomplete/cycle, then single-basis divergence, folded together per
    dataset by `_closure`; findings are deduplicated order-stably. Only
    complete, undiverged, disjoint closures certify `independent`. The two
    inspected sets travel with the answer so a reader of further evidence
    about these datasets sees exactly what the ancestry test saw."""
    closure_a, findings_a = _walk_all(snapshot, roots_a)
    closure_b, findings_b = _walk_all(snapshot, roots_b)
    findings = tuple(dict.fromkeys(findings_a + findings_b))  # dedupe, keep first-seen order
    absent = _absent_references(snapshot, closure_a | closure_b, roots_a + roots_b)
    if not roots_a or not roots_b:
        findings += ("no-roots",)
    if findings:
        certification = Certification(state="not-certified", findings=findings, absent=absent)
    elif closure_a & closure_b:
        certification = Certification(state="shared-source", findings=(), absent=absent)
    else:
        certification = Certification(state="independent", findings=(), absent=absent)
    return PairWalk(certification=certification, inspected_a=closure_a, inspected_b=closure_b)


def certify(snapshot: LineageSnapshot, roots_a: tuple[str, ...], roots_b: tuple[str, ...]) -> Certification:
    """The ancestry test alone: `walk_pair`'s certification."""
    return walk_pair(snapshot, roots_a, roots_b).certification


def _absent_references(
    snapshot: LineageSnapshot, inspected: frozenset[str], roots: tuple[str, ...]
) -> tuple[Absence, ...]:
    """Collect absence from inspected datasets' references and absent roots."""
    named = {root: snapshot.not_present[root] for root in roots if root in snapshot.not_present}
    for dataset in inspected:
        basis = snapshot.bases.get(dataset)
        if basis is not None:
            if effective_tag(snapshot, dataset) != "single":
                continue  # the walk stopped on the tag and examined no route or producer
            for route in effective_routes(snapshot, dataset):
                for ref in (route.stored_run, route.stored_ancestor):
                    if ref in snapshot.not_present:
                        named[ref] = snapshot.not_present[ref]
        for producer in snapshot.producers.get(dataset, ()):
            if producer.absent:
                named[producer.stored_run] = producer.absent[0]
    return tuple(Absence(ref, corpus_id) for ref, corpus_id in sorted(named.items()))


def absences(snapshot: LineageSnapshot) -> tuple[Absence, ...]:
    """Return absences reached by the effective walk from the snapshot roots."""
    inspected, _findings = _walk_all(snapshot, snapshot.roots)
    return _absent_references(snapshot, inspected, snapshot.roots)


def _ref_projection(stored: str, resolved: str | None) -> dict[str, object]:
    """`{"stored": ref, "resolved": [] | [uid]}` — the identity encoder
    refuses `None`, and recording either half alone loses a deletion."""
    return {"stored": stored, "resolved": [] if resolved is None else [resolved]}


def _route_projection(route: Route) -> dict[str, object]:
    return {
        "dataset": route.dataset,
        "producing_run": _ref_projection(route.stored_run, route.resolved_run),
        "ancestor": _ref_projection(route.stored_ancestor, route.resolved_ancestor),
        "transforms": list(route.transforms),
        "identity": [] if route.identity is None else [route.identity],
    }


def _producer_projection(producer: Producer) -> dict[str, object]:
    return {
        "run": _ref_projection(producer.stored_run, producer.resolved_run),
        "transforms": list(producer.transforms),
        "absent": list(producer.absent),
    }


def snapshot_projection(snapshot: LineageSnapshot) -> dict[str, object]:
    """The snapshot components as identity-encodable content:
    sorted roots; every basis, tagged, with each route's stored ref and
    resolution recorded separately; every producer set, the same way, with
    transforms; and the derived divergence state per basis — `"divergent"` on
    the tag alone for a `conflict`, else `divergence_state`'s result.

    It also records the absent corpus per not-present reference."""
    bases = {
        dataset: {
            "tag": basis.tag,
            "routes": [_route_projection(r) for r in basis.routes],
            "retired": list(snapshot.retired.get(dataset, ())),
        }
        for dataset, basis in snapshot.bases.items()
    }
    producers = {dataset: [_producer_projection(p) for p in entries] for dataset, entries in snapshot.producers.items()}
    divergence = {}
    for dataset in snapshot.bases:
        tag = effective_tag(snapshot, dataset)
        divergence[dataset] = (
            "divergent"
            if tag == "conflict"
            else "incomplete"
            if tag == "retired"
            else divergence_state(snapshot, dataset)
        )
    return {
        "roots": sorted(snapshot.roots),
        "bases": bases,
        "producers": producers,
        "divergence": divergence,
        "not_present": [
            {"ref": ref, "corpus_id": corpus_id} for ref, corpus_id in sorted(snapshot.not_present.items())
        ],
    }
