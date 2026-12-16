"""Dataset-overlap evidence in the pair decision.

Two inputs decide whether two directional assessments of one key depend on
each other. The ancestry walk (`lineage.walk_pair`) gives the original
certification and the two inspected sets. Accepted overlap assertions
(`dataset_overlap`) give evidence about dataset pairs crossing those sets.
This module holds what joins them: the search for one key, the immutable
carrier a caller supplies (`OverlapInputs`), the Step 7a checks of that
carrier, and the fold that gives one decision per assessment pair.

**Evidence may only add edges.** The effective state is the first matching
row of this table, so the new edge set is exactly the old edges together
with the pairs that have an active positive assertion:

| Lineage result or evidence | Effective state | Edge |
|---|---|---|
| any lineage finding, including no roots | not-certified, every finding kept | yes |
| proven common ancestry | shared-source | yes |
| a group with a positive and no conflict | shared-source, citing the witness | yes |
| a conflicting group | not-certified, reporting the conflict | yes |
| only disjoint, unknown, withdrawn or no rows | independent | no |

A group is one endpoint pair at one unit; a conflict is an active positive
and an active `disjoint` in the same group; `unknown` abstains. Different
counts, methods and issuers stay separate declarations: nothing votes and
nothing takes precedence. Absence of an assertion is never disjointness.

**No transitive closure.** A row applies to an assessment pair only when one
of its endpoints is in each inspected set; overlap is never traversed. A–B and
B–C may concern different members of B and say nothing about A–C. Only dataset
addresses can match: a model key searches nothing, and a calibrated key
matches only through the dataset addresses its calibration's empirical roots
reach. A file digest is never a dataset address, whatever its hex.

Nothing here reads a corpus or imports the evaluator, the closure or the
retraction machinery: a caller passes retraction resolutions as data.
"""

from __future__ import annotations

import itertools
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType
from typing import final

from beliefs.dataset_overlap import DatasetOverlap, dataset_overlap_from_facet, is_dataset_address
from beliefs.errors import MalformedRecord
from beliefs.lineage import Certification, LineageSnapshot, PairWalk, walk_pair
from beliefs.sealed import sealed

__all__ = [
    "MALFORMED_OVERLAP_INPUT",
    "STANDINGS",
    "STATUSES",
    "AssessmentPair",
    "CheckedRow",
    "OverlapDecision",
    "OverlapInputs",
    "OverlapRow",
    "PairOverlap",
    "RowVerdict",
    "assessment_pairs",
    "check_overlap_inputs",
    "decide",
    "overlap_search",
]

MALFORMED_OVERLAP_INPUT = "malformed-overlap-input"
STANDINGS = ("calibrated-model", "empirical", "model")
STATUSES = ("active", "withdrawn")


def _freeze(value: object) -> object:
    """Freeze a supplied value without judging it: mappings become read-only
    and sequences tuples, all the way down; anything else is kept as given,
    so the Step 7a checks see exactly what the caller supplied."""
    if isinstance(value, Mapping):
        return MappingProxyType({key: _freeze(item) for key, item in value.items()})  # pyright: ignore[reportUnknownVariableType]
    if isinstance(value, list | tuple):
        return tuple(_freeze(item) for item in value)  # pyright: ignore[reportUnknownVariableType]
    return value


@sealed
@final
@dataclass(frozen=True)
class OverlapRow:
    """One selected assertion as supplied: its id, its facet, the corpus ids
    of its accepted copies and the ids of the accepted retractions naming it
    directly. Frozen on construction; checked only at Step 7a."""

    id: str
    facet: Mapping[str, object]
    accepted_holders: tuple[str, ...]
    retractions: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "facet", _freeze(self.facet))
        object.__setattr__(self, "accepted_holders", _freeze(self.accepted_holders))
        object.__setattr__(self, "retractions", _freeze(self.retractions))


@sealed
@final
@dataclass(frozen=True)
class OverlapInputs:
    """The overlap evidence of one key, supplied explicitly even when empty:
    every searched dataset pair (misses included), one row per selected
    assertion, and the holders of exactly the selected rows' endpoints.
    Frozen on construction; checked only at Step 7a, never trusted to carry
    a decision."""

    searched: tuple[tuple[str, str], ...]
    rows: tuple[OverlapRow, ...]
    endpoint_holders: Mapping[str, tuple[str, ...]]

    def __post_init__(self) -> None:
        object.__setattr__(self, "searched", _freeze(self.searched))
        object.__setattr__(self, "rows", _freeze(self.rows))
        object.__setattr__(self, "endpoint_holders", _freeze(self.endpoint_holders))


@sealed
@final
@dataclass(frozen=True)
class CheckedRow:
    """A row after Step 7a: the decoded assertion and its derived status."""

    assertion: DatasetOverlap
    accepted_holders: tuple[str, ...]
    retractions: tuple[str, ...]
    status: str

    def __post_init__(self) -> None:
        if self.status not in STATUSES:
            raise MalformedRecord(f"{MALFORMED_OVERLAP_INPUT}: status {self.status!r} is not one of {STATUSES}")

    @property
    def id(self) -> str:
        return self.assertion.id


@sealed
@final
@dataclass(frozen=True)
class AssessmentPair:
    """One unordered pair of distinct assessments, `a < b` by identity, and
    the ancestry walk over their standing roots."""

    a: str
    b: str
    walk: PairWalk

    def __post_init__(self) -> None:
        if not self.a < self.b:
            raise MalformedRecord(f"{MALFORMED_OVERLAP_INPUT}: assessment pair {self.a!r}, {self.b!r} is not ordered")


def assessment_pairs(snapshot: LineageSnapshot, roots: Mapping[str, tuple[str, ...]]) -> tuple[AssessmentPair, ...]:
    """Every unordered pair of the given assessments, ordered by identity,
    each walked over its two sides' standing roots."""
    ordered = sorted(roots)
    return tuple(
        AssessmentPair(a=a, b=b, walk=walk_pair(snapshot, roots[a], roots[b]))
        for a, b in itertools.combinations(ordered, 2)
    )


def _standing(standing: str) -> str:
    if standing not in STANDINGS:
        raise MalformedRecord(f"{MALFORMED_OVERLAP_INPUT}: standing {standing!r} is not one of {STANDINGS}")
    return standing


def _sides(pair: AssessmentPair, standing: str) -> tuple[frozenset[str], frozenset[str]]:
    """The dataset addresses each side's walk inspected; none for a model key."""
    if _standing(standing) == "model":
        return frozenset(), frozenset()
    return (
        frozenset(x for x in pair.walk.inspected_a if is_dataset_address(x)),
        frozenset(x for x in pair.walk.inspected_b if is_dataset_address(x)),
    )


def overlap_search(pairs: Sequence[AssessmentPair], *, standing: str) -> tuple[tuple[str, str], ...]:
    """The key's search: for each assessment pair the cross product of its
    two inspected dataset sets, unequal endpoints only, each pair in
    ascending order, as the sorted distinct union over every assessment pair."""
    found: set[tuple[str, str]] = set()
    for pair in pairs:
        side_a, side_b = _sides(pair, standing)
        for x in side_a:
            for y in side_b:
                if x != y:
                    found.add((x, y) if x < y else (y, x))
    return tuple(sorted(found))


def _bad(where: str, why: str) -> MalformedRecord:
    return MalformedRecord(f"{MALFORMED_OVERLAP_INPUT}: {where}: {why}")


def _ids(value: object, where: str, *, nonempty: bool) -> tuple[str, ...]:
    if type(value) is not tuple or not all(type(item) is str and item for item in value):  # pyright: ignore[reportUnknownVariableType]
        raise _bad(where, f"{value!r} is not a tuple of non-empty strings")
    if nonempty and not value:
        raise _bad(where, "is empty")
    if list(value) != sorted(set(value)):  # pyright: ignore[reportUnknownArgumentType]
        raise _bad(where, "is not sorted and distinct")
    return value  # pyright: ignore[reportUnknownVariableType]


def _check_search(supplied: object, searched: tuple[tuple[str, str], ...]) -> None:
    if supplied == searched:
        return
    if type(supplied) is not tuple or not all(
        type(pair) is tuple and len(pair) == 2 and all(type(x) is str for x in pair)  # pyright: ignore[reportUnknownVariableType, reportUnknownArgumentType]
        for pair in supplied  # pyright: ignore[reportUnknownVariableType]
    ):
        raise _bad("searched", f"{supplied!r} is not a tuple of dataset pairs")
    given = set(supplied)  # pyright: ignore[reportUnknownArgumentType]
    missing = sorted(set(searched) - given)
    if missing:
        raise _bad("searched", f"missing pair {missing[0]!r}")
    extra = sorted(given - set(searched))  # pyright: ignore[reportUnknownArgumentType]
    if extra:
        raise _bad("searched", f"pair {extra[0]!r} is outside the search")
    raise _bad("searched", "is not in ascending order without repeats")


def check_overlap_inputs(
    inputs: OverlapInputs, *, searched: tuple[tuple[str, str], ...], upheld: Mapping[str, bool]
) -> tuple[CheckedRow, ...]:
    """Step 7a's checks of supplied evidence against the search the actual
    vertices give, then each row's status.

    The supplied search must equal `searched` exactly. Rows are sorted by id
    without repeats; each facet decodes as a stored facet, recomputes its id
    and matches a searched pair; holders and direct retraction ids are sorted
    and distinct, holders non-empty; every direct retraction targets one row and has a resolution
    in `upheld`, and a row is withdrawn iff any of them is upheld. The holder
    map names exactly the selected rows' endpoints. A pure read can check
    only this consistency: it cannot see a witness or holder the caller left
    out, which is the corpus resolver's to enumerate.
    """
    if not isinstance(inputs, OverlapInputs):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise _bad("inputs", f"{inputs!r} is not an OverlapInputs")
    _check_search(inputs.searched, searched)
    pairs = frozenset(searched)
    if type(inputs.rows) is not tuple:
        raise _bad("rows", f"{inputs.rows!r} is not a tuple")
    checked: list[CheckedRow] = []
    targets: dict[str, str] = {}
    previous: str | None = None
    for row in inputs.rows:
        if not isinstance(row, OverlapRow):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise _bad("rows", f"{row!r} is not an OverlapRow")
        if type(row.id) is not str or not row.id:
            raise _bad("rows", f"{row.id!r} is not an assertion id")
        if previous is not None and not previous < row.id:
            raise _bad(row.id, "rows are not sorted by id without repeats")
        previous = row.id
        try:
            assertion = dataset_overlap_from_facet(row.facet)
        except MalformedRecord as caught:
            raise _bad(row.id, str(caught)) from caught
        if assertion.id != row.id:
            raise _bad(row.id, f"the facet's id is {assertion.id}")
        if (assertion.left, assertion.right) not in pairs:
            raise _bad(row.id, "matches no searched dataset pair")
        holders = _ids(row.accepted_holders, f"{row.id} accepted_holders", nonempty=True)
        retractions = _ids(row.retractions, f"{row.id} retractions", nonempty=False)
        for retraction in retractions:
            if retraction in targets:
                raise _bad(row.id, f"direct retraction {retraction} already targets {targets[retraction]}")
            targets[retraction] = row.id
            resolution = upheld.get(retraction)
            if type(resolution) is not bool:
                raise _bad(row.id, f"direct retraction {retraction} has no resolution")
        withdrawn = any(upheld[retraction] for retraction in retractions)
        checked.append(
            CheckedRow(
                assertion=assertion,
                accepted_holders=holders,
                retractions=retractions,
                status="withdrawn" if withdrawn else "active",
            )
        )
    holders_map = inputs.endpoint_holders
    if not isinstance(holders_map, Mapping):  # pyright: ignore[reportUnnecessaryIsInstance]
        raise _bad("endpoint_holders", f"{holders_map!r} is not a mapping")
    endpoints = {address for row in checked for address in (row.assertion.left, row.assertion.right)}
    named = set(holders_map)
    unheld = sorted(endpoints - named)
    if unheld:
        raise _bad(unheld[0], "a selected row's endpoint has no holders")
    extra = sorted(named - endpoints, key=repr)
    if extra:
        raise _bad(repr(extra[0]), "holders are given for an address that is no selected row's endpoint")
    for address in sorted(endpoints):
        _ids(holders_map[address], f"{address} endpoint_holders", nonempty=True)
    return tuple(checked)


@sealed
@final
@dataclass(frozen=True)
class RowVerdict:
    """A matched row in a pair's explanation; `conflict` flags exactly an
    active positive or `disjoint` row of a conflicting group."""

    row: CheckedRow
    conflict: bool


@sealed
@final
@dataclass(frozen=True)
class PairOverlap:
    """One assessment pair's decision: the original certification, the
    effective state, whether any group conflicts, the witnesses (active
    positives of groups without conflict) and every matched row in id
    order."""

    a: str
    b: str
    certification: Certification
    state: str
    conflict: bool
    witnesses: tuple[str, ...]
    rows: tuple[RowVerdict, ...]

    @property
    def edge(self) -> bool:
        return self.state != "independent"


@sealed
@final
@dataclass(frozen=True)
class OverlapDecision:
    """One edge per dependent pair, `(a, b)` with `a < b`, and the
    explanation: every pair with at least one matched row, in pair order."""

    edges: tuple[tuple[str, str], ...]
    pairs: tuple[PairOverlap, ...]


def _decide_pair(pair: AssessmentPair, rows: Sequence[CheckedRow], standing: str) -> PairOverlap:
    side_a, side_b = _sides(pair, standing)
    matched = sorted(
        (
            row
            for row in rows
            if (row.assertion.left in side_a and row.assertion.right in side_b)
            or (row.assertion.left in side_b and row.assertion.right in side_a)
        ),
        key=lambda row: row.id,
    )
    groups: dict[tuple[str, str, str], list[CheckedRow]] = {}
    for row in matched:
        if row.status == "active":
            assertion = row.assertion
            groups.setdefault((assertion.left, assertion.right, assertion.unit), []).append(row)
    conflicted: set[str] = set()
    witnesses: set[str] = set()
    for group in groups.values():
        positives = [row.id for row in group if row.assertion.positive]
        disjoint = [row.id for row in group if row.assertion.relation == "disjoint"]
        if positives and disjoint:
            conflicted.update(positives, disjoint)
        else:
            witnesses.update(positives)
    certification = pair.walk.certification
    if certification.findings:
        state = "not-certified"
    elif certification.state == "shared-source" or witnesses:
        state = "shared-source"
    elif conflicted:
        state = "not-certified"
    else:
        state = certification.state
    return PairOverlap(
        a=pair.a,
        b=pair.b,
        certification=certification,
        state=state,
        conflict=bool(conflicted),
        witnesses=tuple(sorted(witnesses)),
        rows=tuple(RowVerdict(row=row, conflict=row.id in conflicted) for row in matched),
    )


def decide(pairs: Sequence[AssessmentPair], rows: Sequence[CheckedRow], *, standing: str) -> OverlapDecision:
    """Fold the checked rows into every pair's decision, in pair order."""
    decisions = tuple(_decide_pair(pair, rows, standing) for pair in sorted(pairs, key=lambda p: (p.a, p.b)))
    return OverlapDecision(
        edges=tuple((d.a, d.b) for d in decisions if d.edge),
        pairs=tuple(d for d in decisions if d.rows),
    )
