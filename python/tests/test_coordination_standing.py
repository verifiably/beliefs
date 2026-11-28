import pytest
from coordination_fixtures import coordination_profile, mounted_root, raw_add, raw_coordination_node
from nodes.core.relations import Relation

from beliefs import stored
from beliefs.coordination import CoordinationAddress, CoordinationRefused
from beliefs.corpus import CoordinationResolver
from beliefs.errors import MalformedRecord

A, B, C, D, E, F = (character * 32 for character in "abcdef")
P, Q, R = (character * 32 for character in "123")


def test_standing_lists_every_address_of_a_kind_in_address_order(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    root = mounted_root(tmp_path, profile)
    second = raw_coordination_node("project", B, D)
    first = raw_coordination_node("project", A, C)
    task = raw_coordination_node("task", A, E, local=F)
    raw_add(root, second, first, task)
    resolver = CoordinationResolver({root: profile})
    standing = resolver.standing("project")
    assert list(standing.items()) == [(CoordinationAddress(A), first), (CoordinationAddress(B), second)]
    assert dict(resolver.standing("task")) == {CoordinationAddress(A, F): task}
    assert dict(resolver.standing("question")) == {}


def test_standing_resolves_each_address_to_its_tip(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    root = mounted_root(tmp_path, profile)
    old = raw_coordination_node("project", A, C)
    new = raw_coordination_node("project", A, D, supersedes=(old.id,))
    raw_add(root, old, new)
    assert dict(CoordinationResolver({root: profile}).standing("project")) == {CoordinationAddress(A): new}


def test_standing_within_one_project_narrows_subordinates(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    root = mounted_root(tmp_path, profile)
    ours = raw_coordination_node("task", A, P, local=Q)
    theirs = raw_coordination_node("task", B, R, local=C)
    raw_add(root, raw_coordination_node("project", A, D), raw_coordination_node("project", B, E), ours, theirs)
    resolver = CoordinationResolver({root: profile})
    assert dict(resolver.standing("task", project=CoordinationAddress(A))) == {CoordinationAddress(A, Q): ours}
    assert dict(resolver.standing("task")) == {CoordinationAddress(A, Q): ours, CoordinationAddress(B, C): theirs}
    assert dict(resolver.standing("project", project=CoordinationAddress(B))) == {
        CoordinationAddress(B): raw_coordination_node("project", B, E)
    }


def test_a_divergent_address_is_listed_with_its_tips_across_mounts(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    left = mounted_root(tmp_path / "left", profile)
    right = mounted_root(tmp_path / "right", profile)
    raw_add(left, raw_coordination_node("project", A, C))
    raw_add(right, raw_coordination_node("project", A, D))
    assert dict(CoordinationResolver({left: profile, right: profile}).standing("project")) == {
        CoordinationAddress(A): CoordinationRefused("divergent-view", (C, D))
    }
    assert dict(CoordinationResolver({left: profile}).standing("project")) == {
        CoordinationAddress(A): raw_coordination_node("project", A, C)
    }


def test_standing_agrees_with_resolve_including_an_address_without_a_tip(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    root = mounted_root(tmp_path, profile)
    first = raw_coordination_node("project", A, C)
    second = raw_coordination_node("project", A, D)
    first.relations = [Relation(source=first.id, predicate=stored.SUPERSEDES, target=second.id)]
    second.relations = [Relation(source=second.id, predicate=stored.SUPERSEDES, target=first.id)]
    raw_add(root, first, second, raw_coordination_node("project", B, E))
    resolver = CoordinationResolver({root: profile})
    standing = resolver.standing("project")
    assert standing[CoordinationAddress(A)] is None
    assert {address: resolver.resolve(address) for address in standing} == dict(standing)


def test_an_address_whose_revisions_disagree_on_kind_is_malformed(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    root = mounted_root(tmp_path, profile)
    raw_add(root, raw_coordination_node("task", A, C, local=B), raw_coordination_node("question", A, D, local=B))
    with pytest.raises(MalformedRecord, match=f"coord:{A}/{B}: coordination revisions disagree on kind"):
        CoordinationResolver({root: profile}).standing("question")


@pytest.mark.parametrize(
    ("kind", "project"),
    [
        ("claim", None),
        ("project", CoordinationAddress(A, B)),
        ("task", CoordinationAddress(A, revision=B)),
    ],
)
def test_standing_refuses_a_non_coordination_kind_or_a_non_project_scope(tmp_path, base_contract, kind, project):
    profile = coordination_profile(base_contract)
    resolver = CoordinationResolver({mounted_root(tmp_path, profile): profile})
    with pytest.raises(ValueError):
        resolver.standing(kind, project=project)


# --- a malformed history is diagnosed, never skipped (coordination v4) -----------

L = "f" * 32


def _malformed_successor(tmp_path, base_contract, variant):
    """R1 standing in `left`, and a malformed R2 superseding it held in `right`.

    `scoped`: a v3 project-scoped question whose R2 has an empty author.
    `owner-fields`: a v4 shared question whose R2 also carries an owner field.
    `v4-shape-under-v3`: a v4 shared R2 copied into a root that pins v3.
    `left` also holds a project with one task, which no variant touches."""
    v4 = coordination_profile(base_contract, version=4)
    v3 = coordination_profile(base_contract, version=3)
    left_profile = v3 if variant == "scoped" else v4
    right_profile = v4 if variant == "owner-fields" else v3
    left = mounted_root(tmp_path / "left", left_profile)
    right = mounted_root(tmp_path / "right", right_profile)
    if variant == "scoped":
        r1 = raw_coordination_node("question", A, C, local=L)
        r2 = raw_coordination_node("question", A, D, local=L, supersedes=(r1.id,), author="")
        address = CoordinationAddress(A, L)
    else:
        r1 = raw_coordination_node("question", A, C, shared=True)
        r2 = raw_coordination_node("question", A, D, shared=True, supersedes=(r1.id,))
        if variant == "owner-fields":
            r2.facets[stored.COORDINATION_FACET]["project"] = B
        address = CoordinationAddress(A)
    raw_add(left, r1, raw_coordination_node("project", B, E), raw_coordination_node("task", B, F, local=L))
    raw_add(right, r2)
    resolver = CoordinationResolver({left: left_profile, right: right_profile})
    return resolver, address, (left, left_profile), right, r1, r2


@pytest.mark.parametrize("variant", ["scoped", "owner-fields", "v4-shape-under-v3"])
def test_a_malformed_successor_is_diagnosed_with_its_holder_and_record(tmp_path, base_contract, variant):
    from beliefs.errors import CoordinationHistoryMalformed

    resolver, address, _left, right, _r1, r2 = _malformed_successor(tmp_path, base_contract, variant)
    reads = (
        lambda: resolver.standing("question"),
        lambda: resolver.resolve(address),
        lambda: resolver.tips(address),
    )
    for read in reads:
        with pytest.raises(CoordinationHistoryMalformed) as caught:
            read()
        assert caught.value.holder == right.resolve() and caught.value.record == r2.id
    # independently readable sections still answer
    tasks = resolver.standing("task", project=CoordinationAddress(B))
    assert len(tasks) == 1 and all(not isinstance(value, Exception) for value in tasks.values())
    project = resolver.resolve(CoordinationAddress(B))
    assert project is not None and not isinstance(project, CoordinationRefused) and project.kind == "project"


@pytest.mark.parametrize("variant", ["scoped", "owner-fields", "v4-shape-under-v3"])
def test_the_writer_refuses_a_revision_based_on_a_falsely_standing_predecessor(tmp_path, base_contract, variant):
    from authority import FULL
    from coordination_fixtures import content_for
    from nodes.core.write_plan import DefaultExecutor

    from beliefs.corpus import CorpusWriter
    from beliefs.errors import CoordinationHistoryMalformed

    resolver, address, (left, left_profile), _right, r1, _r2 = _malformed_successor(tmp_path, base_contract, variant)
    writer = CorpusWriter(left, DefaultExecutor, authority=FULL, coordination_resolver=resolver, profile=left_profile)
    before = sorted(path.name for path in left.rglob("*.md"))
    with pytest.raises(CoordinationHistoryMalformed):
        writer.revise_coordination("question", address, predecessors=(r1.uid,), content=content_for("question"))
    assert sorted(path.name for path in left.rglob("*.md")) == before


@pytest.mark.parametrize("damage", ["facets-emptied", "facet-dropped-to-other"])
def test_a_successor_whose_facet_is_gone_is_a_defect_not_a_skip(tmp_path, base_contract, damage):
    """Final review I1: classify by kind before decoding; a coordination-kind record without
    its facet must not let its predecessor read as standing."""
    from beliefs.errors import CoordinationHistoryMalformed

    v4 = coordination_profile(base_contract, version=4)
    root = mounted_root(tmp_path, v4)
    r1 = raw_coordination_node("question", A, C, shared=True)
    r2 = raw_coordination_node("question", A, D, shared=True, supersedes=(r1.id,))
    r2.facets = {} if damage == "facets-emptied" else {"display": {"statement": "x"}}
    raw_add(root, r1, r2)
    resolver = CoordinationResolver({root: v4})
    for read in (
        lambda: resolver.tips(CoordinationAddress(A)),
        lambda: resolver.resolve(CoordinationAddress(A)),
        lambda: resolver.standing("question"),
    ):
        with pytest.raises(CoordinationHistoryMalformed) as caught:
            read()
        assert caught.value.record == r2.id


def test_a_coordination_kind_its_holder_does_not_declare_is_a_defect(tmp_path, base_contract):
    from beliefs.errors import CoordinationHistoryMalformed

    v3 = coordination_profile(base_contract, version=3)
    root = mounted_root(tmp_path, v3)
    stray = raw_coordination_node("inclusion", A, C, local=B, target=f"coord:{D}", status="included")
    raw_add(root, stray)
    with pytest.raises(CoordinationHistoryMalformed, match="does not declare"):
        CoordinationResolver({root: v3}).resolve(CoordinationAddress(A, B))


def test_an_unattributable_defect_refuses_lookups_of_its_kind(tmp_path, base_contract):
    from beliefs.errors import CoordinationHistoryMalformed

    v4 = coordination_profile(base_contract, version=4)
    root = mounted_root(tmp_path, v4)
    good = raw_coordination_node("question", A, C, shared=True)
    nameless = raw_coordination_node("question", B, D, shared=True)
    nameless.id = "question:no-address"
    raw_add(root, good, nameless)
    resolver = CoordinationResolver({root: v4})
    with pytest.raises(CoordinationHistoryMalformed):
        resolver.resolve(CoordinationAddress(A))
