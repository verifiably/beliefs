"""The controlled, additive retraction write path."""

from __future__ import annotations

from typing import ClassVar

import pytest
from authority import ACTOR, FULL, narrowed
from nodes.core.node import Node
from nodes.core.write_plan import CreateOp, DefaultExecutor
from profiles import WITH_BIOLOGY

from beliefs import errors, stored
from beliefs.corpus import ELIGIBLE_RETRACTION_TARGET_KINDS, CorpusWriter, _cycle_edges

PINNED = [{"name": "matrix", "digest": "sha256:" + "ab" * 32}]


class Recorder:
    plans: ClassVar[list[list]] = []

    def __init__(self, root):
        self._inner = DefaultExecutor(root)

    def execute(self, plan) -> None:
        Recorder.plans.append(list(plan))
        self._inner.execute(plan)


@pytest.fixture()
def writer(tmp_path) -> CorpusWriter:
    Recorder.plans = []
    return CorpusWriter(tmp_path, Recorder, authority=FULL, profile=WITH_BIOLOGY)


def content_identity(node: Node) -> str:
    digest = stored.stored_semantic_hash(node)
    assert digest is not None
    return digest


def mint_eligible_assessment(writer: CorpusWriter) -> Node:
    from fixtures.corpus_write import admissible

    return writer.add(admissible(writer))


def retraction_for(target: Node, *, reason: str = "defective-code") -> Node:
    return stored.retraction_node(
        title="retraction",
        target=stored.NodeTarget(target.id, target.id, content_identity(target)),
        reason=reason,
        rationale="the recorded result is invalid",
        grounds=("verification:v1",),
        actor=ACTOR,
        event_token="event-1",
    )


def test_a_retraction_naming_another_actor_is_refused(tmp_path):
    writer = CorpusWriter(
        tmp_path,
        Recorder,
        authority=narrowed(
            kinds=("assessment", "dataset", "proposition", "retraction", "run", "procedure", "analysis-spec"),
            families=("corpus-write",),
            actor="not-tester",
        ),
        profile=WITH_BIOLOGY,
    )
    target = mint_eligible_assessment(writer)
    with pytest.raises(errors.ActorMismatch):
        writer.retract(retraction_for(target))


def test_a_retraction_under_its_own_actor_mints(tmp_path):
    writer = CorpusWriter(
        tmp_path,
        Recorder,
        authority=narrowed(
            kinds=("assessment", "dataset", "proposition", "retraction", "run", "procedure", "analysis-spec"),
            families=("corpus-write",),
        ),
        profile=WITH_BIOLOGY,
    )
    target = mint_eligible_assessment(writer)
    assert writer.retract(retraction_for(target)).kind == "retraction"


def without_grounds(record: Node) -> Node:
    facet = dict(record.facets[stored.RETRACTION_FACET])
    facet["grounds"] = []
    record.facets[stored.RETRACTION_FACET] = facet
    record.relations = [relation for relation in record.relations if relation.predicate != stored.GROUNDED_IN]
    return stored.stamp_semantic_identity(record)


def malformed_grounds(record: Node, grounds) -> Node:
    facet = dict(record.facets[stored.RETRACTION_FACET])
    if grounds is None:
        del facet["grounds"]
    else:
        facet["grounds"] = grounds
    record.facets[stored.RETRACTION_FACET] = facet
    record.relations = [relation for relation in record.relations if relation.predicate != stored.GROUNDED_IN]
    return stored.stamp_semantic_identity(record)


def test_retract_is_create_only_and_target_untouched(writer):
    target = mint_eligible_assessment(writer)
    before = writer.read_view.get(target.id).model_dump(mode="json")

    admitted = writer.retract(retraction_for(target))

    assert len(Recorder.plans[-1]) == 1
    assert all(isinstance(op, CreateOp) for op in Recorder.plans[-1])
    assert writer.read_view.get(admitted.id) == admitted
    assert writer.read_view.get(target.id).model_dump(mode="json") == before


def test_counter_retraction_targets_a_retraction_as_a_new_chain_link(writer):
    target = mint_eligible_assessment(writer)
    first = writer.retract(retraction_for(target))

    counter = writer.retract(retraction_for(first, reason="upstream-retraction"))

    assert counter.relations[0].target == first.id
    assert writer.read_view.holds(target.id)
    assert writer.read_view.holds(first.id)


def test_retract_uses_relocation_missing_for_an_absent_node_target(writer):
    absent = stored.retraction_node(
        title="absent",
        target=stored.NodeTarget("assessment:absent", "assessment:absent", "sha256:" + "cd" * 32),
        reason="defective-code",
        rationale="missing",
        grounds=("verification:v1",),
        actor=ACTOR,
        event_token="event-1",
    )

    with pytest.raises(errors.RelocationTargetMissing):
        writer.retract(absent)


def test_retract_refuses_a_node_target_with_the_wrong_content_identity(writer):
    target = mint_eligible_assessment(writer)
    record = stored.retraction_node(
        title="wrong identity",
        target=stored.NodeTarget(target.id, target.id, "sha256:" + "ff" * 32),
        reason="defective-code",
        rationale="wrong tuple",
        grounds=("verification:v1",),
        actor=ACTOR,
        event_token="event-1",
    )

    with pytest.raises(errors.RetractionTargetUnresolvable):
        writer.retract(record)

    assert not writer.read_view.holds(record.id)


def test_retract_refuses_an_ineligible_kind_before_resolution(writer):
    proposition = stored.proposition_node("absent", title="absent", claim={"operator": "affects"})

    with pytest.raises(errors.RetractionTargetIneligible):
        writer.retract(retraction_for(proposition))


def test_retract_accepts_an_exact_route_identity(writer):
    dataset = writer.add(
        stored.dataset_node(
            title="derived",
            resources=PINNED,
            basis={
                "tag": "single",
                "routes": [
                    {
                        "identity": "route:one",
                        "run": "run:r1",
                        "ancestor": "dataset:raw",
                        "transforms": ["dataset:raw"],
                    }
                ],
            },
        )
    )
    record = stored.retraction_node(
        title="route retraction",
        target=stored.RouteTarget(dataset.id, dataset.id, content_identity(dataset), "route:one"),
        reason="wrong-route",
        rationale="the selected route was wrong",
        grounds=("verification:v1",),
        actor=ACTOR,
        event_token="event-1",
    )

    from fixtures_cut4 import path_for

    before_bytes = path_for(writer.root, dataset.id).read_bytes()
    before = writer.read_view.get(dataset.id)
    before_basis = stored.lineage_basis(before)
    before_hash = stored.stored_semantic_hash(before)
    count = len(tuple(writer.read_view.iter_stored()))
    assert writer.retract(record).id == record.id
    after = writer.read_view.get(dataset.id)
    assert path_for(writer.root, dataset.id).read_bytes() == before_bytes
    assert stored.lineage_basis(after) == before_basis
    assert stored.stored_semantic_hash(after) == before_hash
    assert len(tuple(writer.read_view.iter_stored())) == count + 1


def test_retract_refuses_a_route_absent_from_the_stamped_basis(writer):
    dataset = writer.add(
        stored.dataset_node(
            title="derived",
            resources=PINNED,
            basis={"tag": "single", "routes": [{"identity": "route:one"}]},
        )
    )
    record = stored.retraction_node(
        title="route retraction",
        target=stored.RouteTarget(dataset.id, dataset.id, content_identity(dataset), "route:other"),
        reason="wrong-route",
        rationale="the selected route was wrong",
        grounds=("verification:v1",),
        actor=ACTOR,
        event_token="event-1",
    )

    with pytest.raises(errors.RetractionTargetUnresolvable):
        writer.retract(record)


def test_retract_refuses_a_route_dataset_with_the_wrong_content_identity(writer):
    dataset = writer.add(
        stored.dataset_node(
            title="derived",
            resources=PINNED,
            basis={"tag": "single", "routes": [{"identity": "route:one"}]},
        )
    )
    record = stored.retraction_node(
        title="route retraction",
        target=stored.RouteTarget(dataset.id, dataset.id, "sha256:" + "ff" * 32, "route:one"),
        reason="wrong-route",
        rationale="the dataset identity is wrong",
        grounds=("verification:v1",),
        actor=ACTOR,
        event_token="event-1",
    )

    with pytest.raises(errors.RetractionTargetUnresolvable):
        writer.retract(record)

    assert not writer.read_view.holds(record.id)


def test_malformed_grounds_refuse_before_target_resolution(writer):
    absent = stored.retraction_node(
        title="absent",
        target=stored.NodeTarget("assessment:absent", "assessment:absent", "sha256:" + "cd" * 32),
        reason="defective-code",
        rationale="missing",
        grounds=("verification:v1",),
        actor=ACTOR,
        event_token="event-1",
    )

    with pytest.raises(errors.RetractionGroundsMissing):
        writer.retract(without_grounds(absent))


def test_retract_refuses_missing_grounds_with_the_public_subtype(writer):
    target = mint_eligible_assessment(writer)

    for grounds in (None, [], [""], ["", ""]):
        with pytest.raises(errors.RetractionGroundsMissing):
            writer.retract(malformed_grounds(retraction_for(target), grounds))


def test_retract_keeps_malformed_ground_lists_in_validation_refused(writer):
    target = mint_eligible_assessment(writer)

    for grounds in ([1], ["verification:v1", 1], ["", "verification:v1"]):
        with pytest.raises(errors.ValidationRefused):
            writer.retract(malformed_grounds(retraction_for(target), grounds))


def test_retract_refuses_a_stale_stamp_at_the_boundary(writer):
    target = mint_eligible_assessment(writer)
    record = retraction_for(target)
    record.facets[stored.RETRACTION_FACET]["rationale"] = "changed without restamping"

    with pytest.raises(errors.ValidationRefused):
        writer.retract(record)


def test_retract_translates_malformed_raw_shapes_to_validation_refused(writer):
    target = mint_eligible_assessment(writer)
    record = retraction_for(target)
    record.facets[stored.RETRACTION_FACET]["target"] = {"arm": "node"}
    stored.stamp_semantic_identity(record)

    with pytest.raises(errors.ValidationRefused):
        writer.retract(record)


def test_retract_errors_are_write_refusals():
    for refusal in (
        errors.RetractionTargetIneligible,
        errors.RetractionTargetUnresolvable,
        errors.RetractionGroundsMissing,
    ):
        assert issubclass(refusal, errors.WriteRefused)


def test_retraction_target_kind_tuple_is_exact():
    assert ELIGIBLE_RETRACTION_TARGET_KINDS == (
        "assessment",
        "retraction",
        "verification",
        "procedure",
        "referent-mapping",
        "proxy-model",
        "classification-rule",
        "assumptions-register",
        "dataset-overlap",
    )


def test_retract_accepts_a_verification_target(writer):
    verification = writer.add(
        stored.verification_node(
            "v1",
            title="v1",
            assessment="assessment-identity",
            assessment_ref="assessment:a1",
            scope="clean-environment",
            verdict="passed",
        )
    )

    assert writer.retract(retraction_for(verification)).relations[0].target == verification.id


def test_cycle_validator_returns_the_offending_edges():
    assert _cycle_edges({"retraction:a": ("retraction:b",), "retraction:b": ("retraction:a",)}) == (
        ("retraction:a", "retraction:b"),
        ("retraction:b", "retraction:a"),
    )


def test_retract_round_trip_both_changed_shapes_reopen_clean_with_standing(tmp_path):
    from profiles import BASE, WITH_BIOLOGY, pins_for

    from beliefs import corpus
    from beliefs.relation_signature import relation_faults

    # 1. Node retraction with successor on a disposable corpus.
    node_writer = CorpusWriter(tmp_path / "node_corpus", Recorder, authority=FULL, profile=WITH_BIOLOGY)
    node_writer.adopt_manifest(profile=pins_for(WITH_BIOLOGY))
    target = mint_eligible_assessment(node_writer)
    node_ret = stored.retraction_node(
        title="node with successor",
        target=stored.NodeTarget(target.id, target.id, content_identity(target)),
        reason="defective-code",
        rationale="replaced",
        grounds=("verification:v1",),
        actor=ACTOR,
        event_token="rt-node-succ",
        successor="assessment:a2",
    )
    admitted_node = node_writer.retract(node_ret)
    reopened_node_view = corpus.ReadView.opened_at(node_writer.root)
    loaded_node = reopened_node_view.get(admitted_node.id)
    assert [(r.source, r.predicate, r.target) for r in loaded_node.relations] == [
        (loaded_node.id, stored.RETRACTS, target.id),
        (loaded_node.id, stored.GROUNDED_IN, "verification:v1"),
    ]
    assert loaded_node.facets[stored.RETRACTION_FACET]["successor"] == "assessment:a2"
    assert relation_faults(loaded_node, WITH_BIOLOGY) == ()
    assert [f for f in corpus.corpus_check(reopened_node_view, WITH_BIOLOGY) if f.ref == loaded_node.id] == []
    assert corpus.standing_in_local_view(reopened_node_view, target.id) is False

    # 2. Route retraction on a disposable corpus.
    route_writer = CorpusWriter(tmp_path / "route_corpus", Recorder, authority=FULL, profile=BASE)
    route_writer.adopt_manifest(profile=pins_for(BASE))
    dataset = route_writer.add(
        stored.dataset_node(
            title="derived",
            resources=PINNED,
            basis={"tag": "single", "routes": [{"identity": "route:one"}]},
        )
    )
    route_ret = stored.retraction_node(
        title="route retraction",
        target=stored.RouteTarget(dataset.id, dataset.id, content_identity(dataset), "route:one"),
        reason="wrong-route",
        rationale="wrong route",
        grounds=("verification:v1",),
        actor=ACTOR,
        event_token="rt-route",
    )
    admitted_route = route_writer.retract(route_ret)
    reopened_route_view = corpus.ReadView.opened_at(route_writer.root)
    loaded_route = reopened_route_view.get(admitted_route.id)
    assert [(r.source, r.predicate, r.target) for r in loaded_route.relations] == [
        (loaded_route.id, stored.GROUNDED_IN, "verification:v1"),
    ]
    assert loaded_route.facets[stored.RETRACTION_FACET]["target"]["dataset"] == dataset.id
    assert relation_faults(loaded_route, BASE) == ()
    assert [f for f in corpus.corpus_check(reopened_route_view, BASE) if f.ref == loaded_route.id] == []
    assert corpus.standing_in_local_view(reopened_route_view, dataset.id) is True


def test_deleting_or_moving_dataset_named_by_route_retraction_reports_unresolved_target(tmp_path):
    from profiles import BASE
    from test_relocation import MOVE_FIELDS, _writer

    from beliefs import corpus, relocation

    def _seed_route(root):
        w = _writer(root)
        ds = w.add(
            stored.dataset_node(
                title="derived",
                resources=PINNED,
                basis={"tag": "single", "routes": [{"identity": "route:one"}]},
            )
        )
        ret = w.retract(
            stored.retraction_node(
                title="route retraction",
                target=stored.RouteTarget(ds.id, ds.id, content_identity(ds), "route:one"),
                reason="wrong-route",
                rationale="bad route",
                grounds=("verification:v1",),
                actor=ACTOR,
                event_token="rf2",
            )
        )
        return w, ds, ret

    # Delete case: dataset deletes cleanly; route retraction remains and audits as target-invalid (detail="target").
    del_writer, del_ds, del_ret = _seed_route(tmp_path / "delete_case")
    del_writer.delete(del_ds.id)
    assert not del_writer.read_view.holds(del_ds.id)
    assert del_writer.read_view.holds(del_ret.id)
    del_findings = [
        f
        for f in corpus.corpus_check(corpus.ReadView.opened_at(del_writer.root), BASE)
        if f.ref == del_ret.id and f.code == "retraction-target-invalid"
    ]
    assert [(f.code, f.detail) for f in del_findings] == [("retraction-target-invalid", "target")]

    # Move case: dataset moves to destination cleanly; source retraction audits as target-invalid (detail="target").
    src_writer, move_ds, move_ret = _seed_route(tmp_path / "move_src")
    dst_writer = _writer(tmp_path / "move_dst")
    moved_node, _, _ = relocation.move(src_writer, dst_writer, move_ds.id, **MOVE_FIELDS)
    assert moved_node.id == move_ds.id
    assert not src_writer.read_view.holds(move_ds.id)
    assert dst_writer.read_view.holds(move_ds.id)
    assert src_writer.read_view.holds(move_ret.id)
    move_findings = [
        f
        for f in corpus.corpus_check(corpus.ReadView.opened_at(src_writer.root), BASE)
        if f.ref == move_ret.id and f.code == "retraction-target-invalid"
    ]
    assert [(f.code, f.detail) for f in move_findings] == [("retraction-target-invalid", "target")]
