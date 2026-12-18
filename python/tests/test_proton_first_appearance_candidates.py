"""Unshipped proton and first-appearance declarations: pins, registers and explicit activation."""

import json
import re

import pytest
from candidate_contracts import (
    EXCESS_FRAGMENTS,
    GENERAL_SOURCE_ID,
    PROTON_FIRST_APPEARANCE,
    ROOT,
    STATIC,
    candidate_history,
    candidate_profile,
    general_successor_history,
    oracle,
    proton_first_appearance_oracle,
    proton_first_appearance_profile,
    time_successor,
)

from beliefs import errors
from beliefs.claim import Referent, build_claim
from beliefs.contract.shipped import load_domain_history
from beliefs.identity import v1
from beliefs.projection import claim_identity, project_claim
from beliefs.register import register_entry_keys, register_identity
from beliefs.resolution import TermOutcome, build_snapshot

KEYS = {
    "plasma-populations": {
        "sort:plasma-populations/near-earth-solar-wind-protons",
        "sort:plasma-populations/bulk-flow-speed",
        "measurement:plasma-populations/near-earth-solar-wind-protons",
        "aspect:plasma-populations/bulk-flow-speed",
    },
    "catalogue-anchors": {
        "sort:catalogue-anchors/cdaw-v2-c2-first-appearance",
        "dimension:catalogue-anchors/anchor-epoch",
        "instantiation:catalogue-anchors/first-appearance-anchored-proton-response",
        "estimand:instantiation:catalogue-anchors/first-appearance-anchored-proton-response",
    },
}
SOURCES = {
    "plasma-populations": "urn:beliefs:definitions:plasma-population-measurement-admissions",
    "catalogue-anchors": "urn:beliefs:definitions:catalogue-anchor-admissions",
}
TERMS = {
    "plasma-populations/near-earth-solar-wind-protons": "plasma-population:near-earth-solar-wind-protons",
    "plasma-populations/bulk-flow-speed": "plasma-aspect:bulk-flow-speed",
    "catalogue-anchors/cdaw-v2-c2-first-appearance": "catalogue-class:cdaw-v2-c2-first-appearance",
}


@pytest.mark.parametrize("namespace", STATIC)
def test_each_genesis_and_register_match_the_oracle(base_contract, namespace):
    (row,) = [
        r
        for r in proton_first_appearance_oracle()["candidates"]
        if r["contract_path"].endswith(f"/{namespace}/DOMAIN.yaml")
    ]
    assert ROOT / row["contract_path"] == PROTON_FIRST_APPEARANCE / namespace / "DOMAIN.yaml"
    revision = candidate_history(namespace, base_contract, root=PROTON_FIRST_APPEARANCE)
    contract, register = revision.contract, revision.register
    assert contract.content_identity == row["contract_identity"]
    assert contract.defining_source is not None
    assert contract.defining_source.id == row["source_id"] == SOURCES[namespace]
    assert register_identity(register) == row["register_identity"]
    assert register.describes == f"{namespace}:{contract.content_identity}"
    assert register.previous is None
    assert set(register.entries) == register_entry_keys(contract) == KEYS[namespace]
    for entry in register.entries.values():
        assert entry.status == "provisional"
        assert entry.collapses and entry.licenses and entry.not_established


@pytest.mark.parametrize("alter", ["missing", "extra"])
@pytest.mark.parametrize("namespace", STATIC)
def test_an_altered_register_refuses_for_coverage(base_contract, namespace, alter):
    key = min(KEYS[namespace])

    def read(path):
        text = (PROTON_FIRST_APPEARANCE / namespace / path).read_text()
        if path != "REGISTER.json":
            return text
        register = json.loads(text)
        if alter == "missing":
            del register["entries"][key]
        else:
            register["entries"][f"sort:{namespace}/undeclared"] = register["entries"][key]
        return json.dumps(register)

    with pytest.raises(errors.ProfileError, match="entry coverage mismatch"):
        load_domain_history(namespace, base=base_contract, read_text=read)


def test_profile_activates_exactly_four_lineages_with_pinned_identities(base_contract):
    pins = proton_first_appearance_oracle()
    profile = proton_first_appearance_profile(base_contract)
    genesis, speed = time_successor(base_contract)
    assert genesis.content_identity == pins["speed_successor"]["predecessor_identity"]
    assert speed.content_identity == pins["speed_successor"]["contract_identity"]
    assert pins["general_successor_identity"] == oracle()["general_excess_successor"]["contract_identity"]
    assert dict(profile.activated_contracts) == {
        "general": pins["general_successor_identity"],
        "si-brochure": pins["speed_successor"]["contract_identity"],
        **{row["contract_path"].split("/")[-2]: row["contract_identity"] for row in pins["candidates"]},
    }
    assert dict(profile.defining_sources) == {
        "general": GENERAL_SOURCE_ID,
        "si-brochure": "urn:beliefs:source:bipm-si-brochure",
        **SOURCES,
    }
    assert profile.compiled_identity == pins["compiled_identity_python"]


SPEED_MISSING = (
    "plasma-populations: measurements quantity kind names 'si-brochure/speed', which no activated contract declares"
)
OPERATOR_MISSING = (
    "catalogue-anchors: dimensions.anchor-epoch: applies_to names 'general/event-locked-excess-change', which is no "
    "operator (template or bridge) an activated contract declares"
)
OMISSIONS = [
    ("si-brochure", errors.ProfileError, SPEED_MISSING),
    ("speed", errors.ProfileError, SPEED_MISSING),
    ("general-successor", errors.ProfileError, OPERATOR_MISSING),
    ("excess-fragment", errors.ProfileError, OPERATOR_MISSING),
    (
        "plasma-populations",
        errors.MalformedContract,
        (
            "catalogue-anchors: instantiations.first-appearance-anchored-proton-response: roles.response names sort "
            "'plasma-populations/near-earth-solar-wind-protons', but no compiled contract declares sort"
        ),
    ),
]


@pytest.mark.parametrize("omitted,error,message", OMISSIONS)
def test_each_omission_refuses_at_the_first_unresolved_reference(base_contract, omitted, error, message):
    with pytest.raises(error, match=re.escape(message)):
        proton_first_appearance_profile(base_contract, omit=(omitted,))


def test_each_sort_admits_its_one_term_and_no_other_token(base_contract):
    profile, snapshot = proton_first_appearance_profile(base_contract), build_snapshot(readable={})
    for sort, term in TERMS.items():
        assert snapshot.resolve(profile.sorts[sort], term) is TermOutcome.MEMBER
        assert snapshot.resolve(profile.sorts[sort], term + "-other") is TermOutcome.NOT_MEMBER


def test_the_november_pair_and_the_successor_pins_stand(base_contract):
    pins = oracle()
    for row in pins["static"]:
        namespace = row["contract_path"].split("/")[-2]
        assert candidate_history(namespace, base_contract).contract.content_identity == row["contract_identity"]
    for name, fragments in (
        ("general_successor", EXCESS_FRAGMENTS[:1]),
        ("general_excess_successor", EXCESS_FRAGMENTS),
    ):
        current = general_successor_history(base_contract, fragments=fragments)[-1]
        assert current.contract.content_identity == pins[name]["contract_identity"]
    assert "plasma-populations/near-earth-solar-wind-protons" not in candidate_profile(base_contract).sorts


SUN_REHEARSAL_IDENTITY = "7aac1f1c2255c29854fe63523aa3d090e7363b2d6a2c20f68652c8b09cb55661"


def test_the_h1_claim_types_with_one_pinned_identity(base_contract):
    row = proton_first_appearance_oracle()["claim"]
    components = {**row["components"]}
    roles = {role: Referent(**referent) for role, referent in components.pop("roles").items()}
    profile = proton_first_appearance_profile(base_contract)
    claim = build_claim(profile, roles=roles, **components)
    assert project_claim(claim) == row["projection"]
    assert v1.encode(project_claim(claim)).decode() == row["canonical_bytes"]
    # Sun's rehearsal used the class sort before its name carried the product version.
    assert claim_identity(claim) == row["digest"] != SUN_REHEARSAL_IDENTITY
    assert {(r.sort, r.term) for r in roles.values()} <= TERMS.items()
    snapshot = build_snapshot(readable={})
    for referent in roles.values():
        assert snapshot.resolve(profile.sorts[referent.sort], referent.term) is TermOutcome.MEMBER
