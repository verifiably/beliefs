from dataclasses import FrozenInstanceError

import pytest
from coordination_fixtures import raw_coordination_node

from beliefs import stored
from beliefs.coordination import (
    CoordinationAddress,
    CoordinationRefused,
    coordination_facet_malformed,
    coordination_revision,
)
from beliefs.errors import MalformedRecord

HEX_A = "a" * 32
HEX_B = "b" * 32
HEX_C = "c" * 32


@pytest.mark.parametrize(
    ("wire", "value"),
    [
        (f"coord:{HEX_A}", CoordinationAddress(HEX_A)),
        (f"coord:{HEX_A}@{HEX_C}", CoordinationAddress(HEX_A, revision=HEX_C)),
        (f"coord:{HEX_A}/{HEX_B}", CoordinationAddress(HEX_A, HEX_B)),
        (f"coord:{HEX_A}/{HEX_B}@{HEX_C}", CoordinationAddress(HEX_A, HEX_B, HEX_C)),
    ],
)
def test_coordination_addresses_round_trip_exactly(wire, value):
    assert CoordinationAddress.parse(wire) == value
    assert str(value) == wire


@pytest.mark.parametrize(
    "wire",
    [
        "coord:a",
        f"coord:{HEX_A.upper()}",
        f"coord:{HEX_A}/",
        f"coord:{HEX_A}//{HEX_B}",
        f"project:{HEX_A}",
    ],
)
def test_coordination_addresses_refuse_noncanonical_text(wire):
    with pytest.raises(ValueError, match="coordination address"):
        CoordinationAddress.parse(wire)


def test_coordination_addresses_are_frozen():
    address = CoordinationAddress(HEX_A)
    with pytest.raises(FrozenInstanceError):
        address.root = HEX_B  # pyright: ignore[reportAttributeAccessIssue]


def test_the_resolver_refusal_vocabulary_is_closed_and_tips_are_canonical():
    assert CoordinationRefused("divergent-view", (HEX_B, HEX_A, HEX_A)).tips == (HEX_A, HEX_B)
    with pytest.raises(ValueError, match="reason"):
        CoordinationRefused("new-reason", ())  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="tip"):
        CoordinationRefused("divergent-view", ("bad",))


def test_the_world_inventory_is_exactly_the_banked_kinds():
    assert stored.WORLD_KINDS == (
        "proposition",
        "source-assertion",
        "assessment",
        "analysis-spec",
        "run",
        "verification",
        "dataset",
        "dataset-overlap",
        "source",
        "holdings-observation",
        "retraction",
        "instrument-certification",
        "coreference-attestation",
        "act-report",
        "composite",
        "exposure-event",
        "reservation-assignment",
        "assumptions-register",
        "procedure",
        "referent-mapping",
        "proxy-model",
        "classification-rule",
    )
    assert not set(stored.WORLD_KINDS) & {
        "project",
        "question",
        "hypothesis",
        "topic",
        "theme",
        "task",
        "decision",
        "note",
    }


def test_a_stored_coordination_revision_decodes_its_address_and_predecessors():
    predecessor = raw_coordination_node("project", HEX_A, HEX_B)
    node = raw_coordination_node("project", HEX_A, HEX_C, supersedes=(predecessor.id,))
    revision = coordination_revision(node, shared_view_kinds=())
    assert revision.node == node
    assert revision.address == CoordinationAddress(HEX_A)
    assert revision.predecessors == (predecessor.id,)


def test_the_stored_coordination_envelope_is_strict():
    node = raw_coordination_node("project", HEX_A, HEX_C)
    node.facets["extra"] = {}
    assert coordination_facet_malformed(node, shared_view_kinds=())
    with pytest.raises(MalformedRecord):
        coordination_revision(node, shared_view_kinds=())


# --- pin-aware decoding (coordination v4) ---------------------------------------

V4_SHARED = frozenset({"question", "hypothesis", "topic", "theme"})


def test_a_shared_view_decodes_at_its_owner_free_root_under_a_v4_pin():
    node = raw_coordination_node("question", HEX_A, HEX_C, shared=True)
    revision = coordination_revision(node, shared_view_kinds=V4_SHARED)
    assert revision.address == CoordinationAddress(HEX_A)
    assert revision.address.root == HEX_A and revision.address.local is None


@pytest.mark.parametrize(
    "case",
    [
        "v4-shape-under-v3",
        "owner-fields-on-shared",
        "scoped-under-v4",
        "scoped-without-local",
        "project-with-local",
        "view-id-on-scoped",
        "id-mismatch",
    ],
)
def test_each_holding_pin_admits_only_its_own_shape(case):
    shared = V4_SHARED
    if case == "v4-shape-under-v3":
        node, shared = raw_coordination_node("question", HEX_A, HEX_C, shared=True), frozenset()
    elif case == "owner-fields-on-shared":
        node = raw_coordination_node("question", HEX_A, HEX_C, shared=True)
        node.facets[stored.COORDINATION_FACET]["project"] = HEX_B
    elif case == "scoped-under-v4":
        node = raw_coordination_node("question", HEX_A, HEX_C, local=HEX_B)
    elif case == "scoped-without-local":
        node, shared = raw_coordination_node("task", HEX_A, HEX_C), frozenset()
    elif case == "project-with-local":
        node, shared = raw_coordination_node("project", HEX_A, HEX_C, local=HEX_B), frozenset()
    elif case == "view-id-on-scoped":
        node, shared = raw_coordination_node("task", HEX_A, HEX_C, local=HEX_B), frozenset()
        node.facets[stored.COORDINATION_FACET]["view_id"] = HEX_A
    else:
        node = raw_coordination_node("question", HEX_A, HEX_C, shared=True)
        node.id = f"question:{HEX_B}.{HEX_C}"
    assert coordination_facet_malformed(node, shared_view_kinds=shared)
    with pytest.raises(MalformedRecord):
        coordination_revision(node, shared_view_kinds=shared)


def test_a_coordination_reference_is_told_apart_from_a_world_reference_by_form():
    assert CoordinationAddress.parse(f"coord:{HEX_A}").root == HEX_A
    for world in (f"question:{HEX_A}.{HEX_C}", f"dataset:{HEX_A}"):
        with pytest.raises(ValueError):
            CoordinationAddress.parse(world)
