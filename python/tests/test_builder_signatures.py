"""Every kernel builder emits relations conforming to the compiled base signatures."""

from __future__ import annotations

from dataclasses import replace

import pytest
from authority import ACTOR, FULL
from fixtures.corpus_write import OperationRecorder
from fixtures_cut3 import carry_registers, typed_target
from nodes.core.node import Node
from nodes.core.write_plan import DefaultExecutor
from profiles import WITH_BIOLOGY, pins_for
from test_composite_boundary import SNAPSHOT, A, B, C, _claim
from test_reservation import _assignment, _event, _knowledge_event
from test_reservation_boundary import _root
from test_source_assertion_boundary import _assertion
from test_stored import _testing_writer
from verification_fixtures import publish_corpus

from beliefs import stored, verify
from beliefs.composite import build_composite
from beliefs.corpus import CorpusWriter
from beliefs.profile import shipped_base
from beliefs.projection import project_claim
from beliefs.relation_signature import assessment_edges_mismatch, relation_faults

PROFILE = shipped_base()

_NODE_TARGET = stored.NodeTarget(
    ref="assessment:a1",
    resolved="assessment:a1",
    content_identity="sha256:" + "ab" * 32,
)
_ROUTE_TARGET = stored.RouteTarget(
    dataset="dataset:d1",
    resolved="dataset:d1",
    content_identity="sha256:" + "cd" * 32,
    route_identity="route:one",
)
_SNAPSHOT_TARGET = stored.SnapshotTarget(
    subject_kind="producer",
    subject_identity="1" * 64,
)


def _retraction(
    target: stored.NodeTarget | stored.RouteTarget | stored.SnapshotTarget,
    *,
    successor: str | None = None,
) -> Node:
    return stored.retraction_node(
        title="retraction",
        target=target,
        reason="defective-code",
        rationale="why",
        grounds=("verification:v1", "source:s1"),
        actor="keith",
        event_token="tok",
        successor=successor,
    )


@pytest.mark.parametrize(
    ("case_id", "node"),
    [
        ("retraction-node-no-successor", _retraction(_NODE_TARGET)),
        ("retraction-node-retraction-successor-control", _retraction(_NODE_TARGET, successor="retraction:r2")),
        ("retraction-node-replacing-successor", _retraction(_NODE_TARGET, successor="assessment:a2")),
        ("retraction-route-no-successor", _retraction(_ROUTE_TARGET)),
        ("retraction-route-with-successor", _retraction(_ROUTE_TARGET, successor="dataset:d2")),
        ("retraction-snapshot-no-successor", _retraction(_SNAPSHOT_TARGET)),
        ("retraction-snapshot-with-successor", _retraction(_SNAPSHOT_TARGET, successor="2" * 64)),
    ],
    ids=lambda item: item if isinstance(item, str) else "",
)
def test_retraction_builder_conforms_to_relation_signatures(case_id: str, node: Node) -> None:
    assert relation_faults(node, PROFILE) == (), f"{case_id}: unexpected relation faults"


def _remaining_builders(tmp_path) -> list[tuple[str, Node]]:
    root = tmp_path / "builders"
    port = OperationRecorder(root, authority=FULL, profile=WITH_BIOLOGY)
    writer = CorpusWriter(root, DefaultExecutor, authority=FULL, profile=WITH_BIOLOGY, operation_port=port)
    writer.adopt_manifest(profile=pins_for(WITH_BIOLOGY))

    prop_ab = writer.add(stored.proposition_node("ab", title="ab", claim=project_claim(_claim("EX:a", "EX:b"))))
    prop_bc = writer.add(
        stored.proposition_node("bc", title="bc", claim=project_claim(_claim("EX:b", "EX:c", polarity="negative")))
    )
    source = writer.add(stored.source_node(title="src", identifiers={"doi": "10.1234/builder"}))

    run = stored.run_node(
        "r1",
        title="r1",
        spec="analysis-spec:s1",
        observes=["dataset:d-obs"],
        reads=["dataset:d-read"],
        transforms=["dataset:d-tr"],
        produces=["dataset:d-out"],
    )
    run_pub = stored.run_publication_node(
        "a" * 64,
        title="run-pub",
        projection="{}",
        spec="analysis-spec:s1",
        observes=("dataset:d-obs",),
        reads=("dataset:d-read",),
        transforms=("dataset:d-tr",),
        produces=("dataset:d-out",),
    )
    assessment = stored.assessment_node(
        "a1",
        title="a1",
        spec="s1",
        run="run:r1",
        proposition=prop_ab.id,
        outcome="supported",
        interpretation_rule="r",
        target=typed_target(),
    )
    ver_stored = stored.verification_node(
        "v1",
        title="v1",
        assessment="a" * 64,
        assessment_ref=assessment.id,
        scope="clean-environment",
        verdict="passed",
    )
    ver_writer = carry_registers(_testing_writer(tmp_path / "ver"))
    published = publish_corpus(ver_writer, publish=False)
    ver_pub = verify.publication_node(published.derived, assessment_ref=published.assessment.id)
    comp_val, _ = build_composite(
        WITH_BIOLOGY,
        writer.read_view,
        shape="dag",
        nodes=[A, B, C],
        members=[prop_ab.id, prop_bc.id],
        snapshot=SNAPSHOT,
        slug="g1",
    )
    comp_node = writer.add(stored.composite_node(comp_val, title="g1"))
    sa_node = stored.source_assertion_node(_assertion(source, prop_ab), title="sa")
    ev_node = stored.exposure_event_node(
        _event(
            subjects=(source.id,),
            propositions=(prop_ab.id,),
            evidence=("act-report:" + "3" * 64,),
            recorded_by=ACTOR,
            observer=ACTOR,
        ),
        title="ev",
    )
    ra_node = stored.reservation_assignment_node(
        _assignment(
            events=(ev_node.id,),
            scope=prop_ab.id,
            applies="reservation-assignment:" + "4" * 64,
            flagged=("assessment:a1",),
            prior_runs=("run:r1",),
            evidence=(ev_node.id,),
            assigned_by=ACTOR,
        ),
        title="ra",
    )

    # Each kind `supersede` accepts: proposition, composite, reservation-assignment.
    sup_prop = writer.supersede(
        stored.proposition_node("ab2", title="ab2", claim=project_claim(_claim("EX:a", "EX:c"))),
        of=prop_ab.id,
    )
    comp_val2, _ = build_composite(
        WITH_BIOLOGY,
        writer.read_view,
        shape="dag",
        nodes=[A, B],
        members=[prop_ab.id],
        snapshot=SNAPSHOT,
        slug="g2",
    )
    sup_comp = writer.supersede(stored.composite_node(comp_val2, title="g2"), of=comp_node.id)
    ev1 = writer.add(
        stored.exposure_event_node(_knowledge_event("2026-11-01T00:00:00Z", recorded_by=ACTOR), title="e1")
    )
    ev2 = writer.add(
        stored.exposure_event_node(_knowledge_event("2026-11-02T00:00:00Z", recorded_by=ACTOR), title="e2")
    )
    ra_root = writer.add(stored.reservation_assignment_node(_root((ev1.id,), assigned_by=ACTOR), title="ra-root"))
    ra_succ_val = replace(
        _root((ev1.id, ev2.id), assigned_by=ACTOR),
        predecessor=ra_root.id,
        evidence=(ev2.id,),
        account="second event",
        assigned_at="2026-11-07T10:00:00Z",
    )
    sup_ra = writer.supersede(stored.reservation_assignment_node(ra_succ_val, title="ra-succ"), of=ra_root.id)

    return [
        ("run_node", run),
        ("run_publication_node", run_pub),
        ("assessment_node", assessment),
        ("verification_node", ver_stored),
        ("verify.publication_node", ver_pub),
        ("composite_node", comp_node),
        ("source_assertion_node", sa_node),
        ("exposure_event_node", ev_node),
        ("reservation_assignment_node", ra_node),
        ("supersede-proposition", sup_prop),
        ("supersede-composite", sup_comp),
        ("supersede-reservation-assignment", sup_ra),
    ]


def test_every_remaining_builder_and_supersede_kind_conforms(tmp_path) -> None:
    built = _remaining_builders(tmp_path)
    for name, node in built:
        assert node.relations, f"{name}: expected at least one emitted relation"
        assert relation_faults(node, PROFILE) == (), f"{name}: unexpected relation faults"
        if node.kind == "assessment":
            assert not assessment_edges_mismatch(node), f"{name}: assessment mirror mismatch"
