# Records

Type: data model; document types 1. This document describes the records a beliefs
corpus holds: their fields, how each is identified, the invariants the write boundary
and the readers enforce, and what decoding rejects. The code accepts one identity
encoding, `science.identity.v1`. The shipped base contract is version 7, with
claim grammar 2, estimand grammar 4, and measurement, composite and scope grammar 1. The other
reference documents are [contracts.md](contracts.md), which covers the contracts
that declare kinds, facets and vocabulary, and [writes.md](writes.md), which covers
how a record reaches a corpus.

A confirmed stop of a governed run fulfills its existing intent with a
`run-attempt` act-report bearing the same event token and the `run-cancelled`
refusal reason. The registration and ledger act use the ordinary formats.
If an independent failure reached the writer before close, its ordinary report
stands. If only the failure was observed, the closing handle exposes the
invocation, phase, intent digest and process return code to the scheduler;
the ledger still has an unfulfilled intent.

## Corpus

A corpus is a directory of records with a `corpus.yaml` manifest. The manifest has
exactly three fields: `manifest_version` (the integer `2`), `corpus_id` (32 lowercase
hexadecimal characters) and `profile`. A fork adds a fourth, `forked_from`, with
exactly `corpus_id` (32 hex) and `corpus_state` (64 hex). `profile` has exactly
`science_contract`, which pins the base contract as `science:<64 hex>`, and
`domains`, which maps each domain namespace to `<namespace>:<64 hex>`. When the
pins disagree with the profile a writer holds, the write is refused before any
effect, and a read through a `ReadView` is refused when the pinned base is not the
one the runtime ships.

Each record is a `nodes` node. The fields this document uses are `id`, written
`<kind>:<local>`; `uid`; `kind`; `title`; `body`; `relations`; `deprecated_ids`;
and `facets`, a mapping from facet key to payload. Each entry in `deprecated_ids`
must be a valid `<kind>:<local>` identifier carrying its record's `kind`; a
deprecated id with another kind prefix or without a valid kind prefix is refused
at the write boundary (`ValidationRefused`, wrapped in `ImportRefused` on
import). A record must render to Markdown and parse back to an equal node, and
one that does not is refused.

## Record kinds

The Science base contract (`contracts/science/CONTRACT.yaml`) declares twenty-two
world kinds and three prose kinds. A world kind is either governed, meaning the
contract names an identity domain for it, or ungoverned (only
`instrument-certification`). A kind's required facet is present on every record of
that kind. A governed kind declaring no facet cannot mint a record through either
an ordinary door or publication staging (`KindNotMintedHere`). The four
measurement kinds each require their own covered facet.

| Kind | Required facet | Enters through |
|---|---|---|
| `proposition` | `proposition` (the claim) | `add`, `supersede`, `revise` |
| `source-assertion` | `source-assertion` | `add` |
| `assessment` | `assessment` | `add` |
| `analysis-spec` | `analysis-spec` | `add` |
| `run` | `run` (optional `run-closure`) | `add`, run routes |
| `verification` | `verification` | `add` |
| `dataset` | `dataset` (optional `empirical-observation`, `lineage-basis`) | `add`, `revise`, acquisition |
| `dataset-overlap` | `dataset-overlap` | `add`, display-only `revise` |
| `source` | `source` (optional `identifier-correction`) | `add`, `correct_identifier` |
| `holdings-observation` | `holdings-observation` | holdings acts only |
| `retraction` | `retraction` | `retract` only |
| `instrument-certification` | none | `add` |
| `coreference-attestation` | `coreference-attestation` | `attest_coreference` only |
| `act-report` | `act-report` | operations only (and import) |
| `composite` | `composite` | `add`, `supersede` |
| `exposure-event` | `exposure-event` | `add`, `revise` |
| `reservation-assignment` | `reservation-assignment` | `add` (a chain root), `supersede`, `revise` |
| `assumptions-register` | `assumptions-register` | `add` |
| `procedure` | `procedure` | `add` |
| `referent-mapping` | `referent-mapping` | `add` |
| `proxy-model` | `proxy-model` | `add` |
| `classification-rule` | `classification-rule` | `add` |

The base contract names a reader for each kernel facet, but that name is not
resolved or called: the code checks each facet where it is used. At the write
boundary, `add` checks that a record's kind and facets are in the compiled profile,
checks every schema-shaped facet (`empirical-observation` and domain facets)
against its fields, and decodes the `display`, `source-assertion`, `analysis-spec`,
`verification`, `dataset`, `dataset-overlap`, `source`, `composite`, `run-closure`, `exposure-event`,
`reservation-assignment`, `assumptions-register`, `procedure`, `referent-mapping`,
`proxy-model` and `classification-rule` facets. `retract` and
`attest_coreference` decode their own records, and import decodes act reports. A
proposition's claim, an assessment's facet, a `lineage-basis` and a run without a
closure are checked only when read.

The prose kinds, `interpretation`, `discussion` and `story`, carry only an optional
`display` facet. They have no identity domain and never enter a belief's inputs.
View and coordination kinds (`project`, `task` and others) come from the coordination
contract; see [contracts.md](contracts.md#coordination-contract).

### Coordination identity

A coordination record is one revision of an address
`coord:<root>[/<local>][@<revision>]`; every part is 32 lowercase hexadecimal digits.
A revision with uid `R` is stored as node `<kind>:<root>.R` or
`<kind>:<root>.<local>.R`, and its `supersedes` edges name the revisions it replaces
at the same address. The holding corpus's coordination pin decides which identity
fields a stored revision carries:

| Kind and holding pin | Address | Identity fields in the coordination facet |
|---|---|---|
| `project`, any pin | `coord:P` | `project: P` |
| `question`, `hypothesis`, `topic`, `theme` under v4 | `coord:V` | `view_id: V` |
| the same four kinds under v1–v3 | `coord:P/L` | `project: P`, `local: L` |
| every other kind, `inclusion` included | `coord:P/L` | `project: P`, `local: L` |

A revision carrying any other combination is malformed under its holder's pin, as is a
v4 shape copied into a corpus pinning v1–v3. The resolver diagnoses such a record
(`CoordinationHistoryMalformed`, naming the holder and the record) for every read
that needs the history it damages: the address its id and its `supersedes` edges
name, or, when neither names one, the inventory of its kind. It never skips one,
since skipping a malformed successor would make its predecessor look standing.
Revisions of different kinds at one address, and unequal copies of one uid, are
diagnosed the same way. Addresses share one namespace across kinds: a genesis refuses
an address the mounted history already holds (`CoordinationAddressOccupied`), and a
root address is held by anything stored under that root.

The resolver refuses two mounted paths claiming one corpus id before reducing
their history. A bound read (`capture_coordination`) applies this check to the
union of coordination mounts and present live carriers, including retired
mounts, and names the conflicting paths in `ResolutionRefused`. Each captured
tip's query must satisfy the pinned query versions and vocabulary of every
holder of that revision. Equal copies still contribute one tip. An out-of-pin
version, kind, or relation yields `TipRefused` with reason `query-malformed` for
that tip. Other tips remain evaluable.

An `inclusion` is a project's explicit placement of an owner-free view. Its local id
is derived, never drawn: the first 32 hexadecimal digits of
`v1.digest("science.inclusion-address.v1", [str(P), str(V)])` for the canonical
unpinned project and view addresses (`coordination.inclusion_address`). Its `target`
is `str(V)` and its `status` is `included` or `withdrawn`. A stored inclusion is read
from its bytes alone: its address must derive from its owner and target, and the
target is never looked up, so an inclusion stays readable and withdrawable after its
view is no longer mounted. Revisions at one pair address that name different targets
are a conflicting identity.

These invariants restate the coordination guarantees for v4. W11: a coordination
reference (`coord:…`) and a world address are told apart by form. W12: a reference to
a shared view binds `V` and an optional revision; a reference to a scoped record binds
`(P, L)` and an optional revision; neither follows a name, a session's selection or a
project rename. W18: coordination writes enter no world index and move no belief
input digest; a corpus state digest still changes.

## Relations

A relation is a `(source, predicate, target)` triple. The base contract declares
each predicate's signature:

| Predicate | From | To |
|---|---|---|
| `compares-dataset` | dataset-overlap | dataset |
| `assesses` | assessment | proposition |
| `observes`, `reads`, `transforms`, `produces` | run | dataset |
| `produced_by` | assessment | run |
| `executes` | run | analysis-spec |
| `targets` | analysis-spec | proposition |
| `verifies` | verification | assessment |
| `member_of` | source | dataset |
| `composes` | composite | proposition |
| `grounded-in` | retraction | retraction, verification, source |
| `supersedes` | proposition, composite, reservation-assignment | a record of the same kind |
| `retracts` | retraction | assessment, retraction, verification, procedure, referent-mapping, proxy-model, classification-rule, assumptions-register, dataset-overlap |
| `succeeded-by` | retraction | retraction |
| `anchored_in` | source-assertion | source |
| `exposes` | exposure-event | dataset, source |
| `concerns` | exposure-event, reservation-assignment | proposition |
| `attested-by` | exposure-event | act-report, run, holdings-observation |
| `considers` | reservation-assignment | exposure-event |
| `evidenced-by` | reservation-assignment | exposure-event |
| `flags` | reservation-assignment | assessment |
| `reports` | reservation-assignment | run |
| `applies` | reservation-assignment | reservation-assignment |

The write boundary enforces every declared relation signature in the table
above on every world and prose record (`RelationSignatureRefused`: each edge
must carry a declared predicate, be owned by its bearer, and match `sources`,
`targets` and `same_kind`; a prose record's edge with an undeclared predicate is
not checked further, and coordination records are outside the check), requires a
current assessment's edges to match the exact `assesses` and `produced_by` pair
its facet names (`SignatureRefused`, `assessment-edge-mismatch`), and
additionally enforces these resolving-target and family checks:

- a dataset comparison owns two `compares-dataset` edges matching the facet
  exactly. Each target must resolve directly to its pinned dataset declaration.
- an `assesses` target must resolve in the corpus and be a proposition;
- a `supersedes` edge to a record of another kind is refused;
- each `composes` target must be a proposition, with one edge per member;
- a `verifies` target must be an assessment (when the verification carries a
  report and an assessment);
- a `retracts` node target must be an assessment, retraction, verification, procedure,
  referent mapping, proxy model, classification rule, assumptions register or dataset comparison (only
  the `node` arm emits a `retracts` edge; `route` and `snapshot` arms carry their
  targets in the facet, and no arm emits `succeeded-by`);
- a source assertion carries one `anchored_in` edge from itself to its `source`,
  which must resolve to a `source`, and no other edges (see [Source
  assertions](#source-assertions));
- the edges of an exposure event or a reservation assignment must equal those its
  facet names, and each one's target must resolve to a record of the kind the table
  gives (see [Exposure events and reservation
  assignments](#exposure-events-and-reservation-assignments)).

`corpus_check` (and through it `audit_corpus` and `audit_world`) checks every
stored world or prose record against the compiled profile's relation signatures
and reports each fault as `relation-undeclared-predicate`,
`relation-unowned-edge`, `relation-source-kind` or `relation-target-kind`
(detail `<source> <predicate> <target>`), plus `assessment-edge-mismatch` when
an assessment's edges disagree with its facet; prose records allow undeclared
predicates, and coordination records are outside this check. Audit also reports
a `supersedes` edge across kinds that was written around the boundary.

## Identity

Identity values are encoded under `science.identity.v1`:

- The admissible values are strings, booleans, integers, decimals, lists and
  objects. `null`, binary floats, non-finite decimals and any other type are
  refused.
- A string is normalised to NFC. An unpaired surrogate is refused. Only `"`, `\`
  and the C0 controls are escaped: `\b \t \n \f \r` take their short forms and every
  other control takes `\u00xx`. Everything else, including non-ASCII characters
  and `/`, is literal UTF-8.
- Object keys are strings, sorted by code point. Two keys that become equal after
  NFC normalisation are refused, never merged.
- An integer has no decimal point. A decimal is written in plain notation, keeps at
  least one fractional digit and has trailing zeros removed. Zero is `0.0`.
- `digest(domain, value)` is the lowercase hexadecimal SHA-256 of the domain's UTF-8
  bytes, a newline, and the canonical bytes. The domain must match
  `science.<kind>.v<n>` with a positive version.

A governed record carries a `semantic-identity` facet whose `digest` field is taken
under the kind's domain (for example `science.proposition.v1`). It covers the kind, the
list of covered facets present on the record, and their payloads. It never covers
`id`, `uid`, `title`, `body` or the `display` facet, so editing prose leaves a
record's identity unchanged. A governed record with a missing or stale stamp is
refused at the write boundary and refused again when `ReadView.get` reads it. If a
raw edit changes the fields and the stamp together, this check cannot detect it.

Some records are content-addressed: their id is derived from their content.

- A dataset's id is `dataset:sha256:<hex>`. The hex is the SHA-256 of its declared
  resource digests, deduplicated, sorted, and each terminated by a newline.
- A tree is a dataset resource that is a directory. Its tree file is the line
  `science.dataset-tree.v1` and a newline, then the canonical `science.identity.v1`
  bytes of `{"members": [{"digest", "path", "size"}, ...]}`. Members are files only,
  sorted by path in code-point order. Each `path` is a store-relative path in NFC
  with no component beginning `.#~`, each `digest` is `sha256:`, each `size` is a
  non-negative integer, and no path is both a file and a directory. The tree's
  digest is `sha256-tree:<hex>`, the `science.identity.v1` digest of that member
  list under `science.dataset-tree.v1`, which is also the SHA-256 of the tree file's
  bytes. `sha256-tree:` carries exactly 64 hex digits.
- A source's id is `source:` followed by the digest of `{scheme, value}` under
  `science.source-address.v1`, where the scheme is its first accepted external
  identifier in the order `doi`, `pmid`, `isbn`, `accession`, `provider`. There is
  no fallback to a title or year.
- A source assertion's id is `source-assertion:` and the digest of
  `{"read": facet["read"], "bears_on": facet["bears_on"]}` under
  `science.source-assertion.v1`. It excludes the source address, `recorded_by`,
  `title` and `body`.
- An exposure event's id is `exposure-event:` and the digest of its facet under
  `science.exposure-event.v1`, and a reservation assignment's is
  `reservation-assignment:` and the digest of its facet under
  `science.reservation-assignment.v1`.
- An analysis spec's id is its spec identity under `science.spec.v2`. An act
  report's id is the digest of its facet under `science.act-report.v1`, and a
  retraction's is the digest of its facet under `science.retraction.v1`.
- A run that carries a `run-closure` facet has the id `run:<digest>`, taken over
  the closure projection under `science.run.v1` to `science.run.v4` (chosen by the
  recipe version and whether the run was confined).
- A verification that carries a report has the id `verification:<digest>`, taken
  under `science.run-verification.v1` over its two runs, its assessment if any,
  its rule, the report's identity, its scope rule, scope and verdict, and
  `supersedes` when present.

A record whose id does not match its derived address is refused.

A claim's identity is `I_claim = digest("science.claim.v2", π_claim)`. Here
`π_claim` is `{operator, roles, qualifiers, form, polarity, layer}`. `roles` maps
each role name to its filling: a `one` role (and `within-model`) to a referent
`{sort, term}`, a `many` role to a list of members `{sort, term, coefficient}` in
canonical member-key order, where the key is the NFC of the sort and of the term,
compared by code point, and `coefficient` is an integer present even when it is 1;
an empty `many` role is `[]`. Each qualifier is `{quantifier, restriction}`, the
restriction a referent `{sort, term}`. Every other value is an identifier or a tag:
`form` is `polar` or `"null"`, and where there is no sign to assert the polarity is
present as the tag `inapt`. A referent carries its sort's identifier; the sort's
binding, contract releases and prose never enter `π_claim`.

## Propositions and claims

When read, a proposition's `proposition` facet must have exactly the fields
`operator`, `roles`, `qualifiers`, `form`, `polarity` and `layer`: the claim's
projection. A `one` role is `{sort, term}`, a `many` role a list of
`{sort, term, coefficient}`, and a qualifier `{quantifier, restriction}` with the
restriction `{sort, term}`. A claim's operator is a
template or a bridge of the profile, and its roles are the template's (a bridge's
are its template's). A typed claim satisfies the following rules, checked in this
order, each refused with its own error:

1. the operator resolves in the profile (`ProfileError` otherwise);
2. the roles present are exactly the operator's declared roles, plus optionally
   `within-model` (`RoleRefused`);
3. each `one` role holds one referent; each `many` role holds members whose count
   lies within the role's `min` and `max` (`RoleRefused`), whose coefficients are 1
   unless the role declares `coefficients: true` (`CoefficientRefused`), and no two
   of which share a canonical member key (`DuplicateMember`). A filling with
   the wrong type raises `UntypedReferent`;
4. every referent, in a role or a qualifier's restriction, has a sort the profile
   declares (`UndeclaredSort`) and a term matching that sort's identifier class
   after NFC normalization (`IdentifierClassMismatch`); for a sort bound to a world
   kind the class is that kind's record id: `dataset:sha256:` for datasets,
   `<kind>:` for every other kind, followed by 64 lowercase hex characters.
   The short `dataset:<64 hex>` spelling is refused. The `within-model` referent
   is a record of a model-specification procedure: its sort must be bound by `world-kind` to `procedure`
   (`WithinModelRefused`);
5. some declaration admits the claim's role-to-sort assignment: for a template, an
   instantiation listing, for every role, each sort the claim puts in it (several
   may admit one claim); for a bridge, the bridge's own role sorts
   (`UninstantiatedTemplate`). `within-model` takes no part in admission;
6. each qualifier names a dimension placed `claim` (`DimensionNotClaimSide` for an
   `applicability` one) whose `applies_to` names the operator (`UndeclaredDimension`),
   with a quantifier from `generic`, `universal` and `existential`
   (`UnknownQuantifier`) and a restriction of the dimension's restriction sort
   (`RestrictionSortMismatch`);
7. the form is one the template declares (`FormRefused`). A `polar` claim over a
   sign-apt operator has a polarity of `positive`, `negative` or `unsigned`; over a
   sign-inapt operator, and for every `"null"` claim, it is stored with the tag
   `inapt`, an author supplies no polarity, and supplying one is refused
   (`PolarityRefused`);
8. the layer is one the operator admits: the template's layers, or the bridge's own
   narrowing of them (`InadmissibleLayer`).

Authoring a claim (`build_claim`, or TypeScript `buildClaim`) also refuses, with `WithdrawnFromAuthoring`, a
retired operator, a bridge whose template is retired, a referent of a retired sort, a claim that only retired
instantiations admit, and a qualifier on a retired dimension or with a restriction
of a retired sort. Typing a stored claim refuses none of them.

`add` does not type the claim. It is typed whenever it is read through
`claim_from_stored`: when an analysis spec that targets the proposition is written
or audited, and when belief or a composite reads it.

Decoding a claim (`decode_claim`, and `claim_from_stored` through it) types it by
the rules above and then resolves every referent against a resolution snapshot to
one of five outcomes: `member`, `not-member`, `not-consulted`, `not-present` or
`not-available`. How a referent resolves depends on its sort's binding:

- `release` and `dataset`: by the vocabulary the snapshot holds under that binding
  (`member` or `not-member`), `not-available` when the snapshot identifies it as
  unreadable, `not-present` when its corpus is absent from the world, and
  `not-consulted` when the snapshot says nothing about it;
- `selection`: as the `dataset` arm over its `selected` dataset, never its
  catalogue `dataset`;
- `run-output`: as the `dataset` arm over its produced `dataset`;
- `scheme`: `member` when the term matches the sort's identifier class, else
  `not-member`, whatever the snapshot holds, so the check is always performed;
- `world-kind`: `member` when the snapshot's inventory of that kind holds the term
  as a record id, else `not-member`, and `not-consulted` when the snapshot carries
  no inventory of the kind. Snapshots are built independently of a profile.
  Their identity includes the inventories supplied, including kinds unused by
  the profile reading them.

Only `not-member` refuses (`UnboundReferent`). An accepted decode returns a
binding-check receipt holding the claim identity, the snapshot identity and one
outcome per referent position: `role:<name>` for a `one` role (`within-model`
included), `role:<name>[<i>]` for the i-th member of a `many` role, counting from 0
in canonical member-key order, and `restriction:<dimension>` for a qualifier's
restriction. A snapshot holds vocabularies only under `release` and `dataset`
bindings and refuses the other four arms as keys. A semantic change is made by
superseding the proposition: the successor is a new record linked to it by
`supersedes`. `revise` changes only `title`, `body` and the `display` facet.

## Specs, runs and assessments

An `analysis-spec` facet has exactly two fields: `identity` and `projection`. The
`projection` is the canonical text of the frozen spec: its target, estimand,
method, input roles, applicability, rules, parameters and `registers`, the list of
`assumptions-register:` ids the analysis relies on (required, possibly empty), held
and projected in sorted order, so two authoring orders give one spec. The text, the
identity and the record id must all agree. Freezing a spec refuses a `registers`
entry that is not `assumptions-register:` followed by 64 lowercase hex characters,
or an id cited twice (`MalformedSpec`); reading a stored one refuses either, or a
list out of sorted order, as `MalformedRecord`. Whether a cited register is current
is the write door's check (below), not the freeze's.

An estimand names its claim by identity and operator, a functional, and one of
six forms: `contrast`, `quantity`, `law-parameters`, `event-locked`, `association`
or `enrichment`. Each form has exactly its declared bindings. A measured binding
names a role, a member for a `many` role, and a measurement with its yielding
procedure, mapping and proxy when needed, plus an optional immutable `series`
reference. Contrasts group by role terms, rule
classes, two measured roles or intervals on the response axis; an admitted
per-increment contrast instead carries a measured increment and its unit.
Event-locked targets have a rule or class-category anchor and a fixed duration
lag. A series-bearing event target requires a RuleAnchor and matching anchor
bytes; calendar lags refuse even with a convention. General calendar
applicability restrictions retain their explicit-convention behavior.
Enrichment names a whole `many` role, a reference set and a held universe digest.

Outputs explicitly record their declared typing and numeric domain. Independent
law parameters also carry a quantity kind and a unit or scale. Polar claims use
value references; null claims use regions containing the functional's null value.
Control names an identification class, conditioning referents, design and selection
mechanism. Identification must license the claim's layer. A single admitting
instantiation or bridge must admit both the form and every conditioning sort;
fields from separate declarations never combine. Authoring excludes retired
admissions, dimensions and sorts; stored decoding preserves their historical meaning.

`build_estimand` validates measured bindings by aptness and freezes the complete
transitive closure of cited records. Each dependency contains an id and sorted
vocabulary terms. An assessment dependency also requires its actual facet digest
and recursively includes its own frozen set. Missing records, conflicting entries,
missing assessment callbacks and cycles refuse. Stored decoding checks direct
citation coverage; freeze and assessment audit recompute transitive completeness.

A frozen spec owns one assessed target: estimand, quantified applicability, complete
dependencies, optional model procedure and standing (`empirical`, `model` or
`calibrated-model`). Spec inputs require an evidence mode: `observation`,
`annotation`, `simulation`, `derivation` or `literature-extraction`. Rule bindings
name the rule, its implementation and an optional procedure; the interpretation
rule must bind a held estimator procedure. These members enter spec identity.
Freeze checks that model and calibration agree with the declared standing route.
Absent optional fields are omitted from canonical projections, never encoded null.

When a spec is written, its target must resolve in the same corpus to a
proposition, and the spec's estimand must name that proposition's claim identity
and operator and be admitted for its claim; otherwise the write is refused
(`estimand-target-unresolvable`, `estimand-target-mismatch`,
`estimand-not-admitted`). The audit reports a mismatch or a refused admission as
`spec-target-contradicted`, naming `claim`, `operator` or `admission`; admission is
checked only when the claim identity and operator agree. Every register the spec
cites must be current: a held `assumptions-register` record whose `describes` names
a domain contract the writer's profile activates, at the content identity the
profile pins for it; otherwise the write is refused (`RegisterNotCurrent`). A spec
that `freeze` accepts can therefore still be refused at the door, and an old
analysis never appears to have relied on today's register.

A spec's applicability maps applicability-side dimensions to quantified typed
restrictions. The dimension must permit the claim's operator and the quantifier
must belong to the kernel set. Restrictions retain the term, interval, time
interval, rule or union form the dimension declares. The operator-free restriction
map remains available for geometric scope checks. Claim-side dimensions refuse.

A `run` facet names the spec the run executes, when it has one. A run's inputs are
typed by role. `observes` names held data and is the only role that can make an
assessment eligible. `reads` never makes one eligible, in any quantity. `transforms` and
`produces` record dataset lineage. For a confined run, each launch attestation in
the `run-closure` boundary receipt records the observed mounts (including
`("/science/probe.py", "probe", "ro")` and its host mapping), covered by
`mount_plan_identity`, and a receipt-only `rendered_environment` value row
`("boundary-probe-sha256", "value", <sha256>)` for the verified staged probe bytes;
the probe stays out of `EnvironmentManifest.artifacts`, so a probe-only revision
reuses an unchanged environment snapshot while historical receipts continue to
decode and validate against their own mount tables. When a confined run selects an
explicit `workflow_venv`, its `EnvironmentManifest` records that selected venv's
captured files (including its base CPython, installed distributions, console scripts,
admitted `_virtualenv` bootstrap pair and allowlisted native libraries) under the
same canonical sandbox paths, while verification scope remains derived from the
fresh confined launch receipts (`replay.qualifies` and `derive_scope`), never from
cache reuse or lockfile presence alone.

A run starts only from held inputs, which it copies into the `inputs/` directory of
the workflow's working directory. A file resource is staged at `inputs/<name>`. A
tree resource is staged as a directory, `inputs/<name>/<member path>`, that holds
exactly the tree's members: the tree file must hash to the tree's digest and parse,
and each member is copied from its store object, never linked, and its copy re-hashed
against the member's digest. A source that is a symbolic link or not a regular file
is refused. A tree's staged digest is its `sha256-tree:` digest, and an expected value
for that resource must equal it, so a one-tree dataset's content identity in the
recipe is that digest. Every staging destination is checked before the first copy,
whatever the input order: a file's name and a tree's root each reserve that path and
everything beneath it, so no other resource may be staged at it or under it. Any of
these refusals comes before anything executes. The staged tree is removed when the
run ends, after a production run's outputs are exported, and also when the run is
refused or fails closed; a removal that fails is ignored, as the planning
directory's is, so it never replaces the run's outcome.

When read, an `assessment` facet has exactly seven text fields: `spec`, `run`,
`proposition`, `outcome`, `interpretation_rule`, `standing` and `typed`. Outcomes
remain `supported`, `refuted` and `inconclusive`. `typed` contains the assessed
target body and optional named `estimates`, `uncertainty` and event-locked `curves`.
Every supplied numerical map names the complete output set. Values are finite
decimals within the output domains; intervals contain their estimates and carry
confidence levels strictly between zero and one; standard errors are nonnegative.
Covariance matrices have matching names and shape, are symmetric and have
nonnegative diagonals; positive semidefiniteness is not claimed. Curve lags are
strictly increasing and window contrasts carry scalar payloads.

Assessment identity uses `science.assessment.v2`; its facet digest uses
`science.assessment-facet.v2` and includes standing and the complete typed target.
`AssessmentValue.key()` hashes the claim, target body, interpretation rule and
standing, independently of the run, outcome or numerical payload. A pre-v2 facet
is refused by name (`PreGrammarAssessment`), never converted. At the write boundary, a record that carries an `assesses` edge must
name a run that resolves, and at least one of the run's `observes` inputs must
have empirical standing — either carrying a valid `empirical-observation` facet
directly or inheriting standing through a complete, undiverged `lineage-basis`
chain from an ancestor dataset that carries one. The chain is the one
independence certification walks: a `conflict` basis or a producer whose
`transforms` differ from the route refuses as `lineage-divergent`, and a missing
producing run or ancestor, a cycle, or a basis whose every route is retired
refuses as `lineage-incomplete`. An observed dataset that carries the facet
together with a basis or a producing run is refused as before
(`facet-bearer-produced`); the walk passes through an intermediate ancestor in
that state, which `corpus_check` reports separately. Route retractions are
folded only when a route in the chain records an identity, which boundary-minted
routes never do; a malformed or cyclic retraction then refuses standing.
`corpus_check` reports an unmet rule as `eligibility-unmet`, and one resting on a
run, producer or ancestor the corpus does not hold as `eligibility-unresolved`.
An assessment's stored relations must mirror its facet as the exact multiset
`(id, assesses, facet.proposition)` and `(id, produced_by, facet.run)`; any
missing, extra or repeated edge is reported as `assessment-edge-mismatch`.


## Series bindings

Stored estimands use `science.estimand.v4`. A measured binding's optional
`series` is `{dataset, resource, member?}`: a `dataset:sha256:<64hex>` address,
a declared `sha256:<64hex>` or `sha256-tree:<64hex>` resource, and a canonical
relative member path exactly for a tree. Resource names are not selectors.
Absence makes no series assertion. Every present series is checked at authoring;
a functional's `response_axis` can also require one on its measured response.
Regular elapsed consumers require at least two selected points.

The reader accepts five closed canonical `science.identity.v1` JSON objects:

| Format | Meaning-bearing fields |
|---|---|
| `science.series-view.v2` | `table`, `channel`, increasing nonempty zero-based `selection`; optional `anchors`, `selection_procedure`, `transform` |
| `science.series-table.v2` | `axis`, `coordinates`, `channels`; optional half-open `support` |
| `science.series-origins.v2` | `origins`, mapping keys to `{label}` or `{label, clock: {map, epoch}}` |
| `science.series-anchors.v2` | Absolute or elapsed `axis`, classification `rule`, `rows`, required `provenance`; optional clock-map `transform` |
| `science.series-clock-map.v1` | `convention`, `low`, `high`, `segments`, implemented `procedure` |

Previous v1 series objects refuse with `pre-v2-series`; no compatibility reader
or automatic conversion is provided.

Each channel has `coordinates` and `values`, each a finite decimal string or exactly
`{"missing": true}`. Missing values retain their coordinate and support; they do not
mean zero or interpolation. Missingness is per channel. Its coordinate
object is `{quantity_kind, value_type, transformation, unit?, scale?}`, with
exactly one of unit or scale. It must equal the directly bound Measure's
coordinates. The full Measure still carries its bearer, yielding procedure,
mapping and proxy. Every channel's shape is checked; semantic profile lookups
and graph terms/records cover only selected channels, unioned when several views
select one table. An unused well-formed inactive channel grants no meaning to a
selected channel.

Axes are index, elapsed or UTC civil labels. Index coordinates are increasing
nonnegative integers and infer no time or Hz. Elapsed axes declare a unit,
`origin: {source, key}`, `basis: native-elapsed | synthetic | clock-mapped` and an irregular or
regular grid. A regular grid declares positive decimal spacing and optional
positive rate in hertz. Arithmetic is exact: points satisfy
`t[i] = t[0] + i*dt`, span is `(N-1)*dt`, and a supplied rate must satisfy
`rate_Hz * spacing_seconds = 1`. A selected view derives its own spacing and rate.
The [base time roles](contracts.md#base-contract) check quantity identity,
dimension, source and licensed exact conversion together; a suffix or time
exponent alone does not license a duration. Origins are symbolic relative
references, with no timestamp shortcut or implicit clock map. Native/synthetic
axes require label-only origin rows. Clock-mapped axes require clock-bearing rows;
the free-text label is never parsed or substituted for the epoch or origin identity.

An absolute axis is `{kind: absolute, convention: utc-label, grid: labels}`.
Valid Gregorian `YYYY-MM-DDTHH:MM:SS[.digits]Z` labels preserve exact fractions and
civil ordering; seconds are 00–59. Leap seconds, local offsets and other clock
conventions refuse. These labels provide no elapsed span, spacing or rate.
Support is ordered, nonoverlapping, half-open, contains its coordinate, and keeps
gaps as gaps. Coverage is its union, not its envelope.

Any non-full selection requires a held implemented `selection_procedure`; a full
selection refuses that field. Materialized `select` and `rebin` transformations
name their source view, implemented procedure and exact row/group mapping.
Select validates copied rows, including missing markers; rebin validates contiguous
tiled support and coordinate compatibility without recomputing numerical means,
and refuses any source group containing missing values. Filtering, interpolation
and missing-data repair are unsupported. A native
elapsed declaration proves no instrument calibration; a synthetic declaration
grants no empirical standing. Anchors on non-event forms refuse. Event series
require the exact RuleAnchor rule/class set, matching elapsed origin/axis, and
bounded half-open fixed-duration windows. Non-event selected missing values refuse.

A series-bearing event target requires the explicit `coverage_policy` string
`complete-windows`. The response must select every row without a selection
procedure: native/synthetic responses have no transform; clock-mapped responses
have one hop from a full, untransformed absolute source without anchors.
Materialized select/rebin is forbidden on this response chain. Invalid geometry,
classification, clocks or missing support metadata refuse before coverage decisions.

The kernel computes `event_coverage: {policy, report}` in the estimand, with one
`{key, windows}` row per candidate in anchor order and one status per lag window.
Statuses have this priority: `outside-support` (beyond the full support envelope
or no intersection), `partial-bin` (an intersecting bin is not fully contained),
`support-gap` (no exact tiling), `missing-value` (a covered channel value is
missing), then `complete`. Windows are never clipped or snapped. Only candidates
with every window complete are retained; overlapping windows keep separate
memberships and shared samples. A frozen target needs at least one retained
candidate. `diagnose_event_coverage` returns the full report, retained keys and
memberships without minting a target or receipt, including all-excluded input.
Its per-window positions are compact immutable ranges; materialize them only when
a consumer needs a tuple. Windows remain separate and may share samples.

For a series-bearing event spec, the author supplies the ordinary string parameter
`event_retained_keys`. `series.transport.event_retained_keys(estimand.event_coverage)`
constructs it from the complete rows in candidate order: `event-keys.v1.` followed
by unpadded URL-safe base64 of the science.identity.v1 canonical JSON UTF-8 key
array. It is limited to 64 KiB, including the prefix. Freeze/revise and stored
restore compare the entire string with the report; staged run/replay compare after
fresh coverage recomputation. The key is forbidden on other specs. Nothing injects
it automatically or removes raw rows from staged inputs.

The existing recipe/config channel conveys the string to the workflow. A consumer
requires the prefix, removes it, restores base64 padding (`"=" * (-len(payload) % 4)`),
URL-safe-base64 decodes, then JSON-decodes UTF-8 to recover the key array. Procedures
must use only these events and the declared windows. The kernel checks this copy
of the inclusion result, not whether arbitrary estimator code actually consumes it.

An event-admitting template declares its anchor association. In linked mode,
RuleAnchor classes equal the distinct normalized Referents filling the linked
claim role, including both sort and term. The role must be nonempty and forbid
coefficients. A non-series RoleAnchor must name that role and its category must
be the role's entire singleton set; a many-role with several distinct fillers
requires RuleAnchor. Independent mode keeps ordinary role/member checks without
prescribing a class link. These associations never grant admission: one complete
estimand declaration must still admit the target, including conditioning sorts.

For every series RuleAnchor, the rule and candidate class set match the held
catalogue. In linked mode every linked class must also have a retained event;
independent mode may retain only a subset of candidate classes. Claim-backed
admission checks role equality. Byte-backed series checks enforce retained-class
coverage using the target and checked anchors, without requiring a claim. Stored
decode alone promises neither fresh coverage recomputation nor retained counts.

The report is required exactly for an event response with a series. Stored decode
checks its closed shape, unique keys, window arity/statuses and a retained row;
every byte-backed series boundary recomputes and compares the full report and
graph. One held view may serve multiple lag configurations with different target
identities. Candidate count times window count must not exceed 100,000, checked
before report allocation, and the canonical report must fit 16 MiB. Neither limit
is caller-overridable. Previous `science.estimand.v3` stored specs refuse with
`PreV4Estimand`; current specs require `science.estimand.v4`.

A clock map declares `convention: utc-tai` and bounded `[low, high)` coverage with
whole-second UTC bounds at or after 1972. Each segment is exactly
`{from, tai_minus_utc}`, with an integer offset. The first starts at low, which need
not be midnight. Later starts strictly increase before high, occur at midnight,
and change the offset by exactly one second in either direction. The map asserts
offset provenance; it is not a certified authority table or instrument calibration.
For civil key `C`, segment offset `O`, origin epoch `e`, and licensed seconds per
axis unit `q`, conversion is exactly `((C(u)+O(u))-(C(e)+O(e)))/q`. Epochs,
coordinates and support endpoints must lie inside coverage, including a support
high endpoint. Negative-leap nonexistent labels refuse, as do parsed `:60` labels
and results without finite decimal representations.

A clock-mapped view requires exactly a `{source, procedure, operation: clock-map}`
transform, with no mapping array. Its source is an untransformed absolute view.
Selections, channel coordinates and selected values are identical; coordinates
and every support endpoint are checked against the declared map. Support presence
is preserved. Mapped views cannot materialize select/rebin transforms. A civil
cadence crossing an offset transition may require an irregular elapsed grid.

Every anchors object requires `provenance: {procedure, epoch_definition}`, naming
an implemented extraction procedure and nonempty text. Absolute/clock-mapped rows
also require a raw `source_epoch` string, forbidden on native/synthetic rows. This
raw string may retain a `:60` label; only the coordinate is parsed. A consumer can
declare an aligned event epoch, such as a bin start, while preserving the original
label. The reader validates neither the raw extraction nor the scientific choice
of epoch. Keys are unique and effective coordinates strictly increase; alignment
cannot silently merge events. Absolute views refuse bound anchors.
Clock-mapped anchors require a clock-map transform from absolute anchors, copying
keys, classes, rule, source epochs and provenance exactly while converting coordinates.
Response and anchors must share the complete elapsed unit/origin/basis identity.

The estimand freezes `series_graph` (an empty array for no series). Each row is
exactly `{ref, format, links, records, terms}`, keyed by the full reference and
sorted by its canonical encoding; links, record ids and qualified terms are
sorted and unique. Reachability from bindings covers every row, with no extra,
dangling or cyclic edges. Rows carry no coordinate/value arrays. Each graph
dataset contributes one terminal dependency `{id, terms: []}`, without a facet
digest, validated against its dataset declaration. Cited rules and procedures
retain ordinary transitive dependencies. `target_terms` includes the graph's
consulted terms without fetching bytes. Unequal series refs or graphs prevent an
equal-target comparison; unit conversion does not canonicalize their identity.

Build referenced datasets in dependency order: clock maps before origins, source
objects before mapped objects, then descriptors. Origins link only maps consulted
by reachable axes. Clock-map graph rows have no links or terms and cite their
implemented procedure; anchor rows cite their rule and provenance/transform
procedures and link their origin and predecessor when present. A container cannot
embed its own address. Every graph dataset appears explicitly in spec and run inputs. Metadata uses `reads` /
`annotation`; synthetic tables use `reads` / `simulation`; absolute/native predecessors
use `reads` / `derivation`. A measured native or clock-mapped table can use `observes` /
`observation` only with existing empirical standing, including a complete,
undiverged inherited lineage basis. Otherwise it uses `reads` / `derivation`,
retaining underlying observed inputs for an empirical route. Split containers
whose files require incompatible modes. Metadata alone never confers standing.
The complete run `(role,dataset)` set must equal the spec's, and each series
input content commitment must match its full declared resource set under the
existing file/resource-map folds.

| Boundary | Local byte requirement |
|---|---|
| `build_estimand`, `freeze`, `revise` | Explicit evidence, fresh graph/geometry checks; absence refuses |
| Stored decode, ordinary add/import, standing, evaluation, recursive eligibility | Copied graph and held records only; no store opening or fresh geometry verdict |
| Assessment/verification audit | Explicit evidence checks geometry; unavailable geometry is unchecked, while independently known contradictions remain findings |
| Run preparation and replay | Check actual staged copies before both planning and execution, including manifests and predecessors |
| New series verification | Check both frozen targets, input commitments and local bytes before report/verdict minting; missing evidence cannot produce passed, while an otherwise passing comparison becomes inconclusive; contradiction fails |

Missing series bytes do not erase an independently established outcome, output,
assessment-identity, rule or scope contradiction: when the equivalence evaluator
itself returns `failed`, it contradicts any other stored verdict; when it returns
`inconclusive`, it still contradicts a stored `passed` (whereas a stored
`inconclusive` or `failed` remains unchecked because the missing series bytes
could have agreed or contradicted); and when the evaluator returns `passed` and
the check is `inconclusive` only because series bytes are unavailable, a stored
`passed` remains unchecked rather than contradicted. An unavailable geometry check
is not itself contradictory, and its new diagnostics do not invalidate an
otherwise agreeing stored report. Native-table verification uses strict captured
record reads for standing, including ancestors, producing runs and the route-
retraction fold. Malformed neighbours leave that check unavailable; a valid
retired or diverged lineage remains a known refusal.

A copied graph is a structural declaration, not a validation receipt. A
consistently forged graph can pass structural decoding without representing
unavailable bytes. Imported admitted verifications remain recorded evidence under
the existing trust rules; eligibility without local payloads is not fresh local
validation. URL observations establish recorded heldness, never this reader's
byte access. No boundary searches ambient stores or acquires remote content.

The reader parses the buffer it verified. Its bounds are 16 MiB per file,
64 MiB cumulatively per graph (including manifests and repeated reads), 100,000
rows per table, 256 distinct located objects and depth 32. Exceeding one refuses;
there is no caller override or partial validation. Instrument formats such as
CDF, FITS and CSV require a consumer-owned extraction procedure first. The reader
does not establish extraction honesty, clock calibration, event truth,
anti-aliasing, aggregate correctness or independence. Coverage is exhaustive only
relative to the exact held response tables and candidate inventory: the kernel
does not prove raw extraction or catalogue completeness. A reproducible estimator
can ignore the exclusions and still pass structural/replay checks; the report
records a checked measurement specification, not proof of numerical compliance.
Procedure review and substantive numerical verification must establish that.

## Verifications

A verification has one of two shapes:

- **Published**, carrying a `report`. Its facet has exactly the required fields
  `scope`, `verdict`, `derivation`, `rule`, `scope_rule` and `report`, and the
  optional fields `assessment` and `supersedes`. `derivation` names exactly two
  runs, `original` and `replayed`. `report` is the comparison report:
  `original_conformance`, `replay_conformance`, two `receipts`, `rule_bindings`
  and `diagnostics`, optionally with `certification` and `citation`. An assessment
  verification carries `assessment` (the assessment's identity) and exactly one
  `verifies` edge. A dataset-production verification carries neither. The id must
  recompute from the fields (see [Identity](#identity)).
- **Without a report.** The facet is expected to carry `assessment`, `scope`,
  `verdict` and, optionally, `supersedes` and `derivation`. The write boundary
  admits it without decoding it further. When it is read for admission or belief,
  only `scope` and `verdict` are checked, and a missing `assessment` reads as
  empty. Audit also reads `derivation` and reports a malformed one as an error.

The scope is one of `same-environment`, `clean-environment`,
`independent-implementation` and `not-certified`. The verdict is one of `passed`,
`failed` and `inconclusive`. A published verification is checked against these
sets when it is written, and one without a report when it is read. When a
verification carries both a report and an assessment, its `verifies` target must
resolve and must be an assessment that carries the named identity.

An assessment's verification state is derived and never stored. It is `invalidated`
if any active verification failed. It is `admitted` if one active verification
passed in a clean environment. Otherwise it is `not-admitted`.

## Datasets, sources and holdings

A `dataset` facet lists `resources`, each with a `name` and a `digest` written as
`<algorithm>:<lowercase hex>`. The accepted algorithms are `sha256` and `sha256-tree`. A dataset
with any unpinned resource has no content identity and is refused. A dataset is
*held* only when an observation matches every declared digest, and heldness is
derived at read time, never stored. A `sha256-tree` resource is held by an
observation of that digest, which a store-tree location supplies.

The `empirical-observation` facet has three fields:

- `locator` (required) uses the `accession`, `url` or `instrument` scheme. There is no
  `doi` scheme: write a deposit's DOI as `url:https://doi.org/<doi>`;
- `attested_by` (required) must equal the writer's actor, except on import, where
  an arriving record keeps its attestation;
- `retrieval` (optional) is an `act-report:` reference.

`revise` may change only a dataset's prose, its `empirical-observation` facet and
its domain facets. It cannot remove an existing `empirical-observation` facet.

A `source` facet holds `identifiers`, each stored in canonical form. An ordinary
`add` refuses a correction history: `correct_identifier` writes one, and import and
relocation carry it. Every identifier is checked, not only the basis: the write
boundary refuses a malformed or non-canonical secondary identifier
(`IdentifierMalformed`), and a read refuses a stored one (`FacetPayloadRefused`,
reported by `corpus_check` as `facet-payload-malformed` on the `source` facet).

Authoring folds each scheme's spellings to one canonical form after trimming outer
whitespace and applying NFC: a `doi` is lowercased with any `doi:` or `doi.org` prefix
removed; a `pmid` is a positive integer; an `isbn` is stored as its ISBN-13; an
`accession` is uppercased and is letters followed by letters, digits, `_` or `.`,
optionally joined by single hyphens into segments starting with a letter or digit.

A `provider` identifier is `<registry>:<local>`, one string that names its issuer. It
is the lowest-ranked scheme, for a standing product or series no higher-ranked
identifier denotes. The registry is an exact lowercase prefix from a closed table, and
the whole local part must match that registry's syntax in ASCII; local case is kept.
An unknown registry, an empty component, embedded whitespace or a malformed local
part is `IdentifierMalformed`. One source holds at most one `provider` value.

| Registry | Local syntax |
| --- | --- |
| `silso` | `[a-z0-9]+(?:-[a-z0-9]+)*` |
| `swpc` | one or more `/`-separated components, each `[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*` |
| `helioviewer` | `0`, or a nonzero digit followed by digits |
| `hek` | `[A-Z]{2}` |
| `cdaw` | `[A-Za-z0-9]+(?:[._-][A-Za-z0-9]+)*` |
| `ncei` | `<platform>/<product>`, each `[a-z0-9]+(?:[._-][a-z0-9]+)*` |
| `donki` | `<catalog>/<event type>`, `[A-Z][A-Z0-9]*(?:_[A-Z0-9]+)*/[A-Z][A-Z0-9]*` |
| `arxiv` | an explicitly versioned article: `YYMM.NNNNvV` (April 2007 to December 2014) or `YYMM.NNNNNvV` (from January 2015), or `archive/YYMMNNNvV` (July 1991 to March 2007, the original lowercase archive with no subject class) |

For `arxiv`, the month is `01` to `12`, the sequence is nonzero and the version is `v`
followed by a positive integer with no leading zero. The reader judges spelling only.
`helioviewer:14` (a datasource) and `helioviewer:180577513` (one image) are both well
formed; whether a name denotes the smallest standing product actually read is the
minting program's review, done with lookup before mint. Changing the registry table or
a registry's syntax is a reader release.

A `holdings-observation` records one look at one location. Its `location` is
one of three types:

- `{type: store, store_id, relative_path}`, a file in a store;
- `{type: store-tree, store_id, tree}`, a tree dataset held in a store, where
  `tree` is the 64 lowercase hex characters of a `sha256-tree` digest (canonical
  form `store-tree:<store_id>:<tree>`);
- `{type: url, url}`.

Its `outcome` is either `{finding: found, digest}` or `{finding: absent}`. At a
store-tree location a found digest is exactly `sha256-tree:<tree>`, and so is
`expected` when set. An absent observation at a store-tree location carries
`incomplete`, `{missing, mismatched}`, two non-negative integers whose sum is at
least 1: the count of members not in the store and the count whose stored bytes
do not match. At any other location `incomplete` is refused. A url location never
records absent. The observation also has the fields `observer`, `instrument`,
`event_token`, `observed_at` and `supersedes` (a list of observations), and an
optional `expected`. Holdings acts alone mint observations.

A tree dataset is held as a tree file plus its member objects. The store keeps each
object at `objects/sha256/<hh>/<hex>`, where `<hex>` is the object's digest and `<hh>`
its first two characters. The `objects/` directory is closed to ordinary store
locators and to the ordinary write, delete and move primitives.

A `tree-write` first refuses a tree that declares two sizes for one digest. It then
announces a `tree-write` intent, binds the store, and ensures the objects in one
engine call under one writable lease. It supplies each distinct member in tree
order and the tree file last. Present objects are read and reused only when a
single-link regular file has the declared digest and size. The engine streams
missing objects from their sources, verifies the digest and size, installs them
without overwriting, and reads them back. It flushes each verified file and the
directory entries that lead to it before continuing. A refusal or interruption
can leave whole objects and an unfinished intent.

Once the objects are durable, the store registers its commitment to the tree at
`objects/trees/sha256/<hh>/<hex>`, keyed by the tree's digest. The file holds one
line, `sha256-tree:<hex>`. If both chain and disk lack the record, the store creates
and registers it in one transaction. If both hold its registered state, including
permission mode, it reuses the record. A disagreement refuses the act. It then
publishes one attributed `found` observation. A reseal verifies and flushes the
objects again, including the tree file, before it uses the record.

A writer session records the held-tree registration on the store chain as one
`act` line. Placing or reusing objects adds no chain entry or ledger line.
An error during placement can leave earlier objects intact and the session live.
A failure of the registration that may have added a chain entry ends the session.
See [writes.md](writes.md#writer-sessions).

The re-check of a store-tree location is a `re-check` act that reads the tree file and
then each member object. An unreadable read is an inconclusive attempt that mints nothing.
A missing tree file, or one with other bytes or that does not parse, is an `absent`
observation counting one missing or one mismatched object; otherwise each missing member
counts as missing, and each member with other bytes, another size or a non-regular kind
counts as mismatched. The tree is `found` only when none is missing or mismatched. Re-check observes the
bytes independently of the held-tree record and makes no store commitment.

Store audit, copy evaluation and restore replay the chain against the captured
disk states. Replay compares every path named by the genesis baseline or any
committed registration, including paths registered by older stores. An
unclaimed regular file at its canonical object path is allowed when its hash
matches that path. Every other unclaimed file or symlink refutes replay.

For each held-tree record the chain holds at its head, evaluation also checks
that the addressed tree file is whole and parses, and that every member is a
regular file at its address with the specified hash and size. The tree bytes
are captured under the same hold as the disk states, using the canonical path
the chain claims even when the record file is missing. Bytes used as ordinary
members carry no separate tree commitment. Missing or mismatched tree or member evidence yields
`tree-unheld` and refutes the store. The finding names the held-tree record
and the object path.

### Acquisition logs

A sealed acquisition set carries one acquisition log, `science.acquisition-log.v1`: UTF-8 JSON
Lines, each line canonical `science.identity.v1` text and the file ending in a line feed. That
encoding refuses `null`, so an optional field is absent, never null. The parser
(`holdings/acquisition_log.py`) refuses a log with a `MalformedRecord`: one that does not end
with a line feed (an empty input included) names no line, and every other refusal names its line.

The first line is the header, with exactly these keys: `format`, `set` (the set's 32-hex token),
`origin` (`fetched` or `imported`) and `fetched_by`, then `plan` (the acquisition plan as given)
when the origin is `fetched`, or `source_journals` (a non-empty list of `{name, digest}`, the
original journals by name and `sha256:` digest) when it is `imported`, and neither otherwise.

Each later line is one request, in `seq` order from 1 with no gap:

- `seq`, `request` (exactly `{method: GET, url}`), `attempts` (always a list) and `result`;
- optional `parent`, the `seq` of an earlier `fetched` line, and `expected`, a `sha256:` digest;
- `digest`, `size` and `member` (the tree path), present if and only if `result` is `fetched`.

A completed attempt is `{started_at, completed_at, outcome, status?, headers?, failure?}`. `outcome` is
`fetched`, `failed` or `not-attempted`. `failure` is present exactly when the outcome is not
`fetched`: a refusal category for `not-attempted`, and a transport failure category or
`expected-mismatch` for `failed`. `headers` allows only `content-type`, `content-length`,
`last-modified` and `etag`. `result` is `fetched`, `failed` (its retry budget is spent) or
`abandoned` (never fetched, given up at a partial seal).

An acquisition caller can use `retrieve_resumable` to continue a verified prefix.
A successful HTTP 206 attempt records status 206 and the allowed response headers.
Its `content-length`, when present, counts only the suffix. The request line's
`size` and `digest` cover the complete member. For example, after a three-byte
prefix and a three-byte suffix, the attempt can report `content-length` of
`3` while the request records size `6` and the SHA-256 of all six bytes.
Earlier failed attempts stay in order. The log omits range fields, private
scratch names, the resource binding, response Date and retry state. It cannot
reconstruct every byte offset. Ordinary URL looks still request a whole file
and discard failed downloads.

In a fetched-origin log, every completed attempt records its start and completion time.
An open attempt recovered without its close is exactly `{outcome: interrupted, started_at}`.
It stays in order when retrieval resumes. Only an abandoned request may have an empty
attempts list. A fetched request ends in a fetched attempt, and a failed request ends
in a completed unsuccessful attempt. Failed and abandoned requests contain no fetched
attempt. Imported logs refuse the interrupted outcome. An imported log's lines carry only what the source journal recorded, so
an attempt may lack either time and `attempts` may be empty; each imported line also has
`recorded`, `{journal, line, digest?}`, naming the 0-based index into `source_journals`, the
journal's line number and, when the journal recorded one, its own digest of the bytes, which must
equal the line's `digest`. `recorded` is absent from a fetched-origin line.

`log_tree` is the tree of the `fetched` lines' members, and `log_summary` counts the requests by
result and reports the log's `sha256:` digest and the tree's `sha256-tree:` digest. Its
`traversal_complete` is false when the plan has a `traversal` and any line is `failed` or
`abandoned`, and true otherwise. The act report records that summary as an `acquisition-set` entry
whose subject is the set's store-tree location and whose `set-summary` outcome has the fields
`origin`, `fetched_by`, `requests`, `fetched`, `failed`, `abandoned` (non-negative integers with
`requests` their sum), `traversal_complete` (a boolean), `log` and `tree`. It is the one act-report
outcome with integer and boolean fields; the stored validator checks each field's type.

## Source assertions

A `source-assertion` records one reader's attributed reading of one source's
stance on one proposition. Source assertions are inert in belief evaluation:
`evaluate`, `evaluate_over`, `claim_view` and `gather` never read them
(`Records.source_assertions` is unread below), so adding, importing or deleting
them changes neither a proposition's answer (`Belief`, `NoBelief`, `Refused`)
nor its `belief_input_digest`.

`beliefs.source_assertion` defines `SourceAssertion`, `Reading`,
`Representation`, `Span`, `Bearing`, `source_assertion_from_stored`
(`SourceAssertion.from_stored`) and `source_assertion_refusal`.
`stored.source_assertion_node(value, *, title, body="")` builds a stamped
record and `stored.source_assertion_value(node)` (named as the facet's reader in
the base contract) decodes a stored record, checks its `anchored_in` edge and
verifies its id.

The `source-assertion` facet has two judgment halves and a recorder field, with
exact dictionary keys:

- `read`: `{representation, span, extracted_by, attributed_to?}`:
  - `representation`: `{sha256, media_type, extent}` — `sha256` is 64 lowercase
    hexadecimal digits, `media_type` is a non-empty string, and `extent` is in
    the closed set `("full", "abstract")`;
  - `span`: `{quote, locator}` — both non-empty strings;
  - `extracted_by`: an actor string matching the write permit's actor grammar;
  - `attributed_to` (optional): a non-empty string, omitted when absent and
    never `null`.
- `bears_on`: `{sign, proposition}`:
  - `sign`: in the closed set `("asserts", "denies", "hypothesizes")`. `Bearing`
    refuses any other string (such as `assesses`) with `SignatureRefused` (and
    non-strings with `MalformedRecord`); stored decoding refuses an out-of-set
    `sign` as `MalformedRecord`;
  - `proposition`: a `proposition:<rest>` reference (non-empty after
    `proposition:`).
- `recorded_by`: an actor string matching the write permit's actor grammar.

Every text field (`sha256`, `media_type`, `extent`, `quote`, `locator`,
`extracted_by`, `attributed_to`, `proposition`, `recorded_by`, and the
`anchored_in` target `source`) must be a non-empty string already in Unicode
NFC and encodable under `science.identity.v1`. The constructor and stored reader
never normalize silently; non-NFC text raises `MalformedRecord`.

Every `source-assertion` record carries one `anchored_in` edge
`(self.id, "anchored_in", self.source)`, where `self.source` is a
`source:<rest>` reference. The record's id is `source-assertion:<digest>`, the
`science.identity.v1` digest of `{"read": facet["read"], "bears_on":
facet["bears_on"]}` under `science.source-assertion.v1`. The digest excludes the
source address, `recorded_by`, `title` and `body`. Correcting a source's
external identifier leaves existing assertions byte-unchanged while
`resolve` follows `deprecated_ids` to the corrected `source`, coreference
attestations over sources rename no assertion, distinct readers
(`extracted_by`) or spans give distinct records, and two recorders
(`recorded_by`) of the same reading produce one address.

**Write boundary, lifecycle and publication.** `source-assertion` enters through
`add`, `import_bundle`, `move` and `consolidate`. At `add`, `recorded_by` must
equal the writer's bound actor (`ActorMismatch` otherwise); `import_bundle`,
`move` and `consolidate` preserve `recorded_by` as written. Before eligibility
checks on `add`, `import_bundle`, `move` and replacement preflight, the
boundary validates document shape and required facets, decodes the record and
enforces `source_assertion_refusal`. `add`, `move` and replacement preflight
raise `SourceAssertionRefused` directly with `code` (after `ValidationRefused`
on document or required-facet checks); `import_bundle` writes a failure act
report and wraps each per-member `SourceAssertionRefused` (as well as document
and required-facet `ValidationRefused`) in `ImportRefused`, with `member` naming
the record and `__cause__` holding the inner refusal:

- `source-assertion-malformed`: non-canonical or malformed facet, non-NFC text,
  bad id, or zero or more than one `anchored_in` edge;
- `source-assertion-edge-mismatch`: the record's relations differ from its single
  `anchored_in` edge as a duplicate-free set (including any extra edge
  such as `assesses`);
- `source-assertion-ref-unresolved`: `source` or `bears_on.proposition` does not
  resolve in the citation view (including read mounts or the same import
  bundle) to a held `source` or `proposition` record.

Publication staging runs the record-local `SourceAssertionRefused` checks
(`source-assertion-malformed` and `source-assertion-edge-mismatch`) without
resolving references. Publication closure follows a selected source assertion's
`anchored_in` target and `bears_on.proposition` reference
([writes.md](writes.md#publication)). `revise` refuses `source-assertion` with
`ReviseKindImmutable`, while `delete` removes the record's file and logs the
removal in the root's log. `consolidate` validates both replicas whole
(`SourceAssertionRefused`), requires equal `(read, bears_on)` and matching live
`source` resolution in `keep`'s citation view (`SourceAssertionReplicasDisagree`
otherwise), and retains the survivor's `recorded_by` and `anchored_in` edge
while uniting `deprecated_ids`.

**Audit.** `corpus_check` (and both audits) decodes `source-assertion` records
via `stored.source_assertion_value`, reporting any malformed facet, non-NFC
text, bad id, or zero or more than one `anchored_in` edge as
`facet-payload-malformed` without raising. `audit_corpus` and `audit_world` run
`check_source_assertion` (`source_assertion_refusal`), reporting
`source-assertion-edge-mismatch` and `source-assertion-ref-unresolved` (both in
`WORLD_AUDIT_CODES`); a reference held in an absent corpus is skipped as
unchecked, and the write-time `recorded_by == actor` rule is not repeated.

## Other world records

A `retraction` targets one of three arms:

- `node`: a record;
- `route`: a dataset route;
- `snapshot`: a producer's snapshot identity.

Its `reason` is one of `authored-error`, `corrupt-input`, `defective-code`,
`environment-miscapture`, `false-certification`, `upstream-retraction` and
`wrong-route`. It also carries a non-empty `rationale`, at least one ground, its
`actor` and `event_token`, and an optional `successor`. Each ground is a typed
ref that spells a retraction, verification or source; a ground of any other kind
is refused as `target-kind`, and a ground need not resolve.

A `node` retraction emits one `retracts` edge to `target.ref` and one `grounded-in`
edge per ground; `route` and `snapshot` retractions emit `grounded-in` edges only
and keep their target in the facet. No arm emits a `succeeded-by` edge; an optional
`successor` stays in the facet. `corpus_check` reports `retraction-target-invalid`
with detail `shape` when a stored retraction differs from this controlled shape and
`target` when its target fails to resolve or its pinned content identity disagrees.

A `coreference-attestation` names exactly two distinct endpoints, sorted and in NFC.
It also carries a `stance` of `1` or `-1`, an `actor`, `grounds` and an
`event_token`.

A `composite` facet has exactly four fields: `grammar`, `shape` (`dag`), `nodes` (a
list of `{sort, term}`) and `members` (claim identities), plus one `composes` edge
per member. A member's edge is its template's `edge` role pair, from the cause role's
referent to the effect role's; a bridge has its template's edge. Each member must
be a causal-layer claim whose template declares an edge and is not retired (nor is
the bridge), both of whose edge roles are `one` (a `many` edge role is refused as
`composite-edge-role-many`), and whose form is `polar` (a `"null"`-form claim
asserts the effect is absent, so it is no edge, and is refused as
`composite-member-not-polar`). Every referent of its roles, except the
`within-model` referent, must be a declared node. A cycle is refused, whatever the
signs of its edges. An assessment cannot assess a composite.

### Assumptions registers

An `assumptions-register` records what a domain contract's declarations collapse,
what they license and what they leave unestablished. Its facet has `describes`, the
contract it describes as `<namespace>:<content identity>` (64 lowercase hex), an
optional `previous`, the `assumptions-register:` id of the revision it supersedes,
and `entries`. Each entry is keyed by the typed address of a declaration across the
22 domain declaration families (`sort`, `dimension`, `template`, `instantiation`,
`bridge`, `estimand`, `duration-convention`, `functional`, `identification-class`,
`design`, `selection-mechanism`, `procedure-kind`, `aggregation-rule`,
`assumption-kind`, `measurement`, `aspect`, `quantity-kind`, `unit`, `constant`,
`conversion`, `transformation` and `scope-relation`). Ordinary keys are `<kind>:<namespace>/<name>`;
estimand keys qualify their inner target as
`estimand:instantiation:<namespace>/<name>` or `estimand:bridge:<namespace>/<name>`.
Each entry has three non-empty prose strings (`collapses`, `licenses` and
`not_established`) plus a required `status` (`provisional` or `established`).
A `scope-relation` entry, including one for a retired relation, carries the relation's
endpoint definitions, intended universe, what identifies one case and occasion and how
unclassified cases count (`collapses`); the exact equality or proper-containment
consequence with its definitional justification, a properness counterexample for
`narrower`, and the defining source revision (`licenses`); and what it does not
establish, such as empirical validation, imported ontology closure or sibling
disjointness (`not_established`). The kernel checks shape and coverage, not the
adequacy of that prose. The register domain stays `science.assumptions-register.v2`.
The kind is part of the key, so a sort and a
dimension that share a local name have separate entries, and an instantiation and a
bridge sharing a name have distinct estimand entries. A `measurement` entry
names a sort declared as a key in the described contract's measurement table
(including an external referenced sort when that contract declares the row, or a key
whose list is empty). An `aspect` entry names a sort listed in
that contract's aspects table (empty aspect lists contribute no key). A declaration
contributed only by another activated pack does not qualify. A register's id is
`assumptions-register:` followed by the digest of its facet under
`science.assumptions-register.v2`, so a prose revision or status promotion is a new
record. The facet must be
exactly the canonical form of the register it decodes to (`register_from_projection`)
and the id must recompute
from it; `add` refuses any other as `MalformedRecord`, and `corpus_check` reports it
as `facet-payload-malformed`. Prose about a register goes in the record's `body`,
outside its identity. A register has no relations. The TypeScript side never reads
one.

`corpus_check` (and so both audits) reports a corpus's registers against the
profile's activated domain contracts; none of these refuses a write:

- `register-missing` (warning, on `corpus.yaml`): an activated domain contract that
  no register in the corpus describes.
- `register-stale` (warning, on the register): a chain head describes a pinned
  namespace at another identity. Chains follow `previous` links between held
  registers describing the same namespace. A register with no successor in
  that namespace is a head. Each register in a cycle unreachable from a head
  is also compared to the pin.
- `register-entry-unknown` (error, on the register): an entry key whose kind is not
  one of the 22 declaration families (its reader refuses such a register too), or, for a register
  describing the pinned identity, a key naming no declaration of that kind and target
  owned by that contract. A register describing another identity reports `register-stale`
  alone.
- `bridging-register-uncited` (warning, on the proposition): a spec targets a
  proposition whose operator is a bridge, and no cited register held in this
  corpus carries the entry `bridge:<operator>`. An entry for an instantiation or template of the same name does
  not count. The write door can resolve a cited register through a read mount, while
  this audit checks the corpus on its own.

A namespace whose manifest pin disagrees with the profile (`profile-mismatch`
reports it) has no pin to compare against, so it gets no `register-missing` or
`register-stale` finding and no declaration check of its registers' keys. The
kind-tag half of `register-entry-unknown` and `bridging-register-uncited` do not
read the pin and still run for it.

An `act-report` carries only its `act-report` facet and its identity stamp, and has
no relations. The facet's fields are `operation` (one of the operation kinds in
[writes.md](writes.md#operations)), `event_token`, `actor`, `observer`,
`instrument`, `opened_at`, `closed_at` and `entries`. Each entry records one member
act's subject and outcome; the `acquisition-set` entry's outcome is described under
[Acquisition logs](#acquisition-logs). An act report never feeds a belief.

### Declared standing at write boundaries

`standing.check_within_model` requires a held procedure whose declared kind has
`fills_within_model: true`. Proposition mint, import and corpus checks enforce it.
An assessment's declared route is checked against its held frozen spec, the target
claim and the run's complete `observes`/`reads` `(role, dataset)` input set.
Additional `transforms` lineage edges retain their existing input and lineage checks. An empirical route needs
an `observes` input of mode `observation` with empirical standing; simulation and
annotation confer none. A model route names exactly the claim's `within-model`
procedure, regardless of whether the run also observes data.

A calibrated-model route has no `within-model` claim role. Its model is the proxy's
source model procedure, its response target observable agrees with the proxy, and
its applicability is contained in the proxy's validity. The estimand carries the
proxy's transfer instance when needed and a calibration-transfer instance naming
the proxy in every case. Each basis assessment must currently be admitted and
eligible. Recursive eligibility uses one path and memo per captured view, follows
the frozen dependencies and checks their actual facets, runs, active verifications
and retractions; it fetches neither a spec nor observed data bytes. A changed basis
can invalidate a prediction without changing its frozen key.

Corpus diagnostics report `standing-unmet` or `standing-unresolved`. The empirical
route retains the existing `eligibility-*` diagnostics for missing observed inputs
or datasets without empirical standing. These write-time checks do not replace
the belief evaluator's admission checks.

### Measurement records

`measurement.Observable` holds a quantity kind, bearer sort and optional aspect
(`{sort, term}`); equality includes all three. `measurement.Measure` adds exactly
one unit or procedure-defined scale, a level of measurement, value type,
transformation and producing procedure. A ratio value requires ratio-level values;
a difference refuses nominal-level values. `check_measure` checks declared
observable terms, aspect-sort admission, the unit's quantity kind and the
transformation; a logarithm refuses ratio-level values. It does not validate an
aspect term against its sort's identifier class or establish the procedure's yield.
The latter is checked separately by `check_measure_procedure` and aptness.
`Measure.coordinates` exposes only quantity kind, unit or scale, value type and
transformation for conversion. Estimand measured bindings use this same `measurement.Measure` value.

The `procedure`, `referent_mapping`, `proxy_model` and `classification_rule`
modules provide frozen record values, canonical facet projections and stored-node
readers. Their addresses are `<kind>:<64 lowercase hex>`, derived from the complete
facet under `science.procedure.v1`, `science.referent-mapping.v1`,
`science.proxy-model.v1` and `science.classification-rule.v1`, respectively. Readers
check the exact field set, recompute the canonical facet and verify its address.
Optional fields are absent when unset. The four `stored` builders
(`procedure_node`, `referent_mapping_node`, `proxy_model_node`,
`classification_rule_node`) stamp the semantic identity; callers mint their nodes
through `add`.
Their readers are profile-free: they validate the canonical payload and id, while
the write door checks declarations and held dependencies. A malformed payload
raises `MalformedRecord` at the door and is reported by `corpus_check` as
`facet-payload-malformed` with its facet key. Prose in `body` is outside identity.

When minting a procedure, classification rule or proxy model, `check_observable`
requires each observable's quantity kind and bearer sort to be declared. If an
aspect is present, its sort must be declared and admitted for that quantity kind
in the `aspects` table. A bearer and quantity kind can pass these checks even if
their pair is absent from the `measurements` table. For pair admission, see
[binding aptness](#binding-aptness).

#### Procedure

A procedure includes its kind term, name, normative definition, distinct sorted
complete observables in `yields`, a required `validated_in` field, compatible
procedure ids, assessment evidence ids and parameters. It can carry a pinned implementation,
dataset/code inputs and an external definition mapping (`exact`, `narrower`,
`broader` or `contextual`). Its optional scale is either a range with low < high and
an orientation (`higher-is-more` or `higher-is-less`), making it an authority, or
`same_as`, naming another procedure's authority. Scale bounds and crosswalk
coefficients have exact finite decimal string projections under the shared
4096-digit and exponent budget; values with no exact supported projection refuse.
`validated_in` is a typed restriction map or the exact string `"unknown"`.
The tag means no established validation domain; it does not assert invalidity or
that validation has never occurred. An empty map asserts universal validation.
Missing values, null and other scalars refuse. Map projections and identities are
unchanged; the tag has distinct canonical bytes under `science.procedure.v1`.
Older readers refuse tagged procedures. Validation restrictions retain their
optional duration convention. The procedure kind must be declared, each yield
must pass the observable checks above, and
`inputs` must be present exactly when its kind declares `fills_within_model`.
A `same_as` id must name a held procedure that declares its own scale range.
Compatible-procedure and evidence ids are checked for shape, without requiring
those records to be held.

Known procedure-validation maps and proxy-validity scopes must pass
`type_restriction_map` under the writer's profile. Applicability dimensions need not apply to a particular operator.
A rule restriction, including each rule member of a union, must cite a held
classification rule whose classes sort matches the dimension's declared classes
sort. Its class terms must fit that sort's identifier class. The check reads the
rule's declaration without executing it.
A local convention that resolves to a qualified term changes the facet projection,
so the door refuses it as `MeasurementRecordRefused`: call `type_restriction_map`
before constructing the value, then build the record from that resolved scope.
The door never rewrites a covered facet or its id.

`measurement.check_measure_procedure` requires the measure's complete observable
in the procedure's yields, including its aspect. If the measure names a scale,
it must be the procedure's own authority or its `same_as` authority, and the
supplied authority record must resolve that address and declare a range. Failures
are `ProcedureYieldMismatch` and `ScaleAuthorityMismatch`.

#### Referent mapping

A referent mapping names source and target sorts, a string-valued reference,
cardinality, and optional aggregation term and members digest. Its `joins` check
accepts either direction. Both sorts and any aggregation rule must be declared
in the writer's compiled profile.

#### Classification rule

A classification rule names a classes sort, input observables, a normative
definition and optional external mapping, implementation and annotator. The door
requires a declared classes sort and checks each input observable as above.

#### Proxy model

A proxy model binds a source observable and procedure to either a target observable
or a procedure's scale. It carries validity restrictions and either an assumption
instance or a calibration with its calibrated observable, assessment ids and
permanent interpretation-rule identity strings. A calibration transfer assumption
is required exactly when an observable target differs from the calibrated
observable. For a scale target, it is required exactly when the calibrated
observable is absent from the held authority's complete set of yielded observables.

A crosswalk is required exactly for scale targets: it includes a linking population,
conversion and error. Both source and target procedures must be scale authorities.
An affine conversion projects `scale` and `offset`; a multiplicative conversion
projects `factor`. All coefficients and error values are decimal strings. Same
orientations require a strictly positive coefficient; opposite orientations require
a strictly negative affine coefficient. A multiplicative crosswalk between opposite
orientations is always refused (`CrosswalkSignRefused`, `crosswalk-sign`).

A calibration requires supported empirical assessments of an association functional
of arity two. One variable measures the calibrated observable with the proxy's
source procedure; the other measures that same observable with a nonmodel
procedure. The interpretation rule must be listed in the calibration's allowed
rules. Qualification reads the frozen assessed target, without fetching its spec.
Each assessment's applicability must be equal to or broader than the proxy's
validity over the union of dimensions. Narrower, overlapping, disjoint and unknown
comparisons refuse with `calibration-scope-overstated`. `qualify_calibration` takes
the caller's checked comparison as a required `scope_compare` keyword (both the
write door and standing pass a `ScopeReader`'s `compare`), so coverage by a declared
scope relation counts only after its selected context is checked; there is no
unchecked default. Quantifiers remain in
identity while this comparison uses geometric restrictions.

The source observable, any explicit target observable and any calibrated
observable must pass the observable checks above. The write door also checks
held source and scale-target procedures, typed validity restrictions, and
assumption particulars for bases and transfers. Profile and held-record failures
are `MeasurementRecordRefused` naming the record id and clause; the calibration
and crosswalk refusals above are subclasses.

`assumptions.AssumptionInstance` holds a declared assumption-kind term and canonical
string-valued particulars. `check_instance` requires each key the compiled kind
declares and permits additional keys, including a crosswalk's error.

#### Binding aptness

`aptness.check_aptness` checks a measured binding against its role sort, compiled
profile and held records. It requires the `measurements` table to admit the
source's bearer sort and quantity kind as a pair. It checks the pair of an
explicit proxy target when present. An unlisted pair raises
`MeasurementNotAdmitted`. After pair admission, the helper validates the
measure's observable and coordinates. The procedure must yield the complete
source observable before any scale-authority check. A bearer change requires a
proxy; a mapping alone refuses. A proxy must
match the source observable and procedure (or its `same_as` authority), target the
role's bearer sort, and cite a referent mapping joining the two bearer sorts in
either direction. A scale-target proxy cannot bridge a binding's bearer.

Before comparing scopes, aptness validates the input scope's rule restrictions
against the supplied held records. The input's rule ids are not added to the
returned dependency closure on account of that check. Validity is checked against
both the procedure's validation scope and any proxy's validity scope. Equal or
narrower scope adds nothing. Every other verdict adds
an instance of the activated `procedure-validity` or `proxy-validity` assumption
kind, with `record`, `co_scope` and comma-joined, sorted nonequal `dimensions`.
For a procedure tagged `"unknown"`, aptness always adds `procedure-validity`,
including for an unrestricted target, with `co_scope: unknown` and every target
scope dimension sorted and comma-joined (an empty string for an empty scope).
The immutable procedure named by `record` distinguishes an unestablished domain
from a known map whose restrictions could not be compared. The assumption
conditionally accepts the gap; it supplies no validation evidence.
Exactly one activated contract must declare the required kind by local name.
An assumption-based proxy also contributes its checked basis instance. Returned
assumptions are distinct and sorted by canonical projection.

Both validity comparisons go through a checked `scope_checks.ScopeReader`
(`aptness.validity_requirements` computes the scope-dependent part alone). When a
comparison selects [declared scope relations](contracts.md#typed-restrictions), the
reader strictly reads every rule in the selected components, intermediaries
included, follows their ordinary references, and requires each to be a
classification rule whose classes sort is the dimension's, with the declared class
inside that sort's identifier class. A missing, corrupt, wrong-kind or wrong-sort
rule refuses the use with `ScopeDependencyIneligible`, naming every failed rule,
before any assumption is suppressed; there is no fallback to a smaller graph or to
`unknown`. A disconnected relation's rules are neither read nor required to be held,
and a same-rule comparison reads none. The selected rules are checked, not frozen:
no relation context enters the returned dependency closure, `record_terms`,
`target_terms` or a stored assessment's frozen dependencies, so adding or retiring a
relation never changes a stored target's bytes, key or entries.

`target_validity.target_scope_requirements` rederives, under the current profile, the
validity assumptions an existing target's held procedure and proxy bodies and its
applicability now require, and reports those its frozen estimand does not carry.
Additional explicit assumptions remain allowed. `spec.freeze` refuses a target with
a missing requirement (`ScopeValidityIncompatible`, carrying the missing instances
with their particulars), and standing refuses it before any route-specific check
(`StandingRefused`, `scope-validity-incompatible`; a failed selected rule is
`scope-dependency-ineligible`). Requirements are compared with their exact
particulars, so any change to the active relation table can invalidate an earlier
waiver: retiring the sole proof behind it, or adding a relation that changes the
comparison verdict or the nonequal dimensions a required assumption names. Either
way the waiver stops being usable under the successor profile while the stored
target still decodes and replay under the original pin is unchanged. A newly authored
estimand gathers the now-required assumption normally.

`dependencies.dependency_closure` freezes the procedure, any cited mapping and
proxy, and every normative record they reference, once each and sorted by id.
Each entry pairs the id with its sorted contract terms. Typed structural walks
include nested observables and restrictions, classification rules, `same_as`
authorities and calibration assessments; prose, assumption particulars,
compatible-procedure ids, evidence ids and interpretation-rule identity strings
are not scanned. Registers contribute no terms or references. A calendar
restriction includes its convention, conversion, endpoint units and their
quantity kinds, resolved through the explicit compiled profile without a world
read. Ordinary interval units also contribute their quantity kinds. Unheld
references refuse, cycles refuse, and stored readers enforce canonical facets
and content addresses. While following a procedure or proxy scope, the closure
also checks that each cited rule has the dimension's classes sort and that the
class terms fit it. The unknown tag has no scope terms or rule dependencies; all
other procedure dependencies remain included. Calibration assessments require an explicit frozen-assessment callback. The walk
checks its facet digest against the held record, copies its consulted terms and
follows its complete frozen dependency set. Estimand authoring and spec freeze
use this walk; omitting the callback when an assessment is reached refuses.

#### Dependency eligibility

`eligibility.dependency_eligibility` judges requested ids once each against supplied
held records and a compiled profile. Procedures, mappings, classification rules
and registers must be held and unretracted. A procedure whose kind fills
`within-model` also needs observations holding every dataset and code digest in
its inputs. An assumption-based proxy needs only its own heldness and standing;
a calibration-based proxy additionally asks the supplied assessment-eligibility
callable about each assessment, reporting the first refusal in id order. Without
that callable calibration eligibility fails closed; assessment internals are not
judged by this helper. Reference-cycle members are locally ineligible, while an
ancestor outside the cycle retains its own local verdict.

`eligibility.closure_eligibility` separately judges every member of each requested
id's transitive closure. It reports `dependency-ineligible: <id>` for the first
ineligible member in id order, `not-held` when a member is absent, or `cycle` when
the closure cycles. This includes rules cited only inside procedure validation
or proxy validity, including unions. A rule scope with an invalid classes sort
or class term raises `MalformedRestriction`. Its `ClosureEligibility` result
pairs the requested verdicts with sorted, distinct `reads`: every id observed
by heldness or record reads, including attempted missing ids and members visited
before a `not-held` or `cycle` verdict. A later snapshot's retraction can change
eligibility while the frozen ids and terms remain unchanged. Eligibility is a snapshot judgment separate from the frozen target identity.

`eligibility.merge_scope_eligibility(intrinsic, scope)` combines an assessment's
intrinsic and current-profile scope results: an intrinsic failure is returned
unchanged with its reason and concerns, otherwise the scope result. An
`AssessmentEligibilityReader` given a `scope` callback runs it for every decoded
nested assessment, even one intrinsically ineligible, and records the merged
state under the assessment's identity in `states`.

#### Coordinate convertibility

`comparability.convert` classifies a map from side A's coordinates into side B's
and checks its admission by a `FunctionalProperties` certificate. It uses only
declared direct unit conversions, transformations and held scale crosswalks;
constant-mediated entries can join different quantity kinds. Affine coefficients
and inverse conversions are exact fractions; logarithms use a fixed 34-digit
Decimal context. Evaluated logarithmic coefficients stay Decimal even when the
result happens to be rational; structural zero and one remain exact fractions.
Declared logarithm bases reach the 34-digit logarithm operation without input
rounding, and inverse raw factors use the negated logarithm of their exact
finite reciprocal. Rounded Decimal coefficients never prove an identity map.
A response or independent-variable map requires matching value types. A ratio
refuses an offset; a difference drops it. The independently typed output route
below uses its own level coordinates instead of those response value types.

Response and independent-variable composition refuse with `transformation` when
either declaration has `invertible: false`. The same fixed transformation on
both sides under an identity raw map still gives identity directly.

Shape admission precedes the separate response-direction action. Independent
variable bindings admit identity alone. `output.typing="independent"` selects an
output parameter's own level coordinates, rather than a response-binding map:
its conversion bypasses the functional's response certificate and response flip.
A response-binding call still uses the certificate's full parameter intersection;
`binding="independent"` still enforces identity alone, regardless of output typing.
Monotone maps under positive raw scaling use the coordinates' shared admissible
raw domain, without asserting unprovided
sample values. Offset or negative raw maps need provable domain containment;
a logarithm against an affine transformation always needs that proof. Where the
declarations cannot determine a map, the result is `Unknown`.

`ComparabilitySnapshot` reads strict content-addressed records and consumes an
aggregate `ClosureEligibility` callback for each authority and crosswalk. Its
`reads` retains both direct and closure reads on acceptance and refusal. Distinct
crosswalk ids for a pair raise `AmbiguousCrosswalk`, even if their numerical maps
agree: callers must supply an unambiguous direct-crosswalk set. This helper does
not rank evidence. A crosswalk contributes a checked `proxy-validity` assumption
with its declared error; validity is `unknown` with its declared dimensions unless
empty (universal, hence `equal`). Coordinate convertibility is not synthesis
permission.

The admitted map yields output steps: a response difference takes its scale, a
response level its scale and nonzero shift, and a response log level a logarithmic
shift under a positive raw factor with identity transformations. An independent
output takes its own raw conversion as a level, regardless of response
transformations or the coordinate value type. A dimensionless output stays
invariant. A separate complement or negation applies once for a decreasing map
when its coefficient does not already carry the sign; independent outputs have
no response flip. Independent-variable bindings produce no output steps.

`apply_estimate` and `apply_interval` render steps under the 34-digit context;
interval endpoints exchange order for decreasing steps. `apply_standard_error`
uses the absolute estimate scale, and `apply_covariance` scales each parameter's
row and column; shifts, including logarithmic shifts, leave those uncertainty
scales unchanged. These actions follow the output estimate map: an invariant
dimensionless output leaves its uncertainty unchanged even under nonlinear
response coordinates. A reciprocal requires positive values and positive interval
bounds; its standard error and covariance require operands and return the
`NeedsOperands` sentinel. A functional marked `recompute` requires operands under
any nonidentity response map, while `none` marks uncertainty absent. A crosswalk
overrides either disposition with `not-carried: crosswalk`; its error is recorded,
never propagated by an undeclared formula.

Semantic comparison uses `apply_exact` and `compare_mapped` with exact fractions,
never rendered decimals. Rational scale, shift, flip and positive reciprocal
steps compare exactly. Any Decimal coefficient or logarithmic shift returns the
`Transcendental` sentinel, even when an evaluated logarithm happens to be rational;
comparison is then `undecidable`, as it is for `NeedsOperands`. These helpers do
not decide synthesis permission or apply level-order actions.

#### Assessed-target comparison

`target_comparison.AssessedProposition` combines a typed claim, its frozen
`AssessedTarget` and the interpretation rule. `convertibility` first checks form,
functional, named outputs and corresponding variable referents. Group levels must
match in order or be reversed; increments follow the functional's linear property.
Rule classes, event anchors, lag windows, enrichment universes and directed
association order are target meaning, checked before numerical conversion.

Conversions run from A into B. Law independent variables admit identity only,
before any output action; independent parameters use their own declared coordinates
once. The returned per-output `Convertible.steps` already compose response flips,
association-variable actions, group reversal and increment scaling. Existing
estimate, interval and standard-error application uses those final steps; joint
covariance uses one call with all final parameter maps. The wrapper maps no payload
itself and stores no verdict. Crosswalk errors remain recorded assumptions, with
uncertainty marked `not-carried: crosswalk`.

`synthesis` then checks target observables and eligible observable proxies,
procedure identity, declared compatibility or the corresponding variable's consumed
crosswalk, control, co-scope, mapped references, interpretation rule and standing.
Partially covered proxy validity and unequal overlapping scopes add named
assumptions. Consumed crosswalk validity is checked against both targets and its
recorded error is retained; disjoint cover refuses and undecidable cover remains
unknown. Disjoint target scope also refuses. An eligible fully covering proxy can establish
an observable bridge even when another candidate is undecidable. A binding's own
proxy is checked for current eligibility too. Reference equality uses exact
fractions and endpoint order, returning unknown when a logarithmic or other
non-rational comparison cannot be proved. Equal rendered decimals never prove it.

The results are `TargetConvertible`, `TargetNotConvertible`, `TargetUnknown`,
`Permitted`, `PermittedUnder` or `SynthesisRefused`, each with a fixed `kind` and the
explicit snapshot identity. Assumptions are the canonical union of authored and
consulted instances. These pure comparisons neither pool estimates nor authorize
pooling across standing classes. The observable-proxy candidate callable and all
record/eligibility reads come from the supplied `ComparabilitySnapshot`.

## Exposure events and reservation assignments

Two world kinds record what has been seen of a question and how its data is held
back. Both are content-addressed, append-only and governed (`science.exposure-event.v1`
and `science.reservation-assignment.v1`). `beliefs.reservation` holds their value
types, unit grammar and shared refusal functions; `stored.exposure_event_value` and
`stored.reservation_assignment_value` read a stored record whole. Neither kind
feeds a belief.

### Units

A unit is one of three shapes, and a list of units holds one shape only:

- a term unit, `{sort, term}`: `sort` is `<namespace>/<name>`, each half starting
  with a lowercase letter (`[a-z][a-z0-9-]*`), and `term` a non-empty string. The
  sort must be declared in the compiled profile;
- an interval unit, `{start, end}`: each end is a whole-second UTC timestamp
  (`YYYY-MM-DDTHH:MM:SSZ`) or the word `open`. The two ends cannot both be `open`, and a
  closed interval starts strictly before it ends;
- a record unit, `{record}`: a `source:` or `dataset:` reference, the kinds an
  exposure event's `subjects` admit. It names data a program identifies by a world
  record rather than by a sort of its own.

Units sort by shape, then by sort and term, by start and end with an open start
first and an open end last, or by the reference as written. A list of units is sorted
and has no repeats.

A record unit's identity is its record's live address: a reference written as one of
a source's `deprecated_ids` and one written as its live address name the same unit.
Wherever a caller supplies a resolution (`Canonical`, the live address a reference
resolves to), the derived group changes compare record units that way (below), so a
successor that respells a unit after its source was corrected changes nothing.
`record_unit_refs(value)` returns the references an event's or assignment's record
units name. No edge carries them, so a walk that follows references reads them from
the facet: publication closure does.

### Exposure events

An `exposure-event` facet records one look at, or one piece of knowledge about,
some data. Its fields are:

- `channel`: `read` or `knowledge`. `subjects` is non-empty exactly when the channel
  is `read`; each subject is a `dataset:` or `source:` reference, sorted and
  distinct;
- `units`: the units exposed (a list that may be empty);
- `effect`: `exposing` or `non-exposing`;
- `class`: a non-empty string naming the kind of exposure;
- `bound` (optional): a mapping from a non-empty name to a `sha256:` or `sha256-tree:` digest;
- `account`: a non-empty string telling what happened;
- `observer` and `recorded_by`: actors, in the form the permit accepts;
- `observed_at`: when the look happened, in one of two canonical spellings kept
  exactly as written: a whole-second UTC timestamp (`YYYY-MM-DDTHH:MM:SSZ`), or a
  UTC day (`YYYY-MM-DD`, a valid Gregorian date in years 0001–9999) for a look
  known only to have happened sometime that UTC day. Partial dates, offsets and
  non-ASCII digits are refused. The spellings are disjoint: a day and midnight on
  that day are different events with different ids, and a midnight timestamp
  still states that exact second. Interval endpoints and an assignment's
  `assigned_at` stay whole-second timestamps;
- `propositions`: `proposition:` references, sorted and distinct;
- `evidence` (optional): sorted, distinct `<scheme>:<rest>` tokens. A token whose
  scheme names a world kind other than `act-report`, `run` or `holdings-observation`
  is refused.

The record's id is `exposure-event:` followed by the digest of its facet under
`science.exposure-event.v1`, so the same look recorded twice is one record. Its
edges mirror the facet: an `exposes` edge for each subject, a `concerns` edge for
each proposition, and an `attested-by` edge for each evidence token whose scheme is
`act-report`, `run` or `holdings-observation`. External evidence tokens (non-world
schemes) stay in the facet alone.

### Reservation assignments

A `reservation-assignment` facet partitions units into groups under a named rule,
as one link of a chain. Its fields are:

- `chain`: a name matching `[a-z][a-z0-9-]*`;
- `rule`: `{name, version}`, both non-empty strings;
- `inputs`: a non-empty mapping from name to a `sha256:` or `sha256-tree:` digest;
- `events`: `exposure-event:` references, sorted and distinct, one `considers` edge
  each;
- `scope` (optional): a `proposition:` reference, with a `concerns` edge. An
  assignment without `scope` is program-level;
- `applies` (optional): a `reservation-assignment:` reference, with an `applies`
  edge. Admitted only when `scope` is present; an unscoped assignment carrying
  `applies` is refused;
- `groups`: at least one group, each `{units, role, label?, basis?}`. `units` is a
  non-empty unit list. `role` is `open`, `reserved`, `unresolved` or `withheld`.
  `label` is a non-empty string and `basis` a `sha256:` digest (never
  `sha256-tree:`);
- `predecessor` (optional): a `reservation-assignment:` reference;
- `evidence` (optional): sorted, distinct `<scheme>:<rest>` tokens. Those with the
  scheme `exposure-event` also get an `evidenced-by` edge; a token whose scheme
  names any other world kind is refused;
- `flagged` (optional): sorted, distinct `assessment:` references, one `flags` edge
  each. Absent means no suspension was reported, and an empty list means a
  suspension was reported and no assessment was made;
- `account` (optional): a non-empty string;
- `participants` (optional): sorted, distinct actors;
- `prior_runs` (optional): sorted, distinct `<scheme>:<rest>` tokens. Those with
  the scheme `run` also get a `reports` edge; a token whose scheme names any other
  world kind is refused;
- `assigned_at`: a whole-second UTC timestamp, and `assigned_by`: an actor.

Groups are sorted by their first unit. Across all groups the units have one shape,
no unit sits in two groups, and interval units do not overlap (they may touch). The
reader compares units as written; the boundary, an import and the audit also compare
record units by the record they resolve to, so two spellings of one corrected source
are one unit (`assignment-unit-duplicated`). A
record whose intervals overlap, whose `applies` is set without `scope`, or whose
`evidence` or `prior_runs` names a world kind the slot does not admit is refused by
the reader, so it reads as `facet-payload-malformed` and has no separate audit code. The id is
`reservation-assignment:` followed by the digest of the facet under
`science.reservation-assignment.v1`. A successor also carries one `supersedes` edge
to its `predecessor`; a chain root carries none.

### Chains and derived changes

A chain is the records sharing `chain` and `scope`; it is linear, with one root and
one head. `beliefs.reservation.assignment_head(view, chain, *, scope=None)` returns
the head, or None when the chain has no record, and raises `ChainAmbiguous` for two
roots or two heads rather than choose one (or `MalformedRecord` when a stored
assignment in the view is malformed).

A successor's group changes are derived at read time, never stored.
`assignment_changes_of(view, ref, *, canonical=None)` returns them (empty for a root),
and `assignment_changes(predecessor, successor, *, canonical=None)` derives them from two
values. Groups are matched by their first unit, looked up among all of the other
record's units; with `canonical`, record units compare by their live addresses and a
group's units compare as a set, so a respelling that moves another unit to a group's
first place still finds it:

- a predecessor group whose first unit sits in no successor group is `absent`;
- a predecessor group whose first unit sits in a successor group that is not equal
  to it (any field of the group) is `changed`;
- a successor group whose first unit sits in no predecessor group is `added`.

A change is suspended when it is `absent` or `changed` and the predecessor group's
role was `reserved`. An `added` group is never suspended.

### Write rules

`add` mints a chain root or an exposure event; for a reservation assignment, a record
naming a predecessor, or carrying a `supersedes` edge, is refused there
(`FamilyKindUnsupported`).
`supersede` mints a successor: its facet's `predecessor` must name the record
superseded, and the adapter authors the `supersedes` edge, so the caller supplies
none. `revise` changes prose only (title, body, `display`) and refuses anything else
(`ReviseOutsideAllowlist`). `delete` refuses both kinds (`DeletionKindExcluded`),
and neither kind can be a coreference endpoint. `move` and `consolidate` carry them: `move` keeps
their edges in facet order, and `consolidate` writes the merged record's edges
sorted, which the set comparison below accepts.

The write boundary decodes the facet (a facet its reader refuses is
`MalformedRecord`) and then refuses with `ReservationRefused`, whose `code` is one
of the following, in this order. Edges are compared with the facet's as a
duplicate-free set, so order is free and a missing, extra or doubled edge is not.

- An event: `exposure-edge-mismatch`; `exposure-ref-unresolved` (a subject,
  proposition, kernel evidence reference or record unit that resolves to no record,
  or to a record of the wrong kind; or, on a fresh write, a record unit naming a
  deprecated address, whose detail names the live one); `exposure-unit-sort-undeclared`.
- An assignment's own record: `assignment-edge-mismatch` (including a successor
  without exactly one `supersedes` edge to its predecessor, and a root with one);
  `assignment-ref-unresolved` (an event, an `exposure-event:` entry of `evidence`,
  a `flagged` assessment, a `run:` entry of `prior_runs`, `scope`, `applies` or
  `predecessor`, or a record unit, that resolves to no record or the wrong kind; or,
  on a fresh write, a record unit naming a deprecated address, whose detail names the
  live one); `assignment-unit-duplicated` (two record units, in two groups or one,
  resolve to one record); `assignment-applies-scoped` (`applies` names a scoped
  assignment); `assignment-unit-sort-undeclared`.
- Its chain, judged over the write root (or an import's union), never a read mount:
  `assignment-root-exists` (a second root for the same `chain` and `scope`) and
  `assignment-superseded` (the predecessor already has a successor).
- Its succession, against the predecessor: `assignment-scope-mismatch` (a different
  chain, scope or unit shape); `assignment-unchanged` (the facet with `predecessor`,
  `assigned_at` and `assigned_by` removed equals the predecessor's); `assignment-changes-without-evidence` (any derived change, an
  addition included, and no `evidence`); `assignment-suspension-unflagged` (a
  suspended group and no `flagged` list); `assignment-flagged-without-suspension`
  (`flagged` present and no suspension, a root's included).

Record units are checked by when the check runs. A fresh write (`add`, `supersede`)
names each record unit by its record's live address. An import, `move` and
`consolidate` judge under provenance and accept a deprecated address that still
resolves through the view's address map, since a record cannot say whether its address
was live when it was written; the succession checks resolve the units of both
assignments in every one of these paths.

Last, `recorded_by` (an event) or `assigned_by` (an assignment) must equal the bound
actor (`ActorMismatch` otherwise); import, `move` and `consolidate` keep the actor as
written.

### Audit

`audit_corpus` and `audit_world` recompute the same checks over stored records and
report them as findings, with these codes (all in `WORLD_AUDIT_CODES`):
`exposure-edge-mismatch`, `exposure-ref-unresolved`, `exposure-unit-sort-undeclared`,
`assignment-edge-mismatch`, `assignment-ref-unresolved`, `assignment-unit-duplicated`,
`assignment-applies-scoped`, `assignment-unit-sort-undeclared`, `assignment-fork`, `assignment-scope-mismatch`,
`assignment-changes-without-evidence`, `assignment-suspension-unflagged`,
`assignment-flagged-without-suspension` and `assignment-unchanged`. The audit judges
record units as an import does: a deprecated address that still resolves is accepted,
so a stale address written around the boundary is not detectable here.

`assignment-fork` reports the two chain conditions above (two successors of one
predecessor, or two roots of one chain and scope); `add`, `supersede` and `import`
refuse both, so only a raw write (one made around the boundary) can produce it, and
the finding names the later record by id. A record whose reader refuses it is
`facet-payload-malformed`. A reference recorded in a corpus not held here, or one
that is itself unreadable, is a neighbour's fault: the check is reported unchecked
rather than failed, and the succession checks need a readable predecessor. The
bound-actor rule is a write-time check and is not repeated.

### Reading them

Three module functions in `beliefs.reservation` read the kinds through any view with
`iter_stored` and `get` (they are not `ReadView` methods):

- `exposure_events(view, *, subject=None, proposition=None)` returns every stored
  event matching each of `subject` and `proposition` that is given, ordered by
  the stored `observed_at` spelling then id. A UTC day therefore lists ahead of
  that day's timestamps; the order does not show that the day's look preceded
  them. A malformed event raises `MalformedRecord` instead of being skipped, since
  skipping would understate exposure;
- `assignment_head(view, chain, *, scope=None)`, above;
- `assignment_changes_of(view, ref)`, above.

`observed_at_bounds(observed_at)` gives the earliest and latest whole UTC seconds
an `observed_at` admits: an exact timestamp twice, a UTC day its `T00:00:00Z` and
`T23:59:59Z`. A look definitely preceded an instant when its latest second is
strictly earlier, and possibly preceded it when its earliest second is; exact
timestamps compare as themselves.

### Publication

Publication closure follows each kind's world edges. A reservation assignment's
`supersedes` edge counts too, so a published successor carries its predecessor
chain, and a selection that lacks the chain is refused (`closure-incomplete`); the
`supersedes` edges of other kinds stay outside closure. See
[writes.md](writes.md#publication).

## Beliefs

A belief is not a record. `evaluate` and `evaluate_traced` require a proposition,
an assessed-proposition `key`, explicit `DependencyEvidence` and an exact
`PolicyBinding` (a rule identity and an implementation identity). They evaluate
only that pair and return one of three answers:

- `Belief(value, belief_input_digest, policy_binding, overlap, acceptance=None)`, whose value is an
  integer; the shipped policy is `science.belief.v1`;
- `NoBelief(reason)`, where the reason is one of `unavailable-policy-unheld`,
  `unavailable-fixtures-unheld`, `unavailable-input-unheld`,
  `unavailable-corpus-absent`, `no-eligible-assessment` and
  `no-directional-outcome`;
- `Refused(reason)`.

A belief's input digest covers the contracts its derivation consulted, each as
`(namespace, identity)`: the base contract always, and a domain contract only when
the derivation read something it declares. A claim reads its operator's contract
(and a bridge's template's), the contract of every instantiation admitting it,
retired ones included, each role referent's sort's contract (`within-model`
included), and each qualifier's dimension's and restriction sort's contracts. An
assessment's complete target reads its operator and template, admitting estimand
declarations when its claim is available, all measured bindings and output units,
functional, control, assumptions and applicability vocabulary. Calendar scope
reads its named convention, conversion and both endpoint units. Transitive frozen
dependency terms include authority validation units, procedure kinds and
calibration target terms. `assessed_target_contracts` walks these values without
opening a corpus; `consulted_contracts(targets=...)` pairs each target with its
proposition's claim. A target naming a different claim or not admitted for that
claim raises `MalformedRecord`. A read domain
facet reads its namespace. Every consulted namespace must be pinned by the closure's
corpora to one identity, the profile's; otherwise the answer is `Refused`.

When a matched or nested target's comparisons select [declared scope
relations](contracts.md#typed-restrictions), each selected relation's owner, its
dimension's and endpoint sorts' owners, and the namespaces of every selected rule's
body-derived terms are consulted too; a relation disconnected from every compared
operand consults nothing, so activating it changes no digest.

Capture also records each target's current-profile scope state. Each matched
assessment's state is stored under its `AssessmentValue.identity()` in
`DependencyEvidence.closure.verdicts` (beside the dependency rows keyed by stored
references): `Eligible`, `Ineligible("scope-validity-incompatible", <missing
assumption projections>)` when its frozen estimand lacks a validity assumption its
scope now requires, `Ineligible("scope-dependency-ineligible", <failed rule ids>)`
when a selected scope rule is missing, retracted or otherwise ineligible, or
`Ineligible("dependency-ineligible", (<id>,))` when its procedure or proxy body
cannot be read. Nested assessments store their merged state, and every selected rule
root stores its closure state, with its attempted reads. Admission then refuses an
assessment whose state is ineligible, after its existing checks and with that reason
as the refusal prefix; the assessment is filtered and its key can end with
`NoBelief("no-eligible-assessment")` while every other key is unaffected, and pairs
involving that key report `TargetUnknown`. Replay under the original profile pin
keeps the original result; the stored target's bytes and key never change.

`evaluate` first recomputes every required scope check from the supplied targets
and typed bodies (`evidence.scope_evidence`). A missing state, selected body or
attempted read, or a recorded scope reason that disagrees with the recomputation,
raises `ScopeEvidenceIncomplete` (a `MalformedRecord`, `scope-evidence-incomplete`).
A selected owner whose pin is missing, or pinned differently across corpora, is a
consultation failure instead: the answer is
`Refused("consulted-contracts-disagree: …")`; one pinned at another identity than
the profile's is `Refused("profile-pin-mismatch: …")`. An accurately recorded stale
or failed-read state is a valid ineligible input, not malformed evidence: a missing body is admitted only for
an explicitly failed read with its attempted read and ineligible state. A nested
assessment's recorded intrinsic failure may stand beside a computed scope failure.

`evaluation.claim_view` captures standing, records and acceptance once, evaluates
all sorted keys separately and reports conversion and synthesis for each pair.
Pair lookups use the same capture but stay outside the individual belief closures:
each pair owns its own reader, so no pair's reads reach a keyed closure or another
pair. Every scope comparison in convertibility and synthesis (observable proxies
consulted as candidates, crosswalk validity and target applicability) is the pair
snapshot's checked `ComparabilitySnapshot.compare_scope`; a selected scope rule that
is missing, retracted or otherwise ineligible makes the synthesis
`TargetNotConvertible("dependency ineligible")`, never an unknown success or a
waived assumption. An observable-proxy candidate whose checked comparison fails is
skipped like an ineligible proxy (its comparison stays in the pair's evidence), so
the outcome never depends on candidate order; when no candidate remains because of
such failures, the result is again dependency-ineligible. Each started pair carries `PairVerdict.evidence`, a transient
`PairEvidence` holding its own reads, eligibility states, typed bodies, both
compared assessments, scoped retractions, read trace and consulted pins (including
pair-only relation owners and selected rule terms); `None` means the comparison
never started. A pair whose consulted context is unpinned or disagrees is reported
`TargetUnknown` with no permission.
An ambiguous direct crosswalk or malformed comparison proxy yields an unknown
pair verdict while preserving the keyed answers. A malformed selected verification
refuses only its key; a sibling's verification or its retraction never enters that
key's closure. Malformed frozen
normative dependencies remain ineligible, with their attempted reads declared;
comparisons requiring those dependencies are unknown.
`evaluate_over` and its traced counterpart project this result: zero keys keep the
empty evaluation, one key forwards its exact trace, and several keys refuse with
`multiple-assessed-propositions: use claim_view` and admission `NotReached`.
Composite member identification uses this same trace.

`gather` requires a key and supplied observations. It reads the selected
assessments' runs and datasets, relevant dataset comparisons and frozen
dependencies, including calibrations under other keys or claims. Attempted missing dependency references
are declared. The `science.belief-input.v2` closure includes the key, sorted frozen
dependencies, assessment facet digests, eligibility states, recursive calibration
runs and verifications, and relevant retractions. Discovery refuses contradictory
facets for one assessment identity before any run or dependency read. A local
`ReadView.captured()` freezes records and indexed resolution for replay.

An assessment counts only when it is admitted. Every route requires the matching
run, every run input held, an admitted verification state and eligible frozen
dependencies. The empirical route additionally requires an `observes` input.
Model routes require the declared model procedure and each input digest held;
calibrated models also require their calibration assessments eligible. A `supported` assessment counts `+1`, a `refuted` one `-1`, and an
`inconclusive` one `0`.

### Dataset comparisons and belief receipts

A `dataset-overlap` assertion compares two exact dataset revisions at one
unit. A shared measurement alone does not establish which participants
overlap. Evidence applies to the whole datasets. No roster, publication or
file digest supplies a comparison implicitly.

A captured read asks the acceptance policy once per holder and assertion
address. It first checks the ordinary closure's contract pins and the
availability of the bound policy. After admission it searches across the
datasets inspected on opposite sides of each directional assessment pair.
An empirical ancestor can match. A model alone contributes no dataset
pair. A calibrated model can match through its empirical calibration.
An absent covered corpus gives `unavailable-corpus-absent`. A local run
outside the corpus raises `InputOutsideCorpus` in `gather`.

A broken route refuses each key needing a search. A malformed payload
with a valid route refuses only matching keys. Selected comparisons,
including withdrawn ones, require both exact declarations. The second
contract walk adds all accepted assertion holders and all captured
endpoint holders to the original set. A pure caller supplies
`OverlapInputs(searched, rows, endpoint_holders)` explicitly, even on
a miss. Inconsistent evidence raises `malformed-overlap-input` through
`MalformedRecord`. Corpus evaluation reports a keyed `malformed-input`
refusal. Late disagreements retain their contract refusal and admitted
identities in `ClaimView.admissions`. This map has exactly the evaluated keys.
`NotReached` means admission never ran. `Reached` records the admitted ids,
including inconclusive assessments. Only directional assessments contribute
vertices. No refusal carries a digest.

Positive assertions add dependency edges. A conflict with disjoint
evidence for the same unit and endpoints prevents certification.
Neither disjoint evidence nor withdrawal cancels a lineage dependency.
Only exact upheld retractions withdraw an assertion. Comparisons do
not propagate from A–B and B–C to A–C. `Belief.overlap` explains every
matched pair, including its original certification, effective state,
witnesses, conflict flags and active or withdrawn rows.

On a match, `science.belief-input.v2` adds an `overlap` member with rule
`science.dataset-overlap.v1` and rows ordered by assertion id. Each row
contains the id, facet, accepted holders, direct retraction ids and
derived status. The retraction member covers counters and scoped history.
A miss adds no member. Neither the search list nor endpoint holders enter
these rows. Raw byte observations stay outside the projection, but
empirical heldness can change the selected rows. Two independent supports
give +2. Holding a third observation can select evidence joining the first
and third supports, again giving +2 with a different digest.

## Encoding and parity

`ts/` is a second implementation of `science.identity.v1`, `π_claim` and `I_claim`,
together with the claim typing those require. `fixtures/` is the parity corpus that
both test suites read and neither writes:

- `fixtures/identity-v1.json` holds encoding vectors (value, canonical bytes,
  digest);
- `fixtures/claim-identity-v2.json` holds claims built from their components under
  the base contract and `fixtures/contracts/testing.yaml`, with their projections,
  canonical bytes and `science.claim.v2` digests;
- `fixtures/general-claim-identity-v2.json` holds the companion claim vectors under
  the shipped `general` contract and `fixtures/contracts/general-consumer.yaml`,
  with their projections, canonical bytes and `science.claim.v2` digests.

The TypeScript side computes contract content identity and checks additive
succession against an explicit predecessor. It computes no compiled profile
identity. `buildClaim` enforces the same claim-authoring retirement rules as
Python; `validateClaim` shares structural validation while accepting retired
declarations. Both produce the same canonical claim identity for accepted parts.
`fixtures/retirement.json` supplies shared retirement decisions and historical
identity vectors. Neither TypeScript constructor resolves membership.

Only the Python side resolves referents. A binding-check receipt's identity is a
digest under `science.receipt.v2` of the claim identity, the snapshot identity and
the outcomes keyed by their position labels (`role:<name>`, `role:<name>[<i>]`,
`restriction:<dimension>`); the receipt is a diagnostic and is never stored.

## What decoding rejects

- `science.identity.v1` text whose re-encoding differs from its bytes: this covers
  malformed UTF-8 or JSON, `NaN` and `Infinity`, keys out of order or duplicated,
  and non-canonical numbers (`CanonicalTextRefused`).
- A stored claim facet with missing or extra fields, `roles` or `qualifiers` that
  is not a mapping, a role that is neither a `{sort, term}` referent nor a list of
  `{sort, term, coefficient}` members (a member without `coefficient`, or with one
  that is not an integer, included), a role whose shape is not its declared
  arity's, or a referent or qualifier with a missing or unknown field
  (`MalformedWireClaim`). A coefficient below 1 is `CoefficientRefused`.
- A claim that breaks a typing rule (`RoleRefused`, `UntypedReferent`,
  `CoefficientRefused`, `DuplicateMember`, `UndeclaredSort`,
  `IdentifierClassMismatch`, `WithinModelRefused`, `UninstantiatedTemplate`,
  `DimensionNotClaimSide`, `UndeclaredDimension`, `UnknownQuantifier`,
  `RestrictionSortMismatch`, `FormRefused`, `PolarityRefused`,
  `InadmissibleLayer`).
- A claim whose referent was checked against a vocabulary the decoder holds and is
  not in it (`UnboundReferent`). Decoding a claim does not refuse retired
  identifiers; authoring a new one does (`WithdrawnFromAuthoring`).
- A stored estimand or applicability that does not restore against the profile
  (`MalformedWireEstimand`, `MalformedRecord`).
- An exposure event or reservation assignment whose fields break a value rule (such
  as overlapping intervals, `applies` without `scope`, or a disallowed world-kind
  scheme in `evidence` or `prior_runs`), whose stored facet is not the canonical
  form of the value it decodes to (for example an empty `evidence` or `bound`
  written out), or whose id does not recompute from the facet (`MalformedRecord`).
- A source assertion whose facet has missing or unexpected fields, a
  non-canonical form (such as `attributed_to: null`), non-NFC or
  non-`science.identity.v1`-encodable text, an `extent` outside
  `full`/`abstract`, a `sign` outside `asserts`/`denies`/`hypothesizes`, an
  invalid `sha256`, actor or `source:`/`proposition:` reference, zero or more
  than one `anchored_in` edge, an `anchored_in` source mismatch, or an id that
  does not recompute from `read` and `bears_on` (`MalformedRecord`; the `Bearing`
  constructor raises `SignatureRefused` for an out-of-set string `sign`).


### Standing sources for independence

`evidence.DependencyEvidence` contains immutable copies of the dependency records,
assessments, runs and eligibility captured by its caller. The pure
`belief.standing_roots` reads only that supplied evidence. Empirical roots are the
run's observes dataset addresses. Model roots are the model procedure id plus every
code and dataset digest in its declared inputs. Calibrated-model roots also include
each calibration assessment's own roots, even under another claim. Repeating one
model therefore shares a source. Missing calibration records or model inputs refuse.

`lineage.certify` reports `not-certified` with `no-roots` whenever either side is
empty; an empty source set cannot establish independence. Its existing lineage and
absence findings remain present.


## Corpus domain re-pinning

A [re-pin](writes.md#re-pinning-a-domain) changes one immediate same-base domain
pin without rewriting stored records, their ids, uids or semantic-identity stamps.
It preserves corpus identity and existing world admission. The engine records
pre/post manifest content digests, not old manifest text, actor or wall-clock time;
an admission-time manifest is not a history of intermediate re-pins.

Published epochs and previously recorded results remain immutable. Opening an old
epoch again captures live manifests and reports drift; it does not reconstruct the
old scientific context. Evaluation supplied with those captured pins must agree
with the selected profile. A new evaluation uses the successor identity when its
domain is consulted; an activated but unconsulted domain is not added merely for
being activated. A new epoch can be built without readmitting the corpus.

Re-pinning does not update assumptions registers. A held chain head describing the
predecessor is stale until a current successor register is separately admitted;
existing specs may still cite the predecessor. The audit checks missing namespaces
and stale chain heads, not universal exact-pin coverage or scientific equivalence.
Typed claim constructors enforce retirement; generic corpus writes gain no blanket
retirement guard, and existing non-claim retirement rules remain in force.

## Science base transition

The [offline transition](writes.md#offline-base-transition) changes only the
Science pin of each live v6 manifest and appends ordinary corpus transaction
history. Corpus IDs, fork provenance, domain and coordination pins, registry
admissions, record bytes, IDs, UIDs and retired addresses remain intact. The
manifest participates in corpus state. The target profile and consulted base
change, so belief inputs can change without editing records. Existing epochs
remain about their old captures and may report drift. Build separately when a
current epoch is needed. Retain old software and evidence for historical reads.

Qualification reads each stored record, decodes even uncited run closures,
checks address and coordination histories across holders and audits each target
with no derivation evidence. Only missing-register warnings for activated
domains pass. This neither repairs registers nor proves recomputation or
scientific equivalence.
