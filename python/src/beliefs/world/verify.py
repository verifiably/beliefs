"""Observer carriers, `LogReport`, and the single read-only log evaluator.

`evaluate_log` is the one read-only function that turns a chain view, an
observer set and a scanned surface into a `LogReport`, in four steps. It is
the entire judgment surface — `_audit_log`, `_restore_root` and
`_admit_arrival` are its only production callers, and no other path evaluates.
"""

from __future__ import annotations

import hashlib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING, Literal, TypeAlias, cast

from beliefs.corpus import Finding
from beliefs.errors import (
    EpochMalformed,
    MalformedRecord,
    ObserverCarrierInvalid,
)
from beliefs.tree import addressed_object_hex, object_path, parse_tree_file, tree_record_hex
from beliefs.world._log.replay import (
    NO_PREIMAGES,
    Preimages,
    _committed_registrations,
    _file_facts,
    held_states,
    replay,
    validate_history,
)
from beliefs.world._log.seam import (
    PresentedIdentity,
    PresentedManifest,
    PresentedWorldIds,
)
from beliefs.world.logmodel import (
    AbsentView,
    ChainView,
    DefectView,
    GenesisEntryView,
    MalformedView,
    WellFormedView,
)

if TYPE_CHECKING:  # pragma: no cover - the cycle below is real at run time
    from beliefs.intents.reduce import IntentQualification
    from beliefs.world.anchors import HeadArtifact, LogHeadRecord, Subject

__all__ = [
    "CHAIN_ABSENT",
    "ArtifactCarrier",
    "EpochCarrier",
    "LogReport",
    "ObserverCarrier",
    "ObserverSet",
    "Provenance",
    "RegistryCarrier",
    "evaluate_log",
]

# --- the observer carriers ------------------------------------
#
# `beliefs.world.anchors` imports this module for `LogSeam`, so the codecs and
# subjects it owns are reached **at call time, in the module form** — the same
# edge treatment `anchors` itself gives `beliefs.world.registry`. A name-form
# import in either direction would make one import order fail; the annotations
# below are strings (`from __future__ import annotations`) and resolve for a
# type checker through the `TYPE_CHECKING` block alone.

Provenance: TypeAlias = Literal["named-local", "supplied-export"]
"""The provenance discriminator: read from the world root under
verification, or held by the caller from outside it.

It is a member of every carrier and not only of the epoch arm, because the
eligibility rule the discriminator exists for (`world` accepts supplied-export
only) has to be answerable for whatever a caller supplied. A registry
record is `named-local` by construction — the registry it is read from is the
world root's own — and a head artifact is `supplied-export` by construction:
its bytes reached the caller's hands to be passed in at all.
"""

CHAIN_ABSENT = "chain-absent"
"""The finding code that says the chain view carried no durable claim.

A module-level constant because it is a **contract between two acts**: the
arrival causes derive from the report's fields, and this code is the whole of
what separates `chainless` (a `ReplicaOf` that did not carry its chain — always
refused) from a fresh chain nobody has anchored yet (admissible). The arrival
boundary imports this name rather than restating the string.
"""

_FACTORY_TOKEN = object()
"""The module-private witness that a carrier came through a factory.

Direct construction is unspellable outside this module: the token is the first
field of every carrier, it is not exported, and a carrier built without it
refuses. That is what makes "the factory fixes the provenance" a mechanism —
there is no parameter to mislabel and no constructor to go around.
"""


def _factory_built(token: object) -> None:
    if token is not _FACTORY_TOKEN:
        raise ObserverCarrierInvalid(
            "an observer carrier is built by its factory, which is what retains the validation evidence"
        )


def _carrier_provenance(observed: tuple[_ObservedAnchor, ...]) -> Provenance:
    """A carrier's provenance, read off the anchors it states.

    Derived rather than stored, because the eligibility rule reads the
    *anchor's* copy: a second field would be a second copy of one fact, and the
    one a reader could inspect would not be the one the verdict turned on. A
    carrier always states at least one anchor — an epoch states its world
    triple even where it covers no corpus — so there is always one to read.
    """
    return observed[0].provenance


@dataclass(frozen=True, slots=True)
class _ObservedAnchor:
    """One `(subject, genesis, head)` triple as some carrier states it.

    `provenance` and `carrier` travel with the triple rather than being looked
    up again: an epoch states many triples and the report's bound names each
    one with the custody it arrived under.
    """

    subject: Subject
    genesis: str
    head: str
    provenance: Provenance
    carrier: str


@dataclass(frozen=True, slots=True)
class RegistryCarrier:
    """A registry log-head record, grammar-checked on entry.

    Provenance is `named-local`: a record is read from the world root's own
    registry. That is never a limitation for the subjects a record can carry —
    a `world` subject is not in the record's union at all — and it
    is exactly right for a corpus subject, whose chain lives in a different
    root from the registry anchoring it.
    """

    _token: object
    record: LogHeadRecord
    observed: tuple[_ObservedAnchor, ...]

    def __post_init__(self) -> None:
        _factory_built(self._token)

    @property
    def provenance(self) -> Provenance:
        return _carrier_provenance(self.observed)

    @staticmethod
    def from_record(record: LogHeadRecord) -> RegistryCarrier:
        """The record arm: the grammar re-checked, then the anchor lifted.

        The record's own projection is decoded back through the codec rather
        than trusted: a dataclass whose fields were written past `__post_init__`
        (or a record from a decoder that is not this one) is exactly the carrier
        this check exists to refuse, and the round trip is the record's grammar
        by definition rather than a second statement of it.
        """
        from beliefs.world import anchors

        if type(record) is not anchors.LogHeadRecord:
            raise ObserverCarrierInvalid(f"a registry carrier holds a LogHeadRecord, not {type(record).__name__}")
        try:
            decoded = anchors.parse_log_head_record(anchors.log_head_projection(record))
        # The codec's own refusals and nothing wider: the projection raises
        # `TypeError` on a subject or origin outside its union and the parser
        # raises `ValueError` on every grammar failure.
        except (TypeError, ValueError) as caught:
            raise ObserverCarrierInvalid(f"the log-head record does not satisfy its grammar: {caught}") from caught
        if decoded != record:
            raise ObserverCarrierInvalid("the log-head record is not what its own projection decodes to")
        observed = (_ObservedAnchor(record.subject, record.genesis, record.head, "named-local", "registry-record"),)
        return RegistryCarrier(_FACTORY_TOKEN, record, observed)


@dataclass(frozen=True, slots=True)
class ArtifactCarrier:
    """An exported head artifact, codec-validated, its canonical bytes retained.

    Provenance is `supplied-export`: an artifact is a standalone file whose
    whole purpose is to leave the root it describes, and a caller who has its
    bytes to hand in is holding an exported copy. The bytes are kept because
    they, not the decoded value, are what a holder can be asked to show again.
    """

    _token: object
    artifact: HeadArtifact
    data: bytes
    observed: tuple[_ObservedAnchor, ...]

    def __post_init__(self) -> None:
        _factory_built(self._token)

    @property
    def provenance(self) -> Provenance:
        return _carrier_provenance(self.observed)

    @staticmethod
    def from_bytes(data: bytes) -> ArtifactCarrier:
        from beliefs.world import anchors

        try:
            artifact = anchors.decode_head_artifact(data)
        # `TypeError` for bytes that are not bytes, `ValueError` for everything
        # the codec refuses, including non-canonical encodings.
        except (TypeError, ValueError) as caught:
            raise ObserverCarrierInvalid(f"the head artifact does not decode: {caught}") from caught
        observed = (
            _ObservedAnchor(artifact.subject, artifact.genesis, artifact.head, "supplied-export", "head-artifact"),
        )
        return ArtifactCarrier(_FACTORY_TOKEN, artifact, data, observed)


@dataclass(frozen=True, slots=True)
class EpochCarrier:
    """An epoch's eleven members, revalidated against their packaging identity.

    The two factories differ in **which authority they read**, and each fixes
    its own provenance from that: `from_named_local` reads the world root's own
    epoch directory, `from_export` takes a copy the caller holds. Neither takes
    a provenance parameter, so there is nothing to mislabel.

    What a factory name cannot prove is custody. A caller may read the local
    members itself and hand them to `from_export`, so `supplied-export` is
    **caller-attested custody evidence** under the deferred holder protocol:
    nothing in this module learns which exported anchors actually survive
    outside the root they describe.

    **What is revalidated.** The member set is closed and the packaging
    identity is recomputed over every member's bytes — the whole eleven, which
    is why `from_export` takes the complete mapping — and the `anchors.yaml`
    member is parsed as the document an epoch fixes, because that is the member
    read here. The other ten are covered by the identity and are the epoch
    reader's to interpret; an observer carrier is not a second epoch opener.
    """

    _token: object
    packaging_identity: str
    members: Mapping[str, bytes]
    observed: tuple[_ObservedAnchor, ...]

    def __post_init__(self) -> None:
        _factory_built(self._token)

    @property
    def provenance(self) -> Provenance:
        return _carrier_provenance(self.observed)

    @staticmethod
    def from_named_local(epoch_root: Path) -> EpochCarrier:
        """The world root's own `epochs/<packaging identity>/`, read as a carrier.

        The directory's name is the identity it claims, so recomputing the
        identity over what it holds is a real check rather than a restatement of
        the path — `_locked_open_epoch`'s check, over a carrier the evaluator
        was handed instead of one an act opened.
        """
        from beliefs.world import epoch

        directory = Path(epoch_root)
        try:
            members = dict(epoch._carrier_members(directory))
        # `EpochMalformed` for a member set or member kind the layout refuses,
        # `OSError` for the directory that is missing or unreadable.
        except (EpochMalformed, OSError) as caught:
            raise ObserverCarrierInvalid(f"{directory}: the epoch members do not read: {caught}") from caught
        return _epoch_carrier(members, directory.name, "named-local")

    @staticmethod
    def from_export(members: Mapping[str, bytes], packaging_identity: str) -> EpochCarrier:
        """A supplied epoch copy: the complete member mapping and the identity
        it claims, revalidated against each other."""
        if not isinstance(members, Mapping):
            raise ObserverCarrierInvalid("an exported epoch is supplied as a complete member mapping")
        return _epoch_carrier(dict(members), packaging_identity, "supplied-export")


def _epoch_carrier(members: dict[str, bytes], packaging_identity: str, provenance: Provenance) -> EpochCarrier:
    """The revalidation both epoch factories share, and the anchors it lifts."""
    from beliefs.world import anchors, epoch

    if set(members) != set(epoch.EPOCH_MEMBERS) or any(type(content) is not bytes for content in members.values()):
        raise ObserverCarrierInvalid(
            f"{packaging_identity}: the member set is not the closed epoch layout {sorted(epoch.EPOCH_MEMBERS)}"
        )
    recomputed = epoch.packaging_identity_of(members)
    if recomputed != packaging_identity:
        raise ObserverCarrierInvalid(
            f"{packaging_identity}: the members recompute the packaging identity {recomputed}, "
            "so they are not the epoch this carrier claims"
        )
    try:
        document = epoch._parse_member(packaging_identity, "anchors.yaml", members["anchors.yaml"])
        world = epoch._anchor(cast("Mapping[object, object]", document["world"]))
        observed = tuple(
            _ObservedAnchor(
                anchors.CorpusSubject(triple.subject),
                triple.genesis_digest,
                triple.head_digest,
                provenance,
                f"epoch:{packaging_identity}",
            )
            for triple in epoch._corpus_anchors(document)
        ) + (
            _ObservedAnchor(
                anchors.WorldSubject(world.subject),
                world.genesis_digest,
                world.head_digest,
                provenance,
                f"epoch:{packaging_identity}",
            ),
        )
    # `_parse_member` wraps every shape failure as `EpochMalformed`, and the
    # subject constructors raise `ValueError` on an anchor subject that is not
    # an identity. Nothing between them raises anything else: the member's
    # closed-document check has already run when the triples are lifted.
    except (EpochMalformed, ValueError) as caught:
        raise ObserverCarrierInvalid(
            f"{packaging_identity}: the anchors member is not the triples an epoch fixes: {caught}"
        ) from caught
    return EpochCarrier(_FACTORY_TOKEN, packaging_identity, MappingProxyType(members), observed)


ObserverCarrier: TypeAlias = RegistryCarrier | EpochCarrier | ArtifactCarrier


@dataclass(frozen=True, slots=True)
class ObserverSet:
    """The explicit observer set. Nothing is searched for.

    A member that is not a carrier is a `TypeError` and not
    `ObserverCarrierInvalid`: the carriers in a set have already validated (a
    factory is the only way to hold one), so the remaining failure is a caller
    passing something that was never a carrier at all.
    """

    carriers: tuple[ObserverCarrier, ...]

    def __post_init__(self) -> None:
        if type(self.carriers) is not tuple:
            raise TypeError("an observer set holds an exact tuple of carriers")
        for carrier in self.carriers:
            if type(carrier) not in {RegistryCarrier, EpochCarrier, ArtifactCarrier}:
                raise TypeError(f"{type(carrier).__name__} is not an observer carrier")


# --- the report -----------------------------------------------


@dataclass(frozen=True, slots=True)
class LogReport:
    """One frozen verdict, and everything the verdict was reached over.

    `outcome` is the only judgment: no error doubles as an outcome and no
    outcome doubles as an error. `anchored_through` is the maximal anchored
    head by chain ancestry — never by record order — and `unanchored_tail` is
    the residue after it, which is the whole chain where nothing anchors it.
    `qualification` carries one total row per intent in chain order.
    `observer_bound` names every anchor the subject filter and the
    eligibility rule admitted, with its provenance, and is never discarded.
    """

    outcome: Literal["validated", "refuted", "unresolvable", "malformed"]
    anchored_through: str | None
    unanchored_tail: tuple[str, ...]
    pending: tuple[tuple[str, str], ...]
    qualification: tuple[IntentQualification, ...]
    observer_bound: tuple[str, ...]
    findings: tuple[Finding, ...]


def _report(
    outcome: Literal["validated", "refuted", "unresolvable", "malformed"],
    *,
    anchored_through: str | None = None,
    unanchored_tail: tuple[str, ...] = (),
    pending: tuple[tuple[str, str], ...] = (),
    qualification: tuple[IntentQualification, ...] = (),
    bound: tuple[str, ...] = (),
    findings: tuple[Finding, ...] = (),
    qual_findings: tuple[Finding, ...] = (),
) -> LogReport:
    return LogReport(
        outcome,
        anchored_through,
        unanchored_tail,
        pending,
        qualification,
        bound,
        findings + qual_findings,
    )


# --- the evaluator --------------------------------------------


def _store_replay_surface(
    view: WellFormedView,
    disk: tuple[tuple[str, object], ...],
    file_facts: Mapping[str, tuple[str, int]],
) -> tuple[tuple[str, object], ...]:
    """Every historical claim stays strict. Only whole unclaimed objects are outside replay."""
    claimed = {path for path, _ in view.genesis.baseline}
    for registration in _committed_registrations(view):
        claimed.update(path for path, _ in registration.initial)
        claimed.update(path for path, _ in registration.final)

    compared: list[tuple[str, object]] = []
    for path, state in disk:
        hex_ = addressed_object_hex(path)
        facts = file_facts.get(path)
        if path in claimed or hex_ is None or facts is None or facts[0] != f"sha256:{hex_}":
            compared.append((path, state))
    return tuple(compared)


def _unheld_objects(hex_: str, data: bytes | None, file_facts: Mapping[str, tuple[str, int]]) -> tuple[str, ...]:
    digest = f"sha256:{hex_}"
    tree_path = object_path(digest)
    if data is None or file_facts.get(tree_path) != (digest, len(data)) or hashlib.sha256(data).hexdigest() != hex_:
        return (tree_path,)
    try:
        tree = parse_tree_file(data)
    except MalformedRecord:
        return (tree_path,)
    return tuple(
        dict.fromkeys(
            path
            for member in tree.members
            if file_facts.get(path := object_path(member.digest)) != (member.digest, member.size)
        )
    )


def _held_tree_records(
    view: WellFormedView, state_facts: Callable[[object], tuple[tuple[str, str], ...]]
) -> tuple[tuple[str, str], ...]:
    return tuple(
        (record, hex_)
        for record, state in sorted(held_states(view).items())
        if (hex_ := tree_record_hex(record)) is not None and _file_facts(state, state_facts) is not None
    )


def _unheld_tree_findings(
    view: WellFormedView,
    records: Mapping[str, bytes],
    file_facts: Mapping[str, tuple[str, int]],
    state_facts: Callable[[object], tuple[tuple[str, str], ...]],
) -> tuple[Finding, ...]:
    findings: list[Finding] = []
    for record, hex_ in _held_tree_records(view, state_facts):
        for path in _unheld_objects(hex_, records.get(record), file_facts):
            findings.append(Finding("error", "tree-unheld", record, path, f"{record} could not establish {path}"))
    return tuple(findings)


def evaluate_log(
    subject: Subject,
    view: ChainView,
    observers: ObserverSet,
    disk: tuple[tuple[str, object], ...],
    records: tuple[tuple[str, bytes], ...],
    presented: PresentedIdentity | None,
    absent_state: object,
    state_facts: Callable[[object], tuple[tuple[str, str], ...]],
    history: Mapping[str, bytes] | None = None,
    preimages: Preimages = NO_PREIMAGES,
) -> LogReport:
    """The one read-only judgment surface: four steps, four outcomes.

    Audit and arrival both call this and no third path evaluates. Nothing is
    searched for: the chain view, the observer set, the scanned surface and the
    presented identity are all supplied, and the act neither opens a root nor
    mints anything.

    **Before the precedence**, one refusal that is not a judgment. A `history`
    that does not validate refuses the act outright — corrupt evidence
    is never silently ignored, and the refusal comes before any outcome is
    produced, so a malformed chain does not get to answer first. Store
    subjects are judged like the other two kinds.

    **Then the four steps, in order, so no state earns two outcomes:**

    1. **Structure.** A malformed chain is `malformed`, stopping with the
       defect named; an absent chain skips to step 2; a present chain's genesis
       form is validated *now* — the Science payload for the subject's kind and
       the empty baseline a non-fork genesis requires. A valid world genesis naming a
       different `world_id` is the subject mismatch instead, never malformed.
    2. **Anchors.** The subject filter runs first and alone — the presented
       identity never admits or discards an anchor — then the eligibility rule
       (a world subject accepts supplied-export carriers only). Per bound
       anchor: a wholly absent chain refutes (removal); a genesis the chain does
       not share refutes (replacement); a head the chain's ancestry cannot reach
       refutes, and so does a pair the chain cannot order. A reachable old
       anchor never hides a missing newer one, because every bound anchor is
       checked. An empty bound set is `unresolvable`, replay not reached.
    3. **Pending.** Any pending registration is `unresolvable`, replay not
       reached, never inferred from disk.
    4. **Replay.** Any disagreement refutes; otherwise `validated`, with the
       unanchored tail stated.

       `preimages` is the audit's evidence for the policy pass;
       every other caller supplies none.

    **Subject-mismatch findings** compare the presented identity and the
    genesis against the selected subject. They are findings in every outcome —
    including `validated`, since a cooperatively logged identity rewrite
    replays consistently — and they never filter anchors. Turning one
    into a refusal is the arrival boundary's act, not this function's.

    A `LogEvidenceRefused` raised by a seam call the caller made before this
    one is outside every precedence and never reaches here as an outcome.
    """
    if history is not None:
        validate_history(history)
    kind = _subject_kind(subject)
    if type(observers) is not ObserverSet:
        raise TypeError("observers is an ObserverSet, which is the whole of what the evaluator may consult")
    if type(disk) is not tuple:
        raise TypeError("disk is the captured surface as a tuple of (path, state) pairs")
    if type(records) is not tuple:
        raise TypeError("records is the captured published-record surface as a tuple of (path, payload) pairs")
    if not callable(state_facts):
        raise TypeError("state_facts is the seam's engine-owned state codec")

    bound, ineligible = _bound_anchors(subject, observers, kind)
    labels = tuple(_bound_entry(anchor) for anchor in bound)
    findings = list(_presented_findings(subject, kind, presented)) + list(ineligible)

    # Step 1 — structure.
    if type(view) is MalformedView:
        return _report("malformed", bound=labels, findings=tuple(findings) + (_defect_finding(view.defect),))
    if type(view) is AbsentView:
        # No genesis to validate and no entries to reach: an absent chain is
        # decided wholly at step 2, by whether anything anchored it.
        if bound:
            return _report("refuted", bound=labels, findings=tuple(findings) + _absence_findings(bound))
        return _report(
            "unresolvable",
            bound=(),
            findings=tuple(findings) + (_chainless_finding(), _unanchored_finding(subject)),
        )
    if type(view) is not WellFormedView:
        raise TypeError(f"{type(view).__name__} is not a chain view")

    from beliefs.intents.reduce import qualify_chain

    qualification, qual_findings = qualify_chain(
        view.entries,
        dict(records),
        state_facts=state_facts,
    )
    defect, genesis_identity = _genesis_form(kind, view.genesis)
    if defect is not None:
        # Qualification is carried even here: a chain the engine linearized
        # has intents whatever its genesis payload says. A `MalformedView`
        # carries none because it exposes no entries.
        return _report(
            "malformed",
            qualification=qualification,
            bound=labels,
            findings=tuple(findings) + (defect,),
            qual_findings=qual_findings,
        )
    findings.extend(_genesis_findings(subject, kind, genesis_identity))

    pending = view.pending
    digests = tuple(entry.digest for entry in view.entries)
    positions = {digest: index for index, digest in enumerate(digests)}

    # Step 2 — anchors.
    if not bound:
        return _report(
            "unresolvable",
            unanchored_tail=digests,
            pending=pending,
            qualification=qualification,
            findings=tuple(findings) + (_unanchored_finding(subject),),
            qual_findings=qual_findings,
        )
    anchored_through, tail = _extent(bound, view.genesis.digest, positions, digests)
    refutations = _anchor_refutations(bound, view.genesis.digest, positions)
    if refutations:
        return _report(
            "refuted",
            anchored_through=anchored_through,
            unanchored_tail=tail,
            pending=pending,
            qualification=qualification,
            bound=labels,
            findings=tuple(findings) + refutations,
            qual_findings=qual_findings,
        )

    # Step 3 — pending.
    if pending:
        return _report(
            "unresolvable",
            anchored_through=anchored_through,
            unanchored_tail=tail,
            pending=pending,
            qualification=qualification,
            bound=labels,
            findings=tuple(findings) + tuple(_pending_finding(txid, digest) for txid, digest in pending),
            qual_findings=qual_findings,
        )

    # Step 4 — replay, plus availability of trees held by a store.
    replay_disk = disk
    tree_findings: tuple[Finding, ...] = ()
    if kind == "store":
        file_facts = {
            path: facts
            for path, state in disk
            if addressed_object_hex(path) is not None and (facts := _file_facts(state, state_facts)) is not None
        }
        replay_disk = _store_replay_surface(view, disk, file_facts)
        tree_findings = _unheld_tree_findings(view, dict(records), file_facts, state_facts)
    result = replay(view, replay_disk, absent_state, history, state_facts=state_facts, preimages=preimages)
    findings.extend(result.findings)
    findings.extend(_disagreement_finding(disagreement) for disagreement in result.disagreements)
    findings.extend(tree_findings)
    return _report(
        "refuted" if result.refuted or tree_findings else "validated",
        anchored_through=anchored_through,
        unanchored_tail=tail,
        pending=pending,
        qualification=qualification,
        bound=labels,
        findings=tuple(findings),
        qual_findings=qual_findings,
    )


SubjectKind: TypeAlias = Literal["corpus", "world", "store"]


def _subject_kind(subject: Subject) -> SubjectKind:
    from beliefs.world import anchors

    if type(subject) is anchors.CorpusSubject:
        return "corpus"
    if type(subject) is anchors.WorldSubject:
        return "world"
    if type(subject) is anchors.StoreSubject:
        return "store"
    raise TypeError(f"{type(subject).__name__} is not a verification subject")


def _subject_label(subject: Subject) -> str:
    from beliefs.world import anchors

    if type(subject) is anchors.CorpusSubject:
        return f"corpus:{subject.corpus_id}"
    if type(subject) is anchors.WorldSubject:
        return f"world:{subject.world_id}"
    if type(subject) is anchors.StoreSubject:
        return f"store:{subject.store_id}"
    raise TypeError(f"{type(subject).__name__} is not a verification subject")


def _bound_anchors(
    subject: Subject, observers: ObserverSet, kind: SubjectKind
) -> tuple[tuple[_ObservedAnchor, ...], tuple[Finding, ...]]:
    """The two anchor admissions, in their fixed order.

    **The subject filter is first and it is the sole filter**: an anchor for
    another subject is not this subject's evidence, and since every corpus
    chain shares the identical genesis digest a filter that looked at
    genesis would pool two corpora's anchors into one comparison.

    **Then eligibility**, which is about custody rather than about the bytes: a
    world subject accepts `supplied-export` carriers only, because an epoch
    copy or artifact that never left the world root anchors nothing about that
    root. Identical epoch bytes, different eligibility. An excluded
    carrier is reported as a finding rather than dropped in silence — a caller
    who supplied evidence is told why it bound nothing.
    """
    bound: list[_ObservedAnchor] = []
    ineligible: list[Finding] = []
    for carrier in observers.carriers:
        for anchor in carrier.observed:
            if anchor.subject != subject:
                continue
            if kind == "world" and anchor.provenance != "supplied-export":
                ineligible.append(
                    Finding(
                        severity="warning",
                        code="observer-ineligible",
                        ref=anchor.carrier,
                        detail=f"provenance={anchor.provenance} head={anchor.head}",
                        message="a world subject accepts supplied-export carriers only: a copy that never left "
                        "the world root anchors nothing about it",
                    )
                )
                continue
            bound.append(anchor)
    return tuple(bound), tuple(ineligible)


_CUSTODY: Mapping[Provenance, str] = MappingProxyType(
    {"named-local": "read-from-root", "supplied-export": "caller-attested"}
)
"""What each provenance is *evidence of*, stated in the bound itself.

A factory fixes the discriminator from the authority it read, but a factory
name cannot prove custody: a caller may read the local epoch members itself and
hand them to `from_export`. So `supplied-export` is caller-attested evidence
under the deferred holder protocol — nothing in this module learns which
exported anchors survive outside the root they describe — while `named-local`
is a read this module performed. A reader of the bound is told which of the two
they are holding.
"""


def _bound_entry(anchor: _ObservedAnchor) -> str:
    return (
        f"{anchor.carrier} provenance={anchor.provenance} custody={_CUSTODY[anchor.provenance]} "
        f"subject={_subject_label(anchor.subject)} genesis={anchor.genesis} head={anchor.head}"
    )


def _defect_finding(defect: DefectView) -> Finding:
    """The malformed exit's one finding: the engine's own defect, named.

    `subject` is `None` for exactly one defect kind — a chain with zero or
    several geneses has no single offending entry — and the reference reads
    `chain` there rather than inventing a digest.
    """
    return Finding(
        severity="error",
        code="chain-malformed",
        ref=defect.subject if defect.subject is not None else "chain",
        detail=f"kind={defect.kind}",
        message=defect.detail,
    )


def _genesis_defect(genesis: GenesisEntryView, reason: str) -> Finding:
    return Finding(
        severity="error",
        code="genesis-form-invalid",
        ref="genesis",
        detail=f"digest={genesis.digest}",
        message=reason,
    )


def _genesis_form(kind: SubjectKind, genesis: GenesisEntryView) -> tuple[Finding | None, str | None]:
    """Genesis-form validation: the defect, and the named identity.

    Returns `(None, identity)` for a well-formed genesis — the world or store
    id the payload names, which the subject-mismatch check then compares
    against the selected subject, and `None` for a corpus genesis, whose
    payload carries no identity at all.

    **The form itself is `anchors`'** (`parse_corpus_genesis`,
    `parse_world_genesis`), which is also what the export act's subject binding
    reads. One predicate, two consequences: a refusal there, a finding here.
    What is this step's own is the *consequence* — a malformed genesis is an
    outcome, never an exception — and the empty-baseline rule, which is a fact
    about the chain's first entry rather than about its payload.

    A world genesis naming *another* well-formed world is not a defect here on
    purpose: it is the mismatch, and calling it malformed would report a
    lifecycle fact as structural damage — and would make the audit of exactly
    the world `open_world` refuses report the wrong thing.
    """
    from beliefs.world import anchors

    identity: str | None = None
    forked = False
    try:
        if kind == "corpus":
            forked = anchors.parse_corpus_genesis(genesis.payload) is not None
        elif kind == "store":
            identity, forked_from = anchors.parse_store_genesis(genesis.payload)
            forked = forked_from is not None
        else:
            identity = anchors.parse_world_genesis(genesis.payload)
    except ValueError as caught:
        return _genesis_defect(genesis, str(caught)), None
    if genesis.baseline != () and not forked:
        return _genesis_defect(
            genesis,
            "a non-fork genesis baseline is empty: the Science initializers register the empty surface, and only "
            "a fork genesis — whose payload states forked_from — registers the destination surface it copied",
        ), None
    return None, identity


def _mismatch(source: str, claimed: str, subject: Subject) -> Finding:
    return Finding(
        severity="error",
        code="subject-mismatch",
        ref=source,
        detail=f"claims={claimed} subject={_subject_label(subject)}",
        message="the identity this root presents is not the subject the verification selected",
    )


def _presented_findings(
    subject: Subject, kind: SubjectKind, presented: PresentedIdentity | None
) -> tuple[Finding, ...]:
    """The mismatch, on the side of it the chain cannot answer.

    A state fingerprint proves what happened to a surface, never which corpus
    or world the operator believes they hold, so the claim is compared as an
    explicit input. `None` is "no claim was supplied", which is not agreement
    and not disagreement: an arrival always supplies one, and an audit over a
    root whose manifest could not be read has nothing to compare.

    A mirror that is absent is left to replay, which sees `world.yaml` missing
    from a claimed surface as a head disagreement — a missing file is not a
    disagreeing claim, and reporting it here as one would say a root claimed
    something it never claimed.
    """
    if presented is None:
        return ()
    if kind == "store":
        raise TypeError("a store subject presents no identity: nothing but its genesis names one")
    if kind == "corpus":
        if type(presented) is not PresentedManifest:
            raise TypeError("a corpus subject's presented identity is a PresentedManifest")
        if presented.corpus_id != subject.corpus_id:  # pyright: ignore[reportAttributeAccessIssue]
            return (_mismatch("manifest", presented.corpus_id, subject),)
        return ()
    if type(presented) is not PresentedWorldIds:
        raise TypeError("a world subject's presented identity is a PresentedWorldIds")
    world_id: str = subject.world_id  # pyright: ignore[reportAttributeAccessIssue]
    findings: list[Finding] = []
    if presented.configured != world_id:
        findings.append(_mismatch("configured", presented.configured, subject))
    if presented.mirrored is not None and presented.mirrored != world_id:
        findings.append(_mismatch("mirror", presented.mirrored, subject))
    return tuple(findings)


def _genesis_findings(subject: Subject, kind: SubjectKind, genesis_identity: str | None) -> tuple[Finding, ...]:
    """The genesis half of the comparison. The corpus genesis names nobody,
    so there is nothing to compare there; world and store geneses each
    name their own id and compare against the selected subject."""
    if genesis_identity is None or kind == "corpus":
        return ()
    selected = (
        subject.store_id if kind == "store" else subject.world_id  # pyright: ignore[reportAttributeAccessIssue]
    )
    if genesis_identity == selected:
        return ()
    return (_mismatch("genesis", genesis_identity, subject),)


def _absence_findings(bound: tuple[_ObservedAnchor, ...]) -> tuple[Finding, ...]:
    return tuple(
        Finding(
            severity="error",
            code="anchor-chain-absent",
            ref=anchor.head,
            detail=f"carrier={anchor.carrier} provenance={anchor.provenance}",
            message="an anchor states a head for a chain that is wholly absent: the removal the anchor makes evident",
        )
        for anchor in bound
    )


def _unanchored_finding(subject: Subject) -> Finding:
    return Finding(
        severity="warning",
        code="unanchored",
        ref=_subject_label(subject),
        detail="bound=0",
        message="no supplied observer anchors this subject, so nothing binds this chain and replay is not reached",
    )


def _chainless_finding() -> Finding:
    """The absent chain, stated as a fact of the report rather than left to the
    caller's own copy of the view.

    the arrival causes derive from the report's fields, and `chainless` — a
    `ReplicaOf` that did not carry its chain — is otherwise indistinguishable
    in a report from a fresh chain nobody has anchored yet. Those two are
    admissible and refused respectively, so the difference has to be readable
    here.
    """
    return Finding(
        severity="warning",
        code=CHAIN_ABSENT,
        ref="chain",
        detail="",
        message="no durable chain claim: the chain directory is absent, or present and empty",
    )


def _pending_finding(txid: str, digest: str) -> Finding:
    return Finding(
        severity="warning",
        code="pending-unresolved",
        ref=txid,
        detail=f"entry={digest}",
        message="a registration nothing has settled: registered-mode inspection has already run recovery, so a "
        "surviving pending registration is evidence-starved by construction",
    )


def _disagreement_finding(disagreement: str) -> Finding:
    return Finding(
        severity="error",
        code="replay-disagreement",
        ref=disagreement,
        detail="",
        message="the timeline and the surface disagree",
    )


def _anchor_refutations(
    bound: tuple[_ObservedAnchor, ...], chain_genesis: str, positions: Mapping[str, int]
) -> tuple[Finding, ...]:
    """The three refutations over a present, well-formed chain.

    Every bound anchor is checked, never only the maximal one: a reachable old
    anchor never hides a missing newer one.

    **Genesis, then ancestry, scoped by `(subject, genesis_digest)`**.
    For a world subject and for a future fork genesis the genesis comparison is
    the replacement arm; for a corpus subject it can never fire, because the
    corpus genesis is a constant — a replaced corpus chain is caught one line
    below, as an anchored head its ancestry cannot reach.

    **Incomparability** is the pair statement of the same fact, and it is
    reported only over pairs where *both* heads are unplaced. The chain's
    entries are a linearization, so any two heads it can place are ordered by
    it, and a placed head against an unplaced one is already said in full by
    the unreachability finding — pairing the two would emit one derived finding
    per surviving anchor and bury the fault that was found. Two unplaced heads
    are the pair that says something more: two claimed heads of one subject
    that no single chain here carries.
    """
    findings: list[Finding] = []
    unplaced: list[_ObservedAnchor] = []
    for anchor in bound:
        if anchor.genesis != chain_genesis:
            unplaced.append(anchor)
            findings.append(
                Finding(
                    severity="error",
                    code="anchor-genesis-mismatch",
                    ref=anchor.head,
                    detail=f"anchor={anchor.genesis} chain={chain_genesis}",
                    message="an anchor states a head under another genesis: the chain here is a replacement, not "
                    "the one that was anchored",
                )
            )
        elif anchor.head not in positions:
            unplaced.append(anchor)
            findings.append(
                Finding(
                    severity="error",
                    code="anchor-unreachable",
                    ref=anchor.head,
                    detail=f"carrier={anchor.carrier} provenance={anchor.provenance}",
                    message="an anchored head is not reachable by this chain's ancestry",
                )
            )
    reported: set[tuple[str, str]] = set()
    for anchor in unplaced:
        for other in unplaced:
            if other.head == anchor.head:
                continue
            pair = (anchor.head, other.head) if anchor.head < other.head else (other.head, anchor.head)
            if pair in reported:
                continue
            reported.add(pair)
            findings.append(
                Finding(
                    severity="error",
                    code="anchors-incomparable",
                    ref=pair[0],
                    detail=f"other={pair[1]}",
                    message="two anchors state heads this chain's ancestry cannot order against each other",
                )
            )
    return tuple(findings)


def _extent(
    bound: tuple[_ObservedAnchor, ...],
    chain_genesis: str,
    positions: Mapping[str, int],
    digests: tuple[str, ...],
) -> tuple[str | None, tuple[str, ...]]:
    """The maximal anchored head by ancestry, and the residue after it.

    Maximality is chain position and never record order — records are immutable
    and unordered. Where no bound anchor is placed at all the extent is
    the whole chain, which is the same statement `unanchored_tail` makes for a
    chain nothing anchors.
    """
    placed = [
        positions[anchor.head] for anchor in bound if anchor.genesis == chain_genesis and anchor.head in positions
    ]
    if not placed:
        return None, digests
    top = max(placed)
    return digests[top], digests[top + 1 :]
