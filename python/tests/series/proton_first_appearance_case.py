"""Synthetic H1 referents and records; no catalogue row, monitor value or scientific assessment."""

from typing import Any

from beliefs.claim import Claim, Referent, build_claim
from beliefs.contract.domain import parse_domain_contract
from beliefs.measurement import Aspect, Observable

from .test_excess_change import OPERATOR

PROTONS = Referent(
    "plasma-populations/near-earth-solar-wind-protons", "plasma-population:near-earth-solar-wind-protons"
)
FIRST_APPEARANCE = Referent(
    "catalogue-anchors/cdaw-v2-c2-first-appearance", "catalogue-class:cdaw-v2-c2-first-appearance"
)
ASPECT = Aspect("plasma-populations/bulk-flow-speed", "plasma-aspect:bulk-flow-speed")
OBSERVABLE = Observable("si-brochure/speed", PROTONS.sort, ASPECT)
CHECKS = "proton-first-appearance-checks"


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
