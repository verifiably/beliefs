"""The composition root — the one module that imports `atoms`.

Science's durable corpus writes flow through the certified `atoms` engine, and
everything the engine needs that is not a plan is decided here: the volume
binding, the explicit root-registration act, the durable executor that compiles
one `nodes` write plan into one `TransactionSpec`, and the root-taking factory
the write API is built with.

**Why this module and no other.** `atoms` types are engine capability. Confining
their import to the composition root is an architecture rule, checked as one —
distinct from the capability boundary, which is about who holds a *mutable
corpus handle* and is checked over `beliefs.corpus`. Two boundaries, two checks,
neither standing in for the other.

**The corpus supplies its own root.** The factory this module hands the write
API is `(root: Path) -> DurableExecutor`, using the module-bound backend and
storage profile and deriving the metadata root by the sibling rule. A
pre-bound executor would let the corpus write through a root it never verified.

**The log seam is the same discipline over reads.** Verification needs to
inspect a chain, state a surface, read a head and take two locks; it gets all
five as callables on one `LogSeam`, typed in Science's own vocabulary, built
here and nowhere else.
"""

from __future__ import annotations

import io
import os
import secrets
import sqlite3
import stat as stat_module
from collections.abc import Callable, Iterator, Mapping
from contextlib import ExitStack, contextmanager
from hashlib import sha256
from pathlib import Path
from typing import IO, cast

from atoms.chain.errors import ChainStateInvalid, PendingUnresolved
from atoms.chain.inspect import AbsentChain, ChainInspection, DefectKind, MalformedChain, WellFormedChain
from atoms.chain.model import (
    ChainOutcome,
    Entry,
    GenesisEntry,
    IntentEntry,
    PathStateJSON,
    RegisteredEntry,
    SettledEntry,
    state_from_json,
    state_to_json,
)
from atoms.coordinator.commands import (
    DestinationOverride,
    EnsureRefusal,
    EnsureRefused,
    LifecycleState,
    PathObserved,
    ReadNotAttempted,
    ReadUnestablished,
    RootOperationId,
    RootOperationInvalid,
    RootOperationMismatch,
    SourceSnapshotMoved,
    SourceSnapshotRefused,
    TransactionOutcome,
    append_intent,
    capture_states,
    ensure_files,
    inspect_chain,
    inspect_chain_detached,
    read_chain,
    read_path_state,
    read_preimage,
    register_root,
    run_transaction,
)
from atoms.coordinator.commands import (
    fork_root as _fork_root_callback,
)
from atoms.coordinator.commands import (
    grant_read_serviceability as _grant_read_serviceability_callback,
)

# The lifecycle commands, imported as the private callback aliases the
# lifecycle wrappers and the fork/restore acts consume — same seam discipline
# as `chain_head_reader`: root.py names every engine command (the boundary
# roster reads import sources too), and nothing above it does. Three of the
# wrappers deliberately re-bind the engine names with Path-taking signatures,
# which is why the engine's own arrive aliased rather than shadowed.
from atoms.coordinator.commands import (
    migrate_root_to_lifecycle_v3 as _migrate_root_to_lifecycle_v3_callback,
)
from atoms.coordinator.commands import (
    read_lifecycle_state as _read_lifecycle_state_callback,
)
from atoms.coordinator.commands import (
    read_pending_fork_genesis_payload as _read_pending_fork_genesis_payload_callback,
)
from atoms.coordinator.commands import (
    read_pending_fork_operation as _read_pending_fork_operation_callback,
)
from atoms.coordinator.commands import replicate_root as _replicate_root_callback
from atoms.coordinator.commands import (
    resume_fork_root as _resume_fork_root_callback,
)
from atoms.coordinator.lifecycle import classify_carrier_under_lock
from atoms.core.effects import (
    CreateDirectory,
    CreateFileNoClobber,
    DeletePath,
    Effect,
    MoveNoClobber,
    ReplaceFile,
)
from atoms.core.errors import (
    AtomsError,
    CapabilityUnavailable,
    PreconditionRefused,
    ProjectApprovalRefused,
    ProtocolError,
    SpecValidationError,
    TransactionHalted,
)
from atoms.core.fingerprint import (
    ABSENT,
    AbsentState,
    DirectoryState,
    FileState,
    PathState,
    SymlinkState,
)
from atoms.core.paths import require_rel_path
from atoms.core.scratch import SCRATCH_SIGIL
from atoms.core.spec import TransactionSpec, build_spec
from atoms.fs.backend import Backend
from atoms.fs.lock import acquire_existing_project_lock
from atoms.fs.platform import select_backend
from atoms.fs.volume import CERTIFIED_ALLOWLIST, StorageProfile
from atoms.store.errors import MetadataStoreInvalid
from nodes.core.errors import ExecutionError, PlanRefusedError
from nodes.core.write_plan import CreateOp, DeleteOp, ReplaceOp, WritePlan, validate_plan

from beliefs._chain_claim import claim_chain
from beliefs.contract import DomainContract
from beliefs.coordination import MomentSeam
from beliefs.corpus import (
    CoordinationResolver,
    CorpusWriter,
    _operation_lock_for,
    _order_by_operation_lock,
    mark_root_unresolved,
    require_pins_agree,
)
from beliefs.errors import (
    CorpusRootRefused,
    CorpusStateMalformed,
    EpochMalformed,
    LogEvidenceRefused,
    MalformedRecord,
    ManifestMalformed,
    RegistryMalformed,
    RepinRefused,
    StoreWriteRefused,
    WorldIdMismatch,
    WorldReadUnavailable,
    WorldUninitialized,
)
from beliefs.holdings.records import require_store_relative_path
from beliefs.holdings.seam import (
    AbsentStateView,
    EnsuredObjectsView,
    FileStateView,
    NonRegularStateView,
    ObjectSource,
    PathObservedView,
    PathReadView,
    PathStateView,
    ReadNotAttemptedView,
    ReadUnestablishedView,
    StoreActSeam,
    StoreOutcomeView,
)
from beliefs.holdings.seam import WritePlan as SeamWritePlan
from beliefs.identity import v1
from beliefs.permit import READ_ONLY, Authority
from beliefs.profile import ProfileSpec
from beliefs.runrecord import GuardedCommit
from beliefs.series.evidence import SeriesStoreRead
from beliefs.series.types import SeriesRefused
from beliefs.tree import OBJECT_PREFIX, TREE_RECORD_PREFIX, object_path, tree_record_bytes, tree_record_path
from beliefs.world import (
    AdmissionRecord,
    CorpusSubject,
    LogHeadRecord,
    ReplicaOf,
    StoreSubject,
    Subject,
    World,
    WorldConfig,
    _load_world_mirror,
    _world_lock_for,
    _world_mirror_bytes,
)
from beliefs.world import registry as _registry
from beliefs.world._base_repin import Offline, check_paths, replacement
from beliefs.world._log.arrival import _admit_arrival
from beliefs.world._log.audit import _audit_log, _restore_root
from beliefs.world._log.order import Ordering, _epochs_ordered, _event_order
from beliefs.world._log.replay import held_states, registered_surface_paths
from beliefs.world._log.seam import (
    LogSeam,
    PreimageEvidence,
    PreimageRead,
    PreimageUnavailable,
)
from beliefs.world._repin_evidence import parse_request
from beliefs.world.anchors import (
    _anchor_heads,
    _export_head_artifact,
    _genesis_document,
    _require_world_genesis,
    parse_store_genesis,
)
from beliefs.world.events import Event, Order
from beliefs.world.logmodel import (
    AbsentView,
    ChainHead,
    ChainView,
    DefectView,
    EntryView,
    GenesisEntryView,
    IntentEntryView,
    MalformedView,
    RegisteredEntryView,
    SettledEntryView,
    WellFormedView,
)
from beliefs.world.logmodel import DefectKind as ViewDefectKind
from beliefs.world.records import RECORD_CEILING
from beliefs.world.rules import RuleBinding, install_rule_binding, shipped_rule_bundles
from beliefs.world.verify import (
    LogReport,
    ObserverSet,
)

__all__ = [
    "CONSUMER_TAG",
    "CREATED_DIRECTORY_MODE",
    "CREATED_FILE_MODE",
    "GENESIS_DOMAIN",
    "GENESIS_PAYLOAD",
    "INTENT_DOMAIN",
    "PRODUCTION_STORAGE",
    "STORE_CONSUMER_TAG",
    "STORE_GENESIS_DOMAIN",
    "STORE_WRITE_INTENT_DOMAIN",
    "WORLD_CONSUMER_TAG",
    "WORLD_GENESIS_DOMAIN",
    "AtomsError",
    "CapabilityUnavailable",
    "DestinationOverride",
    "DurableExecutor",
    "DurableOperationPort",
    "Event",
    "LifecycleState",
    "MetadataStoreInvalid",
    "Order",
    "PreconditionRefused",
    "RootOperationId",
    "RootOperationInvalid",
    "RootOperationMismatch",
    "SourceSnapshotMoved",
    "admit_arrival",
    "anchor_heads",
    "apply_base_repin",
    "audit_log",
    "chain_head_reader",
    "durable_executor_factory",
    "durable_operation_port",
    "epochs_ordered",
    "evaluate_copy",
    "event_order",
    "export_chain_head",
    "export_head_artifact",
    "fork_corpus",
    "fork_store",
    "holdings_seam",
    "init_corpus_root",
    "init_store_root",
    "init_world_root",
    "install_shipped_world_rules",
    "log_seam",
    "metadata_root_for",
    "migrate_root_to_lifecycle_v3",
    "moment_seam",
    "open_corpus",
    "open_series_store",
    "open_world",
    "open_world_detached",
    "open_world_read",
    "plan_preflight",
    "prepare_base_repin",
    "read_lifecycle_state",
    "read_serviceable",
    "replicate_export",
    "replicate_root",
    "restore_root",
    "store_identity",
    "write_intent_digest",
    "write_intent_projection",
]

GENESIS_DOMAIN = "science.corpus-root.v1"
"""The registration chain's genesis domain.

The payload deliberately carries **no corpus identity**: corpus manifests and
`corpus_id` minting are root-local acts, not genesis members. An adopted
identity binds through a later chain entry, never by rewriting genesis — a
genesis rewrite is not a correction, it is a different chain.
"""

GENESIS_PAYLOAD = v1.encode({"domain": GENESIS_DOMAIN})
"""The canonical bytes of the constant payload, under `science.identity.v1`.

`register_root` is idempotent on a matching payload and surface and refuses a
mismatch, so these bytes are permanent for every root ever registered with
them: changing this constant does not migrate a root, it orphans one.
"""

INTENT_DOMAIN = "science.corpus-write-intent.v1"
WORLD_GENESIS_DOMAIN = "science.world-root.v1"
STORE_GENESIS_DOMAIN = "science.store-root.v1"

PRODUCTION_STORAGE = StorageProfile(profile_id="flush-honoring-disk.v1")
"""The engine's production storage profile, passed through unchanged.

A storage profile is a declaration by the trusted composition root, which is
this module. Science holds no tuple data, no allowlist and no override:
admitting a new volume configuration is an `atoms` certification amendment, and
the *every other tuple fails closed* obligation is exercised as the
engine's own refusal — relied on, never re-implemented.
"""

_PRODUCTION_BACKEND: Backend = select_backend()

UNREGISTERED_ROOT = "the project root is not registered"
"""The engine's own words for a root that was never registered.

Restated here because `open_world` must tell that state apart from the *other*
things a chain read can refuse with. `PreconditionRefused` is not one fact:
`read_chain` resolves recovery before it reaches the registration check, and
resolution raises the same class for an observation whose namespace moved and
for a create whose target appeared — each with its own message. Only
`_registered_root` produces this one, at both of its sites, and only it is
mapped onto `WorldUninitialized`.

A test pins the string against `atoms`' own source, the treatment
`CORPUS_GENESIS_DOMAIN` gets. If it ever drifts unnoticed the mapping simply stops
firing and the engine's refusal reaches the caller unchanged — a less friendly
error, never a false statement about a registered root.
"""

METADATA_SUFFIX = ".metadata"


def metadata_root_for(corpus_root: Path) -> Path:
    """The engine's caller-supplied metadata root, by one fixed rule: the
    sibling `<corpus-root>.metadata`.

    The rule normally places the store on the corpus's own volume, and the
    engine **proves** same-volume placement and refuses otherwise — the
    guarantee is the engine's probe, not this naming rule. The sibling sits
    outside the corpus root so that the two cold-arrival cases stay legible: a
    corpus copied without its sibling is a normal cold bootstrap, one copied
    with it is the restored-backup classification case.
    """
    root = Path(corpus_root)
    return root.with_name(root.name + METADATA_SUFFIX)


def init_corpus_root(corpus_root: Path, *, authority: Authority) -> None:
    """Make a corpus root durable — the explicit act, never a fallback.

    Every write against an unregistered root refuses (the engine's
    registered-root check, surfaced through the executor's error mapping). Lazy
    registration on first write is rejected on purpose: the genesis act is
    attributable and its timing is a recorded decision, not an accident of
    whichever write happened to come first.

    Re-runnable: `register_root` returns the existing genesis digest when the
    payload and surface match, and refuses when they do not.
    """
    authority.require("lifecycle")
    root = Path(corpus_root).resolve()
    if root.exists() and not root.is_dir():
        raise CorpusRootRefused(f"{str(root)!r} exists and is not a directory, so it cannot be a corpus root")
    root.mkdir(parents=True, exist_ok=True)
    register_root(
        _PRODUCTION_BACKEND,
        str(root),
        str(metadata_root_for(root)),
        PRODUCTION_STORAGE,
        GENESIS_PAYLOAD,
        # No manifest exists to baseline and the corpus-write adapter reserves
        # nothing, so the registered surface is empty.
        (),
    )


def _world_genesis_payload(world_id: str) -> bytes:
    return v1.encode({"domain": WORLD_GENESIS_DOMAIN, "world_id": world_id})


def init_world_root(config: WorldConfig, *, authority: Authority) -> None:
    authority.require("lifecycle")
    root = config.world_root
    if root.exists() and not root.is_dir():
        raise CorpusRootRefused(f"{str(root)!r} exists and is not a directory, so it cannot be a world root")
    root.mkdir(parents=True, exist_ok=True)
    register_root(
        _PRODUCTION_BACKEND,
        str(root),
        str(metadata_root_for(root)),
        PRODUCTION_STORAGE,
        _world_genesis_payload(config.world_id),
        (),
    )
    mirror = root / "world.yaml"
    if not mirror.exists() and not mirror.is_symlink():
        _world_executor_factory()(root).execute([CreateOp("world.yaml", _world_mirror_bytes(config.world_id))])
        return
    if _load_world_mirror(root) != config.world_id:
        raise WorldIdMismatch(f"{mirror}: world_id does not match configuration")


def _store_genesis_payload(store_id: str, forked_from: tuple[str, str] | None) -> bytes:
    doc: dict[str, object] = {"domain": STORE_GENESIS_DOMAIN, "store_id": store_id}
    if forked_from is not None:
        doc["forked_from"] = {"genesis": forked_from[0], "head": forked_from[1]}
    return v1.encode(doc)


def _decode_store_genesis(payload: bytes) -> tuple[str, tuple[str, str] | None]:
    """Decode a store genesis payload, refusing every non-canonical shape.

    The form is `anchors.parse_store_genesis`'s — the same predicate the
    evaluator's genesis-form step and the acts' subject binding read — with
    the refusal restated in the initializer's own vocabulary.
    """
    try:
        return parse_store_genesis(payload)
    except ValueError as caught:
        raise CorpusRootRefused(f"store genesis payload is malformed: {caught}") from caught


def store_identity(store_root: Path) -> str | None:
    """The id a durable store genesis claims for this tree, or None when no
    chain, no well-formed chain, or no genesis entry is there to claim one.

    Detached inspection, deliberately: an arriving or interrupted store has
    no serviceable carrier to read coherently, so this read takes no lock,
    runs no recovery and writes nothing. A genesis that is not a store
    genesis — a corpus root's, or a malformed payload — raises
    ``CorpusRootRefused``: that root is misnamed, not merely empty.
    """
    if not store_root.is_dir():
        return None
    inspected = inspect_chain_detached(_PRODUCTION_BACKEND, str(store_root))
    if type(inspected) is not WellFormedChain or not inspected.entries:
        return None
    _digest, genesis = inspected.entries[0]
    if type(genesis) is not GenesisEntry:
        return None
    store_id, _forked_from = _decode_store_genesis(genesis.payload)
    return store_id


def init_store_root(store_root: Path, *, authority: Authority) -> str:
    """Make a store root durable and mint its opaque identity.

    The id is minted, not derived: nothing the genesis carries names the
    root's path, so moving the tree moves nothing the genesis states. A
    populated root refuses — a store initializes empty — and an existing
    genesis is honored only through the engine's own recorded initialization
    operation: a copied store is restored or forked, never re-initialized.
    """
    authority.require("lifecycle")
    store_root = Path(store_root)
    if store_root.exists() and not store_root.is_dir():
        raise CorpusRootRefused(f"{str(store_root)!r} exists and is not a directory, so it cannot be a store root")
    store_root.mkdir(parents=True, exist_ok=True)
    existing = store_identity(store_root)
    if existing is not None:
        if (
            _read_lifecycle_state_callback(
                _PRODUCTION_BACKEND,
                str(store_root),
                str(metadata_root_for(store_root)),
                PRODUCTION_STORAGE,
            )
            is LifecycleState.WRITABLE
        ):
            return existing  # completed init (or fork); the postcondition holds
        try:
            # Only register_root can recognize its own recorded initialization
            # operation; Science never reads or interprets that bookkeeping.
            # The matching retry completes the interrupted grant; every other
            # carrier — bare copied genesis, fork/replicate origin, binding
            # mismatch — is the engine's named refusal, mapped below.
            register_root(
                _PRODUCTION_BACKEND,
                str(store_root),
                str(metadata_root_for(store_root)),
                PRODUCTION_STORAGE,
                _store_genesis_payload(existing, None),
                (),
            )
        except PreconditionRefused as refused:
            raise CorpusRootRefused(
                f"{str(store_root)!r} carries a store genesis this host did "
                "not initialize; a copied store is restored or forked, never "
                "re-initialized"
            ) from refused
        return existing
    populated = registered_surface_paths(store_root, "store")
    if populated:
        raise CorpusRootRefused(f"{str(store_root)!r} holds payload {populated[0]!r}; a store initializes empty")
    store_id = secrets.token_hex(16)
    register_root(
        _PRODUCTION_BACKEND,
        str(store_root),
        str(metadata_root_for(store_root)),
        PRODUCTION_STORAGE,
        _store_genesis_payload(store_id, None),
        (),
    )
    return store_id


def replicate_root(source_root: Path, dest_root: Path, *, authority: Authority) -> RootOperationId:
    """Replicate one registered root byte-for-byte, chain included.

    The thin wrapper over the engine's copy command: both metadata roots
    derive by the one sibling rule and the one production storage profile
    travels. It appends nothing — a replica's chain arrives unchanged and
    its lifecycle is read-only unserviceable — and returns the engine's
    retained operation id, which an exact retry returns again.
    """
    authority.require("lifecycle")
    source = Path(source_root)
    dest = Path(dest_root)
    return _replicate_root_callback(
        _PRODUCTION_BACKEND,
        str(source),
        str(metadata_root_for(source)),
        str(dest),
        str(metadata_root_for(dest)),
        PRODUCTION_STORAGE,
    )


def read_lifecycle_state(root: Path) -> LifecycleState:
    """The closed five-value lifecycle union, validated while reading."""
    target = Path(root)
    return _read_lifecycle_state_callback(
        _PRODUCTION_BACKEND,
        str(target),
        str(metadata_root_for(target)),
        PRODUCTION_STORAGE,
    )


def replicate_export(staging_root: Path, export_root: Path, *, authority: Authority) -> RootOperationId:
    """The publish act's replication:
    `replicate_root`, reached by a name the act may hold, since only this
    module names an engine command. Reinvoked on every retry, its retained
    operation check proves the export root is the attempt's; a foreign
    occupant's `RootOperationMismatch` propagates unchanged."""
    return replicate_root(staging_root, export_root, authority=authority)


def read_serviceable(root: Path) -> bool:
    """Whether `root` is read-only serviceable: the local reveal. Only this module reads the lifecycle state by its
    engine name."""
    return read_lifecycle_state(root) is LifecycleState.READ_ONLY_SERVICEABLE


def migrate_root_to_lifecycle_v3(root: Path, *, authority: Authority) -> None:
    """The operator-authorized pre-lifecycle migration, passed through.

    Invoking it is the attestation that this host is the pre-lifecycle
    minting host; every structural refusal — metadata-less, mismatched
    binding, anything but the exact version-2 store — is the engine's own.
    """
    authority.require("lifecycle")
    target = Path(root)
    _migrate_root_to_lifecycle_v3_callback(
        _PRODUCTION_BACKEND,
        str(target),
        str(metadata_root_for(target)),
        PRODUCTION_STORAGE,
    )


def restore_root(
    dest_root: Path,
    subject: CorpusSubject | StoreSubject,
    observers: ObserverSet,
    *,
    authority: Authority,
) -> LogReport:
    """Admit a restored copy: verify its chain, then grant read
    serviceability — one held boundary, the existing report, no new type.

    The wrapper is the whole of what this module adds — the production seam
    and the engine's structural grant, which takes no verdict and no
    attestation: what travels from the evaluation to the grant is only the
    decision to invoke it. Admission is observed through
    `read_lifecycle_state(dest_root)`, never through the return value, and
    nothing here ever grants writability.
    """
    if type(subject) not in {CorpusSubject, StoreSubject}:
        raise TypeError("restore admits corpus and store subjects; a world root is reconstructed, not restored")

    def grant(root: Path) -> None:
        authority.require("lifecycle")
        _grant_read_serviceability_callback(
            _PRODUCTION_BACKEND,
            str(root),
            str(metadata_root_for(root)),
            PRODUCTION_STORAGE,
        )

    return _restore_root(dest_root, subject, observers, seam=_log_seam(), grant=grant)


def evaluate_copy(dest_root: Path, subject: CorpusSubject | StoreSubject, observers: ObserverSet) -> str:
    """`restore_root`'s evaluation of a copy, granting nothing: the check a recipient's restore runs, run by the
    publisher over its own
    retained export before every upload. Writes nothing; takes no authority.

    Answers the evaluator's outcome, or `"unreadable"` when the copy cannot be
    read to be judged: a file the process cannot open, or the engine refusing
    the chain as state. The engine's types are named here and nowhere above."""
    if type(subject) not in {CorpusSubject, StoreSubject}:
        raise TypeError("a copy is evaluated for a corpus or store subject")
    try:
        return _restore_root(dest_root, subject, observers, seam=_log_seam(), grant=_grant_nothing).outcome
    except (OSError, ChainStateInvalid, TransactionHalted, PreconditionRefused, LogEvidenceRefused):
        return "unreadable"


def _grant_nothing(_root: Path) -> None:
    """The evaluation's grant: none. Admission stays `restore_root`'s."""


def export_chain_head(root: Path) -> tuple[str, str] | None:
    """`chain_head_reader()`'s `(genesis, head)` for a retained export, or `None`
    when the engine refuses its chain as state: a
    damaged chain is a mark that names no export, never an exception out of the act."""
    try:
        return _chain_head(root)
    except (OSError, ChainStateInvalid, TransactionHalted, PreconditionRefused, LogEvidenceRefused):
        return None


def _fork_corpus_genesis_payload(forked_from: tuple[str, str]) -> bytes:
    """The corpus fork genesis: the constant domain, plus exactly where the
    child came from — the parent's genesis digest and the head the fork
    copied. The non-fork corpus genesis stays the identity-free constant."""
    return v1.encode(
        {
            "domain": GENESIS_DOMAIN,
            "forked_from": {"genesis": forked_from[0], "head": forked_from[1]},
        }
    )


def _fork_pending(dest_root: Path) -> RootOperationId | None:
    return _read_pending_fork_operation_callback(
        _PRODUCTION_BACKEND,
        str(dest_root),
        str(metadata_root_for(dest_root)),
        PRODUCTION_STORAGE,
    )


def _fork_pending_of(dest: Path, domain: str) -> RootOperationId | None:
    operation_id = _fork_pending(dest)
    if operation_id is None:
        return None
    metadata = metadata_root_for(dest)
    payload = _read_pending_fork_genesis_payload_callback(
        _PRODUCTION_BACKEND, str(dest), str(metadata), PRODUCTION_STORAGE, operation_id
    )
    try:
        pending_domain = _genesis_document(payload).get("domain")
    except ValueError as caught:
        raise CorpusRootRefused(f"{dest} ({metadata}): malformed pending fork genesis: {caught}") from caught
    if pending_domain != domain:
        if pending_domain == STORE_GENESIS_DOMAIN:
            label = "pending store fork"
        elif pending_domain == GENESIS_DOMAIN:
            label = "pending corpus fork"
        else:
            label = f"pending fork with domain {pending_domain!r}"
        raise CorpusRootRefused(f"{dest} ({metadata}): {label} cannot be resumed by the {domain!r} act")
    return operation_id


def _fork_resume(dest_root: Path, operation_id: RootOperationId, *, required_prefix: str | None = None) -> None:
    """The resume primitive's one body; its callers require."""
    args = (
        _PRODUCTION_BACKEND,
        str(dest_root),
        str(metadata_root_for(dest_root)),
        PRODUCTION_STORAGE,
        operation_id,
    )
    if required_prefix is None:
        _resume_fork_root_callback(*args)
    else:
        _resume_fork_root_callback(*args, required_prefix=required_prefix, require_snapshot_surface=True)


def fork_corpus(source_root: Path, dest_root: Path, *, authority: Authority) -> _registry.CorpusManifest:
    """Fork a corpus: a new chain, a fresh identity, and the two fork facts.

    The retry branch runs **before any mint**: a pending fork at the
    destination — the pre-stamp claim or an incomplete recorded operation —
    resumes by its retained identity, the engine completing from its own
    record, and the child manifest is read back from the destination where
    the recorded overrides installed it. Only an absent destination mints:
    the child `corpus_id` is fresh and opaque, the manifest is act-authored
    with `forked_from = (parent corpus_id, parent corpus-state identity)`,
    and the fork genesis carries `forked_from = (parent genesis digest,
    parent head digest)` at the bound snapshot — `SourceSnapshotMoved`,
    `RootOperationMismatch`, and `RootOperationInvalid` propagate
    untranslated, and this act adds no third disposition.
    """
    authority.require("lifecycle")
    source = Path(source_root)
    dest = Path(dest_root)
    pending = _fork_pending_of(dest, GENESIS_DOMAIN)
    if pending is not None:
        _fork_resume(dest, pending)
        return _registry.load_manifest(dest)

    parent_manifest = _registry.load_manifest(source)
    genesis_digest, head = _chain_head(source)
    corpus_state = _registry.corpus_state_identity(source)
    child_id = secrets.token_hex(16)
    child_manifest = _registry.CorpusManifest(
        2,
        child_id,
        parent_manifest.profile,
        _registry.ForkedFrom(parent_manifest.corpus_id, corpus_state),
    )
    surface = tuple(sorted(set(registered_surface_paths(source, "corpus")) | {"corpus.yaml"}))
    _fork_root_callback(
        _PRODUCTION_BACKEND,
        str(source),
        str(metadata_root_for(source)),
        str(dest),
        str(metadata_root_for(dest)),
        PRODUCTION_STORAGE,
        expected_source_head=head,
        genesis_payload=_fork_corpus_genesis_payload((genesis_digest, head)),
        surface_paths=surface,
        dest_overrides=(DestinationOverride("corpus.yaml", _registry.manifest_bytes(child_manifest), 0o644),),
    )
    return child_manifest


def fork_store(source_root: Path, dest_root: Path, *, authority: Authority) -> str:
    """Fork a store with a fresh identity and a checked held-tree baseline.

    At the pinned source head, the fork captures the store's payload
    surface. It requires the snapshot to carry exactly the tree record
    states that head claims, before completing the child. A pending fork
    retains its identity and the required snapshot check.
    """
    authority.require("lifecycle")
    source = Path(source_root)
    dest = Path(dest_root)
    pending = _fork_pending_of(dest, STORE_GENESIS_DOMAIN)
    if pending is not None:
        try:
            _fork_resume(dest, pending, required_prefix=TREE_RECORD_PREFIX)
        except RootOperationMismatch as caught:
            raise CorpusRootRefused(
                f"{dest} ({metadata_root_for(dest)}): cannot resume store fork: {caught}"
            ) from caught
        except SourceSnapshotRefused as caught:
            raise CorpusRootRefused(f"{dest} ({metadata_root_for(dest)}): {caught}") from caught
        resumed = store_identity(dest)
        if resumed is None:
            raise CorpusRootRefused(f"{str(dest)!r} resumed a fork but carries no store genesis")
        return resumed

    view = _inspect_registered(source)
    if not isinstance(view, WellFormedView) or view.pending:
        raise CorpusRootRefused(f"{source}: the source chain is absent, malformed or unsettled")
    prefix = TREE_RECORD_PREFIX + "/"
    required_states = tuple(
        (path, _state_facts(state))
        for path, state in sorted(held_states(view).items())
        if path.startswith(prefix) and state != ABSENT
    )
    child_id = secrets.token_hex(16)
    try:
        _fork_root_callback(
            _PRODUCTION_BACKEND,
            str(source),
            str(metadata_root_for(source)),
            str(dest),
            str(metadata_root_for(dest)),
            PRODUCTION_STORAGE,
            expected_source_head=view.tip,
            genesis_payload=_store_genesis_payload(child_id, (view.genesis.digest, view.tip)),
            surface_paths=None,
            dest_overrides=(),
            required_prefix=TREE_RECORD_PREFIX,
            required_states=required_states,
        )
    except SourceSnapshotRefused as caught:
        raise CorpusRootRefused(f"{source}: {caught}") from caught
    return child_id


def write_intent_projection(plan: WritePlan) -> list[dict[str, str]]:
    """The plan's intent, derivable from the plan alone.

    One discriminated shape per operation kind, in plan order, **omitting the
    fields that do not apply**: a create has no `expected_digest` and a delete
    no `content_sha256`, and the identity encoding refuses `null`, so an
    absent field is spelled by its absence rather than by a placeholder that
    would collide with a present-and-empty one.
    """
    projection: list[dict[str, str]] = []
    for op in plan:
        if isinstance(op, CreateOp):
            projection.append({"op": "create", "path": op.path, "content_sha256": sha256(op.content).hexdigest()})
        elif isinstance(op, ReplaceOp):
            projection.append(
                {
                    "op": "replace",
                    "path": op.path,
                    "expected_digest": op.expected_digest,
                    "content_sha256": sha256(op.content).hexdigest(),
                }
            )
        elif isinstance(op, DeleteOp):
            projection.append({"op": "delete", "path": op.path, "expected_digest": op.expected_digest})
        else:
            # Unreachable through the executor, which validates the plan first;
            # stated rather than silently skipped, because an operation missing
            # from the intent is a transaction whose declared intent is not what
            # it does.
            raise TypeError(f"unknown operation kind: {op!r}")
    return projection


def write_intent_digest(plan: WritePlan) -> str:
    """`sha256:`-prefixed digest of the intent projection. The prefix is
    mandatory: the engine's spec compilation checks the format."""
    return _write_intent_digest(plan, INTENT_DOMAIN)


def _write_intent_digest(plan: WritePlan, domain: str) -> str:
    return "sha256:" + v1.digest(domain, write_intent_projection(plan))


CONSUMER_TAG = "science-corpus-write-v1"
"""The engine's consumer tag for every transaction this adapter commits.

**The tag follows the engine's identifier grammar.** `compile_spec` runs
`require_valid_identifier` over `consumer_tag`, whose grammar is
`[A-Za-z0-9_-]{1,64}` — a tag is woven into a scratch-leaf path component, so
a dotted spelling such as `science.corpus-write.v1` is refused. Science's own identity
domains are unaffected: `INTENT_DOMAIN` above is a `science.identity.v1`
domain and answers to that grammar, not to the engine's.
"""

WORLD_CONSUMER_TAG = "science-world-write-v1"
WORLD_INTENT_DOMAIN = "science.world-write-intent.v1"
STORE_CONSUMER_TAG = "science-store-write-v1"
STORE_WRITE_INTENT_DOMAIN = "science.store-write-intent.v1"

CREATED_FILE_MODE = 0o644
"""The adapter's one constant, carried by every created and replacement
**post**-state. Pre-states carry their observed mode, never this."""

CREATED_DIRECTORY_MODE = 0o755


def _observe_file(root: Path, path: str, index: int | None = None) -> FileState:
    """Read one regular-file pre-state with the executor's error mapping."""
    target = root / path
    try:
        observed = target.stat()
        content = target.read_bytes()
    except OSError as caught:
        raise ExecutionError(
            f"{path!r} could not be read for its pre-state: {caught}",
            index=index,
            applied=0,
        ) from caught
    if not stat_module.S_ISREG(observed.st_mode):
        raise ExecutionError(f"{path!r} is not a regular file", index=index, applied=0)
    return FileState(
        content_hash="sha256:" + sha256(content).hexdigest(),
        mode=stat_module.S_IMODE(observed.st_mode),
        byte_len=observed.st_size,
    )


def _missing_ancestors(
    root: Path,
    path: str,
    index: int,
    initial: dict[str, PathState],
    current: dict[str, PathState],
) -> list[Effect]:
    """Create the absent parents needed by a file create in the same transaction."""
    effects: list[Effect] = []
    components = path.split("/")[:-1]
    for depth in range(len(components)):
        prefix = "/".join(components[: depth + 1])
        if prefix in current or (root / prefix).exists():
            continue
        post = DirectoryState(mode=CREATED_DIRECTORY_MODE)
        initial[prefix] = ABSENT
        current[prefix] = post
        effects.append(CreateDirectory(effect_id=f"dir-{index}-{depth}", path=prefix, post=post))
    return effects


def _mapped_submit(
    *,
    backend: Backend,
    root: Path,
    metadata_root: Path,
    storage: StorageProfile,
    spec: TransactionSpec,
    payloads: _PlanPayloads,
) -> TransactionOutcome:
    """Submit through the executor's one conservative engine-error mapping."""

    def submit() -> TransactionOutcome:
        try:
            return run_transaction(
                backend,
                str(root),
                str(metadata_root),
                storage,
                spec,
                payloads,
            )
        except (ProjectApprovalRefused, SpecValidationError, PreconditionRefused, CapabilityUnavailable) as caught:
            # Rooted proof, adapter-built spec, clean refusal, missing
            # capability: each is raised before any project mutation, or refuses
            # cleanly with restoration proven by the engine's own contract.
            raise ExecutionError(str(caught), index=None, applied=0) from caught
        except PendingUnresolved as caught:
            raise ExecutionError(str(caught), index=None, applied=0) from caught
        except (MetadataStoreInvalid, ChainStateInvalid) as caught:
            raise ExecutionError(str(caught), index=None, applied=None) from caught
        except (TransactionHalted, ProtocolError) as caught:
            raise ExecutionError(str(caught), index=None, applied=None) from caught
        except AtomsError as caught:
            raise ExecutionError(str(caught), index=None, applied=None) from caught
        except Exception as caught:
            raise ExecutionError(str(caught), index=None, applied=None) from caught

    return submit()


class DurableExecutor:
    """The seam's `WritePlanExecutor`, compiling one `WritePlan` into one
    `TransactionSpec` and submitting it through the engine.

    All-or-nothing is the engine's property, relied on and never
    re-implemented. The complete `TransactionOutcome` is **discarded**: nothing
    here consumes it, and anchor carriage reads registration digests
    from the chain itself rather than from executor state.

    **The build follows path timelines, not independent operations.** A path may
    occur more than once in one plan and the engine validates a continuous
    timeline per path, so each occurrence's pre-state is the previous
    occurrence's post-state, and only a **first** occurrence reads disk.
    """

    def __init__(
        self,
        root: Path,
        *,
        backend: Backend,
        storage: StorageProfile,
        metadata_root: Path,
        consumer_tag: str,
        intent_domain: str,
        fulfills: str | None = None,
    ) -> None:
        self.root = Path(root)
        self._backend = backend
        self._storage = storage
        self._metadata_root = Path(metadata_root)
        self._consumer_tag = consumer_tag
        self._intent_domain = intent_domain
        self._fulfills = fulfills

    # --- the seam's one method ----------------------------------------------

    def execute(self, plan: WritePlan) -> None:
        if not plan:
            # Vacuous: no transaction, no chain entry — what `DefaultExecutor`
            # does with nothing to apply.
            return
        _refuse_malformed(plan)
        effects, initial_surface, final_surface, payloads = self._compile(plan)
        spec = build_spec(
            consumer_tag=self._consumer_tag,
            intent_digest=_write_intent_digest(plan, self._intent_domain),
            initial_surface=initial_surface,
            final_surface=final_surface,
            effects=effects,
            # The adapter reserves nothing and declares no ordering of its own.
            # `build_spec` supplies `schema_version` from the engine's own
            # constant, so no stale literal can ship here.
            dependencies=(),
            fulfills=self._fulfills,
            registered_paths=tuple(dict.fromkeys(operation.path for operation in plan)),
        )
        _mapped_submit(
            backend=self._backend,
            root=self.root,
            metadata_root=self._metadata_root,
            storage=self._storage,
            spec=spec,
            payloads=_PlanPayloads(payloads),
        )

    # --- the build ----------------------------------------------------------

    def _compile(
        self, plan: WritePlan
    ) -> tuple[tuple[Effect, ...], dict[str, PathState], dict[str, PathState], dict[str, bytes]]:
        initial: dict[str, PathState] = {}
        current: dict[str, PathState] = {}
        effects: list[Effect] = []
        payloads: dict[str, bytes] = {}

        for index, op in enumerate(plan):
            if op.path in current:
                pre = current[op.path]
            else:
                # A first-occurrence create reads nothing: its pre-state is
                # `ABSENT` by construction and `CreateFileNoClobber` enforces
                # absence engine-side.
                pre = ABSENT if isinstance(op, CreateOp) else _observe_file(self.root, op.path, index)
                initial[op.path] = pre

            if isinstance(op, CreateOp):
                if not isinstance(pre, AbsentState):
                    raise ExecutionError(
                        f"create at {op.path!r} is unsatisfiable: the state it would see is present",
                        index=index,
                        applied=0,
                    )
                post = _file_state(op.content)
                effects.extend(_missing_ancestors(self.root, op.path, index, initial, current))
                effects.append(CreateFileNoClobber(effect_id=f"op-{index}", path=op.path, post=post))
                payloads[post.content_hash] = op.content
                current[op.path] = post
            elif isinstance(op, ReplaceOp):
                observed = _require_file(pre, op, index)
                post = _file_state(op.content)
                effects.append(ReplaceFile(effect_id=f"op-{index}", path=op.path, pre=observed, post=post))
                payloads[post.content_hash] = op.content
                current[op.path] = post
            else:
                observed = _require_file(pre, op, index)
                effects.append(DeletePath(effect_id=f"op-{index}", path=op.path, pre=observed))
                current[op.path] = ABSENT

        return tuple(effects), initial, current, payloads


class DurableOperationPort:
    def __init__(
        self,
        root: Path,
        *,
        backend: Backend,
        storage: StorageProfile,
        metadata_root: Path,
        authority: Authority,
        profile: ProfileSpec,
    ) -> None:
        if type(authority) is not Authority:
            raise TypeError("a port binds an Authority")
        if not isinstance(profile, ProfileSpec):
            raise TypeError("a port binds a compiled ProfileSpec")
        self._profile = profile
        self.root = Path(root)
        self._backend = backend
        self._storage = storage
        self._metadata_root = Path(metadata_root)
        self._authority = authority

    @property
    def profile(self) -> ProfileSpec:
        return self._profile

    @property
    def authority(self) -> Authority:
        return self._authority

    def append_intent(self, payload: bytes) -> str:
        with _operation_lock_for(self.root):
            require_pins_agree(self.root, self._profile)
            mark_root_unresolved(self.root)  # an open intent is state a settle must recover
            try:
                return append_intent(
                    self._backend,
                    str(self.root),
                    str(self._metadata_root),
                    self._storage,
                    payload,
                )
            except (ProjectApprovalRefused, PreconditionRefused, CapabilityUnavailable) as caught:
                raise ExecutionError(str(caught), index=None, applied=0) from caught
            except PendingUnresolved as caught:
                # The same gate, before the intent entry is appended: the two
                # mappings state one engine contract and must not drift.
                raise ExecutionError(str(caught), index=None, applied=0) from caught
            except (MetadataStoreInvalid, ChainStateInvalid) as caught:
                raise ExecutionError(str(caught), index=None, applied=None) from caught
            except (TransactionHalted, ProtocolError) as caught:
                raise ExecutionError(str(caught), index=None, applied=None) from caught
            except AtomsError as caught:
                raise ExecutionError(str(caught), index=None, applied=None) from caught
            except Exception as caught:
                raise ExecutionError(str(caught), index=None, applied=None) from caught

    def preflight(self, plan: WritePlan) -> None:
        plan_preflight(plan)

    def execute(self, plan: WritePlan) -> None:
        """Publish a record that fulfills no intent."""
        with _operation_lock_for(self.root):
            require_pins_agree(self.root, self._profile)
            self._execute(plan)

    def _execute(self, plan: WritePlan) -> None:
        require_pins_agree(self.root, self._profile)
        _refuse_over_ceiling(plan)
        mark_root_unresolved(self.root)  # the commit bypasses the root state's executors
        DurableExecutor(
            self.root,
            backend=self._backend,
            storage=self._storage,
            metadata_root=self._metadata_root,
            consumer_tag=CONSUMER_TAG,
            intent_domain=INTENT_DOMAIN,
            fulfills=None,
        ).execute(plan)

    def execute_fulfilling(self, plan: WritePlan, fulfills: str) -> str:
        with _operation_lock_for(self.root):
            require_pins_agree(self.root, self._profile)
            self._execute_fulfilling(plan, fulfills)
            return _registration_for(self.root, self._backend, self._storage, self._metadata_root, fulfills)

    def execute_fulfilling_guarded(self, plan, fulfills, *, guard, fallback) -> GuardedCommit:
        from beliefs.corpus import ReadView

        with _operation_lock_for(self.root):
            require_pins_agree(self.root, self._profile)
            reason = guard(ReadView.opened_at(self.root))
            self._execute_fulfilling(plan if reason is None else fallback(reason), fulfills)
            entry = _committed_registration_for(self.root, self._backend, self._storage, self._metadata_root, fulfills)
            return GuardedCommit(entry, reason)

    def _execute_fulfilling(self, plan: WritePlan, fulfills: str) -> None:
        require_pins_agree(self.root, self._profile)
        _refuse_over_ceiling(plan)
        mark_root_unresolved(self.root)  # the commit bypasses the root state's executors
        DurableExecutor(
            self.root,
            backend=self._backend,
            storage=self._storage,
            metadata_root=self._metadata_root,
            consumer_tag=CONSUMER_TAG,
            intent_domain=INTENT_DOMAIN,
            fulfills=fulfills,
        ).execute(plan)


def _registration_for(root: Path, backend: Backend, storage: StorageProfile, metadata_root: Path, fulfills: str) -> str:
    """The digest of the one registration fulfilling `fulfills`, read back from
    the chain: digests come from the chain itself, as anchor
    carriage already reads them, and the executor's outcome stays discarded."""
    try:
        view = read_chain(backend, str(root), str(metadata_root), storage)
    except Exception as caught:
        # Every engine shape maps to the seam's one failure type.
        raise ExecutionError(f"registration readback failed: {caught}", index=None, applied=None) from caught
    matches = [
        digest for digest, entry in view.entries if type(entry) is RegisteredEntry and entry.fulfills == fulfills
    ]
    if len(matches) != 1:
        raise ExecutionError(
            f"expected exactly one registration fulfilling {fulfills}, found {len(matches)}", index=None, applied=None
        )
    return matches[0]


def _committed_registration_for(
    root: Path, backend: Backend, storage: StorageProfile, metadata_root: Path, fulfills: str
) -> str:
    """The digest of the one registration fulfilling `fulfills` whose settlement
    committed, read back from the chain. A rolled-back
    fulfilment leaves the intent open for a retry under the same intent (`RETRY_AFTER_ROLLBACK`), so the chain may
    hold earlier registrations for it;
    the engine refuses a second committed one, so exactly one is required."""
    try:
        view = read_chain(backend, str(root), str(metadata_root), storage)
    except Exception as caught:
        # Every engine shape maps to the seam's one failure type.
        raise ExecutionError(f"registration readback failed: {caught}", index=None, applied=None) from caught
    committed = {
        entry.registration
        for _, entry in view.entries
        if type(entry) is SettledEntry and entry.outcome is ChainOutcome.COMMITTED
    }
    matches = [
        digest
        for digest, entry in view.entries
        if type(entry) is RegisteredEntry and entry.fulfills == fulfills and digest in committed
    ]
    if len(matches) != 1:
        raise ExecutionError(
            f"expected exactly one committed registration fulfilling {fulfills}, found {len(matches)}",
            index=None,
            applied=None,
        )
    return matches[0]


class _PlanPayloads:
    """The planned-postimage bytes, content-addressed.

    Two effects writing identical content are supplied once, and the consumer
    never learns a staging path. `KeyError` — and only `KeyError` — is the
    signal for a digest this source has no binding for.
    """

    def __init__(self, blobs: Mapping[str, bytes]) -> None:
        self._blobs = dict(blobs)

    def open(self, digest: str) -> IO[bytes]:
        return io.BytesIO(self._blobs[digest])


def _file_state(content: bytes) -> FileState:
    return FileState(
        content_hash="sha256:" + sha256(content).hexdigest(),
        mode=CREATED_FILE_MODE,
        byte_len=len(content),
    )


def _path_state_view(state: PathState) -> PathStateView:
    if type(state) is FileState:
        return FileStateView(state.content_hash, state.byte_len)
    if type(state) is AbsentState:
        return AbsentStateView()
    if type(state) is DirectoryState:
        return NonRegularStateView("directory")
    if type(state) is SymlinkState:
        return NonRegularStateView("symlink")
    raise TypeError(f"unknown path state: {type(state).__name__}")


def _path_read_view(result: object) -> PathReadView:
    if type(result) is PathObserved:
        return PathObservedView(_path_state_view(result.state))
    if type(result) is ReadNotAttempted:
        return ReadNotAttemptedView(
            str(result.reason),
            result.lifecycle_state.value if result.lifecycle_state else None,
            result.detail,
        )
    if type(result) is ReadUnestablished:
        return ReadUnestablishedView(str(result.reason), result.detail)
    raise TypeError(f"unknown path read result: {type(result).__name__}")


def _store_outcome_view(outcome: TransactionOutcome) -> StoreOutcomeView:
    return StoreOutcomeView(
        outcome.txid,
        tuple((path, _path_state_view(state)) for path, state in outcome.final_states),
        outcome.registration,
    )


def _require_store_path(name: str, path: str) -> None:
    """Refuse a malformed store path as a beliefs refusal, before anything is submitted."""
    try:
        require_rel_path(name, path)
    except SpecValidationError as error:
        raise StoreWriteRefused(path, str(error)) from error


OBJECTS_REFUSAL = "objects/ is written only by tree-write"
OBJECTS_PREFIX = f"{OBJECT_PREFIX}/"


def _refuse_object_path(path: str) -> None:
    if path == "objects" or path.startswith("objects/"):
        raise StoreWriteRefused(path, OBJECTS_REFUSAL)


def _require_writable_store(root: Path, path: str) -> None:
    """Refuse a store root that does not grant writability before anything is submitted."""
    try:
        state = read_lifecycle_state(root)
    except CapabilityUnavailable:
        return
    except Exception as caught:
        raise ExecutionError(
            f"lifecycle read failed before store write: {caught}", index=None, applied=None
        ) from caught
    if state is not LifecycleState.WRITABLE:
        raise StoreWriteRefused(path, f"root lifecycle state {state.value} does not grant writability")


def _store_write(root: Path, path: str, content: bytes, intent: str) -> StoreOutcomeView:
    root = Path(root)
    _require_store_path("path", path)
    _refuse_object_path(path)
    _require_writable_store(root, path)
    initial: dict[str, PathState] = {}
    final: dict[str, PathState] = {}
    effects: list[Effect] = []
    post = _file_state(content)
    target = root / path
    projection: dict[str, str] = {
        "op": "write",
        "path": path,
        "content_sha256": sha256(content).hexdigest(),
    }
    if target.exists() or target.is_symlink():
        pre = _observe_file(root, path)
        initial[path] = pre
        projection["expected_digest"] = pre.content_hash.removeprefix("sha256:")
        effects.append(ReplaceFile("op-0", path, pre, post))
    else:
        initial[path] = ABSENT
        effects.extend(_missing_ancestors(root, path, 0, initial, final))
        effects.append(CreateFileNoClobber("op-0", path, post))
    final[path] = post
    spec = build_spec(
        consumer_tag=STORE_CONSUMER_TAG,
        intent_digest="sha256:" + v1.digest(STORE_WRITE_INTENT_DOMAIN, [projection]),
        initial_surface=initial,
        final_surface=final,
        effects=effects,
        dependencies=(),
        fulfills=None,
        registered_paths=(path,),
    )
    return _store_outcome_view(
        _mapped_submit(
            backend=_PRODUCTION_BACKEND,
            root=root,
            metadata_root=metadata_root_for(root),
            storage=PRODUCTION_STORAGE,
            spec=spec,
            payloads=_PlanPayloads({post.content_hash: content}),
        )
    )


class _ObjectPayloads:
    def __init__(self, sources: tuple[ObjectSource, ...]) -> None:
        self._sources = {source.digest: source.open for source in sources}

    def open(self, digest: str) -> IO[bytes]:
        return self._sources[digest]()


def _store_ensure_objects(root: Path, sources: tuple[ObjectSource, ...]) -> EnsuredObjectsView:
    root = Path(root)
    _require_writable_store(root, OBJECTS_PREFIX)
    items = tuple(
        (object_path(source.digest), FileState(source.digest, CREATED_FILE_MODE, source.size)) for source in sources
    )
    try:
        installed = ensure_files(
            _PRODUCTION_BACKEND,
            str(root),
            str(metadata_root_for(root)),
            PRODUCTION_STORAGE,
            items,
            _ObjectPayloads(sources),
        )
    except EnsureRefused as caught:
        if caught.reason is EnsureRefusal.PAYLOAD_MISMATCH:
            raise MalformedRecord(
                f"the bytes for {caught.path} do not match their declared digest and size"
            ) from caught
        raise StoreWriteRefused(caught.path, str(caught.reason)) from caught
    except (ProjectApprovalRefused, PendingUnresolved, PreconditionRefused) as caught:
        raise StoreWriteRefused(OBJECTS_PREFIX, str(caught)) from caught
    except Exception as caught:
        raise ExecutionError(str(caught), index=None, applied=None) from caught
    digests = {path: state.content_hash for path, state in items}
    return EnsuredObjectsView(tuple(digests[path] for path in installed))


def _store_register_tree(root: Path, tree: str, intent: str) -> StoreOutcomeView | None:
    root = Path(root)
    path = tree_record_path(tree)
    content = tree_record_bytes(tree)
    expected = _file_state(content)
    with _operation_lock_for(root):
        _require_writable_store(root, path)
        view = _inspect_registered(root)
        if not isinstance(view, WellFormedView) or view.pending:
            raise StoreWriteRefused(path, "the store chain is malformed or unsettled")
        claimed = held_states(view).get(path, ABSENT)
        ((_, observed),) = _capture(root, (path,))
        if claimed == ABSENT:
            if observed != ABSENT:
                raise StoreWriteRefused(path, "the file is present without a chain claim")
            return _create_store_file(root, path, content)
        if claimed != expected:
            raise StoreWriteRefused(path, "the chain claims a different record state")
        if observed != claimed:
            raise StoreWriteRefused(path, "the file disagrees with the state the chain claims")
        return None


def _create_store_file(root: Path, path: str, content: bytes) -> StoreOutcomeView:
    initial: dict[str, PathState] = {path: ABSENT}
    final: dict[str, PathState] = {}
    post = _file_state(content)
    effects = [
        *_missing_ancestors(root, path, 0, initial, final),
        CreateFileNoClobber("op-0", path, post),
    ]
    final[path] = post
    projection = {"op": "create", "path": path, "content_sha256": sha256(content).hexdigest()}
    spec = build_spec(
        consumer_tag=STORE_CONSUMER_TAG,
        intent_digest="sha256:" + v1.digest(STORE_WRITE_INTENT_DOMAIN, [projection]),
        initial_surface=initial,
        final_surface=final,
        effects=effects,
        dependencies=(),
        fulfills=None,
        registered_paths=(path,),
    )
    return _store_outcome_view(
        _mapped_submit(
            backend=_PRODUCTION_BACKEND,
            root=root,
            metadata_root=metadata_root_for(root),
            storage=PRODUCTION_STORAGE,
            spec=spec,
            payloads=_PlanPayloads({post.content_hash: content}),
        )
    )


def _store_delete(root: Path, path: str, intent: str) -> StoreOutcomeView:
    root = Path(root)
    _require_store_path("path", path)
    _refuse_object_path(path)
    pre = _observe_file(root, path)
    spec = build_spec(
        consumer_tag=STORE_CONSUMER_TAG,
        intent_digest="sha256:"
        + v1.digest(
            STORE_WRITE_INTENT_DOMAIN,
            [
                {
                    "op": "delete",
                    "path": path,
                    "expected_digest": pre.content_hash.removeprefix("sha256:"),
                }
            ],
        ),
        initial_surface={path: pre},
        final_surface={path: ABSENT},
        effects=(DeletePath("op-0", path, pre),),
        dependencies=(),
        fulfills=None,
        registered_paths=(path,),
    )
    return _store_outcome_view(
        _mapped_submit(
            backend=_PRODUCTION_BACKEND,
            root=root,
            metadata_root=metadata_root_for(root),
            storage=PRODUCTION_STORAGE,
            spec=spec,
            payloads=_PlanPayloads({}),
        )
    )


def _store_move(root: Path, source: str, destination: str, intent: str) -> StoreOutcomeView:
    root = Path(root)
    _require_store_path("source", source)
    _require_store_path("destination", destination)
    _refuse_object_path(source)
    _refuse_object_path(destination)
    pre = _observe_file(root, source)
    spec = build_spec(
        consumer_tag=STORE_CONSUMER_TAG,
        intent_digest="sha256:"
        + v1.digest(
            STORE_WRITE_INTENT_DOMAIN,
            [
                {
                    "op": "move",
                    "source": source,
                    "destination": destination,
                    "expected_digest": pre.content_hash.removeprefix("sha256:"),
                }
            ],
        ),
        initial_surface={source: pre, destination: ABSENT},
        final_surface={source: ABSENT, destination: pre},
        effects=(MoveNoClobber("op-0", source, destination, pre),),
        dependencies=(),
        fulfills=None,
        registered_paths=(source, destination),
    )
    return _store_outcome_view(
        _mapped_submit(
            backend=_PRODUCTION_BACKEND,
            root=root,
            metadata_root=metadata_root_for(root),
            storage=PRODUCTION_STORAGE,
            spec=spec,
            payloads=_PlanPayloads({}),
        )
    )


def _store_read_path(root: Path, path: str) -> PathReadView:
    return _path_read_view(
        read_path_state(
            _PRODUCTION_BACKEND,
            str(root),
            str(metadata_root_for(root)),
            PRODUCTION_STORAGE,
            path,
        )
    )


def _store_append_intent(root: Path, payload: bytes) -> str:
    try:
        return append_intent(
            _PRODUCTION_BACKEND,
            str(root),
            str(metadata_root_for(root)),
            PRODUCTION_STORAGE,
            payload,
        )
    except (ProjectApprovalRefused, PreconditionRefused, CapabilityUnavailable) as caught:
        raise ExecutionError(str(caught), index=None, applied=0) from caught
    except PendingUnresolved as caught:
        raise ExecutionError(str(caught), index=None, applied=0) from caught
    except (MetadataStoreInvalid, ChainStateInvalid) as caught:
        raise ExecutionError(str(caught), index=None, applied=None) from caught
    except (TransactionHalted, ProtocolError) as caught:
        raise ExecutionError(str(caught), index=None, applied=None) from caught
    except AtomsError as caught:
        raise ExecutionError(str(caught), index=None, applied=None) from caught
    except Exception as caught:
        raise ExecutionError(str(caught), index=None, applied=None) from caught


def _store_publish_fulfilling(root: Path, plan: SeamWritePlan, fulfills: str) -> str:
    """Publish the observation plan fulfilling `fulfills` and return its digest."""
    _refuse_over_ceiling(cast(WritePlan, plan))
    metadata_root = metadata_root_for(root)
    DurableExecutor(
        root,
        backend=_PRODUCTION_BACKEND,
        storage=PRODUCTION_STORAGE,
        metadata_root=metadata_root,
        consumer_tag=CONSUMER_TAG,
        intent_domain=INTENT_DOMAIN,
        fulfills=fulfills,
    ).execute(cast(WritePlan, plan))
    return _registration_for(root, _PRODUCTION_BACKEND, PRODUCTION_STORAGE, metadata_root, fulfills)


def _require_file(pre: PathState, op: ReplaceOp | DeleteOp, index: int) -> FileState:
    """The digest **and** the existence precondition, both against the state the
    operation will actually see.

    Without the existence half, an operation unsatisfiable by construction would
    fall through to the engine's timeline validation and surface mislabelled as
    an adapter bug.
    """
    if not isinstance(pre, FileState):
        raise ExecutionError(
            f"{op.op} at {op.path!r} is unsatisfiable: the state it would see is absent",
            index=index,
            applied=0,
        )
    if pre.content_hash != "sha256:" + op.expected_digest:
        raise ExecutionError(
            f"{op.path!r} does not hold the expected content: {pre.content_hash} != sha256:{op.expected_digest}",
            index=index,
            applied=0,
        )
    return pre


def _refuse_malformed(plan: WritePlan) -> None:
    """The lexically decidable checks, before any read.

    `nodes` owns the predicate for its own namespace and for lexical escape —
    `validate_plan` is exported precisely so a durable executor keeps one
    authority for it. What it cannot know about is the **engine's** own leaves,
    so that residue is checked here, and `atoms` refuses such a path at compile
    time besides.
    """
    validate_plan(plan)
    for op in plan:
        for component in op.path.split("/"):
            if component.startswith(SCRATCH_SIGIL):
                raise PlanRefusedError(f"path names an engine-reserved leaf: {op.path!r}")


def _refuse_over_ceiling(plan: WritePlan) -> None:
    """Refuse oversized qualifying publications before executor construction."""
    for op in plan:
        content = getattr(op, "content", None)
        if isinstance(content, bytes) and len(content) > RECORD_CEILING:
            raise PlanRefusedError(
                f"planned postimage at {op.path!r} is {len(content)} bytes, "
                f"over the {RECORD_CEILING}-byte record ceiling"
            )


def plan_preflight(plan: WritePlan) -> None:
    """The two checks that need no engine state."""
    _refuse_malformed(plan)
    _refuse_over_ceiling(plan)


def _durable_executor(root: Path) -> DurableExecutor:
    return DurableExecutor(
        root,
        backend=_PRODUCTION_BACKEND,
        storage=PRODUCTION_STORAGE,
        metadata_root=metadata_root_for(root),
        consumer_tag=CONSUMER_TAG,
        intent_domain=INTENT_DOMAIN,
    )


class _DurableExecutorFactory:
    """The stable root-taking factory the write API is built with, carrying the
    root's recovery capability."""

    def __call__(self, root: Path) -> DurableExecutor:
        return _durable_executor(root)

    def recover(self, root: Path) -> None:
        """Resolve the engine's recovery for `root`: a no-op on a
        root that is not writable — the write itself refuses registration —
        else `read_chain`, which resolves recovery under the project lock."""
        target = Path(root)
        try:
            state = read_lifecycle_state(target)
        except CapabilityUnavailable:
            # An uncertified tuple is not writable by the engine's own
            # judgment, and the write itself refuses with this same cause — recovery
            # has nothing to do and must not manufacture a different refusal shape.
            return
        except Exception as caught:
            # An I/O failure proves nothing about the root; the flag stays set.
            raise ExecutionError(
                f"lifecycle read failed before recovery: {caught}", index=None, applied=None
            ) from caught
        if state is not LifecycleState.WRITABLE:
            return  # an unregistered (metadata-less) or read-only root has nothing to recover; the write itself refuses
        try:
            read_chain(_PRODUCTION_BACKEND, str(target), str(metadata_root_for(target)), PRODUCTION_STORAGE)
        except Exception as caught:
            # One seam failure type.
            raise ExecutionError(f"recovery failed: {caught}", index=None, applied=None) from caught


_DURABLE_EXECUTOR_FACTORY = _DurableExecutorFactory()


def durable_executor_factory() -> _DurableExecutorFactory:
    """The stable root-taking factory the write API is built with."""
    return _DURABLE_EXECUTOR_FACTORY


def _world_executor(root: Path) -> DurableExecutor:
    return DurableExecutor(
        root,
        backend=_PRODUCTION_BACKEND,
        storage=PRODUCTION_STORAGE,
        metadata_root=metadata_root_for(root),
        consumer_tag=WORLD_CONSUMER_TAG,
        intent_domain=WORLD_INTENT_DOMAIN,
    )


def _world_executor_factory() -> Callable[[Path], DurableExecutor]:
    return _world_executor


def _chain_head(root: Path) -> tuple[str, str]:
    """One root's `(genesis_digest, tip)`, with recovery already completed.

    `read_chain` takes the project lock and resolves recovery before it
    projects, so the two digests are chain state rather than whatever a
    survivor left behind. Only the digests are returned: the `ChainView` — its
    entries, its engine types — stops here, which is what lets the world layer
    anchor an epoch to a chain without importing the engine that keeps one.

    **The seam's `_read_head` issues the identical `read_chain` call with a
    deliberately different error contract, and the asymmetry is not drift.**
    That one is a seam adapter, so it must translate
    `ChainStateInvalid` and `TransactionHalted` into `LogEvidenceRefused`;
    this one is the build's chain reader, whose callers — preflight,
    publication — already handle the engine's own exceptions and would be
    changed, not helped, by a Science-typed refusal appearing under them.
    Making the two calls agree would break one of the two contracts.
    """
    view = read_chain(
        _PRODUCTION_BACKEND,
        str(root),
        str(metadata_root_for(root)),
        PRODUCTION_STORAGE,
    )
    return (view.genesis_digest, view.tip)


def chain_head_reader() -> Callable[[Path], tuple[str, str]]:
    """The stable root-taking chain reader a `World` is built with.

    Stable in the same sense as `durable_executor_factory`: the same object
    every call, so a caller can assert that a world holds *this*
    reader rather than one that merely behaves like it.
    """
    return _chain_head


# --- the log seam ------------------------------------------------------------
#
# `atoms` inspection results are engine types, and every act of the log
# verification discriminates over one. Rather than let those classes be
# named above this module, the conversion below re-types the *shape* into
# `beliefs.world.logmodel`'s closed unions and carries the *facts* — the path
# state fingerprints — as the engine's own objects, opaque and compared only by
# equality. That is the whole of the seam's cleverness, and it is what makes
# "Science owns no second summary model" a mechanism.


_DEFECT_KINDS: dict[DefectKind, ViewDefectKind] = {
    DefectKind.FOREIGN_LEAF: "foreign-leaf",
    DefectKind.NAME_BYTES_MISMATCH: "name-mismatch",
    DefectKind.UNDECODABLE_ENTRY: "undecodable-entry",
    DefectKind.GENESIS_COUNT: "genesis-count",
    DefectKind.MISSING_PREDECESSOR: "missing-predecessor",
    DefectKind.SIBLING_BRANCH: "sibling-branch",
    DefectKind.CYCLE: "cycle",
    DefectKind.ORPHAN_HISTORY: "orphan-history",
    DefectKind.SETTLEMENT_WITHOUT_REGISTRATION: "settlement-unregistered",
    DefectKind.SETTLEMENT_TXID_MISMATCH: "settlement-txid-mismatch",
    DefectKind.DUPLICATE_SETTLEMENT: "duplicate-settlement",
    DefectKind.DUPLICATE_REGISTRATION: "duplicate-registration",
    DefectKind.FULFILLS_UNRESOLVED: "fulfills-invalid",
    DefectKind.DUPLICATE_FULFILLMENT: "duplicate-fulfillment",
}
"""The taxonomy, member by member, in the engine's own declaration order.

Three names differ between the vocabularies and the difference is deliberate,
not drift: the engine's `NAME_BYTES_MISMATCH`, `SETTLEMENT_WITHOUT_REGISTRATION`
and `FULFILLS_UNRESOLVED` are spelled `name-mismatch`,
`settlement-unregistered` and `fulfills-invalid` in the chain defect taxonomy. The
mapping is **closed**: an engine member absent from it raises rather than
producing a view, because a fifteenth defect kind Science silently dropped
would be a malformed chain reported as something else.
"""


def _surface_view(surface: tuple[tuple[str, PathStateJSON], ...]) -> tuple[tuple[str, object], ...]:
    """Decode a chain-carried surface into the engine's `PathState` values.

    The two atoms forms meet here: entries carry `PathStateJSON` and capture
    returns `PathState`, so decoding with the engine's own `state_from_json`
    is what lets replay compare a chain fact against a disk fact directly.
    Science does not build or interpret the result: replay receives it
    opaquely, and mechanical projection can return it only to the engine-owned
    encoder.
    """
    return tuple((path, state_from_json(state)) for path, state in surface)


def _state_facts(state: object) -> tuple[tuple[str, str], ...]:
    return state_to_json(cast(PathState, state))


def _entry_view(digest: str, entry: Entry) -> EntryView:
    if type(entry) is GenesisEntry:
        return GenesisEntryView(digest=digest, payload=entry.payload, baseline=_surface_view(entry.baseline))
    if type(entry) is RegisteredEntry:
        return RegisteredEntryView(
            digest=digest,
            txid=entry.txid,
            intent_digest=entry.intent_digest,
            consumer_tag=entry.consumer_tag,
            initial=_surface_view(entry.initial),
            final=_surface_view(entry.final),
            fulfills=entry.fulfills,
        )
    if type(entry) is SettledEntry:
        return SettledEntryView(
            digest=digest,
            txid=entry.txid,
            registration=entry.registration,
            committed=entry.outcome is ChainOutcome.COMMITTED,
        )
    if type(entry) is IntentEntry:
        return IntentEntryView(digest=digest, payload=entry.payload)
    raise ProtocolError(f"unknown chain entry class: {type(entry).__name__}")


def _chain_view(inspection: ChainInspection) -> ChainView:
    """One `atoms` inspection result, re-typed into Science's vocabulary."""
    if type(inspection) is AbsentChain:
        return AbsentView()
    if type(inspection) is MalformedChain:
        defect = inspection.defect
        kind = _DEFECT_KINDS.get(defect.kind)
        if kind is None:
            raise ProtocolError(f"unmapped chain defect kind: {defect.kind}")
        return MalformedView(DefectView(kind=kind, subject=defect.subject, detail=defect.detail))
    if type(inspection) is WellFormedChain:
        entries = tuple(_entry_view(digest, entry) for digest, entry in inspection.entries)
        genesis = entries[0] if entries else None
        if type(genesis) is not GenesisEntryView:
            raise ProtocolError("a well-formed chain's first entry is not its genesis")
        return WellFormedView(genesis=genesis, entries=entries, tip=inspection.tip, pending=inspection.pending)
    raise ProtocolError(f"unknown chain inspection result: {type(inspection).__name__}")


@contextmanager
def _inspect_escapes() -> Iterator[None]:
    """The two inspect-phase translations, minted in one place.

    Exactly two exceptions are caught: everything else — `ProtocolError`, the
    volume and store setup errors, anything unforeseen — keeps its own
    contract, because a seam that swallowed the unforeseen would report an
    engine bug as evidence that could not be obtained.
    """
    try:
        yield
    except ChainStateInvalid as caught:
        raise LogEvidenceRefused("inspect", "ChainStateInvalid", str(caught)) from caught
    except TransactionHalted as caught:
        raise LogEvidenceRefused("inspect", "TransactionHalted", str(caught)) from caught


def _inspect_registered(root: Path) -> ChainView:
    with _inspect_escapes():
        inspection = inspect_chain(_PRODUCTION_BACKEND, str(root), str(metadata_root_for(root)), PRODUCTION_STORAGE)
    return _chain_view(inspection)


def _inspect_detached(root: Path) -> ChainView:
    with _inspect_escapes():
        inspection = inspect_chain_detached(_PRODUCTION_BACKEND, str(root))
    return _chain_view(inspection)


def _read_preimage(root: Path, txid: str, path: str, max_bytes: int) -> PreimageEvidence:
    """The seam's preimage read: the engine's owned
    bytes, its availability refusal as evidence, its integrity refusals as
    `LogEvidenceRefused`.

    Exactly four engine exceptions are caught. `PreconditionRefused` — a
    non-writable root, a non-file pre-state, history not retained — is what
    the absence finding records; the other three are the engine states that escape the inspecting commands, and
    corrupt local history, none of which is judged. `ProtocolError` and the
    setup errors keep their own contracts, as `_inspect_escapes` rules.
    """
    try:
        payload = read_preimage(
            _PRODUCTION_BACKEND,
            str(root),
            str(metadata_root_for(root)),
            PRODUCTION_STORAGE,
            txid,
            path,
            max_bytes=max_bytes,
        )
    except PreconditionRefused as caught:
        return PreimageUnavailable(str(caught))
    except MetadataStoreInvalid as caught:
        raise LogEvidenceRefused("preimage", "MetadataStoreInvalid", str(caught)) from caught
    except ChainStateInvalid as caught:
        raise LogEvidenceRefused("preimage", "ChainStateInvalid", str(caught)) from caught
    except TransactionHalted as caught:
        raise LogEvidenceRefused("preimage", "TransactionHalted", str(caught)) from caught
    return PreimageRead(payload)


def _capture(root: Path, paths: tuple[str, ...]) -> tuple[tuple[str, object], ...]:
    """State exactly the named paths, the engine's values passed through.

    Nothing is decoded, wrapped or copied on the way out: the tuple the engine
    built is the tuple the seam hands on.
    """
    try:
        return capture_states(_PRODUCTION_BACKEND, str(root), paths)
    except PreconditionRefused as caught:
        raise LogEvidenceRefused("capture", "PreconditionRefused", str(caught)) from caught


def _read_head(root: Path) -> ChainHead:
    """The validated head, with the genesis payload it was read alongside.

    The twin of `_chain_head` above — same `read_chain` call, deliberately
    different error contract; see that docstring for why they must not be
    made to agree.
    """
    with _inspect_escapes():
        view = read_chain(_PRODUCTION_BACKEND, str(root), str(metadata_root_for(root)), PRODUCTION_STORAGE)
    genesis = view.entries[0][1] if view.entries else None
    if type(genesis) is not GenesisEntry:
        raise ProtocolError("a validated chain's first entry is not its genesis")
    return ChainHead(genesis_digest=view.genesis_digest, genesis_payload=genesis.payload, tip=view.tip)


def _store_genesis(root: Path) -> bytes:
    return _read_head(root).genesis_payload


_STORE_ROUTINE_REFUSALS = (ProjectApprovalRefused, PreconditionRefused, PendingUnresolved)


def _store_refusal(caught: Exception) -> bool:
    """A routine engine refusal of the store transaction: raised before any mutation or refusing cleanly, `applied ==
    0`, and a cause in the closed set. `_mapped_submit` wraps every exception
    as `ExecutionError`, so neither the class nor the phase alone says a
    refusal happened. This predicate is the composition root's own — the only
    module that may name `atoms`'s exception types — and reaches the holdings
    boundary through `StoreActSeam.store_refusal`, whose signature is the
    stdlib-only `Callable[[Exception], bool]`; every caller passes an
    `ExecutionError`, and the `isinstance` guard keeps that an assumption this
    function checks rather than merely relies on."""
    return (
        isinstance(caught, ExecutionError) and caught.applied == 0 and type(caught.__cause__) in _STORE_ROUTINE_REFUSALS
    )


@contextmanager
def _holdings_corpus_lock(root: Path) -> Iterator[None]:
    with _operation_lock_for(root):
        yield


_HOLDINGS_SEAM = StoreActSeam(
    corpus_lock=_holdings_corpus_lock,
    append_intent=_store_append_intent,
    publish_fulfilling=_store_publish_fulfilling,
    read_path=_store_read_path,
    store_write=_store_write,
    store_delete=_store_delete,
    store_move=_store_move,
    store_genesis=_store_genesis,
    store_refusal=_store_refusal,
    store_ensure_objects=_store_ensure_objects,
    store_register_tree=_store_register_tree,
)


def holdings_seam() -> StoreActSeam:
    return _HOLDINGS_SEAM


@contextmanager
def _world_lock(root: Path) -> Iterator[None]:
    with _world_lock_for(root):
        yield


def _lifecycle_state_value(root: Path) -> str:
    """The seam's lifecycle reading: the closed union's string value, so the
    world layer branches on the fact without holding the engine's type."""
    return read_lifecycle_state(Path(root)).value


_LOG_SEAM = LogSeam(
    inspect_registered=_inspect_registered,
    inspect_detached=_inspect_detached,
    capture=_capture,
    read_head=_read_head,
    # The engine's own absent singleton, never a Science reconstruction: it is
    # the default of replay's union comparison, and a value that merely
    # compared equal would be a second summary model with one member.
    absent_state=ABSENT,
    world_lock=_world_lock,
    # The write API's own lock-only lookup, unwrapped: an audit and a writer
    # contending for one corpus root must contend for one object.
    corpus_lock=_operation_lock_for,
    lifecycle_state=_lifecycle_state_value,
    state_facts=_state_facts,
    read_preimage=_read_preimage,
)


def _log_seam() -> LogSeam:
    """The production seam — one object, stable across calls.

    Stable in the same sense as `durable_executor_factory` and
    `chain_head_reader`: an act may be asserted to hold *this* seam rather
    than one that merely behaves like it.
    """
    return _LOG_SEAM


def log_seam() -> LogSeam:
    """The production log seam, exposed for the session composition."""
    return _log_seam()


def _is_file_state(state: object) -> bool:
    return type(state) is FileState


def _file_matches(state: object, data: bytes) -> bool:
    """The bytes are what the judgment reads; the mode and length are the
    engine's (a created file carries `CREATED_FILE_MODE`), so only the content
    hash — `_file_state`'s `"sha256:"` spelling — is compared."""
    return type(state) is FileState and state.content_hash == "sha256:" + sha256(data).hexdigest()


_MOMENT_SEAM = MomentSeam(
    # The written root is read registered: its recovery runs under the lock this
    # process holds. Every other root is read detached — `inspect_registered`
    # can append to a chain through recovery, and taking that root's lock would
    # nest inside the written root's.
    inspect_written=_inspect_registered,
    inspect_other=_inspect_detached,
    absent_state=ABSENT,
    is_file=_is_file_state,
    file_matches=_file_matches,
)


def moment_seam() -> MomentSeam:
    """The production seam of the intent-position judgment: the engine's `FileState` comparison and `ABSENT`, as
    callables."""
    return _MOMENT_SEAM


def anchor_heads(
    world: World,
    corpus_ids: frozenset[str],
    *,
    store_roots: tuple[tuple[str, Path], ...] = (),
) -> tuple[LogHeadRecord, ...]:
    """The explicit anchor act: record each named subject's present chain head.

    The wrapper is the whole of what this module adds — the production seam.
    The act itself is `beliefs.world.anchors._anchor_heads`, which holds no
    engine capability of its own and is testable against a stand-in seam. Each `store_roots` pair is
    `(store_id, root)`: a store resolves through no registry, so the caller
    supplies the carrier, and the genesis is verified to carry that
    `store_id` before head acceptance or registry mutation.
    """
    return _anchor_heads(world, corpus_ids, store_roots=store_roots, seam=_log_seam())


def export_head_artifact(world: World, subject: Subject, *, store_root: Path | None = None) -> bytes:
    """One subject's head, as the canonical bytes of a standalone artifact.

    Writes nothing and mints no record: export *is* the return of the value,
    and storing it with an external holder is the holder's job — which is also
    what makes it the one act that can anchor the world chain.
    A store subject supplies its root, under the same binding the anchor act
    holds: the genesis must carry the subject's own `store_id`.
    """
    return _export_head_artifact(world, subject, store_root=store_root, seam=_log_seam())


def audit_log(
    config: WorldConfig,
    subject: Subject,
    target_root: Path,
    observers: ObserverSet,
    *,
    actor: str,
    history: Mapping[str, bytes] | None = None,
) -> LogReport:
    """Judge one root's chain against one observer set, and report. Writes
    nothing and mints nothing.

    The wrapper is the whole of what this module adds — the production seam.
    The act is `beliefs.world._log.audit._audit_log`, which takes the world
    **configuration** rather than an opened `World` precisely so that it runs
    on the worlds `open_world` refuses,
    and an **explicit** target root, which is never associated to the subject
    by reading its manifest.
    """
    return _audit_log(config, subject, target_root, observers, actor=actor, history=history, seam=_log_seam())


def admit_arrival(
    world: World,
    corpus_root: Path,
    provenance: ReplicaOf,
    observers: ObserverSet,
    *,
    history: Mapping[str, bytes] | None = None,
) -> tuple[AdmissionRecord, LogReport]:
    """Admit an arriving replica, its traveled chain verified first.

    The wrapper is the whole of what this module adds — the production seam.
    The act is `beliefs.world._log.arrival._admit_arrival`, which loads the arriving
    root's manifest itself under that root's own lock, verifies against
    `Corpus(provenance.parent_corpus_id)` — the chain a replica carries is its
    parent's — and commits through the one admission core `World.admit` commits
    through.

    Returns the `AdmissionRecord` and the verification report **side by side**:
    the observer bound is never discarded, and it never enters admission
    identity, which this act does not amend. `World.admit` refuses
    `ReplicaOf` outright, since it holds no verdict to report.
    """
    return _admit_arrival(world, corpus_root, provenance, observers, history=history, seam=_log_seam())


def epochs_ordered(config: WorldConfig, e1: str, e2: str) -> Ordering:
    """Whether `e2` orders after `e1`, by the world chain's own ancestry.

    Ordered iff E2's build-start world head
    descends from the settlement that committed E1's publication; a missing or
    rolled-back publication is `unordered`. Epoch sequence numbers are read by
    nothing. This is the predicate only — the event-level
    relation is `event_order`.
    """
    return _epochs_ordered(config, e1, e2, seam=_log_seam())


def event_order(config: WorldConfig, a: Event, b: Event) -> Order:
    """Whether `a` precedes `b`, `b` precedes `a`, or neither — the event-level
    relation, over captured corpus heads.

    Same chain by ancestry; across chains only through world-ancestry-ordered
    cuts, witness-asymmetrically (`a-precedes-b` iff `W(a, b)` and not
    `W(b, a)`), `unordered` the default answer. Epoch sequence numbers are read
    by nothing.
    """
    return _event_order(config, a, b, seam=_log_seam())


def durable_operation_port(root: Path, authority: Authority, *, profile: ProfileSpec) -> DurableOperationPort:
    """The port `open_corpus` binds, exposed for the session composition."""
    resolved = Path(root).resolve()
    return DurableOperationPort(
        resolved,
        backend=_PRODUCTION_BACKEND,
        storage=PRODUCTION_STORAGE,
        metadata_root=metadata_root_for(resolved),
        authority=authority,
        profile=profile,
    )


def open_corpus(
    corpus_root: Path,
    *,
    authority: Authority,
    profile: ProfileSpec,
    coordination_resolver: CoordinationResolver | None = None,
) -> CorpusWriter:
    """The composition root's product: a write API bound to one corpus root,
    writing through the certified engine.

    The root is registered by `init_corpus_root`, never by this call. A corpus
    opened against an unregistered root constructs and reads; its first write
    refuses with the engine's registration refusal as cause.
    """
    root = Path(corpus_root).resolve()
    return CorpusWriter(
        root,
        durable_executor_factory(),
        authority=authority,
        profile=profile,
        operation_port=durable_operation_port(root, authority, profile=profile),
        coordination_resolver=coordination_resolver,
    )


def install_shipped_world_rules(world: World) -> tuple[RuleBinding, ...]:
    """Hold this package's five shipped enumeration rules in one world — the
    explicit act, never a side effect of initialization or opening.

    It mirrors adoption: shipping content and holding it are two decisions, and
    a world that installed whatever its installed package happened to carry
    would be resolving receipts against a store nobody chose. Each bundle is
    one create-only transaction, and re-running the act over unchanged content
    submits none.
    """
    return tuple(install_rule_binding(world, bundle) for bundle in shipped_rule_bundles())


def open_world(config: WorldConfig, *, authority: Authority) -> World:
    """Open one configured world root, its three identity claims agreeing.

    A world says who it is in three places — the configuration the caller holds,
    the `world.yaml` mirror, and the chain genesis the root was minted under —
    and this is the surface every ordinary consumer crosses, so it is where the
    disagreement is **refused**. The genesis payload is read through `read_chain`, and
    the two refusals it can raise are the export act's own, single-homed in
    `anchors._require_world_genesis`: a payload that is not a Science world
    genesis at all says the root was never initialized as one
    (`WorldUninitialized`), and a well-formed genesis naming another world says
    the configuration and the chain disagree (`WorldIdMismatch`).

    A root with **no registered chain at all** joins the first of those two.
    `read_chain` reports it as `PreconditionRefused`, and `WorldUninitialized` is
    already Science's name for the state — the very name the mirror loader raises
    for a root `init_world_root` never made. The mapping is made **here**, at the
    boundary that made the read, and not in the seam: the translation
    vocabulary is closed at three engine states and this is not one of them.

    **The mapping is conditioned, not by type.** `PreconditionRefused` is not
    that one fact: `read_chain` resolves recovery *before* it reaches the
    registration check, and resolution refuses with the same class for reasons of
    its own — an observation whose namespace moved under it, a create whose
    target appeared while the plan ran. Renaming any of those "never initialized
    as a world" would be a false statement about a registered root that is
    mid-recovery, with the truth visible only on `__cause__`. So only
    `UNREGISTERED_ROOT`'s exact wording is mapped and everything else propagates
    untouched.

    **Opening is no longer a cheap read.** `read_chain` takes the atoms project
    lock and **resolves recovery** before it answers, so this call can now block
    on a concurrent build or writer holding the same root's lease, recovers an
    interrupted transaction as a side effect of opening, and requires the
    certified volume that every other act on an opened `World` already required.

    The detection/refusal split is deliberate: `audit_log` **reports** the same
    fact as a subject-mismatch finding and takes the configuration rather than
    an opened `World` precisely so that auditing the worlds this call refuses
    stays possible.
    """
    mirror_id = _load_world_mirror(config.world_root)
    if mirror_id != config.world_id:
        raise WorldIdMismatch(f"{config.world_root / 'world.yaml'}: world_id does not match configuration")
    try:
        head = _log_seam().read_head(config.world_root)
    except PreconditionRefused as caught:
        if str(caught) != UNREGISTERED_ROOT:
            # Recovery resolution ran first and refused for a reason of its own.
            # That is not this refusal and is not renamed into it.
            raise
        raise WorldUninitialized(
            f"{config.world_root}: the world root carries no registered chain, so it was never initialized "
            "as a world; init_world_root is the act that mints one"
        ) from caught
    _require_world_genesis(config.world_root, head.genesis_payload, config.world_id)
    return World(
        config,
        _world_executor_factory(),
        chain_head=chain_head_reader(),
        corpus_executor_factory=durable_executor_factory(),
        authority=authority,
    )


class _CarrierBusy(Exception):
    """An existing metadata lock is held by another observation or writer."""


class _LifecycleUnavailable(Exception):
    """The root could not be classified under its existing lock."""


@contextmanager
def _carrier_guard(path: Path) -> Iterator[str]:
    """Keep the carrier stable without opening a second lock for classification."""
    try:
        resolved = path.resolve()
        lock = acquire_existing_project_lock(_PRODUCTION_BACKEND, str(metadata_root_for(resolved)), blocking=False)
    except (OSError, AtomsError) as error:
        raise _LifecycleUnavailable(f"{path}: cannot lock metadata: {error}") from error
    if lock is None:
        raise _CarrierBusy(f"{path}: carrier metadata is busy")
    with lock:
        try:
            state = classify_carrier_under_lock(lock, str(resolved), PRODUCTION_STORAGE, CERTIFIED_ALLOWLIST).state
        except sqlite3.ProgrammingError:
            raise
        except (OSError, AtomsError, sqlite3.DatabaseError) as error:
            raise _LifecycleUnavailable(f"{path}: cannot classify carrier: {error}") from error
        if state not in (
            LifecycleState.WRITABLE,
            LifecycleState.READ_ONLY_SERVICEABLE,
            LifecycleState.READ_ONLY_UNSERVICEABLE,
        ):
            raise _LifecycleUnavailable(f"{path}: {state}")
        yield state.value


@contextmanager
def _existing_guard(root: Path, kind: str, writable: bool) -> Iterator[None]:
    try:
        lock = acquire_existing_project_lock(_PRODUCTION_BACKEND, str(metadata_root_for(root)), blocking=False)
    except (OSError, AtomsError) as error:
        raise WorldReadUnavailable(f"{root}: cannot acquire the existing {kind} lock: {error}") from error
    if lock is None:
        raise WorldReadUnavailable(f"{root}: the {kind} is busy", busy=kind == "world")
    with lock:
        if writable:
            carrier = classify_carrier_under_lock(lock, str(root), PRODUCTION_STORAGE, CERTIFIED_ALLOWLIST)
            if carrier.state is not LifecycleState.WRITABLE:
                raise WorldReadUnavailable(f"{root}: {kind} is not writable: {carrier.state}")
        yield


@contextmanager
def _detached_world_read(config: WorldConfig, *, writable: bool = False) -> Iterator[WellFormedView]:
    root = config.world_root
    with _existing_guard(root, "world", writable):
        try:
            chain = _inspect_detached(root)
        except (AtomsError, OSError, LogEvidenceRefused) as error:
            raise WorldReadUnavailable(f"{root}: cannot inspect the world chain: {error}") from error
        if isinstance(chain, AbsentView):
            raise WorldUninitialized(f"{root}: no world chain is registered")
        if not isinstance(chain, WellFormedView):
            raise WorldReadUnavailable(f"{root}: malformed world chain")
        if chain.pending:
            raise WorldReadUnavailable(f"{root}: the world chain has a pending registration")
        if _load_world_mirror(root) != config.world_id:
            raise WorldIdMismatch(f"{root / 'world.yaml'}: world_id does not match configuration")
        _require_world_genesis(root, chain.genesis.payload, config.world_id)
        yield chain


@contextmanager
def _repin_holds(
    world_id: str,
    world_root: Path,
    corpus_roots: tuple[Path, ...],
    write_root: Path,
    available: tuple[DomainContract, ...],
    write_profile: ProfileSpec,
) -> Iterator[Offline]:
    if not isinstance(write_profile, ProfileSpec):
        raise RepinRefused("a compiled write profile is required")
    roots = (world_root, *corpus_roots)
    managed = roots + tuple(metadata_root_for(p) for p in roots)
    check_paths(corpus_roots, write_root, managed)
    config = WorldConfig(world_root, world_id, corpus_roots)
    ordered = _order_by_operation_lock(corpus_roots)
    with ExitStack() as holds:
        for path in ordered:
            holds.callback(claim_chain(path, "write root").release)
        holds.enter_context(_world_lock(world_root))
        chain = holds.enter_context(_detached_world_read(config, writable=True))
        for path in ordered:
            holds.enter_context(_operation_lock_for(path))
        for path in ordered:
            # Release the engine lock before recovery takes it again.
            with _existing_guard(path, "corpus", True):
                pass
        yield Offline(config, managed, write_root, available, write_profile, _log_seam(), chain.tip)


def prepare_base_repin(
    *,
    world_id: str,
    world_root: Path,
    corpus_roots: tuple[Path, ...],
    write_root: Path,
    available: tuple[DomainContract, ...],
    write_profile: ProfileSpec,
    authority: Authority,
) -> bytes:
    """Qualify the whole offline world without recovery or managed writes."""
    authority.require("lifecycle")
    with _repin_holds(world_id, world_root, corpus_roots, write_root, available, write_profile) as offline:
        return offline.prepare(authority.actor)


def apply_base_repin(
    *,
    world_id: str,
    world_root: Path,
    corpus_roots: tuple[Path, ...],
    write_root: Path,
    available: tuple[DomainContract, ...],
    write_profile: ProfileSpec,
    authority: Authority,
    request: bytes,
    sha256: str,
) -> bytes:
    """Settle the covered corpora and finish only the saved transition."""
    authority.require("lifecycle")
    rows = parse_request(request, sha256, authority.actor, world_id)
    with _repin_holds(world_id, world_root, corpus_roots, write_root, available, write_profile) as offline:
        bound = offline.bind(authority.actor, request, rows, CONSUMER_TAG, write_intent_digest)
        factory = durable_executor_factory()
        if not callable(getattr(factory, "recover", None)):
            raise RepinRefused("registered recovery unavailable")
        for path in corpus_roots:
            mark_root_unresolved(path)
            factory.recover(path)
        items = offline.settled(bound, authority.actor, request)
        offline.recheck(items, bound)
        for item in items:
            if item.registration is not None:
                continue
            path = item.holder.root
            offline.recheck([item], bound)
            mark_root_unresolved(path)
            factory(path).execute([replacement(item.pair)])
        return offline.receipt(bound, authority.actor, request, sha256)


def open_world_detached(config: WorldConfig) -> World:
    """Open a read-only world without settling transactions.

    Recheck the identity and chain under the existing engine lock on every
    registry or epoch read. A registration precedes application of its effects
    and its settlement follows them. Holding the lock from that check until
    the files have been read excludes a publication in between.
    """

    @contextmanager
    def guard() -> Iterator[None]:
        with _detached_world_read(config):
            try:
                yield
            except (CorpusStateMalformed, EpochMalformed, ManifestMalformed, RegistryMalformed, OSError) as error:
                raise WorldReadUnavailable(str(error)) from error

    def head(path: Path) -> tuple[str, str]:
        if path != config.world_root:
            raise WorldReadUnavailable(f"{path}: a detached world cannot open a build input")
        with _detached_world_read(config) as chain:
            return chain.genesis.digest, chain.tip

    with guard():
        return World(
            config,
            _world_executor_factory(),
            chain_head=head,
            corpus_executor_factory=durable_executor_factory(),
            authority=READ_ONLY,
            read_guard=guard,
        )


def open_world_read(config: WorldConfig) -> World:
    """Open one configured world root for reading alone.

    The read door for consumers that hold no permit at all — the `science`
    layer's read context, which may
    not construct one. It is `open_world` under `permit.READ_ONLY`, stated here
    rather than defaulted: the three identity claims are checked the same way
    and the same worlds are refused, and every act on the returned `World`
    refuses on its family before any effect, so the one thing this door cannot
    do is write.
    """
    return open_world(config, authority=READ_ONLY)


@contextmanager
def open_series_store(store_root: Path, *, store_id: str) -> Iterator[SeriesStoreRead]:
    """Pin only the caller-authorized store, retaining no write capability."""
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC

    def open_directory(path: Path) -> int:
        absolute = path.absolute()
        fd = os.open(absolute.anchor, flags)
        try:
            for part in absolute.parts[1:]:
                next_fd = os.open(part, flags, dir_fd=fd)
                os.close(fd)
                fd = next_fd
            return fd
        except BaseException:
            os.close(fd)
            raise

    root_fd = -1
    active = False
    try:
        root_fd = open_directory(store_root)
        pinned = os.fstat(root_fd)
        if parse_store_genesis(_store_genesis(store_root))[0] != store_id:
            raise SeriesRefused("invalid-series", "authorized store identity does not match its genesis")
        active = True

        def read(path: str, limit: int) -> bytes:
            if not active:
                raise SeriesRefused("evidence-unavailable", "series store reader context is closed")
            try:
                require_store_relative_path(path)
                if type(limit) is not int or limit < 0:
                    raise SeriesRefused("invalid-series", "invalid bounded-read length")
                check_fd = open_directory(store_root)
                try:
                    current = os.fstat(check_fd)
                    if (current.st_dev, current.st_ino) != (pinned.st_dev, pinned.st_ino):
                        raise SeriesRefused("evidence-unavailable", "series store root was replaced")
                finally:
                    os.close(check_fd)
                parent = os.dup(root_fd)
                try:
                    parts = path.split("/")
                    for part in parts[:-1]:
                        child = os.open(part, flags, dir_fd=parent)
                        os.close(parent)
                        parent = child
                    fd = os.open(parts[-1], os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=parent)
                finally:
                    os.close(parent)
                with os.fdopen(fd, "rb") as stream:
                    state = os.fstat(stream.fileno())
                    if not stat_module.S_ISREG(state.st_mode):
                        raise SeriesRefused("evidence-unavailable", "series source is not a regular file")
                    if state.st_size > limit:
                        raise SeriesRefused("invalid-series", "series file exceeds bounded-read length")
                    view = _store_read_path(store_root, path)
                    if not isinstance(view, PathObservedView) or not isinstance(view.state, FileStateView):
                        raise SeriesRefused("evidence-unavailable", "store read serviceability is not established")
                    data = stream.read(limit + 1)
                    if len(data) > limit:
                        raise SeriesRefused("invalid-series", "series file grew beyond bounded-read length")
                    if (
                        len(data) != view.state.byte_len
                        or "sha256:" + sha256(data).hexdigest() != view.state.content_hash
                    ):
                        raise SeriesRefused("invalid-series", "series buffer changed during the registered read")
                    return data
            except SeriesRefused:
                raise
            except (
                OSError,
                PreconditionRefused,
                PendingUnresolved,
                ChainStateInvalid,
                MetadataStoreInvalid,
                TransactionHalted,
            ) as exc:
                raise SeriesRefused("evidence-unavailable", "authorized store cannot provide series bytes") from exc

        yield read
    except SeriesRefused:
        raise
    except (
        OSError,
        LogEvidenceRefused,
        PreconditionRefused,
        PendingUnresolved,
        ChainStateInvalid,
        MetadataStoreInvalid,
        TransactionHalted,
    ) as exc:
        raise SeriesRefused("evidence-unavailable", "authorized series store is unavailable") from exc
    finally:
        active = False
        if root_fd >= 0:
            os.close(root_fd)
