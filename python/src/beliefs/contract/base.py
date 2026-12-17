"""The `science` base contract — the kernel-owned structure of a ``Claim``.

The vocabulary splits along the base/domain line: this
contract owns the claim grammar version, the closed quantifier and polarity tag
sets, the layer vocabulary, and the canonical byte encoding of every kernel tag.
Operators, dimensions and sorts are **domain-issued without exception** — the
base contract may not issue one.

**A tag's canonical bytes are its symbol.** The base contract must fix the
closed sets and their bytes, not their spelling, and an implementation must not
choose a different serialization for a tag. Those are one requirement, not two:
what must not happen is an implementation deciding the bytes for itself. So the
contract declares the encoding rule (``tag_encoding``) and the symbols, and the
bytes follow from both.

The alternative — a second, independent encoding per tag, so a symbol could be
renamed without re-minting — was considered and rejected. It buys renaming of a
closed set of ten kernel tags, which nothing needs, and it costs every tag a
second name that something must keep in correspondence. A term that is
*authored and stable* and *enters claim identity* is exactly what a tag symbol
is, and changing one is therefore a severe change, which is the intended answer
rather than a problem to engineer around.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import final

from beliefs.contract.facets import FacetDecl, parse_facet_declarations
from beliefs.errors import MalformedContract, TagCollision, UnparsedContract
from beliefs.identity import v1
from beliefs.sealed import sealed

__all__ = [
    "COMPOSES_SIGNATURE",
    "COMPOSITE_GRAMMAR",
    "ESTIMAND_GRAMMAR",
    "MEASUREMENT_GRAMMAR_VERSION",
    "SUPPORTED_BINDING_KINDS",
    "SUPPORTED_CARDINALITIES",
    "SUPPORTED_CONVERSION_KINDS",
    "SUPPORTED_ESTIMAND_ARITIES",
    "SUPPORTED_ESTIMAND_DOMAINS",
    "SUPPORTED_ESTIMAND_EXCHANGES",
    "SUPPORTED_ESTIMAND_FORMS",
    "SUPPORTED_ESTIMAND_INCREMENTS",
    "SUPPORTED_ESTIMAND_LEVEL_SOURCES",
    "SUPPORTED_ESTIMAND_NULLS",
    "SUPPORTED_ESTIMAND_OUTPUTS",
    "SUPPORTED_ESTIMAND_PARAMETER_TYPINGS",
    "SUPPORTED_ESTIMAND_REFERENCE_KINDS",
    "SUPPORTED_ESTIMAND_RESPONSE_REVERSALS",
    "SUPPORTED_ESTIMAND_RESPONSE_TRANSFORMATIONS",
    "SUPPORTED_ESTIMAND_RESTRICTION_FORMS",
    "SUPPORTED_ESTIMAND_REVERSALS",
    "SUPPORTED_ESTIMAND_STANDING_CLASSES",
    "SUPPORTED_ESTIMAND_TIES",
    "SUPPORTED_ESTIMAND_UNCERTAINTY_PROPAGATION",
    "SUPPORTED_EVIDENCE_MODES",
    "SUPPORTED_FORMS",
    "SUPPORTED_LEVELS_OF_MEASUREMENT",
    "SUPPORTED_MAPPING_TYPES",
    "SUPPORTED_MONOTONE_DIRECTIONS",
    "SUPPORTED_PLACEMENTS",
    "SUPPORTED_ROLE_CATEGORIES",
    "SUPPORTED_SCALE_ORIENTATIONS",
    "SUPPORTED_SCOPE_RELATIONS",
    "SUPPORTED_TRANSFORMATION_DOMAINS",
    "SUPPORTED_TRANSFORMATION_KINDS",
    "SUPPORTED_UNCERTAINTY_KINDS",
    "SUPPORTED_VALUE_TYPES",
    "BaseContract",
    "ClaimGrammar",
    "CompositeGrammar",
    "EstimandGrammar",
    "FacetUse",
    "KindDecl",
    "MeasurementGrammar",
    "RelationDecl",
    "ReservedRole",
    "ScopeGrammar",
    "TimeRoles",
    "load_base_contract",
    "packaged_base",
    "parse_base_contract",
    "supports_base_repin",
]

BASE_CONTRACT_DOMAIN = "science.contract.v1"
TAG_ENCODING = "science.identity.v1"

_TAG = re.compile(r"^[a-z][a-z0-9-]*$")

_MINT = object()
"""The parser's own token, required by ``BaseContract._parsed``.

**What this achieves, stated exactly, because it is less than the TypeScript
side's brand.** There, ``#minted`` cannot be installed from outside the class
body — that is a language guarantee, and a forgery is impossible rather than
inconvenient. Python has no module privacy: ``object.__new__(BaseContract)``
followed by ``object.__setattr__`` reproduces what ``_parsed`` does, in two
lines, with nothing here consulted. So this token cannot make provenance
unforgeable, and does not claim to.

What it does is remove ``_parsed`` from the set of **ordinary** routes. Before
it, a caller with no intent to forge anything could reach a real ``BaseContract``
through a method that merely looked internal, and every downstream check would
believe it. After it, reaching one means reaching for ``object.__new__`` or a
private module attribute — a raw write, where the boundary is bypassed rather
than defeated, and which belongs to the audit surface. The
distinction worth keeping is between a hole and a documented limit.
"""

_CONTRACT_FIELDS = frozenset(
    {
        "contract",
        "version",
        "time_roles",
        "claim_grammar",
        "estimand_grammar",
        "measurement_grammar",
        "composite_grammar",
        "scope_grammar",
        "kinds",
        "relations",
        "facets",
    }
)
_GRAMMAR_FIELDS = frozenset(
    {
        "version",
        "tag_encoding",
        "quantifiers",
        "polarities",
        "sign_inapt_tag",
        "forms",
        "layers",
        "role_categories",
        "binding_kinds",
        "mapping_types",
        "placements",
        "reserved_roles",
    }
)
CLAIM_GRAMMAR_VERSION = 2
"""The one claim-grammar version this implementation reads. A v1 grammar has
operators with positional slots, which nothing here can type any longer."""
SUPPORTED_FORMS = ("polar", "null")
"""A claim's form. The second tag is the *string* ``"null"``; a YAML null value
in any closed set is refused as a malformed tag."""
SUPPORTED_ROLE_CATEGORIES = ("set", "temporal", "class", "pattern")
SUPPORTED_BINDING_KINDS = ("release", "dataset", "scheme", "selection", "run-output", "world-kind")
SUPPORTED_MAPPING_TYPES = ("exact", "narrower", "broader", "contextual")
SUPPORTED_PLACEMENTS = ("claim", "applicability")
"""The five claim-grammar closed sets base v2 adds (design §8.1). As with the
estimand sets, a contract must declare each exactly: wider would route a tag no
code operates, narrower would make a kernel tag unreachable."""
_RESERVED_ROLE_FIELDS = frozenset({"world_kind"})
_SUPPORTED_RESERVED_ROLES = ("within-model",)
"""The reserved role names typing admits on every operator; the table's key set
is a closed set like the others and must match exactly."""
_ESTIMAND_GRAMMAR_FIELDS = frozenset(
    {
        "tag_encoding",
        "reversals",
        "parameter_typings",
        "version",
        "restriction_forms",
        "response_reversals",
        "increments",
        "domains",
        "reference_kinds",
        "nulls",
        "standing_classes",
        "forms",
        "uncertainty_propagation",
        "ties",
        "arities",
        "outputs",
        "uncertainty_kinds",
        "level_sources",
        "exchanges",
        "response_transformations",
    }
)
_MEASUREMENT_GRAMMAR_FIELDS = frozenset(
    {
        "version",
        "tag_encoding",
        "value_types",
        "levels_of_measurement",
        "scale_orientations",
        "transformation_kinds",
        "monotone_directions",
        "transformation_domains",
        "conversion_kinds",
        "cardinalities",
        "evidence_modes",
    }
)
MEASUREMENT_GRAMMAR_VERSION = 1
SUPPORTED_VALUE_TYPES = ("level", "difference", "ratio")
SUPPORTED_LEVELS_OF_MEASUREMENT = ("nominal", "ordinal", "interval", "ratio")
SUPPORTED_SCALE_ORIENTATIONS = ("higher-is-more", "higher-is-less")
SUPPORTED_TRANSFORMATION_KINDS = ("identity", "affine", "logarithm", "monotone")
SUPPORTED_MONOTONE_DIRECTIONS = ("increasing", "decreasing")
SUPPORTED_TRANSFORMATION_DOMAINS = ("real", "nonnegative", "positive", "unit-interval")
SUPPORTED_CONVERSION_KINDS = ("multiplicative", "affine")
SUPPORTED_CARDINALITIES = ("one-to-one", "many-to-one", "one-to-many", "many-to-many")
SUPPORTED_EVIDENCE_MODES = ("observation", "annotation", "simulation", "derivation", "literature-extraction")

SUPPORTED_ESTIMAND_FORMS = ("contrast", "quantity", "law-parameters", "event-locked", "association", "enrichment")
SUPPORTED_ESTIMAND_ARITIES = ("one", "two", "k", "n", "not-applicable")
SUPPORTED_ESTIMAND_RESPONSE_TRANSFORMATIONS = (
    "invariant-strictly-increasing",
    "equivariant-positive-affine",
    "equivariant-affine",
    "invariant-positive-scaling",
    "fixed",
    "none",
    "by-parameters",
)
SUPPORTED_ESTIMAND_REVERSALS = ("invariant", "complement", "negate", "reciprocal", "undefined", "not-applicable")
SUPPORTED_ESTIMAND_RESPONSE_REVERSALS = ("invariant", "complement", "negate", "undefined", "not-applicable")
SUPPORTED_ESTIMAND_EXCHANGES = ("symmetric", "directed", "not-applicable")
SUPPORTED_ESTIMAND_TIES = ("undefined", "midrank", "ignored", "not-applicable")
SUPPORTED_ESTIMAND_OUTPUTS = (
    "response-difference",
    "response-level",
    "response-log-level",
    "dimensionless",
    "declared",
)
SUPPORTED_ESTIMAND_PARAMETER_TYPINGS = (
    "independent",
    "response-level",
    "response-difference",
    "response-log-level",
    "dimensionless",
)
SUPPORTED_ESTIMAND_DOMAINS = (
    "real",
    "nonnegative",
    "positive",
    "unit-interval",
    "signed-unit-interval",
    "not-applicable",
)
SUPPORTED_ESTIMAND_NULLS = ("zero", "one", "half", "none")
SUPPORTED_ESTIMAND_INCREMENTS = ("linear", "none", "not-applicable")
SUPPORTED_ESTIMAND_UNCERTAINTY_PROPAGATION = ("exact", "recompute", "none")
SUPPORTED_ESTIMAND_LEVEL_SOURCES = ("role-terms", "rule-classes", "axis", "roles")
SUPPORTED_ESTIMAND_REFERENCE_KINDS = ("value", "null")
SUPPORTED_ESTIMAND_RESTRICTION_FORMS = ("term", "interval", "union", "time-interval", "rule")
SUPPORTED_ESTIMAND_STANDING_CLASSES = ("empirical", "model", "calibrated-model")

_COMPOSITE_GRAMMAR_FIELDS = frozenset({"version", "shapes"})
_SCOPE_GRAMMAR_FIELDS = frozenset({"version", "relations"})
SCOPE_GRAMMAR_VERSION = 1
SUPPORTED_SCOPE_RELATIONS = ("equal", "narrower")
"""The relations a domain may declare between two leaf scopes (scope
containment design §4). `broader` is the inverse comparison result, never a
second declaration spelling; any other tag would route a relation no comparison
operates."""
SUPPORTED_SHAPES = ("dag",)
"""The shapes this implementation derives. A contract naming a
shape outside this set is refused at parse: a profile carrying `pag` would
otherwise run `dag` classification under another shape's name."""
SUPPORTED_UNCERTAINTY_KINDS = ("interval", "standard-error", "covariance")
"""The three estimand closed sets this implementation operates. A contract
must declare each set exactly: widening would route a new tag through an
existing operation, while narrowing would declare less than the kernel does."""
_RELATION_FIELDS = frozenset({"group", "sources", "targets"})
_RELATION_OPTIONAL = frozenset({"same_kind"})
_RELATION_GROUPS = ("world", "lifecycle")
ESTIMAND_GRAMMAR = "science.estimand.v4"
COMPOSITE_GRAMMAR = "science.composite.v1"
"""The tag a stored composite facet carries under `grammar`."""
COMPOSES_SIGNATURE = (("composite",), ("proposition",))
"""`composes`' one signature: a composite composes
propositions, and nothing else composes anything. Declared here rather than
spelled inline so the parser and its message read from one statement."""


@dataclass(frozen=True)
class ReservedRole:
    """A role name the kernel admits on every operator: its referent is a record
    of ``world_kind``, a world kind this contract declares."""

    world_kind: str


@dataclass(frozen=True)
class ClaimGrammar:
    """The closed sets a claim's structure draws from."""

    version: int
    quantifiers: tuple[str, ...]
    polarities: tuple[str, ...]
    sign_inapt_tag: str
    layers: tuple[str, ...]
    forms: tuple[str, ...]
    role_categories: tuple[str, ...]
    binding_kinds: tuple[str, ...]
    mapping_types: tuple[str, ...]
    placements: tuple[str, ...]
    reserved_roles: Mapping[str, ReservedRole]

    @property
    def polarity_tags(self) -> tuple[str, ...]:
        """Every inhabitant of the polarity position, which is **always emitted**.

        The position carries ``sign_inapt_tag`` for the unit inhabitant
        rather than being absent, so ``π_claim``'s shape depends on the claim's
        own content and never on a contract field. A ``sign_apt`` flip therefore
        cannot re-project a stored claim.
        """
        return (*self.polarities, self.sign_inapt_tag)


@dataclass(frozen=True)
class EstimandGrammar:
    """Closed structural tags operated by the v2 estimand reader."""

    version: int
    forms: tuple[str, ...]
    arities: tuple[str, ...]
    response_transformations: tuple[str, ...]
    reversals: tuple[str, ...]
    response_reversals: tuple[str, ...]
    exchanges: tuple[str, ...]
    ties: tuple[str, ...]
    outputs: tuple[str, ...]
    parameter_typings: tuple[str, ...]
    domains: tuple[str, ...]
    nulls: tuple[str, ...]
    increments: tuple[str, ...]
    uncertainty_propagation: tuple[str, ...]
    uncertainty_kinds: tuple[str, ...]
    level_sources: tuple[str, ...]
    reference_kinds: tuple[str, ...]
    restriction_forms: tuple[str, ...]
    standing_classes: tuple[str, ...]

    def projection(self) -> dict[str, object]:
        return {"version": self.version, **{name: sorted(getattr(self, name)) for name in _ESTIMAND_TAGS}}


_ESTIMAND_TAGS = {
    "forms": SUPPORTED_ESTIMAND_FORMS,
    "arities": SUPPORTED_ESTIMAND_ARITIES,
    "response_transformations": SUPPORTED_ESTIMAND_RESPONSE_TRANSFORMATIONS,
    "reversals": SUPPORTED_ESTIMAND_REVERSALS,
    "response_reversals": SUPPORTED_ESTIMAND_RESPONSE_REVERSALS,
    "exchanges": SUPPORTED_ESTIMAND_EXCHANGES,
    "ties": SUPPORTED_ESTIMAND_TIES,
    "outputs": SUPPORTED_ESTIMAND_OUTPUTS,
    "parameter_typings": SUPPORTED_ESTIMAND_PARAMETER_TYPINGS,
    "domains": SUPPORTED_ESTIMAND_DOMAINS,
    "nulls": SUPPORTED_ESTIMAND_NULLS,
    "increments": SUPPORTED_ESTIMAND_INCREMENTS,
    "uncertainty_propagation": SUPPORTED_ESTIMAND_UNCERTAINTY_PROPAGATION,
    "uncertainty_kinds": SUPPORTED_UNCERTAINTY_KINDS,
    "level_sources": SUPPORTED_ESTIMAND_LEVEL_SOURCES,
    "reference_kinds": SUPPORTED_ESTIMAND_REFERENCE_KINDS,
    "restriction_forms": SUPPORTED_ESTIMAND_RESTRICTION_FORMS,
    "standing_classes": SUPPORTED_ESTIMAND_STANDING_CLASSES,
}


@dataclass(frozen=True)
class MeasurementGrammar:
    """The nine closed structural sets a measurement draws from."""

    version: int
    value_types: tuple[str, ...]
    levels_of_measurement: tuple[str, ...]
    scale_orientations: tuple[str, ...]
    transformation_kinds: tuple[str, ...]
    monotone_directions: tuple[str, ...]
    transformation_domains: tuple[str, ...]
    conversion_kinds: tuple[str, ...]
    cardinalities: tuple[str, ...]
    evidence_modes: tuple[str, ...]

    def projection(self) -> dict[str, object]:
        return {
            "version": self.version,
            "value_types": sorted(self.value_types),
            "levels_of_measurement": sorted(self.levels_of_measurement),
            "scale_orientations": sorted(self.scale_orientations),
            "transformation_kinds": sorted(self.transformation_kinds),
            "monotone_directions": sorted(self.monotone_directions),
            "transformation_domains": sorted(self.transformation_domains),
            "conversion_kinds": sorted(self.conversion_kinds),
            "cardinalities": sorted(self.cardinalities),
            "evidence_modes": sorted(self.evidence_modes),
        }


@dataclass(frozen=True)
class CompositeGrammar:
    """The closed set of shapes a composite may take. A shape is
    a derivation the kernel performs, never a domain's declaration."""

    version: int
    shapes: tuple[str, ...]

    def projection(self) -> dict[str, object]:
        return {"version": self.version, "shapes": list(self.shapes)}


@dataclass(frozen=True)
class ScopeGrammar:
    """The closed set of scope relations a domain contract may declare."""

    version: int
    relations: tuple[str, ...]

    def projection(self) -> dict[str, object]:
        return {"version": self.version, "relations": sorted(self.relations)}


@dataclass(frozen=True)
class FacetUse:
    required: bool
    covered: bool


@dataclass(frozen=True)
class KindDecl:
    name: str
    role: str
    domain: str | None
    facets: Mapping[str, FacetUse]

    def projection(self) -> dict[str, object]:
        projection: dict[str, object] = {
            "role": self.role,
            "facets": {
                key: {"required": use.required, "covered": use.covered} for key, use in sorted(self.facets.items())
            },
        }
        if self.domain is not None:
            projection["domain"] = self.domain
        return projection


@dataclass(frozen=True)
class RelationDecl:
    name: str
    group: str
    sources: tuple[str, ...]
    targets: tuple[str, ...]
    same_kind: bool = False
    """An instance's endpoints must be records of one kind.
    Admissible only where `sources` and `targets` are equal sets, so the rule
    can never name a pair the signature already forbids."""

    def projection(self) -> dict[str, object]:
        return {
            "group": self.group,
            "sources": sorted(self.sources),
            "targets": sorted(self.targets),
            "same_kind": self.same_kind,
        }


@sealed
@final
@dataclass(frozen=True, init=False)
class BaseContract:
    """**Parsed, never authored.**

    The same lock as ``ProfileSpec`` and ``Claim``, one link further up, and the
    link that makes theirs worth anything: a profile's refusal to be authored
    certifies that ``compile_profile`` ran, not that the documents were read. A
    hand-built contract types a claim against a grammar nobody wrote down, and
    the resulting claim is indistinguishable from a real one — including to the
    other implementation, which agrees with it exactly.

    ``content_identity`` is the sharper reason. It is derived here from the
    document, and it is what enters ``belief_input_digest``; a field-wise
    constructor would let it be supplied, so a contract could carry an identity
    attesting to a document it does not contain.
    """

    name: str
    version: int
    time_roles: TimeRoles
    claim_grammar: ClaimGrammar
    estimand_grammar: EstimandGrammar
    measurement_grammar: MeasurementGrammar
    composite_grammar: CompositeGrammar
    scope_grammar: ScopeGrammar
    kinds: Mapping[str, KindDecl]
    relations: Mapping[str, RelationDecl]
    facets: Mapping[str, FacetDecl]

    content_identity: str
    """Content-derived, and the half that enters ``belief_input_digest``.

    Over the **canonical projection**, not the raw bytes: reformatting must not
    move an identity, and raw bytes would make whitespace and key order
    significant. One consequence is worth naming — a **comment** is not in the
    projection, so editing one does not move this identity.
    """

    # As in `ProfileSpec`: the lock is this method. `@dataclass` will not
    # overwrite an `__init__` the class already defines, so `init=False` is a
    # backstop rather than the mechanism.
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise UnparsedContract(
            "BaseContract is parsed, never authored — use parse_base_contract(document, source=...). "
            "The contracts are the normative SSOT; an authored one would let a claim be typed "
            "against a claim grammar no document declares, and carry a content_identity for a document "
            "it does not contain."
        )

    @classmethod
    def _parsed(cls, token: object, **fields: object) -> BaseContract:
        if token is not _MINT:
            raise UnparsedContract(
                "BaseContract._parsed is the parser's own route and takes its mint token; "
                "use parse_base_contract(document, source=...) or load_base_contract(path)."
            )
        contract = object.__new__(cls)
        for name, value in fields.items():
            object.__setattr__(contract, name, value)
        return contract


def _mapping(value: object, where: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise MalformedContract(f"{where}: expected a mapping, found {type(value).__name__}")
    for key in value:
        if not isinstance(key, str):
            raise MalformedContract(f"{where}: key {key!r} is {type(key).__name__}, not a string")
    return value  # type: ignore[return-value]


def _exact_fields(mapping: dict[str, object], permitted: frozenset[str], where: str) -> None:
    unknown = sorted(set(mapping) - permitted)
    if unknown:
        raise MalformedContract(f"{where}: unknown field(s) {', '.join(unknown)}; refused, never ignored")
    missing = sorted(permitted - set(mapping))
    if missing:
        raise MalformedContract(f"{where}: missing field(s) {', '.join(missing)}")


def _exact_fields_or_empty(mapping: dict[str, object], permitted: frozenset[str], where: str) -> None:
    if not mapping:
        return
    unknown = sorted(set(mapping) - permitted)
    if unknown:
        raise MalformedContract(f"{where}: unknown field(s) {', '.join(unknown)}; refused, never ignored")
    if "facets" not in mapping:
        raise MalformedContract(f"{where}: missing field(s) facets")


def v1_domain_ok(domain: str) -> bool:
    try:
        v1.check_domain(domain)
    except Exception:  # noqa: BLE001 - any refusal means "not a domain"
        return False
    return True


def _positive_int(value: object, where: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise MalformedContract(f"{where}: expected a positive integer, found {value!r}")
    return value


def _tag(value: object, where: str) -> str:
    if not isinstance(value, str) or not _TAG.fullmatch(value):
        raise MalformedContract(f"{where}: {value!r} is not a tag; expected lowercase `[a-z][a-z0-9-]*`")
    return value


def _closed_set(value: object, where: str) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise MalformedContract(f"{where}: expected a non-empty list of tags, found {value!r}")
    tags = tuple(_tag(item, f"{where}[{i}]") for i, item in enumerate(value))
    seen: set[str] = set()
    for tag in tags:
        if tag in seen:
            raise TagCollision(f"{where}: {tag!r} appears twice in a closed set")
        seen.add(tag)
    return tags


def _require_operated(declared: tuple[str, ...], supported: tuple[str, ...], where: str) -> None:
    """Exact equality with the set this implementation operates (ruling P2): wider and narrower both refuse."""
    if set(declared) != set(supported):
        unoperable = sorted(set(declared) ^ set(supported))
        raise MalformedContract(
            f"{where} declares {sorted(declared)}, not the set this implementation operates "
            f"{sorted(supported)}; {unoperable} is not operable here (a later grammar version arrives with its "
            "interpretation, never ahead of it)"
        )


def _reserved_roles(value: object, kinds: Mapping[str, KindDecl], where: str) -> Mapping[str, ReservedRole]:
    roles: dict[str, ReservedRole] = {}
    table = _mapping(value, where)
    _require_operated(tuple(table), _SUPPORTED_RESERVED_ROLES, f"{where}:")
    for role_name, entry_value in table.items():
        role_where = f"{where}.{_tag(role_name, where)}"
        entry = _mapping(entry_value, role_where)
        _exact_fields(entry, _RESERVED_ROLE_FIELDS, role_where)
        world_kind = _tag(entry["world_kind"], f"{role_where}: world_kind")
        declared = kinds.get(world_kind)
        if declared is None or declared.role != "world":
            raise MalformedContract(
                f"{role_where}: world_kind {world_kind!r} is not a world kind this contract declares; a reserved "
                "role's referent is a record, and only a world kind is one"
            )
        roles[role_name] = ReservedRole(world_kind=world_kind)
    return MappingProxyType(roles)


def parse_base_contract(document: object, *, source: str) -> BaseContract:
    """Validate a parsed base-contract document, or refuse it."""
    root = _mapping(document, source)
    _exact_fields(root, _CONTRACT_FIELDS, source)

    name = root["contract"]
    if not isinstance(name, str) or name != "science":
        raise MalformedContract(f"{source}: the base contract's name is `science`, found {name!r}")

    grammar_where = f"{source}: claim_grammar"
    grammar = _mapping(root["claim_grammar"], grammar_where)
    _exact_fields(grammar, _GRAMMAR_FIELDS, grammar_where)

    encoding = grammar["tag_encoding"]
    if encoding != TAG_ENCODING:
        raise MalformedContract(
            f"{grammar_where}: tag_encoding is {encoding!r}, and this implementation encodes tags only under "
            f"{TAG_ENCODING!r}. Loading it under a different rule would be exactly the incidental re-encoding "
            "that a tag's canonical bytes rule out."
        )

    polarities = _closed_set(grammar["polarities"], f"{grammar_where}: polarities")
    sign_inapt_tag = _tag(grammar["sign_inapt_tag"], f"{grammar_where}: sign_inapt_tag")
    if sign_inapt_tag in polarities:
        raise TagCollision(
            f"{grammar_where}: sign_inapt_tag {sign_inapt_tag!r} is also an assertable polarity. "
            "`unsigned` says the operator has a sign and this claim asserts none; the inapt tag says the "
            "operator has no sign to assert. One tag cannot carry both."
        )

    grammar_version = _positive_int(grammar["version"], f"{grammar_where}: version")
    if grammar_version != CLAIM_GRAMMAR_VERSION:
        raise MalformedContract(
            f"{grammar_where}: version is {grammar_version}, and this implementation reads claim grammar version "
            f"{CLAIM_GRAMMAR_VERSION} only"
        )
    v2_sets: dict[str, tuple[str, ...]] = {}
    for set_name, supported in (
        ("forms", SUPPORTED_FORMS),
        ("role_categories", SUPPORTED_ROLE_CATEGORIES),
        ("binding_kinds", SUPPORTED_BINDING_KINDS),
        ("mapping_types", SUPPORTED_MAPPING_TYPES),
        ("placements", SUPPORTED_PLACEMENTS),
    ):
        declared = _closed_set(grammar[set_name], f"{grammar_where}: {set_name}")
        _require_operated(declared, supported, f"{grammar_where}: {set_name}")
        v2_sets[set_name] = declared

    composite_where = f"{source}: composite_grammar"
    composite = _mapping(root["composite_grammar"], composite_where)
    _exact_fields(composite, _COMPOSITE_GRAMMAR_FIELDS, composite_where)
    composite_grammar = CompositeGrammar(
        version=_positive_int(composite["version"], f"{composite_where}: version"),
        shapes=_closed_set(composite["shapes"], f"{composite_where}: shapes"),
    )
    unsupported = sorted(set(composite_grammar.shapes) - set(SUPPORTED_SHAPES))
    if unsupported:
        raise MalformedContract(
            f"{composite_where}: shapes {unsupported} are not shapes this implementation derives ({SUPPORTED_SHAPES}); "
            "a later grammar version arrives with its classification, never ahead of it"
        )

    scope_where = f"{source}: scope_grammar"
    scope = _mapping(root["scope_grammar"], scope_where)
    _exact_fields(scope, _SCOPE_GRAMMAR_FIELDS, scope_where)
    scope_version = _positive_int(scope["version"], f"{scope_where}: version")
    if scope_version != SCOPE_GRAMMAR_VERSION:
        raise MalformedContract(
            f"{scope_where}: version is {scope_version}, and this implementation reads scope grammar version "
            f"{SCOPE_GRAMMAR_VERSION} only"
        )
    scope_grammar = ScopeGrammar(
        version=scope_version, relations=_closed_set(scope["relations"], f"{scope_where}: relations")
    )
    _require_operated(scope_grammar.relations, SUPPORTED_SCOPE_RELATIONS, f"{scope_where}: relations")

    estimand_where = f"{source}: estimand_grammar"
    estimand = _mapping(root["estimand_grammar"], estimand_where)
    _exact_fields(estimand, _ESTIMAND_GRAMMAR_FIELDS, estimand_where)
    if estimand["tag_encoding"] != TAG_ENCODING:
        raise MalformedContract(
            f"{estimand_where}: tag_encoding is {estimand['tag_encoding']!r}; this implementation encodes tags only "
            f"under {TAG_ENCODING!r}."
        )
    if _positive_int(estimand["version"], f"{estimand_where}: version") != 4:
        raise MalformedContract(f"{estimand_where}: expected version 4")
    estimand_grammar = EstimandGrammar(
        version=4, **{name: _closed_set(estimand[name], f"{estimand_where}: {name}") for name in _ESTIMAND_TAGS}
    )
    for tag_name, supported in _ESTIMAND_TAGS.items():
        _require_operated(getattr(estimand_grammar, tag_name), supported, f"{estimand_where}: {tag_name}")

    measurement_where = f"{source}: measurement_grammar"
    measurement = _mapping(root["measurement_grammar"], measurement_where)
    _exact_fields(measurement, _MEASUREMENT_GRAMMAR_FIELDS, measurement_where)
    if measurement["tag_encoding"] != TAG_ENCODING:
        raise MalformedContract(
            f"{measurement_where}: tag_encoding is {measurement['tag_encoding']!r}; this implementation encodes tags only "
            f"under {TAG_ENCODING!r}."
        )
    measurement_version = _positive_int(measurement["version"], f"{measurement_where}: version")
    if measurement_version != MEASUREMENT_GRAMMAR_VERSION:
        raise MalformedContract(
            f"{measurement_where}: version is {measurement_version}, and this implementation reads measurement grammar "
            f"version {MEASUREMENT_GRAMMAR_VERSION} only"
        )
    measurement_grammar = MeasurementGrammar(
        version=measurement_version,
        value_types=_closed_set(measurement["value_types"], f"{measurement_where}: value_types"),
        levels_of_measurement=_closed_set(
            measurement["levels_of_measurement"], f"{measurement_where}: levels_of_measurement"
        ),
        scale_orientations=_closed_set(measurement["scale_orientations"], f"{measurement_where}: scale_orientations"),
        transformation_kinds=_closed_set(
            measurement["transformation_kinds"], f"{measurement_where}: transformation_kinds"
        ),
        monotone_directions=_closed_set(
            measurement["monotone_directions"], f"{measurement_where}: monotone_directions"
        ),
        transformation_domains=_closed_set(
            measurement["transformation_domains"], f"{measurement_where}: transformation_domains"
        ),
        conversion_kinds=_closed_set(measurement["conversion_kinds"], f"{measurement_where}: conversion_kinds"),
        cardinalities=_closed_set(measurement["cardinalities"], f"{measurement_where}: cardinalities"),
        evidence_modes=_closed_set(measurement["evidence_modes"], f"{measurement_where}: evidence_modes"),
    )
    for set_name, declared, supported in (
        ("value_types", measurement_grammar.value_types, SUPPORTED_VALUE_TYPES),
        ("levels_of_measurement", measurement_grammar.levels_of_measurement, SUPPORTED_LEVELS_OF_MEASUREMENT),
        ("scale_orientations", measurement_grammar.scale_orientations, SUPPORTED_SCALE_ORIENTATIONS),
        ("transformation_kinds", measurement_grammar.transformation_kinds, SUPPORTED_TRANSFORMATION_KINDS),
        ("monotone_directions", measurement_grammar.monotone_directions, SUPPORTED_MONOTONE_DIRECTIONS),
        ("transformation_domains", measurement_grammar.transformation_domains, SUPPORTED_TRANSFORMATION_DOMAINS),
        ("conversion_kinds", measurement_grammar.conversion_kinds, SUPPORTED_CONVERSION_KINDS),
        ("cardinalities", measurement_grammar.cardinalities, SUPPORTED_CARDINALITIES),
        ("evidence_modes", measurement_grammar.evidence_modes, SUPPORTED_EVIDENCE_MODES),
    ):
        _require_operated(declared, supported, f"{measurement_where}: {set_name}")

    quantifiers = _closed_set(grammar["quantifiers"], f"{grammar_where}: quantifiers")
    layers = _closed_set(grammar["layers"], f"{grammar_where}: layers")
    facets = parse_facet_declarations(root["facets"], where=f"{source}: facets", namespace=None)
    kinds: dict[str, KindDecl] = {}
    for kind_name, body_value in _mapping(root["kinds"], f"{source}: kinds").items():
        where = f"{source}: kinds.{kind_name}"
        body = _mapping(body_value, where)
        _exact_fields_or_empty(body, frozenset({"domain", "facets", "role"}), where)
        role = body.get("role", "world")
        if role not in ("world", "prose"):
            raise MalformedContract(f"{where}: role is `world` or `prose`, found {role!r}")
        domain = body.get("domain")
        facet_values = _mapping(body.get("facets", {}), f"{where}.facets")
        if role == "prose":
            if domain is not None or set(facet_values) - {"display"}:
                raise MalformedContract(f"{where}: a prose kind carries no domain and no facet but display")
        elif body and (not isinstance(domain, str) or not v1_domain_ok(domain)):
            raise MalformedContract(f"{where}: a governed kind names a `science.<kind>.v<n>` domain")
        uses: dict[str, FacetUse] = {}
        for key, use_value in facet_values.items():
            if key not in facets:
                raise MalformedContract(f"{where}.facets: {key!r} is not a facet this contract declares")
            use = _mapping(use_value, f"{where}.facets.{key}")
            _exact_fields(use, frozenset({"required", "covered"}), f"{where}.facets.{key}")
            if not isinstance(use["required"], bool) or not isinstance(use["covered"], bool):
                raise MalformedContract(f"{where}.facets.{key}: required and covered are booleans")
            uses[key] = FacetUse(required=use["required"], covered=use["covered"])
        kind_domain = domain if isinstance(domain, str) and role == "world" and body else None
        kinds[kind_name] = KindDecl(kind_name, role, kind_domain, MappingProxyType(uses))

    claim_grammar = ClaimGrammar(
        version=grammar_version,
        quantifiers=quantifiers,
        polarities=polarities,
        sign_inapt_tag=sign_inapt_tag,
        layers=layers,
        forms=v2_sets["forms"],
        role_categories=v2_sets["role_categories"],
        binding_kinds=v2_sets["binding_kinds"],
        mapping_types=v2_sets["mapping_types"],
        placements=v2_sets["placements"],
        reserved_roles=_reserved_roles(grammar["reserved_roles"], kinds, f"{grammar_where}: reserved_roles"),
    )

    relations: dict[str, RelationDecl] = {}
    for relation_name, body_value in _mapping(root["relations"], f"{source}: relations").items():
        where = f"{source}: relations.{relation_name}"
        body = _mapping(body_value, where)
        _exact_fields({k: v for k, v in body.items() if k not in _RELATION_OPTIONAL}, _RELATION_FIELDS, where)
        if body["group"] not in _RELATION_GROUPS:
            raise MalformedContract(f"{where}: group is one of {', '.join(_RELATION_GROUPS)}, found {body['group']!r}")
        sources = _closed_set(body["sources"], f"{where}: sources")
        targets = _closed_set(body["targets"], f"{where}: targets")
        for kind in (*sources, *targets):
            if kind not in kinds:
                raise MalformedContract(f"{where}: {kind!r} is not a kind this contract declares")
        same_kind = body.get("same_kind", False)
        if not isinstance(same_kind, bool):
            raise MalformedContract(f"{where}: same_kind is a boolean, found {same_kind!r}")
        if same_kind and set(sources) != set(targets):
            raise MalformedContract(
                f"{where}: same_kind requires sources and targets to be equal sets; "
                f"{sorted(set(sources) ^ set(targets))} appear on one side only"
            )
        composes_sources, composes_targets = COMPOSES_SIGNATURE
        if relation_name == "composes" and (sources != composes_sources or targets != composes_targets):
            # `composes` has one signature, and it is
            # the kernel's, not a contract author's. A widened endpoint set would
            # let a composite compose something that is not a proposition, or a
            # record that is not a composite compose one, and every reader below
            # — the boundary's `restore_members`, `classify`, the audit — is
            # written against exactly this pair.
            raise MalformedContract(
                f"{where}: composes is {composes_sources[0]} \u2192 {composes_targets[0]}, "
                f"one signature and no other; found {list(sources)} \u2192 {list(targets)}"
            )
        relations[relation_name] = RelationDecl(relation_name, body["group"], sources, targets, same_kind)

    return BaseContract._parsed(
        _MINT,
        name=name,
        time_roles=_parse_time_roles(root["time_roles"], source),
        version=_positive_int(root["version"], f"{source}: version"),
        claim_grammar=claim_grammar,
        estimand_grammar=estimand_grammar,
        measurement_grammar=measurement_grammar,
        composite_grammar=composite_grammar,
        scope_grammar=scope_grammar,
        kinds=MappingProxyType(kinds),
        relations=MappingProxyType(relations),
        facets=MappingProxyType(facets),
        content_identity=v1.digest(BASE_CONTRACT_DOMAIN, root),
    )


def load_base_contract(path: Path) -> BaseContract:
    """Read and validate the base contract at ``path`` (duplicate keys refused)."""
    from beliefs.contract.document import load_document

    return parse_base_contract(load_document(path, source=str(path)), source=str(path))


@dataclass(frozen=True)
class TimeRoles:
    """The base's explicit semantic time names, never inferred from suffixes."""

    source: str
    duration: str
    frequency: str
    second: str
    hertz: str

    def projection(self) -> dict[str, str]:
        return {
            "source": self.source,
            "duration": self.duration,
            "frequency": self.frequency,
            "second": self.second,
            "hertz": self.hertz,
        }


def _parse_time_roles(value: object, source: str) -> TimeRoles:
    fields = _mapping(value, f"{source}: time_roles")
    _exact_fields(fields, frozenset({"source", "duration", "frequency", "second", "hertz"}), f"{source}: time_roles")
    parsed: dict[str, str] = {}
    for key, item in fields.items():
        pattern = r"[a-z][a-z0-9+.-]*:[a-z0-9._~:/-]+" if key == "source" else r"[a-z][a-z0-9-]*/[a-z][a-z0-9-]*"
        if not isinstance(item, str) or re.fullmatch(pattern, item) is None:
            raise MalformedContract(f"{source}: time_roles.{key} is not a canonical source/term")
        parsed[key] = item
    return TimeRoles(**parsed)


def packaged_base() -> BaseContract:
    """Read the package resource without depending on the profile compiler."""
    from importlib import resources

    from beliefs.contract.document import parse_document

    source = "beliefs/contracts/science/CONTRACT.yaml"
    text = resources.files("beliefs").joinpath("contracts/science/CONTRACT.yaml").read_text(encoding="utf-8")
    return parse_base_contract(parse_document(text, source=source), source=source)


BASE_REPIN = (
    "science:5423b2ed43eb2abaae7a15c6cfb84c9d15af3380e041bc8a00f780d3f270a945",
    "science:ec32efdd38f5f4774c1ebc1ea4a9518e567c7d3ebfd6db3c774a5a9c8dcb5322",
)


def supports_base_repin(from_pin: str, to_pin: str) -> bool:
    """Eligibility for offline qualification only."""
    return (from_pin, to_pin) == BASE_REPIN and to_pin == f"science:{packaged_base().content_identity}"
