/**
 * Reading the contracts — for **typing only**.
 *
 * The contracts are the normative SSOT, so both implementations read the
 * same authored documents. Building the TypeScript profile from a Python-emitted
 * artifact would give the base contract a Python-privileged reading, which is
 * the arrangement a parity obligation exists to prevent.
 *
 * This side computes contract content identity and checks additive succession
 * against a supplied predecessor. Compiled profile identity remains Python-only.
 * Domain retirement is preserved for historical validation and enforced on
 * authoring; non-retirable declarations and the base grammar refuse the field.
 *
 * **The parsed contracts are branded and deeply frozen**, and that is the root
 * of the trust chain rather than a detail of it. `compileProfile` promises that
 * a claim was typed against the normative source; if a structurally similar
 * object can stand in for a parsed contract, the profile's own brand proves only
 * that `compileProfile` ran, and the promise is empty one link further up. The
 * declarations below are frozen rather than branded: a declaration is reachable
 * only through a contract, so the contract's brand already governs how one gets
 * in, and the freeze is what stops an authored contract being *edited into*
 * after it is read.
 */

import { claimVocabulary } from "./contract-succession.js";
import { readDocument } from "./document.js";
import { MalformedContract, SubclassRefused, SuccessionViolation, UnparsedContract } from "./errors.js";
import { type IdentityValue, digest, encode } from "./identity/v1.js";
import { IdentifierClass } from "./patterns.js";
import {
  SCOPE_GRAMMAR_VERSION,
  SUPPORTED_SCOPE_RELATIONS,
  type ScopeGrammar,
  type ScopeRelationDecl,
  parseScopeRelations,
} from "./scope-relations.js";

const TAG_ENCODING = "science.identity.v1";
const NAME = /^[a-z][a-z0-9-]*$/;

const MINT = Symbol("science.contract.mint");
const baseIdentities = new WeakMap<BaseContract, string>();

/** Parsed YAML uses safe number integers; identity v1 represents them as bigint. */
function identityDocument(value: unknown): IdentityValue {
  if (typeof value === "string" || typeof value === "boolean") return value;
  if (typeof value === "number" && Number.isSafeInteger(value)) return BigInt(value);
  if (Array.isArray(value)) return value.map(identityDocument);
  if (value !== null && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([key, child]) => [key, identityDocument(child)]));
  }
  throw new MalformedContract("contract content contains an unsupported identity value");
}

/**
 * A declaration table: local name → declaration.
 *
 * A frozen record with a null prototype, and **not** a `Map`. A `Map`'s entries
 * are beyond the reach of `Object.freeze`, so `ReadonlyMap` is a compile-time
 * fiction that erases to a fully mutable object — the same fiction already found
 * holding a claim's qualifiers. Nothing in this codebase may hold a table it
 * describes as immutable in one.
 */
export type DeclarationTable<T> = Readonly<Record<string, T>>;

function frozenTable<T>(entries: readonly (readonly [string, T])[]): DeclarationTable<T> {
  const table: Record<string, T> = Object.create(null);
  for (const [name, declaration] of entries) table[name] = declaration;
  return Object.freeze(table);
}

/** A role name the kernel admits on every operator; its referent is a record of `worldKind`. */
export interface ReservedRole {
  readonly worldKind: string;
}

export interface ClaimGrammar {
  readonly version: number;
  readonly quantifiers: readonly string[];
  readonly polarities: readonly string[];
  readonly signInaptTag: string;
  readonly layers: readonly string[];
  readonly forms: readonly string[];
  readonly roleCategories: readonly string[];
  readonly bindingKinds: readonly string[];
  readonly mappingTypes: readonly string[];
  readonly placements: readonly string[];
  readonly reservedRoles: Readonly<Record<string, ReservedRole>>;
}

export interface EstimandGrammar {
  readonly version: number;
  readonly forms: readonly string[];
  readonly arities: readonly string[];
  readonly responseTransformations: readonly string[];
  readonly reversals: readonly string[];
  readonly responseReversals: readonly string[];
  readonly exchanges: readonly string[];
  readonly ties: readonly string[];
  readonly outputs: readonly string[];
  readonly parameterTypings: readonly string[];
  readonly domains: readonly string[];
  readonly nulls: readonly string[];
  readonly increments: readonly string[];
  readonly uncertaintyPropagation: readonly string[];
  readonly uncertaintyKinds: readonly string[];
  readonly levelSources: readonly string[];
  readonly referenceKinds: readonly string[];
  readonly restrictionForms: readonly string[];
  readonly standingClasses: readonly string[];
}

export interface MeasurementGrammar {
  readonly version: number;
  readonly valueTypes: readonly string[];
  readonly levelsOfMeasurement: readonly string[];
  readonly scaleOrientations: readonly string[];
  readonly transformationKinds: readonly string[];
  readonly monotoneDirections: readonly string[];
  readonly transformationDomains: readonly string[];
  readonly conversionKinds: readonly string[];
  readonly cardinalities: readonly string[];
  readonly evidenceModes: readonly string[];
}

export interface CompositeGrammar {
  readonly version: number;
  readonly shapes: readonly string[];
}
export const MEASUREMENT_GRAMMAR_VERSION = 1;
export const SUPPORTED_VALUE_TYPES: readonly string[] = Object.freeze(["level", "difference", "ratio"]);
export const SUPPORTED_LEVELS_OF_MEASUREMENT: readonly string[] = Object.freeze([
  "nominal",
  "ordinal",
  "interval",
  "ratio",
]);
export const SUPPORTED_SCALE_ORIENTATIONS: readonly string[] = Object.freeze(["higher-is-more", "higher-is-less"]);
export const SUPPORTED_TRANSFORMATION_KINDS: readonly string[] = Object.freeze([
  "identity",
  "affine",
  "logarithm",
  "monotone",
]);
export const SUPPORTED_MONOTONE_DIRECTIONS: readonly string[] = Object.freeze(["increasing", "decreasing"]);
export const SUPPORTED_TRANSFORMATION_DOMAINS: readonly string[] = Object.freeze([
  "real",
  "nonnegative",
  "positive",
  "unit-interval",
]);
export const SUPPORTED_CONVERSION_KINDS: readonly string[] = Object.freeze(["multiplicative", "affine"]);
export const SUPPORTED_CARDINALITIES: readonly string[] = Object.freeze([
  "one-to-one",
  "many-to-one",
  "one-to-many",
  "many-to-many",
]);
export const SUPPORTED_EVIDENCE_MODES: readonly string[] = Object.freeze([
  "observation",
  "annotation",
  "simulation",
  "derivation",
  "literature-extraction",
]);

const SUPPORTED_SHAPES: readonly string[] = ["dag"];
const SUPPORTED_UNCERTAINTY_KINDS: readonly string[] = ["interval", "standard-error", "covariance"];
/** The one claim-grammar version this implementation reads. */
const CLAIM_GRAMMAR_VERSION = 2;
/** The claim-grammar closed sets base v2 adds (design §8.1), mirrored from the Python
 * parser. Each must be declared exactly (ruling P2). The form tag `"null"` is a string;
 * a YAML null in any closed set is refused as a malformed tag. */
const SUPPORTED_FORMS: readonly string[] = ["polar", "null"];
const SUPPORTED_ROLE_CATEGORIES: readonly string[] = ["set", "temporal", "class", "pattern"];
const SUPPORTED_BINDING_KINDS: readonly string[] = [
  "release",
  "dataset",
  "scheme",
  "selection",
  "run-output",
  "world-kind",
];
const SUPPORTED_MAPPING_TYPES: readonly string[] = ["exact", "narrower", "broader", "contextual"];
const SUPPORTED_PLACEMENTS: readonly string[] = ["claim", "applicability"];
const SUPPORTED_RESERVED_ROLES: readonly string[] = ["within-model"];

export type FieldType = "string" | "integer" | "boolean" | "ref" | "locator" | "actor";
export interface FieldDecl {
  readonly name: string;
  readonly type: FieldType;
  readonly required: boolean;
  readonly kinds: readonly string[];
  readonly schemes: readonly string[];
}
export interface FacetDecl {
  readonly key: string;
  readonly shape: "reader" | "schema";
  readonly fields: DeclarationTable<FieldDecl>;
  readonly attachesTo: readonly string[];
}
export interface FacetUse {
  readonly required: boolean;
  readonly covered: boolean;
}
export interface KindDecl {
  readonly name: string;
  readonly role: "world" | "prose";
  readonly domain: string | null;
  readonly facets: DeclarationTable<FacetUse>;
}
export interface RelationDecl {
  readonly name: string;
  readonly group: "world" | "lifecycle";
  readonly sources: readonly string[];
  readonly targets: readonly string[];
  readonly sameKind: boolean;
}

/** `composes`' one signature: a composite composes
 * propositions, and nothing else composes anything. The Python parser's
 * `COMPOSES_SIGNATURE`, mirrored — both implementations refuse the same
 * documents with the same message. */
const COMPOSES_SIGNATURE: readonly [readonly string[], readonly string[]] = [["composite"], ["proposition"]];

const SEMANTIC_DOMAIN = /^science\.[a-z][a-z0-9-]*(\.[a-z][a-z0-9-]*)*\.v[1-9][0-9]*$/;
const FIELD_TYPES: readonly FieldType[] = ["string", "integer", "boolean", "ref", "locator", "actor"];
const FIELD_NAME = /^[a-z][a-z0-9_]*$/;

export interface TimeRoles {
  readonly source: string;
  readonly duration: string;
  readonly frequency: string;
  readonly second: string;
  readonly hertz: string;
}

export class BaseContract {
  #minted = true;
  readonly name: string;
  readonly version: number;
  readonly claimGrammar: ClaimGrammar;
  readonly estimandGrammar: EstimandGrammar;
  readonly timeRoles: TimeRoles;
  readonly measurementGrammar: MeasurementGrammar;
  readonly compositeGrammar: CompositeGrammar;
  readonly scopeGrammar: ScopeGrammar;
  readonly kinds: DeclarationTable<KindDecl>;
  readonly relations: DeclarationTable<RelationDecl>;
  readonly facets: DeclarationTable<FacetDecl>;

  constructor(
    token: symbol,
    parts: {
      version: number;
      claimGrammar: ClaimGrammar;
      estimandGrammar: EstimandGrammar;
      timeRoles: TimeRoles;
      measurementGrammar: MeasurementGrammar;
      compositeGrammar: CompositeGrammar;
      scopeGrammar: ScopeGrammar;
      kinds?: DeclarationTable<KindDecl>;
      relations?: DeclarationTable<RelationDecl>;
      facets?: DeclarationTable<FacetDecl>;
    },
  ) {
    if (new.target !== BaseContract) {
      throw new SubclassRefused("BaseContract is sealed: a subclass could stand in for a parsed contract");
    }
    if (token !== MINT) {
      throw new UnparsedContract(
        "BaseContract is parsed, never authored — use parseBaseContract(text, source). The contracts are the " +
          "normative SSOT; an authored one would let a claim be typed against a grammar nobody wrote down.",
      );
    }
    if (parts.kinds === undefined || parts.relations === undefined || parts.facets === undefined) {
      throw new UnparsedContract("BaseContract declarations are installed only by parseBaseContract(text, source)");
    }
    this.name = "science";
    this.version = parts.version;
    this.timeRoles = Object.freeze({ ...parts.timeRoles });
    this.claimGrammar = Object.freeze({
      version: parts.claimGrammar.version,
      quantifiers: Object.freeze([...parts.claimGrammar.quantifiers]),
      polarities: Object.freeze([...parts.claimGrammar.polarities]),
      signInaptTag: parts.claimGrammar.signInaptTag,
      layers: Object.freeze([...parts.claimGrammar.layers]),
      forms: Object.freeze([...parts.claimGrammar.forms]),
      roleCategories: Object.freeze([...parts.claimGrammar.roleCategories]),
      bindingKinds: Object.freeze([...parts.claimGrammar.bindingKinds]),
      mappingTypes: Object.freeze([...parts.claimGrammar.mappingTypes]),
      placements: Object.freeze([...parts.claimGrammar.placements]),
      reservedRoles: frozenTable(
        Object.entries(parts.claimGrammar.reservedRoles).map(
          ([name, role]) => [name, Object.freeze({ worldKind: role.worldKind })] as const,
        ),
      ),
    });
    this.estimandGrammar = Object.freeze({
      version: parts.estimandGrammar.version,
      forms: Object.freeze([...parts.estimandGrammar.forms]),
      arities: Object.freeze([...parts.estimandGrammar.arities]),
      responseTransformations: Object.freeze([...parts.estimandGrammar.responseTransformations]),
      reversals: Object.freeze([...parts.estimandGrammar.reversals]),
      responseReversals: Object.freeze([...parts.estimandGrammar.responseReversals]),
      exchanges: Object.freeze([...parts.estimandGrammar.exchanges]),
      ties: Object.freeze([...parts.estimandGrammar.ties]),
      outputs: Object.freeze([...parts.estimandGrammar.outputs]),
      parameterTypings: Object.freeze([...parts.estimandGrammar.parameterTypings]),
      domains: Object.freeze([...parts.estimandGrammar.domains]),
      nulls: Object.freeze([...parts.estimandGrammar.nulls]),
      increments: Object.freeze([...parts.estimandGrammar.increments]),
      uncertaintyPropagation: Object.freeze([...parts.estimandGrammar.uncertaintyPropagation]),
      uncertaintyKinds: Object.freeze([...parts.estimandGrammar.uncertaintyKinds]),
      levelSources: Object.freeze([...parts.estimandGrammar.levelSources]),
      referenceKinds: Object.freeze([...parts.estimandGrammar.referenceKinds]),
      restrictionForms: Object.freeze([...parts.estimandGrammar.restrictionForms]),
      standingClasses: Object.freeze([...parts.estimandGrammar.standingClasses]),
    });
    this.measurementGrammar = Object.freeze({
      version: parts.measurementGrammar.version,
      valueTypes: Object.freeze([...parts.measurementGrammar.valueTypes]),
      levelsOfMeasurement: Object.freeze([...parts.measurementGrammar.levelsOfMeasurement]),
      scaleOrientations: Object.freeze([...parts.measurementGrammar.scaleOrientations]),
      transformationKinds: Object.freeze([...parts.measurementGrammar.transformationKinds]),
      monotoneDirections: Object.freeze([...parts.measurementGrammar.monotoneDirections]),
      transformationDomains: Object.freeze([...parts.measurementGrammar.transformationDomains]),
      conversionKinds: Object.freeze([...parts.measurementGrammar.conversionKinds]),
      cardinalities: Object.freeze([...parts.measurementGrammar.cardinalities]),
      evidenceModes: Object.freeze([...parts.measurementGrammar.evidenceModes]),
    });
    this.compositeGrammar = Object.freeze({
      version: parts.compositeGrammar.version,
      shapes: Object.freeze([...parts.compositeGrammar.shapes]),
    });
    this.scopeGrammar = Object.freeze({
      version: parts.scopeGrammar.version,
      relations: Object.freeze([...parts.scopeGrammar.relations]),
    });
    this.kinds = parts.kinds;
    this.relations = parts.relations;
    this.facets = parts.facets;
    Object.freeze(this);
  }

  /** Did this come from the authored document, or merely look as though it had? */
  static is(value: unknown): value is BaseContract {
    return typeof value === "object" && value !== null && #minted in value;
  }
}

/**
 * What a sort's terms are checked against: **exactly one of six arms**, named by
 * `kind`, each carrying exactly its own fields. The arms are the base contract's
 * `binding_kinds`; a binding carrying another arm's field is refused, never read
 * as one of them. Every field is canonical (NFC) text, and the record-id fields
 * use `dataset:sha256:` for datasets and `<kind>:` otherwise, followed by
 * 64 lowercase hex characters.
 */
export type SortBinding =
  | { readonly kind: "release"; readonly namespace: string; readonly release: string }
  | { readonly kind: "dataset"; readonly dataset: string }
  | { readonly kind: "scheme"; readonly scheme: string; readonly version: string }
  | {
      readonly kind: "selection";
      readonly dataset: string;
      readonly rule: string;
      readonly selected: string;
      readonly annotator: string;
    }
  | { readonly kind: "run-output"; readonly run: string; readonly dataset: string }
  | { readonly kind: "world-kind"; readonly worldKind: string };

export interface SortDecl {
  readonly retired: boolean;
  readonly name: string;
  readonly binding: SortBinding;
  /** `null` exactly when the binding is `world-kind`, whose class is the kernel's record-id grammar. */
  readonly identifierClass: IdentifierClass | null;
  readonly categories: readonly string[];
}

/**
 * A dimension, on exactly one side (`placement` is `claim` or `applicability`).
 * `appliesTo` lists operators, local or `<namespace>/<name>`, resolved at compile.
 */
export type RestrictionForm =
  | { readonly form: "term"; readonly sort: string }
  | { readonly form: "interval"; readonly quantityKind: string }
  | { readonly form: "rule"; readonly classes: string }
  | { readonly form: "time-interval" }
  | { readonly form: "union"; readonly of: Exclude<RestrictionForm, { form: "union" }> };
export interface ProcedureKindDecl {
  readonly name: string;
  readonly fillsWithinModel: boolean;
}
export interface AggregationRuleDecl {
  readonly name: string;
}
export interface AssumptionKindDecl {
  readonly name: string;
  readonly collapses: string;
  readonly particulars: readonly string[];
}
export interface MeasurementsDecl {
  readonly sort: string;
  readonly quantityKinds: readonly string[];
}
export interface AspectsDecl {
  readonly quantityKind: string;
  readonly aspectSorts: readonly string[];
}

export interface DimensionDecl {
  readonly retired: boolean;
  readonly name: string;
  readonly restrictionSort?: string;
  readonly restriction: RestrictionForm | null;
  readonly placement: string;
  readonly appliesTo: readonly string[];
}

/**
 * One role of a template. A `one` role holds one referent: its `min` and `max`
 * are both 1 and it admits no coefficient. A `many` role holds a multiset whose
 * size lies in `[min, max]` (`max` `null` is unbounded).
 */
export interface RoleDecl {
  readonly name: string;
  readonly arity: "one" | "many";
  readonly min: number;
  readonly max: number | null;
  readonly coefficients: boolean;
  readonly constraint: readonly string[];
}

export type EventAnchorDecl = { readonly role: string } | { readonly independent: true };

/** A relation template: an operator issued as `<namespace>/<name>`. */
export interface TemplateDecl {
  readonly retired: boolean;
  readonly eventAnchor?: EventAnchorDecl;
  readonly name: string;
  readonly roles: DeclarationTable<RoleDecl>;
  readonly signApt: boolean;
  readonly layers: readonly string[];
  readonly forms: readonly string[];
  /** The roles a composite reads as cause and effect, or `null` for a template forming no edge. */
  readonly edge: { readonly cause: string; readonly effect: string } | null;
  readonly definition: string | null;
  readonly external: { readonly reference: string; readonly mapping: string } | null;
}

/** Which sorts may fill each role of a template. Its name is bookkeeping and never enters claim identity. */
export interface InstantiationDecl {
  readonly retired: boolean;
  readonly name: string;
  readonly template: string;
  readonly roles: Readonly<Record<string, readonly string[]>>;
}

/**
 * A bridging relation: an operator of its own, mapping (`narrower` or
 * `contextual`) to a template whose roles it inherits. `layers` `null` inherits
 * the template's.
 */
export interface BridgeDecl {
  readonly retired: boolean;
  readonly name: string;
  readonly template: string;
  readonly mapping: string;
  readonly roles: Readonly<Record<string, readonly string[]>>;
  readonly layers: readonly string[] | null;
}

/**
 * Which sorts fill the kernel's estimand structure for one instantiation or
 * bridge, keyed by the typed local address of its target, `instantiation:<name>`
 * or `bridge:<name>` (ruling P12): the two tables are separate namespaces and may
 * share a name. `levelSorts` is keyed by role name.
 */
export interface EstimandDecl {
  readonly target: string;
  readonly forms: readonly string[];
  readonly conditioningSorts: readonly string[];
}

/** A named exact conversion from a calendar unit to elapsed time. */
export interface DurationConventionDecl {
  readonly name: string;
  readonly conversion: string;
}

/** Exact decimal coefficients, with their authored spelling retained. */
export interface ExactRational {
  readonly numerator: bigint;
  readonly denominator: bigint;
  readonly text: string;
}

export type QuantityDimension = Readonly<Record<string, number>> | "dimensionless" | "counted" | "construct";

export interface QuantityKindDecl {
  readonly name: string;
  readonly dimension: QuantityDimension;
}

export interface UnitDecl {
  readonly name: string;
  readonly symbol: string;
  readonly quantityKind: string;
  readonly external: Readonly<Record<string, string>> | null;
  readonly calendar: boolean;
}

export interface ConstantDecl {
  readonly name: string;
  readonly value: ExactRational;
  readonly unit: string;
  readonly exact: boolean;
}

export interface ConversionDecl {
  readonly name: string;
  readonly fromUnit: string;
  readonly toUnit: string;
  readonly kind: string;
  readonly factor: ExactRational;
  readonly offset: ExactRational | null;
  readonly exact: boolean;
  readonly error: ExactRational | null;
  readonly constant: string | null;
}

export interface TransformationDecl {
  readonly name: string;
  readonly kind: string;
  readonly scale: ExactRational | null;
  readonly offset: ExactRational | null;
  readonly base: ExactRational | null;
  readonly direction: string | null;
  readonly fixed: boolean;
  readonly domain: string;
  readonly invertible: boolean;
}

export const SUPPORTED_ESTIMAND_FORMS = Object.freeze([
  "contrast",
  "quantity",
  "law-parameters",
  "event-locked",
  "association",
  "enrichment",
]);
export const SUPPORTED_ESTIMAND_ARITIES = Object.freeze(["one", "two", "k", "n", "not-applicable"]);
export const SUPPORTED_ESTIMAND_RESPONSE_TRANSFORMATIONS = Object.freeze([
  "invariant-strictly-increasing",
  "equivariant-positive-affine",
  "equivariant-affine",
  "invariant-positive-scaling",
  "fixed",
  "none",
  "by-parameters",
]);
export const SUPPORTED_ESTIMAND_REVERSALS = Object.freeze([
  "invariant",
  "complement",
  "negate",
  "reciprocal",
  "undefined",
  "not-applicable",
]);
export const SUPPORTED_ESTIMAND_RESPONSE_REVERSALS = Object.freeze([
  "invariant",
  "complement",
  "negate",
  "undefined",
  "not-applicable",
]);
export const SUPPORTED_ESTIMAND_EXCHANGES = Object.freeze(["symmetric", "directed", "not-applicable"]);
export const SUPPORTED_ESTIMAND_TIES = Object.freeze(["undefined", "midrank", "ignored", "not-applicable"]);
export const SUPPORTED_ESTIMAND_OUTPUTS = Object.freeze([
  "response-difference",
  "response-level",
  "response-log-level",
  "dimensionless",
  "declared",
]);
export const SUPPORTED_ESTIMAND_PARAMETER_TYPINGS = Object.freeze([
  "independent",
  "response-level",
  "response-difference",
  "response-log-level",
  "dimensionless",
]);
export const SUPPORTED_ESTIMAND_DOMAINS = Object.freeze([
  "real",
  "nonnegative",
  "positive",
  "unit-interval",
  "signed-unit-interval",
  "not-applicable",
]);
export const SUPPORTED_ESTIMAND_NULLS = Object.freeze(["zero", "one", "half", "none"]);
export const SUPPORTED_ESTIMAND_INCREMENTS = Object.freeze(["linear", "none", "not-applicable"]);
export const SUPPORTED_ESTIMAND_UNCERTAINTY_PROPAGATION = Object.freeze(["exact", "recompute", "none"]);
export const SUPPORTED_ESTIMAND_LEVEL_SOURCES = Object.freeze(["role-terms", "rule-classes", "axis", "roles"]);
export const SUPPORTED_ESTIMAND_REFERENCE_KINDS = Object.freeze(["value", "null"]);
export const SUPPORTED_ESTIMAND_RESTRICTION_FORMS = Object.freeze([
  "term",
  "interval",
  "union",
  "time-interval",
  "rule",
]);
export const SUPPORTED_ESTIMAND_STANDING_CLASSES = Object.freeze(["empirical", "model", "calibrated-model"]);

export interface ParameterDecl {
  readonly typing: string;
  readonly domain: string;
}
export interface FunctionalDecl {
  readonly form: string;
  readonly arity: string;
  readonly response_transformation: string;
  readonly reversal: string;
  readonly response_reversal: string;
  readonly exchange: string;
  readonly ties: string;
  readonly output: string;
  readonly domain: string;
  readonly null: string;
  readonly increment: string;
  readonly uncertainty: string;
  readonly parameters: DeclarationTable<ParameterDecl> | "not-applicable";
  readonly response_axis?: string;
}
export interface IdentificationClassDecl {
  readonly name: string;
  readonly licensesLayers: readonly string[];
}
export interface DesignDecl {
  readonly name: string;
}
export interface SelectionMechanismDecl {
  readonly name: string;
}

export type DefiningSource = Readonly<{ id: string }>;

export class DomainContract {
  #minted = true;
  readonly namespace: string;
  readonly version: number;
  readonly contentIdentity: string;
  readonly predecessor: string | null;
  readonly definingSource: DefiningSource | null;
  readonly sorts: DeclarationTable<SortDecl>;
  readonly dimensions: DeclarationTable<DimensionDecl>;
  readonly templates: DeclarationTable<TemplateDecl>;
  readonly instantiations: DeclarationTable<InstantiationDecl>;
  readonly bridges: DeclarationTable<BridgeDecl>;
  /** Keyed by typed local target, `instantiation:<name>` or `bridge:<name>`. */
  readonly estimands: DeclarationTable<EstimandDecl>;
  readonly durationConventions: DeclarationTable<DurationConventionDecl>;
  readonly functionals: DeclarationTable<FunctionalDecl>;
  readonly identificationClasses: DeclarationTable<IdentificationClassDecl>;
  readonly designs: DeclarationTable<DesignDecl>;
  readonly selectionMechanisms: DeclarationTable<SelectionMechanismDecl>;
  readonly procedureKinds: DeclarationTable<ProcedureKindDecl>;
  readonly aggregationRules: DeclarationTable<AggregationRuleDecl>;
  readonly assumptionKinds: DeclarationTable<AssumptionKindDecl>;
  readonly measurements: DeclarationTable<MeasurementsDecl>;
  readonly aspects: DeclarationTable<AspectsDecl>;
  readonly quantityKinds: DeclarationTable<QuantityKindDecl>;
  readonly units: DeclarationTable<UnitDecl>;
  readonly constants: DeclarationTable<ConstantDecl>;
  readonly conversions: DeclarationTable<ConversionDecl>;
  readonly transformations: DeclarationTable<TransformationDecl>;
  /** Declared scope relations (scope containment design §4), retired ones included. */
  readonly scopeRelations: DeclarationTable<ScopeRelationDecl>;
  readonly facets: DeclarationTable<FacetDecl>;

  /**
   * The base contract this domain was **typed against**.
   *
   * A domain's layer selections are checked once, here at parse time, and the
   * compiled operator then carries them as facts that nothing revalidates. So
   * parsing under one base and compiling under another needs no forgery at all —
   * both contracts are genuine, both parsers did their jobs — and produces a
   * claim standing on a layer the compiled base does not declare. The missing
   * check was never on either contract; it is **between** them, and this field
   * is what makes it possible.
   *
   * Held as the object, compared by reference when compiling a profile. Succession
   * separately compares base content identities, as Python does.
   * Reference equality is the **stricter** of the two — it also refuses
   * two separate parses of identical bytes — and strictness is the safe
   * direction for the reduced implementation: it can refuse what Python accepts,
   * never accept what Python refuses.
   */
  readonly base: BaseContract;

  constructor(
    token: symbol,
    parts: {
      namespace: string;
      version: number;
      contentIdentity: string;
      predecessor: string | null;
      definingSource: DefiningSource | null;
      sorts: DeclarationTable<SortDecl>;
      dimensions: DeclarationTable<DimensionDecl>;
      templates: DeclarationTable<TemplateDecl>;
      instantiations: DeclarationTable<InstantiationDecl>;
      bridges: DeclarationTable<BridgeDecl>;
      estimands: DeclarationTable<EstimandDecl>;
      durationConventions: DeclarationTable<DurationConventionDecl>;
      functionals: DeclarationTable<FunctionalDecl>;
      identificationClasses: DeclarationTable<IdentificationClassDecl>;
      designs: DeclarationTable<DesignDecl>;
      selectionMechanisms: DeclarationTable<SelectionMechanismDecl>;
      procedureKinds: DeclarationTable<ProcedureKindDecl>;
      aggregationRules: DeclarationTable<AggregationRuleDecl>;
      assumptionKinds: DeclarationTable<AssumptionKindDecl>;
      measurements: DeclarationTable<MeasurementsDecl>;
      aspects: DeclarationTable<AspectsDecl>;
      quantityKinds: DeclarationTable<QuantityKindDecl>;
      units: DeclarationTable<UnitDecl>;
      constants: DeclarationTable<ConstantDecl>;
      conversions: DeclarationTable<ConversionDecl>;
      transformations: DeclarationTable<TransformationDecl>;
      scopeRelations: DeclarationTable<ScopeRelationDecl>;
      facets: DeclarationTable<FacetDecl>;
      base: BaseContract;
    },
  ) {
    if (new.target !== DomainContract) {
      throw new SubclassRefused("DomainContract is sealed: a subclass could stand in for a parsed contract");
    }
    if (token !== MINT) {
      throw new UnparsedContract(
        "DomainContract is parsed, never authored — use parseDomainContract(text, source, base). An authored " +
          "one would issue operators, sorts and dimensions that no document declares.",
      );
    }
    this.namespace = parts.namespace;
    this.version = parts.version;
    this.contentIdentity = parts.contentIdentity;
    this.predecessor = parts.predecessor;
    this.definingSource = parts.definingSource;
    this.sorts = parts.sorts;
    this.dimensions = parts.dimensions;
    this.templates = parts.templates;
    this.instantiations = parts.instantiations;
    this.bridges = parts.bridges;
    this.estimands = parts.estimands;
    this.durationConventions = parts.durationConventions;
    this.functionals = parts.functionals;
    this.identificationClasses = parts.identificationClasses;
    this.designs = parts.designs;
    this.selectionMechanisms = parts.selectionMechanisms;
    this.procedureKinds = parts.procedureKinds;
    this.aggregationRules = parts.aggregationRules;
    this.assumptionKinds = parts.assumptionKinds;
    this.measurements = parts.measurements;
    this.aspects = parts.aspects;
    this.quantityKinds = parts.quantityKinds;
    this.units = parts.units;
    this.constants = parts.constants;
    this.conversions = parts.conversions;
    this.transformations = parts.transformations;
    this.scopeRelations = parts.scopeRelations;
    this.facets = parts.facets;
    this.base = parts.base;
    Object.freeze(this);
  }

  static is(value: unknown): value is DomainContract {
    return typeof value === "object" && value !== null && #minted in value;
  }
}

function mapping(value: unknown, where: string): Record<string, unknown> {
  if (typeof value !== "object" || value === null || Array.isArray(value)) {
    throw new MalformedContract(`${where}: expected a mapping, found ${JSON.stringify(value)}`);
  }
  return value as Record<string, unknown>;
}

function exactFields(value: Record<string, unknown>, required: string[], optional: string[], where: string): void {
  const permitted = new Set([...required, ...optional]);
  for (const key of Object.keys(value)) {
    // An unrecognized field is refused at load, never ignored — a contract
    // quietly accepting one would make the reader and the loader disagree about
    // what the document says.
    if (!permitted.has(key)) throw new MalformedContract(`${where}: unknown field ${JSON.stringify(key)}`);
  }
  for (const key of required) {
    if (!(key in value)) throw new MalformedContract(`${where}: missing field ${JSON.stringify(key)}`);
  }
}

function positiveInt(value: unknown, where: string): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < 1) {
    throw new MalformedContract(`${where}: expected a positive integer, found ${JSON.stringify(value)}`);
  }
  return value;
}

function tag(value: unknown, where: string): string {
  if (typeof value !== "string" || !NAME.test(value)) {
    throw new MalformedContract(`${where}: ${JSON.stringify(value)} is not a tag; expected \`[a-z][a-z0-9-]*\``);
  }
  return value;
}

function closedSet(value: unknown, where: string): string[] {
  if (!Array.isArray(value) || value.length === 0) {
    throw new MalformedContract(`${where}: expected a non-empty list`);
  }
  const tags = value.map((entry, index) => tag(entry, `${where}[${index}]`));
  if (new Set(tags).size !== tags.length) throw new MalformedContract(`${where}: duplicate tag in a closed set`);
  return tags;
}

/** Exact equality with the set this implementation operates (ruling P2): wider and narrower both refuse. */
function requireOperated(declared: readonly string[], supported: readonly string[], where: string): void {
  const unoperable = [
    ...declared.filter((entry) => !supported.includes(entry)),
    ...supported.filter((entry) => !declared.includes(entry)),
  ].sort();
  if (unoperable.length > 0)
    throw new MalformedContract(
      `${where}: does not declare exactly the set this implementation operates; ${JSON.stringify(unoperable)} is not operable here`,
    );
}

function reservedRoles(
  value: unknown,
  kinds: DeclarationTable<KindDecl>,
  where: string,
): Readonly<Record<string, ReservedRole>> {
  const table = mapping(value, where);
  requireOperated(Object.keys(table), SUPPORTED_RESERVED_ROLES, where);
  const entries: [string, ReservedRole][] = [];
  for (const [name, entryValue] of Object.entries(table)) {
    const roleWhere = `${where}.${tag(name, where)}`;
    const entry = mapping(entryValue, roleWhere);
    exactFields(entry, ["world_kind"], [], roleWhere);
    const worldKind = tag(entry.world_kind, `${roleWhere}.world_kind`);
    const declared = Object.hasOwn(kinds, worldKind) ? kinds[worldKind] : undefined;
    if (declared === undefined || declared.role !== "world")
      throw new MalformedContract(
        `${roleWhere}.world_kind: ${JSON.stringify(worldKind)} is not a world kind this contract declares`,
      );
    entries.push([name, Object.freeze({ worldKind })]);
  }
  return frozenTable(entries);
}

function parseField(name: string, value: unknown, where: string): FieldDecl {
  if (!FIELD_NAME.test(name))
    throw new MalformedContract(`${where}: ${JSON.stringify(name)} is not a field identifier`);
  const body = mapping(value, where);
  exactFields(body, ["type", "required"], ["kinds", "schemes"], where);
  const type = body.type;
  if (typeof type !== "string" || !(FIELD_TYPES as readonly string[]).includes(type)) {
    throw new MalformedContract(`${where}: type ${JSON.stringify(type)} is not one of ${FIELD_TYPES.join(", ")}`);
  }
  if (typeof body.required !== "boolean") throw new MalformedContract(`${where}: required is a mandatory boolean`);
  if ("kinds" in body !== (type === "ref"))
    throw new MalformedContract(`${where}: kinds is required for type ref and refused for every other type`);
  if ("schemes" in body !== (type === "locator"))
    throw new MalformedContract(`${where}: schemes is required for type locator and refused for every other type`);
  return Object.freeze({
    name,
    type: type as FieldType,
    required: body.required,
    kinds: Object.freeze(type === "ref" ? closedSet(body.kinds, `${where}.kinds`) : []),
    schemes: Object.freeze(type === "locator" ? closedSet(body.schemes, `${where}.schemes`) : []),
  });
}

export function parseFacetDeclarations(
  value: unknown,
  where: string,
  namespace: string | null,
): DeclarationTable<FacetDecl> {
  const entries: [string, FacetDecl][] = [];
  for (const [local, bodyValue] of Object.entries(mapping(value, where))) {
    const facetWhere = `${where}.${local}`;
    const body = mapping(bodyValue, facetWhere);
    const key = namespace === null ? tag(local, facetWhere) : `${namespace}/${tag(local, facetWhere)}`;
    if ("description" in body && typeof body.description !== "string")
      throw new MalformedContract(`${facetWhere}: description is a string, never null`);
    let shape: "reader" | "schema";
    let attachesTo: readonly string[] = Object.freeze([]);
    if (namespace === null) {
      if (body.shape !== "reader" && body.shape !== "schema")
        throw new MalformedContract(`${facetWhere}: shape is reader or schema`);
      shape = body.shape;
      if (shape === "reader") {
        exactFields(body, ["shape", "reader"], ["description"], facetWhere);
        if (typeof body.reader !== "string" || body.reader === "")
          throw new MalformedContract(`${facetWhere}: a reader-shaped facet names its reader`);
        entries.push([key, Object.freeze({ key, shape, fields: frozenTable<FieldDecl>([]), attachesTo })]);
        continue;
      }
      exactFields(body, ["shape", "fields"], ["description"], facetWhere);
    } else {
      exactFields(body, ["attaches_to", "fields"], ["description"], facetWhere);
      shape = "schema";
      attachesTo = Object.freeze(closedSet(body.attaches_to, `${facetWhere}.attaches_to`));
    }
    const fields = frozenTable(
      Object.entries(mapping(body.fields, `${facetWhere}.fields`)).map(([name, fieldValue]) => [
        name,
        parseField(name, fieldValue, `${facetWhere}.fields.${name}`),
      ]),
    );
    entries.push([key, Object.freeze({ key, shape, fields, attachesTo })]);
  }
  return frozenTable(entries);
}

function timeRoleTerm(value: unknown, source: string): string {
  if (typeof value !== "string" || !/^[a-z][a-z0-9-]*\/[a-z][a-z0-9-]*$/.test(value) || value.endsWith("\n")) {
    throw new MalformedContract(`${source}.time_roles: expected a qualified term`);
  }
  return value;
}

export function parseBaseContract(text: string, source: string): BaseContract {
  const document = mapping(readDocument(text, source), source);
  exactFields(
    document,
    [
      "contract",
      "version",
      "claim_grammar",
      "time_roles",
      "estimand_grammar",
      "measurement_grammar",
      "composite_grammar",
      "scope_grammar",
      "kinds",
      "relations",
      "facets",
    ],
    [],
    source,
  );
  if (document.contract !== "science") {
    throw new MalformedContract(
      `${source}: the base contract is named \`science\`, found ${JSON.stringify(document.contract)}`,
    );
  }
  const grammarDocument = mapping(document.claim_grammar, `${source}.claim_grammar`);
  exactFields(
    grammarDocument,
    [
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
    ],
    [],
    `${source}.claim_grammar`,
  );
  const grammarVersion = positiveInt(grammarDocument.version, `${source}.claim_grammar.version`);
  if (grammarVersion !== CLAIM_GRAMMAR_VERSION)
    throw new MalformedContract(
      `${source}.claim_grammar.version: ${grammarVersion}, and this implementation reads claim grammar version ${CLAIM_GRAMMAR_VERSION} only`,
    );
  const operatedSet = (name: string, supported: readonly string[]): string[] => {
    const declared = closedSet(grammarDocument[name], `${source}.claim_grammar.${name}`);
    requireOperated(declared, supported, `${source}.claim_grammar.${name}`);
    return declared;
  };
  const forms = operatedSet("forms", SUPPORTED_FORMS);
  const roleCategories = operatedSet("role_categories", SUPPORTED_ROLE_CATEGORIES);
  const bindingKinds = operatedSet("binding_kinds", SUPPORTED_BINDING_KINDS);
  const mappingTypes = operatedSet("mapping_types", SUPPORTED_MAPPING_TYPES);
  const placements = operatedSet("placements", SUPPORTED_PLACEMENTS);
  if (grammarDocument.tag_encoding !== TAG_ENCODING) {
    throw new MalformedContract(
      `${source}.claim_grammar.tag_encoding: this implementation carries ${TAG_ENCODING}, ` +
        `the contract names ${JSON.stringify(grammarDocument.tag_encoding)}`,
    );
  }
  const polarities = closedSet(grammarDocument.polarities, `${source}.claim_grammar.polarities`);
  const signInaptTag = tag(grammarDocument.sign_inapt_tag, `${source}.claim_grammar.sign_inapt_tag`);
  if (polarities.includes(signInaptTag)) {
    // `inapt` and `unsigned` are different facts, and a projection that
    // cannot tell them apart has lost the distinction it exists to carry.
    throw new MalformedContract(
      `${source}.claim_grammar.sign_inapt_tag: ${JSON.stringify(signInaptTag)} is also an assertable polarity`,
    );
  }
  const compositeDocument = mapping(document.composite_grammar, `${source}.composite_grammar`);
  exactFields(compositeDocument, ["version", "shapes"], [], `${source}.composite_grammar`);
  const shapes = closedSet(compositeDocument.shapes, `${source}.composite_grammar.shapes`);
  for (const shape of shapes) {
    if (!SUPPORTED_SHAPES.includes(shape))
      throw new MalformedContract(
        `${source}.composite_grammar.shapes: ${JSON.stringify(shape)} is not a shape this implementation derives`,
      );
  }
  const compositeGrammar: CompositeGrammar = Object.freeze({
    version: positiveInt(compositeDocument.version, `${source}.composite_grammar.version`),
    shapes: Object.freeze(shapes),
  });
  const scopeDocument = mapping(document.scope_grammar, `${source}.scope_grammar`);
  exactFields(scopeDocument, ["version", "relations"], [], `${source}.scope_grammar`);
  const scopeVersion = positiveInt(scopeDocument.version, `${source}.scope_grammar.version`);
  if (scopeVersion !== SCOPE_GRAMMAR_VERSION)
    throw new MalformedContract(
      `${source}.scope_grammar.version: ${scopeVersion}, and this implementation reads scope grammar version ${SCOPE_GRAMMAR_VERSION} only`,
    );
  const scopeRelationTags = closedSet(scopeDocument.relations, `${source}.scope_grammar.relations`);
  requireOperated(scopeRelationTags, SUPPORTED_SCOPE_RELATIONS, `${source}.scope_grammar.relations`);
  const scopeGrammar: ScopeGrammar = Object.freeze({ version: scopeVersion, relations: scopeRelationTags });
  const estimandDocument = mapping(document.estimand_grammar, `${source}.estimand_grammar`);
  exactFields(
    estimandDocument,
    [
      "version",
      "tag_encoding",
      "forms",
      "arities",
      "response_transformations",
      "reversals",
      "response_reversals",
      "exchanges",
      "ties",
      "outputs",
      "parameter_typings",
      "domains",
      "nulls",
      "increments",
      "uncertainty_propagation",
      "uncertainty_kinds",
      "level_sources",
      "reference_kinds",
      "restriction_forms",
      "standing_classes",
    ],
    [],
    `${source}.estimand_grammar`,
  );
  if (estimandDocument.tag_encoding !== TAG_ENCODING || estimandDocument.version !== 4) {
    throw new MalformedContract(`${source}.estimand_grammar: requires version 4 and ${TAG_ENCODING}`);
  }
  const estimandGrammar: EstimandGrammar = {
    version: 4,
    forms: closedSet(estimandDocument.forms, `${source}.estimand_grammar.forms`),
    arities: closedSet(estimandDocument.arities, `${source}.estimand_grammar.arities`),
    responseTransformations: closedSet(
      estimandDocument.response_transformations,
      `${source}.estimand_grammar.response_transformations`,
    ),
    reversals: closedSet(estimandDocument.reversals, `${source}.estimand_grammar.reversals`),
    responseReversals: closedSet(estimandDocument.response_reversals, `${source}.estimand_grammar.response_reversals`),
    exchanges: closedSet(estimandDocument.exchanges, `${source}.estimand_grammar.exchanges`),
    ties: closedSet(estimandDocument.ties, `${source}.estimand_grammar.ties`),
    outputs: closedSet(estimandDocument.outputs, `${source}.estimand_grammar.outputs`),
    parameterTypings: closedSet(estimandDocument.parameter_typings, `${source}.estimand_grammar.parameter_typings`),
    domains: closedSet(estimandDocument.domains, `${source}.estimand_grammar.domains`),
    nulls: closedSet(estimandDocument.nulls, `${source}.estimand_grammar.nulls`),
    increments: closedSet(estimandDocument.increments, `${source}.estimand_grammar.increments`),
    uncertaintyPropagation: closedSet(
      estimandDocument.uncertainty_propagation,
      `${source}.estimand_grammar.uncertainty_propagation`,
    ),
    uncertaintyKinds: closedSet(estimandDocument.uncertainty_kinds, `${source}.estimand_grammar.uncertainty_kinds`),
    levelSources: closedSet(estimandDocument.level_sources, `${source}.estimand_grammar.level_sources`),
    referenceKinds: closedSet(estimandDocument.reference_kinds, `${source}.estimand_grammar.reference_kinds`),
    restrictionForms: closedSet(estimandDocument.restriction_forms, `${source}.estimand_grammar.restriction_forms`),
    standingClasses: closedSet(estimandDocument.standing_classes, `${source}.estimand_grammar.standing_classes`),
  };
  for (const [name, declared, supported] of [
    ["forms", estimandGrammar.forms, SUPPORTED_ESTIMAND_FORMS],
    ["arities", estimandGrammar.arities, SUPPORTED_ESTIMAND_ARITIES],
    ["response_transformations", estimandGrammar.responseTransformations, SUPPORTED_ESTIMAND_RESPONSE_TRANSFORMATIONS],
    ["reversals", estimandGrammar.reversals, SUPPORTED_ESTIMAND_REVERSALS],
    ["response_reversals", estimandGrammar.responseReversals, SUPPORTED_ESTIMAND_RESPONSE_REVERSALS],
    ["exchanges", estimandGrammar.exchanges, SUPPORTED_ESTIMAND_EXCHANGES],
    ["ties", estimandGrammar.ties, SUPPORTED_ESTIMAND_TIES],
    ["outputs", estimandGrammar.outputs, SUPPORTED_ESTIMAND_OUTPUTS],
    ["parameter_typings", estimandGrammar.parameterTypings, SUPPORTED_ESTIMAND_PARAMETER_TYPINGS],
    ["domains", estimandGrammar.domains, SUPPORTED_ESTIMAND_DOMAINS],
    ["nulls", estimandGrammar.nulls, SUPPORTED_ESTIMAND_NULLS],
    ["increments", estimandGrammar.increments, SUPPORTED_ESTIMAND_INCREMENTS],
    ["uncertainty_propagation", estimandGrammar.uncertaintyPropagation, SUPPORTED_ESTIMAND_UNCERTAINTY_PROPAGATION],
    ["uncertainty_kinds", estimandGrammar.uncertaintyKinds, SUPPORTED_UNCERTAINTY_KINDS],
    ["level_sources", estimandGrammar.levelSources, SUPPORTED_ESTIMAND_LEVEL_SOURCES],
    ["reference_kinds", estimandGrammar.referenceKinds, SUPPORTED_ESTIMAND_REFERENCE_KINDS],
    ["restriction_forms", estimandGrammar.restrictionForms, SUPPORTED_ESTIMAND_RESTRICTION_FORMS],
    ["standing_classes", estimandGrammar.standingClasses, SUPPORTED_ESTIMAND_STANDING_CLASSES],
  ] as const) {
    requireOperated(declared, supported, `${source}.estimand_grammar.${name}`);
  }
  const measurementDocument = mapping(document.measurement_grammar, `${source}.measurement_grammar`);
  exactFields(
    measurementDocument,
    [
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
    ],
    [],
    `${source}.measurement_grammar`,
  );
  if (measurementDocument.tag_encoding !== TAG_ENCODING) {
    throw new MalformedContract(
      `${source}.measurement_grammar.tag_encoding: this implementation carries ${TAG_ENCODING}, the contract names ${JSON.stringify(measurementDocument.tag_encoding)}`,
    );
  }
  const measurementVersion = positiveInt(measurementDocument.version, `${source}.measurement_grammar.version`);
  if (measurementVersion !== MEASUREMENT_GRAMMAR_VERSION)
    throw new MalformedContract(
      `${source}.measurement_grammar.version: ${measurementVersion}, and this implementation reads measurement grammar version ${MEASUREMENT_GRAMMAR_VERSION} only`,
    );
  const measurementGrammar: MeasurementGrammar = {
    version: measurementVersion,
    valueTypes: closedSet(measurementDocument.value_types, `${source}.measurement_grammar.value_types`),
    levelsOfMeasurement: closedSet(
      measurementDocument.levels_of_measurement,
      `${source}.measurement_grammar.levels_of_measurement`,
    ),
    scaleOrientations: closedSet(
      measurementDocument.scale_orientations,
      `${source}.measurement_grammar.scale_orientations`,
    ),
    transformationKinds: closedSet(
      measurementDocument.transformation_kinds,
      `${source}.measurement_grammar.transformation_kinds`,
    ),
    monotoneDirections: closedSet(
      measurementDocument.monotone_directions,
      `${source}.measurement_grammar.monotone_directions`,
    ),
    transformationDomains: closedSet(
      measurementDocument.transformation_domains,
      `${source}.measurement_grammar.transformation_domains`,
    ),
    conversionKinds: closedSet(measurementDocument.conversion_kinds, `${source}.measurement_grammar.conversion_kinds`),
    cardinalities: closedSet(measurementDocument.cardinalities, `${source}.measurement_grammar.cardinalities`),
    evidenceModes: closedSet(measurementDocument.evidence_modes, `${source}.measurement_grammar.evidence_modes`),
  };
  for (const [name, declared, supported] of [
    ["value_types", measurementGrammar.valueTypes, SUPPORTED_VALUE_TYPES],
    ["levels_of_measurement", measurementGrammar.levelsOfMeasurement, SUPPORTED_LEVELS_OF_MEASUREMENT],
    ["scale_orientations", measurementGrammar.scaleOrientations, SUPPORTED_SCALE_ORIENTATIONS],
    ["transformation_kinds", measurementGrammar.transformationKinds, SUPPORTED_TRANSFORMATION_KINDS],
    ["monotone_directions", measurementGrammar.monotoneDirections, SUPPORTED_MONOTONE_DIRECTIONS],
    ["transformation_domains", measurementGrammar.transformationDomains, SUPPORTED_TRANSFORMATION_DOMAINS],
    ["conversion_kinds", measurementGrammar.conversionKinds, SUPPORTED_CONVERSION_KINDS],
    ["cardinalities", measurementGrammar.cardinalities, SUPPORTED_CARDINALITIES],
    ["evidence_modes", measurementGrammar.evidenceModes, SUPPORTED_EVIDENCE_MODES],
  ] as const) {
    requireOperated(declared, supported, `${source}.measurement_grammar.${name}`);
  }
  const facets = parseFacetDeclarations(document.facets, `${source}.facets`, null);
  const kindEntries: [string, KindDecl][] = [];
  for (const [name, bodyValue] of Object.entries(mapping(document.kinds, `${source}.kinds`))) {
    const where = `${source}.kinds.${name}`;
    const body = mapping(bodyValue, where);
    if (Object.keys(body).length > 0) exactFields(body, ["facets"], ["domain", "role"], where);
    const role = body.role === undefined ? "world" : body.role;
    if (role !== "world" && role !== "prose") throw new MalformedContract(`${where}: role is world or prose`);
    const facetBody = mapping("facets" in body ? body.facets : {}, `${where}.facets`);
    if (role === "prose" && (body.domain !== undefined || Object.keys(facetBody).some((key) => key !== "display")))
      throw new MalformedContract(`${where}: a prose kind carries no domain and no facet but display`);
    if (
      role === "world" &&
      Object.keys(body).length > 0 &&
      (typeof body.domain !== "string" || !SEMANTIC_DOMAIN.test(body.domain))
    )
      throw new MalformedContract(`${where}: a governed kind names a science.<kind>.v<n> domain`);
    const uses: [string, FacetUse][] = [];
    for (const [key, useValue] of Object.entries(facetBody)) {
      if (!(key in facets))
        throw new MalformedContract(`${where}.facets: ${JSON.stringify(key)} is not a declared facet`);
      const use = mapping(useValue, `${where}.facets.${key}`);
      exactFields(use, ["required", "covered"], [], `${where}.facets.${key}`);
      if (typeof use.required !== "boolean" || typeof use.covered !== "boolean")
        throw new MalformedContract(`${where}.facets.${key}: required and covered are booleans`);
      uses.push([key, Object.freeze({ required: use.required, covered: use.covered })]);
    }
    kindEntries.push([
      name,
      Object.freeze({
        name,
        role,
        domain: role === "world" && typeof body.domain === "string" ? body.domain : null,
        facets: frozenTable(uses),
      }),
    ]);
  }
  const kinds = frozenTable(kindEntries);
  const relationEntries: [string, RelationDecl][] = [];
  for (const [name, bodyValue] of Object.entries(mapping(document.relations, `${source}.relations`))) {
    const where = `${source}.relations.${name}`;
    const body = mapping(bodyValue, where);
    exactFields(body, ["group", "sources", "targets"], ["same_kind"], where);
    if (body.group !== "world" && body.group !== "lifecycle")
      throw new MalformedContract(`${where}: group is world or lifecycle`);
    const sources = Object.freeze(closedSet(body.sources, `${where}.sources`));
    const targets = Object.freeze(closedSet(body.targets, `${where}.targets`));
    for (const kind of [...sources, ...targets])
      if (!(kind in kinds)) throw new MalformedContract(`${where}: ${JSON.stringify(kind)} is not a declared kind`);
    const sameKind = body.same_kind === undefined ? false : body.same_kind;
    if (typeof sameKind !== "boolean") throw new MalformedContract(`${where}.same_kind: is a boolean`);
    if (sameKind) {
      const sourceSet = new Set(sources);
      const targetSet = new Set(targets);
      const equal = sourceSet.size === targetSet.size && [...sourceSet].every((kind) => targetSet.has(kind));
      if (!equal) throw new MalformedContract(`${where}.same_kind: requires sources and targets to be equal sets`);
    }
    if (name === "composes") {
      const [composesSources, composesTargets] = COMPOSES_SIGNATURE;
      const exact = (declared: readonly string[], one: readonly string[]) =>
        declared.length === one.length && declared.every((kind, index) => kind === one[index]);
      if (!exact(sources, composesSources) || !exact(targets, composesTargets))
        throw new MalformedContract(
          `${where}: composes is ${composesSources[0]} → ${composesTargets[0]}, one signature and no other; ` +
            `found ${JSON.stringify(sources)} → ${JSON.stringify(targets)}`,
        );
    }
    relationEntries.push([name, Object.freeze({ name, group: body.group, sources, targets, sameKind })]);
  }
  const relations = frozenTable(relationEntries);
  const rawTimeRoles = mapping(document.time_roles, `${source}.time_roles`);
  exactFields(rawTimeRoles, ["source", "duration", "frequency", "second", "hertz"], [], `${source}.time_roles`);
  const timeRoles: TimeRoles = Object.freeze({
    source: parseDefiningSource({ id: rawTimeRoles.source }, `${source}.time_roles.source`).id,
    duration: timeRoleTerm(rawTimeRoles.duration, source),
    frequency: timeRoleTerm(rawTimeRoles.frequency, source),
    second: timeRoleTerm(rawTimeRoles.second, source),
    hertz: timeRoleTerm(rawTimeRoles.hertz, source),
  });
  const contract = new BaseContract(MINT, {
    version: positiveInt(document.version, `${source}.version`),
    claimGrammar: {
      version: grammarVersion,
      quantifiers: closedSet(grammarDocument.quantifiers, `${source}.claim_grammar.quantifiers`),
      polarities,
      signInaptTag,
      layers: closedSet(grammarDocument.layers, `${source}.claim_grammar.layers`),
      forms,
      roleCategories,
      bindingKinds,
      mappingTypes,
      placements,
      reservedRoles: reservedRoles(grammarDocument.reserved_roles, kinds, `${source}.claim_grammar.reserved_roles`),
    },
    estimandGrammar,
    timeRoles,
    measurementGrammar,
    compositeGrammar,
    scopeGrammar,
    kinds,
    relations,
    facets,
  });
  baseIdentities.set(contract, digest("science.contract.v1", identityDocument(document)));
  return contract;
}

// --- domain contracts -------------------------------------------------------------
//
// Mirrored from the Python parser (`beliefs.contract.domain`), refusal for
// refusal: both implementations read one document, and a case one refuses and
// the other reads is the divergence the parity obligation exists to prevent.
// Retirement is typed here and enforced by the claim authoring constructor.

/** The v1 grammar's top-level tables, refused by name under base v2. */
const V1_FIELDS = ["operators", "edges"];
const ARITIES = ["one", "many"];
/** The form a sign-inapt template may not declare: a null claim asserts an effect absent, which only a signed relation has. */
const NULL_FORM = "null";
const BRIDGE_REFUSED_MAPPINGS = ["exact", "broader"];
const ESTIMAND_TARGET_KINDS = ["instantiation", "bridge"];
const ROLE_OPTIONAL = ["min", "max", "coefficients", "constraint"];

/** Each binding arm's fields, by their document spelling. */
const BINDING_ARMS: Readonly<Record<string, readonly string[]>> = Object.freeze({
  release: ["namespace", "release"],
  dataset: ["dataset"],
  scheme: ["scheme", "version"],
  selection: ["dataset", "rule", "selected", "annotator"],
  "run-output": ["run", "dataset"],
  "world-kind": ["world_kind"],
});

function retired(body: Record<string, unknown>, where: string): boolean {
  return "retired" in body ? bool(body.retired, `${where}.retired`) : false;
}

function declarations(value: unknown, where: string): Record<string, unknown> {
  const table = value === undefined ? {} : mapping(value, where);
  for (const name of Object.keys(table)) tag(name, `${where}: ${name}`);
  return table;
}

function shown(value: unknown): string {
  return value === undefined ? "undefined" : JSON.stringify(value);
}

/** Canonical identifier text: a non-empty string in NFC, as the Python side's `not_a_canonical_identifier`. */
function canonicalText(value: unknown, where: string): string {
  if (typeof value !== "string") {
    throw new MalformedContract(
      `${where}: ${shown(value)} is a ${value === null ? "null" : typeof value}, not a string.`,
    );
  }
  if (value === "") throw new MalformedContract(`${where}: the empty string is not an identifier.`);
  if (value.normalize("NFC") !== value) {
    throw new MalformedContract(`${where}: ${JSON.stringify(value)} is not in NFC; normalize it where it enters.`);
  }
  return value;
}

function recordId(value: string, kind: string, where: string): string {
  const prefix = kind === "dataset" ? "dataset:sha256:" : `${kind}:`;
  if (!new RegExp(`^${prefix}[0-9a-f]{64}$`).test(value)) {
    throw new MalformedContract(
      `${where}: ${JSON.stringify(value)} is not a ${kind} record id, \`${prefix}\` followed by 64 lowercase hex characters`,
    );
  }
  return value;
}

function bool(value: unknown, where: string): boolean {
  if (typeof value !== "boolean")
    throw new MalformedContract(`${where}: expected true or false, found ${shown(value)}`);
  return value;
}

function count(value: unknown, where: string, floor: number): number {
  if (typeof value !== "number" || !Number.isInteger(value) || value < floor) {
    throw new MalformedContract(`${where}: expected an integer of at least ${floor}, found ${shown(value)}`);
  }
  return value;
}

function noDuplicates(values: readonly string[], where: string): void {
  const seen = new Set<string>();
  for (const value of values) {
    if (seen.has(value)) throw new MalformedContract(`${where}: ${JSON.stringify(value)} appears twice`);
    seen.add(value);
  }
}

/** A list drawn from one of the base contract's closed sets, without repeats. */
function closedList(
  value: unknown,
  allowed: readonly string[],
  where: string,
  what: string,
  empty: boolean,
): readonly string[] {
  if (!Array.isArray(value) || (!empty && value.length === 0)) {
    throw new MalformedContract(
      `${where}: expected a ${empty ? "" : "non-empty "}list of ${what}s, found ${shown(value)}`,
    );
  }
  value.forEach((item, index) => {
    if (typeof item !== "string" || !allowed.includes(item)) {
      throw new MalformedContract(
        `${where}[${index}]: ${shown(item)} is not a ${what} the base contract declares ${JSON.stringify(allowed)}. A domain selects from the base vocabulary and may not extend it.`,
      );
    }
  });
  noDuplicates(value, where);
  return Object.freeze([...value]);
}

/** A local name, or `<namespace>/<name>` naming another contract's declaration, deferred to compile. */
function reference(value: unknown, where: string, namespace: string, baseName: string, what: string): string {
  if (typeof value !== "string" || value.length === 0) {
    throw new MalformedContract(`${where}: ${shown(value)} is not a ${what} reference`);
  }
  if (!value.includes("/")) return tag(value, where);
  const [foreign, ...rest] = value.split("/");
  const local = rest.join("/");
  tag(foreign, `${where}: namespace`);
  tag(local, `${where}: ${what}`);
  if (foreign === namespace) {
    throw new MalformedContract(
      `${where}: ${JSON.stringify(value)} names this contract's own namespace; a local ${what} is spelled by its local name ${JSON.stringify(local)} and nothing else`,
    );
  }
  if (foreign === baseName) {
    throw new MalformedContract(
      `${where}: ${JSON.stringify(value)} names the base contract, which declares no claim vocabulary; a ${what} is a domain's`,
    );
  }
  return value;
}

function requireBaseKind(kind: string, base: BaseContract, where: string): void {
  if (!Object.hasOwn(base.kinds, kind)) {
    throw new MalformedContract(
      `${where}: names ${JSON.stringify(kind)} records, a kind the base contract does not declare`,
    );
  }
}

/** One sort's `binding`: a mapping naming its arm by `kind` and carrying exactly that arm's fields. */
function parseBinding(value: unknown, where: string, base: BaseContract): SortBinding {
  const body = mapping(value, where);
  if (!("kind" in body)) throw new MalformedContract(`${where}: missing field "kind"; a binding names its arm`);
  const kind = body.kind;
  if (
    typeof kind !== "string" ||
    !base.claimGrammar.bindingKinds.includes(kind) ||
    !Object.hasOwn(BINDING_ARMS, kind)
  ) {
    throw new MalformedContract(
      `${where}: binding kind ${shown(kind)} is not one of the base contract's binding_kinds ${JSON.stringify(base.claimGrammar.bindingKinds)}`,
    );
  }
  const names = BINDING_ARMS[kind];
  // A field of another arm is an unknown field here: a binding carrying two
  // arms' fields is refused, never read as one of them.
  exactFields(body, ["kind", ...names], [], where);
  const text: Record<string, string> = Object.create(null);
  for (const name of names) text[name] = canonicalText(body[name], `${where}.${name}`);
  if (kind === "selection") requireBaseKind("classification-rule", base, `${where}.rule`);
  if (kind === "run-output") requireBaseKind("run", base, `${where}.run`);
  let binding: SortBinding;
  switch (kind) {
    case "release":
      binding = { kind, namespace: text.namespace, release: text.release };
      break;
    case "dataset":
      binding = { kind, dataset: recordId(text.dataset, "dataset", `${where}.dataset`) };
      break;
    case "scheme":
      binding = { kind, scheme: text.scheme, version: text.version };
      break;
    case "selection":
      binding = {
        kind,
        dataset: recordId(text.dataset, "dataset", `${where}.dataset`),
        rule: recordId(text.rule, "classification-rule", `${where}.rule`),
        selected: recordId(text.selected, "dataset", `${where}.selected`),
        annotator: text.annotator,
      };
      break;
    case "run-output":
      binding = {
        kind,
        run: recordId(text.run, "run", `${where}.run`),
        dataset: recordId(text.dataset, "dataset", `${where}.dataset`),
      };
      break;
    default: {
      const worldKind = text.world_kind;
      const declared = NAME.test(worldKind) && Object.hasOwn(base.kinds, worldKind) ? base.kinds[worldKind] : undefined;
      if (declared === undefined || declared.role !== "world") {
        throw new MalformedContract(
          `${where}: world_kind ${JSON.stringify(worldKind)} is not a world kind the base contract declares`,
        );
      }
      binding = { kind: "world-kind", worldKind };
    }
  }
  return Object.freeze(binding);
}

function parseIdentifierClass(value: unknown, where: string): IdentifierClass {
  const body = mapping(value, where);
  exactFields(body, ["prefix", "pattern"], [], where);
  const { prefix, pattern } = body;
  if (typeof prefix !== "string" || typeof pattern !== "string") {
    throw new MalformedContract(
      `${where}: prefix and pattern are strings, found ${shown(prefix)} and ${shown(pattern)}`,
    );
  }
  try {
    const identifierClass = new IdentifierClass(prefix, pattern);
    Object.freeze(identifierClass);
    return identifierClass;
  } catch (error) {
    if (error instanceof MalformedContract) throw new MalformedContract(`${where}: ${error.message}`);
    throw error;
  }
}

function parseSort(name: string, value: unknown, where: string, base: BaseContract): SortDecl {
  const body = mapping(value, where);
  exactFields(body, ["binding"], ["identifier_class", "categories", "retired"], where);
  const binding = parseBinding(body.binding, `${where}.binding`, base);
  let identifierClass: IdentifierClass | null = null;
  if (binding.kind === "world-kind") {
    if ("identifier_class" in body) {
      const prefix = binding.worldKind === "dataset" ? "dataset:sha256:" : `${binding.worldKind}:`;
      throw new MalformedContract(
        `${where}: identifier_class is refused on a world-kind sort; its class is the kernel's record-id grammar, \`${prefix}\` followed by 64 lowercase hex`,
      );
    }
  } else {
    if (!("identifier_class" in body)) {
      throw new MalformedContract(
        `${where}: identifier_class is required on a ${JSON.stringify(binding.kind)} binding; it is what a term is checked against at claim construction`,
      );
    }
    identifierClass = parseIdentifierClass(body.identifier_class, `${where}.identifier_class`);
  }
  const categories = closedList(
    "categories" in body ? body.categories : [],
    base.claimGrammar.roleCategories,
    `${where}.categories`,
    "role category",
    true,
  );
  return Object.freeze({ name, binding, identifierClass, categories, retired: retired(body, where) });
}

function parseRole(name: string, value: unknown, where: string, base: BaseContract): RoleDecl {
  const body = mapping(value, where);
  exactFields(body, ["arity"], ROLE_OPTIONAL, where);
  const arity = body.arity;
  if (arity !== "one" && arity !== "many") {
    throw new MalformedContract(`${where}: arity is \`one\` or \`many\`, found ${shown(arity)}`);
  }
  let min = 1;
  let max: number | null = 1;
  if (arity === "one") {
    for (const field of ["min", "max", "coefficients"]) {
      if (field in body) {
        throw new MalformedContract(
          `${where}: \`${field}\` is declared on a \`one\` role; min, max and coefficients apply to a \`many\` role only`,
        );
      }
    }
  } else {
    min = count("min" in body ? body.min : 1, `${where}.min`, 0);
    max = "max" in body ? count(body.max, `${where}.max`, Math.max(min, 1)) : null;
  }
  return Object.freeze({
    name,
    arity,
    min,
    max,
    coefficients: bool("coefficients" in body ? body.coefficients : false, `${where}.coefficients`),
    constraint: closedList(
      "constraint" in body ? body.constraint : [],
      base.claimGrammar.roleCategories,
      `${where}.constraint`,
      "role category",
      true,
    ),
  });
}

function parseEdge(
  value: unknown,
  where: string,
  roles: DeclarationTable<RoleDecl>,
  layers: readonly string[],
): { readonly cause: string; readonly effect: string } {
  const body = mapping(value, where);
  exactFields(body, ["cause", "effect"], [], where);
  if (!layers.includes("causal")) {
    throw new MalformedContract(`${where}: the template admits no causal layer, so it forms no edge`);
  }
  const { cause, effect } = body;
  for (const [position, role] of [
    ["cause", cause],
    ["effect", effect],
  ] as const) {
    if (typeof role !== "string" || !Object.hasOwn(roles, role)) {
      throw new MalformedContract(`${where}: ${position} ${shown(role)} is not a role this template declares`);
    }
  }
  if (cause === effect) {
    throw new MalformedContract(`${where}: cause and effect must be distinct roles, both are ${JSON.stringify(cause)}`);
  }
  return Object.freeze({ cause: cause as string, effect: effect as string });
}

function parseTemplate(name: string, value: unknown, where: string, base: BaseContract): TemplateDecl {
  const body = mapping(value, where);
  exactFields(
    body,
    ["roles", "sign_apt", "layers", "forms"],
    ["event_anchor", "edge", "definition", "external", "description", "retired"],
    where,
  );
  const grammar = base.claimGrammar;

  const roleEntries: [string, RoleDecl][] = [];
  for (const [roleName, roleBody] of Object.entries(mapping(body.roles, `${where}.roles`))) {
    const roleWhere = `${where}.roles.${roleName}`;
    tag(roleName, roleWhere);
    if (Object.hasOwn(grammar.reservedRoles, roleName)) {
      throw new MalformedContract(
        `${roleWhere}: ${JSON.stringify(roleName)} is a role the base contract reserves on every operator; no template may declare it`,
      );
    }
    roleEntries.push([roleName, parseRole(roleName, roleBody, roleWhere, base)]);
  }
  if (roleEntries.length === 0) throw new MalformedContract(`${where}: a template requires at least one role`);
  const roles = frozenTable(roleEntries);

  const signApt = bool(body.sign_apt, `${where}.sign_apt`);
  const layers = closedList(body.layers, grammar.layers, `${where}.layers`, "layer", false);
  const forms = closedList(body.forms, grammar.forms, `${where}.forms`, "form", false);
  if (forms.includes(NULL_FORM) && !signApt) {
    throw new MalformedContract(
      `${where}: forms includes "${NULL_FORM}" on a sign-inapt template. A null claim asserts an effect absent, which only a signed relation has.`,
    );
  }

  const edge = "edge" in body ? parseEdge(body.edge, `${where}.edge`, roles, layers) : null;

  let definition: string | null = null;
  if ("definition" in body) {
    // biome-ignore lint/suspicious/noControlCharactersInRegex: Python str.isspace includes these four separators.
    if (typeof body.definition !== "string" || /^[\p{White_Space}\u001c-\u001f]*$/u.test(body.definition)) {
      throw new MalformedContract(`${where}: definition is prose, found ${shown(body.definition)}`);
    }
    definition = body.definition;
  }

  let external: TemplateDecl["external"] = null;
  if ("external" in body) {
    const externalWhere = `${where}.external`;
    const reference = mapping(body.external, externalWhere);
    exactFields(reference, ["reference", "mapping"], [], externalWhere);
    const mappingType = reference.mapping;
    if (typeof mappingType !== "string" || !grammar.mappingTypes.includes(mappingType)) {
      throw new MalformedContract(
        `${externalWhere}: mapping ${shown(mappingType)} is not one of the base contract's mapping_types ${JSON.stringify(grammar.mappingTypes)}`,
      );
    }
    external = Object.freeze({
      reference: canonicalText(reference.reference, `${externalWhere}.reference`),
      mapping: mappingType,
    });
  }

  let eventAnchor: EventAnchorDecl | undefined;
  if ("event_anchor" in body) {
    const anchorWhere = `${where}.event_anchor`;
    const anchor = mapping(body.event_anchor, anchorWhere);
    if (Object.keys(anchor).length === 1 && anchor.independent === true) {
      eventAnchor = Object.freeze({ independent: true });
    } else if (Object.keys(anchor).length === 1 && typeof anchor.role === "string") {
      const role = roles[anchor.role];
      if (!role || !role.constraint.includes("class") || role.coefficients)
        throw new MalformedContract(`${anchorWhere}: role requires class constraint and no coefficients`);
      eventAnchor = Object.freeze({ role: anchor.role });
    } else throw new MalformedContract(`${anchorWhere}: expected role or independent: true`);
  }
  return Object.freeze({
    name,
    retired: retired(body, where),
    roles,
    signApt,
    layers,
    forms,
    edge,
    definition,
    external,
    ...(eventAnchor ? { eventAnchor } : {}),
  });
}

function parseRoleSorts(
  value: unknown,
  where: string,
  resolve: (value: unknown, where: string) => string,
): Readonly<Record<string, readonly string[]>> {
  const entries: [string, readonly string[]][] = [];
  for (const [role, sorts] of Object.entries(mapping(value, where))) {
    const roleWhere = `${where}.${role}`;
    tag(role, roleWhere);
    if (!Array.isArray(sorts) || sorts.length === 0) {
      throw new MalformedContract(`${roleWhere}: expected a non-empty list of sorts, found ${shown(sorts)}`);
    }
    const listed = sorts.map((sort, index) => resolve(sort, `${roleWhere}[${index}]`));
    noDuplicates(listed, roleWhere);
    entries.push([role, Object.freeze(listed)]);
  }
  return frozenTable(entries);
}

const MAX_COEFFICIENT_DIGITS = 4096;
const MAX_COEFFICIENT_EXPONENT = 4096;

function decimal(value: unknown, where: string): ExactRational {
  if (typeof value !== "string" || !/^[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]+)?$/.test(value)) {
    throw new MalformedContract(`${where}: expected a decimal string, found ${shown(value)}`);
  }
  const [mantissa, exponent = "0"] = value.toLowerCase().split("e");
  if (mantissa.replace(/^[+-]/, "").replace(".", "").length > MAX_COEFFICIENT_DIGITS) {
    throw new MalformedContract(`${where}: coefficient mantissa exceeds ${MAX_COEFFICIENT_DIGITS} decimal digits`);
  }
  const exponentDigits = exponent.replace(/^[+-]/, "").replace(/^0+/, "") || "0";
  const limit = String(MAX_COEFFICIENT_EXPONENT);
  if (exponentDigits.length > limit.length || (exponentDigits.length === limit.length && exponentDigits > limit)) {
    throw new MalformedContract(`${where}: coefficient exponent magnitude exceeds ${MAX_COEFFICIENT_EXPONENT}`);
  }
  const [whole, fractional = ""] = mantissa.split(".");
  try {
    const signedExponent = BigInt(exponentDigits) * (exponent.startsWith("-") ? -1n : 1n);
    const power = signedExponent - BigInt(fractional.length);
    let numerator = BigInt(`${whole}${fractional}`);
    let denominator = 1n;
    if (power >= 0n) numerator *= 10n ** power;
    else denominator = 10n ** -power;
    let a = numerator < 0n ? -numerator : numerator;
    let b = denominator;
    while (b !== 0n) [a, b] = [b, a % b];
    return Object.freeze({ numerator: numerator / a, denominator: denominator / a, text: value });
  } catch (error) {
    if (error instanceof RangeError || error instanceof SyntaxError) {
      throw new MalformedContract(`${where}: coefficient cannot be represented exactly`);
    }
    throw error;
  }
}

function measurementFields(
  value: unknown,
  required: string[],
  optional: string[],
  where: string,
): Record<string, unknown> {
  const body = mapping(value, where);
  exactFields(body, required, [...optional, "definition", "description"], where);
  if ("definition" in body) canonicalText(body.definition, `${where}.definition`);
  return body;
}

const FUNCTIONAL_VOCABULARIES: Readonly<Record<string, readonly string[]>> = {
  form: SUPPORTED_ESTIMAND_FORMS,
  arity: SUPPORTED_ESTIMAND_ARITIES,
  response_transformation: SUPPORTED_ESTIMAND_RESPONSE_TRANSFORMATIONS,
  reversal: SUPPORTED_ESTIMAND_REVERSALS,
  response_reversal: SUPPORTED_ESTIMAND_RESPONSE_REVERSALS,
  exchange: SUPPORTED_ESTIMAND_EXCHANGES,
  ties: SUPPORTED_ESTIMAND_TIES,
  output: SUPPORTED_ESTIMAND_OUTPUTS,
  domain: SUPPORTED_ESTIMAND_DOMAINS,
  null: SUPPORTED_ESTIMAND_NULLS,
  increment: SUPPORTED_ESTIMAND_INCREMENTS,
  uncertainty: SUPPORTED_ESTIMAND_UNCERTAINTY_PROPAGATION,
};
const FUNCTIONAL_ARITIES: Readonly<Record<string, readonly string[]>> = {
  contrast: ["two", "k"],
  quantity: ["one"],
  "law-parameters": ["not-applicable"],
  "event-locked": ["two", "k"],
  association: ["two", "n"],
  enrichment: ["not-applicable"],
};
const FUNCTIONAL_APPLICABLE: Readonly<Record<string, readonly string[]>> = {
  reversal: ["contrast", "event-locked"],
  exchange: ["association"],
  ties: ["contrast", "event-locked", "association"],
  increment: ["contrast"],
};
function functionalTag(value: unknown, choices: readonly string[], where: string): string {
  if (typeof value !== "string" || !choices.includes(value))
    throw new MalformedContract(`${where}: invalid property ${shown(value)}`);
  return value;
}
function parseFunctional(value: unknown, where: string): FunctionalDecl {
  const body = measurementFields(
    value,
    [...Object.keys(FUNCTIONAL_VOCABULARIES), "parameters"],
    ["external", "response_axis"],
    where,
  );
  if ("description" in body) canonicalText(body.description, where);
  if ("external" in body) {
    const external = mapping(body.external, where);
    exactFields(external, ["reference", "mapping"], [], where);
    canonicalText(external.reference, where);
    functionalTag(external.mapping, ["exact", "narrower", "broader", "contextual"], where);
  }
  const values: Record<string, string> = Object.create(null);
  for (const [key, choices] of Object.entries(FUNCTIONAL_VOCABULARIES))
    values[key] = functionalTag(body[key], choices, `${where}.${key}`);
  if (!FUNCTIONAL_ARITIES[values.form].includes(values.arity))
    throw new MalformedContract(`${where}: arity does not match form`);
  for (const [key, forms] of Object.entries(FUNCTIONAL_APPLICABLE)) {
    if (!forms.includes(values.form) && values[key] !== "not-applicable")
      throw new MalformedContract(`${where}: ${key} is not applicable`);
    if (
      ["reversal", "exchange", "increment"].includes(key) &&
      forms.includes(values.form) &&
      values[key] === "not-applicable"
    )
      throw new MalformedContract(`${where}: ${key} is required`);
  }
  const certificate = values.response_transformation;
  if (
    ["invariant-strictly-increasing", "equivariant-affine"].includes(certificate) ===
    (values.response_reversal === "not-applicable")
  )
    throw new MalformedContract(`${where}: response reversal does not match certificate`);
  const declared = values.output === "declared";
  if (declared !== (certificate === "by-parameters"))
    throw new MalformedContract(`${where}: declared output needs by-parameters`);
  let parameters: DeclarationTable<ParameterDecl> | "not-applicable" = "not-applicable";
  if (declared) {
    const raw = mapping(body.parameters, where);
    if (Object.keys(raw).length === 0) throw new MalformedContract(`${where}: parameters must be nonempty`);
    parameters = frozenTable(
      Object.entries(raw).map(([name, value]) => {
        canonicalText(name, where);
        const parameter = mapping(value, where);
        exactFields(parameter, ["typing", "domain"], [], where);
        return [
          name,
          Object.freeze({
            typing: functionalTag(parameter.typing, SUPPORTED_ESTIMAND_PARAMETER_TYPINGS, where),
            domain: functionalTag(
              parameter.domain,
              SUPPORTED_ESTIMAND_DOMAINS.filter((d) => d !== "not-applicable"),
              where,
            ),
          }),
        ] as const;
      }),
    );
  } else if (body.parameters !== "not-applicable")
    throw new MalformedContract(`${where}: parameters are not applicable`);
  if (declared !== (values.domain === "not-applicable"))
    throw new MalformedContract(`${where}: output domain does not match typing`);
  if (values.form === "law-parameters" && (!declared || values.null !== "none"))
    throw new MalformedContract(`${where}: law needs declared parameters and null none`);
  if (values.form === "enrichment" && certificate !== "fixed")
    throw new MalformedContract(`${where}: enrichment needs fixed response`);
  const fixedNull: Readonly<Record<string, string>> = { negate: "zero", complement: "half", reciprocal: "one" };
  for (const action of [values.reversal, values.response_reversal]) {
    if (action === "reciprocal" && values.domain !== "positive")
      throw new MalformedContract(`${where}: reciprocal requires positive domain`);
    if (values.null !== "none" && Object.hasOwn(fixedNull, action) && values.null !== fixedNull[action])
      throw new MalformedContract(`${where}: null is not a fixed point`);
  }
  let responseAxis: string | undefined;
  if (Object.hasOwn(body, "response_axis")) {
    responseAxis = functionalTag(body.response_axis, ["index", "elapsed", "regular-elapsed"], `${where}.response_axis`);
    if (!["contrast", "quantity", "law-parameters", "event-locked"].includes(values.form)) {
      throw new MalformedContract(`${where}: response_axis requires a measured response`);
    }
  }
  return Object.freeze({
    ...(responseAxis === undefined ? {} : { response_axis: responseAxis }),
    form: values.form,
    arity: values.arity,
    response_transformation: values.response_transformation,
    reversal: values.reversal,
    response_reversal: values.response_reversal,
    exchange: values.exchange,
    ties: values.ties,
    output: values.output,
    domain: values.domain,
    null: values.null,
    increment: values.increment,
    uncertainty: values.uncertainty,
    parameters,
  });
}

function parseQuantityKind(name: string, value: unknown, where: string): QuantityKindDecl {
  const body = measurementFields(value, ["dimension"], [], where);
  const dimension = body.dimension;
  if (dimension === "dimensionless" || dimension === "counted" || dimension === "construct") {
    return Object.freeze({ name, dimension });
  }
  const exponents = mapping(dimension, `${where}.dimension`);
  const entries: [string, number][] = [];
  for (const [key, exponent] of Object.entries(exponents)) {
    if (
      !["L", "M", "T", "I", "Θ", "N", "J"].includes(key) ||
      typeof exponent !== "number" ||
      !Number.isSafeInteger(exponent)
    ) {
      throw new MalformedContract(`${where}: dimension needs SI base dimensions with integer exponents`);
    }
    entries.push([key, exponent]);
  }
  return Object.freeze({ name, dimension: frozenTable(entries) });
}

function parseUnit(
  name: string,
  value: unknown,
  where: string,
  ref: (value: unknown, where: string) => string,
): UnitDecl {
  const body = measurementFields(value, ["symbol", "quantity_kind"], ["external", "calendar"], where);
  let external: Readonly<Record<string, string>> | null = null;
  if ("external" in body) {
    const entries = mapping(body.external, `${where}.external`);
    exactFields(entries, [], ["ucum", "qudt"], `${where}.external`);
    external = frozenTable(
      Object.entries(entries).map(([key, value]) => [key, canonicalText(value, `${where}.external.${key}`)]),
    );
  }
  return Object.freeze({
    name,
    symbol: canonicalText(body.symbol, `${where}.symbol`),
    quantityKind: ref(body.quantity_kind, `${where}.quantity_kind`),
    external,
    calendar: "calendar" in body ? bool(body.calendar, `${where}.calendar`) : false,
  });
}

function parseConstant(
  name: string,
  value: unknown,
  where: string,
  ref: (value: unknown, where: string) => string,
): ConstantDecl {
  const body = measurementFields(value, ["value", "unit", "exact"], [], where);
  const coefficient = decimal(body.value, `${where}.value`);
  if (coefficient.numerator === 0n) throw new MalformedContract(`${where}: a constant value must be nonzero`);
  return Object.freeze({
    name,
    value: coefficient,
    unit: ref(body.unit, `${where}.unit`),
    exact: bool(body.exact, `${where}.exact`),
  });
}

function parseConversion(
  name: string,
  value: unknown,
  where: string,
  base: BaseContract,
  ref: (value: unknown, where: string) => string,
): ConversionDecl {
  const raw = mapping(value, where);
  const kind = raw.kind;
  if (typeof kind !== "string" || !base.measurementGrammar.conversionKinds.includes(kind)) {
    throw new MalformedContract(`${where}: unknown conversion kind ${shown(kind)}`);
  }
  const body = measurementFields(
    value,
    ["from", "to", "kind", "factor", "exact", ...(kind === "affine" ? ["offset"] : [])],
    ["error", "constant"],
    where,
  );
  const factor = decimal(body.factor, `${where}.factor`);
  const offset = "offset" in body ? decimal(body.offset, `${where}.offset`) : null;
  const error = "error" in body ? decimal(body.error, `${where}.error`) : null;
  if (factor.numerator <= 0n) throw new MalformedContract(`${where}: conversion factor must be positive`);
  if (error !== null && error.numerator < 0n)
    throw new MalformedContract(`${where}: conversion error must be nonnegative`);
  return Object.freeze({
    name,
    fromUnit: ref(body.from, `${where}.from`),
    toUnit: ref(body.to, `${where}.to`),
    kind,
    factor,
    offset,
    exact: bool(body.exact, `${where}.exact`),
    error,
    constant: "constant" in body ? ref(body.constant, `${where}.constant`) : null,
  });
}

function parseTransformation(name: string, value: unknown, where: string, base: BaseContract): TransformationDecl {
  const raw = mapping(value, where);
  const kind = raw.kind;
  const grammar = base.measurementGrammar;
  if (typeof kind !== "string" || !grammar.transformationKinds.includes(kind)) {
    throw new MalformedContract(`${where}: unknown transformation kind ${shown(kind)}`);
  }
  const shapes: Record<string, string[]> = {
    identity: [],
    affine: ["scale", "offset"],
    logarithm: ["base"],
    monotone: ["direction", "fixed"],
  };
  const body = measurementFields(value, ["kind", "domain", "invertible", ...shapes[kind]], ["fixed"], where);
  const scale = "scale" in body ? decimal(body.scale, `${where}.scale`) : null;
  const offset = "offset" in body ? decimal(body.offset, `${where}.offset`) : null;
  const logarithmBase = "base" in body ? decimal(body.base, `${where}.base`) : null;
  if (scale !== null && scale.numerator === 0n) throw new MalformedContract(`${where}: affine scale must be nonzero`);
  if (
    logarithmBase !== null &&
    (logarithmBase.numerator <= 0n || logarithmBase.numerator === logarithmBase.denominator)
  ) {
    throw new MalformedContract(`${where}: logarithm base must be positive and different from one`);
  }
  const fixed = bool("fixed" in body ? body.fixed : true, `${where}.fixed`);
  if (kind !== "monotone" && !fixed) throw new MalformedContract(`${where}: ${kind} is fixed by construction`);
  const direction = "direction" in body ? body.direction : null;
  if (kind === "monotone" && (typeof direction !== "string" || !grammar.monotoneDirections.includes(direction))) {
    throw new MalformedContract(`${where}: unknown monotone direction ${shown(direction)}`);
  }
  const domain = body.domain;
  if (typeof domain !== "string" || !grammar.transformationDomains.includes(domain)) {
    throw new MalformedContract(`${where}: unknown transformation domain ${shown(domain)}`);
  }
  return Object.freeze({
    name,
    kind,
    scale,
    offset,
    base: logarithmBase,
    direction: direction as string | null,
    fixed,
    domain,
    invertible: bool(body.invertible, `${where}.invertible`),
  });
}

function parseEstimandTarget(
  key: string,
  where: string,
  instantiations: DeclarationTable<InstantiationDecl>,
  bridges: DeclarationTable<BridgeDecl>,
): string {
  const separator = key.indexOf(":");
  const kind = separator < 0 ? "" : key.slice(0, separator);
  if (separator < 0 || !ESTIMAND_TARGET_KINDS.includes(kind)) {
    throw new MalformedContract(
      `${where}: ${JSON.stringify(key)} is not a typed target. An estimand declaration is keyed \`instantiation:<name>\` or \`bridge:<name>\`: the two tables are separate namespaces, and an untyped key cannot say which it names.`,
    );
  }
  const name = tag(key.slice(separator + 1), `${where}: ${kind} name`);
  const declared = kind === "instantiation" ? instantiations : bridges;
  if (!Object.hasOwn(declared, name)) {
    throw new MalformedContract(`${where}: ${JSON.stringify(name)} is not a ${kind} this contract declares`);
  }
  return key;
}

/**
 * The base contract is **authenticated**, not merely accepted.
 *
 * A parser that takes another parser's output and trusts it by shape has the
 * hole its own callers were closed against, one level in: the closed-set checks
 * below are worth exactly what the base contract handed to them is worth.
 *
 * References to another contract's declarations (`<namespace>/<name>`) are
 * checked for form here and resolved at compile, which is where the other
 * contract is.
 */
function referenceList(
  value: unknown,
  where: string,
  reference: (value: unknown, where: string) => string,
): readonly string[] {
  if (!Array.isArray(value)) throw new MalformedContract(`${where}: expected a list`);
  const values = value.map((item, index) => reference(item, `${where}[${index}]`));
  noDuplicates(values, where);
  return Object.freeze(values);
}
function parseRestriction(
  value: unknown,
  where: string,
  reference: (value: unknown, where: string) => string,
): RestrictionForm {
  const body = mapping(value, where);
  switch (body.form) {
    case "term":
      exactFields(body, ["form", "sort"], [], where);
      return Object.freeze({ form: "term", sort: reference(body.sort, where) });
    case "interval":
      exactFields(body, ["form", "quantity_kind"], [], where);
      return Object.freeze({ form: "interval", quantityKind: reference(body.quantity_kind, where) });
    case "rule":
      exactFields(body, ["form", "classes"], [], where);
      return Object.freeze({ form: "rule", classes: reference(body.classes, where) });
    case "time-interval":
      exactFields(body, ["form"], [], where);
      return Object.freeze({ form: "time-interval" });
    case "union": {
      exactFields(body, ["form", "of"], [], where);
      if (mapping(body.of, `${where}.of`).form === "union")
        throw new MalformedContract(`${where}: union of union is refused`);
      const of = parseRestriction(body.of, `${where}.of`, reference);
      if (of.form === "union") throw new MalformedContract(`${where}: union of union is refused`);
      return Object.freeze({ form: "union", of });
    }
    default:
      throw new MalformedContract(`${where}: unknown restriction form`);
  }
}

function parseDefiningSource(value: unknown, where: string): DefiningSource {
  if (typeof value !== "object" || value === null || Array.isArray(value))
    throw new MalformedContract(`${where}: expected mapping`);
  if (Object.keys(value).length !== 1 || !Object.hasOwn(value, "id"))
    throw new MalformedContract(`${where}: expected exactly id`);
  const id = (value as Record<string, unknown>).id;
  const match = typeof id === "string" ? /^[a-z][a-z0-9+.-]*:[a-z0-9._~:/-]+$/.exec(id) : null;
  if (match === null || match[0].length !== (id as string).length)
    throw new MalformedContract(`${where}.id: expected canonical source id`);
  return Object.freeze({ id: id as string });
}

export function parseDomainContract(
  text: string,
  source: string,
  base: BaseContract,
  predecessor?: DomainContract,
): DomainContract {
  if (!BaseContract.is(base)) {
    throw new UnparsedContract(
      "the base contract was not parsed from its document — use parseBaseContract(text, source). A domain's " +
        "layers are checked against the base contract and against nothing else afterwards.",
    );
  }
  const document = mapping(readDocument(text, source), source);
  for (const section of ["kinds", "relations"]) {
    if (section in document)
      throw new MalformedContract(`${source}: a domain contract declares no ${section}; refused`);
  }
  const v1Fields = V1_FIELDS.filter((section) => section in document);
  if (v1Fields.length > 0) {
    throw new MalformedContract(
      `${source}: unknown field(s) ${v1Fields.join(", ")}; the v1 grammar's operators and edges are replaced by templates, instantiations and bridges under base v2, so a v1 document cannot parse by accident — refused, never ignored`,
    );
  }
  exactFields(
    document,
    ["contract", "version", "lineage", "sorts", "dimensions"],
    [
      "defining_source",
      "templates",
      "instantiations",
      "bridges",
      "duration_conventions",
      "estimands",
      "facets",
      "functionals",
      "identification_classes",
      "designs",
      "selection_mechanisms",
      "procedure_kinds",
      "aggregation_rules",
      "assumption_kinds",
      "measurements",
      "aspects",
      "quantity_kinds",
      "units",
      "constants",
      "conversions",
      "transformations",
      "scope_relations",
    ],
    source,
  );

  if (predecessor !== undefined && !DomainContract.is(predecessor)) {
    throw new UnparsedContract(`${source}: predecessor must be a parsed DomainContract`);
  }
  let predecessorIdentity: string | null = null;
  if (document.lineage !== "genesis") {
    const lineage = mapping(document.lineage, `${source}.lineage`);
    exactFields(lineage, ["successor"], [], `${source}.lineage`);
    const identity = canonicalText(lineage.successor, `${source}.lineage.successor`);
    if (!/^[0-9a-f]{64}$/.test(identity)) throw new MalformedContract(`${source}.lineage: expected a content identity`);
    predecessorIdentity = identity;
  }
  const namespace = tag(document.contract, `${source}.contract`);
  if (namespace === "coordination") {
    throw new MalformedContract(`${source}: "coordination" is reserved for the coordination contract`);
  }
  if (namespace === base.name) {
    throw new MalformedContract(
      `${source}: ${JSON.stringify(namespace)} is the base contract's namespace. Operators are domain-issued without exception, and a base-issued operator would sit outside the closure walk every other operator goes through.`,
    );
  }
  const version = positiveInt(document.version, `${source}.version`);
  const grammar = base.claimGrammar;

  const sorts = frozenTable(
    Object.entries(declarations(document.sorts, `${source}.sorts`)).map(
      ([name, body]) => [name, parseSort(name, body, `${source}.sorts.${name}`, base)] as const,
    ),
  );

  const resolve = (value: unknown, where: string): string => {
    const resolved = reference(value, where, namespace, base.name, "sort");
    if (!resolved.includes("/") && !Object.hasOwn(sorts, resolved)) {
      throw new MalformedContract(`${where}: ${JSON.stringify(resolved)} is not a sort this contract declares`);
    }
    return resolved;
  };

  const dimensionEntries: [string, DimensionDecl][] = [];
  for (const [name, body] of Object.entries(declarations(document.dimensions, `${source}.dimensions`))) {
    const where = `${source}.dimensions.${name}`;
    const decl = mapping(body, where);
    exactFields(decl, ["placement", "applies_to"], ["restriction_sort", "retired", "restriction"], where);
    const placement = decl.placement;
    if (typeof placement !== "string" || !grammar.placements.includes(placement)) {
      throw new MalformedContract(
        `${where}: placement ${shown(placement)} is not one of the base contract's placements ${JSON.stringify(grammar.placements)}`,
      );
    }
    if (!Array.isArray(decl.applies_to)) {
      throw new MalformedContract(`${where}: applies_to must be a list of operators, found ${shown(decl.applies_to)}`);
    }
    const appliesTo = decl.applies_to.map((item, index) =>
      reference(item, `${where}.applies_to[${index}]`, namespace, base.name, "operator"),
    );
    noDuplicates(appliesTo, `${where}.applies_to`);
    let restriction: RestrictionForm | null = null;
    let timeInterval = false;
    if (placement === "applicability") {
      if (!("restriction" in decl))
        throw new MalformedContract(`${where}: applicability dimension requires restriction`);
      restriction = parseRestriction(decl.restriction, `${where}.restriction`, (value, at) =>
        reference(value, at, namespace, base.name, "restriction reference"),
      );
      const leaf = restriction.form === "union" ? restriction.of : restriction;
      timeInterval = leaf.form === "time-interval";
      if (leaf.form === "term" && leaf.sort !== decl.restriction_sort)
        throw new MalformedContract(`${where}: term restriction sort must match restriction_sort`);
    } else if ("restriction" in decl) throw new MalformedContract(`${where}: claim dimension refuses restriction`);
    if (timeInterval && "restriction_sort" in decl)
      throw new MalformedContract(`${where}: time-interval forbids restriction_sort`);
    if (!timeInterval && !("restriction_sort" in decl))
      throw new MalformedContract(`${where}: missing field restriction_sort`);
    dimensionEntries.push([
      name,
      Object.freeze({
        name,
        retired: retired(decl, where),
        ...(timeInterval ? {} : { restrictionSort: resolve(decl.restriction_sort, `${where}.restriction_sort`) }),
        restriction,
        placement,
        appliesTo: Object.freeze(appliesTo),
      }),
    ]);
  }
  const dimensions = frozenTable(dimensionEntries);

  const templates = frozenTable(
    Object.entries(declarations(document.templates, `${source}.templates`)).map(
      ([name, body]) => [name, parseTemplate(name, body, `${source}.templates.${name}`, base)] as const,
    ),
  );

  const instantiationEntries: [string, InstantiationDecl][] = [];
  for (const [name, body] of Object.entries(declarations(document.instantiations, `${source}.instantiations`))) {
    const where = `${source}.instantiations.${name}`;
    const decl = mapping(body, where);
    exactFields(decl, ["template", "roles"], ["description", "retired"], where);
    instantiationEntries.push([
      name,
      Object.freeze({
        name,
        retired: retired(decl, where),
        template: reference(decl.template, `${where}.template`, namespace, base.name, "template"),
        roles: parseRoleSorts(decl.roles, `${where}.roles`, resolve),
      }),
    ]);
  }
  const instantiations = frozenTable(instantiationEntries);

  const bridgeEntries: [string, BridgeDecl][] = [];
  for (const [name, body] of Object.entries(declarations(document.bridges, `${source}.bridges`))) {
    const where = `${source}.bridges.${name}`;
    const decl = mapping(body, where);
    exactFields(decl, ["template", "mapping", "roles"], ["layers", "description", "retired"], where);
    if (Object.hasOwn(templates, name)) {
      throw new MalformedContract(
        `${where}: ${JSON.stringify(name)} is also a template of this contract. Templates and bridges are both operators, identified only as \`${namespace}/${name}\`, so the two would collide on one operator identifier.`,
      );
    }
    const mappingType = decl.mapping;
    if (typeof mappingType !== "string" || !grammar.mappingTypes.includes(mappingType)) {
      throw new MalformedContract(
        `${where}: mapping ${shown(mappingType)} is not one of the base contract's mapping_types ${JSON.stringify(grammar.mappingTypes)}`,
      );
    }
    if (BRIDGE_REFUSED_MAPPINGS.includes(mappingType)) {
      throw new MalformedContract(
        `${where}: mapping ${JSON.stringify(mappingType)} is refused on a bridge: an exact bridge is its template, and a broader one commits to less than the evidence form it bridges to. A bridge is narrower or contextual.`,
      );
    }
    bridgeEntries.push([
      name,
      Object.freeze({
        name,
        retired: retired(decl, where),
        template: reference(decl.template, `${where}.template`, namespace, base.name, "template"),
        mapping: mappingType,
        roles: parseRoleSorts(decl.roles, `${where}.roles`, resolve),
        layers: "layers" in decl ? closedList(decl.layers, grammar.layers, `${where}.layers`, "layer", false) : null,
      }),
    ]);
  }
  const bridges = frozenTable(bridgeEntries);

  const facets = parseFacetDeclarations("facets" in document ? document.facets : {}, `${source}.facets`, namespace);

  const estimandEntries: [string, EstimandDecl][] = [];
  const estimandTable = "estimands" in document ? mapping(document.estimands, `${source}.estimands`) : {};
  for (const [key, body] of Object.entries(estimandTable)) {
    const where = `${source}.estimands.${key}`;
    const target = parseEstimandTarget(key, where, instantiations, bridges);
    const decl = mapping(body, where);
    exactFields(decl, ["forms", "conditioning_sorts"], ["description"], where);
    estimandEntries.push([
      target,
      Object.freeze({
        target,
        forms: Object.freeze(
          closedList(decl.forms, base.estimandGrammar.forms, `${where}.forms`, "estimand form", false),
        ),
        conditioningSorts: Object.freeze(
          referenceList(decl.conditioning_sorts, `${where}.conditioning_sorts`, resolve),
        ),
      }),
    ]);
  }
  const estimands = frozenTable(estimandEntries);

  const conventionEntries: [string, DurationConventionDecl][] = [];
  for (const [name, body] of Object.entries(
    declarations(document.duration_conventions, `${source}.duration_conventions`),
  )) {
    const where = `${source}.duration_conventions.${name}`;
    const declaration = measurementFields(body, ["conversion"], [], where);
    conventionEntries.push([
      name,
      Object.freeze({
        name,
        conversion: reference(
          declaration.conversion,
          `${where}.conversion`,
          namespace,
          base.name,
          "duration convention conversion",
        ),
      }),
    ]);
  }
  const durationConventions = frozenTable(conventionEntries);

  const measurementRef = (value: unknown, where: string) =>
    reference(value, where, namespace, base.name, "measurement declaration");
  const quantityKinds = frozenTable(
    Object.entries(declarations(document.quantity_kinds, `${source}.quantity_kinds`)).map(([name, body]) => [
      name,
      parseQuantityKind(name, body, `${source}.quantity_kinds.${name}`),
    ]),
  );
  const units = frozenTable(
    Object.entries(declarations(document.units, `${source}.units`)).map(([name, body]) => [
      name,
      parseUnit(name, body, `${source}.units.${name}`, measurementRef),
    ]),
  );
  const constants = frozenTable(
    Object.entries(declarations(document.constants, `${source}.constants`)).map(([name, body]) => [
      name,
      parseConstant(name, body, `${source}.constants.${name}`, measurementRef),
    ]),
  );
  const conversions = frozenTable(
    Object.entries(declarations(document.conversions, `${source}.conversions`)).map(([name, body]) => [
      name,
      parseConversion(name, body, `${source}.conversions.${name}`, base, measurementRef),
    ]),
  );
  const transformations = frozenTable(
    Object.entries(declarations(document.transformations, `${source}.transformations`)).map(([name, body]) => [
      name,
      parseTransformation(name, body, `${source}.transformations.${name}`, base),
    ]),
  );

  const functionals = frozenTable(
    Object.entries(declarations(document.functionals, `${source}.functionals`)).map(([name, value]) => [
      name,
      parseFunctional(value, `${source}.functionals.${name}`),
    ]),
  );
  const identificationClasses = frozenTable(
    Object.entries(declarations(document.identification_classes, `${source}.identification_classes`)).map(
      ([name, value]) => {
        const where = `${source}.identification_classes.${name}`;
        const body = measurementFields(value, ["licenses_layers"], [], where);
        return [
          name,
          Object.freeze({
            name,
            licensesLayers: closedList(body.licenses_layers, base.claimGrammar.layers, where, "layer", false),
          }),
        ] as const;
      },
    ),
  );
  const designs = frozenTable(
    Object.entries(declarations(document.designs, `${source}.designs`)).map(([name, value]) => {
      measurementFields(value, [], [], `${source}.designs.${name}`);
      return [name, Object.freeze({ name })] as const;
    }),
  );
  const selectionMechanisms = frozenTable(
    Object.entries(declarations(document.selection_mechanisms, `${source}.selection_mechanisms`)).map(
      ([name, value]) => {
        measurementFields(value, [], [], `${source}.selection_mechanisms.${name}`);
        return [name, Object.freeze({ name })] as const;
      },
    ),
  );
  const procedureKinds = frozenTable(
    Object.entries(declarations(document.procedure_kinds, `${source}.procedure_kinds`)).map(([name, value]) => {
      const where = `${source}.procedure_kinds.${name}`;
      const body = measurementFields(value, ["fills_within_model"], [], where);
      return [name, Object.freeze({ name, fillsWithinModel: bool(body.fills_within_model, where) })] as const;
    }),
  );
  const aggregationRules = frozenTable(
    Object.entries(declarations(document.aggregation_rules, `${source}.aggregation_rules`)).map(([name, value]) => {
      measurementFields(value, [], [], `${source}.aggregation_rules.${name}`);
      return [name, Object.freeze({ name })] as const;
    }),
  );
  const assumptionKinds = frozenTable(
    Object.entries(declarations(document.assumption_kinds, `${source}.assumption_kinds`)).map(([name, value]) => {
      const where = `${source}.assumption_kinds.${name}`;
      const body = measurementFields(value, ["collapses", "particulars"], [], where);
      const particulars = referenceList(body.particulars, `${where}.particulars`, (item, at) => {
        if (typeof item !== "string" || !/^[a-z][a-z0-9_]*$/.test(item))
          throw new MalformedContract(`${at}: expected a field name`);
        return item;
      });
      if (particulars.length === 0) throw new MalformedContract(`${where}: particulars must be non-empty`);
      return [name, Object.freeze({ name, collapses: canonicalText(body.collapses, where), particulars })] as const;
    }),
  );
  const measurements = frozenTable(
    Object.entries(
      document.measurements === undefined ? {} : mapping(document.measurements, `${source}.measurements`),
    ).map(
      ([key, value]) =>
        [
          key,
          Object.freeze({
            sort: measurementRef(key, `${source}.measurements key`),
            quantityKinds: referenceList(value, `${source}.measurements.${key}`, measurementRef),
          }),
        ] as const,
    ),
  );
  const aspects = frozenTable(
    Object.entries(document.aspects === undefined ? {} : mapping(document.aspects, `${source}.aspects`)).map(
      ([key, value]) =>
        [
          key,
          Object.freeze({
            quantityKind: measurementRef(key, `${source}.aspects key`),
            aspectSorts: referenceList(value, `${source}.aspects.${key}`, measurementRef),
          }),
        ] as const,
    ),
  );

  const definingSource = Object.hasOwn(document, "defining_source")
    ? parseDefiningSource(document.defining_source, `${source}: defining_source`)
    : null;
  const scopeRelations = frozenTable(
    parseScopeRelations(document.scope_relations, `${source}.scope_relations`, {
      relations: base.scopeGrammar.relations,
      dimensionReference: (value, where) => {
        const resolved = reference(value, where, namespace, base.name, "dimension");
        if (!resolved.includes("/") && !Object.hasOwn(dimensions, resolved)) {
          throw new MalformedContract(
            `${where}: ${JSON.stringify(resolved)} is not a dimension this contract declares`,
          );
        }
        return resolved;
      },
      sortReference: resolve,
    }),
  );
  const contract = new DomainContract(MINT, {
    namespace,
    version,
    contentIdentity: digest("science.contract.v1", identityDocument(document)),
    predecessor: predecessorIdentity,
    definingSource,
    sorts,
    dimensions,
    templates,
    instantiations,
    bridges,
    estimands,
    durationConventions,
    functionals,
    identificationClasses,
    designs,
    selectionMechanisms,
    procedureKinds,
    aggregationRules,
    assumptionKinds,
    measurements,
    aspects,
    quantityKinds,
    units,
    constants,
    conversions,
    transformations,
    scopeRelations,
    facets,
    base,
  });
  checkSuccession(contract, predecessor);
  return contract;
}

function checkSuccession(contract: DomainContract, predecessor?: DomainContract): void {
  if (contract.predecessor === null) {
    if (predecessor !== undefined) throw new SuccessionViolation(`${contract.namespace}: genesis with a predecessor`);
    return;
  }
  if (predecessor === undefined) throw new SuccessionViolation(`${contract.namespace}: succession needs a predecessor`);
  if (predecessor.contentIdentity !== contract.predecessor)
    throw new SuccessionViolation(`${contract.namespace}: wrong predecessor identity`);
  if (predecessor.namespace !== contract.namespace)
    throw new SuccessionViolation(`${contract.namespace}: predecessor namespace differs`);
  if (baseIdentities.get(predecessor.base) !== baseIdentities.get(contract.base)) {
    throw new SuccessionViolation(`${contract.namespace}: predecessor was typed against a different base contract`);
  }
  const current = claimVocabulary(contract);
  if (predecessor.definingSource !== null && contract.definingSource?.id !== predecessor.definingSource.id)
    throw new SuccessionViolation(`${contract.namespace}: defining_source.id: must retain predecessor source`);
  for (const [key, previous] of claimVocabulary(predecessor)) {
    const value = current.get(key);
    if (value === undefined) throw new SuccessionViolation(`${contract.namespace}: drops declaration ${key}`);
    if (!Buffer.from(encode(value)).equals(Buffer.from(encode(previous)))) {
      throw new SuccessionViolation(`${contract.namespace}: ${key} has a different canonical schema projection`);
    }
  }
  for (const table of ["sorts", "dimensions", "templates", "instantiations", "bridges", "scopeRelations"] as const) {
    for (const [name, previous] of Object.entries(predecessor[table])) {
      if (previous.retired && !contract[table][name].retired) {
        throw new SuccessionViolation(`${contract.namespace}: un-retires ${table}:${name}. Retirement is one-way.`);
      }
    }
  }
}
