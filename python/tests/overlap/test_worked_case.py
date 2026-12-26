"""Two complete synthetic roots with an aggregate comparison of whole series."""

import hashlib
import json
from dataclasses import replace
from itertools import combinations
from pathlib import Path

import pytest
from authority import ACTOR
from fixtures.world_receipts import hold_shipped, publish, world_over
from fixtures_cut4 import reopen
from profiles import pins_for
from test_belief import (
    ADDRESS_A,
    ADDRESS_B,
    DATASET_A,
    DATASET_B,
    DATASET_C,
    PROFILE,
    _address,
    _assessment,
    _held,
    _run,
    scenario,
)
from test_evaluation import PROPOSITION_REF, _fixture
from test_relocation import CONSOLIDATE_FIELDS, MOVE_FIELDS
from test_retract import retraction_for
from test_snapshot_retraction import writer_at

from beliefs import evaluation, relocation, stored
from beliefs.belief import AcceptancePolicy, Belief, Reached, evaluate, evaluate_traced
from beliefs.dataset_overlap import dataset_overlap
from beliefs.errors import DeletionKindExcluded
from beliefs.overlap import OverlapInputs, OverlapRow
from beliefs.policy import BELIEF_V1
from beliefs.verification import Verification
from beliefs.world.view import open_world_view


def _comparison(reverse=False):
    data = (Path(__file__).parents[1] / "fixtures" / "array-comparison.json").read_bytes()
    pin = hashlib.sha256(data).hexdigest()
    assert pin == "9bbe0d606410dd972470e0eda22acda3155bdcdaf2d88406aaade1d5fa06b3f4"
    report = json.loads(data)
    a, b = (report["synthetic_datasets"][s] for s in ("GSE24080", "GSE31161"))
    assert (a["address"], b["address"]) == (ADDRESS_A, ADDRESS_B)
    assert (a["arrays"], b["arrays"], report["shared_arrays"]) == (559, 1038, 541)
    assert (a["unique"], b["unique"], report["shared_gsm_ids"]) == (18, 497, 0)
    left, right = (b, a) if reverse else (a, b)
    return dataset_overlap(
        left=left["address"],
        right=right["address"],
        unit="measurement",
        relation="shared",
        basis="measurement-match",
        recorded_by=ACTOR,
        evidence={
            "locator": "fixture:array-comparison.json",
            "sha256": pin,
            "method": report["method"],
            "span": report["span"],
        },
    )


def _seed(root):
    writer = writer_at(root, PROFILE)
    fixture = _fixture(writer, PROPOSITION_REF)
    context = replace(fixture.context, pins={writer.corpus_id: pins_for(PROFILE)}, node_corpus={})
    return writer, replace(fixture, context=context)


def _read(f, view, *, acceptance=None):
    key = f.assessments[0].key()
    result = evaluation.claim_view(view, f.proposition, **f.kwargs, acceptance=acceptance)
    assert result.admissions == {key: Reached(frozenset(a.identity() for a in f.assessments))}
    answer = result.beliefs[key]
    assert isinstance(answer, Belief)
    inputs = evaluation.gather(
        view, f.proposition, key=key, observations=f.availability.observations, **f.gather_kwargs, acceptance=acceptance
    )
    assert inputs.closure().digest() == answer.belief_input_digest
    assert set(inputs.read_trace) <= inputs.declared_refs()
    return answer, inputs


def _mint(writer, reverse=False):
    return writer.add(stored.dataset_overlap_node(_comparison(reverse), title="Shared arrays"))


@pytest.mark.parametrize("reverse", [False, True])
def test_two_supports_and_replay_after_withdrawal(tmp_path, reverse):
    writer, f = _seed(tmp_path)
    before, miss = _read(f, reopen(tmp_path))
    assert before.value == 2 and before.overlap == ()
    assert "overlap" not in miss.closure().projection
    node = _mint(writer, reverse)
    linked, cut = _read(f, reopen(tmp_path))
    assert linked.value == 1 and linked.belief_input_digest != before.belief_input_digest
    (pair,) = linked.overlap
    assert pair.certification.state == "independent" and pair.state == "shared-source" and pair.edge
    assert (pair.a, pair.b) == tuple(sorted(a.identity() for a in f.assessments))
    assert pair.witnesses == (node.id,)
    (verdict,) = pair.rows
    assert verdict.row.status == "active" and verdict.row.assertion == _comparison()
    assert {verdict.row.assertion.left, verdict.row.assertion.right} == {ADDRESS_A, ADDRESS_B}
    with pytest.raises(DeletionKindExcluded):
        writer.delete(node.id)
    assert _read(f, reopen(tmp_path))[0] == linked
    withdrawal = writer.retract(retraction_for(node))
    after, latest = _read(f, reopen(tmp_path))
    assert after.value == 2 and after.belief_input_digest != linked.belief_input_digest
    assert latest.closure().projection["overlap"] == {
        "rule": "science.dataset-overlap.v1",
        "rows": [[node.id, _comparison().facet(), [writer.corpus_id], [withdrawal.id], "withdrawn"]],
    }
    pool = cut.records()
    replay = evaluate(
        proposition=f.proposition,
        key=cut.key,
        records=replace(pool, assessments=pool.assessments[::-1], verifications=pool.verifications[::-1]),
        dependencies=cut.dependencies,
        context=replace(f.context, snapshot=cut.snapshot),
        availability=f.availability,
        retractions=cut.retractions,
        binding=f.binding,
        profile=PROFILE,
    )
    assert replay == linked


def test_move_and_consolidation_change_visibility(tmp_path):
    source, f = _seed(tmp_path / "source")
    target = writer_at(tmp_path / "target", PROFILE)
    for address in (ADDRESS_A, ADDRESS_B):
        target.add(source.read_view.get(address))
    node = _mint(source)
    assert _read(f, reopen(source.root))[0].value == 1
    moved, outgoing, incoming = relocation.move(source, target, node.id, **MOVE_FIELDS)
    roots = {w.corpus_id: w.root for w in (source, target)}
    world = world_over(tmp_path, roots)
    bindings = hold_shipped(world)

    def check_visibility():
        local, local_inputs = _read(f, reopen(source.root))
        assert local.value == 2 and not local.overlap and not local_inputs.retractions.found
        view = open_world_view(world, publish(world, tuple(roots), bindings))
        context = replace(
            f.context,
            producer_snapshot_identity=view.producer_snapshot_identity(),
            pins=dict.fromkeys(roots, pins_for(PROFILE)),
        )
        captured = replace(f, context=context)
        accepted, _ = _read(captured, view)
        assert accepted.value == 1
        row = accepted.overlap[0].rows[0].row
        assert row.id == node.id and row.assertion.recorded_by == ACTOR
        assert row.accepted_holders == (target.corpus_id,)
        policy = AcceptancePolicy(lambda holder, ref: holder != target.corpus_id, "source only")
        rejected, _ = _read(captured, view, acceptance=policy)
        assert rejected.value == 2 and rejected.overlap == ()
        assert rejected.acceptance is not None
        assert rejected.acceptance.excluded == ((target.corpus_id, node.id),)

    check_visibility()
    duplicate = _mint(source, reverse=True)
    kept, first, second = relocation.consolidate((target, moved.id), (source, duplicate.id), **CONSOLIDATE_FIELDS)
    assert kept.id == node.id
    for left, right, operation in ((outgoing, incoming, "move"), (first, second, "consolidate")):
        assert left.operation == right.operation == operation
        assert left.event_token == right.event_token
        assert left.entries[0].subject == right.entries[0].subject == node.id
    check_visibility()


@pytest.mark.parametrize(
    "outcomes, scores",
    [
        (("supported", "supported"), (2, 1)),
        (("supported", "refuted"), (0, 0)),
        (("refuted", "refuted", "supported"), (-1, 0)),
    ],
)
def test_link_only_the_two_series(outcomes, scores):
    graphs = []

    def aggregate(problem):
        graphs.append(problem)
        return BELIEF_V1.aggregate(problem)

    datasets = (DATASET_A, DATASET_B, DATASET_C)[: len(outcomes)]
    addresses = sorted(map(_address, datasets))
    assessments = tuple(_assessment(f"spec-{i}", f"run-{i}", outcome) for i, outcome in enumerate(outcomes))
    ids = tuple(a.identity() for a in assessments)
    pool = replace(
        scenario()["records"],
        assessments=assessments,
        verifications=tuple(
            Verification(ref=f"v-{i}", assessment=ref, scope="clean-environment", verdict="passed")
            for i, ref in enumerate(ids)
        ),
        runs={a.run: _run(a.run, a.spec, d) for a, d in zip(assessments, datasets, strict=True)},
    )
    kwargs = scenario(records=pool)
    context = kwargs["context"]
    kwargs["context"] = replace(
        context, snapshot=replace(context.snapshot, roots=tuple(addresses)), node_corpus=dict.fromkeys(ids, ("c1",))
    )
    kwargs["availability"] = replace(
        kwargs["availability"],
        observations=_held(*datasets),
        implementations={BELIEF_V1.identity: replace(BELIEF_V1, aggregate=aggregate)},
    )
    value = _comparison()
    row = OverlapRow(value.id, value.facet(), ("c1",), ())
    for linked, score in zip((False, True), scores, strict=True):
        evidence = OverlapInputs(
            tuple(combinations(addresses, 2)),
            (row,) if linked else (),
            {ADDRESS_A: ("c1",), ADDRESS_B: ("c1",)} if linked else {},
        )
        kwargs["records"] = replace(pool, overlap=evidence)
        answer, admission = evaluate_traced(**kwargs)
        assert admission == Reached(frozenset(ids))
        assert isinstance(answer, Belief) and answer.value == score
        assert {v.assessment for v in graphs[-1].vertices} == set(ids)
        assert graphs[-1].edges == ((tuple(sorted(ids[:2])),) if linked else ())
        assert tuple(p.witnesses for p in answer.overlap) == (((value.id,),) if linked else ())
