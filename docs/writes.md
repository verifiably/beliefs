# Writes

Type: protocol; document types 1. Currently unversioned. This document describes
how a write reaches a corpus: the authority a writer is bound to, an ordinary write,
the attended writer session and its ledger, operations and their act reports,
verification and publication. It then covers what is refused and how an
interrupted write recovers. The records being written are described in
[records.md](records.md), and the contracts that type them in
[contracts.md](contracts.md).

## Participants

- **Caller.** A library user, or the `science` layer acting for a person or an
  agent. A caller never supplies an actor on a call.
- **Authority.** A write permit together with an actor, bound once when a writer
  is constructed.
- **Writer.** A `CorpusWriter`, bound to one corpus root, one authority and one
  compiled profile.
- **Engine.** The certified `atoms` engine. `beliefs.root` is the only module that
  imports it, and every write to a corpus root goes through it.
- **Session.** A `WriterSession`, which writes one corpus root and records every
  step in its ledger.
- **Recipient.** A world that admits a published corpus.

## Authority and permits

A `WritePermit` has two closed sets: the record kinds a holder may write, and the
act families it may perform. The families are `corpus-write`, `run`, `holdings`,
`registry`, `epoch`, `lifecycle` and `publish`. An `Authority` binds a permit to an
actor, which must be a non-empty string that `science.identity.v1` can encode.

Every write entry point calls `authority.require(family, kinds)` before its first
effect. If the family or any kind falls outside the permit, the call raises
`PermitExceeded` and writes nothing. A kind outside the kernel and coordination
inventory is admitted only by an `ungoverned` permit, and only for `corpus-write`.
`WritePermit.full()` is the full permit. The read door, `open_world_read`, binds
the empty permit, so every act through it is refused. Opening this door and
reading an epoch may settle an interrupted world transaction.

Use `open_world_detached(config)` for callers whose reads must preserve pending
recovery. It binds the same empty permit. Registry, status and epoch reads
recheck the world mirror and genesis under the existing engine lock and hold
the lock while reading the world files. A busy lock, an unreadable chain or
an unsettled registration refuses the observation. A missing current pointer
means the world has no current epoch. A malformed pointer or a pointer to a
missing epoch makes that observation unavailable. An already-open reader
makes the check again on its next read. The operator can still recover the
world through the ordinary read door.

## Opening a corpus

1. `init_corpus_root(root, authority=...)` requires `lifecycle` and
   [registers](glossary.md#registration) the root with the engine. A root must be
   registered explicitly; a write against an unregistered root is refused.
2. `open_corpus(root, authority=..., profile=...)` returns a writer. The profile's
   base contract must be the one the runtime ships. The root does not need a
   manifest yet.
3. `writer.adopt_manifest(profile=pins)` requires `lifecycle` and writes
   `corpus.yaml` with a fresh corpus id. It refuses when a manifest is already
   present, or when the pins it is given disagree with the writer's profile.

## Forking roots

`fork_corpus` builds a new writable corpus with a new identity and a chain
baseline over the copied corpus surface. Its manifest and genesis retain
the parent facts. Each fork act refuses a pending fork of the other kind
before resuming the destination.

`fork_store` builds a new writable store with a new identity and a chain
baseline over the copied store surface. The engine pins the source head and
checks the same snapshot it uses to build the child's baseline over the copied
files and symlinks, excluding dot-prefixed components. This includes objects
placed before the first snapshot even when placement leaves the head unchanged. Under
`objects/trees/sha256/` the snapshot must contain exactly the file and
symlink states held at that head, including their modes where applicable.
A missing, additional or changed record refuses the fork. Each fork act
refuses a pending fork of the other kind before resuming the destination.

A store fork resumed before its snapshot exists takes and checks the snapshot
against the retained head and required states. It needs the source until the
destination holds the bytes and evidence required to finish. A pending store
fork must retain both the snapshot check and the snapshot-derived baseline.
For an incompatible pending request, finish it with the version that began
it, or discard its destination and metadata root and start a new fork.

## Re-pinning a domain

`writer.repin_domain(predecessor=old, successor=new, profile=target)` requires
`lifecycle` authority. The writer holds the old profile; the arguments are parsed
domain contracts and a compiled target profile. It permits one immediate successor
in an already activated domain, on the same base, preserving all other pins and
every existing facet declaration's full projection. It refuses coordination,
namespace activation/removal, jumps, changed facets and unsupported manifests.
New facet keys are allowed. Scientific equivalence of changed prose still requires
review before choosing a successor for a real corpus.

Pure argument checks run before I/O. Under the raw root lock, an explicit recovery
callback settles pending engine work **before** the regular, non-symlink
`corpus.yaml` is read and checked against the old profile. The replacement checks
the SHA-256 digest of those exact bytes. Epoch capture cannot overlap the lock.
The call preserves corpus identity and fork provenance and changes no stored record
or register. Reopen with the target profile afterward; old writers and ports refuse.

After a lost reply, retrying the same call first recovers. Settled old pins allow
the replacement; settled target pins raise `ContractMismatch`, after which inspect
the manifest explicitly. An unrelated settled state also refuses. This is not an
idempotent request protocol, and recovery refusal never proves completion. A root
without a recovery callback raises `RepinRefused`; portable test doubles must
provide an explicit callback. State remains unresolved until the next ordinary
writer settles and reconstructs it.

The atoms chain retains the pre/post `corpus.yaml` SHA-256 digests and the write
intent digest, **not** the replaced manifest text, actor or wall-clock time.
An admission record retains its admission-time manifest, but intermediate re-pins
have no complete attributed history. No new operation intent or second log is
created; independently held manifest bytes are needed to interpret old digests.

## An ordinary write

`add`, `supersede`, `revise`, `retract`, `attest_coreference`,
`correct_identifier`, `delete`, `mint_coordination` and `revise_coordination` are
ordinary writes. Each runs these steps in order, except `delete` (below):

1. Require the permit for the act's family and kind.
2. Take the root's lock, check that the manifest pins agree with the profile, and
   recover the root if an earlier write left it unresolved.
3. Run the refusals: the kinds this door does not admit, the facet, identity,
   eligibility and signature checks in [records.md](records.md), lossless
   rendering, and collision with an existing record.
4. Build one `nodes` write plan and submit it as one engine transaction. The
   transaction applies completely or not at all.

The write root's own coordination pin chooses the address family of a coordination
write. Under a pin that shares a kind (`question`, `hypothesis`, `topic`, `theme` from
v4), `mint_coordination` takes no owning project and draws one root `V`, and
`revise_coordination` reads its predecessors at `coord:V` without resolving a project.
Under an earlier pin those kinds are minted under a resolvable project at `coord:P/L`
and revised there. Each pin refuses the other form with `CoordinationShapeRefused`
before any effect. A genesis refuses an address the mounted history already holds,
whatever kind holds it (`CoordinationAddressOccupied`). Each write reduces the
mounted history once under the write root's lock, decoding every revision under
its holder's pin. Two mounted paths claiming one corpus id refuse with
`ResolutionRefused` before that reduction. The write uses the history for its
address and predecessor checks. An `inclusion` is minted `included` under a standing project, at the pair
address of its target, and only when the target resolves to one standing owner-free
view (`InclusionTargetRefused`, with
the tips of a divergent one). Its revisions and repairs keep the minted target, which
is compared with every predecessor and need not resolve, and set `included` or
`withdrawn`. Every supplied predecessor must be a standing tip at its address, and a
damaged history at that address refuses (`CoordinationHistoryMalformed`).

An `analysis-spec` is also refused unless every register it cites is a held
`assumptions-register` describing an activated domain contract at its pinned
identity (`RegisterNotCurrent`, [records.md](records.md#specs-runs-and-assessments)).
The four measurement kinds mint through `add`, which decodes each canonical facet
before applying its kind-specific checks. For procedure `yields`, classification
rule `reads` and a proxy's source, explicit target and calibrated observables,
`add` checks that each quantity kind and bearer sort is declared. An optional
aspect sort must also be declared and admitted for the quantity kind. Pair
admission in the `measurements` table is checked during binding aptness. See
[binding aptness](records.md#binding-aptness).

Procedures also require a declared procedure kind, `validated_in` as a typed
restriction map or the exact tag `"unknown"`, an authoritative held `same_as`
procedure when present, and `inputs` exactly for `fills_within_model` kinds.
Unknown validation skips only the map/rule check and preserves the exact tag.
Empty maps still assert universal validation; missing/null/other scalar values
refuse. Existing map identities and the `science.procedure.v1` domain are
unchanged; older readers refuse tagged records.

Referent mappings require declared source and target sorts and any aggregation
rule. Classification rules require a declared classes sort.
Proxy models require a held source procedure, an authoritative held
`scale_of` when present, typed validity, and valid assumption particulars for
the basis and any calibration transfer. A rule in `validated_in` or proxy
validity, including a union member, must resolve in the supplied view to a
classification rule whose classes sort matches the dimension declaration. The
restriction's class terms must fit that sort. Bundle validation uses the view
that includes the arriving records. A calibration also requires supported empirical two-variable association
assessments of the calibrated observable: one variable uses the proxy's source
procedure, the other a nonmodel procedure. Their interpretation rules must be
allowed by the calibration, and their frozen applicability must cover its validity.
That coverage comparison is checked: when it selects declared scope relations, every
selected rule must resolve in the supplied view with the dimension's classes sort, or
the record refuses. Qualification reads the frozen target without fetching a spec. For scale targets,
transfer is required exactly when the calibrated observable is absent from all of
the authority's yields. Crosswalks require two authorities: matching orientations
need a positive coefficient, opposite orientations a negative affine coefficient;
multiplicative conversions cannot flip orientation. These refusals are
`MeasurementRecordRefused`, including `CalibrationNotQualified` and
`CrosswalkSignRefused`.

Propositions with `within-model` require a held model-specification procedure.
Assessment mint and import validate the declared standing route against the held
spec and matching run inputs. Empirical standing requires observation mode;
model standing matches the claim's model; calibrated-model standing requires
qualified, currently admitted basis assessments, covered prediction scope and
explicit transfer assumptions. Before any route check, standing rederives the
target's scope-dependent validity requirements under the current profile and
refuses (`scope-validity-incompatible`) when the frozen estimand lacks one, as after
the sole proof behind a waiver is retired, or (`scope-dependency-ineligible`) when a
selected scope rule cannot be read. `spec.freeze` applies the same requirement and
raises `ScopeValidityIncompatible`; see
[binding aptness](records.md#binding-aptness). The mounted citation view supplies these checks,
including recursive basis runs, verifications and retractions. See
[declared standing](records.md#declared-standing-at-write-boundaries).

Scope references must already be resolved: if
`type_restriction_map` changes their projection, call it before building the record
([measurement records](records.md#measurement-records)). Publication staging
repeats facet and stamp checks and refuses governed kinds without facets; it does
not repeat the held-dependency checks, since records stage in id order.

For `source-assertion`, `add`, `import_bundle`, `move` and replacement preflight
run document and required-facet validation, canonical decode
(`stored.source_assertion_value`) and `source_assertion_refusal` before
eligibility checks. `add`, `move` and replacement preflight raise
`SourceAssertionRefused` directly (after `ValidationRefused` on document or
required-facet checks), whereas `import_bundle` writes a failure act report and
wraps any per-member `SourceAssertionRefused` (as well as document and
required-facet `ValidationRefused`) in `ImportRefused`, with `member` naming the
record and `__cause__` holding the inner refusal. `SourceAssertionRefused` sets
`code` to `source-assertion-malformed` (malformed facet, non-NFC text, bad id, or
zero or more than one `anchored_in` edge), `source-assertion-edge-mismatch` (any edge
set other than the single `anchored_in` edge, `assesses` included) or
`source-assertion-ref-unresolved` (`source` or `bears_on.proposition` absent or
resolving to another kind in the citation view, including read mounts or the
same import bundle). On `add`, `recorded_by` must equal the writer's bound actor
(`ActorMismatch` otherwise); `import_bundle`, `move` and `consolidate` preserve
`recorded_by` under provenance. Publication staging runs the record-local
`SourceAssertionRefused` checks (`source-assertion-malformed` and
`source-assertion-edge-mismatch`) without resolving references.
`relocation.consolidate` validates both `source-assertion` replicas whole
(`SourceAssertionRefused`), refuses differing `(read, bears_on)` judgments or
`anchored_in` targets that do not resolve to the same live `source` in `keep`'s
citation view with `SourceAssertionReplicasDisagree` (a subclass of
`RelocationRefused`), and keeps the survivor's `recorded_by` and `anchored_in`
edge while uniting `deprecated_ids`.

A `dataset-overlap` assertion compares two exact, pinned datasets. Both
addresses must resolve without redirection. The bound actor supplies
`recorded_by` on add. Import and relocation preserve it. A move checks the
destination's view. Consolidation checks each copy in its own view before
combining edges or deleting a copy. Moving a comparison can change what
a reader sees. To withdraw it, retract its exact node and semantic digest.
A corrected judgment is a separate assertion.

Build a comparison with `beliefs.dataset_overlap.dataset_overlap` and pass
it to `stored.dataset_overlap_node`. The builder sorts the two addresses
and adjusts the direction of inclusion. Stored facets must already be
canonical. Include both declarations when publishing.

| Unit | Basis | Evidence the issuer checks |
|---|---|---|
| File | `byte-identity` | Matching digests for the data files themselves |
| Measurement | `measurement-match` | A versioned observation comparison with ambiguity checks |
| Sample | `sample-map` | A release-specific map or common authoritative sample ids |
| Participant | `participant-map` | A reviewed crosswalk with a documented identity basis |

`shared` needs one match. `left-in-right` and `right-in-left` require complete
coverage of the contained side and allow equality. `disjoint` requires
coverage of both sides and a method that can exclude a match. Use
`unknown` with basis `unresolved` for an unresolved comparison.

Supply an evidence `locator`, exact `sha256`, supporting `span` and versioned
`method`. The document must map the addresses to the examined releases and
pin supporting manifests. Keep individual identifiers and crosswalks private.
The kernel checks the reference without fetching the document. Readers
accept all holders by default. Apply an acceptance policy to limit whose
comparisons can affect a belief.

Every write route that accepts caller-written records (`add`, `revise`,
`supersede`, `retract`, `attest_coreference`, `import_bundle`, `relocation.move`
and `relocation.consolidate`) also requires every entry in `deprecated_ids` to
parse as `<kind>:<local>` with its record's `kind`, refusing a cross-kind or
untyped alias with `ValidationRefused` naming the record and the alias (wrapped
in `ImportRefused` on `import_bundle`).

Every world or prose write through `add`, `supersede`, `retract`,
`attest_coreference`, `import_bundle`, acquisition, a `move`'s destination
preflight or `relocation.consolidate` also checks each edge of the record
against the compiled profile's relation signatures, after the family checks and
before governed-stamp, lossless rendering and collision checks. Every edge must
carry a declared predicate, be owned by the record (`source` equal to its `id`
or one of its `deprecated_ids`), and match the predicate's declared source kind,
target spelled kind and `same_kind` rule (`RelationSignatureRefused`, a subclass
of `SignatureRefused`, with `reason` in `undeclared-predicate`, `unowned-edge`,
`source-kind` or `target-kind`). On a prose record, an edge with an undeclared
predicate is permitted and not checked further, its ownership included. A
current assessment's edges must also equal the exact `assesses` and
`produced_by` pair its facet names (`SignatureRefused` naming
`assessment-edge-mismatch`). Coordination records lie outside this check, and
`revise`, `correct_identifier` and publication staging do not run it. On
`import_bundle`, a per-member `RelationSignatureRefused` or `SignatureRefused`
writes the failure act report and surfaces wrapped in `ImportRefused` with
`member` naming the record and `__cause__` holding the inner refusal.

A kind with its own door is refused through `add`. Holdings observations, act
reports and publication records have no ordinary door at all. `revise` operates
only on propositions, datasets, exposure events, reservation assignments
and dataset overlap assertions (display changes only),
refusing `source-assertion` and other immutable kinds with `ReviseKindImmutable`.
`delete` removes one record's file and logs the removal in the root's log
(available for `source-assertion`). It takes the lock, checks the pins and
resolves its target first, then requires the permit on the target's kind, then
refuses act reports, holdings observations, coordination kinds, exposure events,
reservation assignments and dataset overlap assertions (`DeletionKindExcluded`).

## Writer sessions

The `science` layer writes through a session:

1. `open_attended_session(world_config, operations_root, write_root=..., profile=...)`
   opens one. `write_root` must be one of the world's configured corpus roots, and
   `mounts`, when given, must name every configured root exactly once. The corpus
   must have a manifest whose pins agree with the profile, and its
   [chain](glossary.md#roots-log) must be well-formed. The session's actor is
   `session:<32 hex>`, derived from a fresh session id. The session claims its
   write root, then its store root when it has one (see below), writes
   `session-open` to its ledger and reconciles the other sessions' ledgers.
   `open_run_session(..., ceiling=permit)` opens the unattended form for a launched
   run. Its ceiling is a `WritePermit` deserialized from the launcher's file
   (`WritePermit.from_json`, the exact inverse of the `permit` object in
   `session-open`) and is recorded there. The ceiling must be admissible: never
   ungoverned, and naming only the `corpus-write`, `run` and `holdings` families;
   otherwise `SessionRefused` is raised before any claim or session directory exists.
   A run session refuses `seal_acquisition` before any intent or ledger line.
   The tree object placement and held-tree registration routes also refuse a
   direct call in that session. Each raises `RunSessionRefused("tree-write")`
   and leaves the session live.
2. `claim_invocation(id, command, input_digest)` writes `invocation-open` for a new
   id and returns `ClaimFresh`. For an id it has seen, it returns `ClaimDone` (with
   the recorded outcome), `ClaimOpen` or `ClaimMismatch`, and writes nothing.
3. `scoped(required, id)` returns a `ScopedWriter` whose permit is exactly
   `required`, as long as the session's ceiling covers it; otherwise it raises
   `PermitExceeded`.
4. Each write through the scoped writer first checks that the invocation is the
   current one. It then appends a `corpus-write` operation intent, commits the
   write as the transaction that fulfils that intent, and writes an `act` line that
   names the intent, the [registration](glossary.md#registration) and the records
   written. A holdings act through the session (`holdings_context`) also writes one
   `act` line for every store transaction it commits. This includes the first
   held-tree registration and each ordinary `write`, `delete` or `move`. Ensuring
   objects and reusing an existing held-tree record add no store act line.
5. `close_invocation(id, outcome)` writes `invocation-close`, and `close()` writes
   `session-close` and releases the session's chain claims.

**Stopping a governed job.** The scheduler calls `govern_job(invocation, phase)` on
the claimed invocation before the confined run or assessment replay. The kernel
binds the run intent and its event token to both successive bubblewrap children.
`begin_close(cause, timeout)` closes ordinary writer admission under the session
lock and returns a stop handle. Its `sweep()` signals the identified active child
through its pinned pidfd. After the child exits and the kernel verifies the
closure, only the matching terminal cancellation report can register, once.
The scheduler drains the invocation and then calls `seal(timeout)` for the final
tips. If an independently failed child passed the closure check before the cutoff
but its registration was cut, the handle retains that observation for the host.
A missing or ambiguous terminal result leaves the intent unfulfilled.

**Sealing a run session.** `seal(timeout)` ends a run session's writing and returns
`SealedTips(corpus, store)`, each a `ChainTip(chain_id, genesis, tip)`: `chain_id`
is the corpus id or the store id, `genesis` and `tip` are entry digests, and
`store` is `None` when the session binds no store root. Only a run session can be
sealed; on an attended session `seal()` raises `SessionProtocolError`. A `timeout`
that is not an `int` or a `float` raises `TypeError`, and one that is not finite,
is negative or exceeds `threading.TIMEOUT_MAX` raises `ValueError`; both are
refused before the flag is set, so the session stays unsealed.

1. The seal flag is set without the session lock.
2. The session lock is taken with `timeout`. If it cannot be, `SealTimeout` is
   raised and the flag stays set; a later `seal()` waits again.
3. Holding the lock, a seal made from inside an act's own hold (for example a
   signal handler run on the thread that is acting) raises `SessionProtocolError`:
   it would otherwise re-enter the lock and name a tip the act then writes past.
   The flag stays set, as after a timeout, and a seal from outside the hold
   returns the tips once the act drains. A closed session raises `SessionClosed`
   and one whose ledger failed `SessionLedgerFailed`. Otherwise the write root's
   chain, then the store root's, is read detached (no lock, no recovery). A chain
   that is not well-formed raises `SealTipsUnavailable` with `reason`
   `chain-absent` or `chain-malformed`; one the engine refuses to read
   (`LogEvidenceRefused`, kept as the exception's cause) raises it with `reason`
   `chain-unreadable`; and one with a registration nothing has settled raises it
   with `reason` `pending`. The exception names the root.

The flag is checked only when an act or a phase takes the session lock as its
outermost hold. A hold begun before the flag drains whole, and the seal waits for
it: each scoped write, an audit (whose fulfilment re-enters the lock inside its own
hold), and the close of an acquisition or a re-check. An act, or a phase of a route
act, whose outermost hold begins after the flag is refused with `SessionSealed`,
which is not a `SessionClosed`; closes and reads take the lock too but are not
refused. That cuts a route act at its next phase: a run whose intent was
appended before the seal cannot fulfil it, and a holdings act whose store call was
in progress writes that call's `act` line and is then refused at its publication,
leaving its corpus intent unfulfilled. After the seal, `claim_invocation` and
`select_project` raise `SessionSealed`; `close_invocation`, `close()` and the reads
(`invocation_acts`, `invocation_selection`, `invocation_sharing` and
`invocation_sharing_events`) are admitted. The
seal writes no ledger line, and the chain claims stay held until `close()`.
`close()` made from inside an act's own hold raises `SessionProtocolError` before
it writes or releases anything, since the act would then commit past a completed
ledger. After a `SealTimeout`, `close()` waits without limit for the hold the seal
could not outwait.

**Run refusals before the intent.** After the permit check and, through a run
session's port, the staging refusals below, `execute_assessment_run` and
`execute_production_run` refuse before their intent a spec that is not frozen
(`no-frozen-spec`), malformed production inputs (`malformed-inputs`), an input that is
an acquisition (`acquisition-not-a-run`), does not spell a `dataset:` address
(`input-not-a-dataset`), or is not held (`input-not-held`), a
boundary policy they do not support (`boundary-policy-unsupported`; a run session
refuses it earlier as `policy-unconfined`), a confined policy on a host without
the confinement substrate (`confinement-unavailable`), and an explicit
`workflow_venv` supplied with the known minimal policy (`policy-unconfined`).
Through an ordinary operation port each such refusal publishes its act-report. A
session's port, attended or run, commits only writes that fulfil an intent, so
through it the refusal returns `RunRefused` with no report, intent or registration,
as `permit-exceeded` does through every port, and nothing reaches the chain or the
session ledger.

**Selected workflow environments and early replay checks.** `execute_assessment_run`,
`execute_production_run` and `replay` accept an optional keyword-only `workflow_venv`
(`Path | None = None`) under the confined policy. When supplied, the boundary
validates and captures the selected Linux CPython venv from files after kernel intent
(sharing the trusted running CPython base, requiring `include-system-site-packages = false`,
Snakemake 9.27.2 for new runs, only inert `.pth` files or uv's `_virtualenv.pth` +
adjacent regular `_virtualenv.py` pair, and native libraries resolving beneath the
selected venv, trusted base CPython or canonical `/lib`, `/lib64`, `/usr/lib`,
`/usr/lib64` roots). An unsupported selected layout, engine, startup file or native
dependency refuses post-intent with `closure-unsupported` and fulfills the intent
with a refusal act-report. Immediately after recipe projection — before snapshot
materialization, planning or execution — `replay` compares the projected recipe
identity (including the freshly measured environment identity) against the original
recipe identity, refusing drift with `recipe-identity-mismatch` and zero engine
launches. Replayability of a selected-environment run requires retaining the
prepared workflow venv and host-local verified snapshot (or restoring a candidate
whose captured bytes yield the identical environment manifest).

Planning and execution on 9.27.2 use the kernel's logger to capture job events.
Confined (in-process) 9.27.2 launches also convert `SystemExit` raised inside a
`run:` block into an ordinary rule failure so Snakemake exits promptly instead
of hanging its scheduler.
The launcher selects the engine adapter from Snakemake metadata covered by the
captured environment manifest.
Confined 9.27.2 launches declare the fixed username `USER=science` for the
engine's run header.
Replay can also open a retained 8.11.4 workflow environment and use its trace
script. Both versions produce the same shape of job report. The same recipe
identity check applies to both versions before launch.

**Bounded confined launches.** Every confined launch runs under finite bounds:
the pre-`GO` bubblewrap/probe handshake defaults to 60 s (`HANDSHAKE_TIMEOUT`),
confined planning defaults to 300 s (`PLANNING_TIMEOUT`), and confined
execution defaults to 3600 s (`EXECUTION_TIMEOUT`). `execute_assessment_run`,
`execute_production_run` and `replay` accept optional keyword-only
`planning_timeout` and `execution_timeout` overrides (positive finite seconds up
to `MAX_LAUNCH_TIMEOUT`, 2,147,483 s, validated after the permit check and
before staging or intent). A handshake timeout before `GO` kills the sandbox
process tree and refuses with `ConfinementNotEstablished`
(`confinement-not-established`). A post-`GO` timeout kills bubblewrap and its
process group (which also terminates every descendant in the sandbox's PID
namespace), preserves captured output, and still runs post-exit closure
verification and governed-job accounting before refusing planning with
`PlanUnavailable` or execution with `execution-failed`.

**Job reports.** Before each confined planning or execution launch, the host pins
that launch's output directory. After exit it reads the event log and seed claims
relative to that descriptor. The report directory must be a real directory and
each report a single-linked regular file. An absent seed directory means no seed
claims. An unreadable report refuses the run. Each event log and the combined seed
claim files have an 8 MiB ceiling. The seed directory admits at most 65,536 entries.

**Confined jobs under a run session.** Every bind a confined run makes (the loader
and environment from the materialized snapshot, the staged boundary probe, the code
bundle, the output root and the staged inputs) lies beneath its scratch, so under a
run session the kernel chooses that scratch itself. Before either launch, the
boundary stages its stdlib-only probe exclusively (`0600`) in the run's private
scratch directory outside the writable output, bundle and snapshot, hashes those
bytes, binds the regular file read-only at `/science/probe.py` (mount role `probe`),
starts the verified snapshot interpreter with `-I -S /science/probe.py`, and
requires the child report's probe digest and the independently observed read-only
mount before sending `GO`. After both planning and execution exit, the boundary
rechecks that the staged probe is still a regular file matching its pinned digest,
refusing with `closure-mutated` otherwise. `execute_assessment_run`,
`execute_production_run` and `replay` take `scratch_base` as an optional keyword. Through a run
session's operation port, after the permit check and before any intent, they return
`RunRefused` with no report, intent or registration when:

- the caller passed a `scratch_base` (`scratch-not-staging`);
- the boundary policy is not the confined one (`policy-unconfined`): the minimal
  policy runs the workflow outside any sandbox.

Each confined execution stages in
`<operations_root>/scratch/<session>/<invocation>`, the invocation the port is bound
to, and snapshots materialize in `<operations_root>/scratch/environments`, a cache
shared across sessions and never removed by a run. A run session opens its
operations root with `O_NOFOLLOW` (refusing a symbolic link at the root path with
`SessionRefused`) and records its device and inode before creating the session
directory. The `scratch`,
`environments`, session and invocation directories are created `0700` or opened
relative to their parent's descriptor without following a symbolic link, the session
and invocation directories created exclusively at their first use, and each one's
identity is recorded. Later executions of the same invocation reuse its directory.
Immediately before each launch, planning and execution alike, every bind is checked:

1. each of those directories, from the operations root down, is still not a
   symbolic link and still the recorded directory;
2. every source but the two device nodes is the invocation's directory or the cache
   joined, as text, with a relative path that has no `..`, `.` or empty component;
3. that path, opened one component at a time from the recorded directory without
   following a symbolic link, reaches the same file an `lstat` of the source finds.

A failure is `ConfinementNotEstablished`, so the run refuses after its intent with
`confinement-not-established`. The check does not close the window between itself
and `bwrap`'s own resolution of the same paths: a directory swapped inside that
window is not caught. That window is closed only by the assumption that the job's
actor cannot reach `<operations_root>` at all, which the caller must keep true and
this check does not replace. The session holds an invocation's directory
descriptor until `close_invocation`, and `close()` closes the rest after releasing
the chain claims. Removing `<operations_root>/scratch/<session>` is the caller's
cleanup. Through any other port the caller's `scratch_base` is required (a missing
one raises `TypeError`), either policy is accepted, and snapshots materialize in
`<scratch_base>/environments`.

**One session per written chain per host.** A session claims each chain it writes,
its write root and its store root, with an exclusive `flock` on the root directory
itself, taken after every validation and before the session directory is created.
Nothing is created in or beside the root, and the engine locks only its metadata
sibling's lock file, so the claim never contends with an operation lock. A second
session on a claimed root, from this process or another on the same host, raises
`ChainClaimed` (a `SessionRefused`, naming the root and whether it is the write
root or the store root) and creates no session directory; a store root refusal
releases the write root it had claimed. Read mounts are not claimed, so two
sessions on different corpora with no shared store both open. The claim follows the
directory, not its name: a root reached through a symbolic link conflicts with the
same root claimed by its own path. If opening fails after a claim (a run session's
operations-root pin, the session directory, `session-open` or reconciliation
raises), every claim and descriptor is released and the exception propagates;
ledger bytes already written stay, and read as an interrupted session. `close()`
releases the claims after its `session-close` attempt, including when the ledger
has failed and `close()` raises `SessionLedgerFailed`. Process death releases them
too. The claim is host-local: it does not exclude a session on another host.

The ledger is the append-only file `<operations_root>/sessions/<id>/ledger.v1`.
Every line is written, flushed and fsynced before the call that wrote it returns.

An `act` line carries `invocation`, `corpus`, `entry`, `intent` and `records`.
`corpus` is the id of the chain the entry is on: the corpus id for a corpus write,
and the store id (the store genesis's `store_id`) for a store transaction. For a
store transaction, `entry` is the store registration's digest as the engine
returned it, `intent` is the holdings act's intent on the corpus chain (for a move,
the move-source intent, and for a held-tree registration, the tree-write intent).
`records` is empty. The session holds its lock, then the store root's operation
lock, across object placement and across each store transaction and its `act` line.
Holdings takes the corpus root's operation lock around an intent append or a
publication, so a writer holds one operation lock at a time.

An attended session can record two versioned lines for its current invocation.
Both doors require the `registry` family and append with `version: 1`.

- `ScopedWriter.record_artifact(evidence, transition=...)` appends an `artifact`
  line with `invocation`, `transition`, `kind`, `sha256`, `size`, `location`,
  `predecessor`, `prepared` and `at`. The `ArtifactEvidence` names `catalog` or
  `providers` bytes, a 64-lowercase-hex SHA-256 digest, and a positive integer
  byte count. `predecessor` is null or a different digest. The transitions are
  `followed`, `prepared`, `completed` and `imported`. Only `providers` can be
  imported. A completion names its preparation as `<session id>:<invocation id>`
  in `prepared`, which is null for every other transition. The caller installs
  the bytes before recording the evidence.
- `ScopedWriter.confirm_origin(root, observers, evidence=...)` binds the
  corpus id, marker, head artifact digest, publisher world and pinned view to
  the supplied publication copy and observers. It verifies the copy without
  granting read serviceability or changing the world registry. A successful
  `confirmation` line carries `invocation`, `corpus`, `marker`, `artifact`,
  `world`, `view`, `location`, `verdict` and `at`. The verdict is `validated`.
  A different evaluation verdict raises `OriginCopyInvalid` and appends no line.
  The evidence's original `source` is unchanged.

Both line kinds require a canonical HTTPS `location` under `Destination.remote`.
Their `at` values use UTC to the second (`YYYY-MM-DDTHH:MM:SSZ`) and must name a
valid date and time. The reader refuses unsupported versions, missing, extra or
duplicate fields, and lines naming an invocation other than the current one.
`LedgerReader.sharing_events()`
returns `SharingLine`, `ArtifactLine` and `ConfirmationLine` in ledger order.
`InvocationRecord.sharing_events` and `WriterSession.invocation_sharing_events(id)`
return the same sequence for one invocation. `LedgerReader.sharing()`,
`InvocationRecord.sharing` and `WriterSession.invocation_sharing(id)` return just
the original `SharingLine` sequence. Existing ledger lines keep their wire shapes.

**Reading entries after a tip.** `beliefs.after.read_after(root, *, genesis,
after, through=None)` answers what a chain recorded since a tip a caller saw (a
`ChainTip`'s `genesis` and `tip`). It reads the chain detached: no lock, no recovery
and no append, so a registration nothing has settled stays staged and is reported,
not settled. It returns `AfterEntries(entries, tip, pending)`: the entries strictly
after `after`, up to and including `through` when given, else to the chain's tip;
`tip` is the digest the slice runs to (`after` itself when `entries` is empty) and
`pending` is the chain's unsettled `(txid, registration digest)` pairs. Otherwise it
returns `AfterUnavailable(reason, detail)` as a value, never an exception, with
`reason`:

- `chain-absent`: the root has no chain, or no such directory exists;
- `chain-malformed`: the chain is not well-formed;
- `genesis-mismatch`: the chain's genesis is not `genesis`;
- `tip-not-on-chain`: `after` is no entry of the chain;
- `through-not-on-chain`: `through` is no entry of the chain;
- `through-before-after`: `through` precedes `after`.

## Record creation order

Call `beliefs.creation.capture_local(view)` with a live `ReadView`. The returned
`OrderCapture` pairs the ordinary frozen `view` with a `CreationOrder` in
`order`. Reading the result fields makes no further observation. A subsequent
edit, deletion or identical re-add cannot change the answer. A view that is
already frozen has no bound for this purpose. Passing it back returns that
same view with `not-bound` and does not visit the root.

For a local read, `order.corpora` contains one of the following values.

- `CorpusOrder(corpus_id, genesis, tip, records)` gives the chain digests and
  a tuple sorted by canonical record id, empty for an empty corpus. Each
  `RecordCreation(record_id, uid, registration, settlement, origin)` names
  the current lifetime. Resolve deprecated ids through the paired view.
  The registration digest and committed settlement index (genesis at zero)
  are both `None` on a baseline or when no single creation can be attributed.
  A row can have a known position and uncertain origin.
- `OrderUnavailable(reason, corpus_id, detail)` withholds the whole corpus's
  order. A failed view open still raises its usual exception. The reader never
  retries, repairs history or refreshes a stale view to make it agree.

Compare only `ordinary` records within one captured corpus by strict settlement
order. Records created together tie. An edit preserves creation. A correction
moving a source between paths leaves its origin `unestablished`. An ordinary
add of copied content dates its local re-entry and says nothing about original
authorship. The other origins are `import`, `move`, `consolidation`,
`publication`, `fork-baseline`, `replica-baseline` and `unestablished`.

The leading run of ascending direct adds of single world records on a fresh
root can look exactly like live publication staging. Without a consistent
marker that prefix stays unestablished. The first intent, different committed
operation or known non-increasing id ends the prefix **before** the breaking
entry. Session writes have their own links. Published copies already count as
replicas, and a writable fork has no staging prefix.

Unlike a plain local freeze, the opt-in read takes the process capture hold
and an exclusive, non-waiting metadata lock. **A writer on another thread in
the same process can receive `BuildHold` instead of waiting.** A writer in
another process may wait. Even two readers can contend. If either local hold
is busy the ordinary freeze can still succeed with `capture-contended` for
order. Missing metadata or a carrier that cannot be bound to this root gives
`lifecycle-unavailable`. Once locked, a missing, malformed or unreadable
history gives `chain-absent`, `chain-malformed` or `chain-unreadable`.
An unsettled registration gives `pending`. A replay, manifest, file or
frozen address mismatch gives `history-violated`. Raw file edits outside
the locks are not excluded.

Both readers inspect one tip and scan the registered paths in groups of
at most eight under the same holds. Each path's state must match its own
history. The scan makes no comparison of inode identities across groups.
A mismatch or read failure in any group withholds order for the entire
corpus. The holds cover all file and address reads and the world's final
carrier drift check. Rendering the frozen records to verify their bytes
and classifying their origins happen after release. A later write can
finish before the reader returns without changing the captured answer.

### World coverage and failure

`beliefs.creation.capture_world(world, published)` uses only the supplied
world's configuration to open a fresh detached reader. It pairs one
`WorldReadView` with one order result per corpus in the epoch's coverage,
sorted by corpus id. An absent carrier gets `incomplete-view`. Each present
carrier is checked in full, but only records mapped by the epoch appear in
its order. A failure to establish one history discards only that corpus's
rows. Keep the successful ids and each refusal separately.

Resolve each record through the paired view and use `holders_of` for the
complete list of recorded holders, including any absent ones. Require a
matching id and uid and an ordinary row for every holder. The genesis,
registration and settlement must agree across those rows. A record shared
by two managed corpora remains unordered even if both histories are readable.
For example, two freshly initialized corpora can have the same genesis and
the same settlement index for a dataset. Their distinct manifest histories
give it different registration digests. If only A holds a spec and run,
their order within A can still be known when B is unavailable. This says
nothing about missing exposure events or whether evaluation can proceed.

A world view failure returns no pair. In particular, a process capture
conflict can raise `BuildContended`. An exclusive world metadata lock held
by another reader or writer raises `WorldReadUnavailable` with `busy=True`.
A pending world registration or failure to access that lock leaves
`busy=False`. A busy **carrier** metadata lock affects its order only.
If retrying, open a fresh pair. Never attach an old order to a new answer.
Ordinary world opening can recover transactions separately. The detached
guarantee starts at this call and does not cover earlier epoch selection.
Each carrier has its own capture instant. The caller checks epoch currency.

## Citations across mounts

A session with read mounts writes only to its write root, but a record may cite
records in any mount. Citations include an assessment's run and its datasets, a
spec's target, a verification's assessment and a composite's members. Each mount
is opened inside that mount's [capture hold](glossary.md#capture-hold), which never
waits. A write that changes a record (`supersede`, `revise`, `delete`) resolves
that record in the write root only.

## Operations

An operation is an act made of several member acts. Its kind is one of `acquisition`,
`audit`, `consolidate`, `corpus-write`, `import`, `move`, `publish`, `re-check` and
`run-attempt`. An operation proceeds in three steps:

1. Append an intent to [the root's log](glossary.md#roots-log), before any member
   act. The intent is `{kind, event_token, actor}`, and its actor must be the
   writer's.
2. Perform the member acts.
3. Close by registering one terminal record that fulfils the intent. That record is
   the operation's act report, or a run closure for a run.

`publish` opens with its own intent, `science.publish-intent.v1`. A `corpus-write`
is closed by its own registration and writes no act report. An `acquisition` mints
its dataset and its act report in the same transaction.

Completion is read from the log and never stored:

- `closed`: a registration carrying the intent's token points to a
  [held](glossary.md#held) record of the matching shape;
- `indeterminate`: a matching registration's record is not held here;
- `unfinished`: neither.

### Sealing an acquisition

`seal_acquisition(ctx, writer, request, *, standing=None, unsettled=frozenset())`
(`holdings/seal.py`) is the second `acquisition` operation; its session route is
`ScopedWriter.seal_acquisition(request, *, instrument, standing=None, unsettled=frozenset())`.
A program fetches or imports a set of files into a work area and writes its
[acquisition log](records.md#acquisition-logs); the seal verifies both and holds the
set as one tree dataset. The `SealRequest` gives the dataset's `title`, `locator` and
optional `domain_facets`, as an acquisition request does, the `tree_name` of its one
resource, `members` (the file for each tree path), the `log` file, `origin`,
`fetched_by` and, for an import, `source_journals` (each a name and a file). The seal
runs these steps:

1. Check, before any effect. A missing permit (`holdings` for `holdings-observation`,
   `corpus-write` for `dataset` and `act-report`) raises `PermitExceeded`. Every other
   check raises `AcquisitionRefused` and writes nothing, except that an argument that is
   not a `SealRequest` raises `MalformedRecord` and a failed read of the store's genesis
   raises the engine's refusal:
   - the writer's root is the context's observer root, and an operation port exists;
   - every file of the work area lies outside the corpus and store roots;
   - the log parses and is its own canonical rendering, and its header's `origin` and
     `fetched_by` equal the request's;
   - the request's source journals are the header's, by name and in order, and each
     file has the digest the header gives it;
   - the tree of the log's `fetched` lines is non-empty, its paths are exactly the
     request's members, and each member file, hashed one at a time, has its line's
     digest and size;
   - each `standing` entry at a location the seal writes holds only observations of
     that location, and the dataset's shape is valid.
2. Append the `acquisition` intent.
3. Re-check each location the seal writes that `unsettled` names (the log's, a source
   journal's or the store-tree location). The seal keeps a head map, one entry per
   location, seeded from `standing`. A re-check runs with that location's heads, and the
   `found` or `absent` it publishes replaces them; every later act at that location
   supersedes it. An inconclusive re-check raises `AcquisitionRefused`: the seal writes
   nothing more and leaves the intent unfinished.
4. Write the log into the store at `<hex>/acquisition-log.jsonl`, and each
   source journal at `<hex>/<name>`, each with an ordinary holdings `write`. `<hex>` is
   the sha256 hex of the file's own bytes, with no set or tree component, so different
   bytes never share a path, no seal replaces bytes an earlier report binds, and sealing
   the same bytes again writes the same bytes to the same path.
5. Write the tree with the `tree-write` act. One call verifies and flushes its
   member objects and tree file. The first successful write registers its
   held-tree record ([records.md](records.md#datasets-sources-and-holdings)).
6. Close in one transaction, under `acquire`'s lock order. It mints the dataset, unless
   its address is already held, with `empirical-observation` set to
   `{locator, attested_by: actor, retrieval: <report id>}`, and the act report. The
   report's entries are a `managed-mutation` for the log and for each source journal,
   one for the store-tree location, the `acquisition-set` entry, and a
   `declaration-pin` when the dataset is minted.

The act context's `instrument` is the sealing tool: the act report and every
observation the seal mints carry it. `fetched_by`, who fetched the bytes, appears only in
the log header and the `acquisition-set` entry.

`standing` and `unsettled` are the caller's, keyed by canonical location and taken from
one holdings reduction: `standing` the current heads at each location the seal writes,
`unsettled` the locations that reduction blocks as unsettled. Entries at other locations
are ignored. That they are complete and current is the caller's precondition, which the
seal does not establish. A head left out stays unsuperseded beside the seal's new
observation, so an `absent` left there reads as contested beside the new `found`. An
unsettled location left out stays blocked, since a later matched write does not clear an
unmatched write intent.

`seal_heads(active, blocked, views, *, locations=None)` (`holdings/heads.py`) reads both
from one reduction's `active` and `blocked` outputs and read views covering every corpus
it reduced, so a caller over several mounts reduces once, with detached inspection, and
passes each mount's `ReadView`. `standing` gets each location's head observations,
active or blocked, each resolved in whichever view holds it; `unsettled` gets every
location blocked as unsettled, with or without heads. `locations` narrows both to the
canonical locations named, each of which then appears in `standing`, with `()` when it
has no head. A head that no view holds, that two views hold with different values, or
that observes another location raises `AcquisitionRefused`: the views do not cover the
reduction. It only reads.

An interrupted seal leaves its intent unfinished and only whole objects in the store.
Sealing the same set again, with `standing` and `unsettled` from a fresh reduction,
repairs it: step 3 re-checks the interrupted locations, the log and journals are written
with the same bytes, objects are create-only and reused only when they match, and a held
address is not minted again. Two different sets of identical bytes give one dataset and
two act reports, each naming its own log. No step scans the stored records once per
member.

Through a session, a seal whose process stops part-way also leaves its ledger with no
`invocation-close` and no `session-close`. Nothing closes that ledger afterwards. Each
later session reports it when it opens, as warnings that block nothing:
`session-unclosed`, naming the open invocation, and `session-outcome-unknown` for each
intent the stopped seal appended that no registration fulfils: its `acquisition` intent
and the intent of the act it stopped in. A stop inside an engine call or a ledger append
can add others, each a warning too: `session-outcome-unknown` for a committed
registration that no `act` line covers, `session-entry-pending`, `session-chain-pending`
and `ledger-torn-tail`. The repair is the one above, made from a new session: reduce
once, claim a new invocation, and seal the same set with that reduction's `standing` and
`unsettled`. The stopped seal's intents stay unfinished; the new seal appends its own.

A repair seals the tree under a new intent. One call reads and flushes every
distinct object again, including the tree file, and installs only the missing ones.
The held-tree record is registered on first completion and reused on later seals
when chain and disk agree. Re-check reads the tree file first and reads every member
when the tree file is present.

### Series authoring and execution

A series-bearing estimand requires explicit `series_evidence` at
`build_estimand`, `freeze` and `revise`. Freezing rechecks the complete graph and
input modes; an earlier CheckedSeries is not a receipt. Recorded heldness is not
empirical standing. An `observes` table requires the supplied records adapter's
existing empirical standing check, including complete undiverged lineage when
inherited.

Pass `series_evidence`, `profile` and `records` explicitly to
`execute_assessment_run` and `replay`. These keywords remain optional for
no-series calls; a series run without them refuses before launch. Each planning
and execution copy is checked from its actual staged buffers, with explicit tree
manifest evidence retained. Source bytes checked during authoring cannot bless a
substituted staged member. All graph datasets and ordinary inputs remain
explicit; the runner adds no hidden inputs or acquisition.

Ordinary `add`, import, standing and evaluation use the frozen graph without
opening stores. The [series boundary table](records.md#series-bindings) separates
that portability from authoring and execution proof.

## Reading admission

After publishing a verification, reopen the read view before evaluating its effect.
`evaluation.claim_view` evaluates every assessed key separately. The one-answer
convenience refuses several keys. For explicit diagnostics, select the named
assessment's `key()`, pass it and the same supplied observations to `gather`, then
pass `inputs.dependencies` alongside the run, observations and verifications to
`admission.admit`. Evaluation uses the assessment's frozen target, without reading
its spec or fetching dataset bytes. Admission checks the declared standing route;
all run inputs must be held, including model runs with no `observes` input.

## Verification

A verification compares two runs and is published through an ordinary `add`:

1. `build_verification(original, replayed, specs=..., held_rules=...,
   contract_identity=..., epoch=...)` takes two run closures. Both must be
   assessment runs or both dataset-production runs; a mixed pair is refused
   (`MixedShapes`). It returns an `AssessmentVerification` or a
   `DatasetProductionVerification`, carrying the comparison report, the scope and
   the verdict.
2. `publication_node(derived, assessment_ref=...)` builds the record. An
   assessment verification requires the corpus reference of its assessment, which
   becomes the `verifies` edge. A dataset-production verification takes none.
3. `writer.add(record)`, or a scoped writer's `add`, decodes the record, checks
   that its id recomputes from its fields, and checks its `verifies` target; see
   [records.md](records.md#verifications).

For a series-bearing assessment, also pass `series_evidence`, `profile` and
`records` to `build_verification`. It checks both targets, frozen inputs and
local bytes before minting its comparison report. Missing context cannot create
a new passed verdict; an otherwise passing comparison is inconclusive. Supplied
contradicting bytes or graphs fail. `DerivationEvidence.series_evidence` supplies
the same explicit adapter to audit/import; absence leaves the derivation
unchecked, not contradicted. Imported verification facts retain the ordinary
trust limits and do not become fresh byte checks.

## Publication

`publish(writer, resolver, world, view=..., destination=..., operations_root=...,
staging_profile=..., clock=..., seam=...)` shares what a saved view selects; see
the function's signature for its optional arguments. It runs these steps:

1. Require the publish, `corpus-write`, `lifecycle` and `registry` families.
2. Resolve the view and evaluate it at the current [epoch](glossary.md#epoch).
   The publish is refused if the selection is incomplete (`selection-incomplete`),
   if it is empty (`empty-selection`), if a selected record depends on one left
   out (`closure-incomplete`), if any selected record breaks a relation
   signature, assessment edge mirror or dataset comparison check
   (`signature-refused`, naming every offending address), or if any selected
   retraction fails the controlled stored shape check (`retraction-shape-refused`,
   naming every offending address). Preview verifies
   the assertion and both endpoint declarations. Staging rechecks the
   assertion itself in snapshot order. Closure follows world relations,
   including both `compares-dataset` edges, a selected
   reservation assignment's `supersedes` edge (so a published successor carries
   its predecessor chain; other kinds' `supersedes` edges stay outside it), and
   a selected source assertion's `anchored_in` target and `bears_on.proposition`
   reference, and the record each record unit of a selected exposure event or
   reservation assignment names (no edge carries those).
3. Append the publish intent. Then write `selection.v1` and `request.v1`
   create-only under `<operations_root>/publish/<token>/`.
4. Stage the selected records, together with one `publication` marker, in a fresh
   corpus. Export it and reveal it at the destination. For a remote destination,
   transport it.
5. Write a `publication-binding` in the source corpus, and discard the operation
   directory.

The result is `Published`, `PublishRefused` or `PublishUnresolved`. Every publish
mints a new corpus. `admit_publication` admits one on the recipient's side only
when it holds exactly one consistent marker, holds no binding, and holds exactly the
records the marker's selection names.

## Failure

**Refusals.** A refusal is raised before any effect, and nothing is written. The
main ones are:

- `PermitExceeded`: the permit does not cover the act;
- `ContractMismatch`: the manifest pins disagree with the profile;
- `WriteRefused` and its subclasses (`ValidationRefused`, `EligibilityUnmet`,
  `CollisionRefused`, `RecordAlreadyMinted`, `ActorMismatch`,
  `ReviseKindImmutable`, `ImportRefused` wrapping per-member import refusals in
  `__cause__`, `SourceAssertionRefused` whose `code` is
  `source-assertion-malformed`, `source-assertion-edge-mismatch` or
  `source-assertion-ref-unresolved`, `ReservationRefused` whose `code` names the
  exposure or reservation check that failed, and `RelocationRefused` including
  `SourceAssertionReplicasDisagree`; see
  [records.md](records.md#source-assertions) and
  [records.md](records.md#write-rules)): the record, import or relocation fails
  a check;
- `SignatureRefused`: a relation breaks an enforced signature (including
  `assessment-edge-mismatch` and earlier family or resolving-target signature
  refusals); its subclass `RelationSignatureRefused` carries `reason` in
  `undeclared-predicate`, `unowned-edge`, `source-kind` or `target-kind`
  alongside the offending triple and record id;
- `SessionRefused`: a session cannot open; its subclass `ChainClaimed` names a
  write root or store root another session on this host holds;
- `PublicationRefused`: a publish is refused before its intent, and the exception
  names the reason.

Two further refusals concern read mounts. A read mount whose operation lock is held
refuses a citing write with `BuildContended`; the write does not queue, and the
caller retries. A citation held by several corpora with different content is
refused with `AddressMapConflict`.

**Engine failures.** Engine failures surface as `ExecutionError`. When
`applied == 0`, the engine refused before changing anything. This covers an
unregistered root, a failed precondition and `CapabilityUnavailable`, which is
preserved as the cause. `CapabilityUnavailable` means the host's kernel and volume
are not a tuple `atoms` certifies, and no write can happen there until they are.
When `applied` is `None`, the engine could not prove that the disk is back in its
state before the plan.

**Interruption and recovery.** A root is unresolved when a process first opens it,
and a writer marks it unresolved again before each submission. The first write on
an unresolved root asks the engine to recover it, which settles any transaction a
crash or an `applied=None` failure left open. The writer then rebuilds its index
before reading anything. An interrupted operation reads as `unfinished` from its
intent. An interrupted publish resumes with `resume_publish(event_token=...)`
under the same actor, and `pending_publishes` lists the unfinished ones.
`ScopedWriter.resume_publish` checks session liveness, currency, the
publication permit, the coordination resolver and the durable operation port
without opening the session's world root, so an unopenable world root does not
block resuming an already-frozen publish.

**Sessions.** A failed ledger append or a store transaction whose failure may
have registered an entry makes the session terminal (`SessionLedgerFailed`).
A transaction registers before applying effects. An effect-time refusal can
roll back that registration, so the ledger marks the session failed before
propagating an error that may have registered. `write` still maps certain
engine refusals to `StoreWriteRefused` after that failure mark. `delete` and
`move` propagate their error. A held-tree registration refusal raised before
submitting a transaction leaves the session live. An error from its transaction
makes the ledger fail. Object placement creates no chain entry, so its
exceptions propagate with the session live.

A failed ledger cannot close its invocation or session. These rules apply to
attended sessions as well. A write from an invocation that is no longer current
raises `SessionProtocolError`. When a session opens, `reconcile_sessions` compares
every other session's ledger with the chains. It reports findings such as
`session-unclosed`, `session-intent-unclaimed` and `session-act-unverified`.
`reconcile_sessions` reads every configured corpus root's chain and, given
`store_roots`, each of those store roots' chains, keyed by store id; a session
opened with a store root passes it. It holds every one of those roots'
operation locks (corpus roots first, then store roots, each sorted) while it
reads the chains and the ledgers. A store `act` line is then checked against its
store chain: one naming a registration that chain does not hold as committed is
`session-act-unverified`. Because every store registration under a session and
its `act` line are written under the store root's operation lock, a store write
cannot land between the chain read and the ledger read. Store chains hold no
intents, so they add no intent findings. A store root whose identity cannot be
read (no store genesis, or a corpus's genesis) is a `session-store-unreadable`
error naming the root, and its chain is not read. An `act` line naming a chain
that was not read is not classified.

**Gaps.** Reconciliation reports, but it writes nothing and recovers nothing. A
contended or refused write is not retried automatically; the caller retries it.

The governed close latches the first cause and closes admission before waiting for an entered writer hold. A timeout leaves admission closed. A nested phase of the entered hold may drain, but the next outer hold or confined launch cannot start.

## Offline base transition

The lifecycle-only operations in `beliefs.root` cover the entire nonempty live
registry. Supply the explicit world ID, unresolved absolute world and corpus
paths, one listed write root, available domain contracts, expected target write
profile and authority. Each carrier needs an existing writable registration.
Missing roots, links, nested paths, aliases and busy engine locks refuse. The
session claims and process locks cannot exclude raw edits or other hosts.

1. `prepare_base_repin` reads detached chains without recovery. It checks disk
   replay, canonical v2 manifests, intent fulfillment and every record under the
   candidate profile in private scratch. Preserve its exact canonical JSON bytes
   and SHA-256 separately outside managed trees. The request binds actor, world
   and source tips, IDs, both manifest digests and states, target profiles,
   record counts, file inventories and missing registers.
2. `apply_base_repin` takes those bytes as `request` and the lowercase hex digest
   as `sha256`. It checks world coverage and chain prefixes, then runs registered
   recovery on each corpus. Recovery can change corpus state even on refusal.
   The world chain stays detached. After qualification and stability checks,
   each remaining manifest gets one checked replacement in corpus ID order.
3. Only successful readback of all targets returns a receipt with request hash,
   actor, world, committed registrations, final tips, states and manifest hashes.
   After interruption or lost output, keep the world offline and repeat **the
   same apply**. Each source tip may be followed only by matching rolled-back
   attempts and at most one final matching commit. A verified commit is skipped.
   Before further activity this yields the same receipt. No automatic reversal
   spans roots. If verification fails, preserve evidence and use a separately
   authorized whole-backup restore before reopening.

A request hash detects changed bytes. It grants no permission. The receipt
reports the actor supplied by the operator. The chain records write intent
and fingerprints without authenticating that actor. Replay checks consistency
against the available history and reports removals separately. It supplies no
independent anchor.
