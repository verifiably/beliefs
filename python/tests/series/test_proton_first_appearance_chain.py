"""The proton and first-appearance candidates through the existing typing and series boundaries."""

from fractions import Fraction
from hashlib import sha256

import pytest
from candidate_contracts import proton_first_appearance_oracle, proton_first_appearance_profile

from beliefs import errors
from beliefs.boundary import RunRefused, execute_assessment_run
from beliefs.claim import Referent
from beliefs.classification_rule import ClassificationRule
from beliefs.estimand import RuleAnchor, check_series
from beliefs.projection import claim_identity
from beliefs.series.types import ElapsedAxis, SeriesRefused

from .candidate_case import FUNCTIONAL as TWO_WINDOW_FUNCTIONAL
from .candidate_case import HALO, POPULATION, hold, run_args
from .proton_first_appearance_case import (
    ANCHOR_KEYS,
    CHECKS,
    EXCESS_JOB,
    EXPECTED,
    FIRST_APPEARANCE,
    HOURS,
    OTHER_CLASS,
    PROTONS,
    checks_contract,
    excess_chain,
    freeze_excess,
    h1_claim,
    rebuild,
    run_excess,
)
from .test_excess_change import TWO_WINDOW_DESIGN, WINDOWS, calculate, lag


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
    spec = freeze_excess(chain)
    result = run_excess(chain, spec, tmp_path_factory.mktemp("proton-first-appearance"))
    result.spec = spec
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


def test_an_anchor_table_citing_another_rule_refuses(chain):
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
