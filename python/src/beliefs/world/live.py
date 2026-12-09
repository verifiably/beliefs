"""Live view-query evaluation for attention reads.

`evaluate_live_query` denotes a `ViewQuery` over every corpus the world admits
with no terminal status, each captured inside its own operation-lock hold, and
returns a `LiveSelection` stamped with the states it captured. It reads no
epoch, builds none and writes nothing. The denotation is `selection._denoted`,
the one `evaluate_query` runs, so the two paths differ only in what they
capture and how they stamp it.

`capture_coordination` is the bound read placement needs: one serial pass over
the session's mounted roots (M) and the world's present admitted carriers (L),
each physical root once. M supplies coordination history under each root's own
pin, through the resolver's reducer; only L supplies the world records the
captured tips' queries are evaluated over, from the detached bytes.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator, Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import final

from nodes.core.errors import RefError
from nodes.core.node import Node
from nodes.core.structural_index import ResolvedEdge

from beliefs import stored
from beliefs.consulted import CorpusPins
from beliefs.coordination import COORDINATION_KINDS, CoordinationAddress, CoordinationRevision, standing_tips
from beliefs.corpus import (
    CoordinationHistory,
    ReadView,
    _operation_lock_for,
    _require_distinct_corpus_ids,
    coordination_history,
    validated_node,
)
from beliefs.errors import (
    CaptureDrift,
    ContractMismatch,
    CorpusStateMalformed,
    MalformedRecord,
    ManifestMalformed,
    ResolutionRefused,
    SelectionRefused,
    SemanticHashMissing,
    SemanticHashStale,
    ValidationRefused,
)
from beliefs.identity import v1
from beliefs.profile import ProfileSpec
from beliefs.sealed import sealed
from beliefs.view_query import ViewQuery, _parse_coordination_query
from beliefs.world import derive, registry
from beliefs.world.selection import Unresolved, _denoted
from beliefs.world.view import LocatedState

__all__ = [
    "LIVE_SELECTION_VERSION",
    "CaptureStamp",
    "CoordinationCapture",
    "CoordinationStamp",
    "LiveSelection",
    "TipRefused",
    "TipSelection",
    "capture_coordination",
    "evaluate_live_query",
]

LIVE_SELECTION_VERSION = "science.live-selection.v1"


@sealed
@final
@dataclass(frozen=True)
class CaptureStamp:
    """What a live answer is bound to: one world and the per-corpus states its
    capture read. There is no packaging identity and there will
    not be one: a live selection names bytes it read, never a publication."""

    world_id: str
    coverage: tuple[tuple[str, str], ...]

    def __post_init__(self) -> None:
        registry._require_lower_hex(self.world_id, 32, "world_id")
        if type(self.coverage) is not tuple or any(type(pair) is not tuple or len(pair) != 2 for pair in self.coverage):
            raise TypeError("coverage must be an exact tuple of (corpus_id, corpus_state) pairs")
        for _, state in self.coverage:
            registry._require_lower_hex(state, 64, "corpus_state")
        ids = [corpus_id for corpus_id, _ in self.coverage]
        if ids != sorted(set(ids)):
            raise ValueError("coverage names each corpus once, in sorted order")


@sealed
@final
@dataclass(frozen=True)
class LiveSelection:
    """What a query denotes over one live capture. It is not a
    `Selection`, so nothing typed for an epoch-bound answer accepts it."""

    stamp: CaptureStamp
    query: ViewQuery
    selected: tuple[str, ...]
    contributing: tuple[str, ...]
    absent: tuple[str, ...]
    unresolved: tuple[Unresolved, ...]

    @property
    def complete(self) -> bool:
        return not self.absent and all(step.state != "not-present" for step in self.unresolved)

    def projection(self) -> dict[str, object]:
        return {
            "version": LIVE_SELECTION_VERSION,
            "capture": {
                "world": self.stamp.world_id,
                "coverage": [[corpus_id, state] for corpus_id, state in self.stamp.coverage],
            },
            "query": self.query.projection(),
            "selected": list(self.selected),
            "contributing": list(self.contributing),
            "absent": list(self.absent),
            "unresolved": [step.projection() for step in self.unresolved],
        }

    def identity(self) -> str:
        return v1.digest(LIVE_SELECTION_VERSION, self.projection())


@final
class _LiveCapture:
    """The capture `_denoted` reads on the live path: publish's
    address map over the captured world records, those records by corpus and
    uid, and the inbound edges between them. It records no absent corpus's
    addresses, so it never answers `not-present`."""

    def __init__(
        self,
        recorded: Mapping[str, derive.AddressEntry],
        held: Mapping[str, Mapping[str, Node]],
        inbound: Mapping[str, tuple[ResolvedEdge, ...]],
    ) -> None:
        self._recorded = recorded
        self._held = held
        self._inbound = inbound

    def _located_state(self, ref: str) -> LocatedState:
        return "resolved" if ref in self._recorded else "unknown"

    def corpus_of(self, ref: str) -> str | None:
        entry = self._recorded.get(ref)
        return None if entry is None else entry.holders[0]

    def holders_of(self, ref: str) -> tuple[str, ...]:
        entry = self._recorded.get(ref)
        return () if entry is None else entry.holders

    def captured(self) -> tuple[str, ...]:
        return tuple(sorted(self._held))

    def resolve(self, ref: str) -> str | None:
        entry = self._recorded.get(ref)
        return None if entry is None else self._held[entry.holders[0]][entry.uid].id

    def get(self, ref: str) -> Node:
        entry = self._recorded.get(ref)
        if entry is None:
            raise RefError(f"no node resolves ref {ref!r}")
        return validated_node(self._held[entry.holders[0]][entry.uid]).model_copy(deep=True)

    def inbound(self, ref: str) -> list[ResolvedEdge]:
        entry = self._recorded.get(ref)
        if entry is None:
            return []
        return [
            ResolvedEdge(relation=deepcopy(edge.relation), source_uid=edge.source_uid, target_uid=edge.target_uid)
            for edge in self._inbound.get(entry.uid, ())
        ]

    def live_id(self, uid: str) -> str:
        for records in self._held.values():
            if (node := records.get(uid)) is not None:
                return node.id
        raise KeyError(uid)

    def _mapped_records(self) -> Iterator[tuple[str, Node]]:
        for corpus_id in sorted(self._held):
            for uid in sorted(self._held[corpus_id]):
                yield corpus_id, self._held[corpus_id][uid]

    def _mapped_holders(self) -> Iterator[tuple[tuple[str, ...], Node]]:
        seen: set[str] = set()
        for corpus_id in sorted(self._held):
            for uid in sorted(self._held[corpus_id]):
                if uid in seen:
                    continue
                seen.add(uid)
                node = self._held[corpus_id][uid]
                entry = self._recorded.get(node.id)
                yield (entry.holders if entry is not None else (corpus_id,)), node


def evaluate_live_query(world: registry.World, query: ViewQuery) -> LiveSelection:
    """Denote `query` over every admitted corpus's current state, or refuse."""
    if type(world) is not registry.World:
        raise TypeError(f"evaluate_live_query takes a registry.World, not {type(world).__name__}")
    if not isinstance(query, ViewQuery):
        raise TypeError(f"evaluate_live_query takes a parsed ViewQuery, not {type(query).__name__}")
    carriers, absent = _coverage(world)
    captured, states, damaged = _capture(carriers)
    if damaged:
        raise SelectionRefused("corpus-damaged", refs=damaged)
    recorded = _address_map(captured, states)
    _require_unmapped_uids_unique(captured)
    held = {
        corpus_id: {node.uid: node for node in records if node.kind in stored.WORLD_KINDS}
        for corpus_id, records in captured.items()
    }
    denoted = _denoted(_LiveCapture(recorded, held, _inbound(recorded, held)), query)
    return LiveSelection(
        stamp=CaptureStamp(world.config.world_id, tuple(sorted(states.items()))),
        query=query,
        selected=denoted.selected,
        contributing=denoted.contributing,
        absent=absent,
        unresolved=denoted.unresolved,
    )


def _coverage(world: registry.World, *, name_duplicate_paths: bool = False) -> tuple[dict[str, Path], tuple[str, ...]]:
    """The registry's live admitted set, read under the world
    barrier and released before any capture, each corpus present or absent as
    `open_world_view` resolves it. No epoch is read."""
    carriers: dict[str, Path] = {}
    absent: list[str] = []
    with registry._locked_barrier(world) as world_root:
        world._state.registry = registry._scan_registry(world_root)
        covered = registry._live_corpus_ids(world._state.registry)
        for corpus_id in covered:
            try:
                status = registry._reduce_status(world.config, world._state.registry, corpus_id)
            except ManifestMalformed as caught:
                raise ResolutionRefused(
                    f"{corpus_id}: a configured root claims a manifest this world cannot read, so it can say "
                    f"neither that the corpus is here nor that it is absent: {caught}"
                ) from caught
            duplicate = next((finding for finding in status.findings if finding.code == "duplicate-carrier"), None)
            if duplicate is not None:
                detail = f" ({duplicate.detail})" if name_duplicate_paths else ""
                raise ResolutionRefused(
                    f"{corpus_id}: more than one configured carrier claims this corpus, so which bytes "
                    f"answer is a configuration question rather than a resolution{detail}"
                )
            if status.present:
                carriers[corpus_id] = registry._carrier_roots(world.config, corpus_id)[0]
            else:
                absent.append(corpus_id)
    return carriers, tuple(absent)


def _capture(carriers: Mapping[str, Path]) -> tuple[dict[str, tuple[Node, ...]], dict[str, str], list[str]]:
    """One hold per present corpus, serial, in sorted
    order. Both state reads and the one enumeration happen inside the hold; a
    moved state discards the whole evaluation, and damage is collected so the
    refusal names every damaged corpus."""
    captured: dict[str, tuple[Node, ...]] = {}
    states: dict[str, str] = {}
    damaged: list[str] = []
    for corpus_id in sorted(carriers):
        carrier = carriers[corpus_id]
        with _operation_lock_for(carrier).capture():
            try:
                before = registry.corpus_state_identity(carrier)
                view = ReadView.opened_at(carrier)
                view._require_base_pin()
            except CorpusStateMalformed:
                damaged.append(corpus_id)
                continue
            except ContractMismatch:
                damaged.append(corpus_id)
                continue
            records = tuple(view.iter_stored())
            after = registry.corpus_state_identity(carrier)
            if before != after:
                raise CaptureDrift(
                    f"{corpus_id}: {carrier}: the corpus state moved inside the capture hold "
                    f"({before} -> {after}); the whole live evaluation is discarded and nothing is returned"
                )
        captured[corpus_id] = records
        states[corpus_id] = before
    return captured, states, damaged


def _address_map(
    captured: Mapping[str, tuple[Node, ...]], states: Mapping[str, str]
) -> Mapping[str, derive.AddressEntry]:
    """Publish's own `derive.address_map` over the captured
    world-kind records, so its `AddressMapConflict` — `uid-corruption` before
    `duplicate-location` — reaches the caller unchanged."""
    located = [
        (corpus_id, node)
        for corpus_id in sorted(captured)
        for node in captured[corpus_id]
        if node.kind in stored.WORLD_KINDS
    ]
    return derive.address_map(
        derive.Capture(
            tuple(
                derive.CapturedCorpus(
                    corpus_id,
                    states[corpus_id],
                    tuple(
                        derive.CapturedRecord(
                            address=node.id,
                            uid=node.uid,
                            kind=node.kind,
                            content=registry.content_identity(node),
                            deprecated_ids=tuple(node.deprecated_ids),
                        )
                        for owner, node in located
                        if owner == corpus_id
                    ),
                )
                for corpus_id in sorted(captured)
            )
        )
    )


def _require_unmapped_uids_unique(captured: Mapping[str, tuple[Node, ...]]) -> None:
    """The scoped uid-uniqueness check, run only after the map succeeded: a uid
    held in two corpora where a holder is a record the map excludes."""
    holders: dict[str, list[tuple[str, Node]]] = {}
    for corpus_id in sorted(captured):
        for node in captured[corpus_id]:
            holders.setdefault(node.uid, []).append((corpus_id, node))
    for uid in sorted(holders):
        corpora = sorted({corpus_id for corpus_id, _ in holders[uid]})
        if len(corpora) > 1 and any(node.kind not in stored.WORLD_KINDS for _, node in holders[uid]):
            raise ResolutionRefused(
                f"uid {uid!r} is held by both {corpora[0]} and {corpora[1]}; world uid uniqueness is enforced "
                "and its violation is corruption, not a record with two homes"
            )


def _inbound(
    recorded: Mapping[str, derive.AddressEntry], held: Mapping[str, Mapping[str, Node]]
) -> dict[str, tuple[ResolvedEdge, ...]]:
    """Inbound edges between held records, one per relation of each distinct
    record, constructed as `open_world_view` constructs them (keyed by uid)."""
    inbound: dict[str, list[ResolvedEdge]] = {}
    seen: set[str] = set()
    for corpus_id in sorted(held):
        for uid in sorted(held[corpus_id]):
            if uid in seen:
                continue
            seen.add(uid)
            for relation in held[corpus_id][uid].relations:
                if (target := recorded.get(relation.target)) is not None:
                    source = recorded.get(relation.source)
                    if source is None:
                        continue
                    source_uid = source.uid if any(source.uid in held.get(h, {}) for h in source.holders) else None
                    inbound.setdefault(target.uid, []).append(
                        ResolvedEdge(relation=relation, source_uid=source_uid, target_uid=target.uid)
                    )
    return {key: tuple(edges) for key, edges in inbound.items()}


# --- the coordination bound read --------------------------------------------------


def _require_vector(pairs: object, name: str) -> None:
    if type(pairs) is not tuple or any(type(pair) is not tuple or len(pair) != 2 for pair in pairs):
        raise TypeError(f"{name} must be an exact tuple of (corpus_id, corpus_state) pairs")
    for corpus_id, state in pairs:
        registry._require_lower_hex(corpus_id, 32, "corpus_id")
        registry._require_lower_hex(state, 64, "corpus_state")
    ids = [corpus_id for corpus_id, _ in pairs]
    if ids != sorted(set(ids)):
        raise ValueError(f"{name} names each corpus once, in sorted order")


@sealed
@final
@dataclass(frozen=True)
class CoordinationStamp:
    """What a coordination capture is bound to: the world, the state of every mounted
    corpus that supplied history (M), the state of every present admitted carrier that
    supplied world records (L), and the admitted live corpora with no present carrier.
    A root in both sets appears in both vectors with one state."""

    world_id: str
    mounted: tuple[tuple[str, str], ...]
    live: tuple[tuple[str, str], ...]
    absent: tuple[str, ...]

    def __post_init__(self) -> None:
        registry._require_lower_hex(self.world_id, 32, "world_id")
        _require_vector(self.mounted, "mounted")
        _require_vector(self.live, "live")
        if type(self.absent) is not tuple or list(self.absent) != sorted(set(self.absent)):
            raise ValueError("absent names each corpus once, in sorted order")
        for corpus_id in self.absent:
            registry._require_lower_hex(corpus_id, 32, "corpus_id")


@sealed
@final
@dataclass(frozen=True)
class TipSelection:
    """A captured tip's stored query, denoted over the capture's live world: the
    canonical (live) addresses it selects."""

    uid: str
    selected: tuple[str, ...]


@sealed
@final
@dataclass(frozen=True)
class TipRefused:
    """A captured tip whose own query could not be evaluated: `query-malformed`, or a
    `SelectionRefused` reason, with the references it names. Siblings still answer."""

    uid: str
    reason: str
    refs: tuple[str, ...]


@final
class CoordinationCapture:
    """A detached, read-only bound read. Answers come from the bytes the capture
    held; nothing here reads a disk again, and callers receive copies."""

    def __init__(
        self,
        stamp: CoordinationStamp,
        kinds: frozenset[str],
        history: CoordinationHistory,
        profiles: Mapping[Path, ProfileSpec],
        world: _LiveCapture,
    ) -> None:
        self._stamp = stamp
        self._kinds = kinds
        self._world = world
        self._at: dict[CoordinationAddress, tuple[CoordinationRevision, ...]] = {}
        for revision in history.revisions:
            if revision.node.kind in kinds:
                self._at[revision.address] = (*self._at.get(revision.address, ()), revision)
        self._tips = {address: standing_tips(found) for address, found in self._at.items()}
        self._tip_uids = {tip.node.uid: tip for tips in self._tips.values() for tip in tips}
        self._tip_profiles = {uid: tuple(profiles[root] for root in history.holders[uid]) for uid in self._tip_uids}
        self._evaluated: dict[str, TipSelection | TipRefused] = {}

    @property
    def stamp(self) -> CoordinationStamp:
        return self._stamp

    @property
    def complete(self) -> bool:
        """Every admitted live corpus contributed: what a proof of an empty subject needs."""
        return not self._stamp.absent

    def addresses(self, kind: str) -> tuple[CoordinationAddress, ...]:
        """Every address of `kind` with captured history, a known address with no tip included."""
        self._require_kind(kind)
        return tuple(sorted((a for a, found in self._at.items() if found[0].node.kind == kind), key=str))

    def tips(self, address: CoordinationAddress) -> tuple[CoordinationRevision, ...]:
        """Every standing revision at `address`, by uid."""
        return tuple(_copied(tip) for tip in self._tips.get(address.unpinned(), ()))

    def revision(self, address: CoordinationAddress) -> CoordinationRevision | None:
        """A pinned read: the captured revision `address` names, standing or not."""
        if address.revision is None:
            raise ValueError(f"{address} carries no revision")
        found = self._at.get(address.unpinned(), ())
        return next((_copied(r) for r in found if r.node.uid == address.revision), None)

    def evaluate(self, uid: str) -> TipSelection | TipRefused:
        """The stored query of the captured tip `uid`, over the capture's live world."""
        tip = self._tip_uids.get(uid)
        if tip is None:
            raise ValueError(f"{uid} is no captured standing tip")
        if uid not in self._evaluated:
            self._evaluated[uid] = self._evaluate(tip)
        return self._evaluated[uid]

    def _evaluate(self, tip: CoordinationRevision) -> TipSelection | TipRefused:
        uid = tip.node.uid
        facet = tip.node.facets[stored.COORDINATION_FACET]
        if "query" not in facet:
            return TipRefused(uid, "query-malformed", ())
        try:
            query = _parse_coordination_query(facet["query"], tip.node.kind, self._tip_profiles[uid])
        except (TypeError, ValueError, ValidationRefused):
            return TipRefused(uid, "query-malformed", ())
        try:
            denoted = _denoted(self._world, query)
        except SelectionRefused as refused:
            return TipRefused(uid, refused.reason, refused.refs)
        except (MalformedRecord, SemanticHashMissing, SemanticHashStale, ValidationRefused):
            # a selected world record the reader refuses: this tip's answer, not the read's
            return TipRefused(uid, "record-malformed", ())
        return TipSelection(uid, tuple(denoted.selected))

    def _require_kind(self, kind: str) -> None:
        if kind not in self._kinds:
            raise ValueError(f"{kind!r} is not a kind this capture holds")


def _copied(revision: CoordinationRevision) -> CoordinationRevision:
    return CoordinationRevision(revision.node.model_copy(deep=True), revision.address, revision.predecessors)


def capture_coordination(
    world: registry.World, mounts: Mapping[Path, ProfileSpec], kinds: Iterable[str]
) -> CoordinationCapture:
    """One bound read over the session's mounts (path → compiled profile) and the world's
    live coverage, for the coordination `kinds` a placement needs.

    Each physical root in the union is visited once, in corpus-id order, under one
    operation-lock hold that binds its manifest, pin and before/after state. A moved
    state, an unreadable mount, a damaged carrier, an ambiguous carrier, a damaged
    coordination history of these kinds, or a repeated live uid refuses the whole
    read. A tip's own query refusal is that tip's (`TipRefused`)."""
    if type(world) is not registry.World:
        raise TypeError(f"capture_coordination takes a registry.World, not {type(world).__name__}")
    requested = frozenset(kinds)
    if not requested or requested - set(COORDINATION_KINDS):
        raise ValueError(f"capture kinds must be coordination kinds, not {sorted(requested)}")
    profiles: dict[Path, ProfileSpec] = {}
    for root, profile in mounts.items():
        if not isinstance(profile, ProfileSpec):
            raise TypeError("coordination mounts require compiled ProfileSpec values")
        resolved = Path(root).resolve()
        if resolved in profiles:
            raise ValueError(f"coordination root {resolved} is mounted more than once")
        profiles[resolved] = profile
    carriers, absent = _coverage(world, name_duplicate_paths=True)
    live_roots = {Path(path).resolve(): corpus_id for corpus_id, path in carriers.items()}
    from beliefs.world import load_manifest

    order = {root: load_manifest(root).corpus_id for root in profiles}
    order.update(live_roots)
    _require_distinct_corpus_ids(order)
    held: dict[Path, tuple[Node, ...]] = {}
    states: dict[Path, str] = {}
    damaged: list[str] = []
    for root in sorted(order, key=lambda path: (order[path], str(path))):
        records, state = _hold(root, order[root], profiles.get(root), live=root in live_roots)
        if records is None:
            damaged.append(order[root])
            continue
        held[root], states[root] = records, state
    if damaged:
        raise SelectionRefused("corpus-damaged", refs=damaged)
    history = coordination_history((root, profiles[root], held[root]) for root in sorted(profiles, key=str))
    refusal = history.refusal(requested)
    if refusal is not None:
        raise refusal
    captured = {live_roots[root]: held[root] for root in live_roots}
    live_states = {live_roots[root]: states[root] for root in live_roots}
    recorded = _address_map(captured, live_states)
    _require_unmapped_uids_unique(captured)
    world_records = {
        corpus_id: {node.uid: node for node in records if node.kind in stored.WORLD_KINDS}
        for corpus_id, records in captured.items()
    }
    stamp = CoordinationStamp(
        world.config.world_id,
        tuple(sorted((order[root], states[root]) for root in profiles)),
        tuple(sorted(live_states.items())),
        tuple(sorted(absent)),
    )
    return CoordinationCapture(
        stamp, requested, history, profiles, _LiveCapture(recorded, world_records, _inbound(recorded, world_records))
    )


def _hold(
    root: Path, corpus_id: str, profile: ProfileSpec | None, *, live: bool
) -> tuple[tuple[Node, ...] | None, str]:
    """One root's bytes under one hold. A mount's manifest must name its corpus and
    carry exactly its profile's pins; a live carrier's damage is collected."""
    from beliefs.world import load_manifest

    with _operation_lock_for(root).capture():
        try:
            before = registry.corpus_state_identity(root)
            if profile is not None:
                manifest = load_manifest(root)
                expected = CorpusPins(
                    "science:" + profile.base_contract_identity,
                    {ns: f"{ns}:{identity}" for ns, identity in profile.activated_contracts.items()},
                )
                if manifest.corpus_id != corpus_id or manifest.profile != expected:
                    raise ContractMismatch(f"{root}: mounted manifest pins do not match the supplied profile")
            view = ReadView.opened_at(root)
            if live:
                view._require_base_pin()
        except (CorpusStateMalformed, ContractMismatch):
            if profile is not None:
                raise
            return None, ""
        records = tuple(view.iter_stored())
        after = registry.corpus_state_identity(root)
        if before != after:
            raise CaptureDrift(
                f"{corpus_id}: {root}: the corpus state moved inside the capture hold "
                f"({before} -> {after}); the whole bound read is discarded and nothing is returned"
            )
    return records, before
