from __future__ import annotations

import re
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import TYPE_CHECKING, Literal, final

from nodes.core.errors import ValidationError as NodesValidationError
from nodes.core.node import Node

from beliefs import stored
from beliefs.errors import MalformedRecord
from beliefs.identity import v1
from beliefs.sealed import sealed

if TYPE_CHECKING:
    # `beliefs.world` imports `beliefs.corpus`, which imports this module: the
    # views and `place` are imported inside the functions that use them.
    from beliefs.world.logmodel import ChainView, RegisteredEntryView, WellFormedView

__all__ = [
    "COORDINATION_KINDS",
    "INCLUSION_KIND",
    "INCLUSION_STATUSES",
    "ORDINARY_COORDINATION_KINDS",
    "PUBLICATION_KINDS",
    "VIEW_KINDS",
    "Anchor",
    "ChainBound",
    "CoordinationAddress",
    "CoordinationRefused",
    "CoordinationRevision",
    "MomentSeam",
    "PositionRefusalReason",
    "PositionRefused",
    "bounds",
    "coordination_facet_malformed",
    "coordination_revision",
    "inclusion_address",
    "inclusion_target",
    "inventory",
    "present_records",
    "publication_revision",
    "standing_at",
    "standing_tips",
    "stored_id_address",
]

VIEW_KINDS = ("project", "question", "hypothesis", "topic", "theme")
INCLUSION_KIND = "inclusion"
"""A project's explicit placement of one owner-free view (coordination v4 on)."""
INCLUSION_STATUSES = ("included", "withdrawn")
ORDINARY_COORDINATION_KINDS = (*VIEW_KINDS, "task", "decision", "note", INCLUSION_KIND)
PUBLICATION_KINDS = ("publication", "publication-binding")
"""Minted only by the publish doors."""
COORDINATION_KINDS = (*ORDINARY_COORDINATION_KINDS, *PUBLICATION_KINDS)
_ADDRESS = re.compile(r"coord:([0-9a-f]{32})(?:/([0-9a-f]{32}))?(?:@([0-9a-f]{32}))?")
_HEX = re.compile(r"[0-9a-f]{32}")
_ENTRY_DIGEST = re.compile(r"[0-9a-f]{64}")
_RFC3339 = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")


@sealed
@final
@dataclass(frozen=True)
class CoordinationAddress:
    """`coord:<root>[/<local>][@<revision>]`. The root is a project's identity, a shared
    view's identity (coordination v4 on), or the owning project of a scoped record; its kind
    is the stored history's, never the shape's."""

    root: str
    local: str | None = None
    revision: str | None = None

    def __post_init__(self) -> None:
        for name, value in (
            ("root", self.root),
            ("local", self.local),
            ("revision", self.revision),
        ):
            if value is not None and _HEX.fullmatch(value) is None:
                raise ValueError(f"coordination address {name} must be 32 lowercase hexadecimal characters")

    @classmethod
    def parse(cls, value: str) -> CoordinationAddress:
        match = _ADDRESS.fullmatch(value) if type(value) is str else None
        if match is None:
            raise ValueError(f"{value!r} is not a canonical coordination address")
        return cls(*match.groups())

    def unpinned(self) -> CoordinationAddress:
        return CoordinationAddress(self.root, self.local)

    def pinned(self, revision: str) -> CoordinationAddress:
        return CoordinationAddress(self.root, self.local, revision)

    def __str__(self) -> str:
        value = f"coord:{self.root}"
        if self.local is not None:
            value += f"/{self.local}"
        return value if self.revision is None else f"{value}@{self.revision}"


_INCLUSION_ADDRESS_DOMAIN = "science.inclusion-address.v1"


def _root_address(value: object, role: str) -> CoordinationAddress:
    if type(value) is not CoordinationAddress or value.local is not None or value.revision is not None:
        raise ValueError(f"an inclusion's {role} is a canonical unpinned root address, not {value!r}")
    return value


def _pair_local(project: CoordinationAddress, target: CoordinationAddress) -> str:
    return v1.digest(_INCLUSION_ADDRESS_DOMAIN, [str(project), str(target)])[:32]


def inclusion_address(project: CoordinationAddress, target: CoordinationAddress) -> CoordinationAddress:
    """The one address of `project`'s inclusion of `target`: `coord:P/L`, L the first 32 hex
    digits of `v1.digest("science.inclusion-address.v1", [str(P), str(V)])`. Domain, spelling and
    order are contract; no caller supplies its own local id."""
    project = _root_address(project, "project")
    target = _root_address(target, "target")
    return CoordinationAddress(project.root, _pair_local(project, target))


CoordinationRefusalReason = Literal["divergent-view", "predecessor-not-standing"]


@sealed
@final
@dataclass(frozen=True)
class CoordinationRefused:
    reason: CoordinationRefusalReason
    tips: tuple[str, ...]

    def __post_init__(self) -> None:
        if self.reason not in ("divergent-view", "predecessor-not-standing"):
            raise ValueError(f"unknown coordination refusal reason {self.reason!r}")
        if any(_HEX.fullmatch(tip) is None for tip in self.tips):
            raise ValueError("coordination refusal tips are 32 lowercase hexadecimal revision ids")
        object.__setattr__(self, "tips", tuple(sorted(set(self.tips))))


@sealed
@final
@dataclass(frozen=True)
class CoordinationRevision:
    node: Node
    address: CoordinationAddress
    predecessors: tuple[str, ...]


@sealed
@final
@dataclass(frozen=True)
class Anchor:
    """One mounted root's head at a publish intent."""

    corpus_id: str
    genesis: str
    head: str

    def __post_init__(self) -> None:
        # type first: `re.fullmatch` on a non-string raises TypeError, not MalformedRecord
        if type(self.corpus_id) is not str or _HEX.fullmatch(self.corpus_id) is None:
            raise MalformedRecord("anchor corpus_id must be 32 lowercase hexadecimal characters")
        for name in ("genesis", "head"):
            value = getattr(self, name)
            if type(value) is not str or _ENTRY_DIGEST.fullmatch(value) is None:
                raise MalformedRecord(f"anchor {name} must be a 64-lowercase-hex entry digest")


_OWNER_FIELDS = frozenset({"project", "local"})
_IDENTITY_FIELDS = frozenset({"project", "local", "view_id"})


def _hex(node: Node, facet: Mapping[str, object], field: str) -> str:
    value = facet.get(field)
    if not isinstance(value, str) or _HEX.fullmatch(value) is None:
        raise MalformedRecord(f"{node.id}: coordination {field} must be 32 lowercase hexadecimal characters")
    return value


def _stored_address(node: Node, facet: Mapping[str, object], shared_view_kinds: Collection[str]) -> CoordinationAddress:
    """The identity fields the holding pin admits for this kind, and only those:
    a project carries `project`; a kind the pin shares carries `view_id`; every other
    kind carries `project` and `local`."""
    present = _IDENTITY_FIELDS & set(facet)
    if node.kind == "project":
        expected = frozenset({"project"})
    elif node.kind in shared_view_kinds:
        expected = frozenset({"view_id"})
    else:
        expected = _OWNER_FIELDS
    if present != expected:
        raise MalformedRecord(
            f"{node.id}: under its holder's pin a {node.kind} carries the identity fields {sorted(expected)}, "
            f"not {sorted(present)}"
        )
    if node.kind == "project":
        return CoordinationAddress(_hex(node, facet, "project"))
    if node.kind in shared_view_kinds:
        return CoordinationAddress(_hex(node, facet, "view_id"))
    return CoordinationAddress(_hex(node, facet, "project"), _hex(node, facet, "local"))


def coordination_revision(node: Node, *, shared_view_kinds: Collection[str]) -> CoordinationRevision:
    """Decode a stored coordination revision under its holder's pin: `shared_view_kinds` is the
    holding root's compiled `coordination_shared_view_kinds` (empty before v4)."""
    if set(node.facets) != {stored.COORDINATION_FACET}:
        raise MalformedRecord(f"{node.id}: a coordination revision carries exactly the coordination facet")
    facet = node.facets[stored.COORDINATION_FACET]
    if not isinstance(facet, dict):
        raise MalformedRecord(f"{node.id}: the coordination facet must be a mapping")
    for field in ("author", "at"):
        if field not in facet:
            raise MalformedRecord(f"{node.id}: the coordination facet is missing {field!r}")
    address = _stored_address(node, facet, shared_view_kinds)
    if _HEX.fullmatch(node.uid) is None:
        raise MalformedRecord(f"{node.id}: revision uid must be 32 lowercase hexadecimal characters")
    prefix = _node_prefix(node.kind, address)
    if node.id != f"{prefix}{node.uid}":
        raise MalformedRecord(f"{node.id}: coordination node id does not match its address and revision")
    if not isinstance(facet["author"], str) or not facet["author"]:
        raise MalformedRecord(f"{node.id}: coordination author must be a non-empty string")
    at = facet["at"]
    if not isinstance(at, str) or _RFC3339.fullmatch(at) is None:
        raise MalformedRecord(f"{node.id}: coordination at must be an RFC3339 timestamp")
    try:
        datetime.fromisoformat(at)
    except ValueError as caught:
        raise MalformedRecord(f"{node.id}: coordination at must be a calendar timestamp") from caught

    predecessors: list[str] = []
    for relation in node.relations:
        if (
            relation.predicate != stored.SUPERSEDES
            or relation.source != node.id
            or relation.directed is not True
            or relation.weight is not None
            or relation.attrs
            or not relation.target.startswith(prefix)
            or _HEX.fullmatch(relation.target.removeprefix(prefix)) is None
        ):
            raise MalformedRecord(f"{node.id}: coordination revisions carry only directed supersedes edges")
        predecessors.append(relation.target)
    if len(predecessors) != len(set(predecessors)):
        raise MalformedRecord(f"{node.id}: coordination predecessors must be distinct")
    if node.kind == INCLUSION_KIND:
        _require_stored_pair(node, facet, address)
    return CoordinationRevision(node=node, address=address, predecessors=tuple(sorted(predecessors)))


def inclusion_target(revision: CoordinationRevision) -> CoordinationAddress:
    """The view a decoded inclusion names, read from its bytes; never looked up."""
    if revision.node.kind != INCLUSION_KIND:
        raise ValueError(f"{revision.node.id} is not an inclusion")
    return CoordinationAddress.parse(revision.node.facets[stored.COORDINATION_FACET]["target"])


def _require_stored_pair(node: Node, facet: Mapping[str, object], address: CoordinationAddress) -> None:
    """An inclusion's address derives from its owner and target; its target is a root
    address and its status one of the two. Read from the bytes, without the target."""
    try:
        target = _root_address(CoordinationAddress.parse(facet.get("target")), "target")  # type: ignore[arg-type]
    except ValueError as caught:
        raise MalformedRecord(f"{node.id}: an inclusion target must be a canonical unpinned root address") from caught
    if facet.get("status") not in INCLUSION_STATUSES:
        raise MalformedRecord(f"{node.id}: an inclusion status is one of {', '.join(INCLUSION_STATUSES)}")
    if address.local != _pair_local(CoordinationAddress(address.root), target):
        raise MalformedRecord(f"{node.id}: an inclusion's pair address does not derive from its project and target")


def publication_revision(node: Node) -> CoordinationRevision:
    """A publication marker or binding: project-scoped under every pin that declares it,
    since only the publish doors mint the publication kinds."""
    if node.kind not in PUBLICATION_KINDS:
        raise MalformedRecord(f"{node.id}: a {node.kind} is not a publication record")
    return coordination_revision(node, shared_view_kinds=())


def _node_prefix(kind: str, address: CoordinationAddress) -> str:
    """`<kind>:<root>.` or `<kind>:<root>.<local>.`: the stored id less its revision."""
    return f"{kind}:{address.root}." if address.local is None else f"{kind}:{address.root}.{address.local}."


_STORED_ID = re.compile(r"[a-z][a-z0-9-]*:([0-9a-f]{32})(?:\.([0-9a-f]{32}))?\.[0-9a-f]{32}")


def stored_id_address(record_id: str) -> CoordinationAddress | None:
    """The address a stored coordination id (`<kind>:<root>[.<local>].<revision>`) names, read
    from the id alone: how a record whose facet cannot be decoded is still attributed to the
    history it damages."""
    match = _STORED_ID.fullmatch(record_id) if type(record_id) is str else None
    return None if match is None else CoordinationAddress(match.group(1), match.group(2))


def coordination_facet_malformed(node: Node, *, shared_view_kinds: Collection[str]) -> bool:
    try:
        coordination_revision(node, shared_view_kinds=shared_view_kinds)
    except MalformedRecord:
        return True
    return False


def standing_tips(revisions: Sequence[CoordinationRevision]) -> tuple[CoordinationRevision, ...]:
    by_id = {revision.node.id: revision for revision in revisions}
    superseded = {
        predecessor for revision in revisions for predecessor in revision.predecessors if predecessor in by_id
    }
    return tuple(
        sorted(
            (revision for revision in revisions if revision.node.id not in superseded),
            key=lambda revision: revision.node.uid,
        )
    )


# --- the intent-position judgment ---------------------------------------------

PositionRefusalReason = Literal[
    "mounts-changed",
    "anchor-unplaced",
    "chain-absent",
    "chain-malformed",
    "revision-missing",
    "revision-mismatch",
    "revision-malformed",
    "history-violated",
    "unregistered-revision",
    "report-unqualified",
]


@sealed
@final
@dataclass(frozen=True)
class PositionRefused:
    """The judgment cannot read the position: evidence refused, as a value."""

    reason: PositionRefusalReason
    detail: str


@sealed
@final
@dataclass(frozen=True)
class MomentSeam:
    """The engine's part of the judgment, as callables built in `root.py`
    (`moment_seam()`): this module compares `FileState`s and holds `ABSENT`
    only through them, and imports nothing of the engine."""

    inspect_written: Callable[[Path], ChainView]  # registered: the root this process locks and writes
    inspect_other: Callable[[Path], ChainView]  # detached: read-only, no recovery, for roots it does not lock
    absent_state: object
    is_file: Callable[[object], bool]
    file_matches: Callable[[object, bytes], bool]


@sealed
@final
@dataclass(frozen=True)
class ChainBound:
    """One mounted root read at its bound: `view.entries[: head + 1]` is what the position sees."""

    root: Path
    corpus_id: str
    view: WellFormedView
    head: int
    written: bool  # which inspector re-reads it


def bounds(
    mounts: Mapping[Path, str], *, written: Path, position: str, anchors: Sequence[Anchor], seam: MomentSeam
) -> tuple[ChainBound, ...] | PositionRefused:
    """Each mounted root's bound: the written root's is the entry
    `position`; every other root's is its anchor's placement."""
    from beliefs.world.events import place
    from beliefs.world.logmodel import AbsentView, MalformedView, WellFormedView

    written = Path(written).resolve()
    by_corpus = {anchor.corpus_id: anchor for anchor in anchors}
    if (
        written not in mounts
        or len(mounts) != len(anchors) + 1
        or set(mounts.values()) != {mounts[written], *by_corpus}
        or mounts[written] in by_corpus
    ):
        return PositionRefused("mounts-changed", "the mounted corpora are not the written root plus the anchored ones")
    found: list[ChainBound] = []
    for root, corpus_id in mounts.items():
        view = (seam.inspect_written if root == written else seam.inspect_other)(root)
        if type(view) is AbsentView:
            return PositionRefused("chain-absent", str(root))
        if type(view) is MalformedView:
            return PositionRefused("chain-malformed", f"{root}: {view.defect.kind}")
        if type(view) is not WellFormedView:  # the union is closed; an inspector answering anything else is a defect
            raise TypeError(f"{root}: the inspector answered {type(view).__name__}, not a chain view")
        if root == written:
            heads = [index for index, entry in enumerate(view.entries) if entry.digest == position]
            if len(heads) != 1:
                return PositionRefused("anchor-unplaced", f"{root}: the position {position} is no entry of the chain")
            found.append(ChainBound(root, corpus_id, view, heads[0], True))
            continue
        anchor = by_corpus[corpus_id]
        placement = place(view, genesis_digest=anchor.genesis, head_digest=anchor.head)
        if placement is None:
            return PositionRefused("anchor-unplaced", f"{root}: the anchor does not place in the live chain")
        found.append(ChainBound(root, corpus_id, view, placement.head, False))
    return tuple(found)


def _committed_in_order(view: WellFormedView, head: int) -> list[RegisteredEntryView]:
    """Committed registrations whose settlement is at or before `head`, in settlement order."""
    from beliefs.world.logmodel import RegisteredEntryView, SettledEntryView

    registrations = {entry.digest: entry for entry in view.entries if type(entry) is RegisteredEntryView}
    ordered: list[RegisteredEntryView] = []
    for entry in view.entries[: head + 1]:
        if type(entry) is SettledEntryView and entry.committed and entry.registration in registrations:
            ordered.append(registrations[entry.registration])
    return ordered


def _creates(registration: RegisteredEntryView, path: str, seam: MomentSeam) -> bool:
    """An actual creation: the registration's own `initial` holds the path ABSENT
    and its `final` a file. The replay's prior state is not evidence of the
    registration's pre-state; the registration's `initial` is."""
    initial = dict(registration.initial)
    final = dict(registration.final)
    return initial.get(path, seam.absent_state) == seam.absent_state and seam.is_file(final[path])


def inventory(bound: ChainBound, prefix: str, seam: MomentSeam) -> dict[str, object] | PositionRefused:
    """Replay the committed registrations up to the bound over paths under `prefix`.

    Only an ABSENT → file transition (on the registration's own `initial`) enters
    the inventory. Any other committed transition of an address path — a file
    rewritten, removed, or a file that was already present when its first
    committed registration touched it — is `history-violated`: the registration
    itself records an act on an immutable record that no door performs, whether
    or not the record's creation was ever registered."""
    state: dict[str, object] = {}
    for registration in _committed_in_order(bound.view, bound.head):
        initial = dict(registration.initial)
        for path, post in registration.final:
            if not path.startswith(prefix):
                continue
            pre = initial.get(path, seam.absent_state)
            prior = state.get(path, seam.absent_state)
            if pre == seam.absent_state and post == seam.absent_state and prior == seam.absent_state:
                continue
            if prior != seam.absent_state or not _creates(registration, path, seam):
                return PositionRefused("history-violated", f"{bound.root}: {path} was not created by this registration")
            state[path] = post
    return state


def _created_anywhere(view: WellFormedView, seam: MomentSeam) -> frozenset[str]:
    """Every path some registration, settled or not, *creates* (ABSENT → file on
    its own `initial`). A registration that rewrites a present file creates nothing,
    so an unaccounted file whose only registrations rewrite it is unregistered."""
    from beliefs.world.logmodel import RegisteredEntryView

    return frozenset(
        path
        for entry in view.entries
        if type(entry) is RegisteredEntryView
        for path, _post in entry.final
        if _creates(entry, path, seam)
    )


def present_records(
    bound: ChainBound, prefix: str, seam: MomentSeam
) -> tuple[tuple[str, bytes], ...] | PositionRefused:
    """Every inventoried path's bytes, read and matched; every unaccounted file
    classified by a re-read of the chain: a file some registration in
    the re-read creates — pending, rolled back, or committed after the bound —
    is not present and not a refusal; any other is `unregistered-revision`."""
    from beliefs.world.logmodel import AbsentView, MalformedView, WellFormedView

    expected = inventory(bound, prefix, seam)
    if type(expected) is PositionRefused:
        return expected
    found: list[tuple[str, bytes]] = []
    for path in sorted(expected):
        file = bound.root / path
        if not file.is_file():
            return PositionRefused("revision-missing", f"{bound.root}: {path}")
        data = file.read_bytes()
        if not seam.file_matches(expected[path], data):
            return PositionRefused("revision-mismatch", f"{bound.root}: {path}")
        found.append((path, data))
    directory, _, stem = prefix.rpartition("/")
    listed = (
        sorted(
            f"{directory}/{candidate.name}"
            for candidate in (bound.root / directory).glob(f"{stem}*")
            if candidate.is_file()
        )
        if (bound.root / directory).is_dir()
        else []
    )
    unaccounted = [path for path in listed if path not in expected]
    if unaccounted:
        reread = (seam.inspect_written if bound.written else seam.inspect_other)(bound.root)
        if type(reread) is AbsentView:
            return PositionRefused("chain-absent", f"{bound.root}: the re-read found no chain")
        if type(reread) is MalformedView:
            return PositionRefused("chain-malformed", f"{bound.root}: the re-read is {reread.defect.kind}")
        if type(reread) is not WellFormedView:  # the union is closed; an inspector answering anything else is a defect
            raise TypeError(f"{bound.root}: the inspector answered {type(reread).__name__}, not a chain view")
        created = _created_anywhere(reread, seam)
        for path in unaccounted:
            if path not in created:
                return PositionRefused("unregistered-revision", f"{bound.root}: {path}")
    return tuple(found)


def standing_at(
    mounts: Mapping[Path, str],
    address: CoordinationAddress,
    kind: str,
    *,
    written: Path,
    position: str,
    anchors: Sequence[Anchor],
    seam: MomentSeam,
    shared_view_kinds: Mapping[Path, Collection[str]] | None = None,
) -> tuple[CoordinationRevision, ...] | PositionRefused:
    """The standing tips of `address` at the intent's position: the
    family's one tip rule over the chain's inventory at each root's bound.

    Each root's records decode under its own pin, given as `shared_view_kinds`
    (root → that pin's compiled shared kinds). A publication kind is project-scoped
    under every pin, so its reads may omit the map."""
    from nodes.core.frontmatter import node_from_bytes

    from beliefs.publication import publication_content_malformed

    if kind not in COORDINATION_KINDS:
        raise ValueError(f"{kind!r} is not a coordination kind")
    if shared_view_kinds is None and kind not in PUBLICATION_KINDS:
        raise ValueError(f"reading {kind!r} at an intent position needs each root's shared view kinds")
    address = address.unpinned()
    found = bounds(mounts, written=written, position=position, anchors=anchors, seam=seam)
    if type(found) is PositionRefused:
        return found
    # `nodes`' `path_for_node_id` over the coordination id form
    prefix = _node_prefix(kind, address).replace(":", "/", 1)
    by_uid: dict[str, CoordinationRevision] = {}
    for bound in found:
        records = present_records(bound, prefix, seam)
        if type(records) is PositionRefused:
            return records
        for path, data in records:
            try:
                node = node_from_bytes(data)
                revision = (
                    publication_revision(node)
                    if shared_view_kinds is None
                    else coordination_revision(node, shared_view_kinds=shared_view_kinds[bound.root])
                )
            except (NodesValidationError, MalformedRecord):
                return PositionRefused("revision-malformed", f"{bound.root}: {path}")
            if (
                node.kind != kind
                or revision.address != address
                or (kind in PUBLICATION_KINDS and publication_content_malformed(node))
            ):
                return PositionRefused("revision-malformed", f"{bound.root}: {path}")
            prior = by_uid.get(node.uid)
            if prior is not None and prior.node != node:
                return PositionRefused("revision-mismatch", f"{node.uid}: unequal copies across mounts")
            by_uid[node.uid] = revision
    return standing_tips(tuple(by_uid.values()))
