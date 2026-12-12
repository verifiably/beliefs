"""Every kernel builder emits relations conforming to the compiled base signatures."""

from __future__ import annotations

import pytest
from nodes.core.node import Node

from beliefs import stored
from beliefs.profile import shipped_base
from beliefs.relation_signature import relation_faults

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
