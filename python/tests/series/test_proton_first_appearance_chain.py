"""The proton and first-appearance candidates through the existing typing and series boundaries."""

from collections import Counter
from dataclasses import replace
from fractions import Fraction
from hashlib import sha256

import pytest
from candidate_contracts import proton_first_appearance_oracle, proton_first_appearance_profile
from test_audit import _stated_optionals, run_publication

from beliefs import errors, stored
from beliefs.assess import build_assessment
from beliefs.boundary import RunRefused, execute_assessment_run
from beliefs.claim import Referent
from beliefs.classification_rule import ClassificationRule
from beliefs.corpus import _StandingRecords
from beliefs.estimand import MeasuredBinding, RuleAnchor, check_series
from beliefs.measurement import Aspect, Measure, Observable
from beliefs.projection import claim_identity, project_claim
from beliefs.record import AssessmentValue
from beliefs.register import AssumptionsRegister
from beliefs.series.types import ElapsedAxis, SeriesRefused
from beliefs.spec import SpecInput, revise
from beliefs.standing import check_standing

from .candidate_case import FUNCTIONAL as TWO_WINDOW_FUNCTIONAL
from .candidate_case import HALO, KM, POPULATION, RULES, M, hold, run_args
from .proton_first_appearance_case import (
    ALL_SPECIES,
    ANCHOR_KEYS,
    ASPECT,
    CHECKS,
    EXCESS_JOB,
    EXPECTED,
    FIRST_APPEARANCE,
    HOURS,
    OTHER_CLASS,
    PROTONS,
    assay,
    checks_contract,
    excess_chain,
    freeze_excess,
    h1_claim,
    input_roles,
    rebuild,
    run_excess,
)
from .test_chains import key_for
from .test_excess_change import TWO_WINDOW_DESIGN, WINDOWS, calculate, lag
from .test_portability import writer_at


@pytest.fixture(scope="module")
def profile(base_contract):
    return proton_first_appearance_profile(base_contract, extra=(checks_contract(base_contract),))


def test_the_checks_contract_adds_only_test_sorts_and_a_measurement(base_contract, profile):
    reviewed = proton_first_appearance_profile(base_contract)
    assert set(profile.activated_contracts) == {*reviewed.activated_contracts, CHECKS}
    assert set(profile.sorts) - set(reviewed.sorts) == {
        f"{CHECKS}/all-species-plasma",
        f"{CHECKS}/other-annotation-class",
    }
    for table in ("templates", "bridges", "dimensions", "instantiations", "estimands", "functionals", "designs"):
        assert getattr(profile, table).keys() == getattr(reviewed, table).keys()


def test_the_h1_claim_has_the_pinned_identity_with_and_without_the_checks(base_contract, profile):
    pinned = proton_first_appearance_oracle()["claim"]["digest"]
    for active in (proton_first_appearance_profile(base_contract), profile):
        assert claim_identity(h1_claim(active)) == pinned


REFUSALS = {
    "halo-term": (
        {"roles": {"anchor": Referent(FIRST_APPEARANCE.sort, HALO.term), "response": PROTONS}},
        errors.IdentifierClassMismatch,
        "'catalogue-class:cdaw-halo-cme' is outside the identifier class",
    ),
    "all-species-term": (
        {"roles": {"anchor": FIRST_APPEARANCE, "response": Referent(PROTONS.sort, POPULATION.term)}},
        errors.IdentifierClassMismatch,
        "'plasma-population:near-earth-solar-wind' is outside the identifier class",
    ),
    "halo-sort": (
        {"roles": {"anchor": HALO, "response": PROTONS}},
        errors.UndeclaredSort,
        "no sort 'catalogue-anchors/cdaw-halo-cme'",
    ),
    "all-species-sort": (
        {"roles": {"anchor": FIRST_APPEARANCE, "response": POPULATION}},
        errors.UndeclaredSort,
        "no sort 'plasma-populations/near-earth-solar-wind'",
    ),
    "swapped-roles": (
        {"roles": {"anchor": PROTONS, "response": FIRST_APPEARANCE}},
        errors.UninstantiatedTemplate,
        "no instantiation of 'general/event-locked-excess-change' admits a claim with sorts",
    ),
    "causal-layer": ({"layer": "causal"}, errors.InadmissibleLayer, "'causal' is not among them"),
    "signed-null": ({"form": "null"}, errors.PolarityRefused, "there is no polarity to supply"),
}


@pytest.mark.parametrize("name", REFUSALS)
def test_each_single_substitution_refuses(profile, name):
    change, error, message = REFUSALS[name]
    with pytest.raises(error, match=message):
        h1_claim(profile, **change)


@pytest.fixture(scope="module")
def chain(profile):
    return excess_chain(profile)


COMPLETE = ("complete",) * 6


def coverage(target):
    assert target.event_coverage is not None
    return [(row.key, row.windows) for row in target.event_coverage.report]


def test_the_six_window_target_binds_a_clock_mapped_response(profile, chain):
    target = chain.estimand
    (series,) = check_series(target, profile=profile, records=chain.case.records, evidence=chain.case.evidence())
    assert isinstance(series.axis, ElapsedAxis) and series.axis.basis == "clock-mapped"
    assert target.bindings["anchor"].classes == (chain.claim.roles["anchor"],) == (FIRST_APPEARANCE,)
    assert target.bindings["lag"] == lag()
    assert coverage(target) == [
        ("t0", COMPLETE),
        ("t1500", COMPLETE),
        ("t3000", (*COMPLETE[:5], "missing-value")),
    ]


@pytest.fixture(scope="module")
def ran(chain, tmp_path_factory):
    proposition = stored.proposition_node(
        "proton-first-appearance", title="Synthetic H1 proposition", claim=project_claim(chain.claim)
    )
    spec = freeze_excess(chain, target=proposition.id)
    result = run_excess(chain, spec, tmp_path_factory.mktemp("proton-first-appearance"))
    result.spec, result.proposition = spec, proposition
    return result


def test_the_chain_emits_the_excess_change_and_replays(profile, chain, ran):
    votes, average = calculate(chain.estimand, profile, chain.case)
    assert tuple(votes.items()) == (("t0", -3), ("t1500", -2))
    assert average == EXPECTED
    assert ran.emitted == "-5/2"
    assert dict(ran.original.run.result.outputs) == {"outputs/result.txt": "sha256:" + sha256(b"-5/2").hexdigest()}
    assert ran.original.run.result == ran.replayed.run.result
    assert (ran.verification.verdict, ran.verification.scope) == ("passed", "same-environment")


def test_another_annotation_class_cannot_anchor_the_claim(profile):
    with pytest.raises(errors.EstimandNotAdmitted, match="anchor classes must equal the nonempty linked claim role"):
        excess_chain(profile, anchor_class=OTHER_CLASS)


def test_a_repeated_anchor_time_refuses(profile):
    with pytest.raises(SeriesRefused, match="anchor keys are unique and coordinates strictly increase"):
        excess_chain(profile, repeated_time=True)


def test_an_anchor_table_citing_another_rule_refuses(profile):
    chain = excess_chain(profile)
    other = hold(
        chain,
        ClassificationRule(
            classes=FIRST_APPEARANCE.sort,
            reads=(),
            definition="Synthetic fixture rule, a different wording.",
            external=None,
            implementation=None,
            annotator="synthetic fixture author",
        ),
    )
    with pytest.raises(SeriesRefused, match="RuleAnchor rule/classes disagree with the anchor table"):
        rebuild(chain, bindings={**chain.bindings, "anchor": RuleAnchor(other, (FIRST_APPEARANCE,))})


SEVEN = (*WINDOWS, (0, 24))
SHIFTED_WINDOW = (WINDOWS[0], (-623, -527), *WINDOWS[2:])
SHIFTED_FLANK = ((-671, -647), (-623, -527), *WINDOWS[2:])
LAYOUTS = {
    "five": ({"windows": WINDOWS[:-1]}, "wrong lag"),
    "seven": ({"windows": SEVEN}, "wrong lag"),
    "permuted": ({"windows": (WINDOWS[1], WINDOWS[0], *WINDOWS[2:])}, "wrong lag"),
    "shifted": ({"windows": SHIFTED_WINDOW}, "wrong lag"),
    "november": (
        {"windows": WINDOWS[2:4], "functional": TWO_WINDOW_FUNCTIONAL, "design": TWO_WINDOW_DESIGN},
        "wrong functional",
    ),
}


@pytest.mark.parametrize("name", LAYOUTS)
def test_the_estimating_procedure_refuses_other_layouts_the_kernel_freezes(profile, tmp_path, name):
    change, message = LAYOUTS[name]
    chain = excess_chain(profile, **change)
    spec = freeze_excess(chain)
    with pytest.raises(ValueError, match=message):
        run_excess(chain, spec, tmp_path)
    assert not list(tmp_path.iterdir())


BYPASSES = {
    "seven": SEVEN,
    "shifted-window": SHIFTED_WINDOW,
    "shifted-flank": SHIFTED_FLANK,
    "central-flanks": WINDOWS[2:4] * 3,
    "later-flank-first": (*WINDOWS[4:6], *WINDOWS[2:4], *WINDOWS[0:2]),
}


@pytest.mark.parametrize("name", BYPASSES)
def test_the_job_itself_refuses_other_layouts_without_the_guard(profile, tmp_path, name):
    chain = excess_chain(profile, windows=BYPASSES[name])
    outcome = execute_assessment_run(**run_args(chain, freeze_excess(chain), tmp_path, job=EXCESS_JOB))
    # The minimal policy reports no job text, so each layout here is one that a single check in the job stops.
    assert isinstance(outcome, RunRefused)
    assert outcome.reason == "execution-failed"


def _at(hour, samples, value):
    return [value if HOURS[index] in hour else old for index, old in enumerate(samples)]


def test_an_incomplete_time_cannot_vote_whatever_its_central_change(profile, chain, tmp_path):
    changed = excess_chain(profile, values=lambda samples: _at(range(3024, 3120), samples, "90000"))
    assert changed.estimand.event_coverage == chain.estimand.event_coverage
    assert changed.parameters["event_retained_keys"] == chain.parameters["event_retained_keys"]
    assert changed.parameters["series_table"] != chain.parameters["series_table"]
    assert run_excess(changed, freeze_excess(changed), tmp_path, with_replay=False).emitted == "-5/2"


def test_the_exclusion_is_what_protects_the_estimate(profile, tmp_path):
    filled = excess_chain(profile, values=lambda samples: [v if isinstance(v, str) else "903" for v in samples])
    assert coverage(filled.estimand) == [(key, COMPLETE) for key in ANCHOR_KEYS]
    votes, average = calculate(filled.estimand, profile, filled.case)
    assert tuple(votes) == ANCHOR_KEYS
    assert average == Fraction(173, 3)
    assert Fraction(run_excess(filled, freeze_excess(filled), tmp_path, with_replay=False).emitted) == average


def test_only_an_aspect_admitted_speed_of_the_protons_is_the_response(chain):
    response = chain.estimand.bindings["response"]
    assert isinstance(response, MeasuredBinding) and response.proxy is None
    assert response.measure.observable == Observable("si-brochure/speed", PROTONS.sort, ASPECT)


MEASURES = {
    "another-bearer": (
        Observable("si-brochure/speed", ALL_SPECIES),
        KM,
        errors.ProxyRequired,
        "a bearer change requires a proxy model",
    ),
    "another-quantity": (
        Observable("si-brochure/duration", PROTONS.sort),
        "si-brochure/second",
        errors.MeasurementNotAdmitted,
        "the source bearer and quantity kind are not admitted",
    ),
    "another-aspect": (
        Observable("si-brochure/speed", PROTONS.sort, Aspect(FIRST_APPEARANCE.sort, FIRST_APPEARANCE.term)),
        KM,
        errors.AspectNotAdmitted,
        "is not admitted for 'si-brochure/speed'",
    ),
}


@pytest.mark.parametrize("name", MEASURES)
def test_each_other_measure_refuses_in_the_response_role(profile, name):
    chain = excess_chain(profile)
    observable, unit, error, message = MEASURES[name]
    measure = Measure(observable, unit, None, "ratio", "level", "general/identity", hold(chain, assay(observable)))
    response = chain.bindings["response"]
    assert isinstance(response, MeasuredBinding)
    response = replace(response, measure=measure)
    with pytest.raises(error, match=message):
        rebuild(chain, bindings={**chain.bindings, "response": response})


CHANGES = {
    "anchor-epoch": {"epoch": ("2001-03-01T00:00:00Z", "2001-08-01T00:00:00Z")},
    "rule": {"rule_definition": "Synthetic fixture rule, second wording."},
    "anchor-row": {"anchor_keys": ("t0", "t1500", "t3000-renamed")},
    "lag-windows": {"windows": ((-672, -648), (-624, -552), (-24, 0), (24, 96), (624, 648), (672, 744))},
    "procedure": {"measuring_definition": "Synthetic fixture measurement, second wording."},
    "unit": {"unit": M},
    "table-byte": {"gap_value": "9998"},
}


@pytest.mark.parametrize("name", CHANGES)
def test_each_target_change_keeps_the_claim_and_moves_the_frozen_target(profile, chain, name):
    changed = excess_chain(profile, **CHANGES[name])
    before, after = freeze_excess(chain), freeze_excess(changed)
    assert (
        claim_identity(changed.claim) == changed.estimand.claim == claim_identity(chain.claim) == chain.estimand.claim
    )
    assert before.identity != after.identity
    assert key_for(before) != key_for(after)
    moved = before.assessed_target.applicability != after.assessed_target.applicability
    assert moved == (name == "anchor-epoch")


def test_every_series_record_is_read_and_nothing_is_observed(chain, ran):
    formats = {row.ref.dataset: row.format for row in chain.estimand.series_graph}
    assert Counter((formats[i.dataset], i.role, i.mode) for i in ran.spec.input_roles) == {
        ("science.series-view.v2", "reads", "annotation"): 2,
        ("science.series-anchors.v2", "reads", "annotation"): 2,
        ("science.series-origins.v2", "reads", "annotation"): 1,
        ("science.series-clock-map.v1", "reads", "annotation"): 1,
        ("science.series-table.v2", "reads", "derivation"): 2,
    }
    assert {i.dataset for i in ran.original.run.recipe.inputs} == {i.dataset for i in ran.spec.input_roles}


def observing(chain, *datasets):
    declared = input_roles(chain.estimand)
    assert set(datasets) <= {i.dataset for i in declared}
    return tuple(SpecInput("observes", i.dataset, "observation") if i.dataset in datasets else i for i in declared)


def test_an_anchor_table_cannot_be_declared_observed(chain):
    anchors = [row.ref.dataset for row in chain.estimand.series_graph if row.format == "science.series-anchors.v2"]
    for dataset in anchors:
        with pytest.raises(
            errors.UnfreezableSpec, match="series datasets require exactly one compatible explicit input role/mode"
        ):
            freeze_excess(chain, input_roles=observing(chain, dataset))


def response_table(chain):
    (series,) = check_series(
        chain.estimand, profile=chain.profile, records=chain.case.records, evidence=chain.case.evidence()
    )
    return series.descriptor.table.dataset


def test_the_response_table_cannot_be_observed_without_a_standing_adapter(chain):
    with pytest.raises(SeriesRefused, match="evidence-unavailable: observed series table requires an empirical-stand"):
        freeze_excess(chain, input_roles=observing(chain, response_table(chain)))


@pytest.fixture
def writer(chain, tmp_path):
    writer = writer_at(tmp_path / "corpus", chain.profile)
    for node in chain.case.records.nodes.values():
        writer.add(node)
    return writer


def test_the_response_table_cannot_be_observed_without_existing_standing(chain, ran, writer):
    with pytest.raises(errors.UnfreezableSpec, match="requires existing empirical standing"):
        revise(
            ran.spec,
            edits={"input_roles": observing(chain, response_table(chain))},
            held_rules=RULES,
            rule_procedures={ran.spec.interpretation_rule: chain.estimator},
            recorded_failures=frozenset(),
            profile=chain.profile,
            claim=chain.claim,
            records=_StandingRecords(writer.read_view),
            series_evidence=chain.case.evidence(),
        )


def test_empirical_standing_refuses_without_an_observed_input(chain, ran):
    with pytest.raises(errors.StandingRefused, match="empirical needs an observes input of mode observation"):
        check_standing(
            ran.spec,
            chain.claim,
            profile=chain.profile,
            records=chain.case.records,
            empirical=lambda _: True,
            assessments=lambda _: True,
        )


def test_the_assessment_write_refuses_without_an_observed_input(chain, ran, writer):
    writer.add(ran.proposition)
    for namespace, identity in chain.profile.activated_contracts.items():
        writer.add(stored.assumptions_register_node(AssumptionsRegister(f"{namespace}:{identity}", None, {})))
    writer.add(stored.analysis_spec_node(ran.spec))
    writer.add(run_publication(ran.original.run))
    rule = RULES[ran.spec.interpretation_rule]
    derived = build_assessment(
        ran.original.run, specs={ran.spec.identity: ran.spec}, implementations={rule.identity: rule}
    )
    assert isinstance(derived, AssessmentValue)
    node = stored.assessment_node(
        "proton-first-appearance-assessment",
        title="Synthetic H1 assessment",
        spec=derived.spec,
        run=stored.typed_ref("run", ran.original.run.address()),
        proposition=ran.proposition.id,
        outcome=derived.outcome,
        interpretation_rule=derived.interpretation_rule,
        **_stated_optionals(derived),
    )
    with pytest.raises(errors.EligibilityUnmet, match="has no observes input"):
        writer.add(node)
