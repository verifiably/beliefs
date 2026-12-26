"""Gathered, corpus and pure answers commit to exactly the same selected evidence."""

from dataclasses import replace

import pytest
from fixtures_cut4 import raw_write, reopen
from test_local_standing import retracts

from beliefs import evaluation, stored
from beliefs.belief import Belief, evaluate

from .records import captured, gathered, witness


@pytest.mark.parametrize("history", ["none", "withdraw", "counter"])
def test_receipt_tracks_exact_withdrawal_and_counters(tmp_path, history):
    f = captured(tmp_path)
    value = witness()
    withdrawal = retracts(f.view.get(value.id), "withdraw")
    if history != "none":
        raw_write(tmp_path, withdrawal)
    if history == "counter":
        raw_write(tmp_path, retracts(withdrawal, "counter"))
    f = replace(f, view=reopen(tmp_path))
    inputs = gathered(f)
    answer = evaluation.evaluate_over(f.view, f.proposition, **f.kwargs)
    replay = evaluate(
        proposition=f.proposition,
        key=inputs.key,
        records=inputs.records(),
        dependencies=inputs.dependencies,
        context=replace(f.context, snapshot=inputs.snapshot),
        availability=f.availability,
        retractions=inputs.retractions,
        binding=f.binding,
        profile=f.kwargs["profile"],
    )
    assert isinstance(answer, Belief) and answer == replay
    assert answer.value == (2 if history == "withdraw" else 1)
    assert inputs.closure().digest() == answer.belief_input_digest
    assert inputs.closure().projection["overlap"] == {
        "rule": "science.dataset-overlap.v1",
        "rows": [
            [
                value.id,
                value.facet(),
                [f.view.corpus_id],
                [] if history == "none" else [withdrawal.id],
                "withdrawn" if history == "withdraw" else "active",
            ]
        ],
    }
    assert answer.overlap[0].rows[0].row.assertion == value
    assert set(inputs.read_trace) <= inputs.declared_refs()
    assert ("dataset-overlap", value.id) in inputs.read_trace
    assert ("dataset-overlap", "undeclared") not in inputs.declared_refs()
    assert len(inputs.retractions.found) == {"none": 0, "withdraw": 1, "counter": 2}[history]


def test_third_observation_selects_countered_evidence_without_moving_count():
    from itertools import combinations

    from test_belief import (
        ADDRESS_A,
        ADDRESS_B,
        DATASET_A,
        DATASET_B,
        DATASET_C,
        _address,
        _assessment,
        _held,
        _run,
        scenario,
    )

    from beliefs.overlap import OverlapInputs, OverlapRow
    from beliefs.verification import Verification

    base = scenario()
    third = _assessment("spec-c", "run-c")
    pool = base["records"]
    records = replace(
        pool,
        assessments=(*pool.assessments, third),
        runs={**pool.runs, third.run: _run(third.run, third.spec, DATASET_C)},
        verifications=(
            *pool.verifications,
            Verification(ref="v-c", assessment=third.identity(), scope="clean-environment", verdict="passed"),
        ),
    )
    kw = scenario(records=records)
    before = evaluate(**kw)
    c = _address(DATASET_C)
    value = witness(ADDRESS_A, c)
    searched = tuple(combinations(sorted((ADDRESS_A, ADDRESS_B, c)), 2))
    row = OverlapRow(value.id, value.facet(), ("extra",), ("r",))
    evidence = OverlapInputs(searched, (row,), {ADDRESS_A: ("c1",), c: ("c1",)})
    kw["records"] = replace(records, overlap=evidence)
    kw["availability"] = replace(kw["availability"], observations=_held(DATASET_A, DATASET_B, DATASET_C))
    kw["retractions"] = replace(kw["retractions"], found=(("counter", "upheld"), ("r", "overturned")))
    context = kw["context"]
    pin = context.pins["c1"]
    kw["context"] = replace(context, pins={"c1": pin, "extra": pin})
    after = evaluate(**kw)
    assert isinstance(before, Belief) and isinstance(after, Belief)
    assert before.value == after.value == 2
    assert before.belief_input_digest != after.belief_input_digest
    assert not before.overlap and after.overlap[0].witnesses == (value.id,)
    kw["context"] = replace(context, pins={"c1": pin, "extra": replace(pin, science_contract="wrong")})
    from beliefs.belief import Refused

    assert isinstance(evaluate(**kw), Refused)


def test_receipt_changes_with_issuer_pin_holder_or_history_but_not_endpoint_attribution():
    from test_belief import scenario

    from beliefs.overlap import OverlapInputs, OverlapRow

    def digest(value, *, issuer="c1", endpoint="c1", history=()):
        kw = scenario()
        row = OverlapRow(value.id, value.facet(), (issuer,), tuple(ref for ref, _ in history))
        evidence = OverlapInputs(((value.left, value.right),), (row,), {value.left: (endpoint,), value.right: ("c1",)})
        kw["records"] = replace(kw["records"], overlap=evidence)
        kw["retractions"] = replace(kw["retractions"], found=history)
        kw["context"] = replace(kw["context"], pins={k: kw["context"].pins["c1"] for k in ("c1", "extra")})
        result = evaluate(**kw)
        assert isinstance(result, Belief)
        return result.belief_input_digest

    value = witness()
    assert digest(value) == digest(value, endpoint="extra")
    assert (
        len(
            {
                digest(value),
                digest(witness(recorded_by="another")),
                digest(witness(evidence={**value.evidence.facet(), "sha256": "b" * 64})),
                digest(value, issuer="extra"),
                digest(value, history=(("r", "upheld"),)),
                digest(value, history=(("r", "overturned"),)),
            }
        )
        == 6
    )


def test_rejected_or_unrelated_rows_leave_receipt_unchanged(tmp_path):
    from test_evaluation import PROPOSITION_REF, _address, _fixture

    from beliefs.belief import AcceptancePolicy

    f = _fixture(tmp_path, PROPOSITION_REF)
    value = witness()
    policy = AcceptancePolicy(lambda holder, ref: ref != value.id, "exclude comparison")

    def result():
        answer = evaluation.evaluate_over(reopen(tmp_path), f.proposition, acceptance=policy, **f.kwargs)
        assert isinstance(answer, Belief)
        return answer.belief_input_digest

    baseline = result()
    raw_write(tmp_path, stored.dataset_overlap_node(value, title="Excluded"))
    raw_write(tmp_path, stored.dataset_overlap_node(witness(_address("a"), _address("c")), title="Other"))
    assert result() == baseline


def test_undeclared_late_read_is_detectable(tmp_path, monkeypatch):
    f = captured(tmp_path)
    real = evaluation._resolve_overlap

    def extra(*args):
        evidence, history, trace = real(*args)
        return evidence, history, (*trace, ("dataset-overlap", "extra"))

    monkeypatch.setattr(evaluation, "_resolve_overlap", extra)
    inputs = gathered(f)
    assert set(inputs.read_trace) - inputs.declared_refs() == {("dataset-overlap", "extra")}


def test_only_third_dataset_heldness_changes_the_world_receipt(tmp_path):
    from fixtures.world_build import ALPHA, BETA, GAMMA
    from fixtures.world_receipts import corpora, hold_shipped, publish, world_over
    from profiles import pins_for
    from test_belief import ADDRESS_A, DATASET_C, PROFILE, _address
    from test_evaluation import PROPOSITION_REF, _fixture, _observations

    from beliefs.belief import Refused
    from beliefs.errors import ContractDisagreement
    from beliefs.world.view import open_world_view

    f = _fixture(tmp_path / "seed", PROPOSITION_REF)
    a = f.assessments[0]
    run = stored.run_node("third", title="Third run", spec="spec-c", observes=[_address(DATASET_C)])
    third = stored.assessment_node(
        "third",
        title="Third",
        spec="spec-c",
        run=run.id,
        proposition=f.proposition,
        outcome="supported",
        interpretation_rule=a.interpretation_rule,
        target=a.target,
    )
    value = stored.assessment_value(third, profile=PROFILE)
    verification = stored.verification_node(
        "third",
        title="Third verification",
        assessment=value.identity(),
        assessment_ref=third.id,
        scope="clean-environment",
        verdict="passed",
    )
    node = stored.dataset_overlap_node(witness(ADDRESS_A, _address(DATASET_C)), title="A and C")
    withdrawal = retracts(node, "withdraw")
    counter = retracts(withdrawal, "counter")
    records = tuple(f.view.iter_stored())
    roots = corpora(
        tmp_path,
        {
            ALPHA: (*(n for n in records if n.kind != "dataset"), run, third, verification),
            BETA: tuple(n for n in records if n.kind == "dataset"),
            GAMMA: (node, withdrawal, counter),
        },
    )
    world = world_over(tmp_path, roots)
    view = open_world_view(world, publish(world, tuple(roots), hold_shipped(world)))
    pin = pins_for(PROFILE)
    context = replace(
        f.context,
        producer_snapshot_identity=view.producer_snapshot_identity(),
        pins=dict.fromkeys(roots, pin),
        node_corpus={},
    )
    bad = replace(context, pins={**context.pins, GAMMA: replace(pin, science_contract="other")})
    digests = set()
    for held in (False, True):
        observations = _observations("a", "b", "c") if held else _observations("a", "b")
        for supplied in (context, bad):
            cut = replace(
                f, view=view, availability=replace(f.availability, observations=observations), context=supplied
            )
            answer = evaluation.evaluate_over(view, cut.proposition, **cut.kwargs)
            if held and supplied is bad:
                assert isinstance(answer, Refused) and answer.reason.startswith("consulted-contracts-disagree")
                with pytest.raises(ContractDisagreement):
                    gathered(cut)
                continue
            inputs = gathered(cut)
            assert isinstance(answer, Belief) and answer.value == 2
            assert inputs.closure().digest() == answer.belief_input_digest
            assert {ref for ref, _ in inputs.retractions.found} == ({withdrawal.id, counter.id} if held else set())
            if held:
                (pair,) = answer.overlap
                assert pair.witnesses == (node.id,) and pair.rows[0].row.accepted_holders == (GAMMA,)
                assert "overlap" in inputs.closure().projection
                assert answer.belief_input_digest not in digests
            else:
                assert not answer.overlap and "overlap" not in inputs.closure().projection
            digests.add(answer.belief_input_digest)
    assert len(digests) == 2
