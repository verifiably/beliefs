"""The error hierarchy.

Every refusal in this package raises one of these. They are deliberately
fine-grained: several banked oracles turn on refusals staying *distinct* rather
than collapsing into one another (the five-way non-collapsing test is the
sharpest case), and a test that can only assert "something was raised" cannot
tell a good refusal from a bad one.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, TypeAlias

if TYPE_CHECKING:  # pragma: no cover - the report type is the verification module's
    from beliefs.corpus import Finding
    from beliefs.world.derive import ReceiptOutcome
    from beliefs.world.read import BoundStamp
    from beliefs.world.verify import LogReport


class ScienceError(Exception):
    """Base for every error this package raises."""


class StandingRefused(ScienceError):
    """Held evidence does not satisfy the explicitly declared standing route."""


class MeasurementError(ScienceError):
    """Base for measurement and restriction refusals."""


class MeasurementNotAdmitted(MeasurementError):
    """A pack does not admit a measurement's bearer and quantity-kind pair."""


class ProxyRequired(MeasurementError):
    """A binding's bearer change requires a proxy model."""


class MappingRequired(MeasurementError):
    """A proxy binding lacks a matching source, target or referent mapping."""


class DependencyNotHeld(MeasurementError):
    """A normative measurement dependency is not held."""


class ScopeDependencyIneligible(MeasurementError):
    """A selected scope-relation dependency cannot be used by this operation: a
    rule in the comparison's selected component is not held, is corrupt or of
    another kind, has another classes sort, or is ineligible in the operation's
    snapshot (scope containment design §7.3). ``record_ids`` names every failed
    selected record, never only the first."""

    def __init__(self, message: str, record_ids: tuple[str, ...]) -> None:
        super().__init__(message)
        self.record_ids = tuple(sorted(set(record_ids)))


class ScopeValidityIncompatible(MeasurementError):
    """A frozen target lacks a validity assumption its scope now requires under
    the current profile, as when the sole declared proof behind a waiver was
    retired (scope containment design §7.3). ``missing`` holds the required
    assumption instances, with their particulars. Decoding is unaffected."""

    def __init__(self, message: str, missing: tuple[object, ...]) -> None:
        super().__init__(message)
        self.missing = tuple(missing)


class AmbiguousCrosswalk(MeasurementError):
    """More than one held direct crosswalk joins a pair of scale authorities."""


class DependencyCycle(MeasurementError):
    """Normative measurement references contain a cycle."""


class AspectNotAdmitted(MeasurementError):
    """An observable's aspect sort is not admitted for its quantity kind."""


class UndeclaredQuantityKind(MeasurementError):
    """An observable names a quantity kind outside the compiled profile."""


class MalformedMeasure(MeasurementError):
    """An observable or measure has an invalid shape or coordinate typing."""


class ProcedureYieldMismatch(MeasurementError):
    """A procedure does not yield the measure's complete observable."""


class ScaleAuthorityMismatch(MeasurementError):
    """A measure's scale does not resolve to its procedure's scale authority."""


class MalformedRestriction(MeasurementError):
    """A restriction has an invalid shape or dimension typing."""


class ManifestMalformed(ScienceError):
    """A corpus manifest is not its exact closed shape."""


class ManifestAlreadyPresent(ScienceError):
    """Fresh manifest adoption found an existing manifest path."""


class ManifestMissing(ScienceError):
    """A corpus has no manifest file."""


class CorpusStateMalformed(ScienceError):
    """A corpus state value is malformed."""


class WorldIdMismatch(ScienceError):
    """A world identifier disagrees with its expected identity."""


class StoreIdMismatch(ScienceError):
    """A store act's supplied root carries a genesis naming another store.

    The store analog of `WorldIdMismatch`, raised by the anchor and export
    acts' subject binding: a store resolves through no registry, so the
    caller-supplied root is bound to the subject by its genesis alone, and a
    genesis naming a different `store_id` — or no store genesis at all — is
    refused before any head is accepted or any registry mutation planned.
    """


class WorldReadUnavailable(ScienceError):
    """A world read could not establish a settled observation without recovery."""


class WorldUninitialized(ScienceError):
    """A world operation needs initialization that has not occurred."""


class ProvenanceMismatch(ScienceError):
    """Recorded provenance does not match its expected source."""


class ForkParentUnknown(ScienceError):
    """A fork names no known parent corpus."""


class CorpusIdKnown(ScienceError):
    """A corpus identifier is already known where freshness is required."""


class StatusTargetUnknown(ScienceError):
    """A status operation names no known target."""


class StatusTerminal(ScienceError):
    """A status transition starts from a terminal status."""


class RegistryMalformed(ScienceError):
    """A world registry is malformed."""


class RuleCollision(ScienceError):
    """A content-addressed rule path exists with different bytes."""


class RuleNonconformant(ScienceError):
    """An implementation fails the normative fixtures at install."""


class RuleNotHeld(ScienceError):
    """An exact rule binding is absent at preflight or the pre-publication
    recheck. Every failed identity recomputation, every unreadable stored
    member and every fixture the stored implementation no longer satisfies
    reaches the caller as this one refusal: the pair is not held, and a
    partial hold is not a weaker kind of hold."""


class RuleBindingUnknown(ScienceError):
    """Explicit removal names no held exact pair. Removal is the inverse of the
    install act, not a sweep: it unholds the one
    ``(rule_identity, implementation_identity)`` it was handed, and a pair this
    store does not hold is a refusal rather than a no-op, because a silent
    success would tell its caller that evidence naming that pair had been
    severed here when nothing was."""


class EpochMalformed(ScienceError):
    """An epoch carrier fails its closed layout or packaging identity. It is a
    *carrier* failure: a receipt document that reaches the receipt validator
    and violates the receipt contract is validation outcome ``malformed``, not
    this."""


class EpochUnknown(ScienceError):
    """An explicitly named epoch does not exist. It is the honest answer to a
    name — nothing is retained under this packaging identity, and nothing about
    the bytes of any other epoch is implied. A world whose ``current`` pointer
    has never been written answers the same way: it has published no epoch, and
    inventing one to point at would be worse than saying so."""


class EventCorpusUnknown(ScienceError):
    """An event names a `corpus_id` this world has never admitted. Presence on a
    configured root is the corpus's own claim, not the world's, and a relation
    that ordered events of an unadmitted corpus would be answering about a
    chain the world never granted membership to."""


class EventCorpusUnresolvable(ScienceError):
    """An event's corpus is admitted but has no presently configured carrier
    root, or more than one. Both are the same failure — the relation cannot say
    which chain it would read — and neither is repairable by choosing. A root
    configured twice is one carrier; two distinct roots claiming one id are
    two. A terminal (retired or departed) corpus is not this refusal: its chain
    still carries its events."""


class EventUnknown(ScienceError):
    """An event's digest names no entry of its corpus's well-formed chain — a
    digest that was never there, or one a valid-prefix truncation removed.
    Raised only over a well-formed view: a malformed chain answers `unordered`
    before any digest is looked up, because it can place nothing."""


class EpochImportRefused(ScienceError):
    """An epoch carrier was not admitted into ``epochs/``."""

    def __init__(
        self,
        reason: Literal[
            "malformed-carrier",
            "foreign-world",
            "malformed-receipt",
            "refuted-receipt",
            "retracted-snapshot",
            "unreadable-standing",
        ],
        message: str,
        *,
        outcomes: tuple["ReceiptOutcome", ...] = (),
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.outcomes = outcomes


class EpochCurrent(ScienceError):
    """Whole-epoch garbage collection named the epoch ``epochs/current`` names.
    Deletion is explicit consumer policy, and the one epoch a world is pointing
    at is not something a consumer may unpublish as a side effect of tidying:
    the pointer would be left naming nothing, and every act that follows it
    would refuse. Moving `current` is publication's business, so the refusal
    names the state rather than offering to repoint it."""


class BuildContended(ScienceError):
    """An epoch build asked for a root's coherent capture and found the
    operation lock already held. The build refuses at once rather than queue:
    waiting behind a corpus operation is what would let a build park the
    writer queue behind itself."""


class AddressMapConflict(ScienceError):
    """The captured world violates world uid uniqueness; no epoch can be published.

    The finding distinguishes `uid-corruption` (one uid, different canonical
    addresses) from `duplicate-location` (one canonical address, several
    records). Only the latter offers `consolidate`. Its detail names the
    captured claims, never a preferred carrier.
    """

    def __init__(self, finding: "Finding") -> None:
        self.finding = finding
        super().__init__(f"{finding.code}: {finding.ref}: {finding.detail}; {finding.message}")


class BuildHold(ScienceError):
    """A corpus write met an epoch build's coherent capture — present when the
    write arrived, or begun and ended while the write waited in the writer
    queue. The write is refused rather than re-queued, so a capture is never
    something a writer can silently straddle."""


class CoverageUnknown(ScienceError):
    """A build declared a `corpus_id` the world has never admitted. Coverage is
    declared, never inferred: a build that fell back to the registry's live set
    would publish an epoch whose scope nobody chose, and a corpus whose only
    credential is a manifest on a configured root has claimed admission rather
    than been granted it."""


class CoverageNotLive(ScienceError):
    """A build declared an admitted `corpus_id` that has since been retired or
    departed. Coverage is a statement about what the epoch *reports on*, and a
    terminal corpus is one the world has said it no longer reports on."""


class CoverageUnresolvable(ScienceError):
    """A covered `corpus_id` has no presently configured carrier root, or more
    than one. Both are the same failure — the build cannot say which bytes it
    would capture — and neither is repairable by choosing: an epoch built from
    whichever root sorted first would carry a state identity whose provenance
    depended on configuration order."""


class CaptureDrift(ScienceError):
    """A covered corpus's state identity moved between the two computations
    inside one capture hold. The hold excludes every corpus writer, so the
    mover was a raw filesystem edit. The whole capture is discarded and nothing
    is published; the build does not retry, because a silent retry would turn
    an operator editing a corpus under a running build into a build that
    eventually succeeded without saying so."""


class AnchorSubjectUnknown(ScienceError):
    """An anchoring act named a `corpus_id` this world has not admitted.
    Anchoring records what a corpus's chain presently says, and a world that
    anchored an unadmitted id would be recording a claim about a corpus it has
    never granted membership to — presence on a configured root is the
    corpus's own claim, not the world's."""


class AnchorTargetUnresolvable(ScienceError):
    """An admitted `corpus_id` has no presently configured carrier root, or
    more than one. Both are the same failure — the act cannot say whose chain
    it would read — and neither is repairable by choosing: resolution failure
    is never silent narrowing to whichever root sorted first."""


class AuditTargetUnconfigured(ScienceError):
    """An audit named a target root this world is not configured with.

    The audit's target is **explicit and never associated to the subject by
    reading its manifest** — a manifest-based
    lookup could not locate the root whose `corpus.yaml` was rewritten to
    another id, which is the exact mismatch the audit exists to report. What
    remains is the configuration: for a corpus subject the root must be one of
    the configured corpus roots, and for a world subject it is the configured
    world root. A root outside both is one this world has made no claim about
    at all, and auditing it would be judging a stranger's bytes under this
    world's subject.

    It is a distinct name rather than `AnchorTargetUnresolvable`: that refusal
    says the act cannot tell *whose* chain it would read, and here the act was
    told exactly which root and that root is not this world's.
    """


class LogHeadCollision(ScienceError):
    """A content-addressed log-head record path exists with different bytes.

    The rules store's discipline, verbatim: a
    byte-identical record is skipped as success and submits no transaction,
    and a same-name file holding anything else is a collision rather than an
    overwrite — a record is immutable, and one whose name no longer names its
    content would make every later "maximal anchor" a reading of corrupted
    evidence."""


class LogEvidenceRefused(ScienceError):
    """The engine refused to produce the log evidence an act asked for.

    Three engine states escape the inspecting commands' never-raises envelope
    by design: a chain-vs-record contradiction
    (``ChainStateInvalid``), a halted transaction (``TransactionHalted``), and
    a capture refusal at a modeled path holding an unrepresentable entry
    (``PreconditionRefused``). The composition root's seam adapters translate
    exactly those three — nothing else, and ``ProtocolError`` and setup errors
    keep their own contracts — preserving the engine exception as ``__cause__``.

    The preimage phase adds corrupt local history
    (``MetadataStoreInvalid``), and translates the same ``ChainStateInvalid``
    and ``TransactionHalted``. Its ``PreconditionRefused`` is availability
    evidence and is not translated here.

    **It is a refusal to judge, not a judgment.** It produces no report, it is
    not an arrival refusal, and it sits outside the evaluator's precedence and
    the arrival-cause ranking: the act did not decide that the evidence was
    bad, it never obtained any. Collapsing it into an outcome would let an
    unreadable root and a refuted one read the same downstream.
    """

    def __init__(
        self,
        phase: Literal["inspect", "capture", "preimage"],
        engine_error: Literal[
            "ChainStateInvalid",
            "TransactionHalted",
            "PreconditionRefused",
            "MetadataStoreInvalid",
        ],
        detail: str,
    ) -> None:
        super().__init__(f"{phase}: the engine refused with {engine_error}: {detail}")
        self.phase = phase
        self.engine_error = engine_error
        self.detail = detail


class PreimageMismatch(ScienceError):
    """The engine's preimage for a committed removal does not hash to the
    digest the inspected chain declares for it.

    Both are read under one hold — the chain by the registered inspection,
    the bytes by `read_preimage` against the same root — so a disagreement is
    a contradiction between two evidence sources the act itself obtained,
    never a judgment about the removal. Like `LogEvidenceRefused` it produces
    no report, is no outcome and is no arrival cause.
    """


class AdmissionEvidenceRefused(ScienceError):
    """The successor-admission act refused to judge: evidence it must read
    is unreadable, incoherent, or unresolved. Names the offending record
    so the repair is directed; the act is retried after correction, never
    around it."""

    def __init__(self, reason: str, ref: str) -> None:
        super().__init__(f"{reason}: {ref}")
        self.reason = reason
        self.ref = ref


class ReplicaAdmissionRequiresVerification(ScienceError):
    """A bare `World.admit` was handed `ReplicaOf` provenance.

    A replica arrives carrying a chain that was written somewhere else, and
    admitting it is the one admission that asks a question about evidence:
    whether the traveled chain is the one its anchors describe. `admit` holds no
    verdict to report — it inspects nothing, states no surface and consults no
    observer — so it refuses rather than admitting on trust. The verified route is
    `beliefs.root.admit_arrival`, which returns the admission record and the
    report side by side.

    It is its own name rather than `ProvenanceMismatch`: nothing about the
    caller's composition is wrong here, and the remedy is a different call
    rather than a different argument.
    """


ArrivalCause: TypeAlias = Literal["malformed", "refuted", "pending", "chainless"]
"""The closed refusal vocabulary for a verified arrival, ranked
`malformed > refuted > pending > chainless`. The cause is derived from the
**report's fields**, never from which precedence step produced the outcome."""

_ARRIVAL_REMEDIES: Mapping[ArrivalCause, str] = MappingProxyType(
    {
        "malformed": "recopy from the origin; a structurally damaged chain is not repairable by evidence supplied here",
        "refuted": "recopy from the origin, or supply the observers that account for the disagreement",
        "pending": "settlement evidence from the origin, or recopy",
        "chainless": "recopy carrying the chain; a replica that did not carry its chain is not an unanchored arrival",
    }
)
"""The remedy each cause names, so that "the remedy named" is a property
of the error rather than of whichever call site raised it. The mapping is also
what closes the vocabulary at run time: a fifth cause would have no remedy and
could not be raised."""


class ArrivalRefused(ScienceError):
    """A verified arrival refused on the evidence its own report states.

    Carries the **complete** report — never a summary of it, since the caller's
    next move depends on the findings, the pending set and the observer bound —
    plus one closed cause and the remedy that cause names.

    The cause is read off the report's fields rather than off the precedence
    step that produced the outcome: a pending chain with an empty observer set
    is `unresolvable` at the anchor step and never reaches the pending step, and
    it still refuses arrival with cause `pending`. The four rank
    `malformed > refuted > pending > chainless`, and admissibility requires none
    of them.

    It is not `LogEvidenceRefused` and never overlaps it: this act judged and
    the verdict refused it, where that one never obtained evidence to judge.
    """

    def __init__(self, cause: ArrivalCause, report: "LogReport", detail: str) -> None:
        remedy = _ARRIVAL_REMEDIES[cause]
        super().__init__(f"{detail}: arrival refused on {cause}; remedy: {remedy}")
        self.cause = cause
        self.report = report
        self.remedy = remedy


class SubjectMismatch(ScienceError):
    """A root's manifest claims an identity that is not the selected subject.

    At **arrival** this is a lifecycle-boundary refusal and it fires even on a
    `validated` report: a copied root whose
    manifest was re-minted to a fresh id still carries its parent's chain, and
    that chain judged against the parent validates — a cooperatively logged
    identity rewrite replays consistently. The chain is not what is wrong; the
    lifecycle is, and admitting it would enter one corpus into the registry
    under another's history.

    At **audit** the same disagreement is a finding and never this error: the
    audit reports, and it must stay usable on exactly the roots the operational
    surfaces refuse.

    Its placement is pinned: the report-based causes outrank it — a malformed,
    refuted, pending or chainless chain refuses on that cause first — and it is
    checked **before** the admission transaction, so no mismatched subject is
    ever admitted and then reported.
    """


class ObserverCarrierInvalid(ScienceError):
    """A supplied observer carrier does not validate as what it claims to be.

    Every carrier validates before evaluation:
    an epoch against its packaging identity, an artifact by its codec, a record
    by its grammar. A carrier that fails refuses the act — **never a silently
    narrowed observer set**, because an anchor dropped for being unreadable and
    an anchor that was never held are the same evidence-free state to a caller
    who is not told, and the second one is admissible.

    It is also the refusal of a carrier constructed past its factory: the
    factories are what retain the validation evidence, and a dataclass built
    directly would carry a provenance discriminator nothing had checked.
    """


class EnumeratedKindUngoverned(ScienceError):
    """A captured record claims a kind that one of the four epoch derivations
    enumerates but that has no governed stored-kind definition. The
    record can be neither derived from — no contract says what its fields mean
    — nor silently omitted, which would publish an enumeration that quietly
    disagreed with the corpus it names. An *absence* of such records is an
    ordinary empty enumeration and is not this."""


class ResolutionRefused(ScienceError):
    """A bound address resolution met ambiguity or corruption.

    Two configured roots claiming one `corpus_id`, a present carrier whose
    manifest cannot be read, or a present carrier that does not produce the
    `uid` the epoch mapped the address to. All three are refusals and none of
    them is `NotPresent`: absence is "this corpus is not carried here", and
    letting corruption borrow that answer would tell a caller the record is
    safely elsewhere when what actually happened is that this world cannot say
    what it holds.
    """


class DeprecatedKeyCollision(ResolutionRefused):
    """A retired address claimed across holders by records of distinct uids, or
    that is another record's live address in another holder (applied by the
    merged standing fold's self-check). Its finding is the
    receipt path's `deprecated-key-collision`, naming the address and every
    holder in capture order, never a chosen copy."""

    def __init__(self, finding: "Finding") -> None:
        self.finding = finding
        super().__init__(f"{finding.code}: {finding.ref}: {finding.detail}; {finding.message}")


class RecordNotPresent(ScienceError):
    """A recorded address's corpus has no carrier in this world."""

    def __init__(self, ref: str, corpus_id: str, stamp: "BoundStamp") -> None:
        self.ref = ref
        self.corpus_id = corpus_id
        self.stamp = stamp
        super().__init__(
            f"{ref}: recorded in {corpus_id}, a covered corpus with no carrier here "
            f"(publication {stamp.packaging_identity[:12]}…); the record is elsewhere, not gone"
        )


class CorpusDamaged(ScienceError):
    """A recorded address belongs to a present corpus this view could not read whole."""

    def __init__(self, ref: str, corpus_id: str, stamp: "BoundStamp") -> None:
        self.ref = ref
        self.corpus_id = corpus_id
        self.stamp = stamp
        super().__init__(
            f"{ref}: recorded in {corpus_id}, a present corpus this view could not read whole "
            f"(publication {stamp.packaging_identity[:12]}…); the record is unjudged, not absent"
        )


class SelectionRefused(ScienceError):
    """A view query could not be evaluated over this world view: one class, a closed reason, the offending
    references sorted. No reason says where a record is — that is
    ``NotPresent``'s and ``RecordNotPresent``'s job — and every reason says
    the question could not be answered."""

    REASONS = ("corpus-damaged", "corpus-drifted", "address-unknown", "address-not-present", "record-malformed")

    def __init__(self, reason: str, *, refs: Sequence[str], corpus_ids: Sequence[str] = ()) -> None:
        if reason not in self.REASONS:
            raise ValueError(f"{reason!r} is not a selection refusal reason")
        self.reason = reason
        self.refs = tuple(sorted(set(refs)))
        self.corpus_ids = tuple(sorted(set(corpus_ids)))
        where = f" in {', '.join(self.corpus_ids)}" if self.corpus_ids else ""
        super().__init__(f"view evaluation refused ({reason}): {', '.join(self.refs)}{where}")


class EdgeIndeterminate(ScienceError):
    """A coreference expansion would have traversed an indeterminate edge.

    Inspecting an edge state may answer `indeterminate`; *expanding* through
    one may not, because an expansion that skipped the edge would be reporting
    a coreference set as if the edge had been established inactive.

    The refusal names every unestablished input rather than stating that
    something was indeterminate: `missing_coverage` is the sorted live
    `corpus_id` values the epoch's coverage does not contain, and
    `receipt_outcome` is the exact non-``validated`` outcome of the coreference
    receipt, or `None` where the receipt validated and only coverage was
    short. A caller acts on those two differently — one is fixed by building a
    wider epoch, the other by holding a rule or restoring a corpus — so a
    generic message would be a refusal nobody can clear.
    """

    def __init__(
        self,
        message: str,
        *,
        missing_coverage: tuple[str, ...] = (),
        receipt_outcome: str | None = None,
    ) -> None:
        if not missing_coverage and receipt_outcome is None:
            raise ValueError("an indeterminate edge names at least one unestablished input")
        super().__init__(message)
        self.missing_coverage = missing_coverage
        self.receipt_outcome = receipt_outcome


class IdentityError(ScienceError):
    """A value or domain was refused by the identity contract."""


class UnsupportedValueType(IdentityError):
    """A value of a type the contract does not admit."""


class NullRefused(IdentityError):
    """A null. Refused, never pruned: an absent member must differ from a
    present-and-empty one, and pruning is what makes ``{"x": null}`` and ``{}``
    the same bytes."""


class BinaryFloatRefused(IdentityError):
    """A binary float. The caller supplies a decimal and owns the rounding, so a
    scientific value never inherits an accidental IEEE spelling."""


class NonFiniteDecimal(IdentityError):
    """``NaN``, ``Infinity``, ``-Infinity`` or a signalling form. JSON has no
    encoding for these and every substitute collides with something else."""


class NonStringKey(IdentityError):
    """An object key that is not a string."""


class KeyCollision(IdentityError):
    """Two object keys that are distinct before NFC normalization and identical
    after it. Rejected, never silently merged."""


class LoneSurrogate(IdentityError):
    """A string carrying an unpaired UTF-16 surrogate. It has no UTF-8 encoding,
    and the two implementations disagree about what it even is."""


class MalformedDomain(IdentityError):
    """A digest domain that is not a well-formed, versioned domain name."""


class CanonicalTextRefused(IdentityError):
    """Bytes presented as v1-canonical text are not: malformed UTF-8 or
    JSON, a refused constant, a re-encoding refusal (wrapped, cause
    preserved), or re-encoded bytes that differ from the input."""


class ContractError(ScienceError):
    """A contract was refused at load."""


class MalformedContract(ContractError):
    """A contract that is structurally wrong — an unknown field, a missing one, a
    value of the wrong shape. Unknown fields are refused rather than ignored: an unrecognized field is *"refused at
    load, never ignored and
    never digested"*, and a contract quietly accepting one would make the reader
    and the loader disagree about what the document says."""


class UnparsedContract(ContractError):
    """A contract object that no parser produced.

    The root of the trust chain, and the reason ``ProfileSpec``'s own refusal to
    be authored is not sufficient on its own. That refusal says a profile came
    from ``compile_profile``; this one says what ``compile_profile`` was handed
    came from the authored documents. Without it a claim can be typed against a
    hand-built contract — which is to say typed against nothing, every operator,
    sort, layer and dimension in it invented by whoever built the object, with
    the authored documents never opened."""


class ContractMismatch(ContractError):
    """Two contracts, each genuine, that were not typed against one another.

    Distinct from ``UnparsedContract`` and worth its own name: nothing here was
    forged, no brand was bypassed, and every parser did its job. A domain
    contract's layer selections are checked **once**, at parse time, against the
    base contract it was handed, and the compiled operator then carries them as
    facts — so compiling it against a *different* base yields a claim standing on
    a layer the compiled base does not declare.

    The general shape, worth remembering because provenance checks do not catch
    it: authenticating each input separately says nothing about whether they
    **belong together**. The rule is narrower than *"every stage records its
    inputs"*, and both halves of it matter. It applies to an artifact whose
    **validity is conditional** on a particular upstream artifact — some check it
    passed was taken against that one and is never retaken — and which **may
    later be recombined independently**, so it can arrive somewhere holding a
    different partner. Such a boundary must **either verify a recorded dependency
    or revalidate the relation**; a stage that rechecks what it depends on, or
    whose output never travels apart from its input, owes neither."""


class CitationContractMismatch(ContractMismatch):
    """A citation's holder pins another identity of a namespace the writer pins:
    decoding under either profile would equate two contracts, so the
    citation refuses instead."""

    def __init__(self, root: Path, namespace: str, held: str, writer: str) -> None:
        self.root, self.namespace, self.held, self.writer = root, namespace, held, writer
        super().__init__(
            f"{root}: the cited corpus pins {held} for {namespace!r}; this writer pins {writer}; "
            "decoding under either profile would equate two contracts"
        )


class ContractDisagreement(ContractError):
    """Two corpora in one closure pinning different identities for one
    consulted namespace — refused, never merged, never preferred by recency. The evaluator returns this as
    `Refused`."""


class SuccessionViolation(ContractError):
    """A successor contract that redefines, drops, or misdeclares its lineage.
    Refused at contract **load** — never at claim decode, which sees wire bytes
    and cannot tell a claim being authored now from one being restored from a
    backup."""


class ProfileError(ScienceError):
    """A profile refused — at compilation, at construction, or at resolution."""


class RepinRefused(ScienceError):
    """A re-pin requires an unsupported transition or lacks recovery capability."""


class ShippedDomainNotFound(ProfileError):
    """The shipped namespace or requested revision is absent, not corrupt."""


class MountPinUnresolved(ProfileError):
    """A manifest pin is carried by no shipped or available contract."""

    def __init__(self, root: Path, namespace: str, pin: str) -> None:
        super().__init__(f"{root}: the {namespace} pin {pin} resolves to no shipped or available contract")
        self.root = root
        self.namespace = namespace
        self.pin = pin


class ResolutionError(ScienceError):
    """A snapshot or receipt refused — at construction, never at resolution itself.

    Resolving a term never raises: every one of the five outcomes is a
    well-formed answer, including the four that are not `member`. An exception
    here would be a sixth outcome smuggled in through the control flow, and it
    would be the one outcome a caller could not record in a receipt."""


class DecodeError(ScienceError):
    """The refusing arm of ``decodeClaim``'s sum type.

    Every subclass, together with the `ClaimError`s the shared constructor
    raises, is *Refused*: no claim is returned, and no receipt — a receipt
    records checks that were performed on a claim that exists."""


class MalformedWireClaim(DecodeError):
    """A wire value that is not shaped like a claim at all.

    Distinct from the profile-dependent refusals: this is settled before any
    contract is consulted, because the typing below it indexes into the value.
    The one exception is whether each role's shape (a referent, or a list of
    members) is its declared arity's, which reads the operator's template."""


class MalformedWireEstimand(DecodeError):
    """A wire estimand that does not have the shape a wire estimand has at all —
    a missing or extra member, a non-integer slot, a non-Decimal reference, a
    kind outside the grammar — refused before anything is typed."""


class UnboundReferent(DecodeError):
    """A term that its sort's bound vocabulary was **read** and found not to contain.

    The one outcome of the five that refuses. It is positive evidence of a bad
    binding, and admitting it would put an unbindable identifier into an
    immutable claim identity. The three not-performed outcomes accept, and the
    distance between this class and them is the whole point — refusing
    on `not-consulted` would report *"not in the vocabulary"* on the evidence
    that nobody looked."""


class DuplicateContribution(ProfileError):
    """Two contracts contributing to one namespace. The rule for facets is
    the rule here: contributions in *different* namespaces compose, and two
    contributions to one namespaced identifier are refused at compile, never
    resolved last-writer-wins."""


class SubclassRefused(ScienceError):
    """A subclass of a type that must stay closed.

    Opacity is worth exactly what `isinstance` is worth. A subclass can expose a
    raw constructor and mint an unchecked object that still satisfies
    `isinstance(x, Claim)` — at which point every downstream reader that trusts a
    `Claim` unconditionally is wrong, and the seal's guarantee is gone without a line
    of it having been edited. `ProfileSpec` makes the same claim and needs the
    same seal, and so does every user-defined value type whose invariant a
    `Claim` trusts — `Referent`'s own check is what makes a claim's contents
    identifiers. The scope is that trust relation, not everything a claim holds.

    Not a `ClaimError` or a `ProfileError`: nothing is wrong with any claim or
    any profile. What is wrong is the code that was written."""


class WithdrawnFromAuthoring(ScienceError):
    """A retired identifier reached the **authoring** boundary — an operator, the
    sort of a referent, every instantiation that would admit the claim, a selected
    dimension, or that dimension's restriction sort.

    Deliberately not a `ContractError`: nothing is wrong with the contract, and
    nothing is wrong with the claim as a historical record. Retirement belongs
    in authoring and *only* in authoring, so this refusal must never be reachable
    from decode, import or restore — which is why it is its own class and not a
    member of the family those boundaries raise.
    """


class ClaimError(ScienceError):
    """A claim, or a part of one, that is not admissible.

    Raised by the validated constructor and by the value types it admits. The
    subclasses stay distinct because each ill-formed input is decoded *in turn*
    and refuses each time; a single `ClaimError` would let one check
    silently cover for another's absence.
    """


class UntypedReferent(ClaimError):
    """A bare string, or any untyped value, where a role or a restriction needs a
    referent: a `one` role holding anything but a `Referent`, a `many` role
    holding anything but `Member`s.

    A referent's sort must travel with the value. A string carries no sort, which
    means nothing about it can be checked against the role it was put in."""


class MalformedReferent(ClaimError):
    """A `Referent` whose sort or term is not an identifier.

    `term` is the one position in a claim that **nothing downstream checks**:
    the operator, the layer, the dimensions and the sorts are all matched against
    the profile's own tables, so a non-identifier there refuses on its own, but a
    referent's term is only checked for *membership* — and that is deferred to
    decode, against a snapshot. Without this check a `Claim` could be minted
    holding an integer where an identifier belongs."""


class DuplicateMember(ClaimError):
    """Two members of one `many` role share a canonical member key (the NFC of
    sort and term), so they name one referent. A role holds each referent once."""


class CoefficientRefused(ClaimError):
    """A member coefficient that is not a positive integer (a `bool`, a non-`int`,
    or less than 1)."""


class UntypedQualifier(ClaimError):
    """A qualifier entry that is not a `Qualifier`. Structural typing is not
    enough here: an arbitrary object exposing `quantifier` and `restriction`
    would be stored inside a `Claim` and trusted as one."""


class RoleRefused(ClaimError):
    """A claim whose roles are not exactly its operator's declared roles (plus,
    optionally, a reserved role): a declared role missing, an undeclared one
    present, or a ``many`` role whose member count lies outside its declared
    ``[min, max]``."""


class UndeclaredSort(ClaimError):
    """A referent — in a role or a qualifier's restriction — whose sort the
    profile does not declare. A sort is a type; a term of an undeclared one has
    no type to be checked against."""


class IdentifierClassMismatch(ClaimError):
    """A referent's term that does not match its sort's identifier class after
    NFC normalization (for a sort bound to a world kind, the kernel's record-id
    grammar for that kind)."""


class UninstantiatedTemplate(ClaimError):
    """A claim whose role-to-sort assignment no declaration admits: no
    instantiation of its template (any, retired ones included) lists every
    referent's sort for its role, or, for a bridge, the bridge's own role sorts
    do not."""


class DimensionNotClaimSide(ClaimError):
    """A qualifier on a dimension the pack placed applicability-side. Such a
    dimension restricts where an estimate applies, never what a claim says, so
    it never appears among a claim's qualifiers."""


class DimensionNotApplicabilitySide(ClaimError):
    """An applicability restriction on a dimension the pack placed claim-side:
    `DimensionNotClaimSide`'s converse. Such a dimension says what a claim
    asserts, never where an estimate applies."""


class FormRefused(ClaimError):
    """A claim form the operator's template does not admit. ``"null"`` is
    admitted only by a template that declares it, and only a sign-apt template
    may."""


class WithinModelRefused(ClaimError):
    """A reserved-role referent (``within-model``) whose sort is not bound, by
    the ``world-kind`` binding kind, to the world kind the base contract reserves
    the role for (``procedure``)."""


class UndeclaredDimension(ClaimError):
    """A qualifier on a dimension the profile does not declare, or whose
    ``applies_to`` does not name the claim's operator. A population restriction is
    meaningless for a structural operator."""


class RestrictionSortMismatch(ClaimError):
    """A restriction bound to a referent of a sort other than its dimension's
    restriction sort."""


class UnknownQuantifier(ClaimError):
    """A quantifier outside the kernel's closed set. The set is
    kernel-owned and closed: `{ generic, universal, existential }`."""


class PolarityRefused(ClaimError):
    """A polarity the claim cannot carry — a sign asserted on a sign-inapt
    operator or on a `"null"`-form claim, no sign supplied for a polar claim over
    a sign-apt one, or a tag outside the base contract's closed set. Where there
    is no sign to assert, the polarity is the unit type: exactly one inhabitant
    (`inapt`) and nothing for an author to choose."""


class InadmissibleLayer(ClaimError):
    """A layer outside the operator's declared set (a template's, or a bridge's
    effective set). `Layers(op)` is non-empty by
    construction — an operator admitting no layer would make `Claim` uninhabited
    at that operator."""


class EstimandError(ScienceError):
    """An estimand, or a part of one, that is not admissible.
    Subclasses stay distinct for the same reason: each ill-formed input refuses in
    turn, and one class would let a check cover for another's absence."""


class IdentificationNotLicensed(EstimandError):
    """The declared identification class does not license the claim layer."""


class UntypedEstimandMember(EstimandError):
    """A member that is not the sealed value the position requires."""


class ContrastRefused(EstimandError):
    """A contrast whose role is not one of the operator's template's roles, a
    `member` present on a `one` role or absent from a `many` one, a `member` that
    is not a member of the claim's role (by canonical member key), two equal
    levels, a continuous increment that is not a finite `Decimal > 0`."""


class MeasureRefused(EstimandError):
    """A scale outside the grammar's closed set."""


class ReferenceRefused(EstimandError):
    """A reference that is not a finite `Decimal`, or `≤ 0` under `multiplicative`."""


class ControlRefused(EstimandError):
    """A duplicate conditioning member."""


class UncertaintyRefused(EstimandError):
    """An estimate or uncertainty the spec's scale and reference do not admit: a float, an interval excluding its
    estimate, a level
    outside (0, 1), a negative standard error, a non-positive multiplicative
    estimate. Raised by the constructor's checks; `build_assessment` records it
    as a finding, never an assessment."""


class EstimandSortMismatch(EstimandError):
    """A referent whose sort the profile does not declare, or two levels of one
    contrast of different sorts — a term with no position to occupy."""


class EstimandNotAdmitted(EstimandError):
    """An estimand no estimand declaration of the claim's admitting set admits in
    full (R12), or one checked against a claim whose identity or operator it does
    not carry. Fields are never combined across declarations."""


class EstimandFragmentRefused(EstimandError):
    """Anything richer than the inhabited fragment:
    refused with the fragment named, never flattened."""


class TagCollision(ContractError):
    """Two kernel tags that must stay distinct and do not — a duplicate inside a
    closed set, or a ``sign_inapt_tag`` that is also an assertable polarity.
    ``inapt`` and ``unsigned`` are different facts, and a projection that
    cannot tell them apart has lost the distinction it exists to carry."""


class RecordError(ScienceError):
    """A kernel record value refused at construction — the belief seam's
    analogue of ``ClaimError``. Subclasses stay distinct for the same reason."""


class MalformedRecord(RecordError):
    """A field that is not what the kernel's tables declare — a digest that is
    not ``<algorithm>:<lowercase hex>``, an outcome or scope outside its closed
    set, a role outside ``observes | reads | transforms``."""


class CoordinationHistoryMalformed(MalformedRecord):
    """A stored coordination record that a read needs cannot be decoded under its holder's
    pin, or the mounted histories contradict each other (kinds, unequal copies) at one
    address. Never skipped: skipping a malformed successor would certify its predecessor."""

    def __init__(self, message: str, *, holder: Path, record: str) -> None:
        super().__init__(message)
        self.holder = holder
        self.record = record


class ScopeEvidenceIncomplete(MalformedRecord):
    """Captured evaluation inputs omit or contradict the scope evidence a pure
    recomputation requires: a selected rule's body, state or attempted read, an
    assessment's scope state, or a recorded scope reason that disagrees with the
    recomputed one (scope containment design §7.4). An accurately recorded
    incompatible or failed-read state is a valid ineligible input, not this."""


class InputOutsideCorpus(MalformedRecord):
    """A corpus-local read of an assessment whose run the corpus does not hold,
    or whose run names an input the corpus does not hold: read it over a world view.
    For an unheld run, `inputs` is the run alone."""

    def __init__(self, assessment: str, run: str, inputs: tuple[str, ...]) -> None:
        self.assessment, self.run, self.inputs = assessment, run, inputs
        super().__init__(
            f"{assessment} rests on {run}, which names {', '.join(inputs)}; this corpus does not hold them"
        )


class ChainAmbiguous(RecordError):
    """A reservation-assignment chain (`chain` × `scope`) with two roots or two heads: a fork that only
    a raw write (one made around the boundary) can make, since import refuses it as `add` and
    `supersede` do, and which the audit reports as `assignment-fork`. A reader asked for the
    head refuses rather than choose one."""


class RecipeVersionUnsupported(RecordError):
    """A v1 recipe lacks the workflow snapshot required by typed decode."""


class DefinitionPlanMismatch(RecordError):
    """A workflow definition's declared streams disagree with its seed plan."""


class SeedClaimMalformed(RecordError):
    """A job cannot write one unambiguous seed claim."""


class PlanUnavailable(RecordError):
    """The planning launch did not yield one complete, consistent job set."""


class CheckpointDeclarationUnmet(RecordError):
    """A checkpoint-expansion declaration disagrees with the definition or plan."""


class TargetUnresolvable(RecordError):
    """A requested target matches no planned job."""


class TargetAmbiguous(RecordError):
    """A requested target matches more than one planned job."""


class RecordUndecodable(RecordError):
    """Captured bytes cannot be read as the named published record."""


class OutcomeRefused(RecordError):
    """An entry outcome outside its act kind's reserved vocabulary — the sharp
    case being `byte-locator-untested` on a non-locator entry. No
    classification is borrowed across kinds."""


class CitationRefused(RecordError):
    """A citation names exactly one entry by zero-based unsigned index into
    the canonical sequence; out-of-range — negative included — is refused at
    the citing site."""


class SignatureRefused(RecordError):
    """An edge outside the kernel's closed relation signatures — the sharp
    case being `assesses` from a source-assertion. Refused in the typed
    constructor: inertness is the default, belief-bearing is the declared
    exception, and the exception is declared exactly once."""


class RelationSignatureRefused(SignatureRefused):
    """A record carries a relation outside its compiled profile's declared
    signatures: one class, a closed reason, and the offending edge."""

    REASONS = ("undeclared-predicate", "unowned-edge", "source-kind", "target-kind")

    def __init__(self, message: str, *, reason: str, predicate: str, source: str, target: str) -> None:
        if reason not in self.REASONS:
            raise ValueError(f"{reason!r} is not a relation signature refusal reason")
        super().__init__(message)
        self.reason = reason
        self.predicate = predicate
        self.source = source
        self.target = target


class CompositeError(RecordError):
    """A composite refused at construction, at the boundary or at reading. `code` is the stable name
    the composite tables carry; the message names the position.

    The classification codes (`composite.classify`, shared by all three) are
    `composite-shape`, `composite-node-sort`, `composite-member-undeclared` (the
    member's template declares no edge), `composite-member-retired`,
    `composite-edge-role-many` (an edge role of the member's template is a `many`
    role, which forms no `dag` edge), `composite-member-layer`,
    `composite-member-not-polar` (a `"null"`-form member, which asserts no
    effect and so is no edge), `composite-member-outside-nodes` and
    `composite-cyclic`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class MalformedSnapshot(RecordError):
    """A lineage snapshot value refused at construction — one representation
    per fact: a `single` basis holds exactly one route, a `conflict` at least
    two distinct, sorted routes, so a conflict that never occurred cannot be
    spelled."""


class BasisTagMismatch(RecordError):
    """A basis-scoped query invoked against the wrong tag.

    Not a value refused at construction — every basis here is already
    well-formed (`MalformedSnapshot` is what refuses those). This is a *call*
    outside the domain the query is defined over: `divergence_state` compares
    a dataset's producers against its `single` basis route, and a `conflict`
    has no one route to compare against — the divergence question is decided
    on the tag alone before this is ever reached, and asking it anyway of a
    `conflict` is what this refuses."""


class MalformedSpec(RecordError):
    """A spec facet the freeze cannot accept — an empty ``target``, a seed plan
    whose stream-to-root mapping is not total (a derivation with no determined
    root argument), a mapped root nobody declared, a cited register id that is not
    ``assumptions-register:`` followed by 64 lowercase hex characters."""


class UnfreezableSpec(RecordError):
    """A contradiction across two frozen fields, caught at freeze time — the
    ``stochastic-unseeded`` beside a bitwise equivalence rule. A
    check, not a type refusal, because it spans fields."""


class PreGrammarSpec(UnfreezableSpec):
    """A stored spec projection with no `estimand_grammar` member: frozen
    before `science.estimand.v1`. Refused by name, never coerced; a corpus
    holding one was not recreated."""


class PreV4Estimand(MalformedRecord):
    """A stored spec names the previous estimand generation, requiring recreation."""


class PreGrammarAssessment(MalformedRecord):
    """A stored assessment facet whose estimand is prose: minted before
    `science.estimand.v1`. Refused by name, never coerced."""


class RuleUnbound(RecordError):
    """A rule identity with no held conforming implementation. An
    implementation that fails its fixtures is not that rule. The registry/resolver form of this refusal is the
    rules store's
    and is deferred."""


class MixedShapes(RecordError):
    """A verification pair whose run shapes differ.

    One side's equivalence rule is authored and the other's is fixed, so there
    is no honest rule for a mixed pair.
    """


class UnreferencedSuccessor(RecordError):
    """Reserved for the revise path's internal guard; the boundary-facing
    verdict is the ``SuccessorRefused`` value (it is an outcome over value
    state, not an exception)."""


class MalformedClosure(RecordError):
    """A closure that cannot be completed — a missing member, an unknown- or
    attested-valued component, a bare lockfile digest as environment identity,
    an input role outside the shape's partition, a manifest disagreeing with
    the declaration. This is not a weaker run; it is not a run."""


class UnsafeInvocation(RecordError):
    """The boundary's own input-safety construction, not confinement: an option-like engine target, an entrypoint
    that does not resolve to
    a regular file inside the captured bundle, an absolute or root-escaping
    declared output."""


class ConfinementRefusal(ScienceError):
    """Base of the confined boundary's refusals.

    Each subclass carries a stable ``reason`` as a class attribute; the run
    boundary maps it into ``RunRefused.reason`` and keeps the message as the
    in-memory diagnostic. The base carries no reason: a refusal without one is
    not a confinement refusal."""


class ConfinementUnavailable(ConfinementRefusal):
    """Pre-intent: bubblewrap absent or without ``--info-fd``, user namespaces
    disabled, or the loader's ``--list`` not callable on this host."""

    reason = "confinement-unavailable"


class BoundaryPolicyUnsupported(ConfinementRefusal):
    """Pre-intent: the supplied policy matches neither known definition on
    identity, scope rule and unique capability set together — a request
    failure, not an unavailable host."""

    reason = "boundary-policy-unsupported"


class ClosureUnsupported(ConfinementRefusal):
    """Post-intent: the runtime closure cannot be laid out — a SONAME
    collision, a symlink escaping the closure, an unfollowable or mixed
    ``.pth`` line, a non-ELF program interpreter, an unlistable artifact."""

    reason = "closure-unsupported"


class SnapshotMismatch(ConfinementRefusal):
    """Post-intent: an existing, freshly built, or concurrently published
    snapshot disagrees with the manifest. Never rebuilt — a corrupt shared
    snapshot is evidence, not a cache miss."""

    reason = "snapshot-mismatch"


class ClosureMutated(ConfinementRefusal):
    """Post-intent: the bundle, the snapshot or the staged inputs differ
    between the pre-bind and post-exit observations."""

    reason = "closure-mutated"


class ConfinementNotEstablished(ConfinementRefusal):
    """Post-intent: a namespace equal to the parent's, a canonical mount
    table unequal to the plan, a probe check that failed, or a probe that
    never reported READY. The requested policy cannot be honestly executed."""

    reason = "confinement-not-established"


class NotAnAssessmentVerification(RecordError):
    """``admission_record`` was offered a dataset-production verification,
    which has no assessment to admit."""


class CorpusRootRefused(ScienceError):
    """A path that cannot be a corpus root — an existing non-directory. The
    composition root creates the directory when it is absent and refuses
    anything else rather than registering a root beside it."""


class SemanticHashStale(ScienceError):
    """A stored node whose recorded semantic hash disagrees with the one its
    stored fields recompute to (`semantic-hash-stale`).

    Refused on the read path, never repaired: a disagreement says the fields
    and the hash were not written together, and which of the two is the record
    is exactly what a store with no recorded history cannot say. An edit that
    moves the fields *and* the hash together is undetectable here — the
    recorded-history bound, stated rather than patched.
    """


class SemanticHashMissing(ScienceError):
    """A stored node of a governed kind carrying no semantic-identity stamp at
    all (`semantic-hash-missing`).

    The recorded-history bound covers fields and stamp moved *together*; a
    forger who simply omits the stamp is statically detectable, and admitting
    the omission would make the cheapest forgery the one the reader waves
    through. Prose kinds carry no semantic domain and no stamp obligation —
    the boundary mints every governed record stamped, so nothing the write
    API produces can raise this.
    """


class RetractionCycleMalformed(ScienceError):
    """A corpus-local retraction graph contains a cycle, so standing is undefined."""


class WriteRefused(ScienceError):
    """The add path's own refusals — what the write API decides, in Science's
    vocabulary. Execution-layer failures are not these: plan validity, engine
    refusal and halt cross the boundary as the seam's `PlanRefusedError` and
    `ExecutionError`, and a third vocabulary wrapping those two would add a
    layer with no added discrimination."""


class RegisterNotCurrent(WriteRefused):
    """The analysis-spec write door: a cited assumptions register is not a held
    `assumptions-register` record whose `describes` names an activated domain
    contract at the identity the profile pins for it. `freeze` checks only the
    id's form; currency is judged here, so an old analysis never appears to have
    relied on today's register."""


class ReservationRefused(WriteRefused):
    """An exposure event or reservation assignment refused at the write boundary. `code` is the stable
    name the reservation tables carry; the message names the position."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class SourceAssertionRefused(WriteRefused):
    """A source assertion refused at the write boundary. `code` is one of
    `source-assertion-malformed`, `source-assertion-edge-mismatch`, or
    `source-assertion-ref-unresolved`."""

    def __init__(self, code: str, message: str) -> None:
        super().__init__(f"{code}: {message}")
        self.code = code


class RecordAlreadyMinted(WriteRefused):
    """The create-path guard: the corpus already holds this `(uid, id)` pair.

    Refused **before plan construction**, so ordinary add and create-shaped
    family members cannot accidentally select `ReplaceOp`. Display-only
    replacement is explicit through `revise`; no public family deletes."""


class SupersedeTargetMissing(WriteRefused):
    """The named predecessor does not resolve in this corpus."""


class SupersedeIdentityUnchanged(WriteRefused):
    """A successor has the predecessor's proposition semantic identity."""


class FamilyKindUnsupported(WriteRefused):
    """A mutation family does not operate on the supplied node kind."""


class CoordinationKindUnsupported(WriteRefused):
    """A record was supplied through the wrong world or coordination family door."""


class CoordinationUnavailable(WriteRefused):
    """The writer's destination is absent from its coordination resolver."""


class PredecessorMismatch(WriteRefused):
    """A predecessor stands but belongs to another kind or coordination address."""


class MeasurementRecordRefused(WriteRefused):
    """A measurement record fails its profile or held-dependency write checks."""


class CalibrationNotQualified(MeasurementRecordRefused):
    """A proxy's held calibration does not support its claimed validity."""


class CrosswalkSignRefused(MeasurementRecordRefused):
    """A crosswalk does not preserve its authorities' declared orientations."""


class KindNotMintedHere(WriteRefused):
    """A kind belongs to another minting door, or declares no governed facet."""


class PublicationRefused(WriteRefused):
    """A publish door refused before its intent."""

    def __init__(
        self,
        reason: str,
        *,
        tips: tuple[str, ...] = (),
        refs: tuple[str, ...] = (),
        corpus_ids: tuple[str, ...] = (),
        field: str = "",
        tokens: tuple[str, ...] = (),
    ) -> None:
        detail = ", ".join(part for part in (",".join(refs), ",".join(corpus_ids), field, ",".join(tokens)) if part)
        super().__init__(f"{reason}: {detail}" if detail else reason)
        self.reason = reason
        self.tips = tips
        self.refs = refs
        self.corpus_ids = corpus_ids
        self.field = field
        self.tokens = tokens


class PublicationArrivalRefused(WriteRefused):
    """A publication's arrival refused before any write.
    Not `ArrivalRefused`, verified arrival's `(cause, report, detail)` refusal,
    which `admit_arrival` raises and which passes through `admit_publication`
    unchanged."""

    def __init__(self, reason: str, *, refs: tuple[str, ...] = ()) -> None:
        super().__init__(f"{reason}: {', '.join(refs)}" if refs else reason)
        self.reason = reason
        self.refs = refs


class PublicationReadingRefused(WriteRefused):
    """A held publication root or the recipient's tip reading refused."""

    def __init__(self, reason: str, corpus_id: str | None, refs: tuple[str, ...] = ()) -> None:
        where = f" in {corpus_id}" if corpus_id is not None else ""
        super().__init__(f"{reason}{where}: {', '.join(refs)}" if refs else f"{reason}{where}")
        self.reason = reason
        self.corpus_id = corpus_id
        self.refs = refs

    def __str__(self) -> str:
        message = super().__str__()
        if self.reason == "capture-damaged" and self.__cause__ is not None:
            return f"{message}: {self.__cause__}"
        return message


class CreateOnlyCollision(WriteRefused):
    """A create-only name already holds other bytes."""

    def __init__(self, path: Path) -> None:
        super().__init__(f"{path}: a create-only name already holds other bytes")
        self.path = path


class PredecessorNotStanding(WriteRefused):
    """A supplied predecessor is absent or superseded at the commit check."""


class ProjectNotResolvable(WriteRefused):
    """The project required by a subordinate coordination record does not resolve."""

    def __init__(self, message: str, *, tips: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.tips = tuple(sorted(set(tips)))


class InclusionTargetRefused(WriteRefused):
    """An inclusion's target cannot be included: at genesis it does not resolve to one
    standing owner-free view; on revision it differs from its predecessors' fixed target."""

    def __init__(self, message: str, *, tips: tuple[str, ...] = ()) -> None:
        super().__init__(message)
        self.tips = tuple(sorted(set(tips)))


class CoordinationAddressOccupied(WriteRefused):
    """A coordination genesis would take an address the mounted history already holds,
    whatever kind holds it: coordination addresses share one namespace across kinds."""


class RetractionTargetIneligible(WriteRefused):
    """A retraction target arm or node kind is not eligible."""


class RetractionTargetUnresolvable(WriteRefused):
    """A retraction's local node, dataset, or exact route does not resolve."""


class RetractionGroundsMissing(WriteRefused):
    """A retraction carries no present string grounds reference."""


class RetractionUnreadable(RecordError):
    """A found retraction the evaluator cannot read — its facet, its stamp, its
    target's exact resolution or content identity, or its route — so standing
    is undecidable for every input it might name. The audit names the record; `delete` is the remedy."""

    def __init__(self, ref: str, cause: str) -> None:
        super().__init__(f"{ref}: standing is undecidable: {cause}")
        self.ref = ref
        self.cause = cause


class RetractionResolutionDisagreement(RecordError):
    """The evaluator's standing fold and the enumeration's recorded resolution
    disagree for one retraction — the epoch folded per corpus and a `move`
    separated a counter-retraction from what it counters."""

    def __init__(self, ref: str, recorded: str, computed: str, *, detail: str | None = None) -> None:
        super().__init__(
            detail or f"{ref}: the enumeration records {recorded!r} but the standing fold computes {computed!r}"
        )
        self.ref, self.recorded, self.computed = ref, recorded, computed


class ProducerSnapshotMismatch(RecordError):
    """A world read was handed a producer-snapshot identity that is not the
    bound epoch's."""

    def __init__(self, supplied: str, bound: str) -> None:
        super().__init__(f"the supplied producer snapshot {supplied!r} is not the bound epoch's {bound!r}")
        self.supplied, self.bound = supplied, bound


class ProducerSnapshotRetracted(RecordError):
    """A world read was handed the bound epoch's producer-snapshot identity,
    and a standing snapshot-arm retraction in a covered corpus names it. The computation is refused, not performed; nothing enters a
    closure."""

    def __init__(self, identity: str) -> None:
        super().__init__(f"the supplied producer snapshot {identity!r} is retracted in its covered corpora")
        self.identity = identity


class CoreferenceEndpointRefused(WriteRefused):
    """A coreference attestation names an endpoint the seam refuses: the four typing refusals, one class, a closed
    reason."""

    REASONS = ("self-pair", "kind-mismatch", "unresolved", "inadmissible-kind")

    def __init__(self, message: str, *, endpoint: str, reason: str, corpus_id: str | None = None) -> None:
        if reason not in self.REASONS:
            raise ValueError(f"{reason!r} is not a coreference endpoint refusal reason")
        super().__init__(message)
        self.endpoint = endpoint
        self.reason = reason
        self.corpus_id = corpus_id


class IdentifierMalformed(WriteRefused):
    """A source identifier refused by its scheme's form rule: one class, a closed reason, the scheme and the
    offending value.
    `non-canonical` is the boundary's reason — a stored or supplied value the
    rule would have changed."""

    REASONS = ("unknown-scheme", "not-a-string", "empty", "malformed", "non-canonical")

    def __init__(self, message: str, *, scheme: object, value: object, reason: str) -> None:
        if reason not in self.REASONS:
            raise ValueError(f"{reason!r} is not an identifier refusal reason")
        super().__init__(message)
        self.scheme = scheme
        self.value = value
        self.reason = reason


class SourceAddressDisagreement(WriteRefused):
    """A source's stored id is not the address its identifiers derive. The basis is present and canonical; the
    record simply lives at the
    wrong address, which is what a handle-addressed or hand-edited source is."""


class DatasetAddressDisagreement(WriteRefused):
    """A dataset's stored id is not the address its declaration derives. The declaration is present and pinned; the
    record simply lives at the
    wrong address, which is what a handle-addressed or hand-edited dataset is —
    the dataset half of `SourceAddressDisagreement`."""


class CorrectionRefused(WriteRefused):
    """`correct_identifier` refused before any effect: one
    class, a closed reason. Identifier form refusals are `IdentifierMalformed`
    and an empty basis is `BasisMissing`; these are the seam's own."""

    REASONS = ("target-missing", "not-a-source", "grounds-empty", "unchanged")

    def __init__(self, message: str, *, reason: str) -> None:
        if reason not in self.REASONS:
            raise ValueError(f"{reason!r} is not a correction refusal reason")
        super().__init__(message)
        self.reason = reason


class RevisionTargetMissing(WriteRefused):
    """The supplied `(uid, id)` pair does not identify a local node."""


class ReviseKindImmutable(WriteRefused):
    """The supplied node kind has no in-place revision path."""


class ReviseOutsideAllowlist(WriteRefused):
    """A revision changes something other than proposition display prose."""


class RelocationRefused(WriteRefused):
    """A two-root world-changing operation refused before any transaction.

    Every relocation refusal is one of these: the operation decides in
    Science's vocabulary under both locks, before an engine lease exists.
    """


class SameRootRefused(RelocationRefused):
    """Both positions resolved to one corpus root.

    `move` has nowhere to move to, and `consolidate`'s scope is two readable
    corpora — a single corpus holding two live records at one canonical address
    needs a recovery scanner this module does not build.
    """


class AddressDisagreement(RelocationRefused):
    """`consolidate` was given two different canonical addresses.

    That is a coreference question and `consolidate` must not answer it. It is
    also why `consolidate` is unavailable for one `uid` under two addresses —
    the uid-corruption case, refused on this precondition rather than by a
    corruption check.
    """


class HistoryDisagreement(RelocationRefused):
    """`consolidate` was given two sources at one address whose identifier maps
    differ (an identifier change is a correction's assertion, never
    a side effect of consolidation), or whose correction histories cannot be
    reconciled — one token naming two different events, or a raw-imported chain
    interleaving held and unheld events. Divergent histories
    themselves reconcile by absorption."""


class SourceAssertionReplicasDisagree(RelocationRefused):
    """`consolidate` was given two `source-assertion` replicas whose
    judgments (`read`, `bears_on`) differ, whose anchor sources do not resolve
    to held `source` records in `keep`'s citation view, or whose anchor
    sources resolve to different live sources."""


class DuplicateLocation(RelocationRefused):
    """`move`'s destination already holds a record at that canonical address.

    Repairing that is `consolidate`'s job, not `move`'s — and it is also the
    state a `move` interrupted after its destination create leaves behind.
    """


class ContractPinDisagreement(RelocationRefused):
    """The receiving corpus does not pin what the relocated node needs.

    Raised for a differing `science_contract`, a differing identity for a
    namespace the node's facets use, and for a namespace the receiving corpus
    pins nothing for — agreement requires exactly one identity, so a missing pin
    is a disagreement and not a permission.
    """


class RelocationKindExcluded(RelocationRefused):
    """The record's kind is excluded from every world-changing operation.

    Act-reports, coordination records, and holdings observations.
    """


class RelocationTargetMissing(RelocationRefused):
    """A create-only family's target stopped resolving under the lock.

    The replacement for the family adapters' monotonicity argument: consolidate
    and move can remove a record another operation resolved, so `retract` and
    `supersede` re-read their target and refuse rather than assume.
    """


class DeletionRefused(WriteRefused):
    """`delete`'s own refusals.

    Deletion is a storage operation, not an epistemic one: it refuses on what
    it cannot resolve or must not touch, never on what names the target.
    """


class DeletionTargetMissing(DeletionRefused):
    """The ref resolves to no record in this corpus."""


class DeletionKindExcluded(DeletionRefused):
    """The record's kind is excluded from every world-changing operation:
    act-reports, coordination records, and holdings observations.
    """


class BasisMissing(WriteRefused):
    """A `source` with no accepted external identifier, or a
    `dataset` with no content identity. Refused, never coerced to a curation
    `note` — a note is its own explicit add, and supplying the basis later is
    a second, separate mint. No title-and-year fallback exists to reach."""


class EligibilityUnmet(WriteRefused):
    """An inadmissible `assesses` edge — one whose run
    has no `observes` input carrying the `empirical-observation` facet. The
    cross-node predicate reads through the same corpus's read view."""


class ValidationRefused(WriteRefused):
    """A `nodes` document (or registry) validation failure, wrapped with the
    `nodes` exception as `__cause__` so no `nodes` error escapes raw."""


class CoordinationShapeRefused(ValidationRefused):
    """The write root's coordination pin does not admit this address family for the kind:
    an owner-free shared view needs a pin that declares it shared (coordination v4 or later),
    and a project-scoped one is revised through a write root on its original contract."""


class FacetPayloadRefused(ValidationRefused):
    """A schema-shaped facet payload violates its declared structural grammar."""


class FacetUndeclared(ScienceError):
    """A namespaced facet key on a record that the profile in force does not
    declare: the profile the derivation runs under is
    stale against the corpus. Prefix `facet-undeclared:`."""


class VerificationTargetMismatch(WriteRefused):
    """A published verification's `verifies` edge does not resolve to an
    assessment carrying the identity the verification names — before the
    intent, at `add` and at import.
    Equality of identity is the whole requirement: a second assessment record
    with the same identity is an equally valid target."""


class CollisionRefused(WriteRefused):
    """`assert_addable`'s corpus-side refusals — a uid held by another id, or
    an identity claim held by another uid — wrapped for the same reason.
    These never reach an executor."""


class ImportRefused(WriteRefused):
    """A whole import bundle refused before its payload transaction."""

    def __init__(
        self,
        message: str,
        *,
        member: str | None = None,
        cycle_edges: tuple[tuple[str, str], ...] = (),
        report_ref: str | None = None,
    ) -> None:
        super().__init__(message)
        self.member = member
        self.cycle_edges = cycle_edges
        self.report_ref = report_ref


@dataclass(frozen=True)
class PermitFact:
    """One side of a permit refusal: the family or the kind an act needed."""

    dimension: str  # "family" | "kind"
    name: str


@dataclass(frozen=True)
class PermitSummary:
    """A permit as plain data: sorted kinds, sorted act families, and whether
    kinds outside the route map are permitted through corpus-write."""

    kinds: tuple[str, ...]
    act_families: tuple[str, ...]
    ungoverned: bool


class PermitExceeded(WriteRefused):
    """An act named a family or a kind the bound permit does not hold. Raised before any effect; `requirement` and
    `capability` are the structured fields the refusal envelope carries."""

    def __init__(self, requirement: PermitFact, capability: PermitSummary) -> None:
        super().__init__(f"permit exceeded: {requirement.dimension} {requirement.name} is not permitted")
        self.requirement = requirement
        self.capability = capability


class ActorMismatch(WriteRefused):
    """A record names an actor other than the bound one — a retraction's
    facet, or a run closure's occurrence through the add path.
    Not a permit refusal: the permit may well cover the kind."""


class PortMismatch(WriteRefused):
    """A supplied operation port is bound to another root, authority or
    profile than the writer's. A
    foreign root's port would carry the intent and the report into another
    chain while this writer's corpus is what the operation reads."""


class SharingEvidenceDisagrees(WriteRefused):
    """A sharing act door's evidence disagrees with the root it acts on. Raised before any effect, on the first
    disagreeing field in the binding's order: `corpus`, `artifact`, `marker`,
    `world`, `view`. `claimed` is the evidence's value; `found` is the
    subject's, the root's or the carriers' (the comma-joined identities of the
    artifacts whose subject matched, or `none`)."""

    def __init__(self, field: str, claimed: str, found: str) -> None:
        super().__init__(f"sharing evidence {field} is {claimed!r}; the root holds {found!r}")
        self.field = field
        self.claimed = claimed
        self.found = found


class OriginCopyInvalid(WriteRefused):
    """A publication copy did not validate for origin confirmation."""

    def __init__(self, verdict: str) -> None:
        super().__init__(f"the origin copy did not validate: {verdict}")
        self.verdict = verdict


class PlanRefused(WriteRefused):
    """The operation seam's preflight refused the plan — shape, a reserved
    leaf, or the record ceiling — before any intent. Wraps the executor layer's `PlanRefusedError` so the
    dispatcher's one refusal handler sees a `WriteRefused`."""


class OperationPortMissing(WriteRefused):
    """An operation write was asked of a writer constructed without an
    operation port."""


class SessionRefused(ScienceError):
    """`open_attended_session` refused its configuration: a write root outside the configured
    roots, a mount set other than the configured roots, a root with no manifest,
    or no well-formed chain."""


ChainRole: TypeAlias = Literal["write root", "store root"]


class ChainClaimed(SessionRefused):
    """Another session on this host holds the chain: its write root or its
    store root. One session writes a chain at a time; the holder's `close()`,
    or its process's death, releases the claim."""

    def __init__(self, root: Path, role: ChainRole) -> None:
        super().__init__(f"{role} {root} is claimed by another session on this host")
        self.root = root
        self.role: ChainRole = role


class SessionClosed(ScienceError):
    """A method was called on a session after `close()`."""


class SessionProtocolError(ScienceError):
    """A close naming anything but the current invocation, an act by a writer
    or route whose invocation is not current, a store route or ledgered store
    call naming a missing or foreign store root, `seal()` on an attended
    session, or `seal()` / `close()` from inside an act's hold on the same
    thread. Unreachable through the dispatcher's lock; reaching it is a bug,
    never an outcome."""


class RunSessionRefused(ScienceError):
    """A run session refused an operation it never performs: a tree write
    (`operation == "tree-write"`). Refused before any intent or ledger effect;
    the session stays live."""

    def __init__(self, operation: str) -> None:
        super().__init__(f"a run session refuses {operation}")
        self.operation = operation


class SessionSealed(ScienceError):
    """A sealed run session refused an act, a phase, a claim or a selection.
    Deliberately not a `SessionClosed`: the session stays open, and
    `close_invocation`, `close` and the reads stay available."""


class SealTimeout(ScienceError):
    """`seal(timeout)` could not take the session lock in time: a hold begun
    before the seal is still running. The seal stays set; a later `seal()`
    retries the wait."""


class SealTipsUnavailable(ScienceError):
    """`seal()` could not name a written chain's tip: the detached read of
    `root` is not well-formed, or it carries a registration nothing has
    settled, or the engine refused to produce the read (`LogEvidenceRefused`,
    kept as `__cause__`). `reason` is `chain-absent`, `chain-malformed`,
    `chain-unreadable` or `pending`."""

    def __init__(self, root: Path, reason: str) -> None:
        super().__init__(f"{root}: the sealed tip is unavailable: {reason}")
        self.root = root
        self.reason = reason


class SessionLedgerFailed(ScienceError):
    """A ledger `write`, `flush` or `fsync` failed, or a store call that may
    have registered raised (`LedgerWriter.fail`); the session is terminal and
    appends nothing further."""


class LedgerMalformed(ScienceError):
    """The ledger reader refused a line."""


class BundleMemberHeld(ImportRefused):
    """A bundle member is already held or collides with local state."""


class AcquisitionBoundaryRefused(WriteRefused):
    """A declaration cannot coexist with a producer or lineage basis."""


class AcquisitionRefused(WriteRefused):
    """An acquisition request refused before its intent — the wrong root, no
    operation port, a store-less materialization, a malformed request — or at
    its close, when the report would name an observation no act published."""


class AuditRefused(WriteRefused):
    """An audit operation refused before its intent — no operation port, an
    observer or instrument that is empty or not canonically encodable."""


class RecheckRefused(WriteRefused):
    """A re-check operation refused before its intent — duplicate locations, a
    foreign store, the wrong root, no operation port, an observer or
    instrument the observation would refuse, a `standing` set at another
    location or for an unrequested one — or at its close, when the report would name an
    observation no act published."""


class StoreWriteRefused(ScienceError):
    """The store transaction of a managed `write` was refused before submission
    (a malformed path, an `objects/` path, or a store root that does not grant
    writability) or was a routine engine refusal (`applied == 0` and a
    `ProjectApprovalRefused`, `PreconditionRefused` or `PendingUnresolved` cause).
    Raised for that phase only; the intent append and the publication raise as
    themselves."""

    def __init__(self, location: str, detail: str) -> None:
        super().__init__(f"{location}: the store refused the write: {detail}")
        self.location = location
        self.detail = detail
