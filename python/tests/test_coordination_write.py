from copy import deepcopy

import pytest
import yaml
from authority import FULL
from coordination_fixtures import (
    COORDINATION_DOCUMENT,
    Recorder,
    content_for,
    coordination_contract,
    coordination_profile,
    mounted_root,
    raw_add,
    raw_coordination_node,
)
from nodes.core.node import Node
from nodes.core.relations import Relation
from nodes.core.write_plan import DefaultExecutor
from profiles import BASE

from beliefs import stored
from beliefs.contract import parse_base_contract
from beliefs.coordination import CoordinationAddress, CoordinationRefused, coordination_revision
from beliefs.corpus import CoordinationResolver, CorpusWriter, ReadView, corpus_check
from beliefs.errors import (
    ContractMismatch,
    CoordinationAddressOccupied,
    CoordinationHistoryMalformed,
    CoordinationKindUnsupported,
    CoordinationUnavailable,
    PredecessorMismatch,
    PredecessorNotStanding,
    ProjectNotResolvable,
    ResolutionRefused,
    ValidationRefused,
)
from beliefs.profile import compile_profile
from beliefs.world import registry

A, B, C, D, E, F = (character * 32 for character in "abcdef")


def writer_with_resolver(root, profile, *, authority=FULL):
    mounted_root(root, profile)
    resolver = CoordinationResolver({root: profile})
    return CorpusWriter(
        root, DefaultExecutor, authority=authority, coordination_resolver=resolver, profile=profile
    ), resolver


def writer_with_document(root, base_contract, document):
    profile = coordination_profile(base_contract, document=document)
    return writer_with_resolver(root, profile)[0]


def test_resolver_reopens_every_mount_and_is_order_inert(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    left = mounted_root(tmp_path / "left", profile)
    right = mounted_root(tmp_path / "right", profile)
    first = raw_coordination_node("project", A, C)
    second = raw_coordination_node("project", A, D)
    raw_add(left, first)
    forward = CoordinationResolver({left: profile, right: profile})
    assert forward.resolve(CoordinationAddress(A)) == first
    raw_add(right, second)
    refusal = CoordinationRefused("divergent-view", (C, D))
    assert forward.resolve(CoordinationAddress(A)) == refusal
    assert CoordinationResolver({right: profile, left: profile}).resolve(CoordinationAddress(A)) == refusal


def test_coordination_reads_and_writes_refuse_duplicate_corpus_ids(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    left = mounted_root(tmp_path / "left", profile)
    right = mounted_root(tmp_path / "right", profile)
    manifest = registry.load_manifest(left)
    (right / "corpus.yaml").write_bytes(registry.manifest_bytes(manifest))
    resolver = CoordinationResolver({left: profile, right: profile})
    writer = CorpusWriter(left, DefaultExecutor, authority=FULL, coordination_resolver=resolver, profile=profile)

    with pytest.raises(ResolutionRefused) as refusal:
        resolver.resolve(CoordinationAddress(A))
    assert manifest.corpus_id in str(refusal.value)
    assert str(left) in str(refusal.value) and str(right) in str(refusal.value)

    with pytest.raises(ResolutionRefused):
        writer.mint_coordination("project", content=content_for("project"))
    assert tuple(writer.read_view.iter_stored()) == ()


def test_a_pinned_address_reads_an_immutable_superseded_revision(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    root = mounted_root(tmp_path, profile)
    old = raw_coordination_node("project", A, C)
    new = raw_coordination_node("project", A, D, supersedes=(old.id,))
    raw_add(root, old, new)
    resolver = CoordinationResolver({root: profile})
    assert resolver.resolve(CoordinationAddress(A)) == new
    assert resolver.resolve(CoordinationAddress(A, revision=C)) == old


def test_malformed_facets_are_reported_and_refuse_the_history_they_damage(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    root = mounted_root(tmp_path, profile)
    valid = raw_coordination_node("project", A, C)
    malformed = raw_coordination_node("project", A, D)
    malformed.facets[stored.COORDINATION_FACET]["project"] = "bad"
    raw_add(root, valid, malformed)
    # diagnosed, never skipped: skipping would certify `valid` as the standing tip
    with pytest.raises(CoordinationHistoryMalformed) as caught:
        CoordinationResolver({root: profile}).resolve(CoordinationAddress(A))
    assert (caught.value.holder, caught.value.record) == (root.resolve(), malformed.id)
    findings = corpus_check(CorpusWriter(root, DefaultExecutor, authority=FULL, profile=profile).read_view, profile)
    assert [(finding.code, finding.ref) for finding in findings if finding.code.startswith("coordination-")] == [
        ("coordination-facet-malformed", malformed.id)
    ]


def test_a_raw_local_cycle_has_no_tip_and_has_an_audit_finding(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    root = mounted_root(tmp_path, profile)
    first = raw_coordination_node("project", A, C)
    second = raw_coordination_node("project", A, D)
    first.relations = [Relation(source=first.id, predicate=stored.SUPERSEDES, target=second.id)]
    second.relations = [Relation(source=second.id, predicate=stored.SUPERSEDES, target=first.id)]
    raw_add(root, first, second)
    assert CoordinationResolver({root: profile}).resolve(CoordinationAddress(A)) is None
    assert any(
        finding.code == "coordination-supersession-cycle"
        for finding in corpus_check(
            CorpusWriter(root, DefaultExecutor, authority=FULL, profile=profile).read_view, profile
        )
    )


def test_resolver_requires_the_mounted_base_and_activated_contracts(tmp_path, base_contract, base_contract_path):
    profile = coordination_profile(base_contract)
    root = mounted_root(tmp_path, profile)

    changed_coordination = deepcopy(COORDINATION_DOCUMENT)
    changed_coordination["description"] = "A different coordination contract"
    wrong_coordination = coordination_profile(base_contract, document=changed_coordination)

    changed_base = yaml.safe_load(base_contract_path.read_text(encoding="utf-8"))
    changed_base["version"] += 1
    wrong_base = compile_profile(
        parse_base_contract(changed_base, source="<changed-base>"), [], coordination=coordination_contract()
    )

    for supplied in (wrong_coordination, wrong_base):
        with pytest.raises(ContractMismatch):
            CoordinationResolver({root: supplied})


def test_project_and_subordinate_genesis_have_adapter_owned_shape(tmp_path, base_contract, monkeypatch):
    profile = coordination_profile(base_contract)
    writer, resolver = writer_with_resolver(tmp_path, profile)
    values = iter((A, B, C, D))
    monkeypatch.setattr("beliefs.corpus.secrets.token_hex", lambda _: next(values))
    project = writer.mint_coordination("project", content=content_for("project", name="Old name"))
    question = writer.mint_coordination("question", project=CoordinationAddress(A), content=content_for("question"))
    assert (project.id, project.uid, project.relations) == (f"project:{A}.{B}", B, [])
    assert (question.id, question.uid, question.relations) == (f"question:{A}.{C}.{D}", D, [])
    assert set(project.facets) == {stored.COORDINATION_FACET}
    assert resolver.resolve(CoordinationAddress(A)) == project
    assert resolver.resolve(CoordinationAddress(A, C)) == question


def test_a_coordination_call_without_a_destination_mount_plans_nothing(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    mounted_root(tmp_path, profile, Recorder)
    Recorder.plans = []
    writer = CorpusWriter(
        tmp_path, Recorder, authority=FULL, coordination_resolver=CoordinationResolver({}), profile=profile
    )
    with pytest.raises(CoordinationUnavailable):
        writer.mint_coordination("project", content=content_for("project"))
    assert Recorder.plans == []


def test_a_mounted_profile_without_a_coordination_contract_authorizes_nothing(tmp_path, base_contract):
    profile = compile_profile(base_contract, [])
    mounted_root(tmp_path, profile)
    writer = CorpusWriter(
        tmp_path,
        DefaultExecutor,
        authority=FULL,
        coordination_resolver=CoordinationResolver({tmp_path: profile}),
        profile=profile,
    )
    with pytest.raises(ValidationRefused, match="not declared"):
        writer.mint_coordination("project", content=content_for("project"))


def test_a_subordinate_requires_one_resolvable_project(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    writer, _ = writer_with_resolver(tmp_path, profile)
    with pytest.raises(ProjectNotResolvable) as caught:
        writer.mint_coordination("task", project=CoordinationAddress(A), content=content_for("task"))
    assert caught.value.tips == ()


@pytest.mark.parametrize("mutation", ["missing", "extra", "bad-at", "bad-status", "world-depends", "coord-about"])
def test_content_is_closed_and_tier_checked(tmp_path, base_contract, mutation):
    profile = coordination_profile(base_contract)
    writer, _ = writer_with_resolver(tmp_path, profile)
    project = writer.mint_coordination("project", content=content_for("project"))
    project_address = coordination_revision(project, shared_view_kinds=()).address
    kind = "task" if mutation in {"bad-status", "world-depends"} else "note"
    content = content_for(kind)
    if mutation == "missing":
        del content["author"]
    elif mutation == "extra":
        content["extra"] = True
    elif mutation == "bad-at":
        content["at"] = "today"
    elif mutation == "bad-status":
        content["status"] = "later"
    elif mutation == "world-depends":
        content["depends"] = ["dataset:x"]
    else:
        content["about"] = [str(project_address)]
    with pytest.raises(ValidationRefused):
        writer.mint_coordination(kind, project=project_address, content=content)


def test_a_query_kind_outside_the_contract_refuses(tmp_path, base_contract):
    document = deepcopy(COORDINATION_DOCUMENT)
    document["query_vocabulary"]["kinds"].remove("dataset")
    writer = writer_with_document(tmp_path, base_contract, document)
    query = {
        "version": "science.view-query.v1",
        "clauses": [{"all": [{"kinds": ["dataset"]}]}],
    }
    with pytest.raises(ValidationRefused, match="world kind"):
        writer.mint_coordination("project", content=content_for("project", query=query))


def test_a_query_relation_outside_the_contract_refuses(tmp_path, base_contract):
    document = deepcopy(COORDINATION_DOCUMENT)
    document["query_vocabulary"]["relations"].remove("reads")
    writer = writer_with_document(tmp_path, base_contract, document)
    query = {
        "version": "science.view-query.v1",
        "clauses": [
            {
                "all": [
                    {
                        "closure": {
                            "anchor": "dataset:not-held",
                            "predicates": ["reads"],
                            "direction": "out",
                        }
                    }
                ]
            }
        ],
    }
    with pytest.raises(ValidationRefused, match="relation"):
        writer.mint_coordination("project", content=content_for("project", query=query))


def test_a_query_version_outside_the_kind_declaration_refuses(tmp_path, base_contract):
    document = deepcopy(COORDINATION_DOCUMENT)
    document["kinds"]["project"]["query_versions"] = []
    writer = writer_with_document(tmp_path, base_contract, document)

    with pytest.raises(ValidationRefused, match="version is not authorized"):
        writer.mint_coordination("project", content=content_for("project"))


def test_query_syntax_is_refused_but_world_anchors_need_not_resolve(tmp_path, base_contract):
    writer = writer_with_document(tmp_path, base_contract, COORDINATION_DOCUMENT)
    with pytest.raises(ValidationRefused) as caught:
        writer.mint_coordination("project", content=content_for("project", query={"bad": True}))
    assert isinstance(caught.value.__cause__, ValueError)

    query = {
        "version": "science.view-query.v1",
        "clauses": [{"all": [{"addresses": ["dataset:not-held"]}]}],
    }
    assert writer.mint_coordination("project", content=content_for("project", query=query))


def test_an_earlier_contract_version_authorizes_nothing_added_later(tmp_path, base_contract):
    genesis = coordination_contract()
    document = deepcopy(COORDINATION_DOCUMENT)
    document.update(version=2, lineage={"successor": genesis.content_identity})
    # Not `publication`: that kind is real and refused at the door (KindNotMintedHere).
    document["kinds"]["milestone"] = {
        "fields": ["name", "body", "author", "at"],
        "query_versions": [],
    }
    amended = coordination_contract(document, genesis)
    old_profile = compile_profile(base_contract, [], coordination=genesis)
    assert "milestone" in compile_profile(base_contract, [], coordination=amended).coordination_kinds
    mounted_root(tmp_path, old_profile)
    writer = CorpusWriter(
        tmp_path,
        DefaultExecutor,
        authority=FULL,
        coordination_resolver=CoordinationResolver({tmp_path: old_profile}),
        profile=old_profile,
    )
    project = writer.mint_coordination("project", content=content_for("project"))
    with pytest.raises(ValidationRefused, match="not declared"):
        writer.mint_coordination(
            "milestone",
            project=coordination_revision(project, shared_view_kinds=()).address,
            content=content_for("decision"),
        )


def test_revision_is_a_new_whole_record_and_the_old_revision_remains_pinnable(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    writer, resolver = writer_with_resolver(tmp_path, profile)
    project = writer.mint_coordination("project", content=content_for("project", name="Old"))
    address = coordination_revision(project, shared_view_kinds=()).address
    revised = writer.revise_coordination(
        "project",
        address,
        predecessors=(project.uid,),
        content=content_for("project", name="New"),
    )
    assert revised.uid != project.uid
    assert revised.relations[0].target == project.id
    assert resolver.resolve(address) == revised
    assert resolver.resolve(address.pinned(project.uid)) == project


def test_continuity_is_checked_before_standing(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    writer, _ = writer_with_resolver(tmp_path, profile)
    project = writer.mint_coordination("project", content=content_for("project"))
    project_address = coordination_revision(project, shared_view_kinds=()).address
    task = writer.mint_coordination("task", project=project_address, content=content_for("task"))
    with pytest.raises(PredecessorMismatch):
        writer.revise_coordination(
            "project",
            project_address,
            predecessors=(task.uid,),
            content=content_for("project"),
        )


def test_a_superseded_predecessor_refuses_at_commit(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    writer, _ = writer_with_resolver(tmp_path, profile)
    first = writer.mint_coordination("project", content=content_for("project"))
    address = coordination_revision(first, shared_view_kinds=()).address
    writer.revise_coordination(
        "project",
        address,
        predecessors=(first.uid,),
        content=content_for("project", name="second"),
    )
    with pytest.raises(PredecessorNotStanding):
        writer.revise_coordination(
            "project",
            address,
            predecessors=(first.uid,),
            content=content_for("project", name="stale"),
        )


def test_revision_requires_an_unpinned_address_and_distinct_nonempty_predecessors(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    writer, _ = writer_with_resolver(tmp_path, profile)
    first = writer.mint_coordination("project", content=content_for("project"))
    address = coordination_revision(first, shared_view_kinds=()).address
    cases = (
        (address.pinned(first.uid), (first.uid,)),
        (address, ()),
        (address, (first.uid, first.uid)),
    )
    for candidate, predecessors in cases:
        with pytest.raises(ValidationRefused):
            writer.revise_coordination(
                "project",
                candidate,
                predecessors=predecessors,
                content=content_for("project"),
            )


def test_two_roots_diverge_and_one_all_tip_revision_repairs_without_deleting_siblings(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    left = mounted_root(tmp_path / "left", profile)
    right = mounted_root(tmp_path / "right", profile)
    left_writer = CorpusWriter(
        left,
        DefaultExecutor,
        authority=FULL,
        coordination_resolver=CoordinationResolver({left: profile}),
        profile=profile,
    )
    project = left_writer.mint_coordination("project", content=content_for("project"))
    address = coordination_revision(project, shared_view_kinds=()).address
    raw_add(right, project.model_copy(deep=True))
    left_tip = left_writer.revise_coordination(
        "project",
        address,
        predecessors=(project.uid,),
        content=content_for("project", name="left"),
    )
    right_writer = CorpusWriter(
        right,
        DefaultExecutor,
        authority=FULL,
        coordination_resolver=CoordinationResolver({right: profile}),
        profile=profile,
    )
    right_tip = right_writer.revise_coordination(
        "project",
        address,
        predecessors=(project.uid,),
        content=content_for("project", name="right"),
    )
    resolver = CoordinationResolver({left: profile, right: profile})
    assert resolver.resolve(address) == CoordinationRefused("divergent-view", (left_tip.uid, right_tip.uid))
    repair_writer = CorpusWriter(left, DefaultExecutor, authority=FULL, coordination_resolver=resolver, profile=profile)
    repair = repair_writer.revise_coordination(
        "project",
        address,
        predecessors=(right_tip.uid, left_tip.uid),
        content=content_for("project", name="repaired"),
    )
    assert resolver.resolve(address) == repair
    assert resolver.resolve(address.pinned(left_tip.uid)) == left_tip
    assert resolver.resolve(address.pinned(right_tip.uid)) == right_tip
    assert [relation.target for relation in repair.relations] == sorted((left_tip.id, right_tip.id))
    assert not any(
        finding.code == "supersession-target-missing"
        for finding in corpus_check(
            CorpusWriter(left, DefaultExecutor, authority=FULL, profile=profile).read_view, profile
        )
    )


def test_superseding_only_one_standing_sibling_is_lawful_and_remains_divergent(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    left = mounted_root(tmp_path / "left", profile)
    right = mounted_root(tmp_path / "right", profile)
    first = raw_coordination_node("project", A, C)
    second = raw_coordination_node("project", A, D)
    raw_add(left, first)
    raw_add(right, second)
    resolver = CoordinationResolver({left: profile, right: profile})
    writer = CorpusWriter(left, DefaultExecutor, authority=FULL, coordination_resolver=resolver, profile=profile)
    successor = writer.revise_coordination(
        "project",
        CoordinationAddress(A),
        predecessors=(first.uid,),
        content=content_for("project", name="partial"),
    )
    assert resolver.resolve(CoordinationAddress(A)) == CoordinationRefused(
        "divergent-view", (second.uid, successor.uid)
    )


def test_a_subordinate_revision_refuses_while_its_project_is_divergent(tmp_path, base_contract):
    profile = coordination_profile(base_contract)
    left = mounted_root(tmp_path / "left", profile)
    right = mounted_root(tmp_path / "right", profile)
    first = raw_coordination_node("project", A, C)
    second = raw_coordination_node("project", A, D)
    raw_add(left, first)
    raw_add(right, second)
    resolver = CoordinationResolver({left: profile, right: profile})
    writer = CorpusWriter(left, DefaultExecutor, authority=FULL, coordination_resolver=resolver, profile=profile)
    with pytest.raises(ProjectNotResolvable) as caught:
        writer.mint_coordination("task", project=CoordinationAddress(A), content=content_for("task"))
    assert caught.value.tips == (C, D)


@pytest.mark.parametrize("door", ["add", "revise", "supersede", "retract"])
def test_every_ordinary_family_door_refuses_coordination_kinds(tmp_path, door):
    writer = CorpusWriter(tmp_path, DefaultExecutor, authority=FULL, profile=BASE)
    node = Node(id="note:old", kind="note", title="old")
    with pytest.raises(CoordinationKindUnsupported):
        if door == "add":
            writer.add(node)
        elif door == "revise":
            writer.revise(node)
        elif door == "supersede":
            writer.supersede(node, of="note:old")
        else:
            writer.retract(node)


@pytest.mark.parametrize("door", ["add", "revise"])
@pytest.mark.parametrize("kind", ["publication", "publication-binding"])
def test_the_ordinary_family_doors_name_the_publish_doors_for_the_publication_kinds(tmp_path, door, kind):
    """Not "the coordination family door", which refuses them too."""
    writer = CorpusWriter(tmp_path, DefaultExecutor, authority=FULL, profile=BASE)
    node = Node(id=f"{kind}:old", kind=kind, title="old")
    with pytest.raises(CoordinationKindUnsupported, match="is minted only by the publish doors"):
        writer.add(node) if door == "add" else writer.revise(node)


@pytest.mark.parametrize("kind", stored.WORLD_KINDS)
def test_the_coordination_door_refuses_every_world_kind(tmp_path, base_contract, kind):
    profile = coordination_profile(base_contract)
    writer, _ = writer_with_resolver(tmp_path, profile)
    with pytest.raises(CoordinationKindUnsupported):
        writer.mint_coordination(kind, content=content_for("project"))


def test_an_already_minted_revision_pair_refuses_before_plan(tmp_path, base_contract, monkeypatch):
    profile = coordination_profile(base_contract)
    mounted_root(tmp_path, profile, Recorder)
    resolver = CoordinationResolver({tmp_path: profile})
    Recorder.plans = []
    writer = CorpusWriter(tmp_path, Recorder, authority=FULL, coordination_resolver=resolver, profile=profile)
    values = iter(("a" * 32, "b" * 32, "a" * 32, "b" * 32))
    monkeypatch.setattr("beliefs.corpus.secrets.token_hex", lambda _: next(values))
    writer.mint_coordination("project", content=content_for("project"))
    assert len(Recorder.plans) == 1
    # the address is occupied before its (uid, id) pair could repeat
    with pytest.raises(CoordinationAddressOccupied):
        writer.mint_coordination("project", content=content_for("project"))
    assert len(Recorder.plans) == 1


COMPOSITE_QUERY = {
    "version": "science.view-query.v1",
    "clauses": [
        {
            "all": [
                {"kinds": ["composite"]},
                {"closure": {"anchor": "composite:c1", "predicates": ["composes"], "direction": "out"}},
            ]
        }
    ],
}


@pytest.mark.parametrize("version, admitted", [(2, True), (1, False)])
def test_composite_and_composes_are_spellable_only_under_v2(tmp_path, base_contract, version, admitted):
    writer, _resolver = writer_with_resolver(tmp_path, coordination_profile(base_contract, version=version))
    project = writer.mint_coordination("project", content=content_for("project"))
    address = coordination_revision(project, shared_view_kinds=()).address
    content = content_for("question", query=COMPOSITE_QUERY)
    if admitted:
        assert writer.mint_coordination("question", project=address, content=content).kind == "question"
    else:
        with pytest.raises(ValidationRefused, match="outside the coordination contract vocabulary"):
            writer.mint_coordination("question", project=address, content=content)


@pytest.mark.parametrize("kind", ["publication", "publication-binding"])
def test_the_family_doors_refuse_the_publication_kinds(tmp_path, base_contract, kind):
    from beliefs.errors import KindNotMintedHere

    profile = coordination_profile(base_contract, version=2)
    writer, _resolver = writer_with_resolver(tmp_path, profile)
    project = writer.mint_coordination("project", content=content_for("project"))
    address = coordination_revision(project, shared_view_kinds=()).address
    with pytest.raises(KindNotMintedHere):
        writer.mint_coordination(kind, project=address, content={})
    with pytest.raises(KindNotMintedHere):
        writer.revise_coordination(kind, CoordinationAddress(address.root, A), predecessors=(B,), content={})


def test_the_audit_applies_the_publication_content_rule(tmp_path, base_contract):
    """A stored marker or binding outside its closed rule is malformed at the audit."""
    from test_publish_intent import intent

    from beliefs.publication import binding_record

    profile = coordination_profile(base_contract, version=2)
    writer, _resolver = writer_with_resolver(tmp_path, profile)
    good = binding_record(intent(), corpus_id="e" * 32, marker="f" * 32, artifact="9" * 64)
    bad = binding_record(intent(event_token="7" * 32), corpus_id="e" * 32, marker="f" * 32, artifact="9" * 64)
    bad.facets["coordination"]["artifact"] = "not-hex"
    raw_add(tmp_path, good, bad)
    codes = {(f.code, f.ref) for f in corpus_check(writer.read_view, profile)}
    assert ("coordination-facet-malformed", bad.id) in codes
    assert ("coordination-facet-malformed", good.id) not in codes


# --- coordination v4: owner-free shared views (beliefs-2cb65d) ------------------

SHARED_KINDS = ("question", "hypothesis", "topic", "theme")
V4_SHARED = frozenset(SHARED_KINDS)


def v4_writer(root, base_contract):
    profile = coordination_profile(base_contract, version=4)
    writer, resolver = writer_with_resolver(root, profile)
    return writer, resolver, profile


def _stored_ids(root):
    return sorted(path.relative_to(root).as_posix() for path in root.rglob("*.md"))


@pytest.mark.parametrize("kind", SHARED_KINDS)
def test_v4_mints_each_shared_kind_at_an_owner_free_root(tmp_path, base_contract, monkeypatch, kind):
    from coordination_fixtures import EMPTY_QUERY

    writer, resolver, _profile = v4_writer(tmp_path, base_contract)
    values = iter((A, B))
    monkeypatch.setattr("beliefs.corpus.secrets.token_hex", lambda _: next(values))
    view = writer.mint_coordination(kind, content=content_for(kind))
    facet = view.facets[stored.COORDINATION_FACET]
    assert (view.id, view.uid, view.relations) == (f"{kind}:{A}.{B}", B, [])
    assert facet["view_id"] == A and "project" not in facet and "local" not in facet
    assert facet["query"] == EMPTY_QUERY
    revision = coordination_revision(view, shared_view_kinds=V4_SHARED)
    assert revision.address == CoordinationAddress(A) and str(revision.address) == f"coord:{A}"
    assert resolver.resolve(CoordinationAddress.parse(f"coord:{A}")) == view
    assert resolver.resolve(CoordinationAddress.parse(f"coord:{A}@{B}")) == view


def test_a_shared_revision_keeps_its_identity_when_its_name_changes(tmp_path, base_contract):
    writer, resolver, _profile = v4_writer(tmp_path, base_contract)
    first = writer.mint_coordination("question", content=content_for("question", name="Old wording"))
    address = coordination_revision(first, shared_view_kinds=V4_SHARED).address
    second = writer.revise_coordination(
        "question", address, predecessors=(first.uid,), content=content_for("question", name="New wording")
    )
    assert coordination_revision(second, shared_view_kinds=V4_SHARED).address == address
    assert second.id == f"question:{address.root}.{second.uid}"
    assert [relation.target for relation in second.relations] == [first.id]
    assert resolver.resolve(address) == second
    assert resolver.resolve(address.pinned(first.uid)) == first
    assert CoordinationAddress.parse(str(address.pinned(second.uid))) == address.pinned(second.uid)


def test_v4_refuses_an_owner_for_a_shared_kind_before_any_effect(tmp_path, base_contract):
    from beliefs.errors import CoordinationShapeRefused

    writer, _resolver, _profile = v4_writer(tmp_path, base_contract)
    project = writer.mint_coordination("project", content=content_for("project"))
    before = _stored_ids(tmp_path)
    with pytest.raises(CoordinationShapeRefused, match="owner-free"):
        writer.mint_coordination(
            "question",
            project=coordination_revision(project, shared_view_kinds=V4_SHARED).address,
            content=content_for("question"),
        )
    assert _stored_ids(tmp_path) == before


def test_v4_still_scopes_a_task_under_a_project(tmp_path, base_contract):
    writer, resolver, _profile = v4_writer(tmp_path, base_contract)
    project = writer.mint_coordination("project", content=content_for("project"))
    project_address = coordination_revision(project, shared_view_kinds=V4_SHARED).address
    task = writer.mint_coordination("task", project=project_address, content=content_for("task"))
    address = coordination_revision(task, shared_view_kinds=V4_SHARED).address
    assert address.root == project_address.root and address.local is not None
    assert resolver.resolve(address) == task


def test_v3_refuses_owner_free_shared_writes(tmp_path, base_contract):
    from beliefs.errors import CoordinationShapeRefused

    writer, _resolver = writer_with_resolver(tmp_path, coordination_profile(base_contract, version=3))
    with pytest.raises(CoordinationShapeRefused, match="v4"):
        writer.mint_coordination("question", content=content_for("question"))
    with pytest.raises(CoordinationShapeRefused, match="v4"):
        writer.revise_coordination(
            "question", CoordinationAddress(A), predecessors=(B,), content=content_for("question")
        )
    assert _stored_ids(tmp_path) == []


def test_v4_refuses_a_scoped_revision_of_a_shared_kind(tmp_path, base_contract):
    from beliefs.errors import CoordinationShapeRefused

    writer, _resolver, _profile = v4_writer(tmp_path, base_contract)
    with pytest.raises(CoordinationShapeRefused, match="project-scoped"):
        writer.revise_coordination(
            "question", CoordinationAddress(A, C), predecessors=(B,), content=content_for("question")
        )


def test_a_v3_writer_still_revises_a_scoped_view(tmp_path, base_contract):
    writer, resolver = writer_with_resolver(tmp_path, coordination_profile(base_contract, version=3))
    project = writer.mint_coordination("project", content=content_for("project"))
    project_address = coordination_revision(project, shared_view_kinds=frozenset()).address
    question = writer.mint_coordination("question", project=project_address, content=content_for("question"))
    address = coordination_revision(question, shared_view_kinds=frozenset()).address
    assert address.root == project_address.root and address.local is not None
    revised = writer.revise_coordination(
        "question", address, predecessors=(question.uid,), content=content_for("question", name="again")
    )
    assert resolver.resolve(address) == revised


def test_a_superseded_shared_predecessor_refuses(tmp_path, base_contract):
    writer, _resolver, _profile = v4_writer(tmp_path, base_contract)
    first = writer.mint_coordination("question", content=content_for("question"))
    address = coordination_revision(first, shared_view_kinds=V4_SHARED).address
    writer.revise_coordination("question", address, predecessors=(first.uid,), content=content_for("question"))
    with pytest.raises(PredecessorNotStanding):
        writer.revise_coordination("question", address, predecessors=(first.uid,), content=content_for("question"))


@pytest.mark.parametrize("first, second", [("project", "question"), ("question", "project"), ("topic", "theme")])
def test_genesis_refuses_a_root_already_occupied_by_another_kind(tmp_path, base_contract, monkeypatch, first, second):
    from beliefs.errors import CoordinationAddressOccupied

    writer, _resolver, _profile = v4_writer(tmp_path, base_contract)
    values = iter((A, B, A, C))
    monkeypatch.setattr("beliefs.corpus.secrets.token_hex", lambda _: next(values))
    writer.mint_coordination(first, content=content_for(first))
    before = _stored_ids(tmp_path)
    with pytest.raises(CoordinationAddressOccupied, match=f"coord:{A}"):
        writer.mint_coordination(second, content=content_for(second))
    assert _stored_ids(tmp_path) == before


def test_genesis_refuses_a_root_whose_subordinates_already_occupy_it(tmp_path, base_contract, monkeypatch):
    from beliefs.errors import CoordinationAddressOccupied

    writer, _resolver, _profile = v4_writer(tmp_path, base_contract)
    project = writer.mint_coordination("project", content=content_for("project"))
    root = coordination_revision(project, shared_view_kinds=V4_SHARED).address.root
    values = iter((root, D))
    monkeypatch.setattr("beliefs.corpus.secrets.token_hex", lambda _: next(values))
    with pytest.raises(CoordinationAddressOccupied):
        writer.mint_coordination("question", content=content_for("question"))


def test_kinds_that_disagree_at_one_root_when_histories_meet_are_malformed(tmp_path, base_contract):
    from beliefs.errors import CoordinationHistoryMalformed

    profile = coordination_profile(base_contract, version=4)
    left = mounted_root(tmp_path / "left", profile)
    right = mounted_root(tmp_path / "right", profile)
    raw_add(left, raw_coordination_node("question", A, C, shared=True))
    raw_add(right, raw_coordination_node("project", A, D))
    resolver = CoordinationResolver({left: profile, right: profile})
    for read in (lambda: resolver.resolve(CoordinationAddress(A)), lambda: resolver.standing("question")):
        with pytest.raises(CoordinationHistoryMalformed, match="kind"):
            read()


def test_a_project_only_input_refuses_a_shared_root_and_names_its_kind(tmp_path, base_contract):
    from beliefs.session.writer import resolve_project

    profile = coordination_profile(base_contract, version=4)
    left = mounted_root(tmp_path / "left", profile)
    right = mounted_root(tmp_path / "right", profile)
    raw_add(left, raw_coordination_node("question", A, C, shared=True))
    resolver = CoordinationResolver({left: profile, right: profile})
    with pytest.raises(ProjectNotResolvable, match="question"):
        resolve_project(resolver, CoordinationAddress(A))
    raw_add(right, raw_coordination_node("question", A, D, shared=True))
    with pytest.raises(ProjectNotResolvable, match="question") as caught:
        resolve_project(resolver, CoordinationAddress(A))
    assert caught.value.tips == (C, D)


# --- coordination v4: a project's inclusion of a shared view (beliefs-2cb65d) ---


def _inclusion_content(target, *, status="included", name="included view"):
    return content_for("inclusion", name=name, target=str(target), status=status)


def _project_and_view(writer, shared=V4_SHARED):
    project = writer.mint_coordination("project", content=content_for("project"))
    view = writer.mint_coordination("question", content=content_for("question"))
    return (
        coordination_revision(project, shared_view_kinds=shared).address,
        coordination_revision(view, shared_view_kinds=shared).address,
    )


def test_inclusion_writes_open_each_mount_once(tmp_path, base_contract, monkeypatch):
    from beliefs.coordination import inclusion_address

    root = tmp_path / "v4"
    writer, _, profile = v4_writer(root, base_contract)
    question = writer.mint_coordination("question", content=content_for("question"))
    view = coordination_revision(question, shared_view_kinds=V4_SHARED).address
    project = CoordinationAddress(A)
    earlier_profile = coordination_profile(base_contract, version=3)
    other = mounted_root(tmp_path / "v3", earlier_profile)
    raw_add(other, raw_coordination_node("project", A, C))
    resolver = CoordinationResolver({root: profile, other: earlier_profile})
    writer = CorpusWriter(root, DefaultExecutor, authority=FULL, coordination_resolver=resolver, profile=profile)
    opened = []
    open_root = ReadView.opened_at

    def record_open(_cls, path):
        opened.append(path)
        return open_root(path)

    monkeypatch.setattr(ReadView, "opened_at", classmethod(record_open))

    inclusion = writer.mint_coordination("inclusion", project=project, content=_inclusion_content(view))
    mint_opens = tuple(opened)
    opened.clear()
    writer.revise_coordination(
        "inclusion",
        inclusion_address(project, view),
        predecessors=(inclusion.uid,),
        content=_inclusion_content(view, status="withdrawn"),
    )

    assert (mint_opens, tuple(opened)) == ((other, root), (other, root))


def test_the_pair_address_is_derived_from_the_canonical_ordered_pair():
    from beliefs.coordination import inclusion_address
    from beliefs.identity import v1

    project, view = CoordinationAddress(A), CoordinationAddress(B)
    local = v1.digest("science.inclusion-address.v1", [f"coord:{A}", f"coord:{B}"])[:32]
    assert inclusion_address(project, view) == CoordinationAddress(A, local)
    assert inclusion_address(view, project) != inclusion_address(project, view)
    for bad in (CoordinationAddress(A, revision=C), CoordinationAddress(A, C)):
        with pytest.raises(ValueError):
            inclusion_address(bad, view)
        with pytest.raises(ValueError):
            inclusion_address(project, bad)


def test_inclusion_is_an_ordinary_coordination_kind_and_not_a_view():
    from beliefs import coordination
    from beliefs.permit import KIND_ACTS, RequiredCapabilities

    assert "inclusion" in coordination.ORDINARY_COORDINATION_KINDS
    assert "inclusion" in coordination.COORDINATION_KINDS
    assert "inclusion" not in coordination.VIEW_KINDS
    assert "inclusion" in RequiredCapabilities.coordination().permit.kinds
    assert KIND_ACTS["inclusion"] == frozenset({"corpus-write"})


def test_an_inclusion_mints_at_its_pair_address_and_reads_back(tmp_path, base_contract):
    from beliefs.coordination import inclusion_address

    writer, resolver, _profile = v4_writer(tmp_path, base_contract)
    project, view = _project_and_view(writer)
    inclusion = writer.mint_coordination("inclusion", project=project, content=_inclusion_content(view))
    revision = coordination_revision(inclusion, shared_view_kinds=V4_SHARED)
    assert revision.address == inclusion_address(project, view)
    facet = inclusion.facets[stored.COORDINATION_FACET]
    assert (facet["target"], facet["status"]) == (str(view), "included")
    assert resolver.resolve(revision.address) == inclusion


def test_a_v3_project_owns_an_inclusion_written_by_a_v4_writer(tmp_path, base_contract):
    v3 = coordination_profile(base_contract, version=3)
    v4 = coordination_profile(base_contract, version=4)
    old = mounted_root(tmp_path / "v3", v3)
    new = mounted_root(tmp_path / "v4", v4)
    resolver = CoordinationResolver({old: v3, new: v4})
    old_writer = CorpusWriter(old, DefaultExecutor, authority=FULL, coordination_resolver=resolver, profile=v3)
    new_writer = CorpusWriter(new, DefaultExecutor, authority=FULL, coordination_resolver=resolver, profile=v4)
    project = coordination_revision(
        old_writer.mint_coordination("project", content=content_for("project")), shared_view_kinds=()
    ).address
    view = coordination_revision(
        new_writer.mint_coordination("question", content=content_for("question")), shared_view_kinds=V4_SHARED
    ).address
    inclusion = new_writer.mint_coordination("inclusion", project=project, content=_inclusion_content(view))
    assert resolver.resolve(coordination_revision(inclusion, shared_view_kinds=V4_SHARED).address) == inclusion
    with pytest.raises(ValidationRefused, match="not declared"):
        old_writer.mint_coordination("inclusion", project=project, content=_inclusion_content(view))


@pytest.mark.parametrize(
    "case", ["missing", "pinned", "scoped", "project", "divergent", "status", "repeat", "malformed-target"]
)
def test_an_inclusion_genesis_refuses_every_bad_target_and_repeat(tmp_path, base_contract, case):
    from beliefs.errors import CoordinationAddressOccupied, InclusionTargetRefused

    profile = coordination_profile(base_contract, version=4)
    left = mounted_root(tmp_path / "left", profile)
    right = mounted_root(tmp_path / "right", profile)
    resolver = CoordinationResolver({left: profile, right: profile})
    writer = CorpusWriter(left, DefaultExecutor, authority=FULL, coordination_resolver=resolver, profile=profile)
    project, view = _project_and_view(writer)
    task = writer.mint_coordination("task", project=project, content=content_for("task"))
    content, expected = _inclusion_content(view), InclusionTargetRefused
    if case == "missing":
        content = _inclusion_content(CoordinationAddress(D))
    elif case == "pinned":
        content["target"] = f"{view}@{A}"
        expected = ValidationRefused
    elif case == "scoped":
        content = _inclusion_content(coordination_revision(task, shared_view_kinds=V4_SHARED).address)
        expected = ValidationRefused
    elif case == "project":
        content = _inclusion_content(project)
    elif case == "divergent":
        raw_add(right, raw_coordination_node("question", view.root, D, shared=True))
    elif case == "status":
        content = _inclusion_content(view, status="withdrawn")
        expected = ValidationRefused
    elif case == "repeat":
        writer.mint_coordination("inclusion", project=project, content=_inclusion_content(view))
        expected = CoordinationAddressOccupied
    else:
        content["target"] = "question:not-an-address"
        expected = ValidationRefused
    before = _stored_ids(left)
    with pytest.raises(expected) as caught:
        writer.mint_coordination("inclusion", project=project, content=content)
    if case == "divergent":
        assert isinstance(caught.value, InclusionTargetRefused)
        assert (
            caught.value.tips == tuple(sorted(tip.node.uid for tip in resolver.tips(view)))
            and len(caught.value.tips) == 2
        )
    assert _stored_ids(left) == before


def test_an_inclusion_requires_a_standing_owner_project(tmp_path, base_contract):
    writer, _resolver, _profile = v4_writer(tmp_path, base_contract)
    _project, view = _project_and_view(writer)
    with pytest.raises(ProjectNotResolvable):
        writer.mint_coordination("inclusion", project=CoordinationAddress(D), content=_inclusion_content(view))
    with pytest.raises(ProjectNotResolvable, match="question"):
        writer.mint_coordination("inclusion", project=view, content=_inclusion_content(view))


def test_an_inclusion_revision_keeps_its_target_and_admits_both_statuses(tmp_path, base_contract):
    from beliefs.coordination import inclusion_address
    from beliefs.errors import InclusionTargetRefused

    writer, resolver, _profile = v4_writer(tmp_path, base_contract)
    project, view = _project_and_view(writer)
    _other_project, other_view = _project_and_view(writer)
    first = writer.mint_coordination("inclusion", project=project, content=_inclusion_content(view))
    address = inclusion_address(project, view)
    withdrawn = writer.revise_coordination(
        "inclusion", address, predecessors=(first.uid,), content=_inclusion_content(view, status="withdrawn")
    )
    again = writer.revise_coordination(
        "inclusion", address, predecessors=(withdrawn.uid,), content=_inclusion_content(view)
    )
    assert resolver.resolve(address) == again
    for content, error in (
        (_inclusion_content(other_view), InclusionTargetRefused),
        (_inclusion_content(view, status="paused"), ValidationRefused),
    ):
        with pytest.raises(error):
            writer.revise_coordination("inclusion", address, predecessors=(again.uid,), content=content)
    # moving the pair to another view's address: its predecessors belong to this pair
    with pytest.raises(PredecessorMismatch):
        writer.revise_coordination(
            "inclusion",
            inclusion_address(project, other_view),
            predecessors=(again.uid,),
            content=_inclusion_content(view),
        )


def test_two_disconnected_geneses_share_one_pair_address_and_repair_after_the_target_is_gone(tmp_path, base_contract):
    from beliefs.coordination import inclusion_address

    profile = coordination_profile(base_contract, version=4)
    owner = mounted_root(tmp_path / "owner", profile)
    held = mounted_root(tmp_path / "held", profile)
    left = mounted_root(tmp_path / "left", profile)
    right = mounted_root(tmp_path / "right", profile)
    setup = CoordinationResolver({owner: profile, held: profile})
    project = coordination_revision(
        CorpusWriter(
            owner, DefaultExecutor, authority=FULL, coordination_resolver=setup, profile=profile
        ).mint_coordination("project", content=content_for("project")),
        shared_view_kinds=V4_SHARED,
    ).address
    view = coordination_revision(
        CorpusWriter(
            held, DefaultExecutor, authority=FULL, coordination_resolver=setup, profile=profile
        ).mint_coordination("question", content=content_for("question")),
        shared_view_kinds=V4_SHARED,
    ).address
    tips = []
    for side in (left, right):
        resolver = CoordinationResolver({owner: profile, held: profile, side: profile})
        writer = CorpusWriter(side, DefaultExecutor, authority=FULL, coordination_resolver=resolver, profile=profile)
        tips.append(writer.mint_coordination("inclusion", project=project, content=_inclusion_content(view)))
    address = inclusion_address(project, view)
    combined = CoordinationResolver({owner: profile, left: profile, right: profile})  # the target's root is gone
    assert combined.resolve(view) is None
    assert combined.resolve(address) == CoordinationRefused("divergent-view", tuple(tip.uid for tip in tips))
    writer = CorpusWriter(left, DefaultExecutor, authority=FULL, coordination_resolver=combined, profile=profile)
    repair = writer.revise_coordination(
        "inclusion",
        address,
        predecessors=tuple(tip.uid for tip in tips),
        content=_inclusion_content(view, status="withdrawn"),
    )
    assert combined.resolve(address) == repair
    assert repair.facets[stored.COORDINATION_FACET]["status"] == "withdrawn"


def test_a_stored_inclusion_whose_pair_does_not_derive_its_address_is_malformed(tmp_path, base_contract):
    from beliefs.errors import CoordinationHistoryMalformed

    profile = coordination_profile(base_contract, version=4)
    root = mounted_root(tmp_path, profile)
    raw = raw_coordination_node("inclusion", A, C, local=D, target=f"coord:{B}", status="included")
    raw_add(root, raw)
    with pytest.raises(CoordinationHistoryMalformed, match="pair"):
        CoordinationResolver({root: profile}).resolve(CoordinationAddress(A, D))


def test_a_forced_pair_digest_collision_refuses_on_the_combined_read(tmp_path, base_contract, monkeypatch):
    from beliefs import coordination
    from beliefs.errors import CoordinationHistoryMalformed

    profile = coordination_profile(base_contract, version=4)
    left = mounted_root(tmp_path / "left", profile)
    right = mounted_root(tmp_path / "right", profile)
    monkeypatch.setattr(coordination, "_pair_local", lambda project, target: D)
    for side, target, uid in ((left, B, C), (right, E, F)):
        raw_add(side, raw_coordination_node("inclusion", A, uid, local=D, target=f"coord:{target}", status="included"))
    with pytest.raises(CoordinationHistoryMalformed, match="target"):
        CoordinationResolver({left: profile, right: profile}).resolve(CoordinationAddress(A, D))


def test_an_insufficient_permit_refuses_an_inclusion_and_the_ordinary_one_admits_it(tmp_path, base_contract):
    from authority import ACTOR, lacking

    from beliefs.errors import PermitExceeded
    from beliefs.permit import Authority, RequiredCapabilities

    profile = coordination_profile(base_contract, version=4)
    setup, resolver = writer_with_resolver(tmp_path, profile)
    project, view = _project_and_view(setup)
    narrow = CorpusWriter(
        tmp_path,
        DefaultExecutor,
        authority=lacking(kinds=("inclusion",)),
        coordination_resolver=resolver,
        profile=profile,
    )
    before = _stored_ids(tmp_path)
    with pytest.raises(PermitExceeded):
        narrow.mint_coordination("inclusion", project=project, content=_inclusion_content(view))
    assert _stored_ids(tmp_path) == before
    ordinary = CorpusWriter(
        tmp_path,
        DefaultExecutor,
        authority=Authority(RequiredCapabilities.coordination().permit, ACTOR),
        coordination_resolver=resolver,
        profile=profile,
    )
    assert (
        ordinary.mint_coordination("inclusion", project=project, content=_inclusion_content(view)).kind == "inclusion"
    )
