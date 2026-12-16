"""The belief input closure and its digest.

**"A member is in the closure because something reads it"** —
never because it is the tidiest description of the lineage. The projection
below is exactly `science.belief.v1`'s reads, and nothing else: a candidate
member that no evaluation step consults does not belong here, and a member
the evaluation reads but this projection omits is a digest that cannot move
when that read's answer does.

**Membership is computed from what the caller supplies as records, not
enumerated by the caller**: the `assessment_facets`,
`propositions`, `verifications` and `observes` members are built by filtering
`assessments`, `runs` and `verifications` down to `proposition` — never
handed in pre-filtered, so a record that should have entered cannot be
withheld by a caller's omission and still leave a passing digest (a test that
omits such a record must see the digest move; that is the concern this
closure exists to close). The remaining members — the lineage
snapshot's projection, the producer-snapshot identity, the retraction
enumeration, the policy binding, the consulted-contract pairs — are supplied
as already-computed values: this module digests them, it does not compute
them (the consulted walk and the independence certification are separate).

Source assertions have no parameter here at all. Nothing filters, projects or
digests a `SourceAssertion`: source assertions are never digested, and
a test that adds one as a member must fail.

Run-input byte observations are not projected. Captured dependency eligibility
is projected, including model-input heldness and recursive calibration state,
so a changed dependency verdict changes this closure. Empirical heldness
can also change which comparisons admission selects. Only matched rows
and their scoped retractions enter the receipt. A search miss adds no field.

`binding` is a plain `(rule identity, implementation identity)` pair, not
`PolicyBinding` — that type belongs to the evaluator. This module digests
the pair; the evaluator owns the type and passes `(binding.rule, binding.implementation)`.

For example, two independent supports can give +2. Holding a third
observation can select a comparison joining the first and third supports.
The result is still +2, with a different receipt.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import final

from beliefs.dataset import dataset_address
from beliefs.dataset_overlap import DATASET_OVERLAP_DOMAIN
from beliefs.dependencies import dependencies_projection
from beliefs.eligibility import Ineligible
from beliefs.errors import MalformedRecord
from beliefs.evidence import DependencyEvidence
from beliefs.facet_read import FacetRead
from beliefs.identity import v1
from beliefs.lineage import LineageSnapshot, snapshot_projection
from beliefs.overlap import CheckedRow, OverlapInputs, check_overlap_inputs
from beliefs.record import AssessmentValue, RunValue
from beliefs.sealed import sealed
from beliefs.verification import Verification, active

__all__ = [
    "BELIEF_INPUT_DOMAIN",
    "RETRACTION_OVERTURNED",
    "RETRACTION_RESOLUTIONS",
    "RETRACTION_UPHELD",
    "Closure",
    "RetractionEnumeration",
    "build_closure",
    "checked_overlap",
]

BELIEF_INPUT_DOMAIN = "science.belief-input.v2"

RETRACTION_OVERTURNED = "overturned"
RETRACTION_UPHELD = "upheld"
RETRACTION_RESOLUTIONS: tuple[str, ...] = (RETRACTION_OVERTURNED, RETRACTION_UPHELD)
"""The closed resolution vocabulary a found retraction carries — a capture's
per-corpus fold (`epoch`) and the corpus-local enumeration (`corpus`) both
spell it here, so the closure member and both producers share one set."""


@sealed
@final
@dataclass(frozen=True)
class RetractionEnumeration:
    """A supplied closure member: the retraction search's result, as already
    resolved by its caller. `found` is `(ref, resolution)` pairs; `coverage`
    is the searched scope's declaration. Neither is computed here — an
    enumeration is only as good as its stated scope, and both halves travel
    together into the digest."""

    found: tuple[tuple[str, str], ...]
    coverage: tuple[str, ...]


@sealed
@final
@dataclass(frozen=True)
class Closure:
    """The belief input closure: an already encoder-ready projection (lists,
    not tuples; no `None` anywhere) and its digest."""

    projection: Mapping[str, object]

    def __post_init__(self) -> None:
        object.__setattr__(self, "projection", MappingProxyType(dict(self.projection)))

    def digest(self) -> str:
        return v1.digest(BELIEF_INPUT_DOMAIN, dict(self.projection))


def checked_overlap(
    inputs: OverlapInputs, searched: tuple[tuple[str, str], ...], retractions: RetractionEnumeration
) -> tuple[CheckedRow, ...]:
    """Derive withdrawal from the scoped resolutions, never from a supplied status."""
    upheld: dict[str, bool] = {}
    for ref, resolution in retractions.found:
        if resolution not in RETRACTION_RESOLUTIONS or (
            ref in upheld and upheld[ref] != (resolution == RETRACTION_UPHELD)
        ):
            raise MalformedRecord(f"malformed-overlap-input: invalid retraction resolution for {ref}")
        upheld[ref] = resolution == RETRACTION_UPHELD
    return check_overlap_inputs(inputs, searched=searched, upheld=upheld)


def build_closure(
    *,
    proposition: str,
    key: str,
    dependencies: DependencyEvidence,
    assessments: tuple[AssessmentValue, ...],
    runs: Mapping[str, RunValue],
    verifications: tuple[Verification, ...],
    snapshot: LineageSnapshot,
    producer_snapshot_identity: str,
    retractions: RetractionEnumeration,
    consulted: tuple[tuple[str, str], ...],
    binding: tuple[str, str],
    observed_facets: tuple[FacetRead, ...],
    overlap: OverlapInputs,
    acceptance_statement: str | None = None,
) -> Closure:
    """Build the closure over one proposition's belief inputs (the projection table).

    Computed from the record pool, filtered to `proposition`:

    * `assessment_facets` — `(identity, facet_digest)` pairs, sorted. The
      *pairing* is the member, not the bag of either half on its own (a keyed
      permutation must move the digest even when both bags stay identical).
    * `propositions` — the sorted claim identities of the matched assessments.
    * `verifications` — filtered to verifications naming a matched assessment,
      each row `(ref, scope, verdict, "active" | "superseded")`, sorted;
      "active" uses the same not-superseded rule as `verification.active`.
    * `observes` — the sorted dataset addresses of every `observes` input of
      every matched assessment's run. An address of `None` never enters: a
      curation-note observes input is already refused at the admission gate,
      and here it simply has nothing to digest.

    Supplied, not computed: `snapshot` (projected via `snapshot_projection`),
    `producer_snapshot_identity`, `retractions`, `consulted`, `binding`, and
    `observed_facets` (the reader's rows, always present).
    """
    ours = tuple(a for a in assessments if a.proposition == proposition and a.key() == key)
    identities = {a.identity() for a in (*ours, *dependencies.assessments.values())}
    relevant_verifications = tuple(v for v in verifications if v.assessment in identities)
    active_refs = {v.ref for v in active(relevant_verifications)}

    assessment_facets = sorted((a.identity(), a.facet_digest()) for a in ours)
    propositions = sorted({a.proposition for a in ours})
    verification_rows = sorted(
        (v.ref, v.scope, v.verdict, "active" if v.ref in active_refs else "superseded") for v in relevant_verifications
    )
    observes = sorted(
        address
        for a in ours
        for run_input in runs.get(a.run, RunValue("run:absent", "absent", ())).inputs
        if run_input.role == "observes"
        if (address := dataset_address(run_input.dataset)) is not None
    )

    projection: dict[str, object] = {
        "key": key,
        "dependencies": {
            "frozen": dependencies_projection(
                tuple(sorted({d.id: d for a in ours for d in a.dependencies}.values(), key=lambda d: d.id))
            ),
            "states": [
                [
                    id,
                    "ineligible" if isinstance(verdict, Ineligible) else "eligible",
                    verdict.reason if isinstance(verdict, Ineligible) else "",
                    list(verdict.concerns) if isinstance(verdict, Ineligible) else [],
                ]
                for id, verdict in sorted(dependencies.closure.verdicts.items())
            ],
            "reads": list(dependencies.closure.reads),
            "assessments": [
                [ref, a.identity(), a.facet_digest()] for ref, a in sorted(dependencies.assessments.items())
            ],
            "runs": [
                [ref, r.spec, [[i.role, dataset_address(i.dataset) or ""] for i in r.inputs]]
                for ref, r in sorted(dependencies.runs.items())
            ],
        },
        "assessment_facets": [list(pair) for pair in assessment_facets],
        "propositions": list(propositions),
        "verifications": [list(row) for row in verification_rows],
        "observes": list(observes),
        "lineage": snapshot_projection(snapshot),
        "producer_snapshot": producer_snapshot_identity,
        "retractions": {
            "found": [list(pair) for pair in retractions.found],
            "coverage": list(retractions.coverage),
        },
        "policy_binding": list(binding),
        "consulted": [list(pair) for pair in consulted],
        "observed_facets": [row.projection() for row in observed_facets],
    }
    if overlap.rows:
        projection["overlap"] = {
            "rule": DATASET_OVERLAP_DOMAIN,
            "rows": [
                [row.id, row.assertion.facet(), list(row.accepted_holders), list(row.retractions), row.status]
                for row in checked_overlap(overlap, overlap.searched, retractions)
            ],
        }
    if acceptance_statement is not None:
        projection["acceptance_policy"] = acceptance_statement
    return Closure(projection=projection)
