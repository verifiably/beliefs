import copy
from pathlib import Path

import pytest
from coordination_fixtures import COORDINATION_DOCUMENT, coordination_contract

from beliefs.contract.base import load_base_contract
from beliefs.contract.coordination import (
    CoordinationContract,
    load_coordination_contract,
)
from beliefs.errors import MalformedContract, SuccessionViolation
from beliefs.profile import compile_profile, shipped_base_contract, shipped_coordination


def successor(predecessor, **changes):
    document = copy.deepcopy(COORDINATION_DOCUMENT)
    document.update(changes)
    document["version"] = predecessor.version + 1
    document["lineage"] = {"successor": predecessor.content_identity}
    return document


def test_v1_parses_to_the_exact_schema_projection():
    contract = coordination_contract()
    assert isinstance(contract, CoordinationContract)
    assert contract.namespace == "coordination"
    assert contract.schema_projection()["address_root"] == "project"
    assert tuple(contract.kinds) == tuple(sorted(COORDINATION_DOCUMENT["kinds"]))


@pytest.mark.parametrize(
    "field",
    ["contract", "version", "lineage", "address_root", "query_vocabulary", "kinds"],
)
def test_every_required_root_member_is_required(field):
    document = copy.deepcopy(COORDINATION_DOCUMENT)
    del document[field]
    with pytest.raises(MalformedContract):
        coordination_contract(document)


def test_kind_members_are_closed():
    document = copy.deepcopy(COORDINATION_DOCUMENT)
    document["kinds"]["project"]["extra"] = True
    with pytest.raises(MalformedContract, match="exactly"):
        coordination_contract(document)


@pytest.mark.parametrize(
    "path",
    [
        ("kinds", "project", "fields"),
        ("kinds", "project", "query_versions"),
        ("query_vocabulary", "kinds"),
        ("query_vocabulary", "relations"),
    ],
)
def test_declared_sets_refuse_duplicates(path):
    document = copy.deepcopy(COORDINATION_DOCUMENT)
    value: object = document
    for part in path:
        assert isinstance(value, dict)
        value = value[part]
    assert isinstance(value, list)
    value.append(value[0])
    with pytest.raises(MalformedContract, match="duplicate"):
        coordination_contract(document)


def test_editorial_successor_preserves_schema_projection_and_moves_content_identity():
    genesis = coordination_contract()
    edited = successor(genesis, description="Reworded")
    current = coordination_contract(edited, genesis)
    assert current.content_identity != genesis.content_identity
    assert current.schema_projection() == genesis.schema_projection()


def test_a_successor_may_add_a_kind_and_query_vocabulary():
    genesis = coordination_contract()
    document = successor(genesis)
    document["kinds"]["publication"] = {
        "fields": ["name", "body", "author", "at"],
        "query_versions": [],
    }
    document["query_vocabulary"]["kinds"].append("future-world-kind")
    document["query_vocabulary"]["relations"].append("future-relation")
    current = coordination_contract(document, genesis)
    assert "publication" in current.kinds
    assert "future-world-kind" in current.query_kinds
    assert "future-relation" in current.query_relations


def test_yaml_duplicate_keys_refuse_at_load(tmp_path):
    path = tmp_path / "coordination.yaml"
    path.write_text("contract: coordination\ncontract: coordination\n", encoding="utf-8")
    with pytest.raises(MalformedContract, match="duplicate"):
        load_coordination_contract(path, predecessor=None)


@pytest.mark.parametrize(
    "change",
    [
        "address_root",
        "drop_kind",
        "change_fields",
        "drop_query_version",
        "drop_query_kind",
        "drop_query_relation",
    ],
)
def test_succession_refuses_every_redefinition(change):
    genesis = coordination_contract()
    document = successor(genesis)
    if change == "address_root":
        document["address_root"] = "question"
    elif change == "drop_kind":
        del document["kinds"]["note"]
    elif change == "change_fields":
        document["kinds"]["note"]["fields"].remove("about")
    elif change == "drop_query_version":
        document["kinds"]["project"]["query_versions"] = []
    elif change == "drop_query_kind":
        document["query_vocabulary"]["kinds"].pop()
    else:
        document["query_vocabulary"]["relations"].pop()
    with pytest.raises(SuccessionViolation):
        coordination_contract(document, genesis)


V1_IDENTITY = "c440b93fe673240e51361a7ad837a8c27a1d385ed6ea7bebbfc6993eb0d84b8f"
"""The former fixture's content identity, computed at planning (2026-09-22) from
`coordination_fixtures.COORDINATION_DOCUMENT` before the fixture was moved into
the package; pinned as a literal because the fixture now loads the shipped file."""


def test_the_shipped_v1_is_the_former_fixture():
    assert shipped_coordination(1).content_identity == V1_IDENTITY


def test_v2_succeeds_v1_and_adds_exactly_the_publication_kinds_and_the_composite_vocabulary():
    v1, v2 = shipped_coordination(1), shipped_coordination(2)
    assert v2.predecessor == v1.content_identity and v2.version == 2
    assert set(v2.kinds) - set(v1.kinds) == {"publication", "publication-binding"}
    assert set(v2.query_kinds) - set(v1.query_kinds) == {"composite"}
    assert set(v2.query_relations) - set(v1.query_relations) == {"composes"}
    assert shipped_coordination() is v2 is shipped_coordination(2)


def test_v2_compiles_over_the_shipped_base():
    profile = compile_profile(shipped_base_contract(), [], coordination=shipped_coordination(2))
    assert {"publication", "publication-binding"} <= set(profile.coordination_kinds)
    assert "composite" in profile.coordination_query_kinds and "composes" in profile.coordination_query_relations


def test_an_unknown_version_is_refused():
    from beliefs.errors import ProfileError

    with pytest.raises(ProfileError):
        shipped_coordination(5)


def test_a_bool_version_is_refused_not_conflated_with_one():
    from beliefs.errors import ProfileError

    with pytest.raises(ProfileError, match="exact int"):
        shipped_coordination(True)


# --- coordination v4: shared view identity (beliefs-2cb65d) ---------------------

SHARED = ("hypothesis", "question", "theme", "topic")
HISTORICAL = {
    1: (
        "c440b93fe673240e51361a7ad837a8c27a1d385ed6ea7bebbfc6993eb0d84b8f",
        "da318b52b7a5504e3d71a868b2bfa84d0c9c7cf215644bf279252d1a5fe1170a",
    ),
    2: (
        "b23866284ae160f7e7322cbb3c63adcbc84f5f894e6f30f5468c76dc8434993d",
        "f1c1bcabf7a19492d55178edae1c875893b1122275aa7f32962901ab27b50b07",
    ),
    3: (
        "b1a0e81e2837e50f0b6bd83091d93a6eea0f667d7ade699d5f7981ab76ba4124",
        "f1c1bcabf7a19492d55178edae1c875893b1122275aa7f32962901ab27b50b07",
    ),
}
"""Content and compiled-profile identities computed at beliefs 6d993df, before v4."""

COMPILED_V7 = {
    1: "60b0794d25d6db5a38e0f92e8a730a3bd5d404553f3da3872d3e255a0b9f945d",
    2: "61b830710ae768fd1a8d7faf2923e21a2ab0f7e488be1ae516ba8ab80c50fb5b",
    3: "61b830710ae768fd1a8d7faf2923e21a2ab0f7e488be1ae516ba8ab80c50fb5b",
}


def _v4_document():
    from importlib import resources

    from beliefs.contract.document import parse_document

    source = "beliefs/contracts/coordination/v4/CONTRACT.yaml"
    text = resources.files("beliefs").joinpath("contracts/coordination/v4/CONTRACT.yaml").read_text(encoding="utf-8")
    document = parse_document(text, source=source)
    assert isinstance(document, dict)
    return document


def _v3_document():
    from importlib import resources

    from beliefs.contract.document import parse_document

    source = "beliefs/contracts/coordination/v3/CONTRACT.yaml"
    text = resources.files("beliefs").joinpath("contracts/coordination/v3/CONTRACT.yaml").read_text(encoding="utf-8")
    document = parse_document(text, source=source)
    assert isinstance(document, dict)
    return document


@pytest.mark.parametrize("version", (1, 2, 3))
def test_historical_contract_and_profile_identities_are_unchanged(version):
    contract = shipped_coordination(version)
    profile = compile_profile(shipped_base_contract(), [], coordination=contract)
    predecessor = load_base_contract(Path(__file__).parent / "fixtures" / "science-v6.yaml")
    historical = compile_profile(predecessor, [], coordination=contract)
    assert (contract.content_identity, historical.compiled_identity) == HISTORICAL[version]
    assert profile.compiled_identity == COMPILED_V7[version]
    assert contract.shared_view_kinds == ()
    assert profile.coordination_shared_view_kinds == frozenset()
    assert "shared_view_kinds" not in contract.schema_projection()


def test_the_default_shipped_coordination_is_still_v2():
    assert shipped_coordination() is shipped_coordination(2)


def test_v4_succeeds_v3_and_shares_exactly_the_four_view_kinds():
    v3, v4 = shipped_coordination(3), shipped_coordination(4)
    assert v4.version == 4 and v4.predecessor == v3.content_identity
    assert v4.shared_view_kinds == SHARED
    assert v4.address_root == v3.address_root == "project"
    assert set(v4.kinds) - set(v3.kinds) == {"inclusion"}
    assert v4.kinds["inclusion"].fields == tuple(sorted(("name", "body", "author", "at", "target", "status")))
    assert v4.kinds["inclusion"].query_versions == ()
    for name in v3.kinds:
        assert v4.kinds[name] == v3.kinds[name]
    assert v4.query_kinds == v3.query_kinds and v4.query_relations == v3.query_relations
    assert v4.schema_projection()["shared_view_kinds"] == list(SHARED)
    profile = compile_profile(shipped_base_contract(), [], coordination=v4)
    assert profile.coordination_shared_view_kinds == frozenset(SHARED)
    assert profile.compiled_identity != COMPILED_V7[3]


def test_v4_compiled_identity_is_its_projection_digest():
    from beliefs.identity import v1
    from beliefs.profile import PROFILE_DOMAIN

    profile = compile_profile(shipped_base_contract(), [], coordination=shipped_coordination(4))
    assert v1.digest(PROFILE_DOMAIN, profile.projection()) == profile.compiled_identity
    coordination = profile.projection()["coordination"]
    assert isinstance(coordination, dict) and coordination["shared_view_kinds"] == list(SHARED)


def test_the_shipped_v4_parses_by_exact_identity_through_the_ordinary_reader():
    v3 = shipped_coordination(3)
    parsed = coordination_contract(_v4_document(), v3)
    assert parsed.content_identity == shipped_coordination(4).content_identity


@pytest.mark.parametrize(
    "declaration, match",
    [
        (None, "shared_view_kinds"),
        (["question", "hypothesis", "topic"], "exactly"),
        (["question", "hypothesis", "topic", "theme", "task"], "exactly"),
        (["question", "hypothesis", "topic", "theme", "theme"], "duplicate"),
        (["question", "hypothesis", "topic", "milestone"], "declared|exactly"),
        ("question", "list"),
    ],
    ids=["missing", "partial", "excess", "duplicate", "undeclared", "not-a-list"],
)
def test_v4_requires_exactly_the_four_shared_view_kinds(declaration, match):
    document = _v4_document()
    if declaration is None:
        del document["shared_view_kinds"]
    else:
        document["shared_view_kinds"] = declaration
    with pytest.raises(MalformedContract, match=match):
        coordination_contract(document, shipped_coordination(3))


def test_an_earlier_version_cannot_declare_shared_view_kinds():
    document = _v3_document()
    document["shared_view_kinds"] = list(SHARED)
    with pytest.raises(MalformedContract, match="shared_view_kinds"):
        coordination_contract(document, shipped_coordination(2))


def test_v4_must_name_v3_as_its_predecessor():
    v2 = shipped_coordination(2)
    document = _v4_document()
    document["lineage"] = {"successor": v2.content_identity}
    with pytest.raises(SuccessionViolation):
        coordination_contract(document, v2)
    with pytest.raises(SuccessionViolation, match="different predecessor"):
        coordination_contract(_v4_document(), v2)


def _v5(v4, shared):
    document = _v4_document()
    document["version"] = 5
    document["lineage"] = {"successor": v4.content_identity}
    document["shared_view_kinds"] = shared
    return document


def test_a_later_successor_preserves_every_inherited_assignment():
    v4 = shipped_coordination(4)
    preserved = coordination_contract(_v5(v4, list(SHARED)), v4)
    assert preserved.shared_view_kinds == SHARED


@pytest.mark.parametrize(
    "shared",
    [["question", "hypothesis", "topic"], [*SHARED, "task"]],
    ids=["drops-a-shared-kind", "shares-an-inherited-scoped-kind"],
)
def test_a_later_successor_refuses_either_direction_of_reassignment(shared):
    v4 = shipped_coordination(4)
    with pytest.raises(SuccessionViolation, match="shared"):
        coordination_contract(_v5(v4, shared), v4)


def test_a_later_successor_must_still_declare_its_shared_view_kinds():
    v4 = shipped_coordination(4)
    document = _v5(v4, list(SHARED))
    del document["shared_view_kinds"]
    with pytest.raises(MalformedContract, match="shared_view_kinds"):
        coordination_contract(document, v4)


def test_a_later_successor_may_add_a_new_shared_kind_under_the_existing_rules():
    v4 = shipped_coordination(4)
    document = _v5(v4, [*SHARED, "conjecture"])
    document["kinds"]["conjecture"] = {
        "fields": ["name", "body", "author", "at", "query"],
        "query_versions": ["science.view-query.v1"],
    }
    assert "conjecture" in coordination_contract(document, v4).shared_view_kinds
