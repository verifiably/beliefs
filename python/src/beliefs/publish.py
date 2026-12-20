"""The publish act (publish-act-local and publish-act-remote designs): step 0
selects, refuses, appends the intent and freezes the snapshot and the request;
steps 1–6 stage, admit, export and reveal; step 7 transports remotely;
step 8 binds; step 9 discards. A retry resumes from the request or, after the
remote reveal, from its transport mark. Every lifecycle call goes through
`root.py`'s wrappers; this module imports nothing of `atoms`."""

from __future__ import annotations

import shutil
import stat
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager, nullcontext
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import Protocol, final

from nodes.core.errors import CollisionError, NodesError, PlacementError
from nodes.core.errors import ValidationError as NodesValidationError
from nodes.core.frontmatter import node_from_bytes, node_from_markdown, node_to_markdown
from nodes.core.node import Node
from nodes.core.paths import path_for_node_id

from beliefs import stored
from beliefs.consulted import CorpusPins
from beliefs.coordination import CoordinationAddress, CoordinationRefused, MomentSeam
from beliefs.corpus import CoordinationResolver, CorpusWriter, ReadView
from beliefs.durable import ensure_directory, write_create_only
from beliefs.errors import (
    CreateOnlyCollision,
    MalformedRecord,
    PublicationArrivalRefused,
    PublicationRefused,
    ScienceError,
    ValidationRefused,
)
from beliefs.intents.publish import Destination
from beliefs.permit import Authority
from beliefs.profile import ProfileSpec, shipped_base
from beliefs.publication import (
    _HEX32,
    BINDING_KIND,
    MARKER_KIND,
    _marker_release_malformed,
    binding_address,
    binding_uid,
    marker_address,
    marker_consistent,
    marker_record,
    marker_uid,
    publication_content_malformed,
    require_publishable_view,
)
from beliefs.publication_arrival import require_publication_layout
from beliefs.publication_doors import (
    OpenedPublication,
    _bind_publication,
    _open_publication,
    _refuse_publication,
    attempt_reading,
    unfinished_attempts,
)
from beliefs.publish_request import (
    ATTRIBUTING_COORDINATION,
    PUBLISHING_COORDINATION,
    PublishRequest,
    Snapshot,
    TransportMark,
    closure_missing,
    decode_mark,
    decode_request,
    decode_snapshot,
    derive_pins,
    encode_mark,
    encode_request,
    encode_snapshot,
    pins_of,
    require_usable,
    staging_world_id_for,
)
from beliefs.relation_signature import assessment_edges_mismatch, relation_faults
from beliefs.report import (
    Entry,
    ExportCollision,
    Exported,
    PublicationExportEntry,
    PublicationRequestEntry,
    PublicationRevealEntry,
    PublicationStagingEntry,
    PublicationTransportEntry,
    RequestCorrupt,
    Revealed,
    RevealRefused,
    Staged,
    StagingCorrupt,
    Transported,
    TransportIncomplete,
    outcome_type,
)
from beliefs.root import (
    evaluate_copy,
    export_chain_head,
    export_head_artifact,
    init_corpus_root,
    init_world_root,
    metadata_root_for,
    open_corpus,
    open_world,
    read_serviceable,
    replicate_export,
    restore_root,
)
from beliefs.runrecord import OperationPort
from beliefs.sealed import sealed
from beliefs.transport import Transport, TransportAbandoned, listing_identity, local_listing, transport_files
from beliefs.view_query import stored_query
from beliefs.world import AdmissionRecord, Fresh, RegistryView, ReplicaOf, WorldConfig, load_manifest
from beliefs.world.anchors import CorpusSubject, decode_head_artifact
from beliefs.world.read import current_epoch
from beliefs.world.registry import World
from beliefs.world.selection import evaluate_query
from beliefs.world.verify import ArtifactCarrier, ObserverSet
from beliefs.world.view import WorldReadView, open_world_view

__all__ = [
    "PublicationPreview",
    "PublishRefused",
    "PublishUnresolved",
    "Published",
    "pending_publishes",
    "publication_preview",
    "publish",
    "require_publishes",
    "resume_publish",
]


@dataclass(frozen=True)
class Published:
    event_token: str
    corpus_id: str
    marker: str
    binding: str
    artifact: str


@dataclass(frozen=True)
class PublishRefused:
    event_token: str
    outcome: str  # the report's last outcome type


@dataclass(frozen=True)
class PublishUnresolved:
    event_token: str
    reason: str  # "no-request" | "indeterminate" | "binding-without-report" | "transport-mark-corrupt"


PublishOutcome = Published | PublishRefused | PublishUnresolved


@dataclass(frozen=True)
class _Attempt:
    writer: CorpusWriter
    resolver: CoordinationResolver
    opened: OpenedPublication
    request: PublishRequest
    snapshot: Snapshot
    op: Path
    staging_profile: ProfileSpec
    clock: Callable[[], str]
    seam: MomentSeam
    port: OperationPort | None
    transport: Transport | None

    @property
    def token(self) -> str:
        return self.opened.intent.event_token

    @property
    def subject(self) -> str:
        return str(binding_address(self.opened.intent.view, self.opened.intent.destination))

    def remote(self) -> _Remote:
        """Steps 7–9's view of this attempt."""
        assert self.transport is not None
        return _Remote(
            self.writer, self.resolver, self.opened, self.op, self.clock, self.seam, self.port, self.transport
        )


@dataclass(frozen=True)
class _Population:
    present: int
    complete: bool


@dataclass(frozen=True)
class _Remote:
    """Steps 7–9 of a remote attempt: the mark, never the
    request or the snapshot."""

    writer: CorpusWriter
    resolver: CoordinationResolver
    opened: OpenedPublication
    op: Path
    clock: Callable[[], str]
    seam: MomentSeam
    port: OperationPort | None
    transport: Transport

    @property
    def token(self) -> str:
        return self.opened.intent.event_token

    @property
    def subject(self) -> str:
        return str(binding_address(self.opened.intent.view, self.opened.intent.destination))


def _require_transport(destination: Destination, transport: Transport | None) -> None:
    """A remote destination needs a transport and a local one takes none."""
    if destination.type == "remote" and transport is None:
        raise ValidationRefused("a remote destination needs a transport")
    if destination.type == "local" and transport is not None:
        raise ValidationRefused("a local destination takes no transport")


def require_publishes(authority: Authority) -> None:
    """The publication permit the act requires before any effect: the session's publish door checks it before it opens
    a world."""
    authority.require("publish", (BINDING_KIND, MARKER_KIND))
    authority.require("corpus-write", ("act-report", *stored.WORLD_KINDS))
    authority.require("lifecycle")
    authority.require("registry")


def _op_dir(operations_root: Path, event_token: str) -> Path:
    return operations_root / "publish" / event_token


def _mark_nonregular(op: Path) -> bool:
    """Only an absent entry is unmarked; never follow a damaged mark's symlink."""
    try:
        return not stat.S_ISREG((op / "transport.v1").lstat().st_mode)
    except FileNotFoundError:
        return False
    except OSError:
        return True


def _selected_attributions(
    read: WorldReadView,
    registry: RegistryView,
    selected: tuple[str, ...],
    coordination_pin: str,
    *,
    own_corpora: frozenset[str] = frozenset(),
) -> tuple[tuple[str, str, str], ...] | None:
    """Check admissions, then declared ownership, then attribute each selected record
    over its captured holder set.

    Each captured holder yields one claim: an own holder (`Fresh`, `ForkOf`, or a
    declared markerless holder) yields *own*; a replica holder (undeclared
    `ReplicaOf`) yields the origin triple its captured marker carries for the
    address, else `(address, holder, marker uid)`. The record's attribution is
    own if any holder is own (3.1); else the one triple every replica yields
    (3.2); else the claim whose origin marker every other claimed marker
    supersedes, read transitively through the markers of every captured
    undeclared replica, those holding no selected record included, only when
    this rule is reached (3.3); else `attribution-ambiguous`, carrying the
    claims (3.4). Under v2 the refusal names the replica holders of a carried
    record; a record an own holder makes own needs no source.
    """
    present = read.captured()
    holders_of = {ref: tuple(holder for holder in read.holders_of(ref) if holder in present) for ref in selected}
    grouped: dict[str, list[str]] = {}
    for ref, holders in holders_of.items():
        assert holders  # complete canonical world selection: a selected record is `Resolved`
        for holder in holders:
            grouped.setdefault(holder, []).append(ref)
    admissions = {record.corpus_id: record for record in registry.admissions}
    for holder in sorted(grouped):
        if holder not in admissions:
            raise PublicationRefused(
                "attribution-holder-unregistered",
                corpus_ids=(holder,),
                refs=tuple(sorted(grouped[holder])),
            )
    for holder in sorted(grouped):
        if holder in own_corpora and any(node.kind == MARKER_KIND for node in read.captured_records(holder)):
            raise PublicationRefused(
                "attribution-own-source-invalid",
                corpus_ids=(holder,),
                refs=tuple(sorted(grouped[holder])),
                field="marker-present",
            )

    def replica(holder: str) -> bool:
        return holder not in own_corpora and type(admissions[holder].provenance) is ReplicaOf

    carried = {ref: holders for ref, holders in holders_of.items() if all(replica(holder) for holder in holders)}
    carriers = tuple(sorted({holder for holders in carried.values() for holder in holders}))
    if coordination_pin not in ATTRIBUTING_COORDINATION:
        if carriers:
            raise PublicationRefused("attribution-contract-unpinned", corpus_ids=carriers)
        return None
    sources: dict[str, tuple[str, dict[str, tuple[str, str, str]]]] = {}
    for holder in carriers:
        sources[holder] = _captured_source(read, holder, tuple(grouped[holder]))
    supersession: dict[tuple[str, str], frozenset[tuple[str, str]]] | None = None
    result: list[tuple[str, str, str]] = []
    for ref in sorted(carried):
        claims = {sources[holder][1].get(ref, (ref, holder, sources[holder][0])) for holder in carried[ref]}
        if len(claims) == 1:
            result.append(next(iter(claims)))
            continue
        if supersession is None:
            supersession = _held_supersession(read, admissions, own_corpora, sources)
        least = [
            claim
            for claim in sorted(claims)
            if all(
                _supersedes(supersession, (other[1], other[2]), (claim[1], claim[2]))
                for other in claims
                if other != claim
            )
        ]
        if len(least) == 1:
            result.append(least[0])
            continue
        raise PublicationRefused(
            "attribution-ambiguous",
            refs=(ref,),
            corpus_ids=carried[ref],
            field=",".join(f"{corpus_id}:{marker}" for _ref, corpus_id, marker in sorted(claims)),
        )
    return tuple(result)


def _captured_source(
    read: WorldReadView, holder: str, refs: tuple[str, ...]
) -> tuple[str, dict[str, tuple[str, str, str]]]:
    """A replica holder's marker uid and the entries it carries, from the captured
    records and manifest; a layout or release fault refuses naming `refs`."""
    records = read.captured_records(holder)
    manifest = read.captured_manifest(holder)
    try:
        require_publication_layout(records)
        (marker,) = (node for node in records if node.kind == MARKER_KIND)
        if _marker_release_malformed(marker, manifest.profile.domains.get("coordination")):
            raise PublicationArrivalRefused("marker-malformed")
    except PublicationArrivalRefused as refused:
        raise PublicationRefused(
            "attribution-source-invalid",
            corpus_ids=(holder,),
            refs=tuple(sorted(refs)),
            field=refused.reason,
        ) from refused
    earlier = marker.facets[stored.COORDINATION_FACET]["published_from"].get("attributions", [])
    return marker.uid, {row[0]: (row[0], row[1], row[2]) for row in earlier}


def _held_supersession(
    read: WorldReadView,
    admissions: Mapping[str, AdmissionRecord],
    own_corpora: frozenset[str],
    sources: Mapping[str, tuple[str, dict[str, tuple[str, str, str]]]],
) -> dict[tuple[str, str], frozenset[tuple[str, str]]]:
    """Each captured undeclared replica's marker `(holder, uid)` → the markers it
    names in `supersedes_markers`, read from the captured
    records; an idle replica's invalid marker refuses naming it with empty refs."""
    graph: dict[tuple[str, str], frozenset[tuple[str, str]]] = {}
    for holder in read.captured():
        record = admissions.get(holder)
        if record is None or holder in own_corpora or type(record.provenance) is not ReplicaOf:
            continue
        if holder not in sources:
            _captured_source(read, holder, ())
        (marker,) = (node for node in read.captured_records(holder) if node.kind == MARKER_KIND)
        pairs = marker.facets[stored.COORDINATION_FACET]["supersedes_markers"]
        graph[(holder, marker.uid)] = frozenset((str(pair[0]), str(pair[1])) for pair in pairs)
    return graph


def _supersedes(
    graph: Mapping[tuple[str, str], frozenset[tuple[str, str]]], later: tuple[str, str], earlier: tuple[str, str]
) -> bool:
    """Whether `later` names `earlier` in `supersedes_markers`, transitively through held markers."""
    frontier, seen = [later], {later}
    while frontier:
        for named in graph.get(frontier.pop(), frozenset()):
            if named == earlier:
                return True
            if named not in seen:
                seen.add(named)
                frontier.append(named)
    return False


def _require_own_corpora(own_corpora: frozenset[str]) -> None:
    if type(own_corpora) is not frozenset:
        raise TypeError("own_corpora must be a frozenset")
    for corpus_id in own_corpora:
        if type(corpus_id) is not str:
            raise TypeError("own_corpora members must be strings")
        if _HEX32.fullmatch(corpus_id) is None:
            raise ValueError("own_corpora members must be 32 lowercase hexadecimal characters")


# --- step 0 ------------------------------------------------------------------


@sealed
@final
@dataclass(frozen=True)
class PublicationPreview:
    """What step 0 freezes, computed before the intent."""

    view: CoordinationAddress  # pinned to the revision the selection was evaluated against
    epoch: str  # the published epoch's packaging identity
    world_id: str
    selected: tuple[str, ...]
    contributing: tuple[str, ...]
    pins: CorpusPins  # the derived pins the staging profile must hold
    attributions: tuple[tuple[str, str, str], ...] | None  # None under a v2 coordination pin
    records: tuple[tuple[str, str], ...]  # (address, canonical text) in selection order


def _invalid_comparison(read: WorldReadView, node: Node) -> bool:
    if node.kind != "dataset-overlap":
        return False
    try:
        value = stored.dataset_overlap_value(node)
        for address in (value.left, value.right):
            stored.check_overlap_endpoint(address, read.get(address))
    except MalformedRecord:
        return True
    return False


def _invalid_retraction(node: Node) -> bool:
    if node.kind != "retraction":
        return False
    try:
        CorpusWriter._validated_retraction(node)
    except (MalformedRecord, ValidationRefused):
        return True
    return False


def publication_preview(
    world: World,
    resolver: CoordinationResolver,
    view: CoordinationAddress,
    *,
    own_pins: CorpusPins,
    own_corpora: frozenset[str] = frozenset(),
) -> PublicationPreview:
    """Step 0 up to the intent: resolve the view,
    evaluate the selection at the current epoch, check closure, derive the pins,
    compute the attribution entries and render the records, refusing exactly as
    `publish` refuses there. It writes nothing and needs no authority; `publish`
    calls it, so a dry run cannot disagree with the act."""
    _require_own_corpora(own_corpora)
    resolved = resolver.resolve(view.unpinned())
    if resolved is None:
        raise PublicationRefused("view-unresolved")
    if type(resolved) is CoordinationRefused:
        raise PublicationRefused("divergent-view", tips=resolved.tips)
    assert type(resolved) is Node
    require_publishable_view(view, resolved)
    pinned = view.unpinned().pinned(resolved.uid)
    query = stored_query(resolved)
    published = current_epoch(world)
    read = open_world_view(world, published)
    selection = evaluate_query(read, query)
    if not selection.complete:
        absent = {*selection.absent, *(step.corpus_id for step in selection.unresolved if step.corpus_id is not None)}
        raise PublicationRefused("selection-incomplete", corpus_ids=tuple(sorted(absent)))
    if not selection.selected:
        raise PublicationRefused("empty-selection")
    if missing := closure_missing(read, selection.selected):
        raise PublicationRefused("closure-incomplete", refs=missing)
    base = shipped_base()
    faulty = tuple(
        sorted(
            address
            for address in selection.selected
            if relation_faults(node := read.get(address), base)
            or assessment_edges_mismatch(node)
            or _invalid_comparison(read, node)
        )
    )
    if faulty:
        raise PublicationRefused("signature-refused", refs=faulty)
    bad_retractions = tuple(sorted(address for address in selection.selected if _invalid_retraction(read.get(address))))
    if bad_retractions:
        raise PublicationRefused("retraction-shape-refused", refs=bad_retractions)
    pins = derive_pins(
        {corpus_id: read.captured_manifest(corpus_id).profile for corpus_id in selection.contributing},
        own_pins,
    )
    attributions = _selected_attributions(
        read, world.registry(), selection.selected, pins.domains["coordination"], own_corpora=own_corpora
    )
    records = tuple((address, node_to_markdown(read.get(address))) for address in selection.selected)
    _require_snapshot_records(read, records, attributions=attributions)
    return PublicationPreview(
        view=pinned,
        epoch=published.packaging_identity,
        world_id=world.config.world_id,
        selected=selection.selected,
        contributing=selection.contributing,
        pins=pins,
        attributions=attributions,
        records=records,
    )


def publish(
    writer: CorpusWriter,
    resolver: CoordinationResolver,
    world: World,
    *,
    view: CoordinationAddress,
    destination: Destination,
    operations_root: Path,
    staging_profile: ProfileSpec,
    clock: Callable[[], str],
    seam: MomentSeam,
    port: OperationPort | None = None,
    transport: Transport | None = None,
    hold: Callable[[], AbstractContextManager[object]] | None = None,
    own_corpora: frozenset[str] = frozenset(),
) -> PublishOutcome:
    """Publish `view` to `destination`. The intent
    is appended under the caller's `hold`."""
    require_publishes(writer.authority)
    _require_transport(destination, transport)
    forbidden = (*resolver.mounted(), *world.config.corpus_roots, world.config.world_root)
    # the returned destination is the one the intent and the request freeze
    operations_root, destination = require_usable(operations_root, destination, forbidden=forbidden)
    if destination.type == "remote":
        # a stranded attempt that may have shared its marker blocks the pair
        blocking = tuple(
            token
            for token in unfinished_attempts(writer, view, destination, seam)
            if (_op_dir(operations_root, token) / "transport.v1").is_file()
        )
        blocking = tuple(
            sorted(
                set(blocking)
                | {
                    token
                    for token in unfinished_attempts(writer, view, destination, seam)
                    if _mark_nonregular(_op_dir(operations_root, token))
                }
            )
        )
        if blocking:
            raise PublicationRefused("publish-unfinished", tokens=blocking)
    preview = publication_preview(
        world, resolver, view, own_pins=load_manifest(writer.root).profile, own_corpora=own_corpora
    )
    if pins_of(staging_profile) != preview.pins:
        raise PublicationRefused("profile-disagrees")
    records = preview.records
    with nullcontext() if hold is None else hold():
        opened = _open_publication(
            writer,
            resolver,
            view=view.unpinned(),
            destination=destination,
            clock=clock,
            seam=seam,
            port=port,
            expected_view=preview.view,
        )
    token = opened.intent.event_token
    snapshot = Snapshot(token, records, preview.attributions)
    request = PublishRequest(
        event_token=token,
        view=opened.intent.view,
        destination=destination,
        epoch=preview.epoch,
        world_id=preview.world_id,
        pins=preview.pins,
        selection=snapshot.identity(),
        staging_world_id=staging_world_id_for(token),
    )
    op = _op_dir(operations_root, token)
    ensure_directory(op)
    write_create_only(op / "selection.v1", encode_snapshot(snapshot))
    write_create_only(op / "request.v1", encode_request(request))
    attempt = _Attempt(writer, resolver, opened, request, snapshot, op, staging_profile, clock, seam, port, transport)
    return _run(attempt)


class _Captured(Protocol):
    """What the pre-intent check reads of a world view: its captured records."""

    def get(self, ref: str) -> Node: ...


_PROBE_TOKEN = "0" * 32
"""A well-formed stand-in token: the pre-intent check runs the snapshot's own rule
before the real token exists, and the rule does not read the token's value."""


def _require_snapshot_records(
    read: _Captured,
    records: tuple[tuple[str, str], ...],
    *,
    attributions: tuple[tuple[str, str, str], ...] | None = None,
) -> None:
    """Asserted before the intent: the records satisfy the
    snapshot's own rule (each parses, carries its id and is its canonical
    rendering), and each re-parses to the record the view captured. It holds by
    construction; a failure is a malformed record and nothing is written."""
    Snapshot(_PROBE_TOKEN, records, attributions)
    for address, text in records:
        if node_from_markdown(text) != read.get(address):
            raise MalformedRecord(f"{address}: its snapshot text does not re-parse to the record the view captured")


# --- steps 1–9 -----------------------------------------------------------------


def _initialize(a: _Attempt) -> tuple[CorpusWriter, World, str] | StagingCorrupt:
    """Step 1, reinvoked on every retry: each initializer's predicate decides."""
    staging, world_root = a.op / "staging", a.op / "world"
    init_corpus_root(staging, authority=a.writer.authority)
    staging_writer = open_corpus(staging, authority=a.writer.authority, profile=a.staging_profile)
    if (staging / "corpus.yaml").exists():
        manifest = load_manifest(staging)
        if manifest.profile != a.request.pins:
            return StagingCorrupt(manifest.corpus_id, "pins-foreign", ())
    else:
        staging_writer.adopt_manifest(profile=a.request.pins)
    corpus_id = load_manifest(staging).corpus_id
    config = WorldConfig(world_root, a.request.staging_world_id, (staging,))
    init_world_root(config, authority=a.writer.authority)
    return staging_writer, open_world(config, authority=a.writer.authority), corpus_id


def _expected_marker(a: _Attempt) -> Node:
    return marker_record(
        a.opened.intent,
        world_id=a.request.world_id,
        epoch=a.request.epoch,
        selection=tuple(i for i, _ in a.snapshot.records),
        attributions=a.snapshot.attributions,
    )


def _population(
    staging: CorpusWriter, corpus_id: str, snapshot: Snapshot, marker: Node
) -> _Population | StagingCorrupt:
    """Classify the staging store: a true prefix, complete, or corrupt. A staging
    store `nodes` refuses to read — bytes that do not parse, a record off its
    mapped path, a duplicate uid — is neither a prefix nor complete: `bytes`,
    naming no record, since none can be read to name."""
    root = Path(staging.root)
    try:
        present = {
            node.id: (root / staging._relative_path(node)).read_bytes()
            for node in ReadView.opened_at(root).iter_stored()
        }
    except (NodesValidationError, PlacementError, CollisionError):
        return StagingCorrupt(corpus_id, "bytes", ())
    order = [record_id for record_id, _ in snapshot.records]
    extras = sorted(set(present) - set(order) - {marker.id})
    if extras:
        return StagingCorrupt(corpus_id, "extra", (extras[0],))
    n = 0
    for record_id, text in snapshot.records:
        if record_id not in present:
            break
        if present[record_id] != text.encode("utf-8"):
            return StagingCorrupt(corpus_id, "bytes", (record_id,))
        n += 1
    if any(record_id in present for record_id in order[n:]):
        return StagingCorrupt(corpus_id, "hole", (order[n],))
    if marker.id in present:
        if n != len(order) or present[marker.id] != node_to_markdown(marker).encode("utf-8"):
            return StagingCorrupt(corpus_id, "marker", (marker.id,))
        return _Population(n, True)
    return _Population(n, complete=False)


def _populate(a: _Attempt, staging: CorpusWriter, corpus_id: str) -> StagingCorrupt | None:
    """Step 2: continue a true prefix, write the marker last."""
    marker = _expected_marker(a)
    state = _population(staging, corpus_id, a.snapshot, marker)
    if type(state) is StagingCorrupt:
        return state
    assert type(state) is _Population
    if not state.complete:
        for _, text in a.snapshot.records[state.present :]:
            staging._stage_record(text)
        staging._stage_marker(marker)
    again = _population(staging, corpus_id, a.snapshot, marker)
    return again if type(again) is StagingCorrupt else None


def _admit_and_export(a: _Attempt, world: World, corpus_id: str) -> bytes:
    """Step 3: the admission reinvoked (its predicate converges), then the export."""
    world.admit(a.op / "staging", provenance=Fresh())
    return export_head_artifact(world, CorpusSubject(corpus_id))


def _export_root(a: _Attempt, corpus_id: str) -> Path:
    if a.request.destination.type == "remote":
        return _remote_export(a.op, corpus_id)
    return Path(a.request.destination.locator) / corpus_id


def _sibling(a: _Attempt, corpus_id: str) -> Path:
    if a.request.destination.type == "remote":
        return _remote_sibling(a.op, corpus_id)
    return Path(a.request.destination.locator) / f"{corpus_id}.head-artifact.v1"


def _remote_export(op: Path, corpus_id: str) -> Path:
    return op / "export" / corpus_id


def _remote_sibling(op: Path, corpus_id: str) -> Path:
    return op / "export" / f"{corpus_id}.head-artifact.v1"


def _write_sibling(a: _Attempt, corpus_id: str, artifact: bytes) -> ExportCollision | None:
    """Step 5: the create-only sibling."""
    sibling = _sibling(a, corpus_id)
    ensure_directory(sibling.parent)
    try:
        write_create_only(sibling, artifact)
    except CreateOnlyCollision:
        return ExportCollision(corpus_id, sibling.name)
    return None


def _serviceable(root: Path) -> bool:
    return root.exists() and read_serviceable(root)


def _replicate(a: _Attempt, corpus_id: str) -> None:
    """Step 6, first half: the exact replication, reinvoked on every retry
    whatever the export root's state: its retained-operation
    check, not the root's serviceability, proves the root is this attempt's. A
    foreign occupant refuses, and the refusal propagates."""
    replicate_export(a.op / "staging", _export_root(a, corpus_id), authority=a.writer.authority)


def _restore(a: _Attempt, corpus_id: str) -> str:
    """Step 6, second half: the reveal — `restore_root` against the sibling read
    back. Called only after `_replicate` has proven the root is this attempt's."""
    export = _export_root(a, corpus_id)
    if _serviceable(export):
        return "validated"
    observers = ObserverSet((ArtifactCarrier.from_bytes(_sibling(a, corpus_id).read_bytes()),))
    report = restore_root(export, CorpusSubject(corpus_id), observers, authority=a.writer.authority)
    if _serviceable(export):
        return "validated"
    if report.outcome == "validated":
        raise MalformedRecord(
            f"{export}: restore validated but granted nothing"
        )  # the engine's to explain, not a verdict
    return report.outcome


def _bind(
    a: _Attempt | _Remote, corpus_id: str, artifact_identity: str, entries: tuple[Entry, ...], *, remote: bool = False
):
    """Step 8: the binding door, carrying the lifecycle entries. A remote reveal
    refused here is an orphan."""
    return _bind_publication(
        a.writer,
        a.resolver,
        a.opened,
        corpus_id=corpus_id,
        marker=marker_uid(a.token),
        artifact=artifact_identity,
        remotely_revealed=remote,
        clock=a.clock,
        seam=a.seam,
        port=a.port,
        lifecycle=entries,
    )


def _discard(op: Path) -> None:
    """Step 9: staging and its world go; the request and the snapshot stay."""
    for path in (op / "staging", op / "world"):
        for target in (path, metadata_root_for(path)):
            if target.exists():
                shutil.rmtree(target)


def _refused(a: _Attempt | _Remote, entries: tuple[Entry, ...]) -> PublishRefused:
    report = _refuse_publication(a.writer, a.opened, entries, clock=a.clock, port=a.port)
    return PublishRefused(a.token, outcome_type(report.entries[-1].outcome))


def _run(a: _Attempt) -> PublishOutcome:
    """Steps 1–9, reinvoked identically on every retry."""
    initialized = _initialize(a)
    if type(initialized) is StagingCorrupt:
        return _refused(a, (PublicationStagingEntry(a.subject, initialized),))
    staging, world, corpus_id = initialized
    corrupt = _populate(a, staging, corpus_id)
    if corrupt is not None:
        return _refused(a, (PublicationStagingEntry(a.subject, corrupt),))
    entries: list[Entry] = [PublicationStagingEntry(a.subject, Staged(corpus_id, len(a.snapshot.records)))]
    artifact = _admit_and_export(a, world, corpus_id)
    collision = _write_sibling(a, corpus_id, artifact)
    if collision is not None:
        return _refused(a, (*entries, PublicationExportEntry(a.subject, collision)))
    artifact_identity = sha256(artifact).hexdigest()
    entries.append(PublicationExportEntry(a.subject, Exported(corpus_id, artifact_identity)))
    _replicate(a, corpus_id)
    verdict = _restore(a, corpus_id)
    if verdict != "validated":
        return _refused(a, (*entries, PublicationRevealEntry(a.subject, RevealRefused(corpus_id, verdict))))
    entries.append(PublicationRevealEntry(a.subject, Revealed(corpus_id)))
    if a.request.destination.type == "remote":
        return _transport_and_bind(a.remote(), _mark(a, corpus_id, artifact_identity), tuple(entries))
    outcome = _bind(a, corpus_id, artifact_identity, tuple(entries))
    if outcome.binding is None:
        return PublishRefused(a.token, outcome_type(outcome.report.entries[-1].outcome))
    _discard(a.op)
    return Published(a.token, corpus_id, marker_uid(a.token), outcome.binding.uid, artifact_identity)


# --- the remote steps -------------------------------------------------------------


def _mark(a: _Attempt, corpus_id: str, artifact_identity: str) -> TransportMark:
    """The durable record that a remote reveal may begin: create-only,
    after step 6 validates and before the first `push`."""
    transport_files(a.op / "export", corpus_id)  # refuse an invalid layout before the mark
    mark = TransportMark(
        a.token, a.request.destination, corpus_id, marker_uid(a.token), artifact_identity, len(a.snapshot.records)
    )
    write_create_only(a.op / "transport.v1", encode_mark(mark))
    return mark


def _push(r: _Remote, files: Mapping[str, Path]) -> TransportAbandoned | None:
    """Step 7's upload through the seam: idempotent, reinvoked whole on every retry."""
    return r.transport.push(r.opened.intent.destination, files)


def _verify(r: _Remote, corpus_id: str) -> dict[str, str]:
    """Step 7's read-back: the remote's enumeration of the publication's whole namespace."""
    return dict(r.transport.listing(r.opened.intent.destination, corpus_id))


def _listing_or_none(files: Mapping[str, Path]) -> dict[str, str] | None:
    try:
        return local_listing(files)
    except OSError:
        return None  # a file the act cannot read is damage


def _evaluate_export(r: _Remote, mark: TransportMark) -> str:
    """The recipient's evaluation of the retained export against its
    own sibling, granting nothing; `"unreadable"` when it cannot be judged."""
    try:
        observers = ObserverSet((ArtifactCarrier.from_bytes(_remote_sibling(r.op, mark.corpus_id).read_bytes()),))
    except (OSError, ScienceError):
        return "unreadable"  # a sibling gone or undecodable since the mark: damage, like any other
    return evaluate_copy(_remote_export(r.op, mark.corpus_id), CorpusSubject(mark.corpus_id), observers)


def _export_damaged(r: _Remote, mark: TransportMark) -> bool:
    """The one place the export's content is judged, on a fresh run and on a resume."""
    return _evaluate_export(r, mark) != "validated"


def _transport(r: _Remote, mark: TransportMark) -> Transported | TransportIncomplete:
    """Step 7: upload exactly the bytes the evaluation judged, then verify
    by the remote's own listing. The act, not the seam, decides."""
    damaged = TransportIncomplete(mark.corpus_id, mark.marker, "export-damaged")
    try:
        files = transport_files(r.op / "export", mark.corpus_id)
    except (OSError, MalformedRecord):
        return damaged
    before = _listing_or_none(files)
    if before is None or _export_damaged(r, mark):
        return damaged
    expected = _listing_or_none(files)
    if expected is None or expected != before:
        return damaged
    if type(_push(r, files)) is TransportAbandoned:
        return TransportIncomplete(mark.corpus_id, mark.marker, "abandoned")
    listing = _verify(r, mark.corpus_id)
    if listing != expected:
        return TransportIncomplete(mark.corpus_id, mark.marker, "listing-mismatch")
    return Transported(mark.corpus_id, listing_identity(expected))


def _transport_and_bind(r: _Remote, mark: TransportMark, entries: tuple[Entry, ...]) -> PublishOutcome:
    """Steps 7, 8 and 9 from the mark. An incomplete transport writes its report
    alone and carries its orphan."""
    transported = _transport(r, mark)
    if type(transported) is TransportIncomplete:
        return _refused(r, (*entries, PublicationTransportEntry(r.subject, transported)))
    assert type(transported) is Transported
    entries = (*entries, PublicationTransportEntry(r.subject, transported))
    outcome = _bind(r, mark.corpus_id, mark.artifact, entries, remote=True)
    if outcome.binding is None:
        return PublishRefused(r.token, outcome_type(outcome.report.entries[-1].outcome))
    _discard(r.op)
    return Published(r.token, mark.corpus_id, mark.marker, outcome.binding.uid, mark.artifact)


def _marker_path(r: _Remote, mark: TransportMark) -> Path:
    """The export's marker file, by name: its id follows from the intent and the mark's uid."""
    address = marker_address(r.opened.intent.view, r.opened.intent.destination)
    return _remote_export(r.op, mark.corpus_id) / path_for_node_id(
        f"{MARKER_KIND}:{address.root}.{address.local}.{mark.marker}"
    )


def _export_agrees(r: _Remote, mark: TransportMark) -> bool:
    """Identity only: the export's manifest names the
    mark's corpus, the sibling is the mark's artifact and names that corpus and
    the export's chain head, and the export holds one `publication` file, the
    mark's marker by name. No record's content is read here, so a damaged
    selected record reaches the evaluation and closes as `export-damaged`."""
    export, sibling = _remote_export(r.op, mark.corpus_id), _remote_sibling(r.op, mark.corpus_id)
    try:
        if not _serviceable(export) or load_manifest(export).corpus_id != mark.corpus_id:
            return False
        data = sibling.read_bytes()
        if sha256(data).hexdigest() != mark.artifact:
            return False
        artifact = decode_head_artifact(data)
    except (OSError, ValueError, ScienceError):  # file I/O, the artifact decoder, the manifest
        return False
    head = export_chain_head(export)
    if head is None or artifact.subject != CorpusSubject(mark.corpus_id) or (artifact.genesis, artifact.head) != head:
        return False
    marker = _marker_path(r, mark)
    kind_directory = export / marker.relative_to(export).parts[0]
    held = sorted(path for path in kind_directory.rglob("*") if path.is_file()) if kind_directory.is_dir() else []
    return held == [marker]


def _mark_corrupt(r: _Remote, mark: TransportMark) -> bool:
    """The mark agrees with its intent, then with its export's identity."""
    intent = r.opened.intent
    if (
        mark.event_token != intent.event_token
        or mark.destination != intent.destination
        or mark.marker != marker_uid(intent.event_token)
    ):
        return True
    return not _export_agrees(r, mark)


def _marker_agrees(r: _Remote, mark: TransportMark) -> bool:
    """After the export evaluated `validated`: its marker is well formed and
    consistent, is the mark's, and selects `mark.records` records."""
    try:
        node = node_from_bytes(_marker_path(r, mark).read_bytes())
    except (OSError, NodesError):
        return False
    if (
        node.kind != MARKER_KIND
        or publication_content_malformed(node)
        or not marker_consistent(node)
        or node.uid != mark.marker
    ):
        return False
    if len(node.facets[stored.COORDINATION_FACET]["selection"]) != mark.records:
        return False
    return not _marker_release_malformed(
        node, load_manifest(_remote_export(r.op, mark.corpus_id)).profile.domains.get("coordination")
    )


def _resume_from_mark(r: _Remote) -> PublishOutcome:
    """Steps 7–9 from the mark alone. Identity first (a failure is
    `transport-mark-corrupt`); then the export's content (a failure closes the
    attempt `export-damaged` with its orphan, pushing nothing); then the marker's
    content, trusted only once the evaluation validated it."""
    try:
        mark = decode_mark((r.op / "transport.v1").read_bytes())
    except (OSError, MalformedRecord):
        return PublishUnresolved(r.token, "transport-mark-corrupt")
    if _mark_corrupt(r, mark):
        return PublishUnresolved(r.token, "transport-mark-corrupt")
    entries = (
        PublicationStagingEntry(r.subject, Staged(mark.corpus_id, mark.records)),
        PublicationExportEntry(r.subject, Exported(mark.corpus_id, mark.artifact)),
        PublicationRevealEntry(r.subject, Revealed(mark.corpus_id)),
    )
    if _export_damaged(r, mark):
        return _refused(
            r,
            (
                *entries,
                PublicationTransportEntry(
                    r.subject, TransportIncomplete(mark.corpus_id, mark.marker, "export-damaged")
                ),
            ),
        )
    if not _marker_agrees(r, mark):
        return PublishUnresolved(r.token, "transport-mark-corrupt")
    return _transport_and_bind(r, mark, entries)


# --- resumption --------------------------------------------------------------


def _binding_present(writer: CorpusWriter, opened: OpenedPublication) -> bool:
    address = binding_address(opened.intent.view, opened.intent.destination)
    binding_id = f"{BINDING_KIND}:{address.root}.{address.local}.{binding_uid(opened.intent.event_token)}"
    return writer._corpus.store.path_for(binding_id).exists()


def _load(op: Path, opened: OpenedPublication) -> tuple[PublishRequest, Snapshot] | RequestCorrupt:
    try:
        request = decode_request((op / "request.v1").read_bytes())
    except MalformedRecord:
        return RequestCorrupt("undecodable")
    intent = opened.intent
    if (
        request.event_token != intent.event_token
        or request.view != intent.view
        or request.destination != intent.destination
    ):
        return RequestCorrupt("intent-disagrees")
    if not (op / "selection.v1").is_file():
        return RequestCorrupt("snapshot-missing")
    try:
        snapshot = decode_snapshot((op / "selection.v1").read_bytes())
    except MalformedRecord:
        return RequestCorrupt("snapshot-undecodable")
    if snapshot.identity() != request.selection or snapshot.event_token != intent.event_token:
        return RequestCorrupt("snapshot-mismatch")
    coordination = request.pins.domains.get("coordination")
    if coordination not in PUBLISHING_COORDINATION or (coordination in ATTRIBUTING_COORDINATION) != (
        snapshot.attributions is not None
    ):
        return RequestCorrupt("snapshot-pin-disagrees")
    return request, snapshot


def resume_publish(
    writer: CorpusWriter,
    resolver: CoordinationResolver,
    *,
    event_token: str,
    operations_root: Path,
    staging_profile: ProfileSpec,
    clock: Callable[[], str],
    seam: MomentSeam,
    port: OperationPort | None = None,
    transport: Transport | None = None,
) -> PublishOutcome:
    """Resume from its request, or a remote transport mark."""
    require_publishes(writer.authority)
    reading = attempt_reading(writer, event_token, seam)
    if reading is None:
        raise ValidationRefused(f"no publish intent carries token {event_token}")
    if writer.authority.actor != reading.opened.intent.actor:
        raise ValidationRefused("a publish resumes only under its intent's actor")
    _require_transport(reading.opened.intent.destination, transport)
    op = _op_dir(Path(operations_root).resolve(), event_token)
    present = _binding_present(writer, reading.opened)
    if reading.reading == "indeterminate":
        return PublishUnresolved(event_token, "indeterminate")
    if reading.reading == "closed":
        if not present:
            assert reading.outcome is not None
            return PublishRefused(event_token, reading.outcome)
        _discard(op)
        return _published_from_disk(writer, reading.opened)
    if present:
        return PublishUnresolved(event_token, "binding-without-report")
    if _mark_nonregular(op):
        return PublishUnresolved(event_token, "transport-mark-corrupt")
    if (op / "transport.v1").is_file():
        assert transport is not None  # the seam rule above: a mark exists only for a remote intent
        return _resume_from_mark(_Remote(writer, resolver, reading.opened, op, clock, seam, port, transport))
    if not (op / "request.v1").is_file():
        return PublishUnresolved(event_token, "no-request")
    loaded = _load(op, reading.opened)
    if type(loaded) is RequestCorrupt:
        report = _refuse_publication(
            writer,
            reading.opened,
            (
                PublicationRequestEntry(
                    str(binding_address(reading.opened.intent.view, reading.opened.intent.destination)), loaded
                ),
            ),
            clock=clock,
            port=port,
        )
        return PublishRefused(event_token, outcome_type(report.entries[-1].outcome))
    request, snapshot = loaded
    if pins_of(staging_profile) != request.pins:
        raise ValidationRefused("a publish resumes only under a staging profile holding its request's pins")
    return _run(
        _Attempt(writer, resolver, reading.opened, request, snapshot, op, staging_profile, clock, seam, port, transport)
    )


def _published_from_disk(writer: CorpusWriter, opened: OpenedPublication) -> Published:
    """A done attempt's outcome, read back from its binding revision."""
    address = binding_address(opened.intent.view, opened.intent.destination)
    binding_id = f"{BINDING_KIND}:{address.root}.{address.local}.{binding_uid(opened.intent.event_token)}"
    facet = writer.read_view.get(binding_id).facets[stored.COORDINATION_FACET]
    return Published(
        opened.intent.event_token,
        facet["corpus_id"],
        facet["marker"],
        binding_uid(opened.intent.event_token),
        facet["artifact"],
    )


def pending_publishes(writer: CorpusWriter, *, operations_root: Path, seam: MomentSeam) -> tuple[str, ...]:
    """Every request under the operations root whose intent is `unfinished`,
    ascending by token."""
    root = Path(operations_root).resolve() / "publish"
    tokens: list[str] = []
    for request in sorted(root.glob("*/request.v1")) if root.is_dir() else ():
        token = request.parent.name
        reading = attempt_reading(writer, token, seam)
        if reading is not None and reading.reading == "unfinished":
            tokens.append(token)
    return tuple(tokens)
