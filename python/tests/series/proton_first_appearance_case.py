"""Synthetic H1 referents and records; no catalogue row, monitor value or scientific assessment."""

from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, datetime, timedelta
from fractions import Fraction
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fixtures_cut3 import UNCONSULTED
from test_procedure import procedure

from beliefs.applicability import ScopedRestriction, build_applicability
from beliefs.claim import Claim, Referent, build_claim
from beliefs.classification_rule import ClassificationRule
from beliefs.contract.domain import parse_domain_contract
from beliefs.estimand import Control, Estimand, MeasuredBinding, RuleAnchor
from beliefs.measurement import Aspect, Measure, Observable
from beliefs.procedure import Implementation
from beliefs.restriction import TimeIntervalRestriction
from beliefs.series.codec import series_ref_from_projection
from beliefs.series.transport import event_retained_keys
from beliefs.spec import FrozenSpec, SpecInput

from .candidate_case import KM, CandidateChain, M, _build, _hold, freeze_chain, run_chain
from .fixtures import SeriesCase
from .test_excess_change import DESIGN, FUNCTIONAL, OPERATOR, TIMES, WINDOWS, hourly_samples, lag, require_layout

PROTONS = Referent(
    "plasma-populations/near-earth-solar-wind-protons", "plasma-population:near-earth-solar-wind-protons"
)
FIRST_APPEARANCE = Referent(
    "catalogue-anchors/cdaw-v2-c2-first-appearance", "catalogue-class:cdaw-v2-c2-first-appearance"
)
ASPECT = Aspect("plasma-populations/bulk-flow-speed", "plasma-aspect:bulk-flow-speed")
OBSERVABLE = Observable("si-brochure/speed", PROTONS.sort, ASPECT)
CHECKS = "proton-first-appearance-checks"
OTHER_CLASS = Referent(f"{CHECKS}/other-annotation-class", f"{CHECKS}:other-annotation-class")
ALL_SPECIES = f"{CHECKS}/all-species-plasma"

HOURS = range(-672, 3768)
START = datetime(2001, 3, 1, tzinfo=UTC)
EPOCH = ("2001-03-01T00:00:00Z", "2001-07-05T00:00:00Z")
ANCHOR_KEYS = ("t0", "t1500", "t3000")
EXPECTED = Fraction(-5, 2)
RULE_DEFINITION = (
    "Synthetic fixture rule: one member per invented first-appearance time. It reproduces no catalogue row."
)
MEASURING_DEFINITION = "Synthetic fixture measurement of proton speed. No instrument produced these values."
EXCESS_JOB = """import base64, json, pathlib
from fractions import Fraction
from beliefs.seeds import bind
seed = bind(config)
rule transform:
    input: config["series_descriptor"], config["series_table"], config["series_anchors"]
    output: "outputs/result.txt"
    run:
        seed(rule, wildcards, "model-initialization")
        windows = [tuple(Fraction(bound) for bound in pair.split(":")) for pair in config["windows_seconds"].split(",")]
        if len(windows) != 6:
            raise ValueError("the excess change needs exactly six windows")
        def offset(flank):
            shifts = [a - b for pair, center in zip(flank, windows[2:4]) for a, b in zip(pair, center)]
            if len(set(shifts)) != 1:
                raise ValueError("a flanking pair is not the translated central pair")
            return shifts[0]
        earlier, later = offset(windows[0:2]), offset(windows[4:6])
        if not (earlier < 0 < later and earlier == -later):
            raise ValueError("the flanking offsets are not equal and opposite, earlier first")
        view, table, anchors = (json.loads(pathlib.Path(path).read_bytes()) for path in input)
        payload = config["event_retained_keys"].removeprefix("event-keys.v1.")
        retained = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        values = table["channels"][view["channel"]]["values"]
        samples = [(Fraction(table["coordinates"][i]), values[i]) for i in view["selection"]]
        def mean(origin, window):
            chosen = [Fraction(value) for at, value in samples if origin + window[0] <= at < origin + window[1]]
            return sum(chosen) / len(chosen)
        excesses = []
        for row in anchors["rows"]:
            if row["key"] in retained:
                means = [mean(Fraction(row["coordinate"]), window) for window in windows]
                changes = [after - before for before, after in zip(means[0::2], means[1::2])]
                excesses.append(changes[1] - (changes[0] + changes[2]) / 2)
        pathlib.Path(output[0]).write_text(str(sum(excesses) / len(excesses)))
"""


def checks_contract(base):
    """Test-only sorts: a broader bearer that admits a speed, and another annotation class."""

    def sort(name, **extra):
        return {
            "binding": {"kind": "scheme", "scheme": CHECKS, "version": "1"},
            "identifier_class": {"prefix": CHECKS, "pattern": f"{CHECKS}:{name}"},
            **extra,
        }

    return parse_domain_contract(
        {
            "contract": CHECKS,
            "version": 1,
            "lineage": "genesis",
            "sorts": {
                "all-species-plasma": sort("all-species-plasma"),
                "other-annotation-class": sort("other-annotation-class", categories=["class"]),
            },
            "dimensions": {},
            "measurements": {"all-species-plasma": ["si-brochure/speed"]},
        },
        source="<test-only proton and first-appearance checks>",
        base=base,
        predecessor=None,
    )


def h1_claim(profile, **changes) -> Claim:
    arguments: dict[str, Any] = {
        "operator": OPERATOR,
        "roles": {"anchor": FIRST_APPEARANCE, "response": PROTONS},
        "layer": "statistical",
        "form": "polar",
        "polarity": "unsigned",
    }
    return build_claim(profile, **{**arguments, **changes})


def label(hour: int | Fraction) -> str:
    return (START + timedelta(seconds=int(hour * 3600))).isoformat().replace("+00:00", "Z")


def excess_chain(
    profile,
    *,
    epoch=EPOCH,
    windows=WINDOWS,
    functional=FUNCTIONAL,
    design=DESIGN,
    unit=KM,
    rule_definition=RULE_DEFINITION,
    measuring_definition=MEASURING_DEFINITION,
    anchor_keys=ANCHOR_KEYS,
    gap_value="9999",
    values: Callable[[list[Any]], list[Any]] | None = None,
    anchor_class=FIRST_APPEARANCE,
    repeated_time=False,
) -> CandidateChain:
    """Invented hourly speeds and three invented UTC anchor times on one clock-mapped elapsed axis.

    Missing samples stay markers whatever the unit or gap value."""
    case = SeriesCase()
    rule = _hold(
        case,
        ClassificationRule(
            classes=anchor_class.sort,
            reads=(),
            definition=rule_definition,
            external=None,
            implementation=None,
            annotator="synthetic fixture author, not the CDAW catalogue team",
        ),
    )
    measuring = _hold(case, assay(OBSERVABLE, definition=measuring_definition))
    estimator = _hold(
        case,
        procedure(
            kind="general/estimator",
            name="Synthetic mean excess change",
            definition="Synthetic fixture estimator over exactly six windows.",
            yields=(),
            validated_in="unknown",
            implementation=Implementation(
                "proton-first-appearance/Snakefile", "sha256:" + sha256(EXCESS_JOB.encode()).hexdigest()
            ),
        ),
    )
    preparation = case.procedure(
        kind="general/estimator",
        name="Invented clock and anchor preparation",
        definition="Synthetic fixture: one declared constant offset and the invented labels as given.",
    )
    clock = case.hold(
        {
            "format": "science.series-clock-map.v1",
            "convention": "utc-tai",
            "low": label(HOURS[0]),
            "high": label(HOURS[-1] + 2),
            "procedure": preparation,
            "segments": [{"from": label(HOURS[0]), "tai_minus_utc": 32}],
        }
    )
    origins = case.hold(
        {
            "format": "science.series-origins.v2",
            "origins": {"zero": {"label": "Invented epoch", "clock": {"map": clock, "epoch": label(0)}}},
        }
    )
    elapsed = {
        "kind": "elapsed",
        "unit": "si-brochure/second",
        "origin": {"source": origins, "key": "zero"},
        "basis": "clock-mapped",
    }
    absolute = {"kind": "absolute", "convention": "utc-label", "grid": "labels"}

    samples = hourly_samples(HOURS)
    if values is not None:
        samples = values(samples)
    samples = [gap_value if value == "9999" else value for value in samples]
    if unit == M:
        samples = [str(int(value) * 1000) if isinstance(value, str) else value for value in samples]
    table = {
        "format": "science.series-table.v2",
        "axis": {**elapsed, "grid": {"kind": "regular", "spacing": "3600"}},
        "coordinates": [str(hour * 3600 + 1800) for hour in HOURS],
        "support": [[str(hour * 3600), str((hour + 1) * 3600)] for hour in HOURS],
        "channels": {
            "signal": {
                "coordinates": {
                    "quantity_kind": "si-brochure/speed",
                    "unit": unit,
                    "value_type": "level",
                    "transformation": "general/identity",
                },
                "values": samples,
            }
        },
    }
    source_table = {
        **deepcopy(table),
        "axis": absolute,
        "coordinates": [label(hour + Fraction(1, 2)) for hour in HOURS],
        "support": [[label(hour), label(hour + 1)] for hour in HOURS],
    }
    times = (TIMES[0], TIMES[0], TIMES[2]) if repeated_time else TIMES
    provenance = {"procedure": preparation, "epoch_definition": "Invented first-appearance label"}

    def anchor_rows(coordinate):
        return [
            {
                "key": key,
                "class": {"sort": anchor_class.sort, "term": anchor_class.term},
                "coordinate": coordinate(hour),
                "source_epoch": label(hour),
            }
            for key, hour in zip(anchor_keys, times, strict=True)
        ]

    source_anchors = case.hold(
        {
            "format": "science.series-anchors.v2",
            "axis": absolute,
            "rule": rule,
            "rows": anchor_rows(label),
            "provenance": provenance,
        }
    )
    anchors = case.hold(
        {
            "format": "science.series-anchors.v2",
            "axis": elapsed,
            "rule": rule,
            "rows": anchor_rows(lambda hour: str(hour * 3600)),
            "provenance": provenance,
            "transform": {"source": source_anchors, "operation": "clock-map", "procedure": preparation},
        }
    )
    selection = list(range(len(HOURS)))
    held_table = case.hold(table)
    view = case.view(
        held_table,
        selection,
        anchors=anchors,
        transform={
            "source": case.view(case.hold(source_table), selection),
            "operation": "clock-map",
            "procedure": preparation,
        },
    )
    claim = h1_claim(profile)
    applicability = build_applicability(
        profile,
        claim,
        {"catalogue-anchors/anchor-epoch": ScopedRestriction("generic", TimeIntervalRestriction(*epoch))},
        snapshot=UNCONSULTED,
    )[0]
    bindings = {
        "response": MeasuredBinding(
            "response",
            None,
            Measure(OBSERVABLE, unit, None, "ratio", "level", "general/identity", measuring),
            None,
            None,
            series_ref_from_projection(view),
        ),
        "anchor": RuleAnchor(rule, (anchor_class,)),
        "lag": lag(windows),
    }
    control = Control("general/observational", (), design, "general/annotation-defined-anchors")
    estimand = _build(profile, claim, case, applicability, bindings, functional, control=control)
    assert estimand.event_coverage is not None

    def staged(ref):
        return "inputs/" + ref["resource"].split(":")[1] + ".json"

    parameters = {
        "series_descriptor": staged(view),
        "series_table": staged(held_table),
        "series_anchors": staged(anchors),
        "windows_seconds": ",".join(f"{low * 3600}:{high * 3600}" for low, high in windows),
        "event_retained_keys": event_retained_keys(estimand.event_coverage),
    }
    return CandidateChain(
        case, profile, claim, applicability, bindings, estimand, measuring, estimator, rule, parameters
    )


def assay(observable: Observable, *, definition="Synthetic fixture measurement."):
    return procedure(
        kind="general/assay",
        name="Synthetic fixture assay",
        definition=definition,
        yields=(observable,),
        validated_in="unknown",
    )


def rebuild(chain: CandidateChain, **overrides) -> Estimand:
    """Rebuild under the chain's own functional and design; November's `build` fixes the two-window design."""
    return _build(
        chain.profile,
        chain.claim,
        chain.case,
        chain.applicability,
        chain.bindings,
        chain.estimand.functional,
        **{"control": chain.estimand.control, **overrides},
    )


def input_roles(estimand: Estimand) -> tuple[SpecInput, ...]:
    """A clock-mapped table cannot be a simulation input, so both invented tables are derivations."""
    return tuple(
        SpecInput("reads", row.ref.dataset, "derivation" if row.format == "science.series-table.v2" else "annotation")
        for row in estimand.series_graph
    )


def freeze_excess(chain: CandidateChain, **options) -> FrozenSpec:
    return freeze_chain(chain, **{"input_roles": input_roles(chain.estimand), **options})


def run_excess(chain: CandidateChain, spec: FrozenSpec, root: Path, **options) -> SimpleNamespace:
    target = chain.estimand
    assert target.control is not None
    require_layout(target.functional, target.control.design, target.bindings["lag"])
    return run_chain(chain, spec, root, job=EXCESS_JOB, **options)
