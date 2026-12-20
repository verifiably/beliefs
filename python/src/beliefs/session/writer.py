"""The attended writer session and its invocation-bound scoped writer."""

from __future__ import annotations

import hashlib
import math
import threading
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, TypeAlias, final

from nodes.core.node import Node

from beliefs._chain_claim import ChainClaim
from beliefs.coordination import CoordinationAddress, CoordinationRefused
from beliefs.corpus import CoordinationResolver, CorpusWriter, Finding, OperationCommit, _operation_lock_for
from beliefs.errors import (
    CoordinationUnavailable,
    LogEvidenceRefused,
    OriginCopyInvalid,
    PermitExceeded,
    PermitFact,
    ProjectNotResolvable,
    PublicationReadingRefused,
    RunSessionRefused,
    ScienceError,
    SealTimeout,
    SealTipsUnavailable,
    SessionClosed,
    SessionLedgerFailed,
    SessionProtocolError,
    SessionSealed,
    SharingEvidenceDisagrees,
    StatusTargetUnknown,
    StatusTerminal,
)
from beliefs.holdings.seam import StoreActSeam
from beliefs.permit import Authority, RequiredCapabilities, WritePermit, permit_covers, scoped_authority
from beliefs.profile import ProfileSpec
from beliefs.root import evaluate_copy, log_seam, moment_seam, open_world
from beliefs.runrecord import OperationPort
from beliefs.sealed import sealed
from beliefs.session.job_stop import GovernedJob, JobStop
from beliefs.session.ledger import (
    TRANSITIONS,
    ActLine,
    ArtifactEvidence,
    ArtifactLine,
    ConfirmationLine,
    LedgerWriter,
    SelectLine,
    SharingEvent,
    SharingEvidence,
    SharingLine,
    require_hex,
    require_invocation_id,
    require_remote_location,
    require_utf8,
    utc_now,
    validated_outcome,
)
from beliefs.session.staging import RunStaging
from beliefs.world import ReplicaOf, WorldConfig
from beliefs.world.logmodel import AbsentView, WellFormedView

if TYPE_CHECKING:
    from beliefs.audit_operation import AuditOutcome
    from beliefs.corpus import ReadView
    from beliefs.evidence import DerivationEvidence
    from beliefs.holdings.acquire import AcquisitionOutcome, AcquisitionRequest
    from beliefs.holdings.boundary import ActContext
    from beliefs.holdings.recheck import RecheckOutcome
    from beliefs.holdings.records import HoldingsObservation, StoreLocator, StoreTreeLocator
    from beliefs.holdings.seal import SealOutcome, SealRequest
    from beliefs.holdings.transport import UrlSeam
    from beliefs.intents.publish import Destination
    from beliefs.publish import PublishOutcome
    from beliefs.transport import Transport
    from beliefs.world.anchors import CorpusSubject
    from beliefs.world.registry import StatusRecord, World
    from beliefs.world.verify import ObserverSet
    from beliefs.world.view import WorldReadView

__all__ = [
    "ChainTip",
    "Claim",
    "ClaimDone",
    "ClaimFresh",
    "ClaimMismatch",
    "ClaimOpen",
    "KernelRefusalValue",
    "ScopedWriter",
    "SealedTips",
    "WriterSession",
]


@sealed
@final
@dataclass(frozen=True)
class ClaimFresh:
    pass


@sealed
@final
@dataclass(frozen=True)
class ClaimDone:
    outcome: Mapping[str, object]


@sealed
@final
@dataclass(frozen=True)
class ClaimOpen:
    pass


@sealed
@final
@dataclass(frozen=True)
class ClaimMismatch:
    pass


Claim: TypeAlias = ClaimFresh | ClaimDone | ClaimOpen | ClaimMismatch


@final
@dataclass(frozen=True)
class ChainTip:
    """A written chain's identity and the tip a seal read it at: `chain_id` is
    the corpus id or the store id, `genesis` and `tip` entry digests."""

    chain_id: str
    genesis: str
    tip: str


@final
@dataclass(frozen=True)
class SealedTips:
    """The tips of the chains a sealed run session wrote: its write root's and,
    when it binds one, its store root's."""

    corpus: ChainTip
    store: ChainTip | None


class KernelRefusalValue(Exception):
    """A value-style kernel refusal carried as an exception so the dispatcher has
    one normalization path. Unraised by the nine methods here."""

    def __init__(self, value: object) -> None:
        super().__init__(str(getattr(value, "reason", repr(value))))
        self.value = value


@dataclass
class _Invocation:
    command: str
    input_digest: str
    acts: list[ActLine]
    outcome: Mapping[str, object] | None
    selection: SelectLine | None = None
    sharing_events: list[SharingEvent] = field(default_factory=list)


def require_project_address(address: object) -> CoordinationAddress:
    """An unpinned project address: the only thing a caller may ask to select. The kernel pins it; a caller never
    supplies a revision."""
    if type(address) is not CoordinationAddress or address.local is not None or address.revision is not None:
        raise ValueError(f"a selection names an unpinned project address, not {address!r}")
    return address


def resolve_project(resolver: CoordinationResolver | None, address: CoordinationAddress) -> CoordinationAddress:
    """`address` resolved through `resolver` to its one standing `project` tip, and
    pinned to that revision."""
    if resolver is None:
        raise CoordinationUnavailable(f"{address}: no coordination resolver is mounted to resolve a project")
    kinds = sorted({revision.node.kind for revision in resolver.tips(address)})
    if kinds and kinds != ["project"]:
        tips = tuple(revision.node.uid for revision in resolver.tips(address))
        raise ProjectNotResolvable(f"{address}: resolves to a {', '.join(kinds)}, not a project", tips=tips)
    resolved = resolver.resolve(address)
    if resolved is None:
        raise ProjectNotResolvable(f"{address}: the selected project does not resolve")
    if isinstance(resolved, CoordinationRefused):
        raise ProjectNotResolvable(f"{address}: the selected project is divergent", tips=resolved.tips)
    if resolved.kind != "project":
        raise ProjectNotResolvable(f"{address}: resolves to a {resolved.kind}, not a project")
    return address.pinned(resolved.uid)


def _bind_sharing_evidence(
    root: Path, evidence: SharingEvidence, observers: ObserverSet, *, subject: CorpusSubject | None
) -> None:
    """Bind a sharing door's evidence to the root it acts on, before any effect: refuse `SharingEvidenceDisagrees`
    on the
    first field the subject, the root or the observers disagree with, in the
    order `corpus`, `artifact`, `marker`, `world`, `view`. An observer set
    holding zero or more than one `ArtifactCarrier` for the evidence's corpus
    refuses on `artifact`. A record the root's
    reader cannot parse refuses `PublicationReadingRefused("capture-damaged")`,
    the publication readers' own mapping. The layout check is
    `admit_publication`'s own, so a root that is no publication refuses
    `PublicationArrivalRefused` here, before either act. `source` and
    `location` are the caller's attestations and are not bound."""
    from beliefs.corpus import ReadView
    from beliefs.publication import MARKER_KIND
    from beliefs.publication_arrival import CAPTURE_DAMAGE, require_publication_layout
    from beliefs.stored import COORDINATION_FACET
    from beliefs.world import load_manifest
    from beliefs.world.anchors import CorpusSubject
    from beliefs.world.verify import ArtifactCarrier

    if subject is not None and subject.corpus_id != evidence.corpus:
        raise SharingEvidenceDisagrees("corpus", evidence.corpus, subject.corpus_id)
    manifest_id = load_manifest(root).corpus_id
    if manifest_id != evidence.corpus:
        raise SharingEvidenceDisagrees("corpus", evidence.corpus, manifest_id)
    publication = CorpusSubject(evidence.corpus)
    matched = tuple(
        hashlib.sha256(carrier.data).hexdigest()
        for carrier in observers.carriers
        if type(carrier) is ArtifactCarrier and carrier.artifact.subject == publication
    )
    if len(matched) != 1 or matched[0] != evidence.artifact:
        raise SharingEvidenceDisagrees("artifact", evidence.artifact, ",".join(matched) or "none")
    try:
        records = tuple(ReadView.opened_at(root).iter_stored())
    except CAPTURE_DAMAGE as caught:
        raise PublicationReadingRefused("capture-damaged", evidence.corpus) from caught
    require_publication_layout(records)
    (marker,) = (node for node in records if node.kind == MARKER_KIND)
    if marker.uid != evidence.marker:
        raise SharingEvidenceDisagrees("marker", evidence.marker, marker.uid)
    published_from = marker.facets[COORDINATION_FACET]["published_from"]
    if published_from["world_id"] != evidence.world:
        raise SharingEvidenceDisagrees("world", evidence.world, published_from["world_id"])
    if CoordinationAddress.parse(published_from["view"]) != CoordinationAddress.parse(evidence.view):
        raise SharingEvidenceDisagrees("view", evidence.view, published_from["view"])


def _sealed_tip(chain_id: str, root: Path) -> ChainTip:
    """`root`'s tip from a detached read, or `SealTipsUnavailable`. A pending
    pair is a staged registration recovery would settle after the tip, where it
    would read as a post-seal entry, so it refuses rather than widening the
    tips. A read the engine refused to produce (`LogEvidenceRefused`) names no
    tip either: `chain-unreadable`."""
    try:
        view = log_seam().inspect_detached(root)
    except LogEvidenceRefused as caught:
        raise SealTipsUnavailable(root, "chain-unreadable") from caught
    if type(view) is not WellFormedView:
        raise SealTipsUnavailable(root, "chain-absent" if type(view) is AbsentView else "chain-malformed")
    if view.pending:
        raise SealTipsUnavailable(root, "pending")
    return ChainTip(chain_id, view.genesis.digest, view.tip)


def _require_seal_timeout(timeout: object) -> None:
    """A seal's lock timeout: a finite number of seconds from zero to
    `threading.TIMEOUT_MAX`. A negative one would wait without limit."""
    if isinstance(timeout, bool) or not isinstance(timeout, (int, float)):
        raise TypeError(f"the seal timeout must be an int or a float, not {type(timeout).__name__}")
    if not (math.isfinite(timeout) and 0 <= timeout <= threading.TIMEOUT_MAX):
        raise ValueError(f"the seal timeout must be finite, from 0 to {threading.TIMEOUT_MAX} s, not {timeout}")


class WriterSession:
    """The trusted server-side object. Holds the ceiling, the
    ledger and the index; constructs no writer of its own."""

    def __init__(
        self,
        *,
        session_id: str,
        world_id: str,
        corpus_root: Path,
        corpus_id: str,
        operations_root: Path,
        ledger: LedgerWriter,
        writer_factory: Callable[[Authority], CorpusWriter],
        findings: tuple[Finding, ...] = (),
        ceiling: WritePermit | None = None,
        profile: ProfileSpec | None = None,
        store_root: Path | None = None,
        store_id: str | None = None,
        holdings_seam: StoreActSeam | None = None,
        coordination_resolver: CoordinationResolver | None = None,
        project: CoordinationAddress | None = None,
        world_config: WorldConfig | None = None,
        claims: tuple[ChainClaim, ...] = (),
        run: bool = False,
        staging: RunStaging | None = None,
    ) -> None:
        if type(run) is not bool:
            raise TypeError("run must be an exact bool")
        self._run = run
        if staging is not None and type(staging) is not RunStaging:
            raise TypeError("staging must be a RunStaging")
        if (staging is not None) != run:
            raise TypeError("a run session owns its kernel staging, and only a run session has one")
        self._staging = staging
        if type(claims) is not tuple or any(type(claim) is not ChainClaim for claim in claims):
            raise TypeError("claims is a tuple of ChainClaim")
        self._claims = claims
        self.session_id = require_hex(session_id, 32, "session id")
        self.actor = f"session:{self.session_id}"  # derived, never supplied
        self.world_id = require_hex(world_id, 32, "world id")
        if world_config is not None:
            if type(world_config) is not WorldConfig:
                raise TypeError("world_config must be an exact WorldConfig")
            if world_config.world_id != self.world_id:
                raise ValueError(f"world_config names world {world_config.world_id}, not {self.world_id}")
        self.world_config = world_config
        self.corpus_root = Path(corpus_root)
        self.corpus_id = require_hex(corpus_id, 32, "corpus id")
        self.operations_root = Path(operations_root)
        self.findings = findings
        self._ledger = ledger
        self._writer_factory = writer_factory
        self._ceiling = WritePermit.full() if ceiling is None else ceiling
        if (store_root is None) != (store_id is None):
            raise TypeError("a session binds a store root and its id together, or neither")
        self.profile = profile
        self.store_root = None if store_root is None else Path(store_root)
        self.store_id = store_id
        self._holdings_seam = holdings_seam
        if project is not None and (
            type(project) is not CoordinationAddress or project.local is not None or project.revision is None
        ):
            raise ValueError(f"an initial selection is a project address pinned to its revision, not {project!r}")
        self._coordination_resolver = coordination_resolver
        # Re-entrant: a scoped act holds this lock for its whole duration and the
        # helpers it calls take it again. `claim_invocation` and
        # `close_invocation` are unchanged by that — they still take it once.
        self._lock = threading.RLock()
        # The depth of `_hold`s on the lock, changed only while it is held, so a
        # hold that sees zero is its holder's outermost.
        self._hold_depth = 0
        self._terminal_writing = False
        # Set by `seal()` without the lock; read by `_hold`, `claim_invocation`
        # and `select_project` under it.
        self._sealed = False
        self._cutoff_lock = threading.Lock()
        self._closing_cause: str | None = None
        self._job: GovernedJob | None = None
        self._stop: JobStop | None = None
        self._index: dict[str, _Invocation] = {}
        self._current: str | None = None
        self._closed = False
        summary = self._ceiling.summary()
        self._ledger.append(
            {
                "line": "session-open",
                "session": self.session_id,
                "actor": self.actor,
                "world": self.world_id,
                "permit": {
                    "kinds": list(summary.kinds),
                    "act_families": list(summary.act_families),
                    "ungoverned": self._ceiling.ungoverned,
                },
                "at": utc_now(),
                "project": None if project is None else str(project),
            }
        )

    @property
    def run(self) -> bool:
        return self._run

    # --- liveness -------------------------------------------------------------
    def _require_live(self) -> None:
        if self._ledger.failed:
            raise SessionLedgerFailed("the session ledger failed; this session is terminal")
        if self._closed:
            raise SessionClosed("the session is closed")

    @contextmanager
    def _hold(self, invocation: str) -> Iterator[None]:
        """The session lock for an act or a phase bound to `invocation`.

        The outermost hold refuses `SessionSealed` when the session was sealed
        before it took the lock; a hold nested inside one begun before the seal
        passes, so a hold the seal waits for drains whole. Every hold checks
        liveness and currency as `_require_current` does."""
        with self._lock:
            sealed_at_entry = self._hold_depth == 0 and self._sealed
            self._hold_depth += 1
            try:
                self._require_live()
                if sealed_at_entry:
                    raise SessionSealed(f"the session is sealed; {invocation} cannot begin an act or a phase")
                self._require_current(invocation)
                yield
            finally:
                self._hold_depth -= 1

    @property
    def current_invocation(self) -> str | None:
        return self._current

    # --- the scoped writer -----------------------------------------------------
    def scoped(self, required: RequiredCapabilities, invocation_id: str) -> ScopedWriter:
        if type(required) is not RequiredCapabilities:
            raise TypeError("scoped judges a RequiredCapabilities")
        invocation = require_invocation_id(invocation_id)
        with self._lock:
            self._require_live()
        if not permit_covers(self._ceiling, required):
            summary = self._ceiling.summary()
            missing_family = sorted(required.permit.act_families - self._ceiling.act_families)
            if missing_family:
                raise PermitExceeded(PermitFact("family", missing_family[0]), summary)
            missing_kind = sorted(required.permit.kinds - self._ceiling.kinds)
            raise PermitExceeded(PermitFact("kind", missing_kind[0]), summary)
        authority = scoped_authority(required, self.actor)
        return ScopedWriter(self, self._writer_factory(authority), invocation, authority)

    # --- claims ------------------------------------------------------------------
    def claim_invocation(self, invocation_id: str, command: str, input_digest: str) -> Claim:
        invocation = require_invocation_id(invocation_id)
        if type(command) is not str or not command:
            raise ValueError("command must be a non-empty string")
        digest = require_hex(input_digest, 64, "input digest")
        with self._lock:
            self._require_live()
            if self._sealed:
                raise SessionSealed(f"the session is sealed; {invocation} cannot be claimed")
            entry = self._index.get(invocation)
            if entry is None:
                self._ledger.append(
                    {
                        "line": "invocation-open",
                        "invocation": invocation,
                        "command": command,
                        "input_digest": digest,
                        "at": utc_now(),
                    }
                )
                self._index[invocation] = _Invocation(command, digest, [], None)
                self._current = invocation
                return ClaimFresh()
            if entry.command != command or entry.input_digest != digest:
                return ClaimMismatch()
            if entry.outcome is None:
                return ClaimOpen()
            return ClaimDone(deepcopy(entry.outcome))  # the index is never handed out

    def close_invocation(self, invocation_id: str, outcome: Mapping[str, object]) -> None:
        invocation = require_invocation_id(invocation_id)
        validated = validated_outcome(outcome)
        with self._lock:
            self._require_live()
            if invocation != self._current:
                raise SessionProtocolError(f"{invocation} is not the current invocation ({self._current})")
            self._ledger.append({"line": "invocation-close", "invocation": invocation, "outcome": validated})
            self._index[invocation].outcome = validated
            self._current = None
            self._job = None
            if self._staging is not None:
                self._staging.release(invocation)

    def invocation_acts(self, invocation_id: str) -> tuple[ActLine, ...]:
        invocation = require_invocation_id(invocation_id)
        with self._lock:
            self._require_live()
            entry = self._index.get(invocation)
            return () if entry is None else tuple(entry.acts)

    # --- selection -----------------------------------------------
    def select_project(self, invocation_id: str, address: CoordinationAddress | None) -> CoordinationAddress | None:
        """Ledger the current invocation's one selection change and return it
        pinned, or None for a clear. The index learns it only after the append
        returns; a failed append is terminal and leaves the index unchanged."""
        invocation = require_invocation_id(invocation_id)
        if address is not None:
            require_project_address(address)
        with self._lock:
            self._require_live()
            if self._sealed:
                raise SessionSealed(f"the session is sealed; {invocation} cannot select a project")
            if invocation != self._current:
                raise SessionProtocolError(f"{invocation} cannot select; the current invocation is {self._current}")
            entry = self._index[invocation]
            if entry.selection is not None:
                raise SessionProtocolError(f"{invocation} already recorded its selection")
            pinned = None if address is None else resolve_project(self._coordination_resolver, address)
            self._ledger.append(
                {"line": "select", "invocation": invocation, "project": None if pinned is None else str(pinned)}
            )
            entry.selection = SelectLine(invocation, pinned)
            return pinned

    def invocation_selection(self, invocation_id: str) -> SelectLine | None:
        invocation = require_invocation_id(invocation_id)
        with self._lock:
            self._require_live()
            found = self._index.get(invocation)
            return None if found is None else found.selection

    # --- sharing ---------------------------------------------------
    def _record_sharing(
        self, invocation: str, evidence: SharingEvidence, *, transition: str, verdict: str
    ) -> SharingLine:
        """Ledger one sharing step for the current invocation. The index learns
        it only after the append returns; a failed append is terminal and leaves
        the index unchanged."""
        with self._hold(invocation):
            if type(evidence) is not SharingEvidence:
                raise TypeError("record_sharing takes a SharingEvidence")
            if transition not in TRANSITIONS:
                raise ValueError(f"transition must be one of {list(TRANSITIONS)}: {transition!r}")
            if type(verdict) is not str or not verdict:
                raise ValueError("verdict must be a non-empty string")
            require_utf8(verdict, "verdict")
            line = SharingLine(
                invocation,
                evidence.corpus,
                evidence.marker,
                evidence.artifact,
                evidence.world,
                evidence.view,
                evidence.source,
                evidence.location,
                verdict,
                transition,
                utc_now(),
            )
            self._append_sharing_event(line)
            return line

    def _append_sharing_event(self, event: SharingEvent) -> None:
        """Append under the current invocation's hold, then update its index."""
        if isinstance(event, SharingLine):
            wire = {"line": "sharing", **asdict(event)}
        else:
            kind = "artifact" if isinstance(event, ArtifactLine) else "confirmation"
            wire = {"line": kind, "version": 1, **asdict(event)}
        self._ledger.append(wire)
        self._index[event.invocation].sharing_events.append(event)

    def invocation_sharing(self, invocation_id: str) -> tuple[SharingLine, ...]:
        return tuple(event for event in self.invocation_sharing_events(invocation_id) if isinstance(event, SharingLine))

    def invocation_sharing_events(self, invocation_id: str) -> tuple[SharingEvent, ...]:
        invocation = require_invocation_id(invocation_id)
        with self._lock:
            self._require_live()
            entry = self._index.get(invocation)
            return () if entry is None else tuple(entry.sharing_events)

    def _require_current(self, invocation: str) -> None:
        with self._lock:
            self._require_live()
            if self._current != invocation:
                raise SessionProtocolError(
                    f"writer bound to {invocation} cannot act; current invocation is {self._current}"
                )

    def _record_committed(
        self, invocation: str, *, intent: str, entry: str, records: tuple[tuple[str, str], ...]
    ) -> None:
        """Ledger one committed write by its digests and record pairs. Reached
        only from `ScopedWriter._act` and the session routes, each of which
        already holds this lock and checked currency under it, so the
        re-check below is an invariant, not a refusal: an operation whose
        registration is durable can no longer be refused, and only a crash, a
        ledger I/O failure, or a post-commit readback failure in
        `execute_fulfilling` or `execute_fulfilling_guarded` may leave it
        unledgered."""
        with self._lock:
            self._require_live()
            if self._current != invocation:
                raise ScienceError(
                    f"the current invocation moved from {invocation} to {self._current} while an act "
                    "held the session lock"
                )
            self._ledger.append(
                {
                    "line": "act",
                    "invocation": invocation,
                    "corpus": self.corpus_id,
                    "entry": entry,
                    "intent": intent,
                    "records": [list(pair) for pair in records],
                }
            )
            self._index[invocation].acts.append(ActLine(invocation, self.corpus_id, entry, intent, records))

    def _record_store_act(self, invocation: str, *, entry: str, intent: str) -> None:
        """Ledger one committed store registration: its `corpus` is the store
        chain's id, its `intent` the holdings act's corpus-chain intent, and it
        names no records. Reached only from `ledgered_seam`'s store wrappers,
        which hold this lock and the store root's operation lock and checked
        currency under them; the re-check is an invariant, as in
        `_record_committed`."""
        with self._lock:
            self._require_live()
            if self.store_id is None:
                raise ScienceError("a store act was recorded on a session that binds no store")
            if self._current != invocation:
                raise ScienceError(
                    f"the current invocation moved from {invocation} to {self._current} while a store act "
                    "held the session lock"
                )
            self._ledger.append(
                {
                    "line": "act",
                    "invocation": invocation,
                    "corpus": self.store_id,
                    "entry": entry,
                    "intent": intent,
                    "records": [],
                }
            )
            self._index[invocation].acts.append(ActLine(invocation, self.store_id, entry, intent, ()))

    def _record_act(self, invocation: str, commit: OperationCommit) -> None:
        records = () if commit.record is None else ((commit.record.uid, commit.record.id),)
        self._record_committed(invocation, intent=commit.intent_digest, entry=commit.entry_digest, records=records)

    # --- the seal ------------------------------------------------------------------
    def govern_job(self, invocation: str, phase: str) -> None:
        """Bind the trusted scheduler's admitted job before it enters the run boundary."""
        if not self.run or phase not in ("original", "replay"):
            raise SessionProtocolError("expected a governed run job")
        with self._hold(invocation):
            expected = "run" if phase == "original" else "verify"
            if self._index[invocation].command != expected:
                raise SessionProtocolError("governed job phase differs from the claimed command")
            if self._job is not None:
                raise SessionProtocolError("another governed job is outstanding")
            self._job = GovernedJob(self._lock, invocation, phase, lambda: self._sealed)

    def begin_close(self, cause: str, timeout: float) -> JobStop:
        """Cut new acts and capture the first stop cause under the writer lock."""
        if not self.run or cause not in ("stop", "lease", "eof", "term"):
            raise SessionProtocolError("invalid run close")
        _require_seal_timeout(timeout)
        # A busy writer may reacquire its RLock before a waiting closer.
        # Latch admissions before the bounded wait; an entered outer hold drains.
        with self._cutoff_lock:
            if self._closing_cause is None:
                if self._sealed:
                    raise SessionSealed("the session was already sealed")
                self._closing_cause = cause
                self._sealed = True
            first_cause = self._closing_cause
        if not self._lock.acquire(timeout=timeout):
            raise SealTimeout("the current act did not drain before cutoff")
        try:
            self._require_live()
            if self._hold_depth or self._terminal_writing:
                raise SessionProtocolError("begin_close() inside an act")
            if self._stop is None:
                if self._job is not None:
                    self._job.cut = True
                self._stop = JobStop(first_cause, self._job)
            return self._stop
        finally:
            self._lock.release()

    def seal(self, timeout: float) -> SealedTips:
        """Seal a run session and return its written chains' tips.

        The flag is set without the lock, so every act or phase that has not
        yet begun its outermost hold is refused from here on; the lock is then
        taken with `timeout`, which waits for the holds already begun to drain.
        A timeout raises `SealTimeout` and leaves the flag set; a later call
        retries the wait. Holding the lock, each written chain (the write root,
        then the store root when the session binds one) is read detached: no
        lock, no recovery. A chain that is not well-formed, or that carries a
        registration nothing has settled, raises `SealTipsUnavailable`. The
        seal writes no ledger line, and the chain claims stay held until
        `close()`.

        `timeout` must be a finite number of seconds, at least zero and at most
        `threading.TIMEOUT_MAX`; anything else is refused before the flag is
        set. A seal from inside an act's own hold (a signal handler run on the
        acting thread) would re-enter the lock and name a tip the act then
        writes past, so it raises `SessionProtocolError`; the flag stays set,
        as after a timeout, and a seal from outside the hold returns the
        tips."""
        if not self.run:
            raise SessionProtocolError("only a run session can be sealed")
        _require_seal_timeout(timeout)
        self._sealed = True
        if not self._lock.acquire(timeout=timeout):
            raise SealTimeout(f"a hold begun before the seal did not drain within {timeout} s")
        try:
            if self._hold_depth or self._terminal_writing:  # under the lock, only the caller's own hold
                raise SessionProtocolError("seal() called from inside an act's hold")
            self._require_live()
            if self._job is not None:
                self._job.final = True
            corpus = _sealed_tip(self.corpus_id, self.corpus_root)
            store = None
            if self.store_root is not None and self.store_id is not None:
                store = _sealed_tip(self.store_id, self.store_root)
            return SealedTips(corpus, store)
        finally:
            self._lock.release()

    # --- close -----------------------------------------------------------------------
    def close(self) -> None:
        """Write `session-close`, then release the chain claims, then close a run
        session's staging descriptors. The claims are released however the close
        ends: a session whose ledger has failed can no longer write, so holding its
        chains protects nothing.

        A close from inside an act's own hold is refused with
        `SessionProtocolError` before anything is written or released: the act
        would then commit past a completed ledger. After a `SealTimeout`, close
        waits without limit for the hold the seal could not outwait."""
        with self._lock:
            if self._hold_depth or self._terminal_writing:  # under the lock, only the caller's own hold
                raise SessionProtocolError("close() called from inside an act's hold")
            try:
                if self._ledger.failed:
                    raise SessionLedgerFailed("the session ledger failed; this session is terminal")
                if self._closed:
                    return
                self._ledger.append({"line": "session-close", "at": utc_now()})
                self._closed = True
                self._ledger.close()
            finally:
                try:
                    for claim in reversed(self._claims):
                        claim.release()
                finally:
                    if self._staging is not None:
                        self._staging.close()


_NO_WORLD = "this session was opened with no world configuration; the admit and publish doors have no world"


def _require_door_arguments(root: Path, observers: ObserverSet, evidence: SharingEvidence) -> None:
    """A sharing door's argument types, refused before any check."""
    from beliefs.world.verify import ObserverSet

    if not isinstance(root, Path):
        raise TypeError("a sharing door acts on a root named by a Path")
    if type(observers) is not ObserverSet:
        raise TypeError("a sharing door takes an exact ObserverSet")
    if type(evidence) is not SharingEvidence:
        raise TypeError("a sharing door takes an exact SharingEvidence")


def _terminal_status(statuses: Sequence[StatusRecord], corpus_id: str) -> str | None:
    """A corpus's terminal status by any actor, or `None`: a world holds at
    most one."""
    return next((record.status for record in statuses if record.corpus_id == corpus_id), None)


class ScopedWriter:
    """The corpus, session, sharing and publication doors for one invocation."""

    __slots__ = ("_authority", "_invocation", "_session", "_writer")

    def __init__(self, session: WriterSession, writer: CorpusWriter, invocation_id: str, authority: Authority) -> None:
        self._session = session
        self._writer = writer
        self._invocation = invocation_id
        self._authority = authority

    @property
    def invocation_id(self) -> str:
        return self._invocation

    @property
    def actor(self) -> str:
        """The session actor — also the scoped authority's, so the observer a
        command passes and the actor a boundary stamps agree."""
        return self._session.actor

    @property
    def store_id(self) -> str:
        store_id = self._session.store_id
        if store_id is None:
            raise SessionProtocolError("this session was opened with no store root; the holdings route has no store")
        return store_id

    def record_sharing(self, evidence: SharingEvidence, *, transition: str, verdict: str) -> SharingLine:
        """Ledger one sharing step this invocation took: `bound` or `mounted`."""
        with self._session._hold(self._invocation):
            self._authority.require("lifecycle")
            self._authority.require("registry")
            if transition not in ("bound", "mounted"):
                raise ValueError(
                    "record_sharing admits bound and mounted; fetched and admitted come from their doors, "
                    "retired from ScopedWriter.retire"
                )
            return self._session._record_sharing(self._invocation, evidence, transition=transition, verdict=verdict)

    def record_artifact(self, evidence: ArtifactEvidence, *, transition: str) -> ArtifactLine:
        """Record evidence for side-artifact bytes already installed by the caller."""
        with self._session._hold(self._invocation):
            self._authority.require("registry")
            if type(evidence) is not ArtifactEvidence:
                raise TypeError("record_artifact takes an ArtifactEvidence")
            line = ArtifactLine(
                self._invocation,
                transition,
                evidence.kind,
                evidence.sha256,
                evidence.size,
                evidence.location,
                evidence.predecessor,
                evidence.prepared,
                utc_now(),
            )
            self._session._append_sharing_event(line)
            return line

    def confirm_origin(self, root: Path, observers: ObserverSet, *, evidence: SharingEvidence) -> ConfirmationLine:
        """Bind and verify a publication copy before recording its origin confirmation."""
        from beliefs.world.anchors import CorpusSubject

        _require_door_arguments(root, observers, evidence)
        with self._session._hold(self._invocation):
            self._authority.require("registry")
            require_remote_location(evidence.location)
            subject = CorpusSubject(evidence.corpus)
            _bind_sharing_evidence(root, evidence, observers, subject=subject)
            verdict = evaluate_copy(root, subject, observers)
            if verdict != "validated":
                raise OriginCopyInvalid(verdict)
            line = ConfirmationLine(
                self._invocation,
                evidence.corpus,
                evidence.marker,
                evidence.artifact,
                evidence.world,
                evidence.view,
                evidence.location,
                verdict,
                utc_now(),
            )
            self._session._append_sharing_event(line)
            return line

    def restore_root(
        self, root: Path, subject: CorpusSubject, observers: ObserverSet, *, evidence: SharingEvidence
    ) -> SharingLine:
        """Restore a fetched copy at `root` under this invocation and ledger
        `fetched` with the report's outcome as the verdict.
        The copy's lifecycle state, not the line, says whether it is serviceable.
        The parameter would naturally be named `copy`, a byte-mutation primitive's name,
        which the capability boundary's raw-write scan refuses in this module.

        The session lock is held from the currency check across the act and the
        line, as `_act` holds it, so no close or re-claim falls between a grant
        and its line; the act's own root lock nests inside it."""
        from beliefs.root import restore_root as restore
        from beliefs.world.anchors import CorpusSubject

        if type(subject) is not CorpusSubject:
            raise TypeError(
                "the restore door takes a CorpusSubject: its evidence binds a corpus id, a manifest and a marker"
            )
        _require_door_arguments(root, observers, evidence)
        with self._session._hold(self._invocation):
            self._authority.require("lifecycle")
            _bind_sharing_evidence(root, evidence, observers, subject=subject)
            report = restore(root, subject, observers, authority=self._authority)
            return self._session._record_sharing(
                self._invocation, evidence, transition="fetched", verdict=report.outcome
            )

    def admit_publication(self, root: Path, observers: ObserverSet, *, evidence: SharingEvidence) -> SharingLine:
        """Admit a publication's root into the session's world as a replica of
        itself, under this invocation's authority, and ledger `admitted` with the
        arrival report's outcome as the verdict. A refusal
        from the layout check or from verified arrival propagates and appends
        nothing. The world is opened per call from the session's configuration,
        so the admission record carries the session actor."""
        from beliefs.publication_arrival import admit_publication as admit

        _require_door_arguments(root, observers, evidence)
        with self._session._hold(self._invocation):
            self._authority.require("registry")
            config = self._world_config()
            _bind_sharing_evidence(root, evidence, observers, subject=None)
            _, report = admit(open_world(config, authority=self._authority), root, observers)
            return self._session._record_sharing(
                self._invocation, evidence, transition="admitted", verdict=report.outcome
            )

    def retire(self, root: Path, observers: ObserverSet, *, evidence: SharingEvidence) -> SharingLine:
        """Retire an adopted publication in the session's world under this
        invocation's authority and ledger `retired`.
        The evidence binds to `root` as `admit_publication` binds it, and only a
        corpus admitted as a replica of itself is the sharing class's to retire.

        The registry is read before the act, so the verdict says which
        happened: `retired` when this call wrote the status, `already-retired`
        when any actor's `retired` status was found, or appeared between the
        read and the act; no second status record is written. A successor
        session therefore recovers a retirement whose line a failed append lost.
        A `departed` corpus refuses `StatusTerminal`. The session lock is held
        from the currency check through the line, and the world lock nests
        inside it within `World.retire`."""
        _require_door_arguments(root, observers, evidence)
        with self._session._hold(self._invocation):
            self._authority.require("registry")
            config = self._world_config()
            _bind_sharing_evidence(root, evidence, observers, subject=None)
            world = open_world(config, authority=self._authority)
            corpus_id = evidence.corpus
            registry = world.registry()
            admitted = tuple(record for record in registry.admissions if record.corpus_id == corpus_id)
            if not admitted:
                raise StatusTargetUnknown(f"corpus_id {corpus_id!r} is not admitted")
            (admission,) = admitted
            if admission.provenance != ReplicaOf(corpus_id):
                raise StatusTargetUnknown(
                    f"corpus_id {corpus_id!r} was admitted as {admission.provenance!r}, not as a replica of itself; "
                    "the sharing doors retire only a publication they adopted"
                )
            status = _terminal_status(registry.statuses, corpus_id)
            if status == "departed":
                raise StatusTerminal(f"corpus_id {corpus_id!r} has departed; a departed corpus is not retired")
            if status == "retired":
                verdict = "already-retired"
            else:
                try:
                    world.retire(corpus_id)
                except StatusTerminal:
                    if _terminal_status(world.registry().statuses, corpus_id) != "retired":
                        raise
                    verdict = "already-retired"
                else:
                    verdict = "retired"
            return self._session._record_sharing(self._invocation, evidence, transition="retired", verdict=verdict)

    def publish(
        self,
        *,
        view: CoordinationAddress,
        destination: Destination,
        operations_root: Path,
        staging_profile: ProfileSpec,
        transport: Transport | None = None,
        own_corpora: frozenset[str] = frozenset(),
    ) -> PublishOutcome:
        """Run the publish act under this invocation: the scoped writer, the session's coordination
        resolver, a world opened under the scoped authority, this invocation's
        ledgered port, the ledger's UTC clock and the production moment seam.
        The binding and its report, or the refusal report, reach the ledger as
        `act` lines through the port. Step 0's intent is appended under
        `_closing_hold`; no lock of this facade is held across the
        act's other steps, which a remote publish spends uploading."""
        from beliefs.publish import publish as run_publish

        resolver, port, world = self._publishing()
        return run_publish(
            self._writer,
            resolver,
            world,
            view=view,
            destination=destination,
            operations_root=operations_root,
            staging_profile=staging_profile,
            clock=utc_now,
            seam=moment_seam(),
            port=port,
            transport=transport,
            hold=self._closing_hold,
            own_corpora=own_corpora,
        )

    def resume_publish(
        self,
        *,
        event_token: str,
        operations_root: Path,
        staging_profile: ProfileSpec,
        transport: Transport | None = None,
    ) -> PublishOutcome:
        """Resume a publish attempt under this invocation without opening the
        session's world root, since `beliefs.publish.resume_publish` operates
        from the frozen request and takes no `World`. The act still requires
        the intent's actor, which is this session's."""
        from beliefs.publish import resume_publish as run_resume

        resolver, port = self._publish_entry()
        return run_resume(
            self._writer,
            resolver,
            event_token=event_token,
            operations_root=operations_root,
            staging_profile=staging_profile,
            clock=utc_now,
            seam=moment_seam(),
            port=port,
            transport=transport,
        )

    def _publish_entry(self) -> tuple[CoordinationResolver, OperationPort]:
        """The publish doors' entry: under the session lock, liveness and
        currency, then the publication permit, then the resolver and the
        durable operation port. A stale, closed, under-permitted, resolver-less
        or portless writer therefore refuses before touching the world root,
        the operations root or a transport."""
        from beliefs.publish import require_publishes

        with self._session._hold(self._invocation):
            require_publishes(self._authority)
            resolver = self._session._coordination_resolver
            if resolver is None:
                raise CoordinationUnavailable(
                    "this session has no coordination resolver; the publish door resolves the view through it"
                )
            return resolver, self.operation_port()

    def _publishing(self) -> tuple[CoordinationResolver, OperationPort, World]:
        """`publish`'s entry: `_publish_entry` plus the world configuration and
        the world open under the same session lock, which resolves recovery on
        the world root. The lock is released on return, before the act runs."""
        with self._session._hold(self._invocation):
            resolver, port = self._publish_entry()
            config = self._world_config()
            return resolver, port, open_world(config, authority=self._authority)

    def _world_config(self) -> WorldConfig:
        config = self._session.world_config
        if config is None:
            raise SessionProtocolError(_NO_WORLD)
        return config

    def operation_port(self) -> OperationPort:
        """Return this invocation's durable, act-ledgered run route."""
        from beliefs.session.routes import LedgeredPort

        port = self._writer._operation_port
        if port is None:
            raise SessionProtocolError("this scoped writer has no durable operation port")
        return LedgeredPort(self._session, self._invocation, port)

    def holdings_context(self, *, instrument: str) -> ActContext:
        """Return this invocation's durable, act-ledgered holdings route."""
        from beliefs.holdings.boundary import ActContext
        from beliefs.session.routes import ledgered_seam

        session = self._session
        if session.store_root is None or session._holdings_seam is None or session.profile is None:
            raise SessionProtocolError("this session was opened with no store root; the holdings route has no store")
        return ActContext(
            observer_root=session.corpus_root,
            store_root=session.store_root,
            observer=session.actor,
            instrument=instrument,
            authority=self._authority,
            seam=ledgered_seam(session, self._invocation, session._holdings_seam),
            profile=session.profile,
        )

    def acquire(
        self,
        request: AcquisitionRequest,
        *,
        instrument: str,
        scratch: Path,
        seam: UrlSeam | None = None,
        standing: Mapping[str, tuple[HoldingsObservation, ...]] | None = None,
    ) -> AcquisitionOutcome:
        """This invocation's acquisition route: the
        holdings context supplies the ledgered store seam, `operation_port()` the
        ledgered operation port, and no lock of this facade is held across the
        request."""
        from beliefs.holdings.acquire import acquire as run_acquisition
        from beliefs.holdings.transport import url_seam

        ctx = self.holdings_context(instrument=instrument)
        return run_acquisition(
            ctx,
            self._writer,
            request,
            seam=url_seam() if seam is None else seam,
            scratch=scratch,
            standing=standing,
            port=self.operation_port(),
            hold=self._closing_hold,
        )

    def seal_acquisition(
        self,
        request: SealRequest,
        *,
        instrument: str,
        standing: Mapping[str, tuple[HoldingsObservation, ...]] | None = None,
        unsettled: frozenset[str] = frozenset(),
    ) -> SealOutcome:
        """This invocation's seal route, as the acquisition route: the holdings
        context supplies the ledgered store seam, `operation_port()` the ledgered
        operation port, and no lock of this facade is held across an act. The
        caller's `standing` and `unsettled` come from one holdings reduction
        (`seal_acquisition`'s precondition)."""
        from beliefs.holdings.seal import seal_acquisition as run_seal

        if self._session.run:
            raise RunSessionRefused("tree-write")
        ctx = self.holdings_context(instrument=instrument)
        return run_seal(
            ctx,
            self._writer,
            request,
            standing=standing,
            unsettled=unsettled,
            port=self.operation_port(),
            hold=self._closing_hold,
        )

    def audit(self, *, instrument: str, evidence: DerivationEvidence) -> AuditOutcome:
        """This invocation's audit route: the
        ledgered operation port, and this session's lock taken before the root
        lock across the whole operation — the evaluator reads the writer's own
        index and does no I/O outside the root."""
        from beliefs.audit_operation import audit as run_audit

        return run_audit(
            self._writer,
            observer=self._session.actor,
            instrument=instrument,
            evidence=evidence,
            port=self.operation_port(),
            hold=self._closing_hold,
        )

    def recheck(
        self,
        locations: tuple[StoreLocator | StoreTreeLocator, ...],
        *,
        instrument: str,
        standing: Mapping[str, tuple[HoldingsObservation, ...]] | None = None,
    ) -> RecheckOutcome:
        """This invocation's re-check route:
        the holdings context supplies the ledgered store seam, `operation_port()`
        the ledgered operation port, and no lock of this facade is held across
        an act."""
        from beliefs.holdings.recheck import recheck_locations

        ctx = self.holdings_context(instrument=instrument)
        return recheck_locations(
            ctx,
            self._writer,
            locations,
            standing=standing,
            port=self.operation_port(),
            hold=self._closing_hold,
        )

    @contextmanager
    def _closing_hold(self) -> Iterator[None]:
        """The acquisition's close under this session's lock, taken before the
        root lock exactly as `_act` takes it, currency re-checked on entry. The ledgered port's
        `execute_fulfilling` re-enters the same
        `RLock` inside."""
        with self._session._hold(self._invocation):
            yield

    def _act(self, perform: Callable[[], OperationCommit]) -> Node | None:
        """One act: currency, the commit and the `act` line as one atomic step.

        The session lock is taken first and held across `perform`, then the raw
        root lock (the one `_commit` nests in). That order — session, then
        root — is the only one taken anywhere: claims and closes take the
        session lock alone and nothing takes the root lock before the session
        lock, so the two never deadlock. Holding the session lock only for the
        currency check would leave a window in which another thread closes or
        re-claims between the durable commit and the ledger, producing a
        committed registration with no `act` line in a session that stays live.
        """
        with self._session._hold(self._invocation), _operation_lock_for(self._writer.root):
            commit = perform()
            self._session._record_act(self._invocation, commit)
            return commit.record

    def add(self, node: Node) -> Node:
        record = self._act(lambda: self._writer.operations.add(node))
        assert record is not None
        return record

    def retract(self, record: Node) -> Node:
        minted = self._act(lambda: self._writer.operations.retract(record))
        assert minted is not None
        return minted

    def attest_coreference(self, record: Node, *, view: ReadView | WorldReadView | None = None) -> Node:
        minted = self._act(lambda: self._writer.operations.attest_coreference(record, view=view))
        assert minted is not None
        return minted

    def correct_identifier(self, ref: str, identifiers: Mapping[str, object], *, grounds: str) -> Node:
        minted = self._act(lambda: self._writer.operations.correct_identifier(ref, identifiers, grounds=grounds))
        assert minted is not None
        return minted

    def supersede(self, successor: Node, *, of: str) -> Node:
        minted = self._act(lambda: self._writer.operations.supersede(successor, of=of))
        assert minted is not None
        return minted

    def revise(self, node: Node) -> Node:
        minted = self._act(lambda: self._writer.operations.revise(node))
        assert minted is not None
        return minted

    def delete(self, ref: str) -> None:
        self._act(lambda: self._writer.operations.delete(ref))

    def mint_coordination(
        self, kind: str, *, project: CoordinationAddress | None = None, content: Mapping[str, object]
    ) -> Node:
        minted = self._act(lambda: self._writer.operations.mint_coordination(kind, project=project, content=content))
        assert minted is not None
        return minted

    def revise_coordination(
        self, kind: str, address: CoordinationAddress, *, predecessors: Sequence[str], content: Mapping[str, object]
    ) -> Node:
        minted = self._act(
            lambda: self._writer.operations.revise_coordination(
                kind, address, predecessors=predecessors, content=content
            )
        )
        assert minted is not None
        return minted
