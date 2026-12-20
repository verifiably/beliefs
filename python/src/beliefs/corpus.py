"""The write API and the read side — the one module that holds a mutable corpus.

**The capability boundary is what this module's shape is for.** A `Corpus`
structurally satisfies any read-only `Protocol` despite carrying mutation
methods, so a protocol is not a capability boundary. What is one is a concrete
facade: `ReadView` holds its `Corpus` privately and exposes exactly the read
surface — `get`, one-hop `outbound`/`inbound`, and member iteration. Every module
outside this one receives a `ReadView`, and no mutable `Corpus` is constructed or
received anywhere else. That claim is checkable by AST, which is the point: a
roster of trusted writers has a hole by construction, and a new writer reaching
the filesystem through an unrecognized primitive is simply never discovered.

**Stale-hash validation lives on the facade's node-read path.** Every fetch —
`get`, and every node a traversal resolves — recomputes the semantic hash from
the stored fields and refuses a disagreement. Iteration is deliberately *not* a
fetch: the corpus check reads through it and must **report** what it finds
rather than raise, and a check that could not survive reaching a stale node
would report nothing about the corpus beyond it.

**A live `Corpus` indexes at construction, so a raw filesystem write is
invisible to it.** Every fixture that writes bytes behind the API reconstructs a
fresh facade before asserting read behaviour — reconstruction from disk is the
recovery posture the seam names, and it is the read this module actually runs.

**Traversal is corpus-local over a `ReadView` and world-wide over a
`WorldReadView` (`world/view.py`): the same adjacencies, one truncating at the
corpus edge and the other continuing through the epoch's address map.**
"""

from __future__ import annotations

import os
import re
import secrets
import stat
import threading
from collections.abc import Callable, Collection, Iterable, Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass, replace
from datetime import datetime
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, Protocol, cast, final

from nodes.core.corpus import Corpus
from nodes.core.errors import (
    CollisionError,
    ExecutionError,
    FacetError,
    IdError,
    PlanRefusedError,
    RefError,
    UnknownKindError,
)
from nodes.core.errors import ValidationError as NodesValidationError
from nodes.core.frontmatter import node_from_markdown, node_to_markdown
from nodes.core.ids import NodeId
from nodes.core.node import Node
from nodes.core.relations import Relation
from nodes.core.structural_index import Index, ResolvedEdge
from nodes.core.write_plan import CreateOp, DeleteOp, ReplaceOp, WritePlan, WritePlanExecutor
from pydantic import ValidationError as PydanticValidationError
from pydantic_core import PydanticSerializationError
from yaml import YAMLError

from beliefs import boundary as boundary_values
from beliefs import report as report_values
from beliefs import source as source_basis_projection
from beliefs import stored
from beliefs._measurement_record import scope_projection
from beliefs.acquisition import ProducerView, ReportView, bearer_refusal, validity_refusal
from beliefs.assumptions import check_instance
from beliefs.classification_rule import RULE_FACET, RULE_KIND, rule_from_stored
from beliefs.consulted import CorpusPins
from beliefs.contract.domain import DECLARATION_FAMILIES, DomainContract, check_succession
from beliefs.coordination import (
    COORDINATION_KINDS,
    INCLUSION_KIND,
    INCLUSION_STATUSES,
    PUBLICATION_KINDS,
    VIEW_KINDS,
    CoordinationAddress,
    CoordinationRefused,
    CoordinationRevision,
    coordination_facet_malformed,
    coordination_revision,
    inclusion_address,
    inclusion_target,
    standing_tips,
    stored_id_address,
)
from beliefs.dataset import dataset_address
from beliefs.dependencies import walk as walk_measurement_dependencies
from beliefs.errors import (
    AcquisitionBoundaryRefused,
    ActorMismatch,
    AddressMapConflict,
    BasisMissing,
    BuildContended,
    BuildHold,
    BundleMemberHeld,
    CitationContractMismatch,
    CollisionRefused,
    CompositeError,
    ContractMismatch,
    CoordinationAddressOccupied,
    CoordinationHistoryMalformed,
    CoordinationKindUnsupported,
    CoordinationShapeRefused,
    CoordinationUnavailable,
    CoreferenceEndpointRefused,
    CorpusRootRefused,
    CorrectionRefused,
    DatasetAddressDisagreement,
    DeletionKindExcluded,
    DeletionTargetMissing,
    DeprecatedKeyCollision,
    EligibilityUnmet,
    FacetPayloadRefused,
    FamilyKindUnsupported,
    IdentifierMalformed,
    IdentityError,
    ImportRefused,
    InclusionTargetRefused,
    KindNotMintedHere,
    LoneSurrogate,
    MalformedRecord,
    MalformedRestriction,
    MalformedSnapshot,
    ManifestAlreadyPresent,
    ManifestMalformed,
    ManifestMissing,
    MeasurementRecordRefused,
    OperationPortMissing,
    PlanRefused,
    PortMismatch,
    PredecessorMismatch,
    PredecessorNotStanding,
    ProjectNotResolvable,
    RecordAlreadyMinted,
    RecordError,
    RegisterNotCurrent,
    RelocationTargetMissing,
    RepinRefused,
    ReservationRefused,
    ResolutionRefused,
    RetractionCycleMalformed,
    RetractionGroundsMissing,
    RetractionTargetIneligible,
    RetractionTargetUnresolvable,
    RetractionUnreadable,
    ReviseKindImmutable,
    ReviseOutsideAllowlist,
    RevisionTargetMissing,
    ScienceError,
    SemanticHashMissing,
    SemanticHashStale,
    SignatureRefused,
    SourceAddressDisagreement,
    SourceAssertionRefused,
    SupersedeIdentityUnchanged,
    UnfreezableSpec,
    UnparsedContract,
    ValidationRefused,
    VerificationTargetMismatch,
    WriteRefused,
)
from beliefs.evidence import NO_EVIDENCE, DerivationEvidence
from beliefs.facets import validate_payload
from beliefs.identity import v1
from beliefs.lineage import (
    Basis,
    LineageSnapshot,
    Producer,
    Route,
    _route_sort_key,
    effective_tag,
    resolve_ancestor,
    retire,
)
from beliefs.measurement import check_observable
from beliefs.permit import Authority
from beliefs.procedure import PROCEDURE_FACET, PROCEDURE_KIND, Procedure, SameAs, procedure_from_stored
from beliefs.profile import ProfileSpec, shipped_base
from beliefs.proxy_model import (
    PROXY_FACET,
    PROXY_KIND,
    Calibration,
    check_crosswalk,
    proxy_from_stored,
    qualify_calibration,
)
from beliefs.record import RunInput, RunValue
from beliefs.referent_mapping import MAPPING_FACET, MAPPING_KIND, mapping_from_stored
from beliefs.register import ENTRY_KINDS, REGISTER_FACET, REGISTER_KIND, AssumptionsRegister, register_from_stored
from beliefs.relation_signature import (
    ASSESSMENT_EDGE_MISMATCH,
    assessment_edges_mismatch,
    refuse_relations,
    relation_faults,
)
from beliefs.report import OperationIntent
from beliefs.reservation import (
    UNREAD,
    KindOf,
    ReservationAssignment,
    assignment_record_refusal,
    assignment_succession_refusal,
    exposure_event_refusal,
)
from beliefs.restriction import check_held_rule_scope, type_restriction_map
from beliefs.runrecord import OperationPort
from beliefs.scope_checks import held_scope_reader
from beliefs.sealed import sealed
from beliefs.source_assertion import SourceAssertion, source_assertion_refusal
from beliefs.traversal import LineageEntry, Reach, RelationEntry, Step, closure
from beliefs.view_query import _parse_coordination_query, _world_address

if TYPE_CHECKING:
    from beliefs.closure import RetractionEnumeration
    from beliefs.spec import FrozenSpec
    from beliefs.world import CorpusManifest
    from beliefs.world.view import WorldReadView

__all__ = [
    "APPEND_ONLY_KINDS",
    "CONSTRUCTION_CODES",
    "DIRECTIONS",
    "ELIGIBLE_RETRACTION_TARGET_KINDS",
    "EXCLUDED_MUTATION_KINDS",
    "CoordinationHistory",
    "CoordinationResolver",
    "CorpusWriter",
    "Finding",
    "LineageAdjacency",
    "OperationLock",
    "OperationPort",
    "ReadView",
    "RelationAdjacency",
    "SnapshotResolver",
    "coordination_history",
    "corpus_check",
    "derived_from",
    "lineage_snapshot",
    "local_retraction_enumeration",
    "retraction_standing",
    "run_value",
    "standing_in_local_view",
    "superseded_by",
]

DIRECTIONS = ("inbound", "outbound")
ELIGIBLE_RETRACTION_TARGET_KINDS = (
    "assessment",
    "retraction",
    "verification",
    "procedure",
    "referent-mapping",
    "proxy-model",
    "classification-rule",
    "assumptions-register",
    "dataset-overlap",
)
APPEND_ONLY_KINDS: tuple[str, ...] = ("exposure-event", "reservation-assignment", "dataset-overlap")
"""The world kinds minted once and never mutated in place: `delete` refuses them
(`_refuse_excluded_kind`) and `revise` admits prose changes only. Unlike
`EXCLUDED_MUTATION_KINDS` this does not bar `move` or `consolidate`."""
PROSE_REVISABLE_KINDS: tuple[str, ...] = ("proposition", *APPEND_ONLY_KINDS)
"""The world kinds whose `revise` path admits prose changes (`title`, `body`, `display`) only."""
EXCLUDED_MUTATION_KINDS: tuple[str, ...] = ("act-report", "holdings-observation", *COORDINATION_KINDS)
"""The statically excluded kinds no world-changing operation accepts:
as a `delete` target, a `move` subject, or a `consolidate` input.
`relocation.py` imports this. The table is the whole exclusion for `move` and
`consolidate`; `delete` refuses on a wider set, because `_refuse_excluded_kind`
also reads a mounted coordination resolver's profile and refuses every kind
that profile names."""
_COORDINATION_AT = re.compile(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:\d{2})")


def _publication_content_malformed(node: Node, coordination_pin: str | None) -> bool:
    """The publication kinds' closed content rule, for the audit."""
    if node.kind not in PUBLICATION_KINDS:
        return False
    from beliefs.publication import MARKER_KIND, _marker_release_malformed, publication_content_malformed

    return publication_content_malformed(node) or (
        node.kind == MARKER_KIND and _marker_release_malformed(node, coordination_pin)
    )


def _coordination_reference(value: object) -> str:
    if type(value) is not str:
        raise ValidationRefused("a coordination reference is a string")
    try:
        CoordinationAddress.parse(value)
    except ValueError as caught:
        raise ValidationRefused(str(caught)) from caught
    return value


@sealed
@final
@dataclass(frozen=True)
class Finding:
    """`nodes`' finding envelope, under a Science-owned code namespace.

    The envelope is reused and the codes are not: `nodes`' seven structural
    codes cannot express a cross-node predicate, and a kind invariant surfaces
    there as `invariant-violated` with an empty detail. `message` is
    human-facing and normative for nothing — never used for ordering, never
    compared for parity.
    """

    severity: str
    code: str
    ref: str
    detail: str
    message: str

    @property
    def sort_key(self) -> tuple[str, str, str]:
        return (self.ref, self.code, self.detail)


def validated_node(node: Node) -> Node:
    """Validate a fetched record's semantic stamp, source identifiers and correction history.

    A malformed or non-canonical stored identifier, or a malformed source history, raises `FacetPayloadRefused`.
    """
    if stored.semantic_hash_missing(node):
        raise SemanticHashMissing(
            f"{node.id}: a {node.kind!r} carries no semantic-identity stamp "
            "(semantic-hash-missing); the boundary mints every governed record stamped, "
            "so an unstamped one is a raw write that skipped even self-stamping"
        )
    if stored.semantic_hash_disagrees(node):
        raise SemanticHashStale(
            f"{node.id}: the stored semantic hash disagrees with the fields it covers "
            "(semantic-hash-stale); the node is an untrusted import, not a guaranteed mutation"
        )
    if node.kind == "source":
        try:
            stored.validate_source_identifiers(node)
        except MalformedRecord as caught:
            raise FacetPayloadRefused(f"{node.id}: {stored.SOURCE_FACET}: {caught}") from caught
        try:
            stored.validate_source_history(node)
        except MalformedRecord as caught:
            raise FacetPayloadRefused(f"{node.id}: {stored.IDENTIFIER_CORRECTION_FACET}: {caught}") from caught
    return node


@sealed
@final
class ReadView:
    """The read-only facade. Concrete, not a protocol — see the module docstring.

    Sealed and final, and built only over the exact `nodes` corpus class,
    because a `FacetRead` is a receipt for a read through
    this facade, and a subclass overriding `get`, or a view over a fabricated
    corpus object, would mint receipts for reads that never touched a corpus.
    What this does **not** authenticate is the bytes: a `Corpus` over a
    directory of forged records is a corpus (the raw-write class), and the
    audit's stamp discipline is what meets that.
    """

    def __init__(self, corpus: Corpus) -> None:
        if type(corpus) is not Corpus:
            raise MalformedRecord(
                f"a ReadView reads exactly nodes.core.corpus.Corpus, not {type(corpus).__name__}; a view over "
                "anything else would hand out records no corpus holds"
            )
        self._corpus = corpus
        self._base_pin_stamp: tuple[int, int] | None = None
        self._capture: _CapturedCheckView | None = None
        self._captured_corpus_id: str | None = None

    @classmethod
    def opened_at(cls, root: Path) -> ReadView:
        """Open a corpus root for reading alone. The mutable handle this builds
        never leaves the facade, which is what makes a read-only opener safe to
        hand to any module."""
        return cls(Corpus(Path(root)))

    def captured(self) -> ReadView:
        """Freeze this invocation's local records and manifest identity."""
        if self._capture is not None:
            return self
        self._require_base_pin()
        result = ReadView(self._corpus)
        result._captured_corpus_id = self.corpus_id
        records = tuple(n.model_copy(deep=True) for n in self.iter_stored())
        addresses = {
            ref: canonical
            for n in records
            for ref in (n.id, *n.deprecated_ids)
            if (canonical := self.resolve(ref)) is not None
        }
        result._capture = _CapturedCheckView(records, addresses=addresses)
        return result

    @property
    def corpus_id(self) -> str:
        """The readable manifest's corpus identity."""
        from beliefs.world import load_manifest

        if self._captured_corpus_id is not None:
            return self._captured_corpus_id
        return load_manifest(self._corpus.store.root).corpus_id

    # --- resolution ---------------------------------------------------------

    def resolve(self, ref: str) -> str | None:
        """The live id a ref names — through a deprecated id as `nodes`
        resolves one — or `None` when the corpus holds no such node."""
        if self._capture is not None:
            return self._capture.resolve(ref)
        uid = self._corpus.index.resolve_uid(ref)
        return None if uid is None else self._corpus.index.by_uid[uid].id

    def holds(self, ref: str) -> bool:
        return self.resolve(ref) is not None

    # --- fetching -----------------------------------------------------------

    def get(self, ref: str) -> Node:
        """Fetch one node, refusing a stale semantic hash (`semantic-hash-stale`),
        an unstamped governed kind (`semantic-hash-missing`), and a malformed
        source correction history (`FacetPayloadRefused`).

        The stale refusal is the read-side check; the missing refusal is the
        later strengthening — a governed kind is minted stamped
        without exception, so omission is statically detectable. What neither
        can see is an edit that moved the fields **and** the stamp together:
        the store compares a state against itself and has no record of what
        preceded it — the bound, inherited here rather than
        papered over.
        """
        if self._capture is not None:
            if self._capture.resolve(ref) is None:
                raise RefError(f"no node resolves ref {ref!r}")
            return self._validated(self._capture.get(ref)).model_copy(deep=True)
        self._require_base_pin()
        return self._validated(self._corpus.get(ref))

    def _require_base_pin(self) -> None:
        """A validated read judges nothing under a base the corpus does not
        pin. Construction never checks (the check would refuse the audit that
        reports the mismatch); iteration never checks."""
        path = self._corpus.store.root / "corpus.yaml"
        try:
            stamp = (path.stat().st_mtime_ns, path.stat().st_size)
        except FileNotFoundError:
            return
        if stamp == self._base_pin_stamp:
            return
        from beliefs.world import load_manifest

        pinned = load_manifest(self._corpus.store.root).profile.science_contract
        shipped = "science:" + shipped_base().base_contract_identity
        if pinned != shipped:
            raise ContractMismatch(
                f"{path}: science_contract {pinned[:20]}… is not the shipped base {shipped[:20]}…; refused, never reinterpreted"
            )
        self._base_pin_stamp = stamp

    def _captured_edges(self, ref: str, *, inbound: bool) -> list[ResolvedEdge]:
        assert self._capture is not None
        canonical = self.resolve(ref)
        if canonical is None:
            raise RefError(f"no node resolves ref {ref!r}")
        edges: list[ResolvedEdge] = []
        for node in self._capture.iter_stored():
            for relation in node.relations:
                source = self.resolve(relation.source)
                target = self.resolve(relation.target)
                if (target if inbound else source) == canonical:
                    edges.append(
                        ResolvedEdge(
                            relation.model_copy(deep=True),
                            None if source is None else self._capture.get(source).uid,
                            None if target is None else self._capture.get(target).uid,
                        )
                    )
        return edges

    def outbound(self, ref: str) -> list[ResolvedEdge]:
        return self._corpus.outbound(ref) if self._capture is None else self._captured_edges(ref, inbound=False)

    def inbound(self, ref: str) -> list[ResolvedEdge]:
        return self._corpus.inbound(ref) if self._capture is None else self._captured_edges(ref, inbound=True)

    def producers(self, dataset: str, *, aliases: tuple[str, ...] = ()) -> tuple[str, ...]:
        """Ids of every stored record holding a `produces` edge that names `dataset`
        — by its id, by an alias, or by a target that resolves to it. Dangling
        edges count: a run written before its dataset is still a producer."""
        return _producer_ids(self, dataset, aliases=aliases)

    def retraction_fold_view(self) -> ReadView:
        """The records a route-retraction fold reads: this view's own."""
        return self

    def absence_cause(self, ref: str) -> str | None:
        """A corpus-local view names no unreadable corpus."""
        return None

    def note_retractions_incomplete(self, ref: str) -> bool:
        """Every retraction this view could hold is in it: never incomplete."""
        return False

    def iter_stored(self) -> Iterator[Node]:
        """Every stored node, **unvalidated**. The corpus check's read: a
        reporting check that raised at the first stale node would report one
        finding and hide every other.

        Read from the store, not the index: `nodes` 2.0's `Corpus.all()` returns
        the members admitted at open, so a record written behind the boundary
        since then is invisible to it — and a stored record the check has not
        seen is exactly what this read exists to reach."""
        if self._capture is not None:
            yield from (n.model_copy(deep=True) for n in self._capture.iter_stored())
        else:
            yield from self._corpus.store.all_nodes()

    def live_id(self, uid: str) -> str:
        if self._capture is not None:
            return next(n.id for n in self._capture.iter_stored() if n.uid == uid)
        return self._corpus.index.by_uid[uid].id

    @staticmethod
    def _validated(node: Node) -> Node:
        return validated_node(node)


@final
class OperationLock:
    """The per-root operation lock, held either by a corpus writer or by an
    epoch build's coherent capture.

    One `threading.Condition` carries the whole state: which kind of holder has
    it, if any, and a capture generation that only ever counts up. Writers
    cooperate exactly as the bare lock made them — a writer behind a writer
    queues — but a capture is neither something to queue behind nor something
    that queues:

    - a capture arriving to any holder raises `BuildContended` at once. A build
      that waits on a corpus operation is a build that can park the whole
      writer queue behind itself, so it never waits.
    - a writer that sees a `capture` on arrival raises `BuildHold`, and so does
      a writer that wakes from the queue to find the generation moved. It never
      waits again after observing that capture.

    The generation is what makes the second refusal decidable at all: a woken
    writer cannot see a capture that has already released, only the count it
    left behind. A writer that already holds the lock is untouched by it — the
    snapshot and its comparison exist only on the not-yet-acquired path.

    All of this is in-process. Single-writer deployment across processes stays
    a stated obligation; no file lock here would make it otherwise.
    """

    __slots__ = (
        "_capture_generation",
        "_condition",
        "_holder",
        "_writer_depth",
        "_writer_owner",
    )

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._holder: Literal["writer", "capture"] | None = None
        self._capture_generation = 0
        self._writer_depth = 0
        self._writer_owner: int | None = None

    def __enter__(self) -> OperationLock:
        """Take it as a writer, queueing behind another writer but never
        behind — or across — a capture. A writer may nest on its own thread so
        a `CorpusWriter` can keep its end-to-end hold while its durable port
        takes the same root lock."""
        owner = threading.get_ident()
        with self._condition:
            if self._holder == "writer" and self._writer_owner == owner:
                self._writer_depth += 1
                return self
            if self._holder == "capture":
                raise BuildHold(
                    "a corpus operation cannot proceed: an epoch build holds this root's coherent capture (build-hold)"
                )
            snapshot = self._capture_generation
            while self._holder is not None:
                self._condition.wait()
                if self._holder == "capture" or self._capture_generation != snapshot:
                    raise BuildHold(
                        "a corpus operation cannot proceed: an epoch build's coherent capture "
                        "ran while it waited for this root's operation lock (build-hold)"
                    )
            self._holder = "writer"
            self._writer_owner = owner
            self._writer_depth = 1
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        """Release a writer's hold, refusing to release anyone else's.

        The bare `threading.Lock` this replaced raised on an unbalanced
        release, and losing that would be a regression: a writer's `__exit__`
        clearing a *capture's* hold is precisely the corruption the capture
        exists to prevent, and it would leave two holders believing they had
        the root. Nested holds release one level at a time, and only their
        owning thread may release them.
        """
        with self._condition:
            if self._holder != "writer" or self._writer_owner != threading.get_ident():
                raise RuntimeError(
                    f"operation lock released as a writer while held as {self._holder!r}: "
                    "an unbalanced release, not a state this lock can repair"
                )
            self._writer_depth -= 1
            if self._writer_depth:
                return
            self._writer_owner = None
            self._holder = None
            self._condition.notify_all()

    @contextmanager
    def capture(self) -> Iterator[None]:
        """Take it for one coherent capture, or refuse. This never waits.

        The release below carries no pairing guard, because there is no pairing
        to get wrong: it is inside this generator, reachable only past a `yield`
        that only a successful acquisition reaches. Guarding it would raise from
        a `finally` and mask whatever the build was already failing on.
        """
        with self._condition:
            if self._holder is not None:
                raise BuildContended(
                    f"an epoch build cannot capture this root: its operation lock is held as "
                    f"{self._holder!r} (build-contended); the build refuses rather than queue"
                )
            self._holder = "capture"
            self._capture_generation += 1
        try:
            yield
        finally:
            with self._condition:
                self._holder = None
                self._condition.notify_all()


@dataclass
class _Fulfillment:
    """One locked call's binding: the exact authority and port
    whose submission the routed executor commits, and the result."""

    authority: Authority
    port: OperationPort
    consumed: bool = False  # the scope's one submission attempt has been taken (guards a second)
    submitted: bool = False  # the intent was appended: from here on, a failure is post-submission
    result: tuple[str, str, str] | None = None  # (event_token, intent_digest, entry_digest)


@dataclass
class _RootState:
    lock: OperationLock
    corpus: Corpus
    view: ReadView
    executor_factory: Callable[[Path], WritePlanExecutor]
    executors: Callable[[Path], _RoutedExecutor]
    recover: Callable[[Path], None] | None
    unresolved: bool = True
    fulfilling: _Fulfillment | None = None
    depth: int = 0  # settling-hold nesting on the owning thread


def _encode_operation_intent(kind: str, event_token: str, intent_actor: str) -> bytes:
    """The one wire encoding of an operation intent. Both producers — the routed
    commit seam and `CorpusWriter._append_operation_intent` — append exactly these
    bytes, so `decode_intent` reads one shape however the entry was written."""
    intent = OperationIntent(kind, event_token, intent_actor)
    return v1.encode({"kind": intent.kind, "event_token": intent.event_token, "actor": intent.actor})


def _plan_kinds(plan: WritePlan) -> tuple[str, ...]:
    """The kinds a plan emits, from the record layout `<kind>/<slug>.md`."""
    kinds: list[str] = []
    for op in plan:
        kind, _, rest = op.path.partition("/")
        if not kind or not rest:
            raise PlanRefused(f"{op.path!r} is not a record path")
        kinds.append(kind)
    return tuple(dict.fromkeys(kinds))


@sealed
@final
@dataclass(frozen=True)
class OperationCommit:
    """What one operation write committed."""

    record: Node | None
    event_token: str
    intent_digest: str
    entry_digest: str


class _RoutedExecutor:
    """The executor the corpus holds: an implementation of the
    `execute` primitive. Ordinary submissions mark the root unresolved and
    delegate; a fulfilling scope's one submission is committed by
    `commit_fulfilling`, the inventoried seam.

    `nodes`' `Corpus.__init__` calls the executor factory before the root state
    exists, so the state is looked up lazily through `holder` at the first
    submission, never at construction.
    """

    def __init__(self, inner: WritePlanExecutor, holder: list[_RootState]) -> None:
        self._inner = inner
        self._holder = holder

    @property
    def _state(self) -> _RootState:
        (state,) = self._holder  # bound by `_root_state_for` right after the corpus is built
        return state

    def execute(self, plan: WritePlan) -> None:
        scope = self._state.fulfilling
        if scope is None:
            self._state.unresolved = True
            self._inner.execute(plan)
            return
        if scope.consumed:
            raise ScienceError("a fulfilling scope admits exactly one submission")
        scope.consumed = True
        self.commit_fulfilling(scope, plan)

    def commit_fulfilling(self, scope: _Fulfillment, plan: WritePlan) -> None:
        """The commit seam: require, preflight, intent,
        fulfilling execution — in that order and no other."""
        require_pins_agree(self._state.corpus.store.root, scope.port.profile)
        scope.authority.require("corpus-write", _plan_kinds(plan))
        try:
            scope.port.preflight(plan)
        except PlanRefusedError as caught:
            raise PlanRefused(str(caught)) from caught
        scope.submitted = True  # the refusals are behind us; the intent is the first effect
        self._state.unresolved = True
        token = secrets.token_hex(16)
        intent_digest = scope.port.append_intent(_encode_operation_intent("corpus-write", token, scope.authority.actor))
        entry_digest = scope.port.execute_fulfilling(plan, intent_digest)
        scope.result = (token, intent_digest, entry_digest)


def _routed_factory(
    executor_factory: Callable[[Path], WritePlanExecutor], holder: list[_RootState]
) -> Callable[[Path], _RoutedExecutor]:
    """The wrapped factory a root state constructs every executor from. `holder`
    is empty while `Corpus.__init__` runs and receives the state immediately
    after; the executor resolves it at its first `execute`, so construction
    never reads it."""

    def build(root: Path) -> _RoutedExecutor:
        return _RoutedExecutor(executor_factory(root), holder)

    return build


@final
class _SettlingHold:
    """`CorpusWriter._operation`: the raw root lock, plus
    settlement on entry and the `unresolved` clear on the outermost clean exit."""

    def __init__(self, writer: CorpusWriter) -> None:
        self._writer = writer
        self._lock = writer._state.lock

    def __enter__(self) -> _SettlingHold:
        self._lock.__enter__()
        state = self._writer._state
        try:
            self._writer._require_pins_agree()
            self._writer._settle()
        except BaseException:
            self._lock.__exit__(None, None, None)
            raise
        state.depth += 1
        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        state = self._writer._state
        state.depth -= 1
        try:
            if exc_type is None and state.depth == 0:
                state.unresolved = False
        finally:
            self._lock.__exit__(exc_type, exc, traceback)


class _ImportView:
    """The arriving bundle overlaid on the current local read view."""

    def __init__(self, local: ReadView, records: Sequence[Node], index: Index) -> None:
        self._local = local
        self._records = {record.uid: record for record in records}
        self._index = index

    def resolve(self, ref: str) -> str | None:
        uid = self._index.resolve_uid(ref)
        return None if uid is None else self._index.by_uid[uid].id

    def holds(self, ref: str) -> bool:
        return self.resolve(ref) is not None

    def get(self, ref: str) -> Node:
        uid = self._index.resolve_uid(ref)
        if uid in self._records:
            return self._records[uid]
        return self._local.get(ref)

    def producers(self, dataset: str, *, aliases: tuple[str, ...] = ()) -> tuple[str, ...]:
        """Ids of every stored record holding a `produces` edge that names `dataset`
        — by its id, by an alias, or by a target that resolves to it. Dangling
        edges count: a run written before its dataset is still a producer."""
        return _producer_ids(self, dataset, aliases=aliases)

    def iter_stored(self) -> Iterator[Node]:
        yield from self._local.iter_stored()
        yield from self._records.values()

    def retraction_fold_view(self) -> _ImportView:
        """The records a route-retraction fold reads: this view's own."""
        return self

    def absence_cause(self, ref: str) -> str | None:
        """A corpus-local view names no unreadable corpus."""
        return None

    def note_retractions_incomplete(self, ref: str) -> bool:
        """Every retraction this view could hold is in it: never incomplete."""
        return False


class _CheckView:
    """Unvalidated neighbours: a stale record is reported where it stands."""

    def __init__(self, view: ReadView) -> None:
        self._view = view
        self._by_id = {node.id: node for node in view.iter_stored()}

    def resolve(self, ref: str) -> str | None:
        return self._view.resolve(ref)

    def holds(self, ref: str) -> bool:
        return self.resolve(ref) is not None

    def get(self, ref: str) -> Node:
        resolved = self.resolve(ref)
        return self._by_id[resolved if resolved is not None else ref]

    def iter_stored(self) -> Iterator[Node]:
        yield from self._by_id.values()

    def producers(self, dataset: str, *, aliases: tuple[str, ...] = ()) -> tuple[str, ...]:
        return _producer_ids(self, dataset, aliases=aliases)

    def retraction_fold_view(self) -> _CheckView:
        """The records a route-retraction fold reads: this view's own."""
        return self

    def absence_cause(self, ref: str) -> str | None:
        """A corpus-local view names no unreadable corpus."""
        return None

    def note_retractions_incomplete(self, ref: str) -> bool:
        """Every retraction this view could hold is in it: never incomplete."""
        return False


class _CapturedCheckView:
    """`_CheckView`'s shape over one corpus's captured records — mapped and
    drift alike — resolving live and deprecated ids over that set and nothing
    else, so "does not resolve locally" means the capture. Classification reads
    raw records by default; strict consumers validate each fetched record."""

    def __init__(
        self, records: Sequence[Node], *, addresses: Mapping[str, str] | None = None, validate_records: bool = False
    ) -> None:
        self._validate_records = validate_records
        self._by_id = {node.id: node for node in records}
        if addresses is not None:
            self._live = dict(addresses)
            return
        self._live: dict[str, str] = {}
        for node in records:
            self._live[node.id] = node.id
            for deprecated in node.deprecated_ids:
                self._live.setdefault(deprecated, node.id)

    def resolve(self, ref: str) -> str | None:
        return self._live.get(ref)

    def holds(self, ref: str) -> bool:
        return self.resolve(ref) is not None

    def get(self, ref: str) -> Node:
        resolved = self.resolve(ref)
        node = self._by_id[resolved if resolved is not None else ref]
        return validated_node(node) if self._validate_records else node

    def iter_stored(self) -> Iterator[Node]:
        yield from self._by_id.values()

    def producers(self, dataset: str, *, aliases: tuple[str, ...] = ()) -> tuple[str, ...]:
        return _producer_ids(self, dataset, aliases=aliases)

    def retraction_fold_view(self) -> _CapturedCheckView:
        """The records a route-retraction fold reads: this view's own."""
        return self

    def absence_cause(self, ref: str) -> str | None:
        """A corpus-local view names no unreadable corpus."""
        return None

    def note_retractions_incomplete(self, ref: str) -> bool:
        """Every retraction this view could hold is in it: never incomplete."""
        return False


class MountCitations:
    """Citation reads over a session's write root and read mounts.
    A read mount opens at its first use,
    inside its own capture hold, which never queues; `close` releases every hold.
    One instance serves one refusal chain."""

    def __init__(self, own: ReadView, own_profile: ProfileSpec, read_mounts: Sequence[Path]) -> None:
        self._own = own
        self._own_profile = own_profile
        self._roots = tuple(read_mounts)
        self._opened: dict[Path, ReadView] = {}
        self._holds = ExitStack()

    def close(self) -> None:
        try:
            self._holds.close()
        finally:
            self._opened.clear()

    def _read_mount(self, root: Path) -> ReadView:
        view = self._opened.get(root)
        if view is not None:
            return view
        try:
            self._holds.enter_context(_operation_lock_for(root).capture())
        except BuildContended as exc:
            # `capture` words its refusal for an epoch build; this one is a citing write's.
            raise BuildContended(
                f"read mount {root}: a citing session write could not capture it, because its operation "
                f"lock is held (build-contended); the write refuses rather than queue, and the caller retries"
            ) from exc
        view = self._opened[root] = ReadView.opened_at(root)
        return view

    def _read_views(self) -> Iterator[tuple[Path, ReadView]]:
        for root in self._roots:
            yield root, self._read_mount(root)

    def _holders(self, ref: str, base: ReadView | _ImportView) -> list[tuple[Path | None, ReadView | _ImportView]]:
        found: list[tuple[Path | None, ReadView | _ImportView]] = [(None, base)] if base.holds(ref) else []
        found.extend((root, view) for root, view in self._read_views() if view.holds(ref))
        return found

    def _one(self, ref: str, base: ReadView | _ImportView) -> ReadView | _ImportView | None:
        """One holder, or several holding equal
        content — resolved through the write root when it holds the record, else
        the least corpus id's read mount, every read-mount holder's contract
        checked — or a refusal naming every holder; never a pick by corpus order."""
        from beliefs.world.registry import content_identity

        found = self._holders(ref, base)
        if not found:
            return None
        if len(found) > 1 and len({content_identity(view.get(ref)) for _root, view in found}) > 1:
            corpora = ", ".join(sorted(self._corpus_id(root) for root, _ in found))
            raise AddressMapConflict(
                Finding(
                    "error",
                    "duplicate-location",
                    ref,
                    corpora,
                    f"{ref}: held by corpora {corpora} with differing content; a citation never picks a holder "
                    "by corpus order",
                )
            )
        for root, _view in found:
            if root is not None:
                self._refuse_contract_mismatch(root)
        chosen = min(found, key=lambda held: "" if held[0] is None else self._corpus_id(held[0]))
        return chosen[1]

    def _corpus_id(self, root: Path | None) -> str:
        return self._own.corpus_id if root is None else self._opened[root].corpus_id

    def _refuse_contract_mismatch(self, root: Path) -> None:
        from beliefs.world import load_manifest

        pinned = load_manifest(root).profile.domains
        for namespace, identity in sorted(self._own_profile.activated_contracts.items()):
            held = pinned.get(namespace)
            if held is not None and held != f"{namespace}:{identity}":
                raise CitationContractMismatch(root, namespace, held, f"{namespace}:{identity}")

    def holder(self, ref: str) -> ReadView | None:
        return cast("ReadView | None", self._one(ref, self._own))

    def resolve(self, ref: str) -> str | None:
        view = self.holder(ref)
        return None if view is None else view.resolve(ref)

    def holds(self, ref: str) -> bool:
        return self.holder(ref) is not None

    def get(self, ref: str) -> Node:
        view = self.holder(ref)
        if view is None:
            raise RefError(f"{ref}: no session corpus holds it")
        return view.get(ref)

    def producers(self, dataset: str, *, aliases: tuple[str, ...] = ()) -> tuple[str, ...]:
        """The union over the write root and every read mount, held or
        dangling, whether or not anything holds `dataset`."""
        found = set(self._own.producers(dataset, aliases=aliases))
        for _root, view in self._read_views():
            found.update(view.producers(dataset, aliases=aliases))
        return tuple(sorted(found))

    def iter_stored(self) -> Iterator[Node]:
        yield from self._own.iter_stored()
        for _root, view in self._read_views():
            yield from view.iter_stored()

    def retraction_fold_view(self) -> _CapturedCheckView:
        """The write root and every read mount, merged under the address map's
        own classification, so a counter-retraction in one corpus reaches a
        retraction in another."""
        return _merged_capture(
            {self._own.corpus_id: self._own, **{self._corpus_id(root): view for root, view in self._read_views()}}
        )[0]

    def absence_cause(self, ref: str) -> str | None:
        """A session reads every corpus it mounts: none is unreadable."""
        return None

    def note_retractions_incomplete(self, ref: str) -> bool:
        return False

    def overlay(self, base: ReadView | _ImportView) -> _SessionOverlay:
        return _SessionOverlay(self, base)


class _SessionOverlay:
    """An import path's acquisition-boundary view: `base` (the
    overlay, or the write root) first, then the read mounts, one holder or a
    refusal; producers are the union."""

    def __init__(self, citations: MountCitations, base: ReadView | _ImportView) -> None:
        self._citations = citations
        self._base = base

    def resolve(self, ref: str) -> str | None:
        view = self._citations._one(ref, self._base)
        return None if view is None else view.resolve(ref)

    def holds(self, ref: str) -> bool:
        return self._citations._one(ref, self._base) is not None

    def get(self, ref: str) -> Node:
        view = self._citations._one(ref, self._base)
        if view is None:
            raise RefError(f"{ref}: neither the overlay nor a read mount holds it")
        return view.get(ref)

    def producers(self, dataset: str, *, aliases: tuple[str, ...] = ()) -> tuple[str, ...]:
        found = set(self._base.producers(dataset, aliases=aliases))
        for _root, view in self._citations._read_views():
            found.update(view.producers(dataset, aliases=aliases))
        return tuple(sorted(found))

    def iter_stored(self) -> Iterator[Node]:
        yield from self._base.iter_stored()
        for _root, view in self._citations._read_views():
            yield from view.iter_stored()

    def retraction_fold_view(self) -> _CapturedCheckView:
        """`base` (the overlay, or the write root) and every read mount, merged."""
        return _merged_capture(
            {
                self._citations._corpus_id(None): _CapturedCheckView(tuple(self._base.iter_stored())),
                **{self._citations._corpus_id(root): view for root, view in self._citations._read_views()},
            }
        )[0]

    def absence_cause(self, ref: str) -> str | None:
        return None

    def note_retractions_incomplete(self, ref: str) -> bool:
        return False


def _producer_ids(
    view: ReadView | _ImportView | _CheckView | _CapturedCheckView | WorldReadView,
    dataset: str,
    *,
    aliases: tuple[str, ...],
) -> tuple[str, ...]:
    """One producer-selection rule over the caller's records and resolver."""
    names = {dataset, *aliases}
    return tuple(
        sorted(
            {
                node.id
                for node in view.iter_stored()
                for relation in node.relations
                if relation.predicate == stored.PRODUCES
                and (relation.target in names or view.resolve(relation.target) == dataset)
            }
        )
    )


_ROOT_STATES: dict[str, _RootState] = {}
_OPERATION_LOCKS: dict[str, OperationLock] = {}
_ROOT_STATES_LOCK = threading.Lock()
"""One mutex over both registries, which is what keeps them one registry.

The lock a root's writers take and the lock an auditor takes must be the same
object or they serialize nothing, so the two entry points below hand out
entries of the same per-root map and `_root_state_for` takes its lock from it
rather than minting one of its own.
"""


def _operation_lock_key(root: Path) -> str:
    """The registry key and multi-root acquisition order for `root`'s operation lock."""
    return str(Path(root).resolve())


def _order_by_operation_lock(roots: Iterable[Path]) -> tuple[Path, ...]:
    """Distinct roots in operation-lock acquisition order (`_operation_lock_key`),
    keeping the first `Path` given for each resolved root."""
    by_key: dict[str, Path] = {}
    for root in roots:
        by_key.setdefault(_operation_lock_key(root), root)
    return tuple(by_key[key] for key in sorted(by_key))


def _locked_operation_lock(key: str) -> OperationLock:
    """The per-root lock, with `_ROOT_STATES_LOCK` already held."""
    lock = _OPERATION_LOCKS.get(key)
    if lock is None:
        lock = OperationLock()
        _OPERATION_LOCKS[key] = lock
    return lock


def _operation_lock_for(root: Path) -> OperationLock:
    """One root's operation lock, constructing no `Corpus`.

    Verification locks roots it does not open. `_root_state_for` cannot serve
    it: that entry point builds a `Corpus`, which reads and validates every
    node under the root — so on exactly the damaged root an audit exists to
    judge, asking for the lock would raise before the audit could say what was
    wrong. The lock is per-root state, not corpus state, so it is handed out
    without one.
    """
    with _ROOT_STATES_LOCK:
        return _locked_operation_lock(_operation_lock_key(root))


def _root_state_for(root: Path, executor_factory: Callable[[Path], WritePlanExecutor]) -> _RootState:
    resolved = Path(root).resolve()
    key = _operation_lock_key(resolved)
    with _ROOT_STATES_LOCK:
        state = _ROOT_STATES.get(key)
        if state is None:
            lock = _locked_operation_lock(key)
            holder: list[_RootState] = []
            executors = _routed_factory(executor_factory, holder)
            corpus = Corpus(resolved, executor_factory=executors)
            state = _RootState(
                lock,
                corpus,
                ReadView(corpus),
                executor_factory,
                executors,
                getattr(executor_factory, "recover", None),
            )
            holder.append(state)
            _ROOT_STATES[key] = state
        elif state.executor_factory is not executor_factory:
            raise ScienceError(f"corpus root {key!r} is already open with a different executor factory")
        return state


def mark_root_unresolved(root: Path) -> None:
    """Mark a root's shared writer state unresolved before an effect made
    outside every writer's executors — the durable operation port's intents and
    commits (beliefs-40e593). The state's index is current only for writes routed
    through it, so the next write hold recovers and rebuilds instead of
    judging against an index that never saw the commit. A root no writer has
    opened in this process has no state to mark."""
    with _ROOT_STATES_LOCK:
        state = _ROOT_STATES.get(_operation_lock_key(root))
    if state is not None:
        state.unresolved = True


CONSTRUCTION_CODES = frozenset({"parse-error", "path-mismatch", "uid-collision", "id-collision"})
"""The construction findings adopted from ``nodes`` collecting mode."""


def _collecting_view(root: Path) -> tuple[tuple[Node, ...], tuple[Finding, ...]]:
    """Return detached admitted records and sealed construction findings."""
    handle = Corpus(Path(root).resolve(), mode="collecting")
    findings = tuple(
        Finding(severity=f.severity, code=f.code, ref=f.ref, detail=f.detail, message=f.message)
        for f in handle.check()
        if f.code in CONSTRUCTION_CODES
    )
    return tuple(node.model_copy(deep=True) for node in handle.all()), tuple(
        sorted(findings, key=lambda finding: finding.sort_key)
    )


def _forget_roots_under(directory: Path) -> None:
    """Drop every registry entry — state and lock — for a root at or below `directory`.

    The registry is in-process and authoritative, and `OperationLock` states the
    single-writer obligation that makes it so: a root deleted and recreated at one path
    under a live process is outside it, and nothing here can detect one (a nodes root
    carries no identity marker, and a recreated directory may reuse its inode). Test
    harnesses do exactly that — pytest under `tmp_path_retention_policy=failed` deletes
    a passing test's directory and can hand the next test the same literal path, which
    would then be served the previous test's corpus — so the suite's conftest calls this
    at every test's teardown. It is that harness's seam, not a production entry point.
    """
    prefix = str(Path(directory).resolve())
    with _ROOT_STATES_LOCK:
        for registry in (_ROOT_STATES, _OPERATION_LOCKS):
            for key in [key for key in registry if key == prefix or key.startswith(prefix + os.sep)]:
                del registry[key]


# --- the two adjacency adapters ---------------------------------------------


class RelationView(Protocol):
    """What a relation adjacency reads of a view. `ReadView`, `WorldReadView`
    and the live capture behind `world.live` all satisfy it structurally."""

    def get(self, ref: str) -> Node: ...

    def resolve(self, ref: str) -> str | None: ...

    def inbound(self, ref: str) -> list[ResolvedEdge]: ...

    def live_id(self, uid: str) -> str: ...


class RelationAdjacency:
    """Stored relations under one predicate, in one direction.

    `directed` is **not reinterpreted**: an undirected relation is reached from
    its stored source and not from its stored target, exactly as it is stored.
    Reading it both ways would invent an edge the author did not write, and the
    fixture that pins this is why the flag is read at all.
    """

    def __init__(self, view: RelationView, predicate: str, direction: str) -> None:
        if direction not in DIRECTIONS:
            raise ValueError(f"direction {direction!r} is outside {DIRECTIONS}")
        self._view = view
        self._predicate = predicate
        self._direction = direction

    def steps(self, ref: str) -> tuple[Step, ...]:
        if self._direction == "outbound":
            return self._outbound(ref)
        return self._inbound(ref)

    def _outbound(self, ref: str) -> tuple[Step, ...]:
        node = self._view.get(ref)
        steps: list[Step] = []
        for position, relation in enumerate(node.relations):
            if relation.predicate != self._predicate or relation.source != node.id:
                continue
            steps.append(
                Step(
                    stored=relation.target,
                    resolved=self._view.resolve(relation.target),
                    entry=RelationEntry(
                        source=node.id,
                        position=position,
                        predicate=relation.predicate,
                        target=relation.target,
                    ),
                )
            )
        return tuple(steps)

    def _inbound(self, ref: str) -> tuple[Step, ...]:
        steps: list[Step] = []
        for edge in self._view.inbound(ref):
            if edge.relation.predicate != self._predicate or edge.source_uid is None:
                continue
            source_id = self._view.live_id(edge.source_uid)
            source = self._view.get(source_id)
            position = next(
                (index for index, relation in enumerate(source.relations) if relation == edge.relation),
                0,
            )
            steps.append(
                Step(
                    stored=source_id,
                    resolved=source_id,
                    entry=RelationEntry(
                        source=source_id,
                        position=position,
                        predicate=edge.relation.predicate,
                        target=edge.relation.target,
                    ),
                )
            )
        return tuple(steps)


class LineageAdjacency:
    """The stamped lineage basis, walked as a facet.

    **No predicate and no direction argument**, and that is a claim rather than
    an omission: a lineage step has neither, so a relation adapter's clauses are
    category errors here. What it can express that the relation adapter cannot
    is the difference between an unresolvable **ancestor** and an unresolvable
    **producing run** — the route's two positions, both resolution-checked,
    only one of them an edge of the closure.
    """

    def __init__(self, view: ReadView | WorldReadView | EligibilityView) -> None:
        self._view = view

    def steps(self, ref: str) -> tuple[Step, ...]:
        node = self._view.get(ref)
        steps: list[Step] = []
        for index, route in enumerate(stored.basis_routes(node)):
            run = route.get("run")
            if isinstance(run, str):
                steps.append(
                    Step(
                        stored=run,
                        resolved=self._view.resolve(run),
                        entry=LineageEntry(dataset=node.id, route=index, position="run", target=run),
                        # Checked, never followed: a producing run is not an
                        # ancestor, and walking into it would put runs in a
                        # dataset closure.
                        follow=False,
                    )
                )
            ancestor = route.get("ancestor")
            if isinstance(ancestor, str):
                steps.append(
                    Step(
                        stored=ancestor,
                        resolved=self._view.resolve(ancestor),
                        entry=LineageEntry(dataset=node.id, route=index, position="ancestor", target=ancestor),
                    )
                )
        return tuple(steps)


# --- the walks the arms run over ---------------------------------------------


def derived_from(view: ReadView | WorldReadView, dataset: str) -> Reach:
    """`derived_from` as a **view** over `produces ∘ transforms`, walked out of
    the store — stored nowhere, and no API accepts an authored ancestry list.

    One step: the runs whose `produces` edge names this dataset, and what each
    of those runs `transforms`. Independence does not read this view — it walks
    the stamped basis — and the two are allowed to disagree, which is the
    disagreement a test fixture constructs.
    """
    return closure(dataset, _DerivedFromAdjacency(view))


def superseded_by(view: ReadView | WorldReadView, ref: str) -> tuple[str, ...]:
    """The sorted, transitive successors derived from inbound `supersedes` edges."""
    return closure(ref, RelationAdjacency(view, stored.SUPERSEDES, "inbound")).reached


def retraction_standing(
    view: ReadView | WorldReadView | _ImportView | _CheckView | _CapturedCheckView,
    facets: Mapping[str, Mapping[str, object]],
) -> Mapping[str, bool]:
    """Fold validated retraction facets into standing values."""
    targets: dict[str, list[str]] = {}
    for address, facet in facets.items():
        target = cast(Mapping[str, str], facet["target"])
        if target["arm"] != "node":
            continue
        resolved = view.resolve(target["ref"])
        if resolved is not None:
            targets.setdefault(resolved, []).append(address)
    graph = {target: tuple(sorted(retractions)) for target, retractions in targets.items()}
    standing: dict[str, bool] = {}
    for target in _acyclic_postorder(graph):
        standing[target] = not any(standing[retraction] for retraction in graph.get(target, ()))
    for address in facets:
        standing.setdefault(address, True)
    return MappingProxyType(standing)


def local_retraction_enumeration(
    view: ReadView, *, counts: Callable[[str, str], bool] | None = None
) -> RetractionEnumeration:
    """Enumerate this corpus's retractions with their folded resolutions."""
    from beliefs.closure import RETRACTION_OVERTURNED, RETRACTION_UPHELD, RetractionEnumeration

    corpus_id = view.corpus_id if counts is not None else None
    facets: dict[str, Mapping[str, object]] = {}
    for node in view.iter_stored():
        if node.kind != "retraction":
            continue
        if counts is not None:
            assert corpus_id is not None
            if not counts(corpus_id, node.id):
                continue
        try:
            facets[node.id] = _validated_retraction_facet(node)
        except ScienceError as caught:
            raise RetractionUnreadable(node.id, str(caught)) from caught
    standing = retraction_standing(view, facets)
    found = tuple(sorted((ref, RETRACTION_UPHELD if standing[ref] else RETRACTION_OVERTURNED) for ref in facets))
    return RetractionEnumeration(found=found, coverage=(view.corpus_id,))


@dataclass(frozen=True)
class SnapshotStanding:
    """Which subjects a live fold finds retracted, and each subject's history:
    every snapshot-arm retraction naming it and, transitively,
    every retraction naming one of those, each with its folded resolution."""

    retracted: frozenset[str]
    history: Mapping[str, tuple[tuple[str, str], ...]]

    def __post_init__(self) -> None:
        object.__setattr__(self, "history", MappingProxyType(dict(self.history)))


def _merged_capture(
    views: Mapping[str, ReadView | _CapturedCheckView],
) -> tuple[_CapturedCheckView, Mapping[str, tuple[str, ...]]]:
    """Every holder's records as one capture, after the address map's own
    classification between holders.

    Two records of one uid under different live addresses refuse
    `AddressMapConflict("uid-corruption")`; two records of one uid whose
    content identities differ, or records of distinct uids at one live
    address, refuse `AddressMapConflict("duplicate-location")`; a retired
    address that is another record's live address, or that records of
    distinct uids claim, refuses `DeprecatedKeyCollision`. Each names the uid
    or address and every holder in capture order, never a chosen copy. The
    checks run between records of different holders only — a corpus's own
    index already enforces id uniqueness — so a one-holder caller is
    unchanged. Only records of one uid, one address and one content identity
    collapse to one, and the second value names each surviving record's
    holders in capture order.
    """
    from beliefs.world.registry import content_identity

    claims: dict[str, list[tuple[str, Node]]] = {}
    by_uid: dict[str, list[tuple[str, str]]] = {}
    retired: dict[str, dict[str, list[str]]] = {}
    for corpus_id, view in views.items():
        for node in view.iter_stored():
            claims.setdefault(node.id, []).append((corpus_id, node))
            by_uid.setdefault(node.uid, []).append((corpus_id, node.id))
            for address in node.deprecated_ids:
                retired.setdefault(address, {}).setdefault(node.uid, []).append(corpus_id)
    for uid, locations in by_uid.items():
        if len({corpus_id for corpus_id, _ in locations}) > 1 and len({address for _, address in locations}) > 1:
            raise AddressMapConflict(
                Finding(
                    severity="error",
                    code="uid-corruption",
                    ref=uid,
                    detail=f"corpus/address claims={tuple(locations)!r}",
                    message="one uid names different canonical addresses; no repair is offered",
                )
            )
    records: list[Node] = []
    holders: dict[str, tuple[str, ...]] = {}
    for address, claiming in claims.items():
        # The content identity is the fold's one per-record cost, so it is read only for an
        # address more than one holder claims; a singly-held record has nothing to agree with.
        held = [(corpus_id, node, content_identity(node) if len(claiming) > 1 else "") for corpus_id, node in claiming]
        if len({node.uid for _, node, _ in held}) > 1 or len({content for _, _, content in held}) > 1:
            raise AddressMapConflict(
                Finding(
                    severity="error",
                    code="duplicate-location",
                    ref=address,
                    detail=f"corpus/uid claims={tuple((corpus_id, node.uid) for corpus_id, node, _ in held)!r}",
                    message="one canonical address is held in multiple corpora; resolve with consolidate",
                )
            )
        records.append(held[0][1])
        holders[address] = tuple(corpus_id for corpus_id, _, _ in held)
    for address, claimants in retired.items():
        claimed: list[tuple[str, str]] = [(corpus_id, uid) for uid, ids in claimants.items() for corpus_id in ids]
        if address in holders:
            live = claims[address][0][1].uid
            claimed.extend((corpus_id, live) for corpus_id in holders[address])
        if len({uid for _, uid in claimed}) > 1 and len({corpus_id for corpus_id, _ in claimed}) > 1:
            raise DeprecatedKeyCollision(
                Finding(
                    severity="error",
                    code="deprecated-key-collision",
                    ref=address,
                    detail=f"corpus/uid claims={tuple(claimed)!r}",
                    message="a retired address answers for one record",
                )
            )
    return _CapturedCheckView(records), MappingProxyType(holders)


def snapshot_standing(
    views: Mapping[str, ReadView | _CapturedCheckView],
    subject_kind: str = "producer",
    *,
    counts: Callable[[str, str], bool] | None = None,
) -> SnapshotStanding:
    """Fold snapshot standing live, once, over the corpora a snapshot covers.

    The holders' records are merged first (`_merged_capture`, which checks
    its own well-definedness and relies on no caller), so a counter-retraction
    held apart from the retraction it counters still resolves its target, and
    one record held in several corpora is one vertex. With a
    policy, a retraction enters the fold iff `counts(h, address)` is true for
    some holder `h` of it, every holder asked so each decision is recorded. Every chain member is validated with
    the write boundary's own checks
    over the merged view before it is trusted — `retraction_standing` resolves
    a ref and nothing else, and a raw-written counter-retraction with a wrong
    content identity would otherwise restore a retracted snapshot. Retractions
    outside every chain fold from their facet alone. Each subject has one
    chain in `history`, built from the one fold.

    A caller that must be coherent hands a `_CapturedCheckView` over records
    it captured under the corpus's hold: a `ReadView` resolves through the
    index built at its open and enumerates the store as it is now, and the
    two can disagree after a write.
    """
    from beliefs.closure import RETRACTION_OVERTURNED, RETRACTION_UPHELD

    view, holders = _merged_capture(views)
    nodes: dict[str, Node] = {}
    facets: dict[str, Mapping[str, object]] = {}
    for node in view.iter_stored():
        if node.kind != "retraction":
            continue
        if counts is not None:
            decisions = [counts(corpus_id, node.id) for corpus_id in holders[node.id]]
            if not any(decisions):
                continue
        try:
            facets[node.id] = _validated_retraction_facet(node)
        except ScienceError as caught:
            raise RetractionUnreadable(node.id, str(caught)) from caught
        nodes[node.id] = node
    standing = retraction_standing(view, facets)
    # chains: snapshot-arm roots of this kind, then every retraction whose resolved node target is a member
    roots = {
        ref
        for ref, facet in facets.items()
        if cast(Mapping[str, str], facet["target"])["arm"] == "snapshot"
        and cast(Mapping[str, str], facet["target"])["subject_kind"] == subject_kind
    }
    members: set[str] = set(roots)
    grew = True
    while grew:
        grew = False
        for ref, facet in facets.items():
            target = cast(Mapping[str, str], facet["target"])
            if ref in members or target["arm"] != "node":
                continue
            if (view.resolve(target["ref"]) or target["ref"]) in members:
                members.add(ref)
                grew = True
    for ref in sorted(members):
        try:
            CorpusWriter._validated_retraction(nodes[ref])
            CorpusWriter._resolve_retraction_target(nodes[ref], view)
        except ScienceError as caught:
            raise RetractionUnreadable(ref, str(caught)) from caught
    retracted: set[str] = set()
    history: dict[str, dict[str, str]] = {}
    for root in roots:
        identity = cast(Mapping[str, str], facets[root]["target"])["subject_identity"]
        if standing[root]:
            retracted.add(identity)
        chain = history.setdefault(identity, {})
        chain[root] = RETRACTION_UPHELD if standing[root] else RETRACTION_OVERTURNED
        frontier = {root}
        while frontier:
            nxt: set[str] = set()
            for ref in members - set(chain):
                target = cast(Mapping[str, str], facets[ref]["target"])
                if target["arm"] == "node" and (view.resolve(target["ref"]) or target["ref"]) in frontier:
                    chain[ref] = RETRACTION_UPHELD if standing[ref] else RETRACTION_OVERTURNED
                    nxt.add(ref)
            frontier = nxt
    return SnapshotStanding(
        frozenset(retracted),
        {identity: tuple(sorted(chain.items())) for identity, chain in history.items()},
    )


def standing_in_local_view(view: ReadView, ref: str) -> bool:
    """Whether `ref` has no standing node-arm retraction in this corpus.

    This is deliberately non-authoritative and corpus-local. Route-arm targets
    name an embedded route, not a record, so they never subtract node standing.
    A snapshot-arm retraction is a vertex here: it names no node, and its
    retained-epoch resolution is the writer's and the world audit's.
    """
    facets: dict[str, Mapping[str, object]] = {}
    for stored_node in view.iter_stored():
        if stored_node.kind != "retraction":
            continue
        retraction = view.get(stored_node.id)
        facets[retraction.id] = CorpusWriter._validated_retraction(retraction)
        CorpusWriter._resolve_retraction_target(retraction, view)
    standing = retraction_standing(view, facets)
    return standing.get(view.resolve(ref) or ref, True)


def _acyclic_postorder(graph: dict[str, tuple[str, ...]]) -> tuple[str, ...]:
    """Return child-first order, refusing cycles with iterative DFS."""
    state: dict[str, int] = {}
    ordered: list[str] = []
    vertices = sorted(set(graph).union(retraction for retractions in graph.values() for retraction in retractions))
    for start in vertices:
        if state.get(start) is not None:
            continue
        state[start] = 1
        stack = [(start, iter(graph.get(start, ())))]
        while stack:
            target, successors = stack[-1]
            try:
                successor = next(successors)
            except StopIteration:
                state[target] = 2
                ordered.append(target)
                stack.pop()
                continue
            if state.get(successor) == 1:
                raise RetractionCycleMalformed(f"retraction graph contains a cycle through {target!r} -> {successor!r}")
            if state.get(successor) is None:
                state[successor] = 1
                stack.append((successor, iter(graph.get(successor, ()))))
    return tuple(ordered)


def _cycle_edges(graph: dict[str, tuple[str, ...]]) -> tuple[tuple[str, str], ...]:
    """Return one deterministic directed cycle, or the empty tuple."""
    state: dict[str, int] = {}
    parent: dict[str, str] = {}
    vertices = sorted(set(graph).union(child for children in graph.values() for child in children))
    for start in vertices:
        if start in state:
            continue
        state[start] = 1
        stack = [(start, iter(graph.get(start, ())))]
        while stack:
            node, children = stack[-1]
            try:
                child = next(children)
            except StopIteration:
                state[node] = 2
                stack.pop()
                continue
            if state.get(child) == 1:
                path = [node]
                while path[-1] != child:
                    path.append(parent[path[-1]])
                path.reverse()
                return tuple(sorted((*pairwise(path), (node, child))))
            if child not in state:
                parent[child] = node
                state[child] = 1
                stack.append((child, iter(graph.get(child, ()))))
    return ()


def _validated_retraction_facet(record: Node) -> dict:
    facet = record.facets.get(stored.RETRACTION_FACET)
    required = {"target", "reason", "rationale", "grounds", "actor", "event_token"}
    if not isinstance(facet, dict) or set(facet) not in (required, required | {"successor"}):
        raise MalformedRecord(f"{record.id}: malformed retraction facet")
    _validated_retraction_target(record)
    if type(facet["reason"]) is not str or facet["reason"] not in stored.RETRACTION_REASONS:
        raise MalformedRecord(f"{record.id}: malformed retraction reason")
    if type(facet["rationale"]) is not str or not facet["rationale"]:
        raise MalformedRecord(f"{record.id}: malformed retraction rationale")
    if type(facet["actor"]) is not str or not facet["actor"]:
        raise MalformedRecord(f"{record.id}: malformed retraction actor")
    if type(facet["event_token"]) is not str or not facet["event_token"]:
        raise MalformedRecord(f"{record.id}: malformed retraction event token")
    grounds = facet["grounds"]
    if not isinstance(grounds, list) or not grounds or not all(type(ground) is str and ground for ground in grounds):
        raise MalformedRecord(f"{record.id}: malformed retraction grounds")
    successor = facet.get("successor")
    if successor is not None and (type(successor) is not str or not successor):
        raise MalformedRecord(f"{record.id}: malformed retraction successor")
    return facet


def _validated_retraction_target(record: Node) -> dict:
    facet = record.facets.get(stored.RETRACTION_FACET)
    if not isinstance(facet, dict):
        raise MalformedRecord(f"{record.id}: malformed retraction facet")
    target = facet.get("target")
    if not isinstance(target, dict) or target.get("arm") not in stored.RETRACTION_TARGET_ARMS:
        raise MalformedRecord(f"{record.id}: malformed retraction target arm")
    target_fields = {
        "node": {"arm", "ref", "resolved", "content_identity"},
        "route": {"arm", "dataset", "resolved", "content_identity", "route_identity"},
        "snapshot": {"arm", "subject_kind", "subject_identity"},
    }[target["arm"]]
    if set(target) != target_fields or not all(type(target[field]) is str and target[field] for field in target):
        raise MalformedRecord(f"{record.id}: malformed retraction target")
    if target["arm"] == "snapshot":
        if target["subject_kind"] not in stored.SNAPSHOT_SUBJECT_KINDS:
            raise MalformedRecord(f"{record.id}: malformed retraction target: subject kind outside the closed set")
        if not stored._LOWER_HEX_64.fullmatch(target["subject_identity"]):
            raise MalformedRecord(f"{record.id}: malformed retraction target: subject identity is not 64 lower hex")
    return target


class _DerivedFromAdjacency:
    def __init__(self, view: ReadView | WorldReadView) -> None:
        self._view = view

    def steps(self, ref: str) -> tuple[Step, ...]:
        steps: list[Step] = []
        for producer in RelationAdjacency(self._view, stored.PRODUCES, "inbound").steps(ref):
            if producer.resolved is None:
                continue
            steps.extend(RelationAdjacency(self._view, stored.TRANSFORMS, "outbound").steps(producer.resolved))
        return tuple(steps)


def run_value(view: ReadView | WorldReadView, ref: str) -> RunValue:
    """A stored run as a value: its spec, and its role-partitioned inputs
    with each input dataset's declaration read from the dataset itself.

    Over a world view the filter is the same and the absence is reported by
    `gather`, which collects every input whose `locate` is `NotPresent`.
    """
    node = view.get(ref)
    inputs = tuple(
        RunInput(role=role, dataset=stored.dataset_declaration(view.get(target)))
        for role in stored.INPUT_ROLES
        for target in stored.inputs_of(node, role)
        if view.holds(target)
    )
    return RunValue(ref=ref, spec=stored.run_spec(node) or "", inputs=inputs)


def _live_address(view: ReadView | _ImportView | MountCitations) -> Callable[[str], str | None]:
    """A reservation record unit's identity in `view`: the live address of the record a reference names,
    through a deprecated address as the view resolves one, or None when the view holds no such record."""
    return lambda ref: view.get(ref).id if view.holds(ref) else None


def _absence_of(view: ReadView | WorldReadView | EligibilityView, ref: str) -> str | None:
    """Return the absent corpus recorded for `ref`; propagate refusals."""
    from beliefs.world.read import NotPresent
    from beliefs.world.view import WorldReadView

    if not isinstance(view, WorldReadView):
        return None
    return view.corpus_of(ref) if type(view.locate(ref)) is NotPresent else None


def lineage_snapshot(
    view: ReadView | WorldReadView | EligibilityView,
    roots: Sequence[str],
    *,
    judge: EligibilityView | None = None,
) -> LineageSnapshot:
    """Produce the snapshot from a read view.

    The inspected set is `{observed root} ∪ closure` — the union written out,
    because the walk is start-excluding and a root whose own immediate parent is
    gone must still be inspected. Nothing here decides anything: `certify` reads
    the tags, the resolutions and the producer sets this assembles.

    `judge`, when given, answers each dataset's producer set (the session's,
    or the captured world's) while `view` resolves the walk — the eligibility
    path's split; without it a corpus or world view answers both.
    """
    adjacency = LineageAdjacency(view)
    inspected: list[str] = []
    not_present: dict[str, str] = {}
    for root in roots:
        if root not in inspected:
            inspected.append(root)
        corpus_id = _absence_of(view, root)
        if corpus_id is not None:
            not_present[root] = corpus_id
            continue
        for dataset in closure(root, adjacency).reached:
            if dataset not in inspected:
                inspected.append(dataset)

    bases: dict[str, Basis] = {}
    producers: dict[str, tuple[Producer, ...]] = {}
    for dataset in inspected:
        if not view.holds(dataset):
            continue
        node = view.get(dataset)
        routes = []
        for route in stored.basis_routes(node):
            run, ancestor = str(route.get("run", "")), str(route.get("ancestor", ""))
            identity = route.get("identity")
            if identity is not None and (type(identity) is not str or not identity):
                raise MalformedRecord(f"{dataset}: a stamped basis route's identity is a non-empty string when present")
            for ref in (run, ancestor):
                corpus_id = _absence_of(view, ref)
                if corpus_id is not None:
                    not_present[ref] = corpus_id
            routes.append(
                Route(
                    dataset=dataset,
                    stored_run=run,
                    resolved_run=view.resolve(run),
                    stored_ancestor=ancestor,
                    resolved_ancestor=view.resolve(ancestor),
                    transforms=tuple(str(entry) for entry in route.get("transforms", []) or ()),
                    identity=identity,
                )
            )
        facet = stored.lineage_basis(node)
        if facet is not None and routes:
            bases[dataset] = Basis(
                tag=str(facet.get("tag", "single")),
                routes=tuple(sorted(routes, key=_route_sort_key)),
            )
        found = _producers_of(view, dataset, judge=judge)
        for producer in found:
            if producer.absent:
                not_present[producer.stored_run] = producer.absent[0]
        producers[dataset] = tuple(found)
    return LineageSnapshot(roots=tuple(roots), bases=bases, producers=producers, not_present=not_present)


def _producers_of(
    view: ReadView | WorldReadView | EligibilityView, dataset: str, *, judge: EligibilityView | None = None
) -> list[Producer]:
    """The runs holding a `produces` edge to `dataset`, with what each of them
    `transforms`. The producer set is the divergence test's input; the basis
    route is what it is compared against, and the two are separate reads on
    purpose — a build that derived one from the other could not disagree.

    With a `judge`, or over a view that is neither a corpus nor a world view,
    the producer ids are the judging view's (held or dangling, aliases
    included); a producer that does not resolve is absent when the judging view
    names the unreadable corpus that holds it, and otherwise compares as stored
    data with no transforms."""
    from beliefs.world.view import WorldReadView

    if judge is None and isinstance(view, (ReadView, WorldReadView)):
        return _stored_producers_of(view, dataset)
    producer_view = cast("EligibilityView", view if judge is None else judge)
    aliases = tuple(view.get(dataset).deprecated_ids)
    found: list[Producer] = []
    for run_ref in producer_view.producers(dataset, aliases=aliases):
        resolved = producer_view.resolve(run_ref)
        if resolved is not None:
            transforms = stored.inputs_of(producer_view.get(resolved), stored.TRANSFORMS)
            found.append(Producer(stored_run=run_ref, resolved_run=resolved, transforms=transforms))
            continue
        cause = producer_view.absence_cause(run_ref)
        found.append(
            Producer(stored_run=run_ref, resolved_run=None, transforms=(), absent=() if cause is None else (cause,))
        )
    return found


def _stored_producers_of(view: ReadView | WorldReadView, dataset: str) -> list[Producer]:
    """`_producers_of` over a corpus or world view's own inbound edges (and a
    world view's published producers)."""
    producers: list[Producer] = []
    for edge in view.inbound(dataset):
        if edge.relation.predicate != stored.PRODUCES:
            continue
        run_ref = edge.relation.source
        resolved = view.resolve(run_ref)
        transforms = () if resolved is None else stored.inputs_of(view.get(resolved), stored.TRANSFORMS)
        producers.append(Producer(stored_run=run_ref, resolved_run=resolved, transforms=transforms))
    from beliefs.world.view import WorldReadView

    if isinstance(view, WorldReadView):
        seen = {producer.stored_run for producer in producers}
        for run in view.published_producers(dataset):
            if run in seen:
                continue
            resolved = view.resolve(run)
            if resolved is not None:
                producers.append(
                    Producer(
                        stored_run=run,
                        resolved_run=resolved,
                        transforms=stored.inputs_of(view.get(resolved), stored.TRANSFORMS),
                    )
                )
                continue
            corpus_id = _absence_of(view, run)
            if corpus_id is not None:
                producers.append(Producer(stored_run=run, resolved_run=None, transforms=(), absent=(corpus_id,)))
    return producers


# --- the corpus check ---------------------------------------------------


@dataclass(frozen=True)
class EligibilityOutcome:
    """Why an `assesses` edge is inadmissible: the
    edge is `unresolved` when it rests on references the reading view does not
    hold and nothing held is valid; otherwise it is `unmet`."""

    reason: str
    unresolved: tuple[str, ...] = ()


class EligibilityView(ProducerView, Protocol):
    """What the eligibility walk reads beyond a producer view: the records a
    route-retraction fold covers, why an unresolved reference is absent, and
    whether an unreadable corpus could hold a retraction the fold missed."""

    def retraction_fold_view(self) -> ReadView | _ImportView | _CheckView | _CapturedCheckView: ...

    def absence_cause(self, ref: str) -> str | None: ...

    def note_retractions_incomplete(self, ref: str) -> bool: ...


def _fold_route_retractions(judging: EligibilityView) -> dict[str, set[str]]:
    """The route identities standing route-arm retractions retire, keyed by
    the dataset each recorded target resolved to. Every retraction the fold
    view holds is validated and resolved first, so a malformed, unresolvable
    or cyclic one raises rather than being skipped."""
    fold_view = judging.retraction_fold_view()
    facets: dict[str, Mapping[str, object]] = {}
    for stored_node in fold_view.iter_stored():
        if stored_node.kind != "retraction":
            continue
        retraction = fold_view.get(stored_node.id)
        facets[retraction.id] = CorpusWriter._validated_retraction(retraction)
        CorpusWriter._resolve_retraction_target(retraction, fold_view)
    standing = retraction_standing(fold_view, facets)
    retired: dict[str, set[str]] = {}
    for ref, facet in facets.items():
        target = cast(Mapping[str, str], facet["target"])
        if standing[ref] and target["arm"] == "route":
            dataset = target["resolved"]
            retired[dataset] = retired.get(dataset, set()) | {target["route_identity"]}
    return retired


def _dataset_standing_outcome(
    view: EligibilityView,
    dataset_ref: str,
    profile: ProfileSpec,
    *,
    judge: EligibilityView | None = None,
    reports: Callable[[str], ReportView | None] | None = None,
) -> EligibilityOutcome | None:
    """`None` when one `observes` dataset has empirical standing.

    A dataset carrying the `empirical-observation` facet, or carrying no
    lineage basis, has it directly or not at all (`validity_refusal`). A
    dataset carrying a basis and no facet inherits it from the terminal
    ancestor its complete, undiverged basis chain reaches (`resolve_ancestor`,
    the walk `certify` uses), when that ancestor has it directly. Route
    retractions are folded only when a route in the chain records an identity
    — boundary-minted routes never do — and then fail closed.
    """
    if not view.holds(dataset_ref):
        return EligibilityOutcome(f"{dataset_ref}: unresolved", (dataset_ref,))
    judging = view if judge is None else judge
    node = view.get(dataset_ref)
    if stored.EMPIRICAL_OBSERVATION_FACET in node.facets or stored.LINEAGE_BASIS_FACET not in node.facets:
        reason = validity_refusal(judging, node, profile, reports=None if reports is None else reports(dataset_ref))
        return None if reason is None else EligibilityOutcome(f"{dataset_ref}: {reason}")
    try:
        stored.validate_lineage_basis(node)
        resolved_root = view.resolve(dataset_ref) or node.id
        for reached in closure(resolved_root, LineageAdjacency(view)).reached:
            if view.holds(reached):
                stored.validate_lineage_basis(view.get(reached))
        snapshot = lineage_snapshot(view, (resolved_root,), judge=judging)
        for dataset in snapshot.bases:
            stored.validate_lineage_basis(view.get(dataset))
    except (MalformedRecord, MalformedSnapshot) as caught:
        return EligibilityOutcome(f"{dataset_ref}: lineage-basis-malformed: {caught}")
    has_route_identity = any(route.identity is not None for basis in snapshot.bases.values() for route in basis.routes)
    if has_route_identity:
        try:
            snapshot = retire(snapshot, _fold_route_retractions(judging))
        except ScienceError as caught:
            return EligibilityOutcome(f"{dataset_ref}: retraction-unreadable: {caught}")
    resolution = resolve_ancestor(snapshot, resolved_root)
    if resolution.findings:
        if (
            has_route_identity
            and resolution.findings == ("lineage-incomplete",)
            and not resolution.unresolved
            and any(effective_tag(snapshot, dataset) == "retired" for dataset in snapshot.bases)
            and judging.note_retractions_incomplete(dataset_ref)
        ):
            return EligibilityOutcome(f"{dataset_ref}: retractions-incomplete", (dataset_ref,))
        return EligibilityOutcome(f"{dataset_ref}: {', '.join(resolution.findings)}", resolution.unresolved)
    terminal = resolution.terminal
    assert terminal is not None, "a walk with no findings ends at a terminal ancestor"
    if not view.holds(terminal):
        return EligibilityOutcome(f"{dataset_ref}: lineage-incomplete", (terminal,))
    reason = validity_refusal(
        judging, view.get(terminal), profile, reports=None if reports is None else reports(terminal)
    )
    if reason is not None:
        return EligibilityOutcome(f"{dataset_ref}: {terminal}: {reason}")
    if has_route_identity and judging.note_retractions_incomplete(dataset_ref):
        return EligibilityOutcome(f"{dataset_ref}: retractions-incomplete", (dataset_ref,))
    return None


def _empirical_eligibility_outcome(
    view: EligibilityView,
    node: Node,
    profile: ProfileSpec,
    *,
    judge: EligibilityView | None = None,
    reports: Callable[[str], ReportView | None] | None = None,
) -> EligibilityOutcome | None:
    """The cross-node predicate. `view` finds the run, its datasets and their
    lineage; `judge` answers each dataset's producers (the session's); `reports`
    names the corpus holding a dataset's retrieval report.

    assessment → run → `observes` → dataset → empirical standing, held
    directly or inherited through the dataset's lineage basis
    (`_dataset_standing_outcome`). `reads` inputs never confer eligibility, in
    any quantity, and no clause of this reaches the registry compile: the kinds
    are the kernel's and the facet is the `science` base profile's own.
    """
    if not any(relation.predicate == stored.ASSESSES for relation in node.relations):
        return None
    facet = node.facets.get(stored.ASSESSMENT_FACET)
    run_ref = facet.get("run") if isinstance(facet, dict) else None
    if not isinstance(run_ref, str) or not run_ref:
        return EligibilityOutcome("the assessment names no run")
    if not view.holds(run_ref):
        searched = "the write root or any read mount" if isinstance(view, MountCitations) else "this corpus"
        return EligibilityOutcome(f"the run {run_ref!r} resolves to no node in {searched}", (run_ref,))
    run = view.get(run_ref)
    observed = stored.inputs_of(run, stored.OBSERVES)
    if not observed:
        return EligibilityOutcome(f"the run {run_ref!r} has no observes input; reads inputs never confer eligibility")
    judging = view if judge is None else judge
    reasons: list[str] = []
    unresolved: list[str] = []
    for dataset_ref in observed:
        outcome = _dataset_standing_outcome(view, dataset_ref, profile, judge=judging, reports=reports)
        if outcome is None:
            return None
        reasons.append(outcome.reason)
        unresolved.extend(outcome.unresolved)
    return EligibilityOutcome(
        f"no observes input of {run_ref!r} has empirical standing ({'; '.join(reasons)})",
        tuple(dict.fromkeys(unresolved)),
    )


class _StandingRecords:
    def __init__(self, view: EligibilityView) -> None:
        self.view = view
        fold = view.retraction_fold_view()
        facets = {n.id: CorpusWriter._validated_retraction(n) for n in fold.iter_stored() if n.kind == "retraction"}
        self.standing = retraction_standing(fold, facets)

    def holds(self, id: str) -> bool:
        return self.view.holds(id)

    def read(self, id: str) -> Node:
        if not self.holds(id):
            from beliefs.errors import DependencyNotHeld

            raise DependencyNotHeld(f"standing-unresolved: {id}")
        return self.view.get(id)

    def retraction_in_force(self, id: str) -> bool:
        return not self.standing.get(id, True)

    def observation_held(self, digest: str) -> bool:
        return any(
            n.kind == "dataset"
            and not self.retraction_in_force(n.id)
            and any(r.digest == digest for r in stored.dataset_declaration(n).resources)
            for n in self.view.retraction_fold_view().iter_stored()
        )

    def empirical_standing(self, dataset: str, profile: ProfileSpec) -> bool:
        return _dataset_standing_outcome(self.view, dataset, profile) is None

    def crosswalks(self, a: str, b: str) -> tuple[str, ...]:
        return ()


def _standing_claim(node: Node, profile: ProfileSpec):
    from beliefs.decode import claim_from_stored
    from beliefs.resolution import build_snapshot

    return claim_from_stored(node, profile=profile, snapshot=build_snapshot(readable={}))[0]


def standing_outcome(
    view: EligibilityView,
    node: Node,
    profile: ProfileSpec,
    *,
    judge: EligibilityView | None = None,
    reports: Callable[[str], ReportView | None] | None = None,
) -> EligibilityOutcome | None:
    from beliefs.dependencies import series_dependency_closure
    from beliefs.eligibility import AssessmentEligibilityReader, Eligible
    from beliefs.errors import DependencyNotHeld
    from beliefs.spec import SPEC_INPUT_ROLES
    from beliefs.standing import check_standing, check_within_model

    if node.kind not in {"proposition", "assessment"}:
        return None
    if node.kind == "proposition":
        facet = node.facets.get(stored.PROPOSITION_FACET)
        if not isinstance(facet, dict) or "within-model" not in facet.get("roles", {}):
            return None
    try:
        records = _StandingRecords(view)
        if node.kind == "proposition":
            check_within_model(_standing_claim(node, profile), profile=profile, records=records)
            return None
        if node.kind != "assessment":
            return None
        value = stored.assessment_value(node, profile=profile)
        spec_ref = stored.typed_ref("analysis-spec", value.spec)
        if not view.holds(spec_ref):
            return EligibilityOutcome(f"standing-unresolved: {spec_ref}", (spec_ref,))
        spec = stored.analysis_spec_value(view.get(spec_ref), profile=profile)
        claim = _standing_claim(records.read(value.proposition), profile)
        run = records.read(stored.typed_ref("run", value.run))
        if stored.semantic_hash_missing(run) or stored.semantic_hash_disagrees(run):
            return None  # The corpus check diagnoses this unreadable neighbour at its own ref.
        if stored.run_spec(run) != spec.identity or value.target != spec.assessed_target:
            return EligibilityOutcome("standing-route-mismatch: assessment, run and frozen spec disagree")

        def run_of(id: str) -> RunValue:
            run_node = records.read(stored.typed_ref("run", id))
            inputs = tuple(
                RunInput(role, stored.dataset_declaration(records.read(ref)))
                for role in stored.INPUT_ROLES
                for ref in stored.inputs_of(run_node, role)
            )
            return RunValue(run_node.id, stored.run_spec(run_node) or "", inputs)

        def verifications_of(id: str):
            return tuple(
                stored.verification_value(n)
                for n in view.retraction_fold_view().iter_stored()
                if n.kind == "verification"
                and not records.retraction_in_force(n.id)
                and stored.verification_value(n).assessment == id
            )

        eligibility = AssessmentEligibilityReader(records, profile, run_of, verifications_of)
        # Recompute the frozen closure, binding every calibration's actual facet.
        frozen = series_dependency_closure(
            (d.id for d in value.dependencies),
            value.target.estimand.series_graph,
            records,
            profile,
            assessment_dependency=lambda id: stored.frozen_assessment_dependency(id, records=records, profile=profile),
        )
        if frozen != value.dependencies:
            return EligibilityOutcome("standing-route-mismatch: frozen-dependency-mismatch")
        actual_inputs = {
            (role, stored.dataset_address_of(records.read(ref)))
            for role in SPEC_INPUT_ROLES
            for ref in stored.inputs_of(run, role)
        }
        if actual_inputs != {(i.role, i.dataset) for i in spec.input_roles}:
            return EligibilityOutcome("standing-route-mismatch: run inputs do not match the frozen spec")
        observed = {stored.dataset_address_of(records.read(ref)): ref for ref in stored.inputs_of(run, stored.OBSERVES)}

        def empirical(input):
            ref = observed.get(input.dataset)
            return (
                ref is not None and _dataset_standing_outcome(view, ref, profile, judge=judge, reports=reports) is None
            )

        check_standing(
            spec,
            claim,
            profile=profile,
            records=records,
            empirical=empirical,
            assessments=lambda id: isinstance(eligibility(id), Eligible),
        )
        return None
    except DependencyNotHeld as error:
        return EligibilityOutcome(f"standing-unresolved: {error}", (str(error),))
    except ScienceError as error:
        return EligibilityOutcome(f"standing-unmet: {error}")


def eligibility_outcome(
    view: EligibilityView,
    node: Node,
    profile: ProfileSpec,
    *,
    judge: EligibilityView | None = None,
    reports: Callable[[str], ReportView | None] | None = None,
) -> EligibilityOutcome | None:
    if node.kind != "assessment" and any(r.predicate == stored.ASSESSES for r in node.relations):
        return _empirical_eligibility_outcome(view, node, profile, judge=judge, reports=reports)
    facet = node.facets.get(stored.ASSESSMENT_FACET)
    if isinstance(facet, dict) and facet.get("standing") == "empirical":
        empirical = _empirical_eligibility_outcome(view, node, profile, judge=judge, reports=reports)
        if empirical is not None:
            return empirical
    return standing_outcome(view, node, profile, judge=judge, reports=reports)


def eligibility_refusal(
    view: ReadView | _ImportView | _CheckView | _CapturedCheckView | MountCitations,
    node: Node,
    profile: ProfileSpec,
    *,
    judge: EligibilityView | None = None,
    reports: Callable[[str], ReportView | None] | None = None,
) -> str | None:
    """`eligibility_outcome`'s reason alone: the write boundary's and frozen callers' form."""
    outcome = eligibility_outcome(view, node, profile, judge=judge, reports=reports)
    return None if outcome is None else outcome.reason


def corpus_check(view: ReadView, profile: ProfileSpec) -> tuple[Finding, ...]:
    """The profile-level check, reported and never raised.

    Files are canonical and hand-editable, so a node can reach the store without
    passing the write boundary. What this reports is what such a node can be
    caught by: stamp faults, unsupported `assesses` edges, and the corpus-local
    family faults this module can resolve. What it is silent on is a raw write
    that is **self-consistent** — the hash agrees because the writer computed
    it, and nothing structural is wrong because nothing is. That silence is
    a bound of this check: it cannot see a node that is consistent with itself. Snapshot-arm retractions are checked
    for shape and eligibility only; retained-ness needs the world and is
    `audit_world`'s.
    """
    findings: list[Finding] = []
    manifest_path = view._corpus.store.root / "corpus.yaml"
    if manifest_path.exists() or manifest_path.is_symlink():
        from beliefs.world import load_manifest

        try:
            load_manifest(view._corpus.store.root)
        except ManifestMalformed as refused:
            findings.append(
                Finding(
                    severity="error",
                    code="manifest-malformed",
                    ref="corpus.yaml",
                    detail=str(refused),
                    message=str(refused),
                )
            )
        except ManifestMissing as refused:
            findings.append(Finding("error", "manifest-malformed", "corpus.yaml", str(refused), str(refused)))
    scope, detail, disagreeing = profile_mismatch(view._corpus.store.root, profile)
    if scope != "none":
        findings.append(Finding("error", "profile-mismatch", "corpus.yaml", scope, detail))
    if scope in ("base", "malformed"):
        return tuple(findings)
    findings.extend(_record_findings(_CheckView(view), profile, scope, disagreeing))
    return tuple(sorted(findings, key=lambda finding: finding.sort_key))


class _EligibilityReader(Protocol):
    def eligibility(self, node: Node, profile: ProfileSpec) -> EligibilityOutcome | None: ...


ELIGIBILITY_CODES = frozenset({"eligibility-unmet", "eligibility-unresolved", "standing-unmet", "standing-unresolved"})


_WHOLE_READERS: Mapping[str, tuple[str, Callable[[Node], object]]] = MappingProxyType(
    {
        "dataset-overlap": ("dataset-overlap", stored.dataset_overlap_value),
        "source-assertion": (stored.SOURCE_ASSERTION_FACET, stored.source_assertion_value),
        "exposure-event": (stored.EXPOSURE_EVENT_FACET, stored.exposure_event_value),
        "reservation-assignment": (stored.RESERVATION_ASSIGNMENT_FACET, stored.reservation_assignment_value),
        REGISTER_KIND: (REGISTER_FACET, register_from_stored),
        PROCEDURE_KIND: (PROCEDURE_FACET, procedure_from_stored),
        MAPPING_KIND: (MAPPING_FACET, mapping_from_stored),
        PROXY_KIND: (PROXY_FACET, proxy_from_stored),
        RULE_KIND: (RULE_FACET, rule_from_stored),
    }
)
"""The reader-shaped facets `validate_payload` skips, read whole by `corpus_check` instead: a facet
its reader refuses is `facet-payload-malformed`, and nothing below the classification reads it again."""


def _domain_pins(profile: ProfileSpec) -> dict[str, str]:
    """Namespace → pinned content identity for every activated **domain**
    contract: the coordination contract is activated too, and owes no register."""
    return {
        namespace: identity
        for namespace, identity in profile.activated_contracts.items()
        if namespace != "coordination"
    }


def _record_findings(
    check: _CheckView | _CapturedCheckView,
    profile: ProfileSpec,
    scope: MismatchScope,
    disagreeing: frozenset[str],
    *,
    citations: _EligibilityReader | None = None,
) -> list[Finding]:
    findings: list[Finding] = []
    unread: list[str] = []
    judge_namespaced = scope == "none"
    withhold_coordination = "coordination" in disagreeing
    base_kinds = shipped_base().kinds
    bearer_or_retrieval: dict[tuple[str, str], set[str]] = {}
    retraction_targets: dict[str, list[str]] = {}
    coordination_revisions: dict[CoordinationAddress, list[CoordinationRevision]] = {}
    for node in check.iter_stored():
        if withhold_coordination and node.kind not in base_kinds:
            continue
        coordination_valid = True
        if not withhold_coordination and stored.COORDINATION_FACET in node.facets:
            if coordination_facet_malformed(
                node, shared_view_kinds=profile.coordination_shared_view_kinds
            ) or _publication_content_malformed(
                node,
                ("coordination:" + profile.activated_contracts["coordination"])
                if "coordination" in profile.activated_contracts
                else None,
            ):
                findings.append(
                    Finding(
                        severity="error",
                        code="coordination-facet-malformed",
                        ref=node.id,
                        detail=stored.COORDINATION_FACET,
                        message=f"{node.id}: the coordination facet is malformed",
                    )
                )
                coordination_valid = False
            else:
                revision = coordination_revision(node, shared_view_kinds=profile.coordination_shared_view_kinds)
                coordination_revisions.setdefault(revision.address, []).append(revision)
        base_valid = True
        if stored.semantic_hash_missing(node):
            base_valid = False
            findings.append(
                Finding(
                    severity="error",
                    code="semantic-hash-missing",
                    ref=node.id,
                    detail="unstamped",
                    message=f"{node.id}: a {node.kind!r} carries no semantic-identity stamp",
                )
            )
        try:
            if stored.semantic_hash_disagrees(node):
                base_valid = False
                findings.append(
                    Finding(
                        severity="error",
                        code="semantic-hash-stale",
                        ref=node.id,
                        detail="mismatch",
                        message=f"{node.id}: the stored semantic hash disagrees with the fields it covers",
                    )
                )
        except (IdentityError, MalformedRecord) as refused:
            base_valid = False
            findings.append(
                Finding(
                    severity="error",
                    code="semantic-hash-stale",
                    ref=node.id,
                    detail="unencodable",
                    message=f"{node.id}: the covered fields do not encode, so no hash can be recomputed: {refused}",
                )
            )
        for violation in profile.document_violations(node):
            if violation.code == "unknown-kind":
                findings.append(Finding("error", "kind-unknown", node.id, node.kind, violation.message))
            elif violation.code in ("facet-missing", "facet-unexpected"):
                if "/" in violation.detail and not judge_namespaced:
                    continue
                findings.append(Finding("error", violation.code, node.id, violation.detail, violation.message))
        for key, payload in node.facets.items():
            facet = profile.facets.get(key)
            if facet is None or ("/" in key and not judge_namespaced):
                continue
            try:
                validate_payload(facet, payload, where=node.id)
            except FacetPayloadRefused as refused:
                findings.append(Finding("error", "facet-payload-malformed", node.id, key, str(refused)))
        if node.kind == "source":
            try:
                stored.validate_source_identifiers(node)
            except MalformedRecord as refused:
                base_valid = False
                findings.append(Finding("error", "facet-payload-malformed", node.id, stored.SOURCE_FACET, str(refused)))
            try:
                stored.validate_source_history(node)
            except MalformedRecord as refused:
                base_valid = False
                findings.append(
                    Finding(
                        "error",
                        "facet-payload-malformed",
                        node.id,
                        stored.IDENTIFIER_CORRECTION_FACET,
                        str(refused),
                    )
                )
        if node.kind in _WHOLE_READERS:
            facet_key, read = _WHOLE_READERS[node.kind]
            try:
                read(node)
            except MalformedRecord as refused:
                base_valid = False
                findings.append(Finding("error", "facet-payload-malformed", node.id, facet_key, str(refused)))
        if node.kind == "dataset" and stored.EMPIRICAL_OBSERVATION_FACET in node.facets:
            reason = validity_refusal(check, node, profile)
            if reason is not None and not reason.startswith("facet-payload-malformed"):
                finding_reasons = bearer_or_retrieval.setdefault((reason.split(":", 1)[0], node.id), set())
                finding_reasons.add(reason)
        for relation in node.relations:
            if relation.predicate == stored.PRODUCES:
                target = check.resolve(relation.target)
                if target is not None and stored.EMPIRICAL_OBSERVATION_FACET in check.get(target).facets:
                    finding_reasons = bearer_or_retrieval.setdefault(("facet-bearer-produced", target), set())
                    finding_reasons.add(f"produced by {node.id}")
        for fault in relation_faults(node, profile):
            findings.append(
                Finding(
                    severity="error",
                    code=f"relation-{fault.reason}",
                    ref=node.id,
                    detail=f"{fault.source} {fault.predicate} {fault.target}",
                    message=f"{node.id}: {fault.reason}: {fault.source} {fault.predicate} {fault.target}",
                )
            )
        if assessment_edges_mismatch(node):
            findings.append(
                Finding(
                    severity="error",
                    code=ASSESSMENT_EDGE_MISMATCH,
                    ref=node.id,
                    detail=stored.ASSESSMENT_FACET,
                    message=f"{node.id}: assessment edges do not mirror its assessment facet",
                )
            )
        if not base_valid or not coordination_valid:
            unread.append(node.id)
            continue
        if stored.display_facet_malformed(node):
            findings.append(
                Finding(
                    severity="error",
                    code="display-malformed",
                    ref=node.id,
                    detail="display",
                    message=f"{node.id}: the display facet is not its exact one-field shape",
                )
            )
        for relation in node.relations:
            if (
                relation.predicate == stored.SUPERSEDES
                and (withhold_coordination or stored.COORDINATION_FACET not in node.facets)
                and not check.holds(relation.target)
            ):
                findings.append(
                    Finding(
                        severity="error",
                        code="supersession-target-missing",
                        ref=node.id,
                        detail=relation.target,
                        message=f"{node.id}: supersedes target {relation.target!r} does not resolve locally",
                    )
                )
        if node.kind == "retraction":
            try:
                target = CorpusWriter._validated_retraction(node)["target"]
            except ScienceError as refused:
                findings.append(
                    Finding(
                        severity="error",
                        code="retraction-target-invalid",
                        ref=node.id,
                        detail="shape",
                        message=str(refused),
                    )
                )
            else:
                try:
                    CorpusWriter._resolve_retraction_target(node, check)
                except ScienceError as refused:
                    findings.append(
                        Finding(
                            severity="error",
                            code="retraction-target-invalid",
                            ref=node.id,
                            detail="target",
                            message=str(refused),
                        )
                    )
                else:
                    if target["arm"] == "node":
                        resolved = check.resolve(target["ref"])
                        assert resolved is not None
                        retraction_targets.setdefault(resolved, []).append(node.id)
        outcome = (
            eligibility_outcome(check, node, profile) if citations is None else citations.eligibility(node, profile)
        )
        if outcome is not None and outcome.unresolved:
            findings.append(
                Finding(
                    severity="warning",
                    code="standing-unresolved" if outcome.reason.startswith("standing-") else "eligibility-unresolved",
                    ref=node.id,
                    detail=", ".join(outcome.unresolved),
                    message=f"{node.id}: eligibility rests on {', '.join(outcome.unresolved)}, which this read does not hold; audit_world judges it",
                )
            )
        elif outcome is not None:
            reason = outcome.reason
            if node.kind == "proposition":
                findings.append(Finding("error", "standing-unmet", node.id, "within-model", reason))
            for relation in node.relations:
                if relation.predicate == stored.ASSESSES:
                    findings.append(
                        Finding(
                            severity="error",
                            code="standing-unmet"
                            if outcome.reason.startswith(("standing-", "calibration-"))
                            else "eligibility-unmet",
                            ref=node.id,
                            detail=relation.target,
                            message=f"{node.id}: assesses {relation.target!r} but {reason}",
                        )
                    )
    for (code, ref), reasons in bearer_or_retrieval.items():
        detail = "; ".join(sorted(reasons))
        findings.append(Finding("error", code, ref, detail, detail))
    graph = {target: tuple(sorted(retractions)) for target, retractions in retraction_targets.items()}
    try:
        _acyclic_postorder(graph)
    except RetractionCycleMalformed as refused:
        findings.append(
            Finding(
                severity="error",
                code="retraction-cycle",
                ref="corpus",
                detail=str(refused),
                message=str(refused),
            )
        )
    findings.extend(_register_findings(check, profile, unread=frozenset(unread), disagreeing=disagreeing))
    for address, revisions in coordination_revisions.items():
        if revisions and not standing_tips(revisions):
            findings.append(
                Finding(
                    severity="error",
                    code="coordination-supersession-cycle",
                    ref=str(address),
                    detail=",".join(sorted(revision.node.uid for revision in revisions)),
                    message=f"{address}: coordination supersession graph has no standing tip",
                )
            )
    return findings


def _register_findings(
    check: _CheckView | _CapturedCheckView,
    profile: ProfileSpec,
    *,
    unread: frozenset[str] = frozenset(),
    disagreeing: frozenset[str] = frozenset(),
) -> tuple[Finding, ...]:
    """The register hygiene report (design §9.2, §6.5): reported, never refused.

    Registers and specs are read in one pass. A record `unread` names was
    classified malformed above and is not read again, except that every
    register's raw entry keys are scanned for a kind tag outside `ENTRY_KINDS`,
    which its reader refuses before any typed value exists. A namespace in
    `disagreeing` has no single pin to compare against (`profile-mismatch`
    reports it), so it gets no `register-stale`, no `register-missing` and no
    declaration check of entry keys; the kind-tag scan and the bridging check
    read no pin and still run for it."""
    pins = {
        namespace: identity for namespace, identity in _domain_pins(profile).items() if namespace not in disagreeing
    }
    findings: list[Finding] = []
    registers: dict[str, AssumptionsRegister] = {}
    specs: list[tuple[str, FrozenSpec]] = []
    for node in check.iter_stored():
        if node.kind == REGISTER_KIND:
            findings.extend(_unknown_entry_tags(node))
            if node.id in unread:
                continue
            try:
                registers[node.id] = register_from_stored(node)
            except MalformedRecord:
                continue  # `facet-payload-malformed`, reported by the whole-reader pass
        elif node.kind == "analysis-spec" and node.id not in unread:
            try:
                specs.append((node.id, stored.analysis_spec_value(node, profile=profile)))
            except RecordError:
                continue  # the audit's `derivation-malformed` / `spec-pre-grammar`
    findings.extend(_registers_report(registers, pins, profile))
    for spec_id, spec in specs:
        findings.extend(_bridging_findings(check, spec_id, spec, registers, profile))
    return tuple(findings)


def _unknown_entry_tags(node: Node) -> tuple[Finding, ...]:
    facet = node.facets.get(REGISTER_FACET)
    entries = facet.get("entries") if isinstance(facet, dict) else None
    if not isinstance(entries, dict):
        return ()
    return tuple(
        Finding(
            "error",
            "register-entry-unknown",
            node.id,
            key,
            f"{node.id}: entry {key!r} has no kind tag"
            if ":" not in key
            else f"{node.id}: entry {key!r} names kind {key.partition(':')[0]!r}, not one of {', '.join(ENTRY_KINDS)}",
        )
        for key in sorted(key for key in entries if isinstance(key, str))
        if ":" not in key or key.partition(":")[0] not in ENTRY_KINDS
    )


def _register_chain_ends(registers: Mapping[str, AssumptionsRegister]) -> tuple[str, ...]:
    """The registers compared to the pin: every chain head (a register no held
    register of the same namespace names as `previous`), then every member of a cycle no head reaches.
    One walk down `previous` from each head with a visited set; a `previous` that
    is not held ends its chain. Every register off a head's walk lies on a
    cycle, since each names at most one predecessor (Review Focus 3)."""
    predecessors = {
        identity: register.previous
        for identity, register in registers.items()
        if register.previous is not None
        and register.previous in registers
        and registers[register.previous].describes.partition(":")[0] == register.describes.partition(":")[0]
    }
    named = set(predecessors.values())
    heads = tuple(sorted(identity for identity in registers if identity not in named))
    visited: dict[str, None] = {}
    for head in heads:
        current: str | None = head
        while current is not None and current in registers and current not in visited:
            visited[current] = None
            current = predecessors.get(current)
    return heads + tuple(sorted(identity for identity in registers if identity not in visited))


_REGISTER_PROFILE_TABLES: Mapping[str, str] = MappingProxyType(
    {kind: attr for kind, attr in DECLARATION_FAMILIES if kind not in {"estimand", "measurement", "aspect"}}
)
"""Each ordinary entry kind's compiled table on `ProfileSpec`, keyed `<namespace>/<name>`."""


def _registers_report(
    registers: Mapping[str, AssumptionsRegister], pins: Mapping[str, str], profile: ProfileSpec
) -> list[Finding]:
    """`register-stale`, `register-missing` and the declaration half of
    `register-entry-unknown` over decoded registers keyed by id."""
    findings: list[Finding] = []
    for identity in _register_chain_ends(registers):
        namespace, _, described = registers[identity].describes.partition(":")
        if namespace in pins and described != pins[namespace]:
            findings.append(
                Finding(
                    "warning",
                    "register-stale",
                    identity,
                    namespace,
                    f"{identity}: describes {namespace!r} at {described[:12]}…, and the manifest pins "
                    f"{pins[namespace][:12]}…; a contract successor needs a new register revision",
                )
            )
    described_namespaces = {register.describes.partition(":")[0] for register in registers.values()}
    for namespace in sorted(pins):
        if namespace not in described_namespaces:
            findings.append(
                Finding(
                    "warning",
                    "register-missing",
                    "corpus.yaml",
                    namespace,
                    f"activated contract {namespace!r} has no assumptions register in this corpus",
                )
            )
    for identity, register in sorted(registers.items()):
        namespace, _, described = register.describes.partition(":")
        if pins.get(namespace) != described:
            continue  # the contract its keys name is not this profile's: `register-stale` alone
        for key in register.entries:
            kind, _, term = key.partition(":")
            if kind == "measurement":
                declared = any(
                    row.contract == namespace and row.sort == term for row in profile._measurement_declarations
                )
            elif kind == "aspect":
                declared = any(
                    row.contract == namespace and term in row.aspect_sorts for row in profile._aspect_declarations
                )
            elif kind == "estimand":
                target_kind, _, target_term = term.partition(":")
                estimand_decl = profile.estimands.get(term)
                declared = (
                    target_kind in {"instantiation", "bridge"}
                    and target_term.partition("/")[0] == namespace
                    and estimand_decl is not None
                    and estimand_decl.contract == namespace
                )
            else:
                table: Mapping[str, object] = getattr(profile, _REGISTER_PROFILE_TABLES[kind])
                declared = term.partition("/")[0] == namespace and term in table
            if not declared:
                findings.append(
                    Finding(
                        "error",
                        "register-entry-unknown",
                        identity,
                        key,
                        f"{identity}: no {kind} {term!r} is declared in the described contract {namespace!r}",
                    )
                )
    return findings


def _bridging_findings(
    check: _CheckView | _CapturedCheckView,
    spec_id: str,
    spec: FrozenSpec,
    registers: Mapping[str, AssumptionsRegister],
    profile: ProfileSpec,
) -> tuple[Finding, ...]:
    """`bridging-register-uncited` (§6.5): a spec targeting a proposition whose
    operator is a bridge cites no register revision carrying `bridge:<operator>`.
    An entry for an instantiation or template of the same name does not count."""
    target = check.resolve(spec.target)
    if target is None or check.get(target).kind != "proposition":
        return ()
    claim = check.get(target).facets.get(stored.PROPOSITION_FACET)
    operator = claim.get("operator") if isinstance(claim, dict) else None
    if not isinstance(operator, str) or operator not in profile.bridges:
        return ()
    entry = f"bridge:{operator}"
    if any(cited in registers and entry in registers[cited].entries for cited in spec.registers):
        return ()
    return (
        Finding(
            "warning",
            "bridging-register-uncited",
            target,
            spec_id,
            f"{target}: {spec_id} targets this claim over bridge {operator!r} and cites no register "
            f"revision carrying {entry!r}",
        ),
    )


class SnapshotResolver(Protocol):
    """What a writer needs to resolve a snapshot-arm target: the
    world's retained subjects of one kind, each with its covered corpus ids."""

    def retained(self, subject_kind: str) -> Mapping[str, tuple[str, ...]]: ...


@final
class CoordinationResolver:
    def __init__(self, mounts: Mapping[Path, ProfileSpec]) -> None:
        checked: dict[Path, ProfileSpec] = {}
        for root, profile in mounts.items():
            resolved = Path(root).resolve()
            if resolved in checked:
                raise ValueError(f"coordination root {resolved} is mounted more than once")
            if not isinstance(profile, ProfileSpec):
                raise TypeError("coordination mounts require compiled ProfileSpec values")
            from beliefs.world import load_manifest

            manifest = load_manifest(resolved)
            expected = CorpusPins(
                "science:" + profile.base_contract_identity,
                {namespace: f"{namespace}:{identity}" for namespace, identity in profile.activated_contracts.items()},
            )
            if manifest.profile != expected:
                raise ContractMismatch(f"{resolved}: mounted manifest pins do not match the supplied profile")
            checked[resolved] = profile
        self._mounts = MappingProxyType(dict(sorted(checked.items(), key=lambda item: str(item[0]))))

    def profile(self, root: Path) -> ProfileSpec | None:
        return self._mounts.get(Path(root).resolve())

    def mounted(self) -> Mapping[Path, str]:
        """Each mounted root and its corpus id, in the resolver's path order."""
        from beliefs.world import load_manifest

        return MappingProxyType({root: load_manifest(root).corpus_id for root in self._mounts})

    def _history(self) -> CoordinationHistory:
        _require_distinct_corpus_ids(self.mounted())
        return coordination_history(
            (root, profile, ReadView.opened_at(root).iter_stored()) for root, profile in self._mounts.items()
        )

    def revision(self, uid: str) -> Node | None:
        found = self.revision_record(uid)
        return None if found is None else found.node

    def revision_record(self, uid: str) -> CoordinationRevision | None:
        """The revision `uid` decoded under its holder's pin; a damaged record refuses."""
        return self._history().revision_record(uid)

    def occupied(self, address: CoordinationAddress) -> bool:
        """Whether a genesis at `address` would meet mounted history of any kind: a root
        address is occupied by anything held under that root."""
        return self._history().occupied(address)

    def tips(self, address: CoordinationAddress) -> tuple[CoordinationRevision, ...]:
        return self._history().tips(address)

    def resolve(self, address: CoordinationAddress) -> Node | CoordinationRefused | None:
        return self._history().resolve(address)

    def standing(
        self, kind: str, *, project: CoordinationAddress | None = None
    ) -> Mapping[CoordinationAddress, Node | CoordinationRefused | None]:
        """Every address of `kind` over exactly these mounts, optionally within one
        project, in address order, each with what `resolve` returns for it: its tip,
        `divergent-view` with its tips, or None when no revision stands. Names are
        content the kernel never consults; a caller matches them over this. A damaged
        record of `kind` within the scope refuses the whole inventory."""
        if kind not in COORDINATION_KINDS:
            raise ValueError(f"{kind!r} is not a coordination kind")
        if project is not None and project != CoordinationAddress(project.root):
            raise ValueError(f"{project} is not an unpinned project address")
        return self._history().standing(kind, project)


def _require_distinct_corpus_ids(corpus_ids: Mapping[Path, str]) -> None:
    """Refuse two paths claiming the same corpus before combining their records."""
    carriers: dict[str, Path] = {}
    for root, corpus_id in corpus_ids.items():
        previous = carriers.get(corpus_id)
        if previous is not None:
            raise ResolutionRefused(f"{corpus_id}: both {previous} and {root} claim this corpus")
        carriers[corpus_id] = root


def coordination_history(holdings: Iterable[tuple[Path, ProfileSpec, Iterable[Node]]]) -> CoordinationHistory:
    """Every coordination revision over these mounts, each decoded under its holder's own
    pin, with every record that cannot be decoded or that contradicts another kept as a
    defect of the addresses it names, never skipped."""
    by_uid: dict[str, CoordinationRevision] = {}
    holders: dict[str, list[Path]] = {}
    defects: list[_CoordinationDefect] = []
    for root, profile, records in holdings:
        for node in records:
            # by kind, never by facet: world and coordination kinds are disjoint, and a
            # coordination record that lost its facet must still damage its history
            if node.kind not in COORDINATION_KINDS:
                continue
            if node.kind not in profile.coordination_kinds:
                defects.append(
                    _CoordinationDefect.of_record(
                        root, node, f"{node.id}: the holder's coordination pin does not declare a {node.kind}"
                    )
                )
                continue
            try:
                revision = coordination_revision(node, shared_view_kinds=profile.coordination_shared_view_kinds)
            except MalformedRecord as refused:
                defects.append(_CoordinationDefect.of_record(root, node, str(refused)))
                continue
            previous = by_uid.get(node.uid)
            if previous is not None and previous.node != node:
                defects.append(
                    _CoordinationDefect(
                        root,
                        node.id,
                        node.uid,
                        frozenset({node.kind, previous.node.kind}),
                        frozenset({revision.address, previous.address}),
                        f"coordination revision {node.uid} has unequal stored copies",
                    )
                )
                continue
            by_uid[node.uid] = revision
            holders.setdefault(node.uid, []).append(root)
    revisions = tuple(sorted(by_uid.values(), key=lambda revision: (str(revision.address), revision.node.uid)))
    at_address: dict[CoordinationAddress, list[CoordinationRevision]] = {}
    for revision in revisions:
        at_address.setdefault(revision.address, []).append(revision)
    for address, found in at_address.items():
        kinds = {revision.node.kind for revision in found}
        targets = {inclusion_target(revision) for revision in found if revision.node.kind == INCLUSION_KIND}
        if len(targets) > 1:
            odd = next(revision for revision in found if inclusion_target(revision) != inclusion_target(found[0]))
            defects.append(
                _CoordinationDefect(
                    holders[odd.node.uid][0],
                    odd.node.id,
                    odd.node.uid,
                    frozenset({INCLUSION_KIND}),
                    frozenset({address}),
                    f"{address}: inclusion revisions at one pair address name different targets "
                    f"{sorted(str(target) for target in targets)}",
                )
            )
        if len(kinds) > 1:
            first = found[0].node.kind
            odd = next(revision for revision in found if revision.node.kind != first)
            defects.append(
                _CoordinationDefect(
                    holders[odd.node.uid][0],
                    odd.node.id,
                    odd.node.uid,
                    frozenset(kinds),
                    frozenset({address}),
                    f"{address}: coordination revisions disagree on kind {sorted(kinds)}",
                )
            )
    frozen_holders = MappingProxyType({uid: tuple(roots) for uid, roots in holders.items()})
    return CoordinationHistory(revisions, frozen_holders, tuple(defects))


@final
@dataclass(frozen=True)
class _CoordinationDefect:
    holder: Path
    record: str
    uid: str
    kinds: frozenset[str]
    addresses: frozenset[CoordinationAddress]
    """The histories the record damages: those its own id and its supersedes edges name."""
    detail: str

    @classmethod
    def of_record(cls, holder: Path, node: Node, detail: str) -> _CoordinationDefect:
        named = {stored_id_address(node.id)} | {
            stored_id_address(relation.target) for relation in node.relations if relation.predicate == stored.SUPERSEDES
        }
        return cls(
            holder, node.id, node.uid, frozenset({node.kind}), frozenset(a for a in named if a is not None), detail
        )

    def error(self) -> CoordinationHistoryMalformed:
        return CoordinationHistoryMalformed(
            f"{self.holder}: {self.record}: {self.detail}", holder=self.holder, record=self.record
        )


@final
@dataclass(frozen=True)
class CoordinationHistory:
    revisions: tuple[CoordinationRevision, ...]
    holders: Mapping[str, tuple[Path, ...]]
    defects: tuple[_CoordinationDefect, ...]

    @staticmethod
    def _require_sound(defects: Sequence[_CoordinationDefect]) -> None:
        if defects:
            raise min(defects, key=lambda defect: (str(defect.holder), defect.record)).error()

    def revision_record(self, uid: str) -> CoordinationRevision | None:
        self._require_sound([defect for defect in self.defects if defect.uid == uid])
        return next((revision for revision in self.revisions if revision.node.uid == uid), None)

    def _at_address(self, address: CoordinationAddress) -> tuple[CoordinationRevision, ...]:
        """The revisions at `address`, refusing when a defect names it, or when a defect that
        names no address shares a kind with it (or the address has no revisions to say)."""
        unpinned = address.unpinned()
        found = tuple(revision for revision in self.revisions if revision.address == unpinned)
        kinds = {revision.node.kind for revision in found}
        self._require_sound(
            [
                defect
                for defect in self.defects
                if unpinned in defect.addresses or (not defect.addresses and (not kinds or defect.kinds & kinds))
            ]
        )
        return found

    def occupied(self, address: CoordinationAddress) -> bool:
        unpinned = address.unpinned()
        named = {revision.address for revision in self.revisions} | {
            named for defect in self.defects for named in defect.addresses
        }
        if unpinned.local is None:
            return any(candidate.root == unpinned.root for candidate in named)
        return unpinned in named

    def tips(self, address: CoordinationAddress) -> tuple[CoordinationRevision, ...]:
        return standing_tips(self._at_address(address))

    def resolve(self, address: CoordinationAddress) -> Node | CoordinationRefused | None:
        revisions = self._at_address(address)
        if address.revision is not None:
            return next(
                (revision.node for revision in revisions if revision.node.uid == address.revision),
                None,
            )
        return self._resolution(revisions)

    @staticmethod
    def _resolution(revisions: Sequence[CoordinationRevision]) -> Node | CoordinationRefused | None:
        """An unpinned address's resolution over its revisions."""
        tips = standing_tips(revisions)
        if not tips:
            return None
        if len(tips) > 1:
            return CoordinationRefused("divergent-view", tuple(revision.node.uid for revision in tips))
        return next(iter(tips)).node

    def standing(
        self, kind: str, project: CoordinationAddress | None
    ) -> Mapping[CoordinationAddress, Node | CoordinationRefused | None]:
        def in_scope(address: CoordinationAddress) -> bool:
            return project is None or address.root == project.root

        self._require_sound(
            [
                defect
                for defect in self.defects
                if kind in defect.kinds and (not defect.addresses or any(in_scope(a) for a in defect.addresses))
            ]
        )
        by_address: dict[CoordinationAddress, list[CoordinationRevision]] = {}
        for revision in self.revisions:
            if in_scope(revision.address):
                by_address.setdefault(revision.address, []).append(revision)
        standing: dict[CoordinationAddress, Node | CoordinationRefused | None] = {}
        for address, revisions in by_address.items():
            if {revision.node.kind for revision in revisions} == {kind}:
                standing[address] = self._resolution(revisions)
        return MappingProxyType(standing)

    def refusal(self, kinds: Collection[str]) -> CoordinationHistoryMalformed | None:
        """The first defect damaging an inventory of `kinds`, as the read's refusal."""
        damaging = [defect for defect in self.defects if defect.kinds & set(kinds)]
        if not damaging:
            return None
        return min(damaging, key=lambda defect: (str(defect.holder), defect.record)).error()


MismatchScope = Literal["none", "domains", "base", "malformed"]


def profile_mismatch(root: Path, profile: ProfileSpec) -> tuple[MismatchScope, str, frozenset[str]]:
    """Pin disagreement scope, explanation, and activated namespaces."""
    if profile.base_contract_identity != shipped_base().base_contract_identity:
        return "base", "the supplied profile requires a different base than this runtime ships", frozenset()
    manifest_path = Path(root) / "corpus.yaml"
    if not manifest_path.exists() and not manifest_path.is_symlink():
        return "none", "", frozenset()
    from beliefs.world import load_manifest

    try:
        pins = load_manifest(Path(root)).profile
    except (ManifestMalformed, ManifestMissing) as caught:
        return "malformed", str(caught), frozenset()
    return _pins_mismatch(pins, profile)


def _pins_mismatch(pins: CorpusPins, profile: ProfileSpec) -> tuple[MismatchScope, str, frozenset[str]]:
    if pins.science_contract != "science:" + profile.base_contract_identity:
        return (
            "base",
            f"manifest pins {pins.science_contract[:20]}…, profile carries science:{profile.base_contract_identity[:12]}…",
            frozenset(),
        )
    expected = {ns: f"{ns}:{identity}" for ns, identity in profile.activated_contracts.items()}
    disagreeing = frozenset(ns for ns in set(pins.domains) | set(expected) if pins.domains.get(ns) != expected.get(ns))
    if disagreeing:
        return "domains", f"manifest domains disagree on {sorted(disagreeing)}", disagreeing
    return "none", "", frozenset()


def _manifest_findings(
    manifest: CorpusManifest, profile: ProfileSpec
) -> tuple[tuple[Finding, ...], MismatchScope, frozenset[str]]:
    """The manifest half of `corpus_check` over a parsed manifest."""
    if profile.base_contract_identity != shipped_base().base_contract_identity:
        return (
            (
                Finding(
                    "error",
                    "profile-mismatch",
                    "corpus.yaml",
                    "base",
                    "the supplied profile requires a different base than this runtime ships",
                ),
            ),
            "base",
            frozenset(),
        )
    scope, detail, disagreeing = _pins_mismatch(manifest.profile, profile)
    findings = (Finding("error", "profile-mismatch", "corpus.yaml", scope, detail),) if scope != "none" else ()
    return findings, scope, disagreeing


def require_pins_agree(root: Path, profile: ProfileSpec) -> None:
    """Refuse unreadable or disagreeing pins before any write effect."""
    scope, detail, _ = profile_mismatch(root, profile)
    if scope != "none":
        message = "manifest pins cannot be read" if scope == "malformed" else "manifest pins do not match the profile"
        raise ContractMismatch(f"{Path(root) / 'corpus.yaml'}: {message}: {detail}")


def require_profile_compatible(profile: ProfileSpec, mounted: ProfileSpec | None = None) -> None:
    """The deterministic writer/session profile requirements, before opening either."""
    if not isinstance(profile, ProfileSpec):
        raise TypeError("a writer binds a compiled ProfileSpec")
    if profile.base_contract_identity != shipped_base().base_contract_identity:
        raise ContractMismatch("a writer requires the shipped base contract")
    if mounted is not None and (
        mounted.base_contract_identity != profile.base_contract_identity
        or dict(mounted.activated_contracts) != dict(profile.activated_contracts)
        or mounted.compiled_identity != profile.compiled_identity
    ):
        raise ContractMismatch("the mounted coordination profile differs from this writer's profile")


class CorpusWriter:
    """The write API — the sole constructor and holder of a mutable `Corpus`.

    Its public surface is `add` plus the explicit supersede, revise, retract,
    and import families. What this package decides — basis, eligibility,
    collisions, stored shape, and family invariants — refuses in Science's
    vocabulary as a `WriteRefused`; what the executor layer decides — plan
    validity, engine refusal, halt — crosses the boundary as the seam's
    `PlanRefusedError` and `ExecutionError`. A third vocabulary wrapping those
    two would add a layer with no added discrimination.

    **Every mutation is serialized end to end under a per-root operation lock** —
    read, refuse, plan, execute. The refusals read corpus state before the
    engine lease exists, and only some of those reads are safe under concurrency:
    **The world-changing families exist, so no target is monotone.** Consolidate
    and move can remove a record another operation resolved, so `retract` and
    `supersede` re-resolve their target under this lock immediately before plan
    construction and refuse if it has gone. The
    collision predicates remain what they were: two planners can each pass
    `assert_addable` for one uid under different ids, so the single-planner
    restriction stands — in-process this lock, cross-process a stated deployment
    obligation whose violation is detected loudly.
    """

    def __init__(
        self,
        root: Path,
        executor_factory: Callable[[Path], WritePlanExecutor],
        *,
        authority: Authority,
        profile: ProfileSpec,
        operation_port: OperationPort | None = None,
        coordination_resolver: CoordinationResolver | None = None,
        snapshot_resolver: SnapshotResolver | None = None,
        read_mounts: Collection[Path] | None = None,
    ) -> None:
        if type(authority) is not Authority:
            raise TypeError("a writer binds an Authority")
        if operation_port is not None and operation_port.authority != authority:
            raise ValueError("the operation port is bound to another authority than this writer")
        mounted = coordination_resolver.profile(root) if coordination_resolver is not None else None
        require_profile_compatible(profile, mounted)
        if operation_port is not None and (
            operation_port.profile.base_contract_identity != profile.base_contract_identity
            or dict(operation_port.profile.activated_contracts) != dict(profile.activated_contracts)
            or operation_port.profile.compiled_identity != profile.compiled_identity
        ):
            raise ValueError("the operation port holds another profile than this writer")
        self._profile = profile
        self._authority = authority
        if read_mounts is not None and any(not isinstance(path, Path) for path in read_mounts):
            raise TypeError("read_mounts holds Paths")
        own = Path(root).resolve()
        resolved = [path.resolve() for path in read_mounts or ()]
        if own in resolved or len(set(resolved)) != len(resolved):
            raise ValueError("read_mounts names the writer's own root, or one root twice")
        self._read_mounts: tuple[Path, ...] = tuple(sorted(resolved))
        self._citations: MountCitations | None = None
        # Binding a writer establishes its root directory. `nodes` 2.0 refuses to
        # construct over an absent root (a missing root propagates; it is never an
        # empty corpus), while the best-effort executor still materializes kind
        # directories at the first write — so the writer, not the first plan, is
        # where the directory comes from. Registration stays the lifecycle's
        # explicit act; a directory is not a registered root.
        root = Path(root)
        if root.exists() and not root.is_dir():
            raise CorpusRootRefused(f"{str(root)!r} exists and is not a directory, so it cannot be a corpus root")
        root.mkdir(parents=True, exist_ok=True)
        self._state = _root_state_for(root, executor_factory)
        self._operation = _SettlingHold(self)
        self._operation_port = operation_port
        self._coordination_resolver = coordination_resolver
        self._snapshot_resolver = snapshot_resolver

    @property
    def profile(self) -> ProfileSpec:
        return self._profile

    def _require_pins_agree(self) -> None:
        require_pins_agree(self.root, self._profile)

    @property
    def authority(self) -> Authority:
        return self._authority

    @property
    def _corpus(self) -> Corpus:
        return self._state.corpus

    @property
    def _view(self) -> ReadView:
        return self._state.view

    @contextmanager
    def _citing(self) -> Iterator[None]:
        """One citation scope per refusal chain: read mounts open
        lazily inside it and their holds release when the outermost scope ends."""
        if not self._read_mounts or self._citations is not None:
            yield
            return
        self._citations = MountCitations(self._view, self._profile, self._read_mounts)
        try:
            yield
        finally:
            citations, self._citations = self._citations, None
            citations.close()

    def _citation_view(self) -> ReadView | MountCitations:
        if not self._read_mounts:
            return self._view
        if self._citations is None:
            raise RuntimeError("a citation read outside a citation scope")
        return self._citations

    @property
    def root(self) -> Path:
        return self._corpus.store.root

    @property
    def corpus_id(self) -> str:
        from beliefs.world import load_manifest

        return load_manifest(self.root).corpus_id

    def manifest_pins(self) -> CorpusPins:
        from beliefs.world import load_manifest

        return load_manifest(self.root).profile

    @property
    def read_view(self) -> ReadView:
        """The facade every other module receives. The mutable handle stays
        here."""
        return self._view

    @contextmanager
    def _fulfilling(self) -> Iterator[_Fulfillment]:
        """Bind this writer's authority and port for one submission.
        Entered under the raw root lock by `OperationWrites` only; the ordinary
        method it wraps takes the settling hold itself, after its `require`."""
        port = self._operation_port
        if port is None:
            raise OperationPortMissing("this corpus has no operation port; operation writes are session-mediated")
        state = self._state
        if state.fulfilling is not None:
            raise ScienceError("a nested fulfilling scope is not admitted")
        scope = _Fulfillment(self._authority, port)
        state.fulfilling = scope
        try:
            yield scope
        finally:
            state.fulfilling = None

    @property
    def operations(self) -> OperationWrites:
        return OperationWrites(self)

    def add(self, node: Node) -> Node:
        """Mint one record, returning it as `nodes` mints it.

        A write against an unregistered root surfaces as the executor's
        `ExecutionError(index=None, applied=0)` with the engine's registration
        refusal as cause — init is an explicit act, not a fallback this
        performs.
        """
        self._authority.require("corpus-write", (node.kind,))
        with self._operation:
            self._require_pins_agree()
            self._refuse_family_kinds(node)
            if node.kind == "reservation-assignment":
                self._refuse_assignment_successor_on_add(node)
            self._refuse(node)
            self._refuse_foreign_closure_actor(node)
            return self._corpus.add(node)

    def delete(self, ref: str) -> None:
        """Remove exactly one record's file — an ordinary write, like `add`.

        No intent, no act-report, one engine effect: an act-report is a
        live corpus node, so a delete that minted one would be distinguishable
        from a raw `unlink` on an ordinary read, and the managed/raw asymmetry
        would collapse. No referential check: the records naming the target
        keep naming it, and withdrawing epistemic force is retraction's job.
        No tombstone: the chain's committed removal is the history.

        The permit is required on the resolved record's kind before any other
        refusal: the target resolves under the lock
        first, so a missing ref still refuses `DeletionTargetMissing`, and an
        authority that may not write that kind is refused before the excluded
        kinds are read. `_delete_locked` requires again on the same kind; the
        repeat is harmless.
        """
        with self._operation:
            self._require_pins_agree()
            try:
                node = self._view.get(ref)
            except RefError as caught:
                raise DeletionTargetMissing(f"{ref}: no record resolves in this corpus") from caught
            self._authority.require("corpus-write", (node.kind,))
            self._refuse_excluded_kind(node)
            self._delete_locked(node.id)

    def _refuse_excluded_kind(self, node: Node) -> None:
        profile = (
            self._coordination_resolver.profile(self._corpus.store.root)
            if self._coordination_resolver is not None
            else None
        )
        if node.kind in EXCLUDED_MUTATION_KINDS or (profile is not None and node.kind in profile.coordination_kinds):
            raise DeletionKindExcluded(f"{node.id}: kind {node.kind!r} is excluded from every world-changing operation")
        if node.kind in APPEND_ONLY_KINDS:
            raise DeletionKindExcluded(f"{node.id}: kind {node.kind!r} is append-only and is never deleted")

    def _add_locked(self, node: Node, *, provenance: bool = False) -> Node:
        """`add`'s body, with the root's operation lock already held."""
        self._require_pins_agree()
        self.authority.require("corpus-write", (node.kind,))
        self._preflight_add_locked(node, provenance=provenance)
        return self._corpus.add(node)

    def _preflight_add_locked(self, node: Node, *, provenance: bool = False) -> None:
        """Run the lock-held add checks without writing."""
        self._refuse_family_kinds(node, admitted_kind=node.kind)
        self._refuse(node, provenance=provenance)
        self._refuse_foreign_closure_actor(node)

    def _replace_locked(self, node: Node, *, provenance: bool = False) -> Node:
        """Rewrite an existing `(uid, id)`, with the operation lock held."""
        self._require_pins_agree()
        self.authority.require("corpus-write", (node.kind,))
        self._preflight_replace_locked(node, provenance=provenance)
        try:
            return self._corpus.add(node)
        except CollisionError as caught:
            raise CollisionRefused(str(caught)) from caught

    def _preflight_replace_locked(self, node: Node, *, provenance: bool = False) -> None:
        """The replacement checks inside one citation scope."""
        with self._citing():
            self._preflight_replace_cited(node, provenance=provenance)

    def _preflight_replace_cited(self, node: Node, *, provenance: bool = False) -> None:
        """Run the lock-held replacement checks without writing."""
        existing = self._corpus.index.by_uid.get(node.uid)
        if existing is None or existing.id != node.id:
            raise RevisionTargetMissing(f"{node.id}: exact uid and id do not identify a local node")
        self._refuse_family_kinds(node, admitted_kind=node.kind)
        self._refuse_source(node, provenance=True)
        self._refuse_dataset_basis(node)
        if node.kind == "source-assertion":
            self._refuse_source_assertion_cited(
                node, document_validated=False, view=self._citation_view(), provenance=provenance
            )
        if node.kind == "retraction":
            self._validated_retraction(node)
        self._refuse_ineligible(node, view=self._citation_view())
        if stored.display_facet_malformed(node):
            raise ValidationRefused(f"{node.id}: refused by document validation: malformed display facet")
        self._refuse_invalid(node)
        self._refuse_facets(node, view=self._citation_view(), provenance=provenance)
        refuse_relations(node, self._profile)
        self._refuse_governed_stamp(node)
        self._refuse_rendering(node)
        self._refuse_collision(node)

    def _delete_locked(self, ref: str) -> None:
        """Remove one record's file, with the operation lock already held."""
        self._require_pins_agree()
        self.authority.require("corpus-write", (self._view.get(ref).kind,))
        from beliefs.world.rules import member_content_digest

        node = self._view.get(ref)
        content = node_to_markdown(node).encode("utf-8")
        self._corpus.executor.execute(
            [DeleteOp(path=self._relative_path(node), expected_digest=member_content_digest(content))]
        )
        self._reconstruct()

    def mint_coordination(
        self,
        kind: str,
        *,
        project: CoordinationAddress | None = None,
        content: Mapping[str, object],
    ) -> Node:
        if kind in PUBLICATION_KINDS:
            raise KindNotMintedHere(f"{kind!r} is minted only by the publish doors")
        self._authority.require("corpus-write", (kind,))
        with self._operation:
            self._require_pins_agree()
            validated = self._validated_coordination_content(kind, content)
            shared = self._coordination_write_profile().coordination_shared_view_kinds
            if kind == "project":
                if project is not None:
                    raise ValidationRefused("project genesis does not take an owning project")
            elif kind in shared:
                if project is not None:
                    raise CoordinationShapeRefused(
                        f"a {kind} under this write root's coordination pin is owner-free; it takes no owning project"
                    )
            elif project is None and kind in VIEW_KINDS:
                raise CoordinationShapeRefused(
                    f"an owner-free {kind} needs a write root pinning coordination v4 or later; "
                    "this root's pin scopes it under a project"
                )
            elif (
                not isinstance(project, CoordinationAddress)
                or project.local is not None
                or project.revision is not None
            ):
                raise ValidationRefused("a subordinate coordination record requires an unpinned project address")

            assert self._coordination_resolver is not None
            history = self._coordination_resolver._history()
            if project is not None:
                self._resolve_coordination_project(history, project)

            if kind == "project" or kind in shared:
                address = CoordinationAddress(secrets.token_hex(16))
            elif kind == INCLUSION_KIND:
                assert project is not None
                address = self._inclusion_genesis_address(history, project, validated)
            else:
                assert project is not None
                address = CoordinationAddress(project.root, secrets.token_hex(16))
            revision_identity = secrets.token_hex(16)
            if history.occupied(address):
                raise CoordinationAddressOccupied(f"{address}: the mounted coordination history already holds it")
            candidate = self._coordination_node(
                kind, address, revision_identity, validated, predecessors=(), shared_view_kinds=shared
            )
            self._refuse_already_minted(candidate)
            self._refuse_rendering(candidate)
            return self._corpus.add(candidate)

    def revise_coordination(
        self,
        kind: str,
        address: CoordinationAddress,
        *,
        predecessors: Sequence[str],
        content: Mapping[str, object],
    ) -> Node:
        if kind in PUBLICATION_KINDS:
            raise KindNotMintedHere(f"{kind!r} is minted only by the publish doors")
        self._authority.require("corpus-write", (kind,))
        with self._operation:
            self._require_pins_agree()
            validated = self._validated_coordination_content(kind, content)
            shared = self._coordination_write_profile().coordination_shared_view_kinds
            if not isinstance(address, CoordinationAddress) or address.revision is not None:
                raise ValidationRefused("coordination revision requires an unpinned address")
            if kind == "project" and address.local is not None:
                raise ValidationRefused("a project revision requires a project-root address")
            if kind in shared and address.local is not None:
                raise CoordinationShapeRefused(
                    f"this write root's coordination pin revises a {kind} at its owner-free root; a project-scoped "
                    f"{kind} is revised through a write root on its original contract"
                )
            if kind != "project" and kind not in shared and address.local is None:
                if kind in VIEW_KINDS:
                    raise CoordinationShapeRefused(
                        f"an owner-free {kind} is revised through a write root pinning coordination v4 or later"
                    )
                raise ValidationRefused("a subordinate revision requires a local address")
            if isinstance(predecessors, (str, bytes)):
                raise ValidationRefused("coordination predecessors must be a sequence of revision ids")
            predecessor_values = tuple(predecessors)
            if (
                not predecessor_values
                or len(predecessor_values) != len(set(predecessor_values))
                or any(type(uid) is not str or re.fullmatch(r"[0-9a-f]{32}", uid) is None for uid in predecessor_values)
            ):
                raise ValidationRefused("coordination predecessors must be distinct 32-lower-hex revision ids")
            predecessor_ids = set(predecessor_values)
            assert self._coordination_resolver is not None
            history = self._coordination_resolver._history()
            predecessor_nodes: list[Node] = []
            predecessor_revisions: list[CoordinationRevision] = []
            for predecessor_id in sorted(predecessor_ids):
                predecessor = history.revision_record(predecessor_id)
                if predecessor is None:
                    raise PredecessorNotStanding(f"revision {predecessor_id} does not resolve")
                if predecessor.node.kind != kind or predecessor.address != address:
                    raise PredecessorMismatch(
                        f"revision {predecessor.node.uid} belongs to {predecessor.node.kind} {predecessor.address}, not {kind} {address}"
                    )
                predecessor_nodes.append(predecessor.node)
                predecessor_revisions.append(predecessor)
            standing = history.tips(address)
            if predecessor_ids - {revision.node.uid for revision in standing}:
                raise PredecessorNotStanding("every supplied predecessor must be a standing tip at commit")
            if kind == INCLUSION_KIND:
                self._require_fixed_target(address, validated, predecessor_revisions)
            if kind != "project" and kind not in shared:
                self._resolve_coordination_project(history, CoordinationAddress(address.root))
            new_revision_identity = secrets.token_hex(16)
            candidate = self._coordination_node(
                kind,
                address,
                new_revision_identity,
                validated,
                predecessors=predecessor_nodes,
                shared_view_kinds=shared,
            )
            self._refuse_already_minted(candidate)
            self._refuse_rendering(candidate)
            return self._corpus.add(candidate)

    @staticmethod
    def _inclusion_genesis_address(
        history: CoordinationHistory, project: CoordinationAddress, content: Mapping[str, object]
    ) -> CoordinationAddress:
        """A first inclusion: status `included`, and a target that resolves to one standing
        owner-free view in the mounted history. Its address is the pair's, never drawn."""
        if content["status"] != "included":
            raise ValidationRefused("an inclusion is minted included; withdrawal revises it")
        target = CoordinationAddress.parse(cast(str, content["target"]))
        tips = history.tips(target)
        if not tips:
            raise InclusionTargetRefused(f"{target}: no shared view stands at the inclusion's target")
        if len(tips) > 1:
            raise InclusionTargetRefused(
                f"{target}: the inclusion's target is divergent", tips=tuple(tip.node.uid for tip in tips)
            )
        tip = next(iter(tips))
        if tip.node.kind not in VIEW_KINDS or tip.node.kind == "project":
            raise InclusionTargetRefused(f"{target}: resolves to a {tip.node.kind}, not a shared view")
        return inclusion_address(project, target)

    @staticmethod
    def _require_fixed_target(
        address: CoordinationAddress, content: Mapping[str, object], predecessors: Sequence[CoordinationRevision]
    ) -> None:
        """Every revision and repair carries the target the pair was minted with; the address
        is recomputed from the bytes, so the target need not resolve."""
        target = CoordinationAddress.parse(cast(str, content["target"]))
        if inclusion_address(CoordinationAddress(address.root), target) != address:
            raise InclusionTargetRefused(f"{address}: is not the inclusion address of {target}")
        moved = sorted(revision.node.uid for revision in predecessors if inclusion_target(revision) != target)
        if moved:
            raise InclusionTargetRefused(f"{address}: an inclusion's target is fixed; {moved} name another")

    @staticmethod
    def _resolve_coordination_project(history: CoordinationHistory, project: CoordinationAddress) -> Node:
        resolved_project = history.resolve(project)
        if resolved_project is None:
            raise ProjectNotResolvable(f"{project}: project does not resolve")
        if isinstance(resolved_project, CoordinationRefused):
            raise ProjectNotResolvable(f"{project}: project is divergent", tips=resolved_project.tips)
        if resolved_project.kind != "project":
            raise ProjectNotResolvable(f"{project}: resolves to a {resolved_project.kind}, not a project")
        return resolved_project

    def _coordination_write_profile(self) -> ProfileSpec:
        """The destination root's own compiled pin: it chooses the admitted address family."""
        if self._coordination_resolver is None:
            raise CoordinationUnavailable("the writer has no coordination resolver")
        profile = self._coordination_resolver.profile(self._corpus.store.root)
        if profile is None:
            raise CoordinationUnavailable("the writer's destination is not mounted for coordination")
        return profile

    def _validated_coordination_content(self, kind: str, content: Mapping[str, object]) -> dict[str, object]:
        if kind in stored.WORLD_KINDS:
            raise CoordinationKindUnsupported(f"{kind!r} is a world kind, not a coordination kind")
        profile = self._coordination_write_profile()
        kind_spec = profile.coordination_kinds.get(kind)
        if kind_spec is None:
            raise ValidationRefused(f"{kind!r} is not declared by the mounted coordination contract")
        if not isinstance(content, Mapping):
            raise ValidationRefused("coordination content must be a mapping")
        validated = dict(content)
        expected = set(kind_spec.fields)
        if kind == "note" and "about" not in validated:
            expected -= {"about"}
        if set(validated) != expected:
            raise ValidationRefused(f"{kind!r} content fields must be exactly {sorted(expected)}")
        for name in ("name", "author"):
            if type(validated[name]) is not str or not validated[name]:
                raise ValidationRefused(f"coordination {name} must be a non-empty string")
        if type(validated["body"]) is not str:
            raise ValidationRefused("coordination body must be a string")
        at = validated["at"]
        if type(at) is not str or _COORDINATION_AT.fullmatch(at) is None:
            raise ValidationRefused("coordination at must be an RFC3339 timestamp")
        try:
            datetime.fromisoformat(at)
        except ValueError as caught:
            raise ValidationRefused("coordination at must be a calendar timestamp") from caught
        if kind == "task":
            if validated["status"] not in {"open", "done", "dropped"}:
                raise ValidationRefused("task status must be open, done, or dropped")
            depends = validated["depends"]
            if type(depends) is not list:
                raise ValidationRefused("task depends must be a list")
            references = tuple(_coordination_reference(value) for value in depends)
            if len(references) != len(set(references)):
                raise ValidationRefused("task depends must not repeat an address")
            validated["depends"] = sorted(references)
        if "about" in validated:
            about = validated["about"]
            if type(about) is not list:
                raise ValidationRefused("note about must be a list")
            try:
                addresses = tuple(_world_address(value, "note about") for value in about)
            except ValueError as caught:
                raise ValidationRefused(str(caught)) from caught
            if len(addresses) != len(set(addresses)):
                raise ValidationRefused("note about must not repeat an address")
            validated["about"] = sorted(addresses)
        if kind == INCLUSION_KIND:
            try:
                target = CoordinationAddress.parse(validated["target"])  # type: ignore[arg-type]
            except (TypeError, ValueError) as caught:
                raise ValidationRefused("an inclusion target is a canonical coordination address") from caught
            if target.local is not None or target.revision is not None:
                raise ValidationRefused("an inclusion target is an unpinned owner-free root address")
            if validated["status"] not in INCLUSION_STATUSES:
                raise ValidationRefused(f"an inclusion status is one of {', '.join(INCLUSION_STATUSES)}")
        if "query" in validated:
            try:
                query = _parse_coordination_query(validated["query"], kind, (profile,))
            except ValueError as caught:
                raise ValidationRefused(str(caught)) from caught
            validated["query"] = query.projection()
        return validated

    @staticmethod
    def _coordination_node(
        kind: str,
        address: CoordinationAddress,
        revision: str,
        content: Mapping[str, object],
        *,
        predecessors: Sequence[Node],
        shared_view_kinds: frozenset[str],
    ) -> Node:
        node_id = (
            f"{kind}:{address.root}.{revision}"
            if address.local is None
            else f"{kind}:{address.root}.{address.local}.{revision}"
        )
        if kind in shared_view_kinds:
            identity: dict[str, str] = {"view_id": address.root}
        else:
            identity = {"project": address.root, **({} if address.local is None else {"local": address.local})}
        facet = {
            **identity,
            **{name: value for name, value in content.items() if name not in {"name", "body"}},
        }
        node = Node(
            id=node_id,
            uid=revision,
            kind=kind,
            title=cast(str, content["name"]),
            body=cast(str, content["body"]),
            facets={stored.COORDINATION_FACET: facet},
            relations=[
                Relation(source=node_id, predicate=stored.SUPERSEDES, target=node.id)
                for node in sorted(predecessors, key=lambda node: node.id)
            ],
        )
        coordination_revision(node, shared_view_kinds=shared_view_kinds)
        return node

    def adopt_manifest(self, *, profile: CorpusPins) -> CorpusManifest:
        """Create this corpus's first closed manifest."""
        self._authority.require("lifecycle")
        from beliefs.world import CorpusManifest, _parse_manifest, manifest_bytes

        with self._operation:
            self._require_pins_agree()
            manifest_path = self._corpus.store.root / "corpus.yaml"
            if manifest_path.exists() or manifest_path.is_symlink():
                raise ManifestAlreadyPresent(f"{manifest_path}: manifest already present")
            checked_profile = _parse_manifest(
                {
                    "manifest_version": 2,
                    "corpus_id": "0" * 32,
                    "profile": {
                        "science_contract": profile.science_contract,
                        "domains": dict(profile.domains),
                    },
                }
            ).profile
            expected = CorpusPins(
                "science:" + self._profile.base_contract_identity,
                {ns: f"{ns}:{identity}" for ns, identity in self._profile.activated_contracts.items()},
            )
            if profile != expected:
                raise ContractMismatch("adopt_manifest writes only the held profile's pins")
            manifest = CorpusManifest(2, secrets.token_hex(16), checked_profile)
            self._state.executors(self._corpus.store.root).execute([CreateOp("corpus.yaml", manifest_bytes(manifest))])
            return manifest

    def repin_domain(
        self, *, predecessor: DomainContract, successor: DomainContract, profile: ProfileSpec
    ) -> CorpusManifest:
        """Replace one immediate same-base pin; reopen with the target profile afterward.

        Recovery may settle earlier work before this call refuses stale pins.
        The chain retains content digests, not attributed manifest history.
        """
        self._authority.require("lifecycle")
        if not isinstance(predecessor, DomainContract) or not isinstance(successor, DomainContract):
            raise UnparsedContract("re-pin requires parsed predecessor and successor contracts")
        if not isinstance(profile, ProfileSpec):
            raise TypeError("re-pin requires a compiled target ProfileSpec")
        namespace = predecessor.namespace
        if namespace in {"science", "coordination"} or namespace not in self._profile.activated_contracts:
            raise RepinRefused("re-pin requires an existing non-coordination domain namespace")
        if self._profile.activated_contracts[namespace] != predecessor.content_identity:
            raise ContractMismatch("the writer is not bound to the supplied predecessor")
        if successor.namespace != namespace or successor.content_identity == predecessor.content_identity:
            raise RepinRefused("re-pin requires a different successor in the same namespace")
        if not (
            predecessor.base_identity
            == successor.base_identity
            == self._profile.base_contract_identity
            == profile.base_contract_identity
        ):
            raise RepinRefused("re-pin cannot change the base contract")
        check_succession(successor, predecessor)
        for key, facet in predecessor.facets.items():
            if key not in successor.facets or facet.projection() != successor.facets[key].projection():
                raise RepinRefused(f"re-pin cannot change or remove facet {key!r}")
        target = dict(self._profile.activated_contracts)
        target[namespace] = successor.content_identity
        if dict(profile.activated_contracts) != target:
            raise ContractMismatch("target profile must change exactly the selected domain pin")
        state = self._state
        if state.recover is None:
            raise RepinRefused("re-pin requires an explicit recovery callback")
        from beliefs.world import manifest_bytes
        from beliefs.world.registry import _decode_manifest

        # The ordinary hold checks old pins before recovery; an interrupted
        # replacement can already expose the target pin, so use the raw lock.
        with state.lock:
            state.unresolved = True
            state.recover(self.root)
            path = self.root / "corpus.yaml"
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
                try:
                    with os.fdopen(fd, "rb", closefd=False) as stream:
                        if not stat.S_ISREG(os.fstat(stream.fileno()).st_mode):
                            raise ManifestMalformed(f"{path}: manifest is not a regular file")
                        old_bytes = stream.read()
                finally:
                    os.close(fd)
            except FileNotFoundError as caught:
                raise ManifestMissing(f"{path}: manifest is missing") from caught
            except OSError as caught:
                raise ManifestMalformed(f"{path}: manifest cannot be read: {caught}") from caught
            manifest = _decode_manifest(old_bytes, source=path)
            scope, detail, _ = _pins_mismatch(manifest.profile, self._profile)
            if scope != "none":
                raise ContractMismatch(f"{path}: {detail}")
            updated = replace(
                manifest,
                profile=CorpusPins(
                    manifest.profile.science_contract,
                    {**manifest.profile.domains, namespace: f"{namespace}:{successor.content_identity}"},
                ),
            )
            state.executors(self.root).execute(
                [ReplaceOp("corpus.yaml", manifest_bytes(updated), sha256(old_bytes).hexdigest())]
            )
            return updated

    def _stage_record(self, text: str) -> Node:
        """One snapshot record, written into a staging corpus
        byte for byte as its snapshot text. The ordinary writer's record-local
        guards — document, registry and facet payloads under the staging profile,
        display facet, governed stamp, rendering, collision — and none of the
        view-reading ones, which ran where the record was minted: population runs
        in id order, not dependency order. Nothing but the act calls it."""
        node = node_from_markdown(text)
        self._authority.require("corpus-write", (node.kind,))
        with self._operation:
            self._require_pins_agree()
            if node.kind not in stored.WORLD_KINDS:
                raise ValidationRefused(f"{node.id}: a staged record is a world record")
            self._refuse_facetless_world_kind(node)
            self._refuse_invalid(node)
            self._refuse_facet_shapes(node)  # the staging profile's registry and facet payloads (finding 3)
            if stored.display_facet_malformed(node):
                raise ValidationRefused(f"{node.id}: refused by document validation: malformed display facet")
            self._refuse_governed_stamp(node)
            self._refuse_already_minted(node)
            if self._refuse_rendering(node) != text.encode("utf-8"):
                raise ValidationRefused(f"{node.id}: a staged record renders as its snapshot text")
            self._refuse_collision(node)
            return self._corpus.add(node)

    def _stage_marker(self, node: Node) -> Node:
        """The factory's marker, written last into a staging
        corpus. Only a well-formed, self-consistent marker is written, under the
        same record-local guards as `_stage_record` — facet payloads, display
        facet, governed stamp, rendering, collision. The marker's closed content
        rule refuses any facet beside its coordination one first; the display
        and stamp guards stand behind it, so both write routes apply them."""
        self._authority.require("publish", ("publication",))
        from beliefs.publication import (
            MARKER_KIND,
            _marker_release_malformed,
            marker_consistent,
            publication_content_malformed,
        )

        with self._operation:
            self._require_pins_agree()
            if (
                node.kind != MARKER_KIND
                or publication_content_malformed(node)
                or not marker_consistent(node)
                or _marker_release_malformed(
                    node,
                    ("coordination:" + self._profile.activated_contracts["coordination"])
                    if "coordination" in self._profile.activated_contracts
                    else None,
                )
            ):
                raise ValidationRefused(f"{node.id}: a staged marker is a consistent publication record")
            self._refuse_invalid(node)
            self._refuse_facet_shapes(
                node
            )  # a profile without coordination v2 does not declare `publication` (finding 3)
            if stored.display_facet_malformed(node):
                raise ValidationRefused(f"{node.id}: refused by document validation: malformed display facet")
            self._refuse_governed_stamp(node)
            self._refuse_already_minted(node)
            self._refuse_rendering(node)
            self._refuse_collision(node)
            return self._corpus.add(node)

    def _require_bound_port(self, port: OperationPort | None) -> OperationPort:
        """The port an operation runs on: this writer's own for `None`, or a
        supplied one bound to the same root, authority and profile. The
        writer's own port is
        bound at construction (`root.py`'s `open_corpus` hands both one root,
        authority and profile), so only a supplied port is compared."""
        if port is None:
            assert self._operation_port is not None
            return self._operation_port
        if Path(port.root).resolve() != Path(self.root).resolve():
            raise PortMismatch(f"the operation port is bound to {port.root}, not this writer's root {self.root}")
        if port.authority != self.authority:
            raise PortMismatch("the operation port binds another authority than this writer's")
        if port.profile.compiled_identity != self.profile.compiled_identity:
            raise PortMismatch("the operation port binds another profile than this writer's")
        return port

    def _append_operation_intent(
        self,
        kind: str,
        token: str,
        intent_actor: str,
        *,
        port: OperationPort | None = None,
        payload: bytes | None = None,
    ) -> str:
        self._require_pins_agree()
        self.authority.require("corpus-write", ("act-report",))
        if intent_actor != self.authority.actor:
            raise ActorMismatch(
                f"the operation intent names actor {intent_actor!r}, not the bound {self.authority.actor!r}"
            )
        operation_port = self._require_bound_port(port)
        if payload is not None:
            # its own branch: the operation-intent line below is pinned by a live arm
            return self._checked_intent_digest(
                operation_port.append_intent(self._checked_domain_intent(kind, token, payload))
            )
        digest = operation_port.append_intent(_encode_operation_intent(kind, token, self.authority.actor))
        return self._checked_intent_digest(digest)

    def _checked_domain_intent(self, kind: str, token: str, payload: bytes) -> bytes:
        """A pre-encoded domain intent: its
        kind, token and actor must be the ones this append is called with."""
        from beliefs.intents.publish import decode_publish_intent

        if kind != "publish":
            raise MalformedRecord("only the publish intent is pre-encoded")
        decoded = decode_publish_intent(payload)
        if (decoded.kind, decoded.event_token, decoded.actor) != (kind, token, self.authority.actor):
            raise MalformedRecord("the pre-encoded intent disagrees with its kind, token or actor")
        return payload

    @staticmethod
    def _checked_intent_digest(digest: object) -> str:
        if (
            type(digest) is not str
            or len(digest) != 64
            or any(character not in "0123456789abcdef" for character in digest)
        ):
            raise ExecutionError(
                "operation port returned a malformed intent digest; expected 64 lowercase hexadecimal characters",
                index=None,
                applied=0,
            )
        return digest

    def _publish_operation_report(
        self,
        report: report_values.ActReport,
        intent_digest: str,
        *,
        operation: CreateOp | None = None,
        operations: Sequence[CreateOp] | None = None,
        port: OperationPort | None = None,
    ) -> report_values.ActReport:
        """One transaction fulfilling the operation intent: the report alone,
        or `operations` — an acquisition's dataset beside its report."""
        self._require_pins_agree()
        self.authority.require("corpus-write", ("act-report",))
        operation_port = self._require_bound_port(port)
        if operations is not None:
            plan = list(operations)
        else:
            plan = [self._create_op(stored.act_report_node(report)) if operation is None else operation]
        self._state.unresolved = True
        operation_port.execute_fulfilling(plan, intent_digest)
        self._reconstruct()
        return report

    def import_bundle(
        self,
        records: Sequence[Node],
        *,
        observer: str,
        instrument: str,
        opened_at: str,
        closed_at: str,
        evidence: DerivationEvidence = NO_EVIDENCE,
    ) -> report_values.ActReport:
        """Admit one validated bundle in one payload transaction.

        Every member is judged before the intent. Imported records retain any
        actor they carry as provenance; the intent names the bound importer.

        `evidence` is what this importer holds — frozen specs and rule
        implementations — and it is **supplied, never ambient**: a member
        whose derivation this caller cannot recompute is *unchecked*, which is
        a finding and never a verdict. The default holds nothing, so an
        importer that recomputes nothing says so rather than defaulting into an
        evidence set it never chose.
        """
        try:
            bundle = tuple(records)
        except TypeError as caught:
            raise ImportRefused("an import bundle must be a sequence of records") from caught
        self._authority.require(
            "corpus-write", (*(record.kind for record in bundle if type(record) is Node), "act-report")
        )
        actor = self._authority.actor
        with self._operation:
            self._require_pins_agree()
            if not bundle:
                raise ImportRefused("an import bundle must not be empty")
            for name, value in (
                ("observer", observer),
                ("instrument", instrument),
                ("opened_at", opened_at),
                ("closed_at", closed_at),
            ):
                if type(value) is not str or not value:
                    raise ImportRefused(f"import {name} must be a non-empty string")
            try:
                v1.encode(
                    {
                        "actor": actor,
                        "observer": observer,
                        "instrument": instrument,
                        "opened_at": opened_at,
                        "closed_at": closed_at,
                        "subject": self._corpus.store.root.name,
                    }
                )
            except LoneSurrogate as caught:
                raise ImportRefused(f"import report fields are not canonically encodable: {caught}") from caught
            if self._operation_port is None:
                raise ImportRefused("this corpus has no operation port; import is a boundary operation")

            intent = OperationIntent("import", secrets.token_hex(16), actor)
            intent_digest = self._append_operation_intent(intent.kind, intent.event_token, intent.actor)
            try:
                findings, payload = self._validate_import_bundle(bundle, evidence)
                report = self._import_report(
                    intent,
                    observer=observer,
                    instrument=instrument,
                    opened_at=opened_at,
                    closed_at=closed_at,
                    refs=tuple(record.id for record in bundle),
                    findings=findings,
                )
                try:
                    report_op = self._validated_import_op(stored.act_report_node(report))
                except MalformedRecord as caught:
                    raise ImportRefused("import success report is not canonically storable") from caught
            except ScienceError as caught:
                refused = caught if isinstance(caught, ImportRefused) else ImportRefused(str(caught))
                finding = str(refused).encode("utf-8", "backslashreplace").decode("utf-8")
                report = self._import_report(
                    intent,
                    observer=observer,
                    instrument=instrument,
                    opened_at=opened_at,
                    closed_at=closed_at,
                    refs=(),
                    findings=(finding,),
                )
                report_node = stored.act_report_node(report)
                report_op = self._create_op(report_node)
                self._publish_operation_report(report, intent_digest, operation=report_op)
                refused.report_ref = report_node.id
                if refused is caught:
                    raise
                raise refused from caught

            self._corpus.executor.execute(payload)
            self._reconstruct()
            return self._publish_operation_report(report, intent_digest, operation=report_op)

    def retract(self, record: Node) -> Node:
        """Mint one locally resolvable retraction without touching its target."""
        self._authority.require("corpus-write", ("retraction",))
        with self._operation:
            self._require_pins_agree()
            self._refuse_family_kinds(record, admitted_kind="retraction")
            facet = record.facets.get(stored.RETRACTION_FACET)
            if isinstance(facet, dict) and facet.get("actor") != self._authority.actor:
                raise ActorMismatch(
                    f"{record.id}: the retraction names actor {facet.get('actor')!r}, "
                    f"not the bound {self._authority.actor!r}"
                )
            try:
                facet = self._validated_retraction(record)
            except MalformedRecord as caught:
                facet = record.facets.get(stored.RETRACTION_FACET)
                if isinstance(facet, dict):
                    grounds = facet.get("grounds")
                    if "grounds" not in facet or (
                        isinstance(grounds, list)
                        and (not grounds or all(type(ground) is str and not ground for ground in grounds))
                    ):
                        raise RetractionGroundsMissing(
                            f"{record.id}: a retraction names at least one grounds reference"
                        ) from caught
                raise ValidationRefused(f"{record.id}: refused by retraction shape validation: {caught}") from caught
            target = facet["target"]
            snapshot_arm = target["arm"] == "snapshot"
            if snapshot_arm:
                self._resolve_retraction_target(record, self._view)
                self._resolve_snapshot_target(record, self.corpus_id)
            else:
                target_ref = target["resolved"]
                lookup_ref = target["ref"] if target["arm"] == "node" else target["dataset"]
                try:
                    self._resolve_retraction_target(record, self._view)
                except RetractionTargetUnresolvable:
                    if self._view.resolve(lookup_ref) is None:
                        try:
                            self._view.get(target_ref)
                        except RefError as caught:
                            raise RelocationTargetMissing(
                                f"{target_ref}: the target no longer resolves in this corpus; a concurrent move "
                                "or deletion removed it"
                            ) from caught
                    raise

            self._refuse(record, document_validated=True)
            if not snapshot_arm:
                try:
                    self._view.get(target_ref)
                except RefError as caught:
                    raise RelocationTargetMissing(
                        f"{target_ref}: the target no longer resolves in this corpus; a concurrent move "
                        "or deletion removed it"
                    ) from caught
            return self._corpus.add(record)

    def attest_coreference(self, record: Node, *, view: ReadView | WorldReadView | None = None) -> Node:
        """Mint one coreference attestation whose endpoints resolve exactly,
        touching neither endpoint.

        `view` is where the endpoints resolve: this corpus by default, or a
        `WorldReadView` the caller opened **before** this call for a pair held
        in two corpora. The seam never opens one: opening takes every covered
        corpus's capture hold, and this writer holds its own.
        """
        self._authority.require("corpus-write", ("coreference-attestation",))
        with self._operation:
            self._require_pins_agree()
            self._refuse_family_kinds(record, admitted_kind="coreference-attestation")
            raw = record.facets.get(stored.COREFERENCE_ATTESTATION_FACET)
            if isinstance(raw, dict):
                if raw.get("actor") != self._authority.actor:
                    raise ActorMismatch(
                        f"{record.id}: the attestation names actor {raw.get('actor')!r}, "
                        f"not the bound {self._authority.actor!r}"
                    )
                endpoints = raw.get("endpoints")
                if isinstance(endpoints, list) and len(endpoints) == 2 and endpoints[0] == endpoints[1]:
                    raise CoreferenceEndpointRefused(
                        f"{record.id}: {endpoints[0]!r} is named as both endpoints; a self-pair is a claim with no content",
                        endpoint=str(endpoints[0]),
                        reason="self-pair",
                    )
            if record.kind != "coreference-attestation":
                raise ValidationRefused(
                    f"{record.id}: attest_coreference accepts a stored coreference attestation only"
                )
            try:
                attestation = stored.coreference_attestation_value(record)
            except MalformedRecord as caught:
                raise ValidationRefused(f"{record.id}: refused by coreference shape validation: {caught}") from caught
            self._controlled_coreference(record, attestation)
            self._resolve_coreference_endpoints(record, attestation, self._view if view is None else view)
            self._refuse(record)
            return self._corpus.add(record)

    def correct_identifier(self, ref: str, identifiers: Mapping[str, object], *, grounds: str) -> Node:
        """Change a source's identifiers under one attributed assertion — "same
        work; the removed identifiers were erroneous". The
        address moves iff the selected basis changes; the old address is
        retained in `deprecated_ids`; `uid` is preserved; no referrer is read
        or rewritten. One executor submission."""
        self._authority.require("corpus-write", ("source",))
        with self._operation:
            self._require_pins_agree()
            live = self._view.resolve(ref)
            if live is None:
                raise CorrectionRefused(f"{ref!r}: no record resolves in this corpus", reason="target-missing")
            subject = self._view.get(live)
            if subject.kind != "source":
                raise CorrectionRefused(
                    f"{subject.id}: correct_identifier operates on sources only", reason="not-a-source"
                )
            self._refuse_source(subject, provenance=True)
            canonical = source_basis_projection.normalized_identifiers(cast(Mapping[object, object], identifiers))
            for scheme, value in canonical.items():
                if identifiers[scheme] != value:
                    raise IdentifierMalformed(
                        f"{subject.id}: {scheme} identifier {identifiers[scheme]!r} is not canonical; the seam does not normalize",
                        scheme=scheme,
                        value=identifiers[scheme],
                        reason="non-canonical",
                    )
            if not canonical:
                raise BasisMissing(f"{subject.id}: a correction supplies at least one accepted external identifier")
            if type(grounds) is not str or not grounds:
                raise CorrectionRefused(f"{subject.id}: grounds are a non-empty string", reason="grounds-empty")
            try:
                v1.encode(grounds)
            except LoneSurrogate as caught:
                raise CorrectionRefused(
                    f"{subject.id}: grounds are not canonically encodable", reason="grounds-empty"
                ) from caught
            current = dict(subject.facets[stored.SOURCE_FACET]["identifiers"])
            if canonical == current:
                raise CorrectionRefused(
                    f"{subject.id}: the supplied identifiers equal the current ones", reason="unchanged"
                )

            successor = subject.model_copy(deep=True)
            successor.facets[stored.SOURCE_FACET]["identifiers"] = canonical
            history = successor.facets.setdefault(stored.IDENTIFIER_CORRECTION_FACET, {"entries": []})
            history["entries"].append(
                {
                    "from": current,
                    "to": dict(canonical),
                    "actor": self._authority.actor,
                    "grounds": grounds,
                    "event_token": secrets.token_hex(16),
                }
            )
            new_address = stored.source_address_of(successor)
            assert new_address is not None
            successor.id = new_address
            # Derive the redirect set first; the completed successor is validated below through the
            # one validator, which requires deprecated_ids to be exactly this.
            held = stored.held_source_addresses(stored.identifier_corrections(successor))
            successor.deprecated_ids = sorted(held - {new_address})
            stored.stamp_semantic_identity(successor)

            self._refuse_invalid(successor)
            self._refuse_facets(successor, provenance=True)
            self._refuse_source(successor, provenance=True)
            self._refuse_governed_stamp(successor)
            content = self._refuse_rendering(successor)
            holder = self._corpus.index.resolve_uid(new_address)
            if holder is not None and holder != subject.uid:
                raise CollisionRefused(f"{new_address} is held by another record ({holder})")

            old_path = self._relative_path(subject)
            new_path = self._relative_path(successor)
            expected = self._corpus.manifest[old_path].sha256
            plan: list[CreateOp | DeleteOp | ReplaceOp]
            if new_path != old_path:
                plan = [CreateOp(path=new_path, content=content), DeleteOp(path=old_path, expected_digest=expected)]
            else:
                plan = [ReplaceOp(path=new_path, content=content, expected_digest=expected)]
            self._corpus.executor.execute(plan)
            self._reconstruct()
            return self._view.get(new_address)

    @staticmethod
    def _validated_coreference(record: Node) -> stored.CoreferenceAttestation:
        """The reader and the controlled rebuild, for the import door, where
        every failure is one `ImportRefused` anyway."""
        attestation = stored.coreference_attestation_value(record)
        CorpusWriter._controlled_coreference(record, attestation)
        return attestation

    @staticmethod
    def _controlled_coreference(record: Node, attestation: stored.CoreferenceAttestation) -> None:
        expected = stored.coreference_attestation_node(
            title=record.title,
            endpoints=attestation.endpoints,
            stance=attestation.stance,
            actor=attestation.actor,
            grounds=attestation.grounds,
            event_token=attestation.event_token,
        )
        if record.id != expected.id or record.facets != expected.facets or record.relations != expected.relations:
            raise MalformedRecord(f"{record.id}: coreference attestation does not match the controlled stored shape")

    @staticmethod
    def _resolve_coreference_endpoints(
        record: Node,
        attestation: stored.CoreferenceAttestation,
        view: ReadView | _ImportView | WorldReadView,
    ) -> None:
        """The four endpoint refusals, in the order the endpoint rules
        state them; a record reaching here has two distinct endpoints."""
        from beliefs.world.read import NotPresent, Unknown
        from beliefs.world.view import WorldReadView as _WorldReadView

        kinds: list[str] = []
        for endpoint in attestation.endpoints:
            if endpoint.partition(":")[0] not in stored.COREFERENCE_ENDPOINT_KINDS:
                raise CoreferenceEndpointRefused(
                    f"{record.id}: {endpoint!r} is outside the admissible endpoint kinds {stored.COREFERENCE_ENDPOINT_KINDS}",
                    endpoint=endpoint,
                    reason="inadmissible-kind",
                )
            if view.resolve(endpoint) != endpoint:
                corpus_id: str | None = None
                detail = "does not resolve exactly"
                if isinstance(view, _WorldReadView):
                    located = view.locate(endpoint)
                    if isinstance(located, NotPresent):
                        corpus_id = view.corpus_of(endpoint)
                        detail = f"is recorded in {corpus_id}, a covered corpus with no carrier here"
                    elif isinstance(located, Unknown):
                        detail = "is unknown to this epoch"
                raise CoreferenceEndpointRefused(
                    f"{record.id}: {endpoint!r} {detail}", endpoint=endpoint, reason="unresolved", corpus_id=corpus_id
                )
            kinds.append(view.get(endpoint).kind)
        if kinds[0] != kinds[1]:
            raise CoreferenceEndpointRefused(
                f"{record.id}: endpoints are of two kinds ({kinds[0]!r}, {kinds[1]!r}); a coreference claim names one kind",
                endpoint=attestation.endpoints[1],
                reason="kind-mismatch",
            )

    def supersede(self, successor: Node, *, of: str) -> Node:
        """Mint a proposition, composite or reservation-assignment successor without touching its predecessor."""
        self._authority.require("corpus-write", (successor.kind,))
        with self._operation:
            self._require_pins_agree()
            self._refuse_family_kinds(successor)
            try:
                predecessor = self._view.get(of)
            except RefError as caught:
                raise RelocationTargetMissing(
                    f"{of}: the target no longer resolves in this corpus; a concurrent move or deletion removed it"
                ) from caught
            predecessor_id = predecessor.id
            if predecessor.kind != successor.kind or successor.kind not in (
                "proposition",
                "composite",
                "reservation-assignment",
            ):
                raise FamilyKindUnsupported(
                    f"supersede operates on a proposition, a composite or a reservation assignment and its "
                    f"same-kind successor; found {predecessor.kind!r} → {successor.kind!r}"
                )
            self._refuse_already_minted(successor)
            self._refuse_malformed_supersede_successor(successor)
            if any(relation.predicate == stored.SUPERSEDES for relation in successor.relations):
                raise ValidationRefused(f"{successor.id}: supersedes relations are authored by the adapter")
            if successor.kind == "reservation-assignment":
                named = stored.reservation_assignment_value(successor).predecessor
                if named != predecessor_id:
                    raise ValidationRefused(
                        f"{successor.id}: the successor names predecessor {named!r}, not the superseded "
                        f"{predecessor_id!r}"
                    )
            try:
                successor_identity = stored.recompute_semantic_hash(successor)
            except IdentityError as caught:
                raise ValidationRefused(f"{successor.id}: refused by document validation: {caught}") from caught
            if successor_identity == stored.recompute_semantic_hash(predecessor):
                raise SupersedeIdentityUnchanged(
                    f"{successor.id}: successor semantic identity is unchanged; use revise instead"
                )
            candidate = successor.model_copy(
                update={
                    "relations": [
                        *successor.relations,
                        Relation(source=successor.id, predicate=stored.SUPERSEDES, target=predecessor_id),
                    ]
                }
            )
            self._refuse(candidate)
            try:
                self._view.get(predecessor_id)
            except RefError as caught:
                raise RelocationTargetMissing(
                    f"{of}: the target no longer resolves in this corpus; a concurrent move or deletion removed it"
                ) from caught
            return self._corpus.add(candidate)

    def revise(self, node: Node) -> Node:
        """Replace proposition prose or a dataset within the boundary."""
        self._authority.require("corpus-write", (node.kind,))
        with self._operation:
            self._require_pins_agree()
            try:
                existing = self._corpus.index.by_uid.get(node.uid)
            except TypeError as caught:
                raise ValidationRefused(f"{node.id}: refused by document validation: malformed uid") from caught
            if existing is None or existing.id != node.id:
                self._refuse_family_kinds(node)
                raise RevisionTargetMissing(f"{node.id}: exact uid and id do not identify a local node")
            current = self._view.get(node.id)
            self._authority.require("corpus-write", (current.kind,))
            if current.kind == "dataset":
                return self._revise_dataset_locked(node, current)
            self._refuse_family_kinds(node)
            if current.kind != node.kind or node.kind not in PROSE_REVISABLE_KINDS:
                raise ReviseKindImmutable(
                    f"{node.id}: revise accepts only datasets and the prose of {PROSE_REVISABLE_KINDS}"
                )
            self._refuse_invalid(node)
            if not all(isinstance(relation, Relation) for relation in node.relations):
                raise ValidationRefused(f"{node.id}: refused by document validation: malformed relation")
            if stored.display_facet_malformed(node):
                raise ValidationRefused(f"{node.id}: refused by document validation: malformed display facet")
            try:
                candidate_digest = stored.recompute_semantic_hash(node)
            except IdentityError as caught:
                raise ValidationRefused(f"{node.id}: refused by document validation: {caught}") from caught
            if candidate_digest != stored.recompute_semantic_hash(current):
                raise ReviseOutsideAllowlist(f"{node.id}: semantic fields require supersede")

            candidate_fields = node.model_dump()
            current_fields = current.model_dump()
            for fields in (candidate_fields, current_fields):
                fields.pop("title")
                fields.pop("body")
                fields["facets"].pop(stored.DISPLAY_FACET, None)
            if candidate_fields != current_fields:
                raise ReviseOutsideAllowlist(f"{node.id}: revision changes a field outside display prose")
            if node.kind == "dataset-overlap":
                self._refuse_facets(node, provenance=True)
            self._refuse_rendering(node)
            return self._corpus.add(node)

    _DATASET_REVISION_FACETS = frozenset({stored.EMPIRICAL_OBSERVATION_FACET, stored.DISPLAY_FACET})

    def _revise_dataset_locked(self, node: Node, current: Node) -> Node:
        """Apply the dataset interpretation-and-prose boundary."""
        self._require_pins_agree()
        self._authority.require("corpus-write", (current.kind,))
        candidate_fields = node.model_dump()
        current_fields = current.model_dump()
        for fields in (candidate_fields, current_fields):
            fields.pop("title")
            fields.pop("body")
            facets = fields["facets"]
            fields["facets"] = {
                key: value
                for key, value in facets.items()
                if key not in self._DATASET_REVISION_FACETS and key != stored.SEMANTIC_IDENTITY_FACET and "/" not in key
            }
        if candidate_fields != current_fields:
            moved = sorted(
                key
                for key in set(candidate_fields) | set(current_fields)
                if candidate_fields.get(key) != current_fields.get(key)
            )
            raise ReviseOutsideAllowlist(f"{node.id}: a dataset revision preserves {', '.join(moved)}")
        before = current.facets.get(stored.EMPIRICAL_OBSERVATION_FACET)
        after = node.facets.get(stored.EMPIRICAL_OBSERVATION_FACET)
        if before is not None and after is None:
            raise ReviseOutsideAllowlist(
                f"{node.id}: removing {stored.EMPIRICAL_OBSERVATION_FACET!r} withdraws standing; that is a "
                "record-level act the correction lifecycle has not designed"
            )
        for key, payload in node.facets.items():
            facet = self._profile.facets.get(key)
            if facet is not None:
                validate_payload(facet, payload, where=node.id)
        if after is not None:

            def without_attester(payload: dict) -> dict:
                return {key: value for key, value in payload.items() if key != "attested_by"}

            declaration_changed = before is None or without_attester(before) != without_attester(after)
            if declaration_changed:
                expected = self._authority.actor
            else:
                assert before is not None
                expected = before["attested_by"]
            if after.get("attested_by") != expected:
                raise ActorMismatch(
                    f"{node.id}: a {'changed' if declaration_changed else 'unchanged'} declaration names attester "
                    f"{after.get('attested_by')!r}, expected {expected!r}"
                )
        if stored.display_facet_malformed(node):
            raise ValidationRefused(f"{node.id}: refused by document validation: malformed display facet")
        restamped = stored.stamp_semantic_identity(node.model_copy(deep=True))
        self._refuse_invalid(restamped)
        self._refuse_facets(restamped, provenance=True)
        self._refuse_governed_stamp(restamped)
        self._refuse_rendering(restamped)
        return self._corpus.add(restamped)

    def _validate_import_bundle(
        self, records: tuple[Node, ...], evidence: DerivationEvidence
    ) -> tuple[tuple[str, ...], list[CreateOp]]:
        seen_ids: set[str] = set()
        seen_uids: set[str] = set()
        seen_paths: set[str] = set()
        for record in records:
            if type(record) is not Node:
                raise ImportRefused("an import member must be a Node")
            if record.kind in COORDINATION_KINDS:
                raise ImportRefused(
                    f"{record.id}: coordination records are replicated with their corpus, never imported",
                    member=record.id,
                )
            try:
                self._refuse_invalid(record)
                path = self._relative_path(record)
                self._refuse_governed_stamp(record)
                covered = stored.COVERED_FACETS.get(record.kind)
                if covered and covered[0] not in record.facets:
                    raise ValidationRefused(f"{record.id}: required {covered[0]!r} facet is missing")
            except ScienceError as caught:
                raise ImportRefused(str(caught), member=record.id) from caught
            seen_deprecated_ids: set[str] = set()
            for deprecated_id in record.deprecated_ids:
                if deprecated_id == record.id:
                    raise ImportRefused(
                        f"{record.id}: identity claim {deprecated_id!r} is both live and deprecated in one member",
                        member=record.id,
                    )
                if deprecated_id in seen_deprecated_ids:
                    raise ImportRefused(
                        f"{record.id}: duplicate deprecated identity claim {deprecated_id!r} in one member",
                        member=record.id,
                    )
                seen_deprecated_ids.add(deprecated_id)
            if record.id in seen_ids:
                raise ImportRefused(f"{record.id}: duplicate id in import bundle", member=record.id)
            if record.uid in seen_uids:
                raise ImportRefused(f"{record.id}: duplicate uid in import bundle", member=record.id)
            if path in seen_paths:
                raise ImportRefused(f"{record.id}: duplicate destination path in import bundle", member=record.id)
            if path in self._corpus.manifest:
                raise BundleMemberHeld(f"{record.id}: destination path is already held", member=record.id)
            seen_ids.add(record.id)
            seen_uids.add(record.uid)
            seen_paths.add(path)

        union_index = Index.build(self._view.iter_stored())
        for record in records:
            try:
                union_index.assert_addable(record)
            except CollisionError as caught:
                raise BundleMemberHeld(str(caught), member=record.id) from caught
            union_index.upsert(record)
        union = _ImportView(self._view, records, union_index)
        for record in records:
            try:
                self._refuse(record, document_validated=True, view=union, provenance=True)
                if record.kind == "act-report":
                    self._refuse_malformed_act_report(record)
            except (RecordAlreadyMinted, CollisionRefused) as caught:
                raise BundleMemberHeld(str(caught), member=record.id) from caught
            except ScienceError as caught:
                raise ImportRefused(str(caught), member=record.id) from caught

        for record in records:
            if record.kind == "retraction":
                try:
                    facet = self._validated_retraction(record)
                    self._resolve_retraction_target(record, union)
                    if facet["target"]["arm"] == "snapshot":
                        self._resolve_snapshot_target(record, self.corpus_id)
                except ScienceError as caught:
                    raise ImportRefused(str(caught), member=record.id) from caught
            elif record.kind == "coreference-attestation":
                try:
                    attestation = self._validated_coreference(record)
                    self._resolve_coreference_endpoints(record, attestation, union)
                except ScienceError as caught:
                    raise ImportRefused(str(caught), member=record.id) from caught

        cycle_edges = self._import_cycle_edges(records)
        if cycle_edges:
            raise ImportRefused(
                f"retraction graph contains a cycle through {cycle_edges!r}",
                cycle_edges=cycle_edges,
            )

        # Local, because `beliefs.audit` imports this module: the audit reads a
        # corpus, and the import boundary recomputes with the audit's checks.
        # The three value types the signature names live in `beliefs.evidence`,
        # which imports neither side.
        from beliefs.audit import check_assessment, check_verification

        findings = {
            f"unresolved: {record.id} -> {relation.target}"
            for record in records
            for relation in record.relations
            if not union.holds(relation.target)
        }
        for record in records:
            try:
                if record.kind == "verification":
                    outcome = check_verification(union, record, evidence=evidence, profile=self.profile)
                elif record.kind == "assessment":
                    outcome = check_assessment(union, record, evidence=evidence, profile=self._profile)
                else:
                    continue
            except ScienceError as caught:
                raise ImportRefused(str(caught), member=record.id) from caught
            contradiction = outcome.contradiction
            if contradiction is not None:
                raise ImportRefused(f"{contradiction.message}: {contradiction.detail}", member=record.id)
            if not outcome.checked:
                findings.add(f"derivation-unchecked: {record.id}: {outcome.reason}")
        payload = [self._validated_import_op(record) for record in records]
        return tuple(sorted(findings)), payload

    def _import_cycle_edges(self, records: tuple[Node, ...]) -> tuple[tuple[str, str], ...]:
        targets: dict[str, list[str]] = {}
        for record in (*tuple(self._view.iter_stored()), *records):
            if record.kind != "retraction":
                continue
            try:
                target = self._validated_retraction(record)["target"]
            except ScienceError as caught:
                raise ImportRefused(str(caught), member=record.id) from caught
            if target["arm"] == "node":
                targets.setdefault(target["resolved"], []).append(record.id)
        graph = {target: tuple(sorted(children)) for target, children in targets.items()}
        return _cycle_edges(graph)

    @staticmethod
    def _resolve_retraction_target(
        record: Node, view: ReadView | WorldReadView | _ImportView | _CheckView | _CapturedCheckView
    ) -> None:
        target = _validated_retraction_target(record)
        if target["arm"] == "node":
            if target["resolved"].partition(":")[0] not in ELIGIBLE_RETRACTION_TARGET_KINDS:
                raise RetractionTargetIneligible(
                    f"{record.id}: node target kind is outside {ELIGIBLE_RETRACTION_TARGET_KINDS}"
                )
            resolved = view.resolve(target["ref"])
            if resolved is None or resolved != target["resolved"]:
                raise RetractionTargetUnresolvable(f"{record.id}: node target does not resolve exactly")
            resolved_target = view.get(resolved)
            if resolved_target.kind not in ELIGIBLE_RETRACTION_TARGET_KINDS:
                raise RetractionTargetIneligible(
                    f"{record.id}: resolved node target kind is outside {ELIGIBLE_RETRACTION_TARGET_KINDS}"
                )
            if stored.stored_semantic_hash(resolved_target) != target["content_identity"]:
                raise RetractionTargetUnresolvable(f"{record.id}: node target content identity does not resolve")
            return
        if target["arm"] == "snapshot":
            if target["subject_kind"] not in stored.SNAPSHOT_SUBJECT_KINDS:
                raise RetractionTargetIneligible(
                    f"{record.id}: snapshot subject kind is outside {stored.SNAPSHOT_SUBJECT_KINDS}"
                )
            return  # retained-epoch resolution is the writer's (_resolve_snapshot_target); a view has no world
        resolved = view.resolve(target["dataset"])
        if target["resolved"].partition(":")[0] != "dataset":
            raise RetractionTargetIneligible(f"{record.id}: a route target must name a dataset")
        if resolved is None or resolved != target["resolved"]:
            raise RetractionTargetUnresolvable(f"{record.id}: route dataset does not resolve exactly")
        dataset = view.get(resolved)
        if dataset.kind != "dataset":
            raise RetractionTargetIneligible(f"{record.id}: a route target must resolve to a dataset")
        if stored.stored_semantic_hash(dataset) != target["content_identity"]:
            raise RetractionTargetUnresolvable(f"{record.id}: route dataset content identity does not resolve")
        if not any(route.get("identity") == target["route_identity"] for route in stored.basis_routes(dataset)):
            raise RetractionTargetUnresolvable(
                f"{record.id}: route identity {target['route_identity']!r} is absent from the stamped basis"
            )

    def _resolve_snapshot_target(self, record: Node, corpus_id: str) -> None:
        """A snapshot arm resolves iff a retained epoch carries the
        identity and this corpus is in that snapshot's coverage; a successor
        must be retained and must not be the target."""
        target = _validated_retraction_target(record)
        if target["arm"] != "snapshot":
            return
        if type(corpus_id) is not str:
            raise TypeError("a snapshot target is resolved against the writing corpus's id")
        if self._snapshot_resolver is None:
            raise RetractionTargetUnresolvable(
                f"{record.id}: a snapshot target needs the world's retained epochs, and this writer reaches none"
            )
        retained = self._snapshot_resolver.retained(target["subject_kind"])
        identity = target["subject_identity"]
        if identity not in retained:
            raise RetractionTargetUnresolvable(f"{record.id}: no retained epoch carries producer snapshot {identity}")
        if corpus_id not in retained[identity]:
            raise RetractionTargetUnresolvable(
                f"{record.id}: corpus {corpus_id} is outside the coverage of producer snapshot {identity}"
            )
        successor = record.facets[stored.RETRACTION_FACET].get("successor")
        if successor is not None:
            if successor == identity:
                raise ValidationRefused(f"{record.id}: a snapshot retraction's successor is not its target")
            if successor not in retained:
                raise RetractionTargetUnresolvable(
                    f"{record.id}: successor {successor} is not a retained producer snapshot"
                )

    def _refuse_r20_contradiction(self, record: Node) -> None:
        """A stored spec restores, or the record is refused: the r20 pair is
        `restore`'s `UnfreezableSpec`, surfaced as document validation; every
        other malformedness propagates as `restore` raised it."""
        if record.kind != "analysis-spec":
            return
        try:
            stored.analysis_spec_value(record, profile=self._profile)
        except UnfreezableSpec as caught:
            raise ValidationRefused(f"{record.id}: {caught}") from caught

    def _refuse_estimand_target_mismatch(self, record: Node, *, view: ReadView | _ImportView | MountCitations) -> None:
        """The spec's estimand names the claim its target
        record carries — both the identity and the operator, since a stored
        estimand carries the two as independent members with no preimage — and
        is admitted for that claim (R12): the stored reader restores shape only,
        so admission is checked here, over the claim's decodable admitting set
        (retired declarations included)."""
        from beliefs.decode import claim_from_stored
        from beliefs.errors import EstimandError
        from beliefs.estimand import admit_estimand
        from beliefs.projection import claim_identity
        from beliefs.resolution import build_snapshot

        spec = stored.analysis_spec_value(record, profile=self._profile)
        if not view.holds(spec.target):
            raise ValidationRefused(
                f"{record.id}: estimand-target-unresolvable: target {spec.target!r} does not resolve in this corpus; "
                "a cross-corpus target is world-resolution's read"
            )
        target = view.get(spec.target)
        if target.kind != "proposition":
            raise ValidationRefused(f"{record.id}: estimand-target-unresolvable: {spec.target!r} is not a proposition")
        # Identities only: the boundary consults no vocabulary, so every binding is not-consulted and nothing refuses here.
        claim, _receipt = claim_from_stored(target, profile=self._profile, snapshot=build_snapshot(readable={}))
        if spec.estimand.claim != claim_identity(claim):
            raise ValidationRefused(
                f"{record.id}: estimand-target-mismatch: the estimand answers claim {spec.estimand.claim[:12]}…, "
                f"the target record carries {claim_identity(claim)[:12]}…"
            )
        if spec.estimand.operator != claim.operator:
            raise ValidationRefused(
                f"{record.id}: estimand-target-mismatch: the estimand's operator {spec.estimand.operator!r} is not the "
                f"target's {claim.operator!r} — a stored pair with the true hash and another operator"
            )
        try:
            admit_estimand(self._profile, spec.estimand, claim, authoring=False)
        except EstimandError as refused:
            raise ValidationRefused(f"{record.id}: estimand-not-admitted: {refused}") from refused

    def _refuse_registers(self, spec: FrozenSpec, *, view: ReadView | _ImportView | MountCitations) -> None:
        """Every register the spec cites is current (design §9.3): a held
        `assumptions-register` record whose `describes` names an activated domain
        contract at the identity this profile pins for it. `freeze` checked only
        the ids' form; the door is where the corpus and the profile are."""
        pins = _domain_pins(self._profile)
        for cited in spec.registers:
            if not view.holds(cited):
                raise RegisterNotCurrent(f"{spec.identity[:12]}…: cited register {cited} is not held")
            record = view.get(cited)
            if record.kind != REGISTER_KIND:
                raise RegisterNotCurrent(f"{spec.identity[:12]}…: {cited} is a {record.kind!r}, not a register")
            try:
                register = register_from_stored(record)
            except MalformedRecord as refused:
                raise RegisterNotCurrent(
                    f"{spec.identity[:12]}…: cited register {cited} is malformed: {refused}"
                ) from refused
            namespace, _, identity = register.describes.partition(":")
            if namespace not in pins:
                raise RegisterNotCurrent(
                    f"{spec.identity[:12]}…: cited register {cited} describes {namespace!r}, which this profile "
                    f"does not activate; activated domain contracts are {sorted(pins)}"
                )
            if identity != pins[namespace]:
                raise RegisterNotCurrent(
                    f"{spec.identity[:12]}…: cited register {cited} describes {namespace!r} at "
                    f"{identity[:12]}…, not the pinned {pins[namespace][:12]}…; a contract successor needs a new "
                    "register revision"
                )

    @staticmethod
    def _refuse_malformed_act_report(record: Node) -> None:
        try:
            stored.act_report_facet(record)
        except MalformedRecord as caught:
            raise ValidationRefused(str(caught)) from caught

    def _refuse_dataset_shape(self, node: Node) -> None:
        """The request-only half of a dataset's validation, run before an
        acquisition opens its intent: family,
        document, registry membership and every facet payload's shape. Nothing
        here reads the view — the report the record will name does not exist
        yet — so `attested_by`, bearer and validity are the close's."""
        self._refuse_family_kinds(node)
        self._refuse_invalid(node)
        self._refuse_facet_shapes(node)

    def _refuse_acquired_dataset(self, node: Node, report: Node) -> None:
        """Validate a dataset the acquisition mints beside its report: the report is an arriving member of the
        same transaction, so `retrieval` resolves through the overlay exactly as
        an import's members resolve through theirs. The attester is the bound
        actor — `provenance` is not set."""
        self._refuse_family_kinds(node)
        union_index = Index.build(self._view.iter_stored())
        try:
            union_index.assert_addable(report)
            union_index.upsert(report)
            union_index.assert_addable(node)
        except CollisionError as caught:
            raise CollisionRefused(str(caught)) from caught
        self._refuse(node, view=_ImportView(self._view, (report,), union_index))
        self._refuse_foreign_closure_actor(node)

    def _import_report(
        self,
        intent: OperationIntent,
        *,
        observer: str,
        instrument: str,
        opened_at: str,
        closed_at: str,
        refs: tuple[str, ...],
        findings: tuple[str, ...],
    ) -> report_values.ActReport:
        return boundary_values._mint_import_report(  # pyright: ignore[reportPrivateUsage]
            intent,
            subject=self._corpus.store.root.name,
            observer=observer,
            instrument=instrument,
            opened_at=opened_at,
            closed_at=closed_at,
            refs=refs,
            findings=findings,
        )

    def _relocation_report(
        self,
        intent: OperationIntent,
        *,
        subject: str,
        observer: str,
        instrument: str,
        opened_at: str,
        closed_at: str,
        outcome: report_values.Moved | report_values.Consolidated,
    ) -> report_values.ActReport:
        return boundary_values._mint_relocation_report(  # pyright: ignore[reportPrivateUsage]
            intent,
            subject=subject,
            corpus=self.corpus_id,
            observer=observer,
            instrument=instrument,
            opened_at=opened_at,
            closed_at=closed_at,
            outcome=outcome,
        )

    def _relative_path(self, record: Node) -> str:
        return self._corpus.store.path_for(record.id).relative_to(self._corpus.store.root).as_posix()

    def _create_op(self, record: Node) -> CreateOp:
        return CreateOp(path=self._relative_path(record), content=node_to_markdown(record).encode("utf-8"))

    def _validated_import_op(self, record: Node) -> CreateOp:
        try:
            content = self._refuse_rendering(record)
        except ValidationRefused as caught:
            raise ImportRefused(str(caught), member=record.id) from caught
        return CreateOp(path=self._relative_path(record), content=content)

    def _settle(self) -> None:
        """Recover and rebuild an unresolved root before any state-dependent read."""
        state = self._state
        if not state.unresolved:
            return
        if state.recover is not None:
            state.recover(state.corpus.store.root)
        self._require_pins_agree()
        self._reconstruct()
        state.unresolved = False

    def _reconstruct(self) -> None:
        corpus = Corpus(self._corpus.store.root, executor_factory=self._state.executors)
        self._state.corpus = corpus
        self._state.view = ReadView(corpus)

    # --- the refusals, in order ---------------------------------------------

    @staticmethod
    def _validated_retraction(record: Node) -> dict:
        CorpusWriter._refuse_invalid(record)
        if record.kind != "retraction":
            raise ValidationRefused(f"{record.id}: retract accepts a stored retraction only")
        facet = _validated_retraction_facet(record)
        target = facet["target"]
        successor = facet.get("successor")
        stamp = record.facets.get(stored.SEMANTIC_IDENTITY_FACET)
        if not isinstance(stamp, dict) or set(stamp) != {"digest"} or type(stamp["digest"]) is not str:
            raise ValidationRefused(f"{record.id}: refused by retraction stamp validation")
        try:
            if stored.semantic_hash_missing(record) or stored.semantic_hash_disagrees(record):
                raise ValidationRefused(f"{record.id}: refused by retraction stamp validation")
        except IdentityError as caught:
            raise ValidationRefused(f"{record.id}: refused by retraction stamp validation: {caught}") from caught
        target_value: stored.NodeTarget | stored.RouteTarget | stored.SnapshotTarget
        if target["arm"] == "node":
            target_value = stored.NodeTarget(target["ref"], target["resolved"], target["content_identity"])
        elif target["arm"] == "route":
            target_value = stored.RouteTarget(
                target["dataset"],
                target["resolved"],
                target["content_identity"],
                target["route_identity"],
            )
        else:
            target_value = stored.SnapshotTarget(target["subject_kind"], target["subject_identity"])
        expected = stored.retraction_node(
            title=record.title,
            target=target_value,
            reason=facet["reason"],
            rationale=facet["rationale"],
            grounds=facet["grounds"],
            actor=facet["actor"],
            event_token=facet["event_token"],
            successor=successor,
        )
        if record.id != expected.id or record.facets != expected.facets or record.relations != expected.relations:
            raise MalformedRecord(f"{record.id}: retraction does not match the controlled stored shape")
        return facet

    def _refuse_foreign_closure_actor(self, node: Node) -> None:
        """A run closure added directly must name the bound actor."""
        if node.kind != "run" or stored.RUN_CLOSURE_FACET not in node.facets:
            return
        from beliefs.runrecord import decode_run_closure

        named = decode_run_closure(node).occurrence.actor
        if named != self._authority.actor:
            raise ActorMismatch(
                f"{node.id}: the run closure names actor {named!r}, not the bound {self._authority.actor!r}"
            )

    def _refuse_family_kinds(self, node: Node, *, admitted_kind: str | None = None) -> None:
        if node.kind in PUBLICATION_KINDS:
            raise CoordinationKindUnsupported(f"{node.kind!r} is minted only by the publish doors")
        if node.kind in COORDINATION_KINDS:
            raise CoordinationKindUnsupported(f"{node.kind!r} enters through the coordination family door")
        profile = (
            self._coordination_resolver.profile(self._corpus.store.root)
            if self._coordination_resolver is not None
            else None
        )
        if profile is not None and node.kind in profile.coordination_kinds:
            raise CoordinationKindUnsupported(f"{node.kind!r} enters through the coordination family door")
        if node.kind == "holdings-observation":
            raise WriteRefused("a holdings observation is minted only by the acts boundary")
        if node.kind == "retraction" and admitted_kind != "retraction":
            raise WriteRefused("a retraction enters through retract")
        if node.kind == "coreference-attestation" and admitted_kind != "coreference-attestation":
            raise WriteRefused("a coreference attestation enters through attest_coreference")
        if node.kind == "act-report":
            raise WriteRefused("an act-report is minted by the boundary and stored by import")

    def _refuse_malformed_supersede_successor(self, successor: Node) -> None:
        if not all(isinstance(relation, Relation) for relation in successor.relations):
            raise ValidationRefused(f"{successor.id}: refused by document validation: malformed relation")
        self._refuse_invalid(successor)

    def _refuse(
        self,
        node: Node,
        *,
        document_validated: bool = False,
        view: ReadView | _ImportView | None = None,
        provenance: bool = False,
    ) -> None:
        with self._citing():
            self._refuse_cited(node, document_validated=document_validated, view=view, provenance=provenance)

    def _refuse_cited(
        self,
        node: Node,
        *,
        document_validated: bool = False,
        view: ReadView | _ImportView | MountCitations | None = None,
        provenance: bool = False,
    ) -> None:
        self._refuse_facetless_world_kind(node)
        view = self._citation_view() if view is None else view
        self._refuse_already_minted(node)
        self._refuse_source(node, provenance=provenance)
        self._refuse_dataset_basis(node)
        if node.kind == "source-assertion":
            self._refuse_source_assertion_cited(
                node, document_validated=document_validated, view=view, provenance=provenance
            )
        self._refuse_assesses_target_kind(node, view=view)
        self._refuse_ineligible(node, view=view)
        if stored.display_facet_malformed(node):
            raise ValidationRefused(f"{node.id}: refused by document validation: malformed display facet")
        if not document_validated:
            self._refuse_invalid(node)
        self._refuse_facets(node, view=view, provenance=provenance)
        self._refuse_measurement_record(node, view=view)
        if node.kind == "verification":
            self._refuse_verification(node, view=self._view if view is None else view)
        if node.kind == "analysis-spec":
            self._refuse_r20_contradiction(node)
            self._refuse_estimand_target_mismatch(node, view=self._view if view is None else view)
            self._refuse_registers(
                stored.analysis_spec_value(node, profile=self._profile), view=self._view if view is None else view
            )
        reading = self._view if view is None else view
        self._refuse_supersedes_same_kind(node, view=reading)
        if node.kind == "composite":
            self._refuse_composite(node, view=reading)
        refuse_relations(node, self._profile)
        self._refuse_governed_stamp(node)
        self._refuse_rendering(node)
        self._refuse_collision(node)

    def _refuse_measurement_record(self, node: Node, *, view: ReadView | _ImportView | MountCitations) -> None:
        """Profile and held-record checks after the canonical facet reader."""

        def refuse(clause: str, detail: str) -> None:
            raise MeasurementRecordRefused(f"{node.id}: {clause}: {detail}")

        def checked(clause: str, check: Callable[[], object]) -> None:
            try:
                check()
            except ScienceError as exc:
                if isinstance(exc, MeasurementRecordRefused):
                    raise type(exc)(f"{node.id}: {clause}: {exc}") from exc
                refuse(clause, str(exc))

        def held_calibration_record(address: str) -> Node:
            from beliefs.errors import CalibrationNotQualified

            if view.resolve(address) != address:
                raise CalibrationNotQualified(f"calibration: record {address!r} is not held")
            return view.get(address)

        def held_procedure(address: str, clause: str, *, authority: bool = False) -> Procedure:
            if view.resolve(address) != address:
                refuse(clause, f"procedure {address!r} is not held")
            try:
                value = procedure_from_stored(view.get(address))
            except ScienceError as exc:
                raise MeasurementRecordRefused(f"{node.id}: {clause}: {exc}") from exc
            if authority and not value.is_authority:
                refuse(clause, f"procedure {address!r} is not a scale authority")
            return value

        def scope(clause: str, raw: Mapping[str, object]) -> None:
            try:
                typed = type_restriction_map(self._profile, raw)
            except MalformedRestriction as exc:
                raise MeasurementRecordRefused(f"{node.id}: {clause}: {exc}") from exc
            if scope_projection(typed) != raw:
                refuse(clause, "resolve authoring references with type_restriction_map before building the record")
            classes: dict[str, str] = {}
            for address in sorted(walk_measurement_dependencies(typed, self._profile).references):
                # Citation view failures keep their own types and payloads.
                if view.resolve(address) != address:
                    refuse(clause, f"classification rule {address!r} is not held")
                held = view.get(address)
                if held.id != address:
                    refuse(clause, f"held view returned {held.id!r} for {address!r}")
                try:
                    classes[address] = rule_from_stored(held).classes
                except MalformedRecord as exc:
                    raise MeasurementRecordRefused(f"{node.id}: {clause}: {exc}") from exc
            try:
                check_held_rule_scope(self._profile, typed, classes_of=classes.__getitem__)
            except MalformedRestriction as exc:
                raise MeasurementRecordRefused(f"{node.id}: {clause}: {exc}") from exc

        if node.kind == PROCEDURE_KIND:
            procedure = procedure_from_stored(node)
            declaration = self._profile.procedure_kinds.get(procedure.kind)
            if declaration is None:
                refuse("kind", f"undeclared procedure kind {procedure.kind!r}")
            assert declaration is not None
            for observable in procedure.yields:
                checked("yields", lambda observable=observable: check_observable(self._profile, observable))
            if procedure.validated_in != "unknown":
                scope("validated_in", scope_projection(procedure.validated_in))
            if isinstance(procedure.scale, SameAs):
                held_procedure(procedure.scale.authority, "scale.same_as", authority=True)
            if (procedure.inputs is not None) != declaration.fills_within_model:
                refuse("inputs", "inputs are present exactly for a kind that fills_within_model")
        elif node.kind == MAPPING_KIND:
            mapping = mapping_from_stored(node)
            for clause, sort in (("source_sort", mapping.source_sort), ("target_sort", mapping.target_sort)):
                if sort not in self._profile.sorts:
                    refuse(clause, f"undeclared sort {sort!r}")
            if mapping.aggregation is not None and mapping.aggregation not in self._profile.aggregation_rules:
                refuse("aggregation", f"undeclared aggregation rule {mapping.aggregation!r}")
        elif node.kind == RULE_KIND:
            rule = rule_from_stored(node)
            if rule.classes not in self._profile.sorts:
                refuse("classes", f"undeclared sort {rule.classes!r}")
            for observable in rule.reads:
                checked("reads", lambda observable=observable: check_observable(self._profile, observable))
        elif node.kind == PROXY_KIND:
            proxy = proxy_from_stored(node)
            checked("source.observable", lambda: check_observable(self._profile, proxy.source.observable))
            source = held_procedure(proxy.source.procedure, "source.procedure")
            target_observable = proxy.target.observable
            if target_observable is not None:
                checked("target.observable", lambda: check_observable(self._profile, target_observable))
            authority = None
            if proxy.target.scale_of is not None:
                authority = held_procedure(proxy.target.scale_of, "target.scale_of", authority=True)
                checked("crosswalk", lambda: check_crosswalk(proxy, source, authority))
            scope("validity", scope_projection(proxy.validity))
            basis = proxy.basis
            if isinstance(basis, Calibration):
                checked("basis.calibration.calibrated", lambda: check_observable(self._profile, basis.calibrated))
                transfer = basis.transfer
                if authority is not None:
                    differs = basis.calibrated not in authority.yields
                    if differs and transfer is None:
                        refuse("basis.calibration.transfer", "calibration-transfer-missing")
                    if not differs and transfer is not None:
                        refuse("basis.calibration.transfer", "calibration-transfer-redundant")
                if transfer is not None:
                    checked("basis.calibration.transfer", lambda: check_instance(self._profile, transfer))
                calibration_scope = held_scope_reader(
                    self._profile,
                    holds=lambda address: view.resolve(address) == address,
                    read=view.get,
                )
                checked(
                    "basis.calibration",
                    lambda: qualify_calibration(
                        proxy, held_calibration_record, self._profile, scope_compare=calibration_scope.compare
                    ),
                )
            else:
                checked("basis.assumption", lambda: check_instance(self._profile, basis))

    def _refuse_facetless_world_kind(self, node: Node) -> None:
        """A governed world kind without a facet cannot mint an empty claimant."""
        kind = self._profile.kinds.get(node.kind)
        if kind is not None and kind.role == "world" and kind.domain is not None and not kind.facets:
            raise KindNotMintedHere(f"{node.kind!r} declares no facet, so nothing mints it")

    def _refuse_facet_shapes(self, node: Node) -> None:
        """The view-free half: registry membership and every facet payload's shape."""
        try:
            self._profile.validate_document(node)
        except UnknownKindError as caught:
            raise ValidationRefused(f"{node.id}: kind-unknown: {caught}") from caught
        except FacetError as caught:
            code = self._profile.document_violations(node)[0].code
            raise ValidationRefused(f"{node.id}: {code}: {caught}") from caught
        for key, payload in node.facets.items():
            facet = self._profile.facets.get(key)
            if facet is not None:
                validate_payload(facet, payload, where=node.id)
        # Decode at the boundary; `MalformedRecord` propagates, as `_refuse_verification` lets its decode's.
        if node.kind == "dataset-overlap":
            stored.dataset_overlap_value(node)
        elif node.kind == "exposure-event":
            stored.exposure_event_value(node)
        elif node.kind == "reservation-assignment":
            stored.reservation_assignment_value(node)
        elif node.kind == REGISTER_KIND:
            register_from_stored(node)
        elif node.kind == PROCEDURE_KIND:
            procedure_from_stored(node)
        elif node.kind == MAPPING_KIND:
            mapping_from_stored(node)
        elif node.kind == PROXY_KIND:
            proxy_from_stored(node)
        elif node.kind == RULE_KIND:
            rule_from_stored(node)
        elif node.kind == "source-assertion":
            self._check_source_assertion(node, kind_of=lambda _ref: UNREAD)

    def _refuse_facets(
        self, node: Node, *, view: ReadView | _ImportView | MountCitations | None = None, provenance: bool = False
    ) -> None:
        """Registry, payload, bearer, actor, and acquisition validity. With
        read mounts, bearer and validity are judged over the session; a retrieval
        report is read in the record's own corpus. Provenance
        preserves the attestation of an arriving record."""
        self._refuse_facet_shapes(node)

        with self._citing():
            reading = self._citation_view() if view is None else view
            local = reading if isinstance(reading, _ImportView) else self._view
            judged = (
                self._citations.overlay(reading)
                if self._citations is not None and isinstance(reading, _ImportView)
                else reading
            )
            reason = bearer_refusal(judged, node)
            if reason is not None:
                raise AcquisitionBoundaryRefused(reason)
            payload = node.facets.get(stored.EMPIRICAL_OBSERVATION_FACET)
            if isinstance(payload, dict):
                if not provenance and payload.get("attested_by") != self._authority.actor:
                    raise ActorMismatch(
                        f"{node.id}: the declaration names attester {payload.get('attested_by')!r}, not the bound "
                        f"{self._authority.actor!r}"
                    )
                reason = validity_refusal(judged, node, self._profile, reports=local)
                if reason is not None:
                    raise FacetPayloadRefused(f"{node.id}: {reason}")
            if node.kind == "dataset-overlap":
                comparison = stored.dataset_overlap_value(node)
                if not provenance and comparison.recorded_by != self._authority.actor:
                    raise ActorMismatch(f"{node.id}: comparison recorder differs from the bound actor")
                for address in (comparison.left, comparison.right):
                    if not judged.holds(address):
                        raise MalformedRecord(f"{node.id}: missing comparison endpoint {address}")
                    stored.check_overlap_endpoint(address, judged.get(address))
            elif node.kind == "exposure-event":
                self._refuse_exposure_event(node, view=reading, provenance=provenance)
            elif node.kind == "reservation-assignment":
                self._refuse_reservation_assignment(node, view=reading, provenance=provenance)

    def _refuse_exposure_event(
        self, node: Node, *, view: ReadView | _ImportView | MountCitations, provenance: bool
    ) -> None:
        """An exposure event's edges mirror its facet as a duplicate-free set, every kernel reference
        resolves to a record of the kind its slot names, a fresh write names each record unit by its live
        address (an import or relocation accepts a deprecated one), each unit sort is declared, and the
        recorder is the bound actor (kept as written under provenance)."""
        value = stored.exposure_event_value(node)
        refusal = exposure_event_refusal(
            value,
            node.relations,
            kind_of=lambda ref: view.get(ref).kind if view.holds(ref) else None,
            sorts=self._profile.sorts,
            canonical=_live_address(view),
            fresh=not provenance,
        )
        if refusal is not None:
            raise ReservationRefused(refusal.code, f"{node.id}: {refusal.detail}")
        if not provenance and value.recorded_by != self._authority.actor:
            raise ActorMismatch(
                f"{node.id}: the event names recorder {value.recorded_by!r}, not the bound {self._authority.actor!r}"
            )

    @staticmethod
    def _check_source_assertion(node: Node, *, kind_of: KindOf) -> SourceAssertion:
        """Decode `node` and run `source_assertion_refusal`, translating every refusal into `SourceAssertionRefused`."""
        try:
            value = stored.source_assertion_value(node)
        except MalformedRecord as caught:
            raise SourceAssertionRefused("source-assertion-malformed", str(caught)) from caught
        refusal = source_assertion_refusal(value, node.relations, kind_of=kind_of)
        if refusal is not None:
            raise SourceAssertionRefused(refusal.code, f"{node.id}: {refusal.detail}")
        return value

    def _refuse_source_assertion_cited(
        self,
        node: Node,
        *,
        document_validated: bool,
        view: ReadView | _ImportView | MountCitations,
        provenance: bool,
    ) -> None:
        """Run document validation, record-local checks, and resolution before eligibility on source assertions."""
        if stored.display_facet_malformed(node):
            raise ValidationRefused(f"{node.id}: refused by document validation: malformed display facet")
        if not document_validated:
            self._refuse_invalid(node)
        self._refuse_facet_shapes(node)
        self._refuse_source_assertion(node, view=view, provenance=provenance)

    def _refuse_source_assertion(
        self, node: Node, *, view: ReadView | _ImportView | MountCitations, provenance: bool
    ) -> None:
        """A source assertion's one edge is `anchored_in` to its `source`, both `source` and `proposition`
        resolve by kind, and the recorder is the bound actor (kept as written under provenance)."""
        with self._citing():
            value = self._check_source_assertion(
                node,
                kind_of=lambda ref: view.get(ref).kind if view.holds(ref) else None,
            )
            if not provenance and value.recorded_by != self._authority.actor:
                raise ActorMismatch(
                    f"{node.id}: the source assertion names recorder {value.recorded_by!r}, not the bound "
                    f"{self._authority.actor!r}"
                )

    @staticmethod
    def _refuse_assignment_successor_on_add(node: Node) -> None:
        """`add` mints chain roots only: a record naming a predecessor, or carrying the edge to one, is a
        successor, which enters through `supersede`."""
        named = node.facets.get(stored.RESERVATION_ASSIGNMENT_FACET)
        if (isinstance(named, dict) and "predecessor" in named) or any(
            relation.predicate == stored.SUPERSEDES for relation in node.relations
        ):
            raise FamilyKindUnsupported("a successor enters through supersede")

    @staticmethod
    def _refuse_assignment_chain(node_id: str, value: ReservationAssignment, chain: ReadView | _ImportView) -> None:
        """Judge chain linearity (`chain` × `scope` has one root; each predecessor has at most one
        successor) over the write root or import union, skipping `node_id` itself and any malformed
        neighbour."""
        for other in chain.iter_stored():
            if other.kind != "reservation-assignment" or other.id == node_id:
                continue
            try:
                neighbour = stored.reservation_assignment_value(other)
            except MalformedRecord:
                continue
            if (
                value.predecessor is None
                and neighbour.predecessor is None
                and (neighbour.chain, neighbour.scope) == (value.chain, value.scope)
            ):
                raise ReservationRefused(
                    "assignment-root-exists",
                    f"{node_id}: {other.id} already roots chain {value.chain!r} (scope {value.scope!r})",
                )
            if value.predecessor is not None and neighbour.predecessor == value.predecessor:
                raise ReservationRefused(
                    "assignment-superseded",
                    f"{node_id}: {value.predecessor!r} already has the successor {other.id}; a chain is linear",
                )

    def _refuse_reservation_assignment(
        self, node: Node, *, view: ReadView | _ImportView | MountCitations, provenance: bool
    ) -> None:
        """An assignment's edges mirror its facet (a successor's one `supersedes` edge names its
        `predecessor`, a root carries none), every kernel reference resolves to a record of the kind its
        slot names, `applies` names a program-level assignment, each unit sort is declared, its chain
        (`chain` × `scope`) stays linear, a successor keeps its predecessor's chain, scope and unit shape
        and changes the derivation, every derived change is evidenced and every suspension flagged, and
        the assigner is the bound actor (kept as written under provenance).

        The chain is judged over the write root (or the import's union), never a read mount; the record
        itself is skipped, since import and relocation judge it against a view that already holds it,
        and a malformed neighbour is the audit's finding, not this write's refusal."""
        value = stored.reservation_assignment_value(node)
        canonical = _live_address(view)
        refusal = assignment_record_refusal(
            value,
            node.relations,
            kind_of=lambda ref: view.get(ref).kind if view.holds(ref) else None,
            assignment_of=lambda ref: stored.reservation_assignment_value(view.get(ref)),
            sorts=self._profile.sorts,
            canonical=canonical,
            fresh=not provenance,
        )
        if refusal is not None:
            raise ReservationRefused(refusal.code, f"{node.id}: {refusal.detail}")
        self._refuse_assignment_chain(node.id, value, view if isinstance(view, (ReadView, _ImportView)) else self._view)
        predecessor = (
            None if value.predecessor is None else stored.reservation_assignment_value(view.get(value.predecessor))
        )
        refusal = assignment_succession_refusal(value, predecessor, canonical=canonical)
        if refusal is not None:
            raise ReservationRefused(refusal.code, f"{node.id}: {refusal.detail}")
        if not provenance and value.assigned_by != self._authority.actor:
            raise ActorMismatch(
                f"{node.id}: the assignment names assigner {value.assigned_by!r}, not the bound "
                f"{self._authority.actor!r}"
            )

    @staticmethod
    def _refuse_governed_stamp(node: Node) -> None:
        if node.kind not in stored.SEMANTIC_DOMAINS:
            if stored.SEMANTIC_IDENTITY_FACET in node.facets:
                raise ValidationRefused(f"{node.id}: kind {node.kind!r} has no semantic-identity domain")
            return
        try:
            if stored.semantic_hash_missing(node) or stored.semantic_hash_disagrees(node):
                raise ValidationRefused(f"{node.id}: semantic-identity stamp is missing or stale")
        except IdentityError as caught:
            raise ValidationRefused(f"{node.id}: semantic-identity stamp cannot be recomputed: {caught}") from caught

    def _refuse_composite(self, node: Node, *, view: ReadView | _ImportView | MountCitations) -> None:
        """Re-derived from the stored record: form,
        the relation set, member resolution and identity, classification.
        No vocabulary membership is read — the boundary holds no snapshot."""
        from beliefs import composite as composite_module

        facet = stored.composite_value(node)  # step 1: form (MalformedRecord)
        if facet.shape not in self._profile.composite_grammar.shapes:
            raise CompositeError(
                "composite-shape", f"{node.id}: {facet.shape!r} is not a shape the base contract declares"
            )
        composes = [relation for relation in node.relations if relation.predicate == stored.COMPOSES]
        if reason := composite_module.check_composes_relations(node, facet):
            raise CompositeError("composite-relations-mismatch", reason)
        refs = tuple(relation.target for relation in composes)
        claims = composite_module.restore_members(
            view, facet.members, refs, profile=self._profile, snapshot=composite_module.EMPTY_SNAPSHOT
        )  # steps 2–3
        composite_module.classify(self._profile, facet, claims)  # step 4

    def _refuse_assesses_target_kind(self, node: Node, *, view: ReadView | _ImportView | MountCitations) -> None:
        """`assesses` targets a proposition and nothing else.
        The eligibility predicate reads the run and its observed dataset and
        never the target's kind, so without this an otherwise eligible
        assessment could name a composite and enter the pool `gather` matches."""
        if node.kind != "assessment":
            return
        for relation in node.relations:
            if relation.predicate != stored.ASSESSES:
                continue
            try:
                target = view.get(relation.target)
            except RefError as caught:
                # Not the eligibility predicate's to refuse: it reads the run and
                # its observed datasets and never the target. An edge to a ref
                # that resolves nowhere would let a later `composite:future`
                # establish the forbidden edge by arriving second.
                raise SignatureRefused(
                    f"{node.id}: assesses-target-unresolvable: {relation.target} resolves to no record in this corpus"
                ) from caught
            if target.kind != "proposition":
                raise SignatureRefused(
                    f"{node.id}: assesses-target-kind: an assessment assesses a proposition, not a {target.kind!r} ({relation.target})"
                )

    def _refuse_supersedes_same_kind(self, node: Node, *, view: ReadView | _ImportView | MountCitations) -> None:
        """The `same_kind` rule, on the shared path every route takes
        and outside the `document_validated` shortcut: a `supersedes` edge whose
        target is a record of another kind is a signature violation, whoever
        authored it."""
        rule = self._profile.relations.get(stored.SUPERSEDES)
        if rule is None or not rule.same_kind:
            return
        for relation in node.relations:
            if relation.predicate != stored.SUPERSEDES:
                continue
            try:
                target = view.get(relation.target)
            except RefError:
                continue  # an unresolvable predecessor is the family's refusal (RelocationTargetMissing), not this rule's
            if target.kind != node.kind:
                raise SignatureRefused(
                    f"{node.id}: supersedes-cross-kind: a {node.kind!r} names a {target.kind!r} predecessor "
                    f"({relation.target}); supersedes is same-kind succession"
                )

    def _refuse_verification(self, node: Node, *, view: ReadView | _ImportView | MountCitations) -> None:
        """Self-consistency of a published verification, before the intent: the record decodes — id, report
        identity, edge
        cardinality — and its `verifies` target is an assessment carrying the
        named identity. A report-less verification is admitted on its own
        terms. No run is read: derivation validation is the import's and the
        audit's alone."""
        from beliefs.verify import decode_verification  # local: `audit` imports this module

        decoded = decode_verification(node)  # MalformedRecord propagates: refuse, never repair
        if decoded is None or decoded.assessment is None:
            return
        (edge,) = [relation for relation in node.relations if relation.predicate == stored.VERIFIES]
        if not view.holds(edge.target):
            raise VerificationTargetMismatch(
                f"{node.id}: the verifies target {edge.target!r} resolves to no record here"
            )
        target = view.get(edge.target)
        if target.kind != "assessment":
            raise VerificationTargetMismatch(
                f"{node.id}: the verifies target {edge.target!r} is a {target.kind}, not an assessment"
            )
        identity = stored.assessment_reference(target).identity()
        if identity != decoded.assessment:
            raise VerificationTargetMismatch(
                f"{node.id}: the verifies target carries assessment identity {identity}, not the verification's {decoded.assessment}"
            )

    @staticmethod
    def _refuse_rendering(node: Node) -> bytes:
        try:
            content = node_to_markdown(node).encode("utf-8")
            reparsed = node_from_markdown(content.decode("utf-8"))
        except (
            NodesValidationError,
            PydanticValidationError,
            PydanticSerializationError,
            YAMLError,
            UnicodeError,
        ) as caught:
            raise ValidationRefused(f"{node.id}: record is not losslessly renderable") from caught
        if reparsed != node:
            raise ValidationRefused(f"{node.id}: record rendering is lossy")
        return content

    def _refuse_already_minted(self, node: Node) -> None:
        """The create-path guard, **before plan construction**: an existing
        `(uid, id)` pair is the pair `nodes`' own `add` would answer with a
        `ReplaceOp`, so ordinary add and create-shaped family members cannot
        silently replace it. Display-only replacement enters through `revise`."""
        existing = self._corpus.index.by_uid.get(node.uid)
        if existing is not None and existing.id == node.id:
            raise RecordAlreadyMinted(
                f"{node.id} is already minted under uid {node.uid}; use revise for a display-only replacement"
            )

    def _refuse_source(self, node: Node, *, provenance: bool = False) -> None:
        """In order: canonical identifiers (every entry), a
        basis, the derived address, a well-formed history, redirect agreement.
        `provenance` admits a history (import, relocation, the seam); an
        ordinary add refuses one — history is minted by `correct_identifier`.
        A nested (consolidation) history is validated by the same reader."""
        if node.kind != "source":
            return
        facet = stored._facet(node, stored.SOURCE_FACET) or {}
        identifiers = facet.get("identifiers")
        if not isinstance(identifiers, dict):
            raise ValidationRefused(f"{node.id}: a source facet holds an `identifiers` mapping")
        canonical = source_basis_projection.normalized_identifiers(identifiers)
        for scheme, value in canonical.items():
            if identifiers[scheme] != value:
                raise IdentifierMalformed(
                    f"{node.id}: {scheme} identifier {identifiers[scheme]!r} is stored non-canonically",
                    scheme=scheme,
                    value=identifiers[scheme],
                    reason="non-canonical",
                )
        address = stored.source_address_of(node)
        if address is None:
            raise BasisMissing(
                f"{node.id}: a source carries an accepted external identifier "
                f"({', '.join(stored.ACCEPTED_EXTERNAL_IDENTIFIERS)}); a curation note is its own explicit add, "
                "and no title-and-year fallback exists"
            )
        if node.id != address:
            raise SourceAddressDisagreement(f"{node.id}: the identifiers derive {address}")
        if stored.IDENTIFIER_CORRECTION_FACET in node.facets and not provenance:
            raise ValidationRefused(f"{node.id}: a correction history is minted by correct_identifier, never added")
        try:
            stored.validate_source_history(node)
        except MalformedRecord as caught:
            raise ValidationRefused(f"{node.id}: refused by document validation: {caught}") from caught

    def _refuse_dataset_basis(self, node: Node) -> None:
        """The dataset half (clause 1) and the id/address agreement (clause 2).
        The first clause's line is pinned by tests and does not move."""
        if node.kind == "dataset" and dataset_address(stored.dataset_declaration(node)) is None:
            raise BasisMissing(
                f"{node.id}: a dataset carries a content identity — every declared resource pinned by an "
                "accepted digest. Supplying it later is a second, separate mint"
            )
        if node.kind == "dataset":
            address = stored.dataset_address_of(node)
            if node.id != address:
                raise DatasetAddressDisagreement(f"{node.id}: the declaration derives {address}")

    def _refuse_ineligible(self, node: Node, *, view: ReadView | _ImportView | MountCitations | None = None) -> None:
        """The write boundary. An import overlay finds the run and its datasets
        through itself and judges them with the session's producers; every other
        path reads the citation view, which a `None` view
        means. With read mounts, both are judged only inside a citation scope:
        outside one this raises `RuntimeError`, as `_citation_view` does."""
        reading = self._citation_view() if view is None else view
        judge: EligibilityView | None = None
        reports: Callable[[str], ReportView | None] | None = None
        if self._read_mounts:
            citations = self._citations
            if citations is None:
                raise RuntimeError("eligibility judged outside a citation scope")
            if isinstance(reading, _ImportView):
                judge, reports = citations.overlay(reading), (lambda _ref: reading)
            else:
                judge, reports = reading, citations.holder
        reason = eligibility_refusal(reading, node, self._profile, judge=judge, reports=reports)
        if reason is not None:
            raise EligibilityUnmet(f"{node.id}: the assesses edge is inadmissible because {reason}")

    @staticmethod
    def _refuse_invalid(node: Node) -> None:
        """`nodes`' document validation, wrapped so no `nodes` exception escapes
        raw, plus the kernel's kind-agreement check on `deprecated_ids`. The
        held profile validates registry membership separately."""
        try:
            Node.model_validate(node.model_dump(warnings="error"))
        except (NodesValidationError, PydanticValidationError, PydanticSerializationError) as caught:
            raise ValidationRefused(f"{node.id}: refused by document validation: {caught}") from caught
        for deprecated_id in node.deprecated_ids:
            try:
                parsed = NodeId.parse(deprecated_id)
            except IdError as caught:
                raise ValidationRefused(
                    f"{node.id}: deprecated id {deprecated_id!r} is not a valid typed id: {caught}"
                ) from caught
            if parsed.kind != node.kind:
                raise ValidationRefused(
                    f"{node.id}: deprecated id {deprecated_id!r} carries kind {parsed.kind!r}, "
                    f"not the record's kind {node.kind!r}"
                )

    def _refuse_collision(self, node: Node) -> None:
        try:
            self._corpus.index.assert_addable(node)
        except CollisionError as caught:
            raise CollisionRefused(str(caught)) from caught


class OperationWrites:
    """The nine session-mediated writes: each is the
    ordinary method, run inside a fulfilling scope under the settling hold."""

    def __init__(self, writer: CorpusWriter) -> None:
        self._writer = writer

    def _run(self, perform: Callable[[], Node | None]) -> OperationCommit:
        """Bind fulfillment under the *raw* lock, then let the ordinary method run
        exactly as it does for a library caller: its `require` first, then its own
        settling hold, then its refusals, then the one submission.
        Entering the settling hold here would recover — and could move bytes —
        before the permit was judged, which the ordinary path never does."""
        writer = self._writer
        with writer._state.lock, writer._fulfilling() as scope:
            try:
                record = perform()
            except ExecutionError:
                raise
            except Exception as caught:
                if scope.submitted:
                    # The intent was appended; what failed came after the submission began —
                    # the engine, the readback, or the state update. The boundary raises ExecutionError.
                    raise ExecutionError(f"failure after submission: {caught}", index=None, applied=None) from caught
                raise  # a refusal — the permit's, the body's, or the preflight's — before any effect
            if scope.result is None:
                raise ScienceError("the ordinary method submitted nothing")
            token, intent_digest, entry_digest = scope.result
            return OperationCommit(record, token, intent_digest, entry_digest)

    def add(self, node: Node) -> OperationCommit:
        return self._run(lambda: self._writer.add(node))

    def retract(self, record: Node) -> OperationCommit:
        return self._run(lambda: self._writer.retract(record))

    def attest_coreference(self, record: Node, *, view: ReadView | WorldReadView | None = None) -> OperationCommit:
        return self._run(lambda: self._writer.attest_coreference(record, view=view))

    def correct_identifier(self, ref: str, identifiers: Mapping[str, object], *, grounds: str) -> OperationCommit:
        return self._run(lambda: self._writer.correct_identifier(ref, identifiers, grounds=grounds))

    def supersede(self, successor: Node, *, of: str) -> OperationCommit:
        return self._run(lambda: self._writer.supersede(successor, of=of))

    def revise(self, node: Node) -> OperationCommit:
        return self._run(lambda: self._writer.revise(node))

    def delete(self, ref: str) -> OperationCommit:
        return self._run(lambda: self._writer.delete(ref))

    def mint_coordination(
        self, kind: str, *, project: CoordinationAddress | None = None, content: Mapping[str, object]
    ) -> OperationCommit:
        return self._run(lambda: self._writer.mint_coordination(kind, project=project, content=content))

    def revise_coordination(
        self, kind: str, address: CoordinationAddress, *, predecessors: Sequence[str], content: Mapping[str, object]
    ) -> OperationCommit:
        return self._run(
            lambda: self._writer.revise_coordination(kind, address, predecessors=predecessors, content=content)
        )
