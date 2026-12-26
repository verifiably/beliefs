"""Shared corpus write-recording and admissible-assessment builders for Python tests."""

from __future__ import annotations

from typing import ClassVar

from authority import ACTOR, FULL
from dataset_fixtures import pinned
from nodes.core.write_plan import DefaultExecutor
from profiles import BASE

from beliefs import stored
from beliefs.corpus import CorpusWriter, ReadView, require_pins_agree
from beliefs.runrecord import GuardedCommit

__all__ = [
    "OperationRecorder",
    "Recorder",
    "admissible",
    "observed_dataset",
]


class Recorder:
    """Every plan that reaches an executor, applied through the substrate's own
    best-effort executor so later reads see the result."""

    plans: ClassVar[list[list]] = []

    def __init__(self, root):
        self._inner = DefaultExecutor(root)

    def execute(self, plan) -> None:
        Recorder.plans.append(list(plan))
        self._inner.execute(plan)


class OperationRecorder:
    def __init__(self, root, *, authority=FULL, profile=BASE, intent_digest="ab" * 32):
        self.root = root
        self.profile = profile
        self._inner = DefaultExecutor(root)
        self.authority = authority
        self.intent_digest = intent_digest
        self.intents = []
        self.executed = []
        self.fulfilling = []

    def append_intent(self, payload: bytes) -> str:
        require_pins_agree(self.root, self.profile)
        self.intents.append(payload)
        return self.intent_digest

    def preflight(self, plan) -> None:
        pass

    def execute(self, plan) -> None:
        require_pins_agree(self.root, self.profile)
        self.executed.append(list(plan))
        self._inner.execute(plan)

    def execute_fulfilling(self, plan, fulfills: str) -> str:
        require_pins_agree(self.root, self.profile)
        self.fulfilling.append((list(plan), fulfills))
        self._inner.execute(plan)
        return "r" * 64

    def execute_fulfilling_guarded(self, plan, fulfills: str, *, guard, fallback):
        require_pins_agree(self.root, self.profile)
        reason = guard(ReadView.opened_at(self.root))
        self.fulfilling.append((list(plan if reason is None else fallback(reason)), fulfills))
        return GuardedCommit("r" * 64, reason)


def observed_dataset(seed="raw"):
    return stored.dataset_node(
        title=seed,
        resources=pinned(seed),
        empirical_observation={"locator": "instrument:fixture", "attested_by": ACTOR},
    )


def admissible(writer: CorpusWriter, *, observes=True):
    from domain_facet_fixtures import BIOLOGY_CLAIM, _claim_of, estimand_for
    from fixtures_cut3 import MEASUREMENT_RECORDS, spec_draft, spec_rules

    from beliefs.applicability import Applicability
    from beliefs.spec import SpecInput, freeze

    dataset_node = observed_dataset()
    dataset_node.facets[stored.EMPIRICAL_OBSERVATION_FACET]["attested_by"] = writer.authority.actor
    stored.stamp_semantic_identity(dataset_node)
    dataset = writer.add(dataset_node)
    proposition = writer.add(stored.proposition_node("p1", title="p1", claim=BIOLOGY_CLAIM))
    e = estimand_for(BIOLOGY_CLAIM)
    draft = spec_draft(
        target=proposition.id,
        estimand=e,
        applicability=Applicability({}),
        input_roles=(SpecInput("observes", dataset.id, "observation"),),
    )
    for dependency in e.dependencies:
        writer.add(MEASUREMENT_RECORDS.read(dependency.id))
    from beliefs.estimand import MeasuredBinding

    response = e.bindings["response"]
    assert isinstance(response, MeasuredBinding)
    spec = freeze(
        draft,
        held_rules=spec_rules(),
        profile=writer.profile,
        claim=_claim_of(BIOLOGY_CLAIM),
        records=MEASUREMENT_RECORDS,
        rule_procedures={draft.interpretation_rule: response.measure.procedure},
    )
    writer.add(stored.analysis_spec_node(spec))
    run = writer.add(stored.run_node("r1", title="r1", spec=spec.identity, observes=[dataset.id] if observes else []))
    return stored.assessment_node(
        "a1",
        title="a1",
        spec=spec.identity,
        run=run.id,
        proposition=proposition.id,
        outcome="supported",
        interpretation_rule=spec.interpretation_rule,
        target=spec.assessed_target,
    )
