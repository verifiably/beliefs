"""The proton and first-appearance candidates through the existing typing and series boundaries."""

import pytest
from candidate_contracts import proton_first_appearance_oracle, proton_first_appearance_profile

from beliefs import errors
from beliefs.claim import Referent
from beliefs.projection import claim_identity

from .candidate_case import HALO, POPULATION
from .proton_first_appearance_case import CHECKS, FIRST_APPEARANCE, PROTONS, checks_contract, h1_claim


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
