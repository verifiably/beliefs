"""A test-only six-window comparison on invented hourly samples."""

from dataclasses import replace
from decimal import Decimal
from fractions import Fraction
from statistics import mean

import pytest
from candidate_contracts import STATIC, candidate_history, candidate_profile, general_successor_history, time_successor
from fixtures_cut3 import UNCONSULTED
from test_procedure import procedure

from beliefs import errors, stored
from beliefs.applicability import build_applicability
from beliefs.claim import build_claim
from beliefs.classification_rule import ClassificationRule
from beliefs.contract.domain import parse_domain_contract
from beliefs.estimand import (
    Control,
    LagBinding,
    MeasuredBinding,
    OutputSpec,
    RuleAnchor,
    ValueReference,
    build_estimand,
    check_series,
    diagnose_event_coverage,
)
from beliefs.measurement import Measure
from beliefs.profile import compile_profile
from beliefs.projection import project_claim
from beliefs.restriction import IntervalRestriction
from beliefs.series.codec import series_ref_from_projection
from beliefs.series.coverage import CoverageRow, EventCoverage

from .candidate_case import FUNCTIONAL as TWO_WINDOW_FUNCTIONAL
from .candidate_case import HALO, KM, OBSERVABLE, POPULATION
from .fixtures import SeriesCase

OPERATOR = "general/event-locked-excess-change"
FUNCTIONAL = "general/mean-within-anchor-excess-change"
DESIGN = "general/within-anchor-flanking-comparisons"
TWO_WINDOW_DESIGN = "general/within-anchor-windows"
HOUR = "si-brochure/hour"
WINDOWS = ((-672, -648), (-624, -528), (-24, 0), (24, 120), (624, 648), (672, 768))
TIMES = (0, 1500, 3000)


def lag(windows=WINDOWS, unit=HOUR):
    return LagBinding(
        unit,
        tuple(IntervalRestriction(unit, Fraction(low), Fraction(high), True, False) for low, high in windows),
    )


def test_november_alone_lacks_the_operator(base_contract):
    with pytest.raises(errors.ProfileError, match=f"no operator '{OPERATOR}'"):
        candidate_profile(base_contract).operator(OPERATOR)


@pytest.fixture(scope="module")
def profile(base_contract):
    general = general_successor_history(
        base_contract, fragments=("general-event-locked", "general-event-locked-excess")
    )[-1].contract
    admission = parse_domain_contract(
        {
            "contract": "excess-example",
            "version": 1,
            "lineage": "genesis",
            "sorts": {},
            "dimensions": {},
            "instantiations": {
                "example": {"template": OPERATOR, "roles": {"anchor": [HALO.sort], "response": [POPULATION.sort]}}
            },
            "estimands": {"instantiation:example": {"forms": ["event-locked"], "conditioning_sorts": []}},
        },
        base=base_contract,
        predecessor=None,
        source="<test-only excess change>",
    )
    domains = [candidate_history(name, base_contract).contract for name in STATIC]
    return compile_profile(base_contract, [general, time_successor(base_contract)[1], *domains, admission])


def claim(profile, **form):
    return build_claim(
        profile, operator=OPERATOR, roles={"anchor": HALO, "response": POPULATION}, layer="statistical", **form
    )


def test_claim_forms(profile):
    polar = project_claim(claim(profile, form="polar", polarity="unsigned"))
    null = project_claim(claim(profile, form="null"))
    assert polar["qualifiers"] == null["qualifiers"] == {}
    assert (polar["form"], polar["polarity"]) == ("polar", "unsigned")
    assert (null["form"], null["polarity"]) == ("null", "inapt")
    with pytest.raises(errors.PolarityRefused):
        claim(profile, form="null", polarity="unsigned")


def hourly_samples(hours):
    means = (
        (100, 108, 200, 205, 300, 308),
        (400, 402, 500, 505, 600, 612),
        (700, 701, 800, 980, 900, 903),
    )
    values: list[object] = ["9999"] * len(hours)
    for time, row in zip(TIMES, means, strict=True):
        for (low, high), value in zip(WINDOWS, row, strict=True):
            start = hours.index(time + low)
            end = start + high - low
            values[start:end] = [str(value - 1), *([str(value)] * (high - low - 2)), str(value + 1)]
    values[-2] = {"missing": True}
    return values


@pytest.fixture(scope="module")
def example(profile):
    case = SeriesCase()
    rule = stored.classification_rule_node(
        ClassificationRule(
            classes=HALO.sort,
            reads=(),
            definition="Assign the example class to three invented times.",
            external=None,
            implementation=None,
            annotator="synthetic fixture author",
        )
    )
    assay = stored.procedure_node(
        procedure(kind="general/assay", name="Invented hourly speed", yields=(OBSERVABLE,), validated_in="unknown")
    )
    case.records.nodes.update({rule.id: rule, assay.id: assay})
    axis = {"kind": "elapsed", "unit": "si-brochure/second", "origin": case.origin(), "basis": "synthetic"}
    hours = range(-672, 3768)
    table = case.table(
        [str(h * 3600 + 1800) for h in hours],
        axis={**axis, "grid": {"kind": "regular", "spacing": "3600"}},
        support=[[str(h * 3600), str((h + 1) * 3600)] for h in hours],
        channels={
            "signal": {
                "coordinates": {
                    "quantity_kind": "si-brochure/speed",
                    "unit": KM,
                    "value_type": "level",
                    "transformation": "general/identity",
                },
                "values": hourly_samples(hours),
            }
        },
    )
    anchors = case.hold(
        {
            "format": "science.series-anchors.v2",
            "provenance": {
                "procedure": case.procedure(kind="general/estimator", name="Invented anchor preparation"),
                "epoch_definition": "Synthetic onset",
            },
            "axis": axis,
            "rule": rule.id,
            "rows": [
                {"key": f"t{h}", "coordinate": str(h * 3600), "class": {"sort": HALO.sort, "term": HALO.term}}
                for h in TIMES
            ],
        }
    )
    view = case.view(table, list(range(len(hours))), anchors=anchors)
    response = MeasuredBinding(
        "response",
        None,
        Measure(OBSERVABLE, KM, None, "ratio", "level", "general/identity", assay.id),
        None,
        None,
        series_ref_from_projection(view),
    )
    polar = claim(profile, form="polar", polarity="unsigned")
    applicability = build_applicability(profile, polar, {}, snapshot=UNCONSULTED)[0]

    def build(*, functional=FUNCTIONAL, design=DESIGN, windows=WINDOWS):
        return build_estimand(
            profile,
            polar,
            form="event-locked",
            coverage_policy="complete-windows",
            functional=functional,
            bindings={"anchor": RuleAnchor(rule.id, (HALO,)), "response": response, "lag": lag(windows)},
            outputs={"estimate": OutputSpec("response-difference", "real")},
            reference=ValueReference(Decimal(0)),
            control=Control("general/observational", (), design, "general/annotation-defined-anchors"),
            uncertainty="interval",
            assumptions=(),
            calibration=None,
            applicability=applicability,
            snapshot=UNCONSULTED,
            records=case.records,
            series_evidence=case.evidence(),
        )[0]

    return case, build


def test_target_and_coverage(example):
    _, build = example
    target = build()
    assert (target.operator, target.functional) == (OPERATOR, FUNCTIONAL)
    assert target.control == Control("general/observational", (), DESIGN, "general/annotation-defined-anchors")
    assert target.bindings["response"].measure.unit == KM
    bound = target.bindings["lag"]
    assert bound.unit == "si-brochure/hour"
    assert all(w.unit == bound.unit and w.low_closed and not w.high_closed for w in bound.windows)
    assert tuple((w.low, w.high) for w in bound.windows) == (
        (-672, -648),
        (-624, -528),
        (-24, 0),
        (24, 120),
        (624, 648),
        (672, 768),
    )
    assert target.outputs == {"estimate": OutputSpec("response-difference", "real")}
    assert target.reference == ValueReference(Decimal(0))
    assert target.uncertainty == "interval"
    complete = ("complete",) * 6
    assert target.event_coverage == EventCoverage(
        "complete-windows",
        (
            CoverageRow("t0", complete),
            CoverageRow("t1500", complete),
            CoverageRow("t3000", (*complete[:5], "missing-value")),
        ),
    )


def require_layout(functional, design, bound_lag):
    if functional != FUNCTIONAL:
        raise ValueError("wrong functional")
    if design != DESIGN:
        raise ValueError("wrong design")
    if bound_lag != lag():
        raise ValueError("wrong lag")


def calculate(target, profile, case):
    bindings = target.bindings
    require_layout(target.functional, target.control.design, bindings["lag"])
    evidence = case.evidence()
    (series,) = check_series(target, profile=profile, records=case.records, evidence=evidence)
    checked = diagnose_event_coverage(
        bindings["response"],
        bindings["anchor"],
        bindings["lag"],
        coverage_policy="complete-windows",
        profile=profile,
        records=case.records,
        evidence=evidence,
    )
    assert checked.coverage == target.event_coverage

    def sample_mean(window):
        values = []
        for position in window.positions:
            value = series.values[position]
            assert isinstance(value, Fraction)
            values.append(value)
        return mean(values)

    votes = {}
    for key, windows in zip(checked.retained_keys, checked.memberships, strict=True):
        earlier, earlier_after, before, after, later, later_after = map(sample_mean, windows)
        flanks = (earlier_after - earlier) + (later_after - later)
        votes[key] = (after - before) - flanks / 2
    return votes, mean(votes.values())


def test_excess_change_uses_only_common_complete_times(profile, example):
    case, build = example
    votes, average = calculate(build(), profile, case)
    assert tuple(votes.items()) == (("t0", -3), ("t1500", -2))
    assert average == Fraction(-5, 2)


def test_two_window_functional_has_fixed_arity(example):
    _, build = example
    with pytest.raises(errors.EstimandError, match="event window arity mismatch"):
        build(functional=TWO_WINDOW_FUNCTIONAL)


def test_kernel_accepts_old_pair_but_calculation_refuses_it(profile, example):
    case, build = example
    target = build(functional=TWO_WINDOW_FUNCTIONAL, design=TWO_WINDOW_DESIGN, windows=WINDOWS[2:4])
    assert target.operator == OPERATOR
    assert target.bindings["lag"] == lag(WINDOWS[2:4])
    with pytest.raises(ValueError, match="wrong functional"):
        calculate(target, profile, case)


def test_wrong_functional_alone():
    # Kernel arity prevents building this particular mismatch on six windows.
    with pytest.raises(ValueError, match="wrong functional"):
        require_layout(TWO_WINDOW_FUNCTIONAL, DESIGN, lag())


def test_wrong_design_alone(profile, example):
    case, build = example
    target = build(design=TWO_WINDOW_DESIGN)
    with pytest.raises(ValueError, match="wrong design"):
        calculate(target, profile, case)


@pytest.mark.parametrize(
    "windows",
    [
        WINDOWS[:-1],
        (*WINDOWS, (0, 24)),
        (WINDOWS[1], WINDOWS[0], *WINDOWS[2:]),
        ((-671, -648), *WINDOWS[1:]),
    ],
    ids=["five", "seven", "permuted", "shifted"],
)
def test_wrong_windows(profile, example, windows):
    case, build = example
    target = build(windows=windows)
    with pytest.raises(ValueError, match="wrong lag"):
        calculate(target, profile, case)


def test_wrong_unit_or_closure():
    with pytest.raises(ValueError, match="wrong lag"):
        require_layout(FUNCTIONAL, DESIGN, lag(unit="si-brochure/second"))
    first, *rest = lag().windows
    with pytest.raises(ValueError, match="wrong lag"):
        require_layout(FUNCTIONAL, DESIGN, LagBinding(HOUR, (replace(first, high_closed=True), *rest)))
