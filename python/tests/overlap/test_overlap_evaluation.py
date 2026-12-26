"""A comparison is read only after eligibility, from the actual admitted identities."""

from dataclasses import replace

import pytest
from test_belief import DATASET_A, _held, scenario

from beliefs import evaluation
from beliefs.belief import AcceptanceContext, Belief, NoBelief, NotReached, Reached, Refused, evaluate_traced
from beliefs.errors import ContractDisagreement, MalformedRecord
from beliefs.overlap import OverlapInputs, OverlapRow
from beliefs.policy import PolicyImplementation

from .records import captured, gathered, witness


@pytest.mark.parametrize("bad", [True, False])
def test_keyed_refusal_retains_admitted_ids(tmp_path, bad):
    f = captured(tmp_path, bad=bad, disagree=True)
    result = evaluation.claim_view(f.view, f.proposition, **f.kwargs)
    key = f.assessments[0].key()
    answer = result.beliefs[key]
    assert isinstance(answer, Refused)
    assert answer.reason.startswith("malformed-input:" if bad else "consulted-contracts-disagree:")
    assert result.admissions[key] == Reached(frozenset(a.identity() for a in f.assessments))
    with pytest.raises(MalformedRecord if bad else ContractDisagreement):
        gathered(f)


def test_no_late_resolution_before_availability_or_admission(tmp_path, monkeypatch):
    f = captured(tmp_path, bad=True)
    monkeypatch.setattr(evaluation, "_resolve_overlap", lambda *_: pytest.fail("premature search"))
    for changed in ({"fixtures": {}}, {"implementations": {}}, {"observations": {}}):
        result = evaluation.claim_view(
            f.view, f.proposition, **replace(f, availability=replace(f.availability, **changed)).kwargs
        )
        key = f.assessments[0].key()
        assert isinstance(result.beliefs[key], NoBelief)
        assert isinstance(result.admissions[key], Reached if "observations" in changed else NotReached)


def supplied(bad):
    kw = scenario()
    v = witness()
    row = OverlapRow(v.id, v.facet(), ("outside",), ())
    evidence = OverlapInputs(((v.left, v.right),), (row,), {v.left: ("c1",), v.right: ("c1",)})
    if bad:
        evidence = replace(evidence, rows=(row, row))
    kw["records"] = replace(kw["records"], overlap=evidence)
    context = kw["context"]
    kw["context"] = replace(
        context, pins={**context.pins, "outside": replace(context.pins["c1"], science_contract="wrong")}
    )
    return kw


@pytest.mark.parametrize("bad", [True, False])
@pytest.mark.parametrize(
    "gate",
    [
        "binding",
        "acceptance",
        "contradiction",
        "pins",
        "fixtures",
        "implementations",
        "conformance",
        "unheld",
        "ineligible",
        "neutral",
        "late",
    ],
)
def test_pure_error_precedence(bad, gate):
    kw = supplied(bad)
    records, availability, context = kw["records"], kw["availability"], kw["context"]
    a, b = records.assessments
    if gate == "binding":
        kw["binding"] = None  # pyright: ignore[reportGeneralTypeIssues]
    elif gate == "acceptance":
        kw["context"] = replace(context, acceptance=AcceptanceContext("x", (), False))
    elif gate == "contradiction":
        kw["records"] = replace(records, assessments=(a, replace(a, outcome="refuted")))
    elif gate == "pins":
        kw["context"] = replace(context, node_corpus={a.identity(): ("outside",), b.identity(): ("c1",)})
    elif gate in {"fixtures", "implementations"}:
        kw["availability"] = replace(availability, **{gate: {}})
    elif gate == "conformance":
        identity = kw["binding"].implementation
        kw["availability"] = replace(
            availability, implementations={identity: PolicyImplementation(identity=identity, aggregate=lambda _: 999)}
        )
    elif gate == "unheld":
        kw["availability"] = replace(availability, observations={})
    elif gate == "ineligible":
        kw["records"] = replace(records, verifications=())
    elif gate == "neutral":
        kw["records"] = replace(
            records, assessments=(replace(a, outcome="inconclusive"), replace(b, outcome="inconclusive"))
        )
    elif bad:
        with pytest.raises(MalformedRecord, match="malformed-overlap-input"):
            evaluate_traced(**kw)
        return
    answer, admission = evaluate_traced(**kw)
    assert isinstance(admission, Reached if gate in {"late", "unheld", "ineligible", "neutral"} else NotReached)
    assert isinstance(
        answer, NoBelief if gate in {"fixtures", "implementations", "unheld", "ineligible", "neutral"} else Refused
    )
    if gate == "late":
        assert answer.reason.startswith("consulted-contracts-disagree")


def test_one_directional_vertex_requires_explicit_empty_search():
    kw = supplied(False)
    kw["availability"] = replace(kw["availability"], observations=_held(DATASET_A))
    with pytest.raises(MalformedRecord, match="malformed-overlap-input"):
        evaluate_traced(**kw)
    kw["records"] = replace(kw["records"], overlap=OverlapInputs((), (), {}))
    answer, _ = evaluate_traced(**kw)
    assert isinstance(answer, Belief) and answer.value == 1


@pytest.mark.parametrize("bad", [True, False])
def test_incomplete_scope_precedes_late_checks(bad):
    from beliefs.errors import ScopeEvidenceIncomplete

    kw = supplied(bad)
    evidence = kw["dependencies"]
    kw["dependencies"] = replace(evidence, closure=replace(evidence.closure, verdicts={}))
    with pytest.raises(ScopeEvidenceIncomplete):
        evaluate_traced(**kw)


@pytest.mark.parametrize("case", ["unknown", "disjoint", "withdrawn"])
def test_ancestor_only_endpoint_still_requires_compatible_pins(case):
    from test_belief import ADDRESS_A, ADDRESS_B, DATASET_C, _address

    from .test_pair import single

    kw = supplied(False)
    c = _address(DATASET_C)
    context = kw["context"]
    snapshot = replace(context.snapshot, bases={ADDRESS_A: single(ADDRESS_A, c)})
    kw["context"] = replace(context, snapshot=snapshot)
    v = (
        witness(c, ADDRESS_B, relation="unknown", basis="unresolved")
        if case == "unknown"
        else witness(c, ADDRESS_B, relation="shared" if case == "withdrawn" else "disjoint")
    )
    history = ()
    if case == "withdrawn":
        history = ("r",)
        kw["retractions"] = replace(kw["retractions"], found=(("r", "upheld"),))
    row = OverlapRow(v.id, v.facet(), ("c1",), history)
    searched = tuple(sorted(((min(ADDRESS_A, ADDRESS_B), max(ADDRESS_A, ADDRESS_B)), (v.left, v.right))))
    evidence = OverlapInputs(searched, (row,), {ADDRESS_B: ("c1",), c: ("outside",)})
    kw["records"] = replace(kw["records"], overlap=evidence)
    refused, _ = evaluate_traced(**kw)
    assert isinstance(refused, Refused) and refused.reason.startswith("consulted-contracts-disagree")
    kw["context"] = replace(kw["context"], pins={"c1": context.pins["c1"], "outside": context.pins["c1"]})
    answer, _ = evaluate_traced(**kw)
    assert isinstance(answer, Belief) and answer.overlap[0].rows[0].row.id == v.id


def test_missing_run_carrier_returns_absence_before_admission(tmp_path, monkeypatch):
    from domain_facet_fixtures import profile_with
    from fixtures.world_build import BETA
    from test_world_view import make_absent, split_evaluation_world, world_kwargs

    from beliefs.world.view import open_world_view

    world, roots, epoch = split_evaluation_world(tmp_path, ("run:run-a",))
    make_absent(roots, BETA)
    view = open_world_view(world, epoch)
    profile = profile_with()
    kw = world_kwargs(view, profile)
    monkeypatch.setattr(evaluation, "_directional", lambda *_: pytest.fail("admission on incomplete inputs"))
    result = evaluation.gather(
        view,
        "proposition:p",
        key="absent",
        observations=kw["availability"].observations,
        profile=profile,
        context=kw["context"],
        resolution=kw["resolution"],
        binding=kw["binding"],
    )
    assert result.absent and result.overlap == OverlapInputs((), (), {})


def test_one_failed_key_keeps_sibling_and_comparison_evidence(tmp_path):
    from fixtures_cut4 import raw_write, reopen

    from beliefs import stored

    f = captured(tmp_path, bad=True)
    first = f.assessments[0]
    node = stored.assessment_node(
        "sibling",
        title="Sibling",
        spec="other-spec",
        run="run:run-a",
        proposition=f.proposition,
        outcome="supported",
        interpretation_rule="different",
        target=first.target,
    )
    value = stored.assessment_value(node, profile=f.kwargs["profile"])
    raw_write(tmp_path, node)
    raw_write(
        tmp_path,
        stored.verification_node(
            "sibling",
            title="Sibling",
            assessment=value.identity(),
            assessment_ref=node.id,
            scope="clean-environment",
            verdict="passed",
        ),
    )
    result = evaluation.claim_view(reopen(tmp_path), f.proposition, **f.kwargs)
    assert isinstance(result.beliefs[first.key()], Refused)
    assert isinstance(result.beliefs[value.key()], Belief)
    assert result.admissions[value.key()] == Reached(frozenset({value.identity()}))
    assert len(result.pairs) == 1 and result.pairs[0].evidence is not None
    assert all(kind != "dataset-overlap" for kind, _ in result.pairs[0].evidence.read_trace)


@pytest.mark.parametrize("calibrated", [False, True])
def test_model_ignores_dataset_pairs_while_calibration_searches_empirical_ancestors(tmp_path, calibrated):
    from fixtures_cut3 import freeze_context, spec_draft, spec_rules, typed_estimand
    from fixtures_cut4 import raw_write, reopen
    from test_belief import ADDRESS_A, ADDRESS_B
    from test_dependency_closure import calibration_fixture
    from test_standing import model_context

    from beliefs import stored
    from beliefs.projection import project_claim
    from beliefs.spec import freeze

    from .test_pair import single

    if calibrated:
        f, _ = calibration_fixture(tmp_path)
        first = f.assessments[0]
        target = first.target
        proposition = f.proposition
        rule = first.interpretation_rule
        raw_write(tmp_path, stored.dataset_overlap_node(witness(), title="Basis match"))
    else:
        f = captured(tmp_path, bad=True)
        records, model, claim = model_context()
        spec = freeze(
            spec_draft(estimand=typed_estimand(claim=claim, records=records), standing="model", model=model.id),
            held_rules=spec_rules(),
            **{**freeze_context(), "records": records, "claim": claim},
        )
        for record in records.nodes.values():
            if not f.view.holds(record.id):
                raw_write(tmp_path, record)
        prop = stored.proposition_node("prediction", title="Prediction", claim=project_claim(claim))
        raw_write(tmp_path, prop)
        proposition = prop.id
        target = spec.assessed_target
        rule = spec.interpretation_rule

    for name in ("second",) if calibrated else ("first", "second"):
        run = stored.run_node(name, title=name, spec="spec-" + name)
        node = stored.assessment_node(
            name,
            title=name,
            spec="spec-" + name,
            run=run.id,
            proposition=proposition,
            outcome="supported",
            interpretation_rule=rule,
            target=target,
        )
        value = stored.assessment_value(node, profile=f.kwargs["profile"])
        for record in (
            run,
            node,
            stored.verification_node(
                name,
                title=name,
                assessment=value.identity(),
                assessment_ref=node.id,
                scope="clean-environment",
                verdict="passed",
            ),
        ):
            raw_write(tmp_path, record)
    snapshot = replace(f.context.snapshot, bases={ADDRESS_A: single(ADDRESS_A, ADDRESS_B)})
    context = replace(f.context, snapshot=snapshot, pins={**f.context.pins, f.view.corpus_id: f.context.pins["c1"]})
    result = evaluation.evaluate_over(reopen(tmp_path), proposition, **replace(f, context=context).kwargs)
    assert isinstance(result, Belief) and result.value == 1
    assert bool(result.overlap) == calibrated
