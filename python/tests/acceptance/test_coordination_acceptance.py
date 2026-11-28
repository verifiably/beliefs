from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from authority import FULL
from coordination_fixtures import AT, content_for, raw_add, raw_coordination_node
from nodes.core.corpus import Corpus
from nodes.core.node import Node
from nodes.core.relations import Relation
from test_belief import scenario as belief_scenario
from test_world_epoch_acceptance import shipped_bindings

from beliefs import stored
from beliefs.belief import Belief, evaluate
from beliefs.consulted import CorpusPins
from beliefs.coordination import CoordinationAddress, CoordinationRefused, coordination_revision
from beliefs.corpus import CoordinationResolver, ReadView, corpus_check
from beliefs.errors import (
    CoordinationAddressOccupied,
    CoordinationHistoryMalformed,
    CoordinationKindUnsupported,
    ImportRefused,
    PredecessorMismatch,
    PredecessorNotStanding,
    ProjectNotResolvable,
    ValidationRefused,
)
from beliefs.profile import ProfileSpec
from beliefs.root import open_corpus
from beliefs.view_query import parse_view_query
from beliefs.world import derive, epoch, load_manifest


def writers(case: tuple[tuple[Path, Path], ProfileSpec]):
    roots, profile = case
    resolver = CoordinationResolver(dict.fromkeys(roots, profile))
    return (
        roots,
        resolver,
        tuple(open_corpus(root, authority=FULL, coordination_resolver=resolver, profile=profile) for root in roots),
    )


def test_view_queries_reject_coordination_addresses():
    with pytest.raises(ValueError, match="world-tier"):
        parse_view_query(
            {
                "version": "science.view-query.v1",
                "clauses": [{"all": [{"addresses": ["coord:" + "a" * 32]}]}],
            }
        )


def test_coordination_fields_reject_world_addresses(durable_coordination_roots):
    _roots, _resolver, (writer, _other) = writers(durable_coordination_roots)
    project = writer.mint_coordination("project", content=content_for("project"))
    with pytest.raises(ValidationRefused):
        writer.mint_coordination(
            "task",
            project=coordination_revision(project, shared_view_kinds=()).address,
            content=content_for("task", depends=["dataset:x"]),
        )


def test_renaming_a_project_preserves_every_subordinate_address(durable_coordination_roots, monkeypatch):
    _roots, resolver, (writer, _other) = writers(durable_coordination_roots)
    values = iter(("a" * 32, "b" * 32, "c" * 32, "d" * 32, "e" * 32))
    monkeypatch.setattr("beliefs.corpus.secrets", SimpleNamespace(token_hex=lambda _: next(values)))
    project = writer.mint_coordination("project", content=content_for("project", name="a" * 32))
    project_address = coordination_revision(project, shared_view_kinds=()).address
    task = writer.mint_coordination("task", project=project_address, content=content_for("task"))
    renamed = writer.revise_coordination(
        "project",
        project_address,
        predecessors=(project.uid,),
        content=content_for("project", name="different"),
    )
    assert resolver.resolve(project_address) == renamed
    assert resolver.resolve(coordination_revision(task, shared_view_kinds=()).address) == task
    assert coordination_revision(task, shared_view_kinds=()).address.root == project_address.root


def test_project_identity_is_independent_of_corpus_identity_and_mount(
    durable_coordination_roots,
):
    (left, right), profile = durable_coordination_roots
    left_resolver = CoordinationResolver({left: profile})
    writer = open_corpus(left, authority=FULL, coordination_resolver=left_resolver, profile=profile)
    first = writer.mint_coordination("project", content=content_for("project", name="one"))
    second = writer.mint_coordination("project", content=content_for("project", name="two"))
    left_manifest = load_manifest(left)
    right_manifest = load_manifest(right)
    assert (
        coordination_revision(first, shared_view_kinds=()).address.root
        != coordination_revision(second, shared_view_kinds=()).address.root
    )
    assert left_manifest.corpus_id == load_manifest(left).corpus_id
    Corpus(right).add(first.model_copy(deep=True))
    assert (
        CoordinationResolver({right: profile}).resolve(coordination_revision(first, shared_view_kinds=()).address)
        == first
    )
    assert load_manifest(left).corpus_id == left_manifest.corpus_id
    assert load_manifest(right).corpus_id == right_manifest.corpus_id


def test_genesis_names_zero_predecessors(durable_coordination_roots):
    _roots, _resolver, (writer, _other) = writers(durable_coordination_roots)
    project = writer.mint_coordination("project", content=content_for("project"))
    assert coordination_revision(project, shared_view_kinds=()).predecessors == ()


def test_every_edit_is_a_new_whole_revision(durable_coordination_roots):
    _roots, resolver, (writer, _other) = writers(durable_coordination_roots)
    project = writer.mint_coordination("project", content=content_for("project", name="old"))
    address = coordination_revision(project, shared_view_kinds=()).address
    revised = writer.revise_coordination(
        "project",
        address,
        predecessors=(project.uid,),
        content=content_for("project", name="new"),
    )
    assert revised.uid != project.uid
    assert revised.relations[0].target == project.id
    assert resolver.resolve(address) == revised
    assert resolver.resolve(address.pinned(project.uid)) == project


def test_every_ordinary_door_refuses_coordination(durable_coordination_roots):
    (root, _), _profile = durable_coordination_roots
    writer = open_corpus(root, authority=FULL, profile=_profile)
    node = Node(id="note:old", kind="note", title="old")
    calls = (
        lambda: writer.add(node),
        lambda: writer.revise(node),
        lambda: writer.supersede(node, of=node.id),
        lambda: writer.retract(node),
    )
    for call in calls:
        with pytest.raises(CoordinationKindUnsupported):
            call()


def test_import_refuses_and_names_the_coordination_member(durable_coordination_roots):
    _roots, _resolver, (writer, source) = writers(durable_coordination_roots)
    member = source.mint_coordination("project", content=content_for("project"))
    source.profile.validate_document(member)
    with pytest.raises(ImportRefused, match="coordination records are replicated") as caught:
        writer.import_bundle([member], observer="o", instrument="i", opened_at=AT, closed_at=AT)
    assert caught.value.member == member.id


def test_coordination_door_refuses_world_kinds(durable_coordination_roots):
    _roots, _resolver, (writer, _other) = writers(durable_coordination_roots)
    for kind in stored.WORLD_KINDS:
        with pytest.raises(CoordinationKindUnsupported):
            writer.mint_coordination(kind, content=content_for("project"))


def test_reusing_an_existing_revision_pair_refuses_before_a_plan(durable_coordination_roots, monkeypatch):
    _roots, _resolver, (writer, _other) = writers(durable_coordination_roots)
    values = iter(("a" * 32, "b" * 32, "a" * 32, "b" * 32))
    monkeypatch.setattr("beliefs.corpus.secrets", SimpleNamespace(token_hex=lambda _: next(values)))
    writer.mint_coordination("project", content=content_for("project"))
    # the repeated address is occupied before its (uid, id) pair could repeat
    with pytest.raises(CoordinationAddressOccupied):
        writer.mint_coordination("project", content=content_for("project"))


def test_a_superseded_predecessor_refuses_at_commit(durable_coordination_roots):
    _roots, _resolver, (writer, _other) = writers(durable_coordination_roots)
    first = writer.mint_coordination("project", content=content_for("project"))
    address = coordination_revision(first, shared_view_kinds=()).address
    writer.revise_coordination(
        "project",
        address,
        predecessors=(first.uid,),
        content=content_for("project", name="next"),
    )
    with pytest.raises(PredecessorNotStanding):
        writer.revise_coordination(
            "project",
            address,
            predecessors=(first.uid,),
            content=content_for("project", name="stale"),
        )


def test_continuity_refuses_a_standing_predecessor_of_another_address_or_kind(
    durable_coordination_roots,
):
    _roots, _resolver, (writer, _other) = writers(durable_coordination_roots)
    project = writer.mint_coordination("project", content=content_for("project"))
    other = writer.mint_coordination("project", content=content_for("project", name="other"))
    task = writer.mint_coordination(
        "task", project=coordination_revision(project, shared_view_kinds=()).address, content=content_for("task")
    )
    for predecessor in (other.uid, task.uid):
        with pytest.raises(PredecessorMismatch):
            writer.revise_coordination(
                "project",
                coordination_revision(project, shared_view_kinds=()).address,
                predecessors=(predecessor,),
                content=content_for("project"),
            )


def divergent(case):
    (left, right), profile = case
    left_writer = open_corpus(
        left, authority=FULL, coordination_resolver=CoordinationResolver({left: profile}), profile=profile
    )
    genesis = left_writer.mint_coordination("project", content=content_for("project"))
    Corpus(right).add(genesis.model_copy(deep=True))
    address = coordination_revision(genesis, shared_view_kinds=()).address
    left_tip = left_writer.revise_coordination(
        "project",
        address,
        predecessors=(genesis.uid,),
        content=content_for("project", name="left"),
    )
    right_writer = open_corpus(
        right, authority=FULL, coordination_resolver=CoordinationResolver({right: profile}), profile=profile
    )
    right_tip = right_writer.revise_coordination(
        "project",
        address,
        predecessors=(genesis.uid,),
        content=content_for("project", name="right"),
    )
    resolver = CoordinationResolver({left: profile, right: profile})
    repair_writer = open_corpus(left, authority=FULL, coordination_resolver=resolver, profile=profile)
    return address, resolver, repair_writer, left_tip, right_tip


def test_siblings_refuse_with_sorted_tips_independent_of_mount_order(
    durable_coordination_roots,
):
    address, resolver, _writer, left_tip, right_tip = divergent(durable_coordination_roots)
    expected = CoordinationRefused("divergent-view", (left_tip.uid, right_tip.uid))
    assert resolver.resolve(address) == expected
    roots, profile = durable_coordination_roots
    assert CoordinationResolver({roots[1]: profile, roots[0]: profile}).resolve(address) == expected


def test_all_tip_repair_restores_resolution_and_retains_siblings(
    durable_coordination_roots,
):
    address, resolver, writer, left_tip, right_tip = divergent(durable_coordination_roots)
    repair = writer.revise_coordination(
        "project",
        address,
        predecessors=(right_tip.uid, left_tip.uid),
        content=content_for("project", name="repair"),
    )
    assert resolver.resolve(address) == repair
    assert resolver.resolve(address.pinned(left_tip.uid)) == left_tip
    assert resolver.resolve(address.pinned(right_tip.uid)) == right_tip


def test_a_raw_cycle_has_no_tip_and_an_audit_finding(durable_coordination_roots):
    root, profile = durable_coordination_roots[0][0], durable_coordination_roots[1]
    first = raw_coordination_node("project", "a" * 32, "b" * 32)
    second = raw_coordination_node("project", "a" * 32, "c" * 32)
    first.relations = [Relation(source=first.id, predicate=stored.SUPERSEDES, target=second.id)]
    second.relations = [Relation(source=second.id, predicate=stored.SUPERSEDES, target=first.id)]
    raw_add(root, first, second)
    assert CoordinationResolver({root: profile}).resolve(CoordinationAddress("a" * 32)) is None
    assert any(
        finding.code == "coordination-supersession-cycle"
        for finding in corpus_check(open_corpus(root, authority=FULL, profile=profile).read_view, profile)
    )


def test_a_malformed_facet_is_reported_and_refuses_its_history(durable_coordination_roots):
    root, profile = durable_coordination_roots[0][0], durable_coordination_roots[1]
    valid = raw_coordination_node("project", "a" * 32, "b" * 32)
    malformed = raw_coordination_node("project", "a" * 32, "c" * 32)
    malformed.facets[stored.COORDINATION_FACET]["project"] = "bad"
    raw_add(root, valid, malformed)
    with pytest.raises(CoordinationHistoryMalformed) as caught:
        CoordinationResolver({root: profile}).resolve(CoordinationAddress("a" * 32))
    assert caught.value.record == malformed.id
    assert any(
        finding.code == "coordination-facet-malformed" and finding.ref == malformed.id
        for finding in corpus_check(open_corpus(root, authority=FULL, profile=profile).read_view, profile)
    )


def test_a_subordinate_under_a_missing_project_refuses(durable_coordination_roots):
    _roots, _resolver, (writer, _other) = writers(durable_coordination_roots)
    with pytest.raises(ProjectNotResolvable) as caught:
        writer.mint_coordination("task", project=CoordinationAddress("a" * 32), content=content_for("task"))
    assert caught.value.tips == ()


def test_a_subordinate_under_a_divergent_project_names_the_project_tips(
    durable_coordination_roots,
):
    address, _resolver, writer, left_tip, right_tip = divergent(durable_coordination_roots)
    with pytest.raises(ProjectNotResolvable) as caught:
        writer.mint_coordination("task", project=address, content=content_for("task"))
    assert caught.value.tips == tuple(sorted((left_tip.uid, right_tip.uid)))


def test_an_undeclared_kind_mints_nothing(durable_coordination_roots):
    _roots, _resolver, (writer, _other) = writers(durable_coordination_roots)
    project = writer.mint_coordination("project", content=content_for("project"))
    # Not `publication`: that kind is declared by v2 and refused at the door.
    with pytest.raises(ValidationRefused, match="not declared"):
        writer.mint_coordination(
            "milestone",
            project=coordination_revision(project, shared_view_kinds=()).address,
            content=content_for("decision"),
        )
    assert all(
        node.kind != "milestone"
        for root in durable_coordination_roots[0]
        for node in ReadView.opened_at(root).iter_stored()
    )


def test_malformed_query_refuses(durable_coordination_roots):
    _roots, _resolver, (writer, _other) = writers(durable_coordination_roots)
    query = {
        "version": "science.view-query.v1",
        "clauses": [{"all": []}],
    }
    with pytest.raises(ValidationRefused):
        writer.mint_coordination("project", content=content_for("project", query=query))


def test_an_unresolved_anchor_is_accepted(durable_coordination_roots):
    _roots, _resolver, (writer, _other) = writers(durable_coordination_roots)
    query = {
        "version": "science.view-query.v1",
        "clauses": [{"all": [{"addresses": ["dataset:not-held"]}]}],
    }
    accepted = writer.mint_coordination("project", content=content_for("project", query=query))
    assert accepted.kind == "project"


def test_coordination_moves_epoch_identity_not_world_maps_or_belief_input(
    durable_coordination_world,
):
    world, corpus_root, profile = durable_coordination_world
    bindings = shipped_bindings(world)
    corpus_id = load_manifest(corpus_root).corpus_id
    before = epoch.build_epoch(world, coverage=frozenset({corpus_id}), bindings=bindings)
    resolver = CoordinationResolver({corpus_root: profile})
    open_corpus(corpus_root, authority=FULL, coordination_resolver=resolver, profile=profile).mint_coordination(
        "project", content=content_for("project")
    )
    after = epoch.build_epoch(world, coverage=frozenset({corpus_id}), bindings=bindings)
    assert before.packaging_identity != after.packaging_identity
    for member in (
        "address-map.yaml",
        "producers-map.yaml",
        "retraction-discovery-map.yaml",
        "coreference-map.yaml",
        "producer-snapshot.yaml",
    ):
        assert before.members[member] == after.members[member]
    assert (
        before.documents["certification-receipt.yaml"]["inventory"]
        == after.documents["certification-receipt.yaml"]["inventory"]
    )
    before_snapshot = derive.producer_snapshot(yaml.safe_load(before.members["producer-snapshot.yaml"])).identity()
    after_snapshot = derive.producer_snapshot(yaml.safe_load(after.members["producer-snapshot.yaml"])).identity()
    assert before_snapshot == after_snapshot
    ordinary = belief_scenario()
    pin = ordinary["context"].pins["c1"]
    pinned = {
        "c1": CorpusPins(
            pin.science_contract,
            {
                **pin.domains,
                "coordination": "coordination:" + profile.activated_contracts["coordination"],
            },
        )
    }
    first = evaluate(
        **{
            **ordinary,
            "context": replace(
                ordinary["context"],
                producer_snapshot_identity=before_snapshot,
                pins=pinned,
            ),
        }
    )
    second = evaluate(
        **{
            **ordinary,
            "context": replace(
                ordinary["context"],
                producer_snapshot_identity=after_snapshot,
                pins=pinned,
            ),
        }
    )
    assert isinstance(first, Belief) and isinstance(second, Belief)
    assert first.belief_input_digest == second.belief_input_digest


# --- coordination v4 shared views on durable mixed-pin roots (beliefs-2cb65d) ---

SHARED_KINDS = ("question", "hypothesis", "topic", "theme")


def mixed(durable_mixed_coordination_roots):
    roots, profiles = durable_mixed_coordination_roots
    resolver = CoordinationResolver({roots[3]: profiles[3], roots[4]: profiles[4]})
    v3 = open_corpus(roots[3], authority=FULL, coordination_resolver=resolver, profile=profiles[3])
    v4 = open_corpus(roots[4], authority=FULL, coordination_resolver=resolver, profile=profiles[4])
    return roots, profiles, resolver, v3, v4


def test_v4_mints_every_shared_kind_without_a_project_and_reads_it_back(durable_mixed_coordination_roots):
    from coordination_fixtures import EMPTY_QUERY

    roots, profiles, resolver, _v3, v4 = mixed(durable_mixed_coordination_roots)
    shared = profiles[4].coordination_shared_view_kinds
    minted = {kind: v4.mint_coordination(kind, content=content_for(kind)) for kind in SHARED_KINDS}
    reopened = CoordinationResolver({roots[3]: profiles[3], roots[4]: profiles[4]})
    for kind, node in minted.items():
        address = coordination_revision(node, shared_view_kinds=shared).address
        assert address.local is None and node.facets[stored.COORDINATION_FACET]["query"] == EMPTY_QUERY
        assert reopened.resolve(address) == node == resolver.resolve(address.pinned(node.uid))
        assert set(reopened.standing(kind)) == {address}
    assert evaluate_empty(minted["question"]) == ()


def evaluate_empty(node):
    """`clauses: []` selects nothing (the projects design's empty query)."""
    query = parse_view_query(node.facets[stored.COORDINATION_FACET]["query"])
    return tuple(query.clauses)


def test_each_writer_admits_only_its_own_form(durable_mixed_coordination_roots):
    from beliefs.errors import CoordinationShapeRefused

    _roots, profiles, resolver, v3, v4 = mixed(durable_mixed_coordination_roots)
    project = v3.mint_coordination("project", content=content_for("project"))
    project_address = coordination_revision(project, shared_view_kinds=()).address
    scoped = v3.mint_coordination("question", project=project_address, content=content_for("question"))
    scoped_address = coordination_revision(scoped, shared_view_kinds=()).address
    shared = v4.mint_coordination("question", content=content_for("question"))
    shared_address = coordination_revision(shared, shared_view_kinds=profiles[4].coordination_shared_view_kinds).address
    with pytest.raises(CoordinationShapeRefused):
        v4.mint_coordination("question", project=project_address, content=content_for("question"))
    with pytest.raises(CoordinationShapeRefused):
        v3.mint_coordination("question", content=content_for("question"))
    with pytest.raises(CoordinationShapeRefused):
        v4.revise_coordination(
            "question", scoped_address, predecessors=(scoped.uid,), content=content_for("question", name="via v4")
        )
    with pytest.raises(CoordinationShapeRefused):
        v3.revise_coordination(
            "question", shared_address, predecessors=(shared.uid,), content=content_for("question", name="via v3")
        )
    # the old scoped form still revises through its own pin, and both forms list together
    revised = v3.revise_coordination(
        "question", scoped_address, predecessors=(scoped.uid,), content=content_for("question", name="via v3")
    )
    assert resolver.resolve(scoped_address) == revised
    assert set(resolver.standing("question")) == {scoped_address, shared_address}
    # a v4 project owns a task as before; a v3 project's address stays project-scoped
    task = v4.mint_coordination("task", project=project_address, content=content_for("task"))
    assert coordination_revision(task, shared_view_kinds=profiles[4].coordination_shared_view_kinds).address.root == (
        project_address.root
    )


def _world_inputs(world, corpus_root, bindings):
    corpus_id = load_manifest(corpus_root).corpus_id
    built = epoch.build_epoch(world, coverage=frozenset({corpus_id}), bindings=bindings)
    maps = {
        member: built.members[member]
        for member in (
            "address-map.yaml",
            "producers-map.yaml",
            "retraction-discovery-map.yaml",
            "coreference-map.yaml",
            "producer-snapshot.yaml",
        )
    }
    snapshot = derive.producer_snapshot(yaml.safe_load(built.members["producer-snapshot.yaml"])).identity()
    return built, maps, built.documents["certification-receipt.yaml"]["inventory"], snapshot


def test_shared_view_and_inclusion_writes_move_no_world_map_or_belief_input(durable_v4_coordination_world):
    """W18 at v4: each new kind of act leaves the world index and the belief input digest
    alone; only the corpus state (and so the epoch's packaging identity) moves."""
    from beliefs.coordination import inclusion_address

    world, corpus_root, profile = durable_v4_coordination_world
    shared = profile.coordination_shared_view_kinds
    bindings = shipped_bindings(world)
    resolver = CoordinationResolver({corpus_root: profile})
    writer = open_corpus(corpus_root, authority=FULL, coordination_resolver=resolver, profile=profile)
    project = coordination_revision(
        writer.mint_coordination("project", content=content_for("project")), shared_view_kinds=shared
    ).address
    ordinary = belief_scenario()
    pin = ordinary["context"].pins["c1"]
    pinned = {
        "c1": CorpusPins(
            pin.science_contract,
            {**pin.domains, "coordination": "coordination:" + profile.activated_contracts["coordination"]},
        )
    }

    def belief(snapshot):
        return evaluate(
            **{**ordinary, "context": replace(ordinary["context"], producer_snapshot_identity=snapshot, pins=pinned)}
        )

    state = {}

    def act(name, perform):
        before = _world_inputs(world, corpus_root, bindings)
        result = perform()
        after = _world_inputs(world, corpus_root, bindings)
        assert before[0].packaging_identity != after[0].packaging_identity, name
        assert before[1] == after[1] and before[2] == after[2] and before[3] == after[3], name
        assert belief(before[3]) == belief(after[3]), name
        state[name] = result
        return result

    question = act("mint shared", lambda: writer.mint_coordination("question", content=content_for("question")))
    view = coordination_revision(question, shared_view_kinds=shared).address
    act(
        "revise shared",
        lambda: writer.revise_coordination(
            "question", view, predecessors=(question.uid,), content=content_for("question", name="reworded")
        ),
    )
    inclusion_content = content_for("inclusion", target=str(view), status="included")
    included = act(
        "mint inclusion", lambda: writer.mint_coordination("inclusion", project=project, content=inclusion_content)
    )
    act(
        "withdraw inclusion",
        lambda: writer.revise_coordination(
            "inclusion",
            inclusion_address(project, view),
            predecessors=(included.uid,),
            content={**inclusion_content, "status": "withdrawn"},
        ),
    )
    assert set(state) == {"mint shared", "revise shared", "mint inclusion", "withdraw inclusion"}


def _tree(root):
    return {str(path.relative_to(root)): path.read_bytes() for path in sorted(root.rglob("*")) if path.is_file()}


def _v3_history(durable_mixed_coordination_roots):
    """A v3 root holding a project, a scoped question and a task, as a v3 writer leaves them."""
    roots, profiles, resolver, v3, _v4 = mixed(durable_mixed_coordination_roots)
    project = v3.mint_coordination("project", content=content_for("project"))
    project_address = coordination_revision(project, shared_view_kinds=()).address
    question = v3.mint_coordination("question", project=project_address, content=content_for("question"))
    task = v3.mint_coordination("task", project=project_address, content=content_for("task"))
    return roots, profiles, resolver, (project, question, task)


def test_a_v4_writer_beside_v3_contents_leaves_their_bytes_and_identities(durable_mixed_coordination_roots):
    from beliefs.coordination import inclusion_address
    from beliefs.mount import compile_mount_profile

    roots, profiles, resolver, held = _v3_history(durable_mixed_coordination_roots)
    v3_bytes, v3_manifest = _tree(roots[3]), load_manifest(roots[3])
    v4 = open_corpus(roots[4], authority=FULL, coordination_resolver=resolver, profile=profiles[4])
    shared = profiles[4].coordination_shared_view_kinds
    project_address = coordination_revision(held[0], shared_view_kinds=()).address
    view = coordination_revision(
        v4.mint_coordination("question", content=content_for("question")), shared_view_kinds=shared
    ).address
    v4.mint_coordination(
        "inclusion", project=project_address, content=content_for("inclusion", target=str(view), status="included")
    )
    assert _tree(roots[3]) == v3_bytes and load_manifest(roots[3]) == v3_manifest
    remounted = {root: compile_mount_profile(root) for root in (roots[3], roots[4])}
    assert remounted[roots[3]].compiled_identity == profiles[3].compiled_identity
    assert remounted[roots[4]].compiled_identity == profiles[4].compiled_identity
    reader = CoordinationResolver(remounted)
    for node in held:
        address = coordination_revision(node, shared_view_kinds=()).address
        assert reader.resolve(address) == node and reader.resolve(address.pinned(node.uid)) == node
    shared_view, inclusion = reader.resolve(view), reader.resolve(inclusion_address(project_address, view))
    assert type(shared_view) is Node and type(inclusion) is Node
    assert shared_view.kind == "question"
    assert inclusion.facets["coordination"]["target"] == str(view)
    assert not corpus_check(open_corpus(roots[3], authority=FULL, profile=profiles[3]).read_view, profiles[3])


def test_a_historical_scoped_view_revises_through_its_own_pin_beside_v4(durable_mixed_coordination_roots):
    """The disposable branch: the same v3 history, its scoped question revised by the v3 writer
    while a v4 root is mounted, and read back at its original address by both pins."""
    from beliefs.mount import compile_mount_profile

    roots, profiles, resolver, (_project, question, _task) = _v3_history(durable_mixed_coordination_roots)
    v3 = open_corpus(roots[3], authority=FULL, coordination_resolver=resolver, profile=profiles[3])
    address = coordination_revision(question, shared_view_kinds=()).address
    revised = v3.revise_coordination(
        "question", address, predecessors=(question.uid,), content=content_for("question", name="revised in v3")
    )
    reader = CoordinationResolver({root: compile_mount_profile(root) for root in (roots[3], roots[4])})
    assert reader.resolve(address) == revised and reader.resolve(address.pinned(question.uid)) == question
    assert address in reader.standing("question")
