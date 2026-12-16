"""Late damage never changes a corpus answer already determined by an earlier gate."""

from dataclasses import replace

import pytest
from fixtures_cut4 import raw_write, reopen

from beliefs import evaluation, stored
from beliefs.belief import AcceptancePolicy, NoBelief, NotReached, Reached, Refused
from beliefs.policy import BELIEF_V1

from .records import captured


@pytest.mark.parametrize("bad", [False, True])
@pytest.mark.parametrize(
    "gate,reason",
    [
        ("pins", "consulted-contracts-disagree"),
        ("fixtures", "unavailable-fixtures-unheld"),
        ("implementations", "unavailable-policy-unheld"),
        ("conformance", "implementation-fails-fixtures"),
        ("unheld", "unavailable-input-unheld"),
        ("unverified", "no-eligible-assessment"),
        ("neutral", "no-directional-outcome"),
    ],
)
def test_earlier_result_and_trace_survive_late_damage(tmp_path, monkeypatch, bad, gate, reason):
    f = captured(tmp_path, bad=bad, disagree=True)
    availability = f.availability
    acceptance = None
    admission = NotReached()
    if gate == "pins":
        context = replace(f.context, node_corpus={a.identity(): ("c1", f.view.corpus_id) for a in f.assessments})
        f = replace(f, context=context)
    elif gate in {"fixtures", "implementations"}:
        availability = replace(availability, **{gate: {}})
    elif gate == "conformance":
        broken = replace(BELIEF_V1, aggregate=lambda _: 999)
        availability = replace(availability, implementations={broken.identity: broken})
    elif gate == "unheld":
        availability = replace(availability, observations={})
        admission = Reached(frozenset())
    elif gate == "unverified":
        acceptance = AcceptancePolicy(lambda holder, ref: not ref.startswith("verification:"), "no verifications")
        admission = Reached(frozenset())
    else:
        for ref in ("assessment:a-1", "assessment:a-2"):
            node = f.view.get(ref)
            node.facets[stored.ASSESSMENT_FACET]["outcome"] = "inconclusive"
            raw_write(tmp_path, stored.stamp_semantic_identity(node))
        f = replace(f, view=reopen(tmp_path))
        admission = Reached(frozenset(a.identity() for a in f.assessments))
    monkeypatch.setattr(evaluation, "_resolve_overlap", lambda *_: pytest.fail("early read of comparisons"))
    f = replace(f, availability=availability)
    answer, actual = evaluation.evaluate_over_traced(f.view, f.proposition, **f.kwargs, acceptance=acceptance)
    assert isinstance(answer, Refused if gate in {"pins", "conformance"} else NoBelief)
    assert answer.reason.split(":")[0] == reason
    assert actual == admission
