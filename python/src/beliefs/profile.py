"""``ProfileSpec`` — the sole compiled runtime profile.

The second per-kind source of truth is **retired** rather than reconciled with
the first. There is one normative source — the `science`
base contract together with the activated domain contracts — and every runtime
artifact compiled from it:

    base contract  ─┐   (normative SSOT)
                    ├─▶  ProfileSpec  ─┬─▶  KindSpec set
    domain contracts┘   (compiled)     └─▶  claim schemas

Kind and facet declarations compile into one private registry alongside the claim
schemas: sorts, dimensions, templates, instantiations, bridges, estimand
declarations and duration conventions, with the admission index derived from the
instantiations. Operators (templates and bridges) belong to no kind.

**`ProfileSpec` resolves; contracts authorize**. The two roles must not
blur, and the sharp consequence is that **`ProfileSpec`'s own identity never
appears in `π_claim` or in the consulted set**. If a compiled artifact were an
identity authority, recompiling — a different merge order, a different compiler —
could move claim identity with no contract edit anywhere, which is
`KIND_DESCRIPTORS`' defect one level up. What enters `belief_input_digest` is the
set of **contract** identities, never the compiled artifact's.

``compiled_identity`` exists for a narrower job: it is the identity under which
*semantic-schema edits recompile and description edits do not.* It is derived from
the merged **schema projections** alone, so an editorial edit moves the contract
identity and leaves this one still. It is not an input to any claim.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from functools import cache
from importlib import resources
from types import MappingProxyType
from typing import TYPE_CHECKING, ClassVar, Literal, cast, final

from nodes.core.node import Node
from nodes.core.registry import KindSpec, Registry, Violation

from beliefs.contract.base import (
    BaseContract,
    ClaimGrammar,
    CompositeGrammar,
    EstimandGrammar,
    FacetUse,
    MeasurementGrammar,
    RelationDecl,
    ScopeGrammar,
    TimeRoles,
    packaged_base,
)
from beliefs.contract.coordination import CoordinationContract
from beliefs.contract.domain import (
    BridgeDecl,
    DimensionDecl,
    DomainContract,
    EstimandDecl,
    EventAnchorDecl,
    InstantiationDecl,
    QuantityDimension,
    RestrictionForm,
    SortBinding,
    TemplateDecl,
    _name,
)
from beliefs.contract.facets import FieldDecl
from beliefs.contract.functional import FunctionalDecl
from beliefs.contract.scope import (
    CompiledScopeRelation,
    ScopeEndpoint,
    ScopeRelationDecl,
    TermScopeEndpoint,
)
from beliefs.errors import (
    ContractMismatch,
    DuplicateContribution,
    MalformedContract,
    ProfileError,
    ShippedDomainNotFound,
    UnparsedContract,
    WithdrawnFromAuthoring,
)
from beliefs.identity import v1
from beliefs.patterns import IdentifierClass
from beliefs.scope_graph import ScopeGraph, compile_scope_graphs
from beliefs.sealed import sealed

if TYPE_CHECKING:
    from beliefs.contract.shipped import ShippedDomainRevision
    from beliefs.register import AssumptionsRegister

__all__ = [
    "SHIPPED_COORDINATION_VERSIONS",
    "CompiledAggregationRule",
    "CompiledAspects",
    "CompiledAssumptionKind",
    "CompiledBridge",
    "CompiledConstant",
    "CompiledConversion",
    "CompiledCoordinationKind",
    "CompiledDesign",
    "CompiledDimension",
    "CompiledDurationConvention",
    "CompiledEstimandDecl",
    "CompiledFacet",
    "CompiledFunctional",
    "CompiledIdentificationClass",
    "CompiledInstantiation",
    "CompiledKind",
    "CompiledMeasurements",
    "CompiledOperator",
    "CompiledProcedureKind",
    "CompiledQuantityKind",
    "CompiledRestrictionForm",
    "CompiledRole",
    "CompiledScopeRelation",
    "CompiledSelectionMechanism",
    "CompiledSort",
    "CompiledTemplate",
    "CompiledTransformation",
    "CompiledUnit",
    "ProfileSpec",
    "compile_profile",
    "shipped_assumptions_register",
    "shipped_base",
    "shipped_base_contract",
    "shipped_coordination",
    "shipped_domain_contract",
]

PROFILE_DOMAIN = "science.profile.v1"

_CLAIM_PLACEMENT = "claim"
"""The placement of a dimension a claim's qualifiers may carry; the other base
placement, `applicability`, is the estimand grammar's."""

_MINT = object()
"""`compile_profile`'s own token — see `beliefs.contract.base._MINT` for what a
token achieves in this language and what it cannot."""


@cache
def shipped_base_contract() -> BaseContract:
    """Parse the base contract carried by this package."""
    return packaged_base()


SHIPPED_COORDINATION_VERSIONS = (1, 2, 3, 4)


def shipped_coordination(version: int = 2) -> CoordinationContract:
    """The coordination contract carried by this package: versions 1–4, each parsed against its
    immediate predecessor. The default is normalised before the cache, so `shipped_coordination()` and
    `shipped_coordination(2)` are one object."""
    if type(version) is not int:
        # `True in (1, 2)` holds and `@cache` would conflate True with 1
        raise ProfileError(f"a coordination contract version is an exact int, not {version!r}")
    if version not in SHIPPED_COORDINATION_VERSIONS:
        raise ProfileError(f"this package ships coordination contract versions 1, 2, 3 and 4, not {version!r}")
    return _shipped_coordination(version)


@cache
def _shipped_coordination(version: int) -> CoordinationContract:
    from beliefs.contract.coordination import parse_coordination_contract
    from beliefs.contract.document import parse_document

    source = f"beliefs/contracts/coordination/v{version}/CONTRACT.yaml"
    text = (
        resources.files("beliefs")
        .joinpath(f"contracts/coordination/v{version}/CONTRACT.yaml")
        .read_text(encoding="utf-8")
    )
    predecessor = None if version == 1 else _shipped_coordination(version - 1)
    return parse_coordination_contract(parse_document(text, source=source), source=source, predecessor=predecessor)


@cache
def _shipped_domain_history(namespace: str) -> tuple[ShippedDomainRevision, ...]:
    from beliefs.contract.shipped import load_domain_history

    try:
        _name(namespace, "namespace")
    except MalformedContract as exc:
        raise ProfileError(f"this package ships no domain contract for namespace {namespace!r}") from exc
    domains = resources.files("beliefs").joinpath("domains")
    root = domains.joinpath(namespace)
    if not root.is_dir():
        if any(entry.name == namespace for entry in domains.iterdir()):
            raise ProfileError(f"shipped namespace {namespace!r} is not a directory")
        raise ShippedDomainNotFound(f"this package ships no domain contract for namespace {namespace!r}")
    return load_domain_history(
        namespace, base=shipped_base_contract(), read_text=lambda path: root.joinpath(path).read_text(encoding="utf-8")
    )


def _select_shipped_domain(namespace: str, content_identity: str | None) -> ShippedDomainRevision:
    if content_identity is not None and (
        type(content_identity) is not str or re.fullmatch(r"[0-9a-f]{64}", content_identity) is None
    ):
        raise ProfileError("a domain content_identity must be 64 lowercase hexadecimal characters")
    history = _shipped_domain_history(namespace)
    if content_identity is None:
        return history[-1]
    for revision in history:
        if revision.contract.content_identity == content_identity:
            return revision
    raise ShippedDomainNotFound(f"no shipped revision {content_identity!r} for namespace {namespace!r}")


@cache
def shipped_domain_contract(namespace: str, *, content_identity: str | None = None) -> DomainContract:
    """Select the current or exact revision after checking the entire shipped history."""
    return _select_shipped_domain(namespace, content_identity).contract


@cache
def shipped_assumptions_register(namespace: str, *, content_identity: str | None = None) -> AssumptionsRegister:
    """Select the register paired with the current or exact checked domain revision."""
    return _select_shipped_domain(namespace, content_identity).register


@cache
def shipped_base() -> ProfileSpec:
    """Compile the base-only runtime profile once per process."""
    return compile_profile(shipped_base_contract(), [])


@dataclass(frozen=True)
class CompiledCoordinationKind:
    fields: frozenset[str]
    query_versions: frozenset[str]

    def projection(self) -> dict[str, object]:
        return {"fields": sorted(self.fields), "query_versions": sorted(self.query_versions)}


@dataclass(frozen=True)
class CompiledSort:
    term: str
    binding: SortBinding
    identifier_class: IdentifierClass | None
    categories: frozenset[str]
    retired: bool
    contract: str

    def schema_projection(self) -> dict[str, object]:
        projection: dict[str, object] = {
            "binding": self.binding.projection(),
            "categories": sorted(self.categories),
            "retired": self.retired,
        }
        if self.identifier_class is not None:
            projection["identifier_class"] = {
                "prefix": self.identifier_class.prefix,
                "pattern": self.identifier_class.pattern,
            }
        return projection


@dataclass(frozen=True)
class CompiledFunctional:
    term: str
    contract: str
    declaration: FunctionalDecl

    def schema_projection(self) -> dict[str, object]:
        return self.declaration.schema_projection()


@dataclass(frozen=True)
class CompiledIdentificationClass:
    term: str
    licenses_layers: tuple[str, ...]
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {"licenses_layers": sorted(self.licenses_layers)}


@dataclass(frozen=True)
class CompiledDesign:
    term: str
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {}


@dataclass(frozen=True)
class CompiledSelectionMechanism:
    term: str
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {}


@dataclass(frozen=True)
class CompiledProcedureKind:
    term: str
    fills_within_model: bool
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {"fills_within_model": self.fills_within_model}


@dataclass(frozen=True)
class CompiledAggregationRule:
    term: str
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {}


@dataclass(frozen=True)
class CompiledAssumptionKind:
    term: str
    collapses: str
    particulars: tuple[str, ...]
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {"collapses": self.collapses, "particulars": sorted(self.particulars)}


@dataclass(frozen=True)
class CompiledMeasurements:
    sort: str
    quantity_kinds: frozenset[str]
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {"quantity_kinds": sorted(self.quantity_kinds)}


@dataclass(frozen=True)
class CompiledAspects:
    quantity_kind: str
    aspect_sorts: frozenset[str]
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {"aspect_sorts": sorted(self.aspect_sorts)}


CompiledRestrictionForm = RestrictionForm
"""A restriction form whose references are resolved term identifiers."""


@dataclass(frozen=True)
class CompiledDimension:
    term: str
    restriction_sort: str | None
    restriction: CompiledRestrictionForm | None
    placement: str
    applies_to: frozenset[str]
    """The operator terms (templates and bridges) a claim over which may carry
    this dimension, each resolved at compile."""
    retired: bool
    contract: str

    def schema_projection(self) -> dict[str, object]:
        projection: dict[str, object] = {
            "placement": self.placement,
            "applies_to": sorted(self.applies_to),
            "retired": self.retired,
        }
        if self.restriction_sort is not None:
            projection["restriction_sort"] = self.restriction_sort
        if self.restriction is not None:
            projection["restriction"] = self.restriction.schema_projection()
        return projection

    def claim_restriction_sort(self) -> str:
        assert self.placement == "claim" and self.restriction_sort is not None
        return self.restriction_sort


@dataclass(frozen=True)
class CompiledRole:
    name: str
    arity: str
    min: int
    max: int | None
    coefficients: bool
    constraint: frozenset[str]

    def projection(self) -> dict[str, object]:
        projection: dict[str, object] = {
            "arity": self.arity,
            "coefficients": self.coefficients,
            "constraint": sorted(self.constraint),
        }
        if self.arity == "many":
            projection["min"] = self.min
            if self.max is not None:
                projection["max"] = self.max
        return projection


@dataclass(frozen=True)
class CompiledTemplate:
    """A template, under its operator term ``<namespace>/<name>``: what enters ``π_claim``."""

    term: str
    roles: Mapping[str, CompiledRole]
    sign_apt: bool
    layers: tuple[str, ...]
    forms: tuple[str, ...]
    edge: tuple[str, str] | None
    """``(cause role, effect role)``, read by composites; ``None`` forms no edge."""
    retired: bool
    contract: str
    event_anchor: EventAnchorDecl | None = None

    def schema_projection(self) -> dict[str, object]:
        projection: dict[str, object] = {
            "roles": {name: role.projection() for name, role in self.roles.items()},
            "sign_apt": self.sign_apt,
            "layers": sorted(self.layers),
            "forms": sorted(self.forms),
            "retired": self.retired,
        }
        if self.edge is not None:
            projection["edge"] = {"cause": self.edge[0], "effect": self.edge[1]}
        if self.event_anchor is not None:
            projection["event_anchor"] = self.event_anchor.projection()
        return projection


@dataclass(frozen=True)
class CompiledInstantiation:
    """An instantiation with its template and every listed sort resolved to term
    identifiers. Its term is bookkeeping and never enters claim identity."""

    kind: ClassVar[Literal["instantiation"]] = "instantiation"
    term: str
    template: str
    roles: Mapping[str, frozenset[str]]
    retired: bool
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "template": self.template,
            "roles": {role: sorted(sorts) for role, sorts in self.roles.items()},
            "retired": self.retired,
        }


@dataclass(frozen=True)
class CompiledBridge:
    """A bridging relation, an operator of its own. Its roles are its template's
    and ``layers`` is the effective set: the declared narrowing, or the
    template's layers when it declares none."""

    kind: ClassVar[Literal["bridge"]] = "bridge"
    term: str
    template: str
    mapping: str
    roles: Mapping[str, frozenset[str]]
    layers: tuple[str, ...]
    retired: bool
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {
            "kind": self.kind,
            "template": self.template,
            "mapping": self.mapping,
            "roles": {role: sorted(sorts) for role, sorts in self.roles.items()},
            "layers": sorted(self.layers),
            "retired": self.retired,
        }


CompiledOperator = CompiledTemplate | CompiledBridge
"""An operator a claim names: a template or a bridge, both ``<namespace>/<name>``."""


@dataclass(frozen=True)
class CompiledEstimandDecl:
    """Whole-row estimand admission with resolved sort references."""

    kind: Literal["instantiation", "bridge"]
    target: str
    forms: tuple[str, ...]
    conditioning_sorts: frozenset[str]
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {"kind": self.kind, "forms": sorted(self.forms), "conditioning_sorts": sorted(self.conditioning_sorts)}


@dataclass(frozen=True)
class CompiledQuantityKind:
    term: str
    dimension: QuantityDimension
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {"dimension": dict(self.dimension) if isinstance(self.dimension, Mapping) else self.dimension}


@dataclass(frozen=True)
class CompiledUnit:
    term: str
    symbol: str
    quantity_kind: str
    external: Mapping[str, str] | None
    contract: str
    calendar: bool = False

    def schema_projection(self) -> dict[str, object]:
        projection: dict[str, object] = {
            "symbol": self.symbol,
            "quantity_kind": self.quantity_kind,
            "calendar": self.calendar,
        }
        if self.external is not None:
            projection["external"] = dict(self.external)
        return projection


@dataclass(frozen=True)
class CompiledConstant:
    term: str
    value: Fraction
    unit: str
    exact: bool
    value_text: str
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {"value": self.value_text, "unit": self.unit, "exact": self.exact}


@dataclass(frozen=True)
class CompiledConversion:
    term: str
    from_unit: str
    to_unit: str
    kind: str
    factor: Fraction
    offset: Fraction | None
    exact: bool
    error: Fraction | None
    constant: str | None
    constant_role: Literal["multiply", "divide"] | None
    number_text: Mapping[str, str]
    contract: str

    def schema_projection(self) -> dict[str, object]:
        projection: dict[str, object] = {
            "from": self.from_unit,
            "to": self.to_unit,
            "kind": self.kind,
            **self.number_text,
            "exact": self.exact,
        }
        if self.constant is not None:
            projection["constant"] = self.constant
            projection["constant_role"] = self.constant_role
        return projection


@dataclass(frozen=True)
class CompiledTransformation:
    term: str
    kind: str
    scale: Fraction | None
    offset: Fraction | None
    base: Fraction | None
    direction: str | None
    fixed: bool
    domain: str
    invertible: bool
    number_text: Mapping[str, str]
    contract: str

    def schema_projection(self) -> dict[str, object]:
        projection: dict[str, object] = {
            "kind": self.kind,
            **self.number_text,
            "fixed": self.fixed,
            "domain": self.domain,
            "invertible": self.invertible,
        }
        if self.direction is not None:
            projection["direction"] = self.direction
        return projection


@dataclass(frozen=True)
class CompiledDurationConvention:
    term: str
    conversion: str
    contract: str

    def schema_projection(self) -> dict[str, object]:
        return {"conversion": self.conversion}


@dataclass(frozen=True)
class CompiledKind:
    name: str
    role: str  # "world" | "prose" — coordination kinds carry "coordination"
    domain: str | None
    facets: Mapping[str, FacetUse]
    covered: tuple[str, ...]
    """The covered facets **sorted by key by code point** — coverage order is never
    the authored order, so one contract identity yields one stamp."""
    contract: str

    def projection(self) -> dict[str, object]:
        # No null anywhere: `science.identity.v1` refuses it. An undomained kind
        # simply carries no `domain` key; its role says what it is.
        projection: dict[str, object] = {
            "role": self.role,
            "facets": {k: {"required": u.required, "covered": u.covered} for k, u in sorted(self.facets.items())},
        }
        if self.domain is not None:
            projection["domain"] = self.domain
        return projection


@dataclass(frozen=True)
class CompiledFacet:
    key: str
    shape: str
    attaches_to: frozenset[str]
    fields: Mapping[str, FieldDecl]
    contract: str

    def projection(self) -> dict[str, object]:
        return {
            "shape": self.shape,
            "fields": {name: field.projection() for name, field in sorted(self.fields.items())},
            "attaches_to": sorted(self.attaches_to),
        }


@sealed
@final
@dataclass(frozen=True, init=False)
class ProfileSpec:
    """**Compiled, never authored.**

    There is no public field-wise constructor, and the mappings below are read-only
    views over private copies. Both are the same requirement as the opacity of `Claim`,
    one level up: an authored `ProfileSpec` would be the second per-kind source of
    truth that was retired, and a mutated one would carry a `compiled_identity`
    describing a profile that no longer exists.
    """

    kinds: Mapping[str, CompiledKind]
    facets: Mapping[str, CompiledFacet]
    relations: Mapping[str, RelationDecl]
    _registry: Registry
    claim_grammar: ClaimGrammar
    composite_grammar: CompositeGrammar
    estimand_grammar: EstimandGrammar
    scope_grammar: ScopeGrammar
    time_roles: TimeRoles
    defining_sources: Mapping[str, str]
    measurement_grammar: MeasurementGrammar
    sorts: Mapping[str, CompiledSort]
    dimensions: Mapping[str, CompiledDimension]
    templates: Mapping[str, CompiledTemplate]
    instantiations: Mapping[str, CompiledInstantiation]
    bridges: Mapping[str, CompiledBridge]
    estimands: Mapping[str, CompiledEstimandDecl]
    """Keyed by the compiled typed address of each declaration's target,
    ``instantiation:<namespace>/<name>`` or ``bridge:<namespace>/<name>``."""
    duration_conventions: Mapping[str, CompiledDurationConvention]
    functionals: Mapping[str, CompiledFunctional]
    identification_classes: Mapping[str, CompiledIdentificationClass]
    designs: Mapping[str, CompiledDesign]
    selection_mechanisms: Mapping[str, CompiledSelectionMechanism]
    procedure_kinds: Mapping[str, CompiledProcedureKind]
    aggregation_rules: Mapping[str, CompiledAggregationRule]
    assumption_kinds: Mapping[str, CompiledAssumptionKind]
    _measurement_declarations: tuple[CompiledMeasurements, ...]
    _aspect_declarations: tuple[CompiledAspects, ...]
    quantity_kinds: Mapping[str, CompiledQuantityKind]
    units: Mapping[str, CompiledUnit]
    constants: Mapping[str, CompiledConstant]
    conversions: Mapping[str, CompiledConversion]
    transformations: Mapping[str, CompiledTransformation]
    measurements: Mapping[str, frozenset[str]]
    scope_relations: Mapping[str, CompiledScopeRelation]
    """Every declared scope relation of the activated contracts, retired ones
    included, keyed by qualified relation term. Retirement is projected because it
    changes the comparison table (scope containment design §5)."""
    scope_graphs: Mapping[str, ScopeGraph]
    """The validated per-dimension graphs of the live scope relations. Derived
    from ``scope_relations``, so it is not separately projected into identity."""
    admission: Mapping[str, tuple[str, ...]]
    """The admission index: template term → the typed addresses
    ``instantiation:<namespace>/<name>`` of every instantiation of it across the
    activated contracts, retired ones included, sorted. Built from the contract
    set alone, so no answer read from it depends on activation order."""
    coordination_kinds: Mapping[str, CompiledCoordinationKind]
    coordination_address_root: str | None
    coordination_query_kinds: frozenset[str]
    coordination_query_relations: frozenset[str]
    coordination_shared_view_kinds: frozenset[str]
    """The coordination kinds this pin mints and revises at one owner-free root (v4 on)."""

    base_contract_identity: str
    """Unconditional: a derivation reading no base-profile facet at all
    still consults the base contract, because a base contract can reinterpret a
    kernel kind or a relation signature."""

    activated_contracts: Mapping[str, str]
    """Namespace → content identity, for the domains **activated** in this
    profile.

    **Activated is not consulted, and the two must never be conflated.** An
    activated-but-unconsulted contract contributes *nothing* to
    `belief_input_digest`; a computation that took
    ``activated_contracts.values()`` wholesale would move a belief because an
    unrelated domain was switched on, which is the defect the tests for an
    unconsulted contract exist to catch. This is a **resolution table** — what a claim's identifiers can be
    resolved against — and the consulted subset is whatever a derivation actually
    reaches. Nothing here computes it: the walk that would reaches through operator,
    instantiation, dimension, sort and binding triggers, not only facet namespaces.
    """

    compiled_identity: str

    # As in `Claim`: the lock is this method. `@dataclass` will not overwrite an
    # `__init__` the class already defines, so `init=False` is a backstop rather
    # than the mechanism.
    def __init__(self, *args: object, **kwargs: object) -> None:
        raise ProfileError(
            "ProfileSpec is compiled, never authored — use compile_profile(base, domains). "
            "The second per-kind source of truth was retired; an "
            "authored profile would reintroduce it, and one built field-wise could carry a "
            "compiled_identity that describes a different profile than its own contents."
        )

    @classmethod
    def _compiled(cls, token: object, **fields: object) -> ProfileSpec:
        if token is not _MINT:
            raise ProfileError(
                "ProfileSpec._compiled is compile_profile's own route and takes its mint token; "
                "use compile_profile(base, domains)."
            )
        spec = object.__new__(cls)
        for name, value in fields.items():
            object.__setattr__(spec, name, value)
        return spec

    def projection(self) -> dict[str, object]:
        """The canonical projection ``compiled_identity`` is taken over.

        Exposed because the property that merge order is inert is **not**
        enforced here: `science.identity.v1` sorts object keys at encode time, so
        any insertion order already yields the same bytes. What would break it is
        a shape change — carrying the templates as a **sequence** rather than a
        map keyed by term — and that is what a test can check.
        """
        coordination = None
        if self.coordination_address_root is not None:
            coordination = {
                "address_root": self.coordination_address_root,
                "kinds": {name: self.coordination_kinds[name].projection() for name in sorted(self.coordination_kinds)},
                "query_vocabulary": {
                    "kinds": sorted(self.coordination_query_kinds),
                    "relations": sorted(self.coordination_query_relations),
                },
            }
            if self.coordination_shared_view_kinds:
                coordination["shared_view_kinds"] = sorted(self.coordination_shared_view_kinds)
        return _projection(
            self.claim_grammar,
            self.estimand_grammar,
            self.measurement_grammar,
            self.composite_grammar,
            _ClaimTables(
                sorts=self.sorts,
                dimensions=self.dimensions,
                templates=self.templates,
                instantiations=self.instantiations,
                bridges=self.bridges,
                estimands=self.estimands,
                duration_conventions=self.duration_conventions,
                functionals=self.functionals,
                identification_classes=self.identification_classes,
                designs=self.designs,
                selection_mechanisms=self.selection_mechanisms,
                procedure_kinds=self.procedure_kinds,
                aggregation_rules=self.aggregation_rules,
                assumption_kinds=self.assumption_kinds,
                _measurement_declarations=self._measurement_declarations,
                _aspect_declarations=self._aspect_declarations,
                quantity_kinds=self.quantity_kinds,
                units=self.units,
                constants=self.constants,
                conversions=self.conversions,
                transformations=self.transformations,
            ),
            kinds=self.kinds,
            facets=self.facets,
            relations=self.relations,
            time_roles=self.time_roles,
            scope_grammar=self.scope_grammar,
            scope_relations=self.scope_relations,
            coordination=coordination,
        )

    def admits_measurement(self, sort: str, quantity_kind: str) -> bool:
        return quantity_kind in self.measurements.get(sort, frozenset())

    def aspect_sorts(self, quantity_kind: str) -> frozenset[str]:
        return frozenset(
            sort for row in self._aspect_declarations if row.quantity_kind == quantity_kind for sort in row.aspect_sorts
        )

    def conversion_between(self, a_unit: str, b_unit: str) -> CompiledConversion | None:
        """The declared noncalendar route joining the pair, in either authored direction."""
        return next(
            (
                conversion
                for conversion in self.conversions.values()
                if {conversion.from_unit, conversion.to_unit} == {a_unit, b_unit}
                and not self.units[conversion.from_unit].calendar
                and not self.units[conversion.to_unit].calendar
            ),
            None,
        )

    def facets_of(self, kind: str) -> Mapping[str, CompiledFacet]:
        """Every facet the kind may carry: its own declared facets and every domain
        facet attaching to it."""
        if kind not in self.kinds:
            raise ProfileError(f"kind {kind!r} is not in the compiled inventory")
        own = {key: self.facets[key] for key in self.kinds[kind].facets}
        attached = {key: f for key, f in self.facets.items() if kind in f.attaches_to}
        return MappingProxyType({**own, **attached})

    def validate_document(self, node: Node) -> None:
        """Kind registered and facet keys declared, raising `nodes`' own
        `UnknownKindError` / `FacetError`. The registry stays private: exposing it
        would let a caller register or mutate a kind without moving a pin."""
        self._registry.validate(node)

    def document_violations(self, node: Node) -> tuple[Violation, ...]:
        return tuple(self._registry.check(node))

    def operator(self, term: str) -> CompiledOperator:
        """Resolve an operator term identifier — a template or a bridge — or refuse.

        A claim naming an operator whose declaring contract is not
        in the profile is a **local, static** failure, so it refuses here and
        nothing is minted. That is a different failure from a cross-corpus
        conflict, which is only visible when a derivation assembles a closure.
        Templates and bridges share one identity position, and a contract may not
        declare both under one name, so at most one table holds ``term``.
        """
        template = self.templates.get(term)
        if template is not None:
            return template
        bridge = self.bridges.get(term)
        if bridge is not None:
            return bridge
        raise ProfileError(
            f"no operator {term!r} in this profile. Operators (templates and bridges) are domain-issued; "
            f"activated namespaces are {sorted(self.activated_contracts)}."
        )

    def template_of(self, operator: CompiledOperator) -> CompiledTemplate:
        """The template whose roles, sign aptness, forms and edge ``operator``
        has: itself, or a bridge's template."""
        if isinstance(operator, CompiledTemplate):
            return operator
        try:
            return self.templates[operator.template]
        except KeyError:
            raise ProfileError(f"bridge {operator.term!r} maps to {operator.template!r}, not in this profile") from None

    def admitting(self, operator: str, assignment: Mapping[str, frozenset[str]], *, authoring: bool) -> tuple[str, ...]:
        """The typed addresses of the declarations admitting a claim over
        ``operator`` whose roles carry the sorts in ``assignment``.

        For a template, the instantiations (from the admission index, in its
        order) whose sort set for every role contains every sort the claim puts
        in that role; for a bridge, the bridge itself when its own sort sets do.
        ``authoring`` excludes retired declarations, as every authoring choice
        does; decode passes ``False``, since a historical claim stays typeable
        through a retired declaration. A reserved role (``within-model``) is
        admitted on every operator by the kernel, so it reaches no declaration;
        every declared role needs an entry, including an empty sort set for an empty
        many-role filling. An undeclared role refuses.
        """
        declared = self.operator(operator)
        template = self.template_of(declared)
        roles: dict[str, frozenset[str]] = {}
        for role, sorts in assignment.items():
            if role in self.claim_grammar.reserved_roles:
                continue
            if role not in template.roles:
                raise ProfileError(f"{operator!r} declares no role {role!r}; its roles are {sorted(template.roles)}")
            if not isinstance(sorts, frozenset):
                raise ProfileError(f"{operator!r}: role {role!r} carries {sorts!r}, not a frozenset of sort terms")
            roles[role] = sorts
        missing = template.roles.keys() - roles.keys()
        if missing:
            raise ProfileError(f"{operator!r}: assignment is missing declared roles {sorted(missing)}")
        routes: tuple[tuple[str, CompiledInstantiation | CompiledBridge], ...]
        if isinstance(declared, CompiledBridge):
            routes = ((f"bridge:{declared.term}", declared),)
        else:
            routes = tuple((address, self.declaration_at(address)) for address in self.admission[declared.term])
        return tuple(
            address
            for address, route in routes
            if not (authoring and route.retired) and all(sorts <= route.roles[role] for role, sorts in roles.items())
        )

    def estimand_declarations(self, operator: str, admitting: tuple[str, ...]) -> tuple[CompiledEstimandDecl, ...]:
        """The estimand declarations at the typed addresses ``admitting``, in the
        order given. An admitting declaration with no estimand declaration
        contributes none. Every address must be a declaration of ``operator``:
        an instantiation of it, or the bridge itself."""
        declared = self.operator(operator)
        found: list[CompiledEstimandDecl] = []
        for address in admitting:
            target = self.declaration_at(address)
            owner = target.term if isinstance(target, CompiledBridge) else target.template
            if owner != declared.term:
                raise ProfileError(f"{address!r} is a declaration of {owner!r}, not of operator {operator!r}")
            declaration = self.estimands.get(address)
            if declaration is not None:
                found.append(declaration)
        return tuple(found)

    def declaration_at(self, address: str) -> CompiledInstantiation | CompiledBridge:
        """Dereference a typed address, ``instantiation:<namespace>/<name>`` or
        ``bridge:<namespace>/<name>``. The tables stay keyed by term: the kind
        before the first ``:`` says which one to read."""
        kind, separator, term = address.partition(":")
        if not separator:
            raise ProfileError(
                f"{address!r} is not a typed address; expected `instantiation:<namespace>/<name>` or "
                "`bridge:<namespace>/<name>`"
            )
        if kind == "instantiation":
            instantiation = self.instantiations.get(term)
            if instantiation is None:
                raise ProfileError(f"no instantiation {term!r} in this profile")
            return instantiation
        if kind == "bridge":
            bridge = self.bridges.get(term)
            if bridge is None:
                raise ProfileError(f"no bridge {term!r} in this profile")
            return bridge
        raise ProfileError(f"{address!r}: {kind!r} is not an addressable declaration; expected instantiation or bridge")

    def claim_dimensions(self, operator: str) -> tuple[str, ...]:
        """The claim-side dimensions whose ``applies_to`` names ``operator``,
        sorted: the dimensions a claim over it may carry as qualifiers, wherever
        they are declared."""
        term = self.operator(operator).term
        return tuple(
            sorted(
                name
                for name, dimension in self.dimensions.items()
                if dimension.placement == _CLAIM_PLACEMENT and term in dimension.applies_to
            )
        )

    def authorable_operators(self) -> tuple[str, ...]:
        """The operators the typed **authoring** constructor may offer.

        Retirement lives in authoring, not in validation. A retired
        identifier is still *resolvable* — decode, import and restore type a
        historical claim against the frozen retired declaration — and refusing it
        at decode would corrupt exactly the history retirement exists to
        preserve. So this filter governs authoring only.

        **Retirement reaches a bridge through its template.** A bridge has its
        template's roles, forms and edge, so a retired template withdraws its
        bridges with it, as a composite refuses them as members.

        **Retirement reaches an operator through its routes.** A claim's roles
        are filled with sorts some live declaration admits: an instantiation of
        the template, or the bridge itself. An operator none of whose routes is
        live — retired, or listing only retired sorts for a role that must be
        filled — cannot be authored at all, and offering it would put the refusal
        one step too late.

        **Permitted dimensions do not reach it.** A dimension's ``applies_to``
        permits, it does not require, so a retired dimension withdraws only
        itself — see `authorable_dimensions`.
        """
        operators: tuple[CompiledOperator, ...] = (*self.templates.values(), *self.bridges.values())
        return tuple(sorted(operator.term for operator in operators if self._is_authorable(operator)))

    def _is_authorable(self, operator: CompiledOperator) -> bool:
        return not operator.retired and not self.template_of(operator).retired and self._has_live_route(operator)

    def _has_live_route(self, operator: CompiledOperator) -> bool:
        template = self.template_of(operator)
        routes: tuple[CompiledInstantiation | CompiledBridge, ...]
        if isinstance(operator, CompiledBridge):
            routes = (operator,)
        else:
            routes = tuple(self.declaration_at(address) for address in self.admission[operator.term])
        return any(
            not route.retired
            and all(
                template.roles[role].min == 0 or any(not self.sorts[sort].retired for sort in sorts)
                for role, sorts in route.roles.items()
            )
            for route in routes
        )

    def authorable_dimensions(self, term: str) -> tuple[str, ...]:
        """The qualifier dimensions an author may select on ``term``.

        **The operator's own authorability is checked first, and a withdrawn
        operator refuses.** A qualifier is a qualifier *of* a claim, and there is
        no claim to qualify at an operator that cannot be authored.

        Refusing is also what keeps two different facts apart. An empty tuple is
        already the honest answer for a live operator that permits no dimensions,
        so returning it here would make *"withdrawn"* and *"has none"* the same
        answer, which is the `inapt`/`unsigned` collapse committed one level down.

        A dimension is itself withdrawn either by its own retirement or by the
        retirement of the sort its restrictions bind to. Only claim-side
        dimensions are offered: an applicability-side one never appears in a
        claim's qualifiers.
        """
        operator = self.operator(term)
        if not self._is_authorable(operator):
            raise WithdrawnFromAuthoring(
                f"operator {term!r} is withdrawn from authoring — {self._withdrawal_reason(operator)}. "
                "It stays resolvable for decode, import and restore, which type a historical claim "
                "against the frozen declaration."
            )
        return tuple(
            dimension
            for dimension in self.claim_dimensions(term)
            if not self.dimensions[dimension].retired
            and not self.sorts[self.dimensions[dimension].claim_restriction_sort()].retired
        )

    def _withdrawal_reason(self, operator: CompiledOperator) -> str:
        if operator.retired:
            return "the operator is retired"
        template = self.template_of(operator)
        if template.retired:
            return f"its template {template.term!r} is retired"
        return (
            "no live route admits it: every instantiation of it (or, for a bridge, the bridge itself) is retired "
            "or lists only retired sorts for a role that must be filled"
        )


def compile_profile(
    base: BaseContract,
    domains: Iterable[DomainContract],
    *,
    coordination: CoordinationContract | None = None,
) -> ProfileSpec:
    """Merge the base contract and the activated domain contracts.

    Merging happens **upstream** of any registration, which is why the merge could
    report a zero `nodes` delta: `Registry` never sees two contributors for one
    kind because the compiled product is already one fully-composed spec.

    **Both inputs must have come from a parser**, and that check is what makes
    `ProfileSpec`'s own refusal to be authored worth anything. Without it the
    refusal certifies that this function ran, not that any document was read: a
    hand-built `BaseContract` and `DomainContract` compile to a perfectly genuine
    `ProfileSpec` resolving operators, sorts and layers that no contract declares
    — and the claims typed against it are indistinguishable from real ones, down
    to agreeing byte-for-byte with the other implementation.
    """
    seen = _validate_inputs(base, domains, coordination)
    kinds, facets, registry = _compile_kinds_and_facets(base, seen, coordination)

    # Sorted for a reproducible construction order, which helps a reader diffing
    # two profiles. It is **not** what makes merge order inert: identity.v1 sorts
    # object keys at encode time, so this loop's order cannot reach the identity
    # either way. The tables are built in dependency order — sorts and templates
    # first, from every contract, since a declaration may name another
    # contract's — and nothing resolved later can depend on activation order.
    contracts = [seen[namespace] for namespace in sorted(seen)]
    sorts = {
        contract.term(name): CompiledSort(
            term=contract.term(name),
            binding=decl.binding,
            identifier_class=decl.identifier_class,
            categories=frozenset(decl.categories),
            retired=decl.retired,
            contract=contract.namespace,
        )
        for contract in contracts
        for name, decl in contract.sorts.items()
    }
    quantity_kinds = {
        contract.term(name): CompiledQuantityKind(contract.term(name), decl.dimension, contract.namespace)
        for contract in contracts
        for name, decl in contract.quantity_kinds.items()
    }
    functionals = {
        contract.term(name): CompiledFunctional(contract.term(name), contract.namespace, decl)
        for contract in contracts
        for name, decl in contract.functionals.items()
    }
    identification_classes = {
        contract.term(name): CompiledIdentificationClass(
            contract.term(name), tuple(sorted(decl.licenses_layers)), contract.namespace
        )
        for contract in contracts
        for name, decl in contract.identification_classes.items()
    }
    designs = {
        contract.term(name): CompiledDesign(contract.term(name), contract.namespace)
        for contract in contracts
        for name in contract.designs
    }
    selection_mechanisms = {
        contract.term(name): CompiledSelectionMechanism(contract.term(name), contract.namespace)
        for contract in contracts
        for name in contract.selection_mechanisms
    }
    procedure_kinds = {
        contract.term(name): CompiledProcedureKind(contract.term(name), decl.fills_within_model, contract.namespace)
        for contract in contracts
        for name, decl in contract.procedure_kinds.items()
    }
    aggregation_rules = {
        contract.term(name): CompiledAggregationRule(contract.term(name), contract.namespace)
        for contract in contracts
        for name in contract.aggregation_rules
    }
    assumption_kinds = {
        contract.term(name): CompiledAssumptionKind(
            contract.term(name), decl.collapses, decl.particulars, contract.namespace
        )
        for contract in contracts
        for name, decl in contract.assumption_kinds.items()
    }
    _measurement_declarations = tuple(
        CompiledMeasurements(
            _resolve_measurement(contract, decl.sort, sorts, "measurements sort"),
            frozenset(
                _resolve_measurement(contract, ref, quantity_kinds, "measurements quantity kind")
                for ref in decl.quantity_kinds
            ),
            contract.namespace,
        )
        for contract in contracts
        for decl in contract.measurements.values()
    )
    _aspect_declarations = tuple(
        CompiledAspects(
            _resolve_measurement(contract, decl.quantity_kind, quantity_kinds, "aspects quantity kind"),
            frozenset(_resolve_measurement(contract, ref, sorts, "aspects sort") for ref in decl.aspect_sorts),
            contract.namespace,
        )
        for contract in contracts
        for decl in contract.aspects.values()
    )
    measurements: dict[str, frozenset[str]] = {}
    for row in _measurement_declarations:
        measurements[row.sort] = measurements.get(row.sort, frozenset()) | row.quantity_kinds

    units, constants, conversions = _compile_units_and_conversions(contracts, quantity_kinds)
    transformations = {
        contract.term(name): CompiledTransformation(
            contract.term(name),
            decl.kind,
            decl.scale,
            decl.offset,
            decl.base,
            decl.direction,
            decl.fixed,
            decl.domain,
            decl.invertible,
            decl.number_text,
            contract.namespace,
        )
        for contract in contracts
        for name, decl in contract.transformations.items()
    }
    templates = {
        contract.term(name): _compile_template(contract, decl)
        for contract in contracts
        for name, decl in contract.templates.items()
    }
    bridges = {
        contract.term(name): _compile_bridge(contract, decl, sorts, templates)
        for contract in contracts
        for name, decl in contract.bridges.items()
    }
    dimensions = {
        contract.term(name): _compile_dimension(contract, decl, sorts, quantity_kinds, templates, bridges)
        for contract in contracts
        for name, decl in contract.dimensions.items()
    }
    instantiations = {
        contract.term(name): _compile_instantiation(contract, decl, sorts, templates)
        for contract in contracts
        for name, decl in contract.instantiations.items()
    }
    estimands: dict[str, CompiledEstimandDecl] = {}
    for contract in contracts:
        for decl in contract.estimands.values():
            compiled = _compile_estimand(contract, decl, sorts, templates, instantiations, bridges)
            estimands[compiled.target] = compiled
    duration_conventions = _compile_duration_conventions(contracts, conversions, units)
    scope_relations = {
        contract.term(name): _compile_scope_relation(contract, decl, sorts, dimensions)
        for contract in contracts
        for name, decl in contract.scope_relations.items()
    }
    admission = {
        term: tuple(
            sorted(
                f"instantiation:{instantiation.term}"
                for instantiation in instantiations.values()
                if instantiation.template == term
            )
        )
        for term in templates
    }
    tables = _ClaimTables(
        # Wrapped so `compiled_identity` cannot come to describe a profile that
        # no longer exists. The `dict()` copy is insurance against a later
        # restructure that wraps something a caller still holds.
        sorts=MappingProxyType(dict(sorts)),
        dimensions=MappingProxyType(dict(dimensions)),
        templates=MappingProxyType(dict(templates)),
        instantiations=MappingProxyType(dict(instantiations)),
        bridges=MappingProxyType(dict(bridges)),
        estimands=MappingProxyType(dict(estimands)),
        duration_conventions=MappingProxyType(dict(duration_conventions)),
        functionals=MappingProxyType(dict(functionals)),
        identification_classes=MappingProxyType(dict(identification_classes)),
        designs=MappingProxyType(dict(designs)),
        selection_mechanisms=MappingProxyType(dict(selection_mechanisms)),
        procedure_kinds=MappingProxyType(dict(procedure_kinds)),
        aggregation_rules=MappingProxyType(dict(aggregation_rules)),
        assumption_kinds=MappingProxyType(dict(assumption_kinds)),
        _measurement_declarations=_measurement_declarations,
        _aspect_declarations=_aspect_declarations,
        quantity_kinds=MappingProxyType(dict(quantity_kinds)),
        units=MappingProxyType(dict(units)),
        constants=MappingProxyType(dict(constants)),
        conversions=MappingProxyType(dict(conversions)),
        transformations=MappingProxyType(dict(transformations)),
    )

    coordination_kinds = (
        {
            name: CompiledCoordinationKind(
                fields=frozenset(declaration.fields),
                query_versions=frozenset(declaration.query_versions),
            )
            for name, declaration in coordination.kinds.items()
        }
        if coordination is not None
        else {}
    )
    coordination_projection = _coordination_projection(coordination) if coordination is not None else None
    activated_contracts = {ns: contract.content_identity for ns, contract in seen.items()}
    if coordination is not None:
        activated_contracts["coordination"] = coordination.content_identity

    return ProfileSpec._compiled(
        _MINT,
        kinds=MappingProxyType(kinds),
        facets=MappingProxyType(facets),
        relations=base.relations,
        _registry=registry,
        claim_grammar=base.claim_grammar,
        estimand_grammar=base.estimand_grammar,
        time_roles=base.time_roles,
        defining_sources=MappingProxyType(
            {ns: contract.defining_source.id for ns, contract in seen.items() if contract.defining_source is not None}
        ),
        measurement_grammar=base.measurement_grammar,
        composite_grammar=base.composite_grammar,
        sorts=tables.sorts,
        dimensions=tables.dimensions,
        templates=tables.templates,
        instantiations=tables.instantiations,
        bridges=tables.bridges,
        estimands=tables.estimands,
        duration_conventions=tables.duration_conventions,
        functionals=tables.functionals,
        identification_classes=tables.identification_classes,
        designs=tables.designs,
        selection_mechanisms=tables.selection_mechanisms,
        procedure_kinds=tables.procedure_kinds,
        aggregation_rules=tables.aggregation_rules,
        assumption_kinds=tables.assumption_kinds,
        _measurement_declarations=tables._measurement_declarations,
        _aspect_declarations=tables._aspect_declarations,
        quantity_kinds=tables.quantity_kinds,
        units=tables.units,
        constants=tables.constants,
        conversions=tables.conversions,
        transformations=tables.transformations,
        measurements=MappingProxyType(measurements),
        scope_grammar=base.scope_grammar,
        scope_relations=MappingProxyType(scope_relations),
        scope_graphs=compile_scope_graphs(scope_relations.values()),
        admission=MappingProxyType(admission),
        coordination_kinds=MappingProxyType(dict(coordination_kinds)),
        coordination_address_root=(coordination.address_root if coordination is not None else None),
        coordination_query_kinds=(frozenset(coordination.query_kinds) if coordination is not None else frozenset()),
        coordination_query_relations=(
            frozenset(coordination.query_relations) if coordination is not None else frozenset()
        ),
        coordination_shared_view_kinds=(
            frozenset(coordination.shared_view_kinds) if coordination is not None else frozenset()
        ),
        base_contract_identity=base.content_identity,
        activated_contracts=MappingProxyType(activated_contracts),
        compiled_identity=v1.digest(
            PROFILE_DOMAIN,
            _projection(
                base.claim_grammar,
                base.estimand_grammar,
                base.measurement_grammar,
                base.composite_grammar,
                tables,
                kinds=kinds,
                facets=facets,
                relations=base.relations,
                time_roles=base.time_roles,
                scope_grammar=base.scope_grammar,
                scope_relations=scope_relations,
                coordination=coordination_projection,
            ),
        ),
    )


def _coordination_projection(contract: CoordinationContract) -> dict[str, object]:
    return contract.schema_projection()


@dataclass(frozen=True)
class _ClaimTables:
    """The compiled claim-vocabulary tables, each keyed by term (estimands by
    compiled typed address)."""

    sorts: Mapping[str, CompiledSort]
    dimensions: Mapping[str, CompiledDimension]
    templates: Mapping[str, CompiledTemplate]
    instantiations: Mapping[str, CompiledInstantiation]
    bridges: Mapping[str, CompiledBridge]
    estimands: Mapping[str, CompiledEstimandDecl]
    duration_conventions: Mapping[str, CompiledDurationConvention]
    functionals: Mapping[str, CompiledFunctional]
    identification_classes: Mapping[str, CompiledIdentificationClass]
    designs: Mapping[str, CompiledDesign]
    selection_mechanisms: Mapping[str, CompiledSelectionMechanism]
    procedure_kinds: Mapping[str, CompiledProcedureKind]
    aggregation_rules: Mapping[str, CompiledAggregationRule]
    assumption_kinds: Mapping[str, CompiledAssumptionKind]
    _measurement_declarations: tuple[CompiledMeasurements, ...]
    _aspect_declarations: tuple[CompiledAspects, ...]
    quantity_kinds: Mapping[str, CompiledQuantityKind]
    units: Mapping[str, CompiledUnit]
    constants: Mapping[str, CompiledConstant]
    conversions: Mapping[str, CompiledConversion]
    transformations: Mapping[str, CompiledTransformation]


def _projection(
    claim_grammar: ClaimGrammar,
    estimand_grammar: EstimandGrammar,
    measurement_grammar: MeasurementGrammar,
    composite_grammar: CompositeGrammar,
    tables: _ClaimTables,
    *,
    time_roles: TimeRoles,
    kinds: Mapping[str, CompiledKind],
    facets: Mapping[str, CompiledFacet],
    relations: Mapping[str, RelationDecl],
    scope_grammar: ScopeGrammar,
    scope_relations: Mapping[str, CompiledScopeRelation],
    coordination: Mapping[str, object] | None = None,
) -> dict[str, object]:
    """Every declaration is keyed **by term identifier** (an estimand declaration
    by the compiled typed address of its target), never held positionally.

    That is the load-bearing choice. A sequence would make the merge order an
    identity input, so recompiling after activating the same domains in a
    different order would move the compiled identity — and the second per-kind source of truth was
    retired precisely so that a compiled artifact could not drift from what it was compiled from.
    The admission index is derived from the instantiations and is not projected.
    """
    projection: dict[str, object] = {
        # Closed *sets*, so sorted here too. The base contract keeps its authored
        # order in memory because that order is what a reader sees; it is not an
        # input to anything, since a kernel tag's bytes are its symbol.
        "claim_grammar": {
            "version": claim_grammar.version,
            "quantifiers": sorted(claim_grammar.quantifiers),
            "polarities": sorted(claim_grammar.polarities),
            "sign_inapt_tag": claim_grammar.sign_inapt_tag,
            "layers": sorted(claim_grammar.layers),
        },
        "estimand_grammar": estimand_grammar.projection(),
        "time_roles": time_roles.projection(),
        "measurement_grammar": measurement_grammar.projection(),
        "composite_grammar": composite_grammar.projection(),
        "kinds": {name: kind.projection() for name, kind in kinds.items()},
        "facets": {key: facet.projection() for key, facet in facets.items()},
        "relations": {name: relation.projection() for name, relation in relations.items()},
        "sorts": {term: decl.schema_projection() for term, decl in tables.sorts.items()},
        "dimensions": {term: decl.schema_projection() for term, decl in tables.dimensions.items()},
        "templates": {term: decl.schema_projection() for term, decl in tables.templates.items()},
        "instantiations": {term: decl.schema_projection() for term, decl in tables.instantiations.items()},
        "bridges": {term: decl.schema_projection() for term, decl in tables.bridges.items()},
        "estimands": {address: decl.schema_projection() for address, decl in tables.estimands.items()},
        "duration_conventions": {term: decl.schema_projection() for term, decl in tables.duration_conventions.items()},
        "functionals": {term: decl.schema_projection() for term, decl in tables.functionals.items()},
        "identification_classes": {
            term: decl.schema_projection() for term, decl in tables.identification_classes.items()
        },
        "designs": {term: decl.schema_projection() for term, decl in tables.designs.items()},
        "selection_mechanisms": {term: decl.schema_projection() for term, decl in tables.selection_mechanisms.items()},
        "procedure_kinds": {term: decl.schema_projection() for term, decl in tables.procedure_kinds.items()},
        "aggregation_rules": {term: decl.schema_projection() for term, decl in tables.aggregation_rules.items()},
        "assumption_kinds": {term: decl.schema_projection() for term, decl in tables.assumption_kinds.items()},
        "measurements": {
            f"{row.contract}:{row.sort}": row.schema_projection() for row in tables._measurement_declarations
        },
        "aspects": {
            f"{row.contract}:{row.quantity_kind}": row.schema_projection() for row in tables._aspect_declarations
        },
        "quantity_kinds": {term: decl.schema_projection() for term, decl in tables.quantity_kinds.items()},
        "units": {term: decl.schema_projection() for term, decl in tables.units.items()},
        "constants": {term: decl.schema_projection() for term, decl in tables.constants.items()},
        "conversions": {term: decl.schema_projection() for term, decl in tables.conversions.items()},
        "transformations": {term: decl.schema_projection() for term, decl in tables.transformations.items()},
        "scope_grammar": scope_grammar.projection(),
        "scope_relations": {term: decl.schema_projection() for term, decl in scope_relations.items()},
    }
    if coordination is not None:
        projection["coordination"] = dict(coordination)
    return projection


def _constant_role(
    source: QuantityDimension, target: QuantityDimension, constant: QuantityDimension, where: str
) -> Literal["multiply", "divide"]:
    if isinstance(source, Mapping) and isinstance(target, Mapping) and isinstance(constant, Mapping):
        dimensions = source.keys() | target.keys() | constant.keys()
        if all(source.get(key, 0) + constant.get(key, 0) == target.get(key, 0) for key in dimensions):
            return "multiply"
        if all(source.get(key, 0) - constant.get(key, 0) == target.get(key, 0) for key in dimensions):
            return "divide"
    raise ProfileError(f"{where}: dimensions do not reconcile through the declared constant")


def _local_term(contract: DomainContract, reference: str) -> str:
    """A local name namespaced into ``contract``; a ``<namespace>/<name>`` reference as written."""
    return reference if "/" in reference else contract.term(reference)


def _resolve_measurement(contract: DomainContract, reference: str, table: Mapping[str, object], where: str) -> str:
    term = _local_term(contract, reference)
    if term not in table:
        raise ProfileError(f"{contract.namespace}: {where} names {term!r}, which no activated contract declares")
    return term


def _validate_inputs(
    base: BaseContract,
    domains: Iterable[DomainContract],
    coordination: CoordinationContract | None,
) -> dict[str, DomainContract]:
    if not isinstance(base, BaseContract):
        raise UnparsedContract(
            f"the base contract is a {type(base).__name__}, not a parsed BaseContract — use "
            "parse_base_contract(document, source=...) or load_base_contract(path). A profile compiled from "
            "an authored grammar would resolve claims against polarities and layers nobody declared."
        )
    if coordination is not None and not isinstance(coordination, CoordinationContract):
        raise UnparsedContract(
            f"the coordination contract is a {type(coordination).__name__}, not a parsed "
            "CoordinationContract — use parse_coordination_contract or load_coordination_contract."
        )
    if coordination is not None:
        unknown_kinds = set(coordination.query_kinds) - {
            name for name, kind in base.kinds.items() if kind.role == "world"
        }
        unknown_relations = set(coordination.query_relations) - {
            name for name, relation in base.relations.items() if relation.group == "world"
        }
        if unknown_kinds or unknown_relations:
            raise ProfileError("coordination query vocabulary is outside the kernel inventory")
    activated = list(domains)
    for contract in activated:
        if not isinstance(contract, DomainContract):
            raise UnparsedContract(
                f"a domain contract is a {type(contract).__name__}, not a parsed DomainContract — use "
                "parse_domain_contract(document, source=..., base=..., predecessor=...) or "
                "load_domain_contract(path, base=...). Operators are domain-issued, and an authored "
                "contract issues them on no authority."
            )
        # Provenance is not enough on its own: two contracts can each be entirely
        # genuine and still not belong together. A domain's layer selections are
        # checked once, at parse, against whatever base it was given, and the
        # compiled operator then carries them as facts — so a domain parsed under
        # a wider base and compiled under a narrower one yields a claim standing
        # on a layer the compiled base does not declare, with no forgery
        # anywhere. The check that was missing is between the two contracts.
        if contract.base_identity != base.content_identity:
            raise ContractMismatch(
                f"domain contract {contract.namespace!r} was typed against base contract "
                f"{contract.base_identity[:12]}…, and this profile is being compiled with "
                f"{base.content_identity[:12]}…. A domain selects its layers from the base vocabulary and "
                "may not extend it; that check ran at parse time against a different document, so "
                "nothing here can stand behind it."
            )

    seen: dict[str, DomainContract] = {}
    for contract in activated:
        if contract.namespace in seen:
            raise DuplicateContribution(
                f"two contracts contribute to namespace {contract.namespace!r}. Contributions in different "
                "namespaces compose; two to one namespace are refused at compile, never last-writer-wins."
            )
        seen[contract.namespace] = contract
    return seen


def _compile_kinds_and_facets(
    base: BaseContract,
    seen: Mapping[str, DomainContract],
    coordination: CoordinationContract | None,
) -> tuple[dict[str, CompiledKind], dict[str, CompiledFacet], Registry]:
    kinds = {
        name: CompiledKind(
            name,
            decl.role,
            decl.domain,
            decl.facets,
            tuple(sorted(key for key, use in decl.facets.items() if use.covered)),
            "science",
        )
        for name, decl in base.kinds.items()
    }
    facets = {
        key: CompiledFacet(key, decl.shape, frozenset(), decl.fields, "science") for key, decl in base.facets.items()
    }
    if coordination is not None:
        for name in coordination.kinds:
            if name in kinds:
                raise DuplicateContribution(f"coordination kind {name!r} already declared by the base contract")
            kinds[name] = CompiledKind(
                name,
                "coordination",
                None,
                MappingProxyType({"coordination": FacetUse(True, False)}),
                (),
                "coordination",
            )
        if "coordination" in facets:
            raise DuplicateContribution("facet 'coordination' already declared by the base contract")
        facets["coordination"] = CompiledFacet(
            "coordination", "reader", frozenset(), MappingProxyType({}), "coordination"
        )
    for namespace in sorted(seen):
        for key, facet in seen[namespace].facets.items():
            for kind in facet.attaches_to:
                if kind not in kinds or kinds[kind].role != "world":
                    raise ProfileError(f"{key}: attaches_to names {kind!r}, not a world kind")
            facets[key] = CompiledFacet(key, facet.shape, frozenset(facet.attaches_to), facet.fields, namespace)
    for key, facet in facets.items():
        for name, field in facet.fields.items():
            for kind in field.kinds:
                if kind not in kinds:
                    raise ProfileError(f"{key}: field {name!r} names kind {kind!r}, not in the compiled inventory")
    registry = Registry()
    for name, kind in kinds.items():
        registry.register(
            KindSpec(
                name=name,
                required_facets={key for key, use in kind.facets.items() if use.required},
                optional_facets=(
                    {key for key, use in kind.facets.items() if not use.required}
                    | {key for key, facet in facets.items() if name in facet.attaches_to}
                    | ({"semantic-identity"} if kind.domain is not None else set())
                ),
            )
        )
    return kinds, facets, registry


def _compile_units_and_conversions(
    contracts: Sequence[DomainContract],
    quantity_kinds: Mapping[str, CompiledQuantityKind],
) -> tuple[dict[str, CompiledUnit], dict[str, CompiledConstant], dict[str, CompiledConversion]]:
    units = {
        contract.term(name): CompiledUnit(
            contract.term(name),
            decl.symbol,
            _resolve_measurement(contract, decl.quantity_kind, quantity_kinds, f"units.{name}: quantity_kind"),
            decl.external,
            contract.namespace,
            calendar=decl.calendar,
        )
        for contract in contracts
        for name, decl in contract.units.items()
    }
    for unit in units.values():
        if unit.calendar and quantity_kinds[unit.quantity_kind].dimension != {"T": 1}:
            raise ProfileError(f"{unit.term}: a calendar unit requires physical dimension exactly {{T: 1}}")
    constants = {
        contract.term(name): CompiledConstant(
            contract.term(name),
            decl.value,
            _resolve_measurement(contract, decl.unit, units, f"constants.{name}: unit"),
            decl.exact,
            decl.value_text,
            contract.namespace,
        )
        for contract in contracts
        for name, decl in contract.constants.items()
    }
    conversions: dict[str, CompiledConversion] = {}
    pairs: set[frozenset[str]] = set()
    for contract in contracts:
        for name, decl in contract.conversions.items():
            where = f"conversions.{name}"
            from_unit = _resolve_measurement(contract, decl.from_unit, units, f"{where}: from")
            to_unit = _resolve_measurement(contract, decl.to_unit, units, f"{where}: to")
            pair = frozenset({from_unit, to_unit})
            if pair in pairs:
                raise ProfileError(f"{contract.namespace}: {where}: two conversions join the same unit pair")
            pairs.add(pair)
            constant = (
                _resolve_measurement(contract, decl.constant, constants, f"{where}: constant")
                if decl.constant is not None
                else None
            )
            from_kind, to_kind = units[from_unit].quantity_kind, units[to_unit].quantity_kind
            role: Literal["multiply", "divide"] | None = None
            if from_kind == to_kind:
                if constant is not None:
                    raise ProfileError(f"{contract.namespace}: {where}: conversion within a kind refuses a constant")
            else:
                if constant is None:
                    raise ProfileError(
                        f"{contract.namespace}: {where}: conversion between quantity kinds needs a constant"
                    )
                role = _constant_role(
                    quantity_kinds[from_kind].dimension,
                    quantity_kinds[to_kind].dimension,
                    quantity_kinds[units[constants[constant].unit].quantity_kind].dimension,
                    where,
                )
            conversions[contract.term(name)] = CompiledConversion(
                contract.term(name),
                from_unit,
                to_unit,
                decl.kind,
                decl.factor,
                decl.offset,
                decl.exact,
                decl.error,
                constant,
                role,
                decl.number_text,
                contract.namespace,
            )
    return units, constants, conversions


def _compile_duration_conventions(
    contracts: Sequence[DomainContract],
    conversions: Mapping[str, CompiledConversion],
    units: Mapping[str, CompiledUnit],
) -> dict[str, CompiledDurationConvention]:
    duration_conventions: dict[str, CompiledDurationConvention] = {}
    for contract in contracts:
        for name, decl in contract.duration_conventions.items():
            term = contract.term(name)
            conversion_term = _resolve_measurement(
                contract, decl.conversion, conversions, f"duration_conventions.{name}: conversion"
            )
            conversion = conversions[conversion_term]
            source, target = units[conversion.from_unit], units[conversion.to_unit]
            if (
                conversion.kind != "multiplicative"
                or not conversion.exact
                or conversion.error is not None
                or conversion.constant is not None
                or source.calendar == target.calendar
                or source.quantity_kind != target.quantity_kind
            ):
                raise ProfileError(
                    f"{term}: a duration convention requires an exact multiplicative conversion joining one calendar and one noncalendar unit of the same quantity kind, without error or constant"
                )
            duration_conventions[term] = CompiledDurationConvention(term, conversion_term, contract.namespace)
    return duration_conventions


def _resolve_sort(contract: DomainContract, name: str, sorts: Mapping[str, CompiledSort], *, where: str) -> str:
    term = _local_term(contract, name)
    if term not in sorts:
        namespace = term.partition("/")[0]
        raise MalformedContract(
            f"{contract.namespace}: {where} names sort {term!r}, but no compiled contract declares sort {term!r} "
            f"(namespace {namespace!r}). A cross-contract sort resolves at compile or refuses; nothing here can "
            "stand behind an undeclared sort."
        )
    return term


def _compile_scope_endpoint(
    contract: DomainContract,
    endpoint: ScopeEndpoint,
    leaf: CompiledRestrictionForm,
    sorts: Mapping[str, CompiledSort],
    where: str,
) -> ScopeEndpoint:
    if isinstance(endpoint, TermScopeEndpoint):
        if leaf.form != "term":
            raise ProfileError(f"{where}: a term endpoint on a {leaf.form} dimension; endpoints take its leaf form")
        sort = _local_term(contract, endpoint.sort)
        if sort not in sorts:
            raise ProfileError(f"{where}: names sort {sort!r}, which no activated contract declares")
        if sort != leaf.sort:
            raise ProfileError(f"{where}: sort {sort!r} is not the dimension's restriction sort {leaf.sort!r}")
        identifier_class = sorts[sort].identifier_class
        if identifier_class is not None and not identifier_class.matches(endpoint.term):
            raise ProfileError(f"{where}: term {endpoint.term!r} is outside the identifier class of {sort!r}")
        return TermScopeEndpoint(sort, endpoint.term)
    if leaf.form != "rule" or leaf.classes is None:
        raise ProfileError(f"{where}: a rule endpoint on a {leaf.form} dimension; endpoints take its leaf form")
    identifier_class = sorts[leaf.classes].identifier_class
    if identifier_class is not None and not identifier_class.matches(endpoint.classes[0]):
        raise ProfileError(
            f"{where}: class {endpoint.classes[0]!r} is outside the identifier class of {leaf.classes!r}"
        )
    return endpoint


def _compile_scope_relation(
    contract: DomainContract,
    decl: ScopeRelationDecl,
    sorts: Mapping[str, CompiledSort],
    dimensions: Mapping[str, CompiledDimension],
) -> CompiledScopeRelation:
    """Qualify a relation and check its endpoints against the dimension's leaf form.

    Rule bodies are not read here: a profile performs no world reads, so a rule's
    kind and classes sort are checked where a comparison uses the relation.
    """
    where = f"{contract.namespace}: scope_relations.{decl.name}"
    term = _local_term(contract, decl.dimension)
    dimension = dimensions.get(term)
    if dimension is None:
        raise ProfileError(f"{where}: names dimension {term!r}, which no activated contract declares")
    form = dimension.restriction
    if dimension.placement != "applicability" or form is None:
        raise ProfileError(f"{where}: {term!r} is not an applicability dimension with a typed restriction")
    leaf = form.of if form.form == "union" else form
    if leaf is None or leaf.form not in ("term", "rule"):
        raise ProfileError(f"{where}: {term!r} restricts by {form.form}; only term and rule scopes are related")
    return CompiledScopeRelation(
        term=contract.term(decl.name),
        contract=contract.namespace,
        declaration=ScopeRelationDecl(
            name=decl.name,
            dimension=term,
            relation=decl.relation,
            left=_compile_scope_endpoint(contract, decl.left, leaf, sorts, f"{where}: left"),
            right=_compile_scope_endpoint(contract, decl.right, leaf, sorts, f"{where}: right"),
            retired=decl.retired,
        ),
    )


def _resolve_template(
    contract: DomainContract, reference: str, templates: Mapping[str, CompiledTemplate], *, where: str
) -> CompiledTemplate:
    term = _local_term(contract, reference)
    template = templates.get(term)
    if template is None:
        raise ProfileError(
            f"{contract.namespace}: {where} names template {term!r}, which no activated contract declares. An "
            "instantiation or bridge of an undeclared template has no roles to fill, so it refuses at compile."
        )
    return template


def _compile_template(contract: DomainContract, decl: TemplateDecl) -> CompiledTemplate:
    return CompiledTemplate(
        term=contract.term(decl.name),
        roles=MappingProxyType(
            {
                name: CompiledRole(
                    name=role.name,
                    arity=role.arity,
                    min=role.min,
                    max=role.max,
                    coefficients=role.coefficients,
                    constraint=frozenset(role.constraint),
                )
                for name, role in decl.roles.items()
            }
        ),
        sign_apt=decl.sign_apt,
        layers=decl.layers,
        forms=decl.forms,
        edge=decl.edge,
        event_anchor=decl.event_anchor,
        retired=decl.retired,
        contract=contract.namespace,
    )


def _compile_role_sorts(
    contract: DomainContract,
    roles: Mapping[str, tuple[str, ...]],
    template: CompiledTemplate,
    sorts: Mapping[str, CompiledSort],
    *,
    where: str,
) -> Mapping[str, frozenset[str]]:
    """Resolve the sorts listed per role, after checking the role names match the
    template's exactly and every listed sort declares the categories the role's
    constraint requires."""
    lacking = sorted(set(roles) - set(template.roles))
    if lacking:
        raise ProfileError(
            f"{contract.namespace}: {where} names role(s) {', '.join(lacking)}, which {template.term!r} does not "
            f"declare; its roles are {sorted(template.roles)}"
        )
    omitted = sorted(set(template.roles) - set(roles))
    if omitted:
        raise ProfileError(
            f"{contract.namespace}: {where} omits role(s) {', '.join(omitted)} of {template.term!r}; every role "
            "lists the sorts that may fill it"
        )
    resolved: dict[str, frozenset[str]] = {}
    for role, listed in roles.items():
        terms = frozenset(_resolve_sort(contract, sort, sorts, where=f"{where}.{role}") for sort in listed)
        required = template.roles[role].constraint
        for term in sorted(terms):
            missing = required - sorts[term].categories
            if missing:
                raise ProfileError(
                    f"{contract.namespace}: {where}.{role} lists {term!r}, which does not declare the role "
                    f"categor(ies) {sorted(missing)} that {template.term!r}'s role {role!r} requires"
                )
        resolved[role] = terms
    return MappingProxyType(resolved)


def _compile_instantiation(
    contract: DomainContract,
    decl: InstantiationDecl,
    sorts: Mapping[str, CompiledSort],
    templates: Mapping[str, CompiledTemplate],
) -> CompiledInstantiation:
    where = f"instantiations.{decl.name}"
    template = _resolve_template(contract, decl.template, templates, where=f"{where}: template")
    return CompiledInstantiation(
        term=contract.term(decl.name),
        template=template.term,
        roles=_compile_role_sorts(contract, decl.roles, template, sorts, where=f"{where}: roles"),
        retired=decl.retired,
        contract=contract.namespace,
    )


def _compile_bridge(
    contract: DomainContract,
    decl: BridgeDecl,
    sorts: Mapping[str, CompiledSort],
    templates: Mapping[str, CompiledTemplate],
) -> CompiledBridge:
    where = f"bridges.{decl.name}"
    template = _resolve_template(contract, decl.template, templates, where=f"{where}: template")
    layers = template.layers
    if decl.layers is not None:
        wider = [layer for layer in decl.layers if layer not in template.layers]
        if wider:
            raise ProfileError(
                f"{contract.namespace}: {where}: layers {wider} are outside {template.term!r}'s layers "
                f"{list(template.layers)}. A bridge may narrow its template's layers, never widen them."
            )
        layers = decl.layers
    return CompiledBridge(
        term=contract.term(decl.name),
        template=template.term,
        mapping=decl.mapping,
        roles=_compile_role_sorts(contract, decl.roles, template, sorts, where=f"{where}: roles"),
        layers=layers,
        retired=decl.retired,
        contract=contract.namespace,
    )


def _compile_restriction(
    contract: DomainContract,
    decl: RestrictionForm,
    sorts: Mapping[str, CompiledSort],
    quantity_kinds: Mapping[str, CompiledQuantityKind],
) -> CompiledRestrictionForm:
    def resolve(reference: str | None, table: Mapping[str, object]) -> str | None:
        if reference is None:
            return None
        term = _local_term(contract, reference)
        if term not in table:
            raise ProfileError(
                f"{contract.namespace}: restriction names {term!r}, which no activated contract declares"
            )
        return term

    return CompiledRestrictionForm(
        decl.form,
        sort=resolve(decl.sort, sorts),
        quantity_kind=resolve(decl.quantity_kind, quantity_kinds),
        classes=resolve(decl.classes, sorts),
        of=_compile_restriction(contract, decl.of, sorts, quantity_kinds) if decl.of else None,
    )


def _compile_dimension(
    contract: DomainContract,
    decl: DimensionDecl,
    sorts: Mapping[str, CompiledSort],
    quantity_kinds: Mapping[str, CompiledQuantityKind],
    templates: Mapping[str, CompiledTemplate],
    bridges: Mapping[str, CompiledBridge],
) -> CompiledDimension:
    where = f"dimensions.{decl.name}"
    restriction_sort = (
        _resolve_sort(contract, decl.restriction_sort, sorts, where=f"{where}: restriction_sort")
        if decl.restriction_sort is not None
        else None
    )
    applies_to: set[str] = set()
    for reference in decl.applies_to:
        # A local name resolves against this contract only, even when another
        # activated contract declares the same local name.
        term = _local_term(contract, reference)
        if term not in templates and term not in bridges:
            raise ProfileError(
                f"{contract.namespace}: {where}: applies_to names {term!r}, which is no operator (template or "
                "bridge) an activated contract declares"
            )
        applies_to.add(term)
    return CompiledDimension(
        term=contract.term(decl.name),
        restriction_sort=restriction_sort,
        restriction=_compile_restriction(contract, decl.restriction, sorts, quantity_kinds)
        if decl.restriction
        else None,
        placement=decl.placement,
        applies_to=frozenset(applies_to),
        retired=decl.retired,
        contract=contract.namespace,
    )


def _compile_estimand(
    contract: DomainContract,
    decl: EstimandDecl,
    sorts: Mapping[str, CompiledSort],
    templates: Mapping[str, CompiledTemplate],
    instantiations: Mapping[str, CompiledInstantiation],
    bridges: Mapping[str, CompiledBridge],
) -> CompiledEstimandDecl:
    where = f"estimands.{decl.target}"
    kind, _, name = decl.target.partition(":")
    term = contract.term(name)
    # The parser admits only a target this contract declares, so both lookups hold.
    target = instantiations[term] if kind == "instantiation" else bridges[term]
    if "event-locked" in decl.forms and templates[target.template].event_anchor is None:
        raise ProfileError(f"{where}: event-locked requires template event_anchor")
    return CompiledEstimandDecl(
        kind=cast(Literal["instantiation", "bridge"], kind),
        target=f"{kind}:{term}",
        forms=decl.forms,
        conditioning_sorts=frozenset(
            _resolve_sort(contract, sort, sorts, where=f"{where}: conditioning_sorts")
            for sort in decl.conditioning_sorts
        ),
        contract=contract.namespace,
    )
