"""The stored shape of a Science record — facet keys, relation predicates, and
the semantic hash over them.

Cuts 1–3 built the **values**: assessments, runs, datasets, verifications,
declarations. This module is the one place that says how such a value sits in a
`nodes` document, and how it is read back out of one. Two readers of the same
store disagreeing about which facet carries a run's spec is a corpus with two
meanings, so the mapping is code in one module rather than convention repeated
at each call site.

**Facet keys are unnamespaced.** They are declared by the base contract and
compiled, not named in code or owned by a domain contract; `empirical-observation` is the one the eligibility
predicate
turns on.

**Relation predicates are the kernel's closed signatures**, and the role-typed
inputs are stored as relations rather than as facet payload: they are edges the
substrate already resolves, and duplicating them inside a facet would create a
second answer to *what did this run observe*.

Two positions genuinely carry the same ref twice, and it is worth saying why
rather than tidying it away. An assessment's `assesses` and `produced_by` edges
are what the substrate resolves and what the kernel makes the guarantee out of;
its facet's `proposition` and `run` fields are what `(spec, run, proposition)`
digests. The builders below write both from one argument, so nothing this module
mints can disagree with itself; a raw write that makes them disagree is an
untrusted import, subject to the same stated bound as every other one.

**The semantic hash covers a fixed set of facets per kind, declared by the base
contract and compiled.** A
stored `covers` list would be data an untrusted writer could shorten, which is a
hash that certifies whatever it was pointed at. What is stored is the digest
alone; the coverage is `COVERED_FACETS`, and the projection records which
covered facets are **present**, so adding a governed facet to a stored node
without restamping is a disagreement rather than a silent extension.

**A governed kind must carry a stamp; a prose kind never has to**. `SEMANTIC_DOMAINS` already
partitions the corpus: a kind with a semantic domain is minted stamped by the
boundary without exception, so an unstamped stored record of such a kind is a
raw write that skipped even self-stamping — statically detectable, and refused
(`semantic-hash-missing`) rather than admitted as the cheapest forgery. Kinds
with no semantic domain — every hand-authored prose node — carry no stamp
obligation. The recorded-history bound is unchanged and
covers exactly what it says: fields and stamp moved *together* are undetectable.
"""

from __future__ import annotations

import copy
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from decimal import Decimal
from types import MappingProxyType
from typing import TYPE_CHECKING, Any, cast, final

from nodes.core.node import Node
from nodes.core.relations import Relation

from beliefs import identifiers
from beliefs import report as report_values
from beliefs import source as source_basis_projection
from beliefs.assessment_payload import CurvePoint, Uncertainty, payload_from_projection
from beliefs.classification_rule import ClassificationRule, rule_identity, rule_projection
from beliefs.dataset import DatasetDeclaration, dataset_address, declaration_from_facet
from beliefs.dataset_overlap import DatasetOverlap, dataset_overlap_from_facet
from beliefs.dependencies import FrozenAssessmentDependency, HeldRecords
from beliefs.errors import (
    BasisMissing,
    CanonicalTextRefused,
    ClaimError,
    DecodeError,
    EstimandError,
    HistoryDisagreement,
    IdentifierMalformed,
    IdentityError,
    LoneSurrogate,
    MalformedRecord,
    PreGrammarAssessment,
    ProfileError,
)
from beliefs.holdings.records import (
    HOLDINGS_OBSERVATION_KIND,
    Absent,
    Found,
    HoldingsObservation,
    Incomplete,
    StoreLocator,
    StoreTreeLocator,
    UrlLocator,
)
from beliefs.identity import v1
from beliefs.permit import require_actor
from beliefs.procedure import Procedure, procedure_identity, procedure_projection
from beliefs.profile import ProfileSpec, shipped_base
from beliefs.proxy_model import ProxyModel, proxy_identity, proxy_projection
from beliefs.record import ASSESSMENT_DOMAIN, AssessmentValue
from beliefs.referent_mapping import ReferentMapping, mapping_identity, mapping_projection
from beliefs.register import REGISTER_FACET, AssumptionsRegister, register_identity, register_projection
from beliefs.reservation import (
    ExposureEvent,
    ReservationAssignment,
    exposure_event_from_facet,
    reservation_assignment_from_facet,
)
from beliefs.sealed import sealed
from beliefs.source_assertion import SourceAssertion, source_assertion_from_stored
from beliefs.spec import FrozenSpec, frozen_projection, restore
from beliefs.target import AssessedTarget, Standing, target_from_projection
from beliefs.verification import Verification

if TYPE_CHECKING:  # the runtime import is local to each function, to avoid a load-time cycle
    from beliefs.composite import Composite, CompositeFacet

__all__ = [
    "ACCEPTED_EXTERNAL_IDENTIFIERS",
    "ANALYSIS_SPEC_FACET",
    "APPLIES",
    "ASSESSMENT_FACET",
    "ATTESTED_BY",
    "COMPOSES",
    "COMPOSITE_FACET",
    "CONCERNS",
    "CONSIDERS",
    "COORDINATION_FACET",
    "COREFERENCE_ATTESTATION_DOMAIN",
    "COREFERENCE_ATTESTATION_FACET",
    "COREFERENCE_ENDPOINT_KINDS",
    "COVERED_FACETS",
    "DATASET_FACET",
    "DISPLAY_FACET",
    "EMPIRICAL_OBSERVATION_FACET",
    "EVIDENCED_BY",
    "EXPOSES",
    "EXPOSURE_EVENT_FACET",
    "FLAGS",
    "GROUNDED_IN",
    "HOLDINGS_OBSERVATION_FACET",
    "IDENTIFIER_CORRECTION_FACET",
    "LINEAGE_BASIS_FACET",
    "PROPOSITION_FACET",
    "PROSE_KINDS",
    "REPORTS",
    "RESERVATION_ASSIGNMENT_FACET",
    "RETRACTION_FACET",
    "RETRACTION_REASONS",
    "RETRACTS",
    "RUN_FACET",
    "SEMANTIC_DOMAINS",
    "SEMANTIC_IDENTITY_FACET",
    "SOURCE_ASSERTION_FACET",
    "SOURCE_FACET",
    "SUCCEEDED_BY",
    "SUPERSEDES",
    "VERIFICATION_FACET",
    "WORLD_KINDS",
    "WORLD_RELATIONS",
    "AssessmentRef",
    "CoreferenceAttestation",
    "IdentifierCorrection",
    "NodeTarget",
    "RouteTarget",
    "act_report_facet",
    "act_report_node",
    "analysis_spec_node",
    "analysis_spec_value",
    "assessment_reference",
    "assessment_value",
    "assumptions_register_node",
    "check_overlap_endpoint",
    "classification_rule_node",
    "composite_node",
    "composite_value",
    "coreference_attestation_node",
    "coreference_attestation_value",
    "dataset_address_of",
    "dataset_declaration",
    "dataset_overlap_node",
    "dataset_overlap_value",
    "display_facet_malformed",
    "display_statement",
    "exposure_event_node",
    "exposure_event_relations",
    "exposure_event_value",
    "external_identifiers",
    "frozen_assessment_dependency",
    "governed_node",
    "held_source_addresses",
    "holdings_observation_node",
    "holdings_observation_value",
    "identifier_corrections",
    "is_empirical_observation",
    "lineage_basis",
    "local_id",
    "procedure_node",
    "proxy_model_node",
    "recompute_semantic_hash",
    "reconcile_correction_histories",
    "referent_mapping_node",
    "reservation_assignment_node",
    "reservation_assignment_relations",
    "reservation_assignment_value",
    "retraction_node",
    "run_spec",
    "semantic_hash_disagrees",
    "semantic_hash_missing",
    "semantic_projection",
    "source_address_of",
    "source_assertion_node",
    "source_assertion_value",
    "source_basis",
    "stamp_semantic_identity",
    "stored_semantic_hash",
    "typed_ref",
    "union_lineage_bases",
    "used_facet_namespaces",
    "validate_lineage_basis",
    "validate_source_history",
    "validate_source_identifiers",
    "verification_derivation",
    "verification_value",
]

# --- the facet vocabulary ----------------------------------------------------

SEMANTIC_IDENTITY_FACET = "semantic-identity"
EMPIRICAL_OBSERVATION_FACET = "empirical-observation"
PROPOSITION_FACET = "proposition"
SOURCE_ASSERTION_FACET = "source-assertion"
ANALYSIS_SPEC_FACET = "analysis-spec"
ASSESSMENT_FACET = "assessment"
COMPOSITE_FACET = "composite"
EXPOSURE_EVENT_FACET = "exposure-event"
RESERVATION_ASSIGNMENT_FACET = "reservation-assignment"
RUN_FACET = "run"
RUN_CLOSURE_FACET = "run-closure"
DATASET_FACET = "dataset"
DISPLAY_FACET = "display"
LINEAGE_BASIS_FACET = "lineage-basis"
SOURCE_FACET = "source"
IDENTIFIER_CORRECTION_FACET = "identifier-correction"
VERIFICATION_FACET = "verification"
RETRACTION_FACET = "retraction"
COREFERENCE_ATTESTATION_FACET = "coreference-attestation"
COREFERENCE_ATTESTATION_DOMAIN = "science.coreference-attestation.v1"
COREFERENCE_STANCES = (1, -1)
COREFERENCE_ENDPOINT_KINDS: tuple[str, ...] = (
    "proposition",
    "source-assertion",
    "assessment",
    "analysis-spec",
    "run",
    "verification",
    "dataset",
    "source",
    "retraction",
    "instrument-certification",
    "composite",
    "assumptions-register",
    "procedure",
    "referent-mapping",
    "proxy-model",
    "classification-rule",
)
"""The kinds a coreference attestation may name as endpoints: the world kinds less the attestation itself, the two
boundary-minted occurrence records and the two append-only kinds. `test_coreference_attestation.py` holds
this equal to `WORLD_KINDS - {coreference-attestation} - EXCLUDED_MUTATION_KINDS - APPEND_ONLY_KINDS`."""
HOLDINGS_OBSERVATION_FACET = "holdings-observation"
COORDINATION_FACET = "coordination"


def used_facet_namespaces(node: Node) -> frozenset[str]:
    """The domain namespaces named by this node's namespaced facet keys."""
    return frozenset(key.partition("/")[0] for key in node.facets if "/" in key)


# --- the kernel's closed relation signatures --------------------------------

ASSESSES = "assesses"
PRODUCED_BY = "produced_by"
EXECUTES = "executes"
OBSERVES = "observes"
READS = "reads"
TRANSFORMS = "transforms"
PRODUCES = "produces"
TARGETS = "targets"
VERIFIES = "verifies"
ANCHORED_IN = "anchored_in"
MEMBER_OF = "member_of"
SUPERSEDES = "supersedes"
RETRACTS = "retracts"
GROUNDED_IN = "grounded-in"
SUCCEEDED_BY = "succeeded-by"
COMPOSES = "composes"
EXPOSES = "exposes"
CONCERNS = "concerns"
ATTESTED_BY = "attested-by"
CONSIDERS = "considers"
EVIDENCED_BY = "evidenced-by"
FLAGS = "flags"
REPORTS = "reports"
APPLIES = "applies"

_SHIPPED = shipped_base()
_WORLD = {name: kind for name, kind in _SHIPPED.kinds.items() if kind.role == "world"}

WORLD_KINDS: tuple[str, ...] = tuple(_WORLD)
"""The kernel's world kinds, in the base contract's authored order."""

PROSE_KINDS: tuple[str, ...] = tuple(name for name, kind in _SHIPPED.kinds.items() if kind.role == "prose")
"""Belief-inert prose kinds, which never enter a closure."""

WORLD_RELATIONS: tuple[str, ...] = tuple(
    name for name, declaration in _SHIPPED.relations.items() if declaration.group == "world"
)
"""The base contract's world relation group."""


def typed_ref(kind: str, local: str) -> str:
    """`kind:local` — the one place a kind prefix is added. A
    stored facet spells a reference typed; a derived value spells an identity
    bare; this and `local_id` are the whole bridge."""
    if kind not in WORLD_KINDS:
        raise MalformedRecord(f"{kind!r} is not a world kind")
    if type(local) is not str or not local or local.startswith(f"{kind}:"):
        raise MalformedRecord(f"{local!r} is not a bare {kind} id")
    return f"{kind}:{local}"


def local_id(kind: str, ref: str) -> str:
    """The inverse of `typed_ref`: exactly the kind prefix removed, refusing a
    reference that does not carry it."""
    if kind not in WORLD_KINDS:
        raise MalformedRecord(f"{kind!r} is not a world kind")
    prefix = f"{kind}:"
    if type(ref) is not str or not ref.startswith(prefix) or len(ref) == len(prefix):
        raise MalformedRecord(f"{ref!r} is not a typed {kind} reference")
    return ref[len(prefix) :]


RETRACTION_REASONS = (
    "authored-error",
    "corrupt-input",
    "defective-code",
    "environment-miscapture",
    "false-certification",
    "upstream-retraction",
    "wrong-route",
)

INPUT_ROLES = (OBSERVES, READS, TRANSFORMS)
"""The role partition. `observes` confers eligibility; `reads` never does, in
any quantity; `transforms` is dataset-production lineage input."""

ACCEPTED_EXTERNAL_IDENTIFIERS = source_basis_projection.SCHEMES
"""The accepted external identifiers for a `source` — one tuple, in precedence
order. A closed set: a fallback derived from title and year is
exactly the coercion a closed set refuses."""

SEMANTIC_DOMAINS: Mapping[str, str] = MappingProxyType(
    {name: kind.domain for name, kind in _WORLD.items() if kind.domain is not None}
)

COVERED_FACETS: Mapping[str, tuple[str, ...]] = MappingProxyType(
    {name: kind.covered for name, kind in _WORLD.items() if kind.domain is not None}
)
"""Which facets the semantic hash governs, per kind. Prose — `title`, `body`,
an authored `display_statement` — is deliberately outside every entry: it is
hand-editable by rule, and a hash covering it would refuse an editorial fix."""


# --- the semantic hash -------------------------------------------------------


def semantic_projection(node: Node) -> dict[str, Any]:
    """What the semantic hash is taken over: the kind, which covered facets are
    present, and their payloads. Never the id or the uid — a rename preserves
    semantics by rule, and a hash that moved under one would refuse it."""
    covered = COVERED_FACETS.get(node.kind, ())
    present = [name for name in covered if name in node.facets]
    return {
        "kind": node.kind,
        "present": present,
        "facets": {name: node.facets[name] for name in present},
    }


def recompute_semantic_hash(node: Node) -> str:
    """The hash the node's stored fields say it should carry."""
    domain = SEMANTIC_DOMAINS.get(node.kind)
    if domain is None:
        raise MalformedRecord(f"kind {node.kind!r} has no semantic-identity domain")
    return v1.digest(domain, semantic_projection(node))


def stored_semantic_hash(node: Node) -> str | None:
    """The stamp as stored, or `None` when the node carries none."""
    facet = node.facets.get(SEMANTIC_IDENTITY_FACET)
    if not isinstance(facet, dict):
        return None
    digest = facet.get("digest")
    return digest if isinstance(digest, str) else None


def semantic_hash_disagrees(node: Node) -> bool:
    """`True` when the stamp and the stored fields disagree. An unstamped node
    is not a disagreement — `semantic_hash_missing` is the separate question of
    whether it was allowed to be unstamped."""
    stored = stored_semantic_hash(node)
    return stored is not None and stored != recompute_semantic_hash(node)


def semantic_hash_missing(node: Node) -> bool:
    """`True` when a governed kind carries no stamp at all. Prose kinds have no
    semantic domain and are never reported — see the module docstring."""
    return node.kind in SEMANTIC_DOMAINS and stored_semantic_hash(node) is None


def stamp_semantic_identity(node: Node) -> Node:
    """Stamp `node` in place with the hash its fields recompute to, and return
    it. The one construction authority for the stamp: a caller computing it
    itself is a second implementation of the predicate the read path checks."""
    node.facets[SEMANTIC_IDENTITY_FACET] = {"digest": recompute_semantic_hash(node)}
    return node


# --- reading values back out of stored documents -----------------------------


def _facet(node: Node, key: str) -> Mapping[str, Any] | None:
    payload = node.facets.get(key)
    return payload if isinstance(payload, dict) else None


def is_empirical_observation(node: Node) -> bool:
    """Whether the empirical-observation facet holds a mapping. Eligibility
    uses the shared acquisition-boundary predicate to validate its standing."""
    return _facet(node, EMPIRICAL_OBSERVATION_FACET) is not None


def external_identifiers(node: Node) -> tuple[str, ...]:
    """The accepted external identifiers a `source` carries, sorted. Empty is
    the refusal case at the write boundary."""
    facet = _facet(node, SOURCE_FACET) or {}
    identifiers = facet.get("identifiers")
    if not isinstance(identifiers, dict):
        return ()
    return tuple(
        sorted(
            name
            for name in ACCEPTED_EXTERNAL_IDENTIFIERS
            if isinstance(identifiers.get(name), str) and identifiers[name]
        )
    )


def _source_identifiers(node: Node) -> Mapping[str, Any]:
    facet = _facet(node, SOURCE_FACET) or {}
    identifiers = facet.get("identifiers")
    return identifiers if isinstance(identifiers, dict) else {}


def source_basis(node: Node) -> tuple[str, str] | None:
    """The selected `(scheme, value)` of a stored source, or `None`."""
    return source_basis_projection.basis({k: v for k, v in _source_identifiers(node).items() if isinstance(v, str)})


def source_address_of(node: Node) -> str | None:
    """The address the stored identifiers derive — what the boundary compares `node.id` against."""
    return source_basis_projection.source_address(
        {k: v for k, v in _source_identifiers(node).items() if isinstance(v, str)}
    )


def dataset_address_of(node: Node) -> str | None:
    """The address the stored declaration derives — what the
    boundary compares `node.id` against. All-or-nothing, like the fold it
    calls: an unpinned resource gives `None`, never a partial address."""
    return dataset_address(dataset_declaration(node))


@sealed
@final
@dataclass(frozen=True)
class IdentifierCorrection:
    """One attributed entry of a source's identifier-correction history. A consolidation entry has `from == to` and
    a non-empty
    `absorbed` chain — the other replica's events, verbatim; a correction entry
    has `absorbed == ()`."""

    from_identifiers: Mapping[str, str]
    to_identifiers: Mapping[str, str]
    actor: str
    grounds: str
    event_token: str
    absorbed: tuple[IdentifierCorrection, ...] = ()


_CORRECTION_KEYS = frozenset({"from", "to", "actor", "grounds", "event_token"})
_CONSOLIDATION_KEYS = _CORRECTION_KEYS | {"absorbed"}


def _correction_map(raw: object, where: str) -> Mapping[str, str]:
    if not isinstance(raw, dict) or not raw:
        raise MalformedRecord(f"{where}: is not a non-empty mapping")
    try:
        canonical = source_basis_projection.normalized_identifiers(raw)
    except IdentifierMalformed as caught:
        raise MalformedRecord(f"{where}: {caught}") from caught
    for scheme, value in canonical.items():
        if raw[scheme] != value:
            raise MalformedRecord(f"{where}: holds a non-canonical {scheme} identifier {raw[scheme]!r}")
    return MappingProxyType(canonical)


def _read_chain(raw_entries: object, where: str, seen: dict[str, dict]) -> tuple[IdentifierCorrection, ...]:
    """One chain: the spine, or one `absorbed` list. Tokens are
    distinct within the chain; across chains `seen` (token → raw entry) holds
    every occurrence of a token to one event."""
    if not isinstance(raw_entries, list) or not raw_entries:
        raise MalformedRecord(f"{where}: is a non-empty list of entries")
    corrections: list[IdentifierCorrection] = []
    tokens: set[str] = set()
    for index, raw in enumerate(raw_entries):
        here = f"{where} entry {index}"
        if not isinstance(raw, dict) or set(raw) not in (_CORRECTION_KEYS, _CONSOLIDATION_KEYS):
            raise MalformedRecord(
                f"{here}: keys are exactly {sorted(_CORRECTION_KEYS)}, plus `absorbed` on a consolidation entry"
            )
        for key in ("actor", "grounds", "event_token"):
            if not isinstance(raw[key], str) or not raw[key]:
                raise MalformedRecord(f"{here}: {key} is a non-empty string")
        # Maps first, so a null or non-mapping `from`/`to` is this reader's refusal and never an
        # encoding error; then the whole entry under the identity encoding, every refusal of
        # which (NullRefused, LoneSurrogate, ...) is IdentityError and translated here.
        frm = _correction_map(raw["from"], f"{here} from")
        to = _correction_map(raw["to"], f"{here} to")
        try:
            v1.encode(raw)
        except IdentityError as caught:
            raise MalformedRecord(f"{here}: not canonically encodable: {caught}") from caught
        token = raw["event_token"]
        if token in tokens:
            raise MalformedRecord(f"{here}: event token {token!r} repeats")
        tokens.add(token)
        if token in seen and seen[token] != raw:
            raise MalformedRecord(f"{here}: event token {token!r} names two different events")
        seen[token] = raw
        if frm == to:
            if "absorbed" not in raw:
                raise MalformedRecord(f"{here}: from and to are equal; a correction changes something")
        elif "absorbed" in raw:
            raise MalformedRecord(f"{here}: a consolidation entry changes nothing, so from and to are equal")
        if corrections and dict(corrections[-1].to_identifiers) != dict(frm):
            raise MalformedRecord(f"{here}: from does not continue the previous entry's to")
        absorbed: tuple[IdentifierCorrection, ...] = ()
        if "absorbed" in raw:
            absorbed = _read_chain(raw["absorbed"], f"{here} absorbed", seen)
            if dict(absorbed[-1].to_identifiers) != dict(frm):
                raise MalformedRecord(f"{here}: the absorbed chain does not end at the entry's identifiers")
        corrections.append(IdentifierCorrection(frm, to, raw["actor"], raw["grounds"], token, absorbed))
    return tuple(corrections)


def identifier_corrections(node: Node) -> tuple[IdentifierCorrection, ...]:
    """Read history validated, or raise `MalformedRecord`."""
    if IDENTIFIER_CORRECTION_FACET not in node.facets:
        return ()
    facet = node.facets[IDENTIFIER_CORRECTION_FACET]
    if not isinstance(facet, dict) or set(facet) != {"entries"}:
        raise MalformedRecord(f"{node.id}: identifier-correction is a mapping holding a non-empty `entries` list")
    corrections = _read_chain(facet["entries"], f"{node.id}: identifier-correction", {})
    if dict(corrections[-1].to_identifiers) != dict(_source_identifiers(node)):
        raise MalformedRecord(f"{node.id}: the last correction does not end at the current identifiers")
    return corrections


def held_source_addresses(history: Sequence[IdentifierCorrection]) -> frozenset[str]:
    """Every address derivable from any map in the history, absorbed chains included."""
    addresses: set[str] = set()
    for correction in history:
        for mapping in (correction.from_identifiers, correction.to_identifiers):
            address = source_basis_projection.source_address(mapping)
            assert address is not None  # a validated map is non-empty
            addresses.add(address)
        addresses |= held_source_addresses(correction.absorbed)
    return frozenset(addresses)


def validate_source_identifiers(node: Node) -> Mapping[str, str]:
    """The stored identifier map, every entry an accepted scheme in canonical form, or raise `MalformedRecord`.
    A valid basis does not excuse a malformed or non-canonical secondary identifier."""
    return _correction_map((_facet(node, SOURCE_FACET) or {}).get("identifiers"), f"{node.id}: source identifiers")


def validate_source_history(node: Node) -> tuple[IdentifierCorrection, ...]:
    """Validate correction history and exact redirect agreement."""
    history = identifier_corrections(node)
    expected = sorted(held_source_addresses(history) - {node.id})
    if list(node.deprecated_ids) != expected:
        raise MalformedRecord(
            f"{node.id}: deprecated_ids {list(node.deprecated_ids)} are not the history's redirect set {expected}"
        )
    return history


def _events(entries: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """token → raw entry over a chain and every recursively absorbed chain."""
    events: dict[str, dict[str, Any]] = {}
    for entry in entries:
        events[entry["event_token"]] = entry
        events.update(_events(entry.get("absorbed", ())))
    return events


def reconcile_correction_histories(
    keep: Sequence[dict[str, Any]],
    other: Sequence[dict[str, Any]],
    *,
    actor: str,
    grounds: str,
    event_token: str,
) -> list[dict[str, Any]]:
    """Reconcile two validated correction chains while preserving raw entries."""
    held = _events(keep)
    for token, event in _events(other).items():
        if token in held and held[token] != event:
            raise HistoryDisagreement(f"event token {token!r} names two different events")
    if list(keep) == list(other)[: len(keep)]:
        return copy.deepcopy(list(other))
    remainder = [entry for entry in other if entry["event_token"] not in held]
    if not remainder:
        return copy.deepcopy(list(keep))
    if remainder != list(other)[len(other) - len(remainder) :]:
        raise HistoryDisagreement("held events interleave unheld ones; the chain cannot be absorbed")
    current = dict(keep[-1]["to"])
    return [
        *copy.deepcopy(list(keep)),
        {
            "from": current,
            "to": dict(current),
            "actor": actor,
            "grounds": grounds,
            "event_token": event_token,
            "absorbed": copy.deepcopy(remainder),
        },
    ]


def dataset_declaration(node: Node) -> DatasetDeclaration:
    """The stored declaration as a value. A resource with no digest stays
    unpinned rather than being dropped: `dataset_address` is all-or-nothing, and
    silently discarding the unpinned resource would manufacture an address the
    record does not have."""
    try:
        return declaration_from_facet(_facet(node, DATASET_FACET) or {})
    except MalformedRecord as caught:
        raise MalformedRecord(f"{node.id}: {caught}") from caught


def run_spec(node: Node) -> str | None:
    facet = _facet(node, RUN_FACET) or {}
    spec = facet.get("spec")
    return spec if isinstance(spec, str) else None


def display_facet_malformed(node: Node) -> bool:
    """Whether an authored display facet is not its exact one-field shape."""
    if DISPLAY_FACET not in node.facets:
        return False
    facet = node.facets[DISPLAY_FACET]
    return not (
        isinstance(facet, dict) and set(facet) == {"display_statement"} and isinstance(facet["display_statement"], str)
    )


def display_statement(node: Node) -> str | None:
    """The authored display prose, or `None` when it is absent or malformed."""
    if display_facet_malformed(node):
        return None
    facet = node.facets.get(DISPLAY_FACET)
    return None if facet is None else facet["display_statement"]


def inputs_of(node: Node, role: str) -> tuple[str, ...]:
    """The dataset refs a run names under one input role, in stored order."""
    return tuple(relation.target for relation in node.relations if relation.predicate == role)


_ASSESSMENT_FACET_KEYS = frozenset(
    {"spec", "run", "proposition", "outcome", "interpretation_rule", "standing", "typed"}
)


@sealed
@final
@dataclass(frozen=True)
class AssessmentRef:
    """The three world-identity members of a stored assessment and nothing
    typed: what the successor-admission reader (`spec`, `identity()`) and the
    retraction target resolver (`identity()`) read. Malformed evidence still
    refuses — a missing facet or a non-string member is `MalformedRecord`."""

    spec: str
    run: str
    proposition: str

    def identity(self) -> str:
        return v1.digest(ASSESSMENT_DOMAIN, {"spec": self.spec, "run": self.run, "proposition": self.proposition})


def assessment_reference(node: Node) -> AssessmentRef:
    facet = _facet(node, ASSESSMENT_FACET)
    if facet is None:
        raise MalformedRecord(f"{node.id}: an assessment carries an {ASSESSMENT_FACET!r} facet")
    for member in ("spec", "run", "proposition"):
        if type(facet.get(member)) is not str or not facet[member]:
            raise MalformedRecord(f"{node.id}: assessment member {member!r} is a non-empty string")
    return AssessmentRef(spec=facet["spec"], run=local_id("run", facet["run"]), proposition=facet["proposition"])


def assessment_value(node: Node, *, profile: ProfileSpec) -> AssessmentValue:
    facet = _facet(node, ASSESSMENT_FACET)
    if facet is None:
        raise MalformedRecord(f"{node.id}: missing assessment facet")
    if "standing" not in facet:
        raise PreGrammarAssessment(f"{node.id}: pre-grammar assessment; v2 standing and assessed target required")
    if set(facet) != _ASSESSMENT_FACET_KEYS or any(type(facet[k]) is not str for k in facet):
        raise MalformedRecord(f"{node.id}: malformed assessment facet")
    try:
        typed = v1.decode(facet["typed"].encode("utf-8"))
        if (
            not isinstance(typed, dict)
            or not {"estimand", "applicability", "dependencies"} <= typed.keys()
            or set(typed) - {"estimand", "applicability", "dependencies", "model", "estimates", "uncertainty", "curves"}
        ):
            raise MalformedRecord("invalid assessed-target payload")
        target = target_from_projection(
            {k: v for k, v in typed.items() if k in {"estimand", "applicability", "dependencies", "model"}},
            standing=cast(Standing, facet["standing"]),
            profile=profile,
        )
        estimates, uncertainty, curves = payload_from_projection(
            {k: v for k, v in typed.items() if k in {"estimates", "uncertainty", "curves"}}, target.estimand
        )
        result = AssessmentValue(
            spec=facet["spec"],
            run=local_id("run", facet["run"]),
            proposition=facet["proposition"],
            outcome=facet["outcome"],
            interpretation_rule=facet["interpretation_rule"],
            target=target,
            estimates=estimates,
            uncertainty=uncertainty,
            curves=curves,
        )
        if result.typed_projection() != typed:
            raise MalformedRecord("typed assessment is not its own projection")
        return result
    except (CanonicalTextRefused, DecodeError, EstimandError, ClaimError, ProfileError) as refused:
        raise MalformedRecord(f"{node.id}: the typed members do not restore: {refused}") from refused


def frozen_assessment_dependency(id: str, *, records: HeldRecords, profile: ProfileSpec) -> FrozenAssessmentDependency:
    if not records.holds(id):
        from beliefs.errors import DependencyNotHeld

        raise DependencyNotHeld(f"assessment {id} is not held")
    node = records.read(id)
    if node.id != id:
        raise MalformedRecord("assessment dependency reader returned another identity")
    value = assessment_value(node, profile=profile)
    from beliefs.target import target_terms

    return FrozenAssessmentDependency(
        id, value.facet_digest(), tuple(sorted(target_terms(value.target, profile))), value.dependencies
    )


def verification_value(node: Node) -> Verification:
    facet = _facet(node, VERIFICATION_FACET)
    if facet is None:
        raise MalformedRecord(f"{node.id}: a verification carries a {VERIFICATION_FACET!r} facet")
    supersedes = facet.get("supersedes")
    return Verification(
        ref=node.id,
        assessment=str(facet.get("assessment", "")),
        scope=str(facet.get("scope", "")),
        verdict=str(facet.get("verdict", "")),
        supersedes=supersedes if isinstance(supersedes, str) else None,
    )


def verification_derivation(node: Node) -> tuple[str, str] | None:
    """The two run refs a stored verification names, or `None` when it names
    none. Refuses a malformed member rather than repairing it: a
    derivation that cannot be read is not a derivation that reads as absent."""
    facet = _facet(node, VERIFICATION_FACET)
    if facet is None:
        raise MalformedRecord(f"{node.id}: a verification carries a {VERIFICATION_FACET!r} facet")
    member = facet.get("derivation")
    if member is None:
        return None
    if not isinstance(member, Mapping) or set(member) != {"original", "replayed"}:
        raise MalformedRecord(f"{node.id}: a derivation member names exactly `original` and `replayed`")
    original, replayed = member["original"], member["replayed"]
    if (
        type(original) is not str
        or type(replayed) is not str
        or not original.startswith("run:")
        or not replayed.startswith("run:")
    ):
        raise MalformedRecord(f"{node.id}: derivation runs are `run:` refs")
    return original, replayed


def lineage_basis(node: Node) -> Mapping[str, Any] | None:
    """The stamped descendant-side basis, as stored. `None` when the dataset
    carries none — an authored dataset with no producing run."""
    return _facet(node, LINEAGE_BASIS_FACET)


def _tagged_basis_routes(node: Node) -> list[dict[str, Any]]:
    basis = node.facets.get(LINEAGE_BASIS_FACET)
    if basis is None:
        return []
    if not isinstance(basis, dict) or set(basis) != {"tag", "routes"}:
        raise MalformedRecord(f"{node.id}: malformed tagged lineage basis")
    tag, routes = basis["tag"], basis["routes"]
    if (
        tag not in ("single", "conflict")
        or not isinstance(routes, list)
        or not all(isinstance(route, dict) for route in routes)
    ):
        raise MalformedRecord(f"{node.id}: malformed tagged lineage basis")
    try:
        keys = [v1.encode(route) for route in routes]
    except IdentityError as caught:
        raise MalformedRecord(f"{node.id}: malformed lineage route") from caught
    if tag == "single" and len(routes) != 1:
        raise MalformedRecord(f"{node.id}: a single lineage basis holds exactly one route")
    if tag == "conflict" and (len(routes) < 2 or len(set(keys)) != len(keys) or keys != sorted(keys)):
        raise MalformedRecord(f"{node.id}: a conflict lineage basis holds at least two distinct sorted routes")
    return routes


_ROUTE_KEYS = frozenset({"run", "ancestor", "transforms", "identity"})
_REQUIRED_ROUTE_KEYS = frozenset({"run", "ancestor", "transforms"})


def _nonempty_str(value: object) -> bool:
    return type(value) is str and bool(value)


def validate_lineage_basis(node: Node) -> None:
    """Refuse a stamped basis whose routes a lineage walk cannot follow:
    every route names a non-empty `run` and `ancestor`, a non-empty list of
    non-empty `transforms`, and — when it records one — a non-empty `identity`,
    with no other keys. The eligibility path calls this before trusting a
    basis; the shared snapshot walk does not, so certification over looser
    fixtures is unchanged."""
    if LINEAGE_BASIS_FACET not in node.facets:
        return
    for route in _tagged_basis_routes(node):
        keys = set(route)
        transforms = route.get("transforms")
        identity = route.get("identity")
        if (
            not keys <= _ROUTE_KEYS
            or not _REQUIRED_ROUTE_KEYS <= keys
            or not _nonempty_str(route["run"])
            or not _nonempty_str(route["ancestor"])
            or not isinstance(transforms, list)
            or not transforms
            or not all(_nonempty_str(t) for t in transforms)
            or (identity is not None and not _nonempty_str(identity))
        ):
            raise MalformedRecord(f"{node.id}: malformed lineage route")


def union_lineage_bases(survivor: Node, loser: Node) -> dict[str, dict]:
    """Keep survivor facets and replace only its lineage basis with the union."""
    encoded_routes = {v1.encode(route) for node in (survivor, loser) for route in _tagged_basis_routes(node)}
    facets = dict(survivor.facets)
    if encoded_routes:
        ordered = []
        for encoded in sorted(encoded_routes):
            route = v1.decode(encoded)
            if not isinstance(route, dict):
                raise MalformedRecord("a canonical lineage route is not an object")
            ordered.append(route)
        facets[LINEAGE_BASIS_FACET] = {
            "tag": "single" if len(ordered) == 1 else "conflict",
            "routes": ordered,
        }
    return facets


def basis_routes(node: Node) -> tuple[Mapping[str, Any], ...]:
    """The basis's routes in stored order, so a route's **position** is stable
    for the traversal's unresolved entries."""
    facet = lineage_basis(node)
    if facet is None:
        return ()
    routes = facet.get("routes")
    if not isinstance(routes, list):
        return ()
    return tuple(route for route in routes if isinstance(route, dict))


def holdings_observation_value(node: Node) -> HoldingsObservation:
    facet = _facet(node, HOLDINGS_OBSERVATION_FACET)
    if facet is None:
        raise MalformedRecord(f"{node.id}: a holdings observation carries a {HOLDINGS_OBSERVATION_FACET!r} facet")
    try:
        location = facet["location"]
        outcome = facet["outcome"]
        if not isinstance(location, dict) or not isinstance(location.get("type"), str):
            raise MalformedRecord("a holdings observation location is a store or url locator")
        if location["type"] == "store" and set(location) == {"type", "store_id", "relative_path"}:
            decoded_location: StoreLocator | UrlLocator | StoreTreeLocator = StoreLocator(
                location["store_id"], location["relative_path"]
            )
        elif location["type"] == "store-tree" and set(location) == {"type", "store_id", "tree"}:
            decoded_location = StoreTreeLocator(location["store_id"], location["tree"])
        elif location["type"] == "url" and set(location) == {"type", "url"}:
            decoded_location = UrlLocator(location["url"])
        else:
            raise MalformedRecord("a holdings observation location is a store, store-tree or url locator")
        if not isinstance(outcome, dict):
            raise MalformedRecord("a holdings observation outcome is a finding")
        if outcome.get("finding") == "found" and set(outcome) == {"finding", "digest"}:
            finding = Found(outcome["digest"])
        elif outcome.get("finding") == "absent" and set(outcome) == {"finding"}:
            finding = Absent()
        elif outcome.get("finding") == "absent" and set(outcome) == {"finding", "incomplete"}:
            counts = outcome["incomplete"]
            if not isinstance(counts, dict) or set(counts) != {"missing", "mismatched"}:
                raise MalformedRecord("a holdings observation's incomplete counts are missing and mismatched")
            finding = Absent(Incomplete(counts["missing"], counts["mismatched"]))
        else:
            raise MalformedRecord("a holdings observation outcome is a finding")
        value = HoldingsObservation(
            location=decoded_location,
            outcome=finding,
            expected=facet.get("expected"),
            observer=facet["observer"],
            instrument=facet["instrument"],
            event_token=facet["event_token"],
            observed_at=facet["observed_at"],
            supersedes=tuple(facet["supersedes"]),
        )
    except (KeyError, TypeError) as exc:
        raise MalformedRecord(f"{node.id}: a holdings observation facet is malformed") from exc
    if value.facet() != facet:
        raise MalformedRecord(f"{node.id}: a holdings observation facet is malformed")
    return value


_REPORT_ENTRY_OUTCOMES: dict[str, dict[str, tuple[str, ...]]] = {
    "pure-look": {
        "published-observation": ("ref",),
        "byte-locator-untested": ("reason",),
        "retrieval-failed": ("reason",),
    },
    "managed-mutation": {"published-observation": ("ref",)},
    "declaration-pin": {"pinned-declaration": ("ref",)},
    "subject-evaluation": {"evaluation-finding": ("payload",)},
    "record-import": {"imported-records": ("refs", "findings")},
    "record-mutation": {
        "moved": ("source_corpus", "destination_corpus", "ref"),
        "consolidated": (
            "kept_corpus",
            "kept_ref",
            "other_corpus",
            "other_ref",
            "retired_uids",
            "rationale",
        ),
    },
    "run-attempt": {"run-refusal": ("missing_member",)},
    # the kind and its three types; their fields are the typed constructors'
    # (`report.binding_outcome_from_facet`), so the rules are spelled once
    "publication-binding": {"bound": (), "predecessor-not-standing": (), "evidence-refused": ()},
    # the lifecycle kinds' fields are their typed constructors' too
    "publication-request": {"request-corrupt": ()},
    "publication-staging": {"staged": (), "staging-corrupt": ()},
    "publication-export": {"exported": (), "export-collision": ()},
    "publication-reveal": {"revealed": (), "reveal-refused": ()},
    "publication-transport": {"transported": (), "transport-incomplete": ()},
    "acquisition-set": {
        "set-summary": (
            "origin",
            "fetched_by",
            "requests",
            "fetched",
            "failed",
            "abandoned",
            "traversal_complete",
            "log",
            "tree",
        )
    },
}
# the one outcome whose fields are not all strings
_SET_SUMMARY_COUNTS = ("requests", "fetched", "failed", "abandoned")


def _valid_report_entry(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    kind = entry.get("kind")
    if type(kind) is not str:
        return False
    expected_entry_fields = {
        "kind",
        "subject",
        "outcome",
        *(("instrument_inputs",) if kind == "pure-look" else ()),
        *(("corpus",) if kind == "record-mutation" else ()),
    }
    if (
        set(entry) != expected_entry_fields
        or type(entry.get("subject")) is not str
        or (kind == "record-mutation" and type(entry.get("corpus")) is not str)
    ):
        return False
    if kind == "pure-look":
        inputs = entry["instrument_inputs"]
        if not isinstance(inputs, list) or any(
            not isinstance(pair, list) or len(pair) != 2 or any(type(member) is not str for member in pair)
            for pair in inputs
        ):
            return False
    if kind == "publication-binding":
        try:
            report_values.binding_outcome_from_facet(entry.get("outcome"))
        except MalformedRecord:
            return False
        return True
    if kind in (
        "publication-request",
        "publication-staging",
        "publication-export",
        "publication-reveal",
        "publication-transport",
    ):
        try:
            report_values.lifecycle_outcome_from_facet(kind, entry.get("outcome"))
        except MalformedRecord:
            return False
        return True
    outcomes = _REPORT_ENTRY_OUTCOMES.get(kind)
    outcome = entry.get("outcome")
    if outcomes is None or not isinstance(outcome, dict):
        return False
    outcome_type = outcome.get("type")
    if type(outcome_type) is not str:
        return False
    fields = outcomes.get(outcome_type)
    if fields is None or set(outcome) != {"type", *fields}:
        return False
    for field in fields:
        value = outcome[field]
        if outcome_type == "set-summary":
            if field == "traversal_complete":
                if type(value) is not bool:
                    return False
            elif field in _SET_SUMMARY_COUNTS:
                if type(value) is not int:
                    return False
            elif type(value) is not str:
                return False
        elif outcome_type == "imported-records" or field == "retired_uids":
            if not isinstance(value, list) or any(type(member) is not str for member in value):
                return False
        elif type(value) is not str:
            return False
    if outcome_type == "set-summary":
        try:
            report_values.SetSummary(**{field: outcome[field] for field in fields})
        except MalformedRecord:
            return False
    return True


def act_report_facet(node: Node) -> Mapping[str, Any]:
    """Validate and return the one stored act-report facet."""
    facet = node.facets.get("act-report")
    required = {
        "operation",
        "event_token",
        "actor",
        "observer",
        "instrument",
        "opened_at",
        "closed_at",
        "entries",
    }
    if (
        not isinstance(facet, dict)
        or set(node.facets) != {"act-report", SEMANTIC_IDENTITY_FACET}
        or set(facet) != required
        or facet.get("operation") not in report_values.OPERATION_KINDS
        or any(type(facet.get(name)) is not str for name in required - {"entries"})
        or not isinstance(facet.get("entries"), list)
        or node.relations
    ):
        raise MalformedRecord(f"{node.id}: malformed act-report facet")
    for entry in facet["entries"]:
        if isinstance(entry, dict) and entry.get("kind") == "publication-binding":
            try:
                report_values.binding_outcome_from_facet(entry.get("outcome"))
            except MalformedRecord as caught:
                raise MalformedRecord(f"{node.id}: malformed act-report entry: {caught}") from caught
    if any(not _valid_report_entry(entry) for entry in facet["entries"]):
        raise MalformedRecord(f"{node.id}: malformed act-report entry")
    if facet["operation"] == "publish":
        try:
            report_values.publish_entries_from_facet(facet["entries"])
        except MalformedRecord as caught:
            raise MalformedRecord(f"{node.id}: malformed publish report: {caught}") from caught
    try:
        expected = v1.digest(report_values.ACT_REPORT_DOMAIN, facet)
    except IdentityError as caught:
        raise MalformedRecord(f"{node.id}: malformed act-report facet") from caught
    if node.id != f"act-report:{expected}":
        raise MalformedRecord(f"{node.id}: act-report address disagrees with its identity")
    return facet


# --- constructing stored documents -------------------------------------------


@dataclass(frozen=True)
class NodeTarget:
    ref: str
    resolved: str
    content_identity: str


@dataclass(frozen=True)
class RouteTarget:
    dataset: str
    resolved: str
    content_identity: str
    route_identity: str


@dataclass(frozen=True)
class SnapshotTarget:
    """An epoch subject named by kind and identity. The snapshot
    has no stored record, so neither arm above can name it."""

    subject_kind: str
    subject_identity: str


RETRACTION_TARGET_ARMS: tuple[str, ...] = ("node", "route", "snapshot")
SNAPSHOT_SUBJECT_KINDS: tuple[str, ...] = ("producer",)
_LOWER_HEX_64 = re.compile(r"[0-9a-f]{64}")


def _node(
    kind: str, slug: str, title: str, facets: Mapping[str, Any], relations: Sequence[Relation], *, body: str = ""
) -> Node:
    node = Node(id=f"{kind}:{slug}", kind=kind, title=title, body=body, facets=dict(facets), relations=list(relations))
    return stamp_semantic_identity(node)


def governed_node(kind: str, local: str, title: str, facets: Mapping[str, Any], relations: Sequence[Relation]) -> Node:
    """`_node`'s public twin for builders outside this module (verification
    publication): a stamped record of a governed kind. The stamp's
    one construction authority is unchanged."""
    if kind not in SEMANTIC_DOMAINS:
        raise MalformedRecord(f"kind {kind!r} has no semantic-identity domain")
    return _node(kind, local, title, facets, relations)


def act_report_node(report: report_values.ActReport) -> Node:
    if type(report) is not report_values.ActReport:
        raise MalformedRecord("act_report_node requires an ActReport")
    facet = dict(vars(report))
    facet["entries"] = [report_values._entry_facet(entry) for entry in report.entries]
    try:
        slug = report.identity()
    except LoneSurrogate as exc:
        raise MalformedRecord("an act report identity field is not canonically encodable") from exc
    return _node("act-report", slug, f"{report.operation} report", {"act-report": facet}, ())


def proposition_node(slug: str, *, title: str, claim: Mapping[str, Any], display_statement: str | None = None) -> Node:
    """A proposition carrying the typed claim projection. Prose is not an
    identity input: `title` and an authored display statement are display only."""
    facets: dict[str, Any] = {PROPOSITION_FACET: dict(claim)}
    if display_statement is not None:
        facets[DISPLAY_FACET] = {"display_statement": display_statement}
    return _node("proposition", slug, title, facets, ())


def procedure_node(procedure: Procedure, *, body: str = "") -> Node:
    """A procedure at the content address of its canonical covered facet."""
    if type(procedure) is not Procedure:
        raise MalformedRecord("procedure_node requires a Procedure")
    return _node(
        "procedure",
        procedure_identity(procedure).partition(":")[2],
        procedure.name,
        {"procedure": procedure_projection(procedure)},
        (),
        body=body,
    )


def referent_mapping_node(value: ReferentMapping, *, body: str = "") -> Node:
    """A referent-mapping at the content address of its canonical covered facet."""
    if type(value) is not ReferentMapping:
        raise MalformedRecord("referent_mapping_node requires a ReferentMapping")
    return _node(
        "referent-mapping",
        mapping_identity(value).partition(":")[2],
        "Referent mapping",
        {"referent-mapping": mapping_projection(value)},
        (),
        body=body,
    )


def proxy_model_node(value: ProxyModel, *, body: str = "") -> Node:
    """A proxy-model at the content address of its canonical covered facet."""
    if type(value) is not ProxyModel:
        raise MalformedRecord("proxy_model_node requires a ProxyModel")
    return _node(
        "proxy-model",
        proxy_identity(value).partition(":")[2],
        "Proxy model",
        {"proxy-model": proxy_projection(value)},
        (),
        body=body,
    )


def classification_rule_node(value: ClassificationRule, *, body: str = "") -> Node:
    """A classification-rule at the content address of its canonical covered facet."""
    if type(value) is not ClassificationRule:
        raise MalformedRecord("classification_rule_node requires a ClassificationRule")
    return _node(
        "classification-rule",
        rule_identity(value).partition(":")[2],
        "Classification rule",
        {"classification-rule": rule_projection(value)},
        (),
        body=body,
    )


def assumptions_register_node(register: AssumptionsRegister, *, body: str = "") -> Node:
    """A register at its content address: the id is `register_identity`, the
    facet its projection. Prose about the register goes in `body`, outside identity."""
    if type(register) is not AssumptionsRegister:
        raise MalformedRecord("assumptions_register_node writes an AssumptionsRegister and nothing else")
    slug = register_identity(register).partition(":")[2]
    namespace = register.describes.partition(":")[0]
    return _node(
        "assumptions-register",
        slug,
        f"assumptions register for {namespace}",
        {REGISTER_FACET: register_projection(register)},
        (),
        body=body,
    )


def source_node(*, title: str, identifiers: Mapping[str, object]) -> Node:
    """A source at its basis-derived address: every identifier
    canonical, the id the digest over the selected basis. No slug — a handle
    never participates in an address. Refuses an empty basis itself, since no
    id exists without one; the boundary refuses it again for hand-built records."""
    canonical = source_basis_projection.normalized_identifiers(cast(Mapping[object, object], identifiers))
    address = source_basis_projection.source_address(canonical)
    if address is None:
        raise BasisMissing(
            "a source carries an accepted external identifier "
            f"({', '.join(ACCEPTED_EXTERNAL_IDENTIFIERS)}); a curation note is its own explicit add, "
            "and no title-and-year fallback exists"
        )
    return _node("source", address.partition(":")[2], title, {SOURCE_FACET: {"identifiers": canonical}}, ())


def dataset_overlap_node(value: DatasetOverlap, *, title: str, body: str = "") -> Node:
    """Mint the two comparison edges in canonical facet order."""
    if type(value) is not DatasetOverlap:
        raise MalformedRecord("dataset_overlap_node requires a DatasetOverlap")
    edges = [Relation(source=value.id, predicate="compares-dataset", target=ref) for ref in (value.left, value.right)]
    return _node("dataset-overlap", value.identity(), title, {"dataset-overlap": value.facet()}, edges, body=body)


def dataset_overlap_value(node: Node) -> DatasetOverlap:
    """Read a complete comparison without resolving either dataset."""
    # Domain facets are validated by the active profile. The base set is closed.
    allowed = {"dataset-overlap", DISPLAY_FACET, SEMANTIC_IDENTITY_FACET}
    for name in node.facets:
        if "/" not in name and name not in allowed:
            raise MalformedRecord(f"{node.id}: unexpected facet {name!r} on dataset-overlap")
    facet = _facet(node, "dataset-overlap")
    if node.kind != "dataset-overlap" or facet is None or display_facet_malformed(node):
        raise MalformedRecord(f"{node.id}: malformed dataset-overlap record")
    try:
        value = dataset_overlap_from_facet(facet)
    except MalformedRecord as caught:
        raise MalformedRecord(f"{node.id}: {caught}") from caught
    if value.id != node.id:
        raise MalformedRecord(f"{node.id}: expected dataset-overlap address {value.id}")
    if node.facets.get(SEMANTIC_IDENTITY_FACET) != {"digest": recompute_semantic_hash(node)}:
        raise MalformedRecord(f"{node.id}: invalid dataset-overlap stamp")
    if (
        len(node.relations) != 2
        or any(edge.source != node.id or edge.predicate != "compares-dataset" for edge in node.relations)
        or {edge.target for edge in node.relations} != {value.left, value.right}
    ):
        raise MalformedRecord(f"{node.id}: compares-dataset edges disagree with the comparison")
    return value


def check_overlap_endpoint(address: str, node: Node) -> None:
    """Require the exact dataset revision, including its pinned declaration."""
    if node.kind != "dataset" or node.id != address or dataset_address_of(node) != address:
        raise MalformedRecord(f"{address}: invalid comparison endpoint {node.id}")


def dataset_node(
    *,
    title: str,
    resources: Sequence[Mapping[str, Any]],
    empirical_observation: Mapping[str, Any] | None = None,
    basis: Mapping[str, Any] | None = None,
    domain_facets: Mapping[str, Mapping[str, Any]] | None = None,
) -> Node:
    """A dataset at its content-derived address: the id is the
    ruled fold over the declared digests, never a handle. Refuses a
    declaration with no content identity itself, since no id exists without
    one; the boundary refuses it again for hand-built records."""
    facets: dict[str, Any] = {DATASET_FACET: {"resources": [dict(resource) for resource in resources]}}
    if empirical_observation is not None:
        facets[EMPIRICAL_OBSERVATION_FACET] = dict(empirical_observation)
    if basis is not None:
        facets[LINEAGE_BASIS_FACET] = dict(basis)
    for key, payload in (domain_facets or {}).items():
        if "/" not in key:
            raise MalformedRecord(
                f"{key!r} is not a namespaced facet key; a domain facet is `<namespace>/<name>`, and a base "
                "facet has its own parameter"
            )
        facets[key] = dict(payload)
    address = dataset_address(declaration_from_facet(facets[DATASET_FACET]))
    if address is None:
        raise BasisMissing(
            "a dataset carries a content identity — every declared resource pinned by an accepted digest; "
            "a curation note is its own explicit add, and supplying the basis later is a second, separate mint"
        )
    return _node("dataset", address.partition(":")[2], title, facets, ())


def run_node(
    slug: str,
    *,
    title: str,
    spec: str,
    observes: Sequence[str] = (),
    reads: Sequence[str] = (),
    transforms: Sequence[str] = (),
    produces: Sequence[str] = (),
) -> Node:
    node_id = f"run:{slug}"
    relations = [
        Relation(source=node_id, predicate=predicate, target=target)
        for predicate, targets in (
            (OBSERVES, observes),
            (READS, reads),
            (TRANSFORMS, transforms),
            (PRODUCES, produces),
        )
        for target in targets
    ]
    return _node("run", slug, title, {RUN_FACET: {"spec": spec}}, relations)


def run_publication_node(
    slug: str,
    *,
    title: str,
    projection: str,
    spec: str | None,
    observes: Sequence[str] = (),
    reads: Sequence[str] = (),
    transforms: Sequence[str] = (),
    produces: Sequence[str] = (),
) -> Node:
    """A boundary-published run with its canonical address preimage."""
    node_id = f"run:{slug}"
    relations = [
        Relation(source=node_id, predicate=predicate, target=target)
        for predicate, targets in (
            (OBSERVES, observes),
            (READS, reads),
            (TRANSFORMS, transforms),
            (PRODUCES, produces),
        )
        for target in targets
    ]
    run_facet: dict[str, Any] = {} if spec is None else {"spec": spec}
    facets = {
        RUN_FACET: run_facet,
        RUN_CLOSURE_FACET: {"projection": projection},
    }
    return _node("run", slug, title, facets, relations)


def assessment_node(
    slug: str,
    *,
    title: str,
    spec: str,
    run: str,
    proposition: str,
    outcome: str,
    interpretation_rule: str,
    target: AssessedTarget,
    estimates: Mapping[str, Decimal] | None = None,
    uncertainty: Uncertainty = None,
    curves: Mapping[str, tuple[CurvePoint, ...]] | None = None,
) -> Node:
    value = AssessmentValue(
        spec=spec,
        run=local_id("run", run),
        proposition=proposition,
        outcome=outcome,
        interpretation_rule=interpretation_rule,
        target=target,
        estimates={} if estimates is None else estimates,
        uncertainty=uncertainty,
        curves={} if curves is None else curves,
    )
    node_id = f"assessment:{slug}"
    facet = {
        "spec": spec,
        "run": run,
        "proposition": proposition,
        "outcome": outcome,
        "interpretation_rule": interpretation_rule,
        "standing": target.standing,
        "typed": v1.encode(value.typed_projection()).decode("utf-8"),
    }
    relations = [
        Relation(source=node_id, predicate=ASSESSES, target=proposition),
        Relation(source=node_id, predicate=PRODUCED_BY, target=run),
    ]
    return _node("assessment", slug, title, {ASSESSMENT_FACET: facet}, relations)


def verification_node(
    slug: str,
    *,
    title: str,
    assessment: str,
    assessment_ref: str,
    scope: str,
    verdict: str,
    supersedes: str | None = None,
    derivation: tuple[str, str] | None = None,
) -> Node:
    """`assessment` is the assessment **identity** the verification is about —
    what the lifecycle table matches on — and `assessment_ref` is the corpus
    address the `verifies` edge binds. The two are different facts: an identity
    survives a corpus that never held the record, and an address does not.

    `derivation` names the two runs the verdict was derived from, so a later
    audit can recompute it. It is optional because a stored verification that
    names neither is not malformed — it is simply one the audit cannot check."""
    facet: dict[str, Any] = {"assessment": assessment, "scope": scope, "verdict": verdict}
    if supersedes is not None:
        facet["supersedes"] = supersedes
    if derivation is not None:
        facet["derivation"] = {"original": derivation[0], "replayed": derivation[1]}
    return _node(
        "verification",
        slug,
        title,
        {VERIFICATION_FACET: facet},
        [Relation(source=f"verification:{slug}", predicate=VERIFIES, target=assessment_ref)],
    )


def analysis_spec_node(spec: FrozenSpec) -> Node:
    """A frozen spec as a stored record: its identity and its canonical
    projection text — the run record's pattern, so a `Decimal` parameter
    round-trips and the identity is the text's digest by construction."""
    if type(spec) is not FrozenSpec:
        raise MalformedRecord("analysis_spec_node requires a FrozenSpec")
    projection = v1.encode(frozen_projection(spec)).decode("utf-8")
    facet = {"identity": spec.identity, "projection": projection}
    return _node("analysis-spec", spec.identity, f"spec {spec.identity[:12]}", {ANALYSIS_SPEC_FACET: facet}, ())


def analysis_spec_value(node: Node, *, profile: ProfileSpec) -> FrozenSpec:
    """The frozen spec a stored record carries, restored and refused on any
    disagreement between its text, its identity and its id."""
    if node.kind != "analysis-spec":
        raise MalformedRecord(f"{node.id}: not an analysis-spec record")
    facet = _facet(node, ANALYSIS_SPEC_FACET)
    if (
        facet is None
        or set(facet) != {"identity", "projection"}
        or type(facet["identity"]) is not str
        or type(facet["projection"]) is not str
    ):
        raise MalformedRecord(f"{node.id}: an analysis-spec facet is exactly {{identity, projection}}")
    spec = restore(facet["identity"], facet["projection"].encode("utf-8"), profile=profile)
    if node.id != typed_ref("analysis-spec", spec.identity):
        raise MalformedRecord(f"{node.id}: the record id is not the spec identity")
    return spec


def retraction_node(
    *,
    title: str,
    target: NodeTarget | RouteTarget | SnapshotTarget,
    reason: str,
    rationale: str,
    grounds: Sequence[str],
    actor: str,
    event_token: str,
    successor: str | None = None,
) -> Node:
    if isinstance(target, NodeTarget):
        target_mapping = {
            "arm": "node",
            "ref": target.ref,
            "resolved": target.resolved,
            "content_identity": target.content_identity,
        }
    elif isinstance(target, RouteTarget):
        target_mapping = {
            "arm": "route",
            "dataset": target.dataset,
            "resolved": target.resolved,
            "content_identity": target.content_identity,
            "route_identity": target.route_identity,
        }
    elif isinstance(target, SnapshotTarget):
        if target.subject_kind not in SNAPSHOT_SUBJECT_KINDS:
            raise MalformedRecord(f"a snapshot target's subject kind is one of {SNAPSHOT_SUBJECT_KINDS}")
        if type(target.subject_identity) is not str or not _LOWER_HEX_64.fullmatch(target.subject_identity):
            raise MalformedRecord("a snapshot target's subject identity is 64 lower-hex characters")
        target_mapping = {
            "arm": "snapshot",
            "subject_kind": target.subject_kind,
            "subject_identity": target.subject_identity,
        }
    else:
        raise MalformedRecord("a retraction target arm is NodeTarget, RouteTarget or SnapshotTarget")
    if not all(type(value) is str and value for value in target_mapping.values()):
        raise MalformedRecord("a retraction target carries non-empty string fields")
    if type(reason) is not str:
        raise MalformedRecord("a retraction reason is a string")
    if reason not in RETRACTION_REASONS:
        raise MalformedRecord(f"retraction reason {reason!r} is outside the closed set {RETRACTION_REASONS}")
    if type(rationale) is not str or not rationale:
        raise MalformedRecord("a retraction rationale is a non-empty string")
    if isinstance(grounds, (str, bytes)) or not isinstance(grounds, Sequence):
        raise MalformedRecord("a retraction's grounds are a sequence of references")
    grounds_list = list(grounds)
    if not grounds_list or not all(type(ground) is str and ground for ground in grounds_list):
        raise MalformedRecord("a retraction names at least one string ground reference")
    actor = require_actor(actor)
    if type(actor) is not str or not actor or type(event_token) is not str or not event_token:
        raise MalformedRecord("a retraction carries actor and event attribution")
    if successor is not None and (type(successor) is not str or not successor):
        raise MalformedRecord("a retraction successor is a string reference when present")

    facet: dict[str, Any] = {
        "target": target_mapping,
        "reason": reason,
        "rationale": rationale,
        "grounds": grounds_list,
        "actor": actor,
        "event_token": event_token,
    }
    if successor is not None:
        facet["successor"] = successor
    try:
        slug = v1.digest("science.retraction.v1", facet)
    except LoneSurrogate as exc:
        raise MalformedRecord("a retraction identity field is not canonically encodable") from exc
    node_id = f"retraction:{slug}"
    relations = (
        [Relation(source=node_id, predicate=RETRACTS, target=target.ref)] if isinstance(target, NodeTarget) else []
    )
    relations.extend(Relation(source=node_id, predicate=GROUNDED_IN, target=ground) for ground in grounds_list)
    return _node("retraction", slug, title, {RETRACTION_FACET: facet}, relations)


@dataclass(frozen=True)
class CoreferenceAttestation:
    """The stored facet as a value. Endpoints are
    sorted; every text member is NFC."""

    endpoints: tuple[str, str]
    stance: int
    actor: str
    grounds: str
    event_token: str


def _coreference_text(value: object, location: str) -> str:
    if type(value) is not str or not value:
        raise MalformedRecord(f"a coreference attestation {location} is non-empty text")
    problem = identifiers.not_a_canonical_identifier(value)
    if problem is not None:
        raise MalformedRecord(f"a coreference attestation {location} is not in NFC: {problem}")
    return value


def _coreference_fields(facet: Mapping[str, Any]) -> CoreferenceAttestation:
    if set(facet) != {"endpoints", "stance", "actor", "grounds", "event_token"}:
        raise MalformedRecord(
            "a coreference attestation facet carries exactly endpoints, stance, actor, grounds and event_token"
        )
    endpoints = facet["endpoints"]
    if type(endpoints) is not list or len(endpoints) != 2:
        raise MalformedRecord("a coreference attestation names exactly two endpoints")
    left = _coreference_text(endpoints[0], "endpoint")
    right = _coreference_text(endpoints[1], "endpoint")
    if left == right:
        raise MalformedRecord(f"{left!r} is named as both endpoints; a self-pair is a claim with no content")
    if left > right:
        raise MalformedRecord("a coreference attestation stores its endpoints sorted")
    stance = facet["stance"]
    if type(stance) is not int or stance not in COREFERENCE_STANCES:
        raise MalformedRecord("a coreference stance is +1 or -1")
    return CoreferenceAttestation(
        (left, right),
        stance,
        _coreference_text(facet["actor"], "actor"),
        _coreference_text(facet["grounds"], "grounds"),
        _coreference_text(facet["event_token"], "event token"),
    )


def composite_value(node: Node) -> CompositeFacet:
    """The facet reader the base contract names for the kind — form only: grammar tag, shape tag, canonical
    nodes, canonical members. Membership of a node's term in its vocabulary
    is never read here."""
    from beliefs.composite import CompositeFacet, CompositeNode
    from beliefs.errors import ClaimError

    facet = _facet(node, COMPOSITE_FACET)
    if facet is None:
        raise MalformedRecord(f"{node.id}: a composite carries a {COMPOSITE_FACET!r} facet")
    if set(facet) != {"grammar", "shape", "nodes", "members"}:
        raise MalformedRecord(
            f"{node.id}: composite facet keys are grammar, shape, nodes, members; found {sorted(facet)}"
        )
    raw_nodes, raw_members = facet["nodes"], facet["members"]
    if not isinstance(raw_nodes, list) or not isinstance(raw_members, list):
        raise MalformedRecord(f"{node.id}: nodes and members are lists")
    nodes = []
    for entry in raw_nodes:
        if (
            not isinstance(entry, dict)
            or set(entry) != {"sort", "term"}
            or not all(isinstance(entry[k], str) for k in entry)
        ):
            raise MalformedRecord(f"{node.id}: a node is {{sort, term}} of strings")
        try:
            nodes.append(CompositeNode(entry["sort"], entry["term"]))
        except ClaimError as caught:  # the identifier checks are `Referent`'s, a ClaimError family
            raise MalformedRecord(f"{node.id}: {caught}") from caught
    try:
        return CompositeFacet(
            grammar=facet["grammar"], shape=facet["shape"], nodes=tuple(nodes), members=tuple(raw_members)
        )
    except MalformedRecord as caught:
        raise MalformedRecord(f"{node.id}: {caught}") from caught


def composite_node(value: Composite, *, title: str) -> Node:
    from beliefs.composite import Composite

    if type(value) is not Composite:
        raise MalformedRecord("composite_node writes a built Composite and nothing else")
    node_id = f"composite:{value.slug}"
    relations = [Relation(source=node_id, predicate=COMPOSES, target=ref) for ref in value.refs]
    return _node("composite", value.slug, title, {COMPOSITE_FACET: value.facet.projection()}, relations)


def coreference_attestation_value(node: Node) -> CoreferenceAttestation:
    """The facet reader the base contract names for the kind."""
    facet = _facet(node, COREFERENCE_ATTESTATION_FACET)
    if facet is None:
        raise MalformedRecord(f"{node.id}: a coreference attestation carries a {COREFERENCE_ATTESTATION_FACET!r} facet")
    try:
        return _coreference_fields(facet)
    except MalformedRecord as caught:
        raise MalformedRecord(f"{node.id}: {caught}") from caught


def coreference_attestation_node(
    *,
    title: str,
    endpoints: Sequence[str],
    stance: int,
    actor: str,
    grounds: str,
    event_token: str,
) -> Node:
    if isinstance(endpoints, (str, bytes)) or not isinstance(endpoints, Sequence) or len(endpoints) != 2:
        raise MalformedRecord("a coreference attestation names exactly two endpoints")
    named = [_coreference_text(endpoint, "endpoint") for endpoint in endpoints]
    facet: dict[str, Any] = {
        "endpoints": sorted(named),
        "stance": stance,
        "actor": require_actor(actor),
        "grounds": grounds,
        "event_token": event_token,
    }
    _coreference_fields(facet)
    try:
        slug = v1.digest(COREFERENCE_ATTESTATION_DOMAIN, facet)
    except LoneSurrogate as exc:
        raise MalformedRecord("a coreference attestation identity field is not canonically encodable") from exc
    return _node("coreference-attestation", slug, title, {COREFERENCE_ATTESTATION_FACET: facet}, ())


def source_assertion_value(node: Node) -> SourceAssertion:
    """Decode a stored `source-assertion` node and check its id and anchor edge."""
    facet = _facet(node, SOURCE_ASSERTION_FACET)
    if facet is None:
        raise MalformedRecord(f"{node.id}: a source assertion carries a {SOURCE_ASSERTION_FACET!r} facet")
    try:
        value = source_assertion_from_stored(facet, node.relations)
    except MalformedRecord as caught:
        raise MalformedRecord(f"{node.id}: {caught}") from caught
    if node.id != value.id:
        raise MalformedRecord(f"{node.id}: the id does not recompute from the facet; its address is {value.id}")
    return value


def exposure_event_value(node: Node) -> ExposureEvent:
    facet = _facet(node, EXPOSURE_EVENT_FACET)
    if facet is None:
        raise MalformedRecord(f"{node.id}: an exposure event carries a {EXPOSURE_EVENT_FACET!r} facet")
    try:
        value = exposure_event_from_facet(facet)
        if value.facet() != facet:
            raise MalformedRecord("the stored facet is not the canonical form of the event it decodes to")
    except MalformedRecord as caught:
        raise MalformedRecord(f"{node.id}: {caught}") from caught
    if node.id != value.id:
        raise MalformedRecord(f"{node.id}: the id does not recompute from the facet; its address is {value.id}")
    return value


def reservation_assignment_value(node: Node) -> ReservationAssignment:
    facet = _facet(node, RESERVATION_ASSIGNMENT_FACET)
    if facet is None:
        raise MalformedRecord(f"{node.id}: a reservation assignment carries a {RESERVATION_ASSIGNMENT_FACET!r} facet")
    try:
        value = reservation_assignment_from_facet(facet)
        if value.facet() != facet:
            raise MalformedRecord("the stored facet is not the canonical form of the assignment it decodes to")
    except MalformedRecord as caught:
        raise MalformedRecord(f"{node.id}: {caught}") from caught
    if node.id != value.id:
        raise MalformedRecord(f"{node.id}: the id does not recompute from the facet; its address is {value.id}")
    return value


def exposure_event_relations(value: ExposureEvent) -> list[Relation]:
    source = value.id
    return [
        *(Relation(source=source, predicate=EXPOSES, target=ref) for ref in value.subjects),
        *(Relation(source=source, predicate=CONCERNS, target=ref) for ref in value.propositions),
        *(Relation(source=source, predicate=ATTESTED_BY, target=ref) for ref in value.kernel_evidence()),
    ]


def reservation_assignment_relations(value: ReservationAssignment) -> list[Relation]:
    source = value.id
    relations = [
        *(Relation(source=source, predicate=CONSIDERS, target=ref) for ref in value.events),
        *(Relation(source=source, predicate=EVIDENCED_BY, target=ref) for ref in value.kernel_evidence()),
        *(Relation(source=source, predicate=FLAGS, target=ref) for ref in value.flagged or ()),
        *(Relation(source=source, predicate=REPORTS, target=ref) for ref in value.kernel_prior_runs()),
    ]
    if value.scope:
        relations.append(Relation(source=source, predicate=CONCERNS, target=value.scope))
    if value.applies:
        relations.append(Relation(source=source, predicate=APPLIES, target=value.applies))
    return relations


def source_assertion_node(value: SourceAssertion, *, title: str, body: str = "") -> Node:
    """Build a stamped `source-assertion` record from its typed value."""
    if type(value) is not SourceAssertion:
        raise MalformedRecord("source_assertion_node writes a SourceAssertion and nothing else")
    return _node(
        "source-assertion",
        value.identity(),
        title,
        {SOURCE_ASSERTION_FACET: value.facet()},
        value.relations(),
        body=body,
    )


def exposure_event_node(value: ExposureEvent, *, title: str, body: str = "") -> Node:
    if type(value) is not ExposureEvent:
        raise MalformedRecord("exposure_event_node writes an ExposureEvent and nothing else")
    return _node(
        "exposure-event",
        value.identity(),
        title,
        {EXPOSURE_EVENT_FACET: value.facet()},
        exposure_event_relations(value),
        body=body,
    )


def reservation_assignment_node(value: ReservationAssignment, *, title: str, body: str = "") -> Node:
    if type(value) is not ReservationAssignment:
        raise MalformedRecord("reservation_assignment_node writes a ReservationAssignment and nothing else")
    return _node(
        "reservation-assignment",
        value.identity(),
        title,
        {RESERVATION_ASSIGNMENT_FACET: value.facet()},
        reservation_assignment_relations(value),
        body=body,
    )


def holdings_observation_node(observation: HoldingsObservation) -> Node:
    if type(observation) is not HoldingsObservation:
        raise MalformedRecord("holdings_observation_node requires a HoldingsObservation")
    slug = observation.identity()
    return _node(
        HOLDINGS_OBSERVATION_KIND,
        slug,
        f"Holdings observation {slug[:12]}",
        {HOLDINGS_OBSERVATION_FACET: observation.facet()},
        (),
    )
