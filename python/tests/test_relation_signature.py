"""Verdict-table tests for the relation signature check and assessment mirror.

Expected verdicts are written from the approved design specification
(relation endpoint enforcement, sections 4.1, 4.2 and 4.5), independently of
the implementation.
"""

from __future__ import annotations

from typing import Any

import pytest
from coordination_fixtures import coordination_profile
from nodes.core.node import Node
from nodes.core.relations import Relation

from beliefs import stored
from beliefs.errors import RelationSignatureRefused, SignatureRefused
from beliefs.profile import shipped_base_contract
from beliefs.relation_signature import (
    ASSESSMENT_EDGE_MISMATCH,
    RelationFault,
    assessment_edges_mismatch,
    refuse_relations,
    relation_faults,
    spelled_kind,
)

PROFILE = coordination_profile(shipped_base_contract(), version=2)


def _node(
    kind: str,
    node_id: str,
    relations: list[Relation] | None = None,
    *,
    deprecated_ids: list[str] | None = None,
    facets: dict[str, Any] | None = None,
) -> Node:
    return Node(
        id=node_id,
        kind=kind,
        title=node_id,
        relations=relations or [],
        deprecated_ids=deprecated_ids or [],
        facets=facets or {},
    )


@pytest.mark.parametrize(
    ("ref", "expected"),
    [
        ("dataset:d1", "dataset"),
        ("source-assertion:sa-1", "source-assertion"),
        ("dataset:a:b", "dataset"),
        ("dataset:", None),
        (":local", None),
        (":", None),
        ("bare", None),
        ("", None),
    ],
)
def test_spelled_kind(ref: str, expected: str | None) -> None:
    assert spelled_kind(ref) == expected


# Each row: (case_id, kind, node_id, deprecated_ids, relation, expected_reason)
VERDICT_TABLE: list[tuple[str, str, str, list[str], Relation, str | None]] = [
    # Conforming edges
    (
        "conforming-run-observes-dataset",
        "run",
        "run:r1",
        [],
        Relation(source="run:r1", predicate="observes", target="dataset:d1"),
        None,
    ),
    (
        "conforming-proposition-supersedes-proposition",
        "proposition",
        "proposition:p2",
        [],
        Relation(source="proposition:p2", predicate="supersedes", target="proposition:p1"),
        None,
    ),
    (
        "conforming-retraction-grounded-in-source",
        "retraction",
        "retraction:ret1",
        [],
        Relation(source="retraction:ret1", predicate="grounded-in", target="source:s1"),
        None,
    ),
    # Clause 1: undeclared-predicate
    (
        "clause1-world-undeclared-predicate",
        "proposition",
        "proposition:p1",
        [],
        Relation(source="proposition:p1", predicate="frobs", target="dataset:d1"),
        "undeclared-predicate",
    ),
    (
        "clause-order-undeclared-beats-unowned",
        "proposition",
        "proposition:p1",
        [],
        Relation(source="run:r1", predicate="frobs", target="dataset:d1"),
        "undeclared-predicate",
    ),
    # Clause 2: unowned-edge
    (
        "clause2-edge-between-two-other-records",
        "proposition",
        "proposition:p1",
        [],
        Relation(source="run:r1", predicate="observes", target="dataset:d1"),
        "unowned-edge",
    ),
    (
        "clause2-target-carried-run-produces-dataset",
        "dataset",
        "dataset:d1",
        [],
        Relation(source="run:r1", predicate="produces", target="dataset:d1"),
        "unowned-edge",
    ),
    (
        "clause2-target-carried-proposition-supersedes-proposition",
        "proposition",
        "proposition:p1",
        [],
        Relation(source="proposition:p2", predicate="supersedes", target="proposition:p1"),
        "unowned-edge",
    ),
    # Clause 3: source-kind
    (
        "clause3-wrong-source-kind",
        "proposition",
        "proposition:p1",
        [],
        Relation(source="proposition:p1", predicate="observes", target="dataset:d1"),
        "source-kind",
    ),
    # Clause 4: target-kind
    (
        "clause4-wrong-target-kind",
        "run",
        "run:r1",
        [],
        Relation(source="run:r1", predicate="observes", target="proposition:p1"),
        "target-kind",
    ),
    (
        "clause4-empty-local-part",
        "run",
        "run:r1",
        [],
        Relation(source="run:r1", predicate="observes", target="dataset:"),
        "target-kind",
    ),
    (
        "clause4-ref-without-colon",
        "run",
        "run:r1",
        [],
        Relation(source="run:r1", predicate="observes", target="not-a-typed-ref"),
        "target-kind",
    ),
    (
        "clause4-same-kind-unresolved-cross-kind",
        "proposition",
        "proposition:p1",
        [],
        Relation(source="proposition:p1", predicate="supersedes", target="composite:nowhere"),
        "target-kind",
    ),
    # Own endpoints: deprecated ids and self-edges
    (
        "own-source-cross-kind-alias-admitted-for-owning-kind",
        "run",
        "run:r1",
        ["source:old"],
        Relation(source="source:old", predicate="observes", target="dataset:d1"),
        None,
    ),
    (
        "own-source-cross-kind-alias-refused-for-spelled-kind-predicate",
        "run",
        "run:r1",
        ["source:old"],
        Relation(source="source:old", predicate="member_of", target="dataset:d1"),
        "source-kind",
    ),
    (
        "self-edge-allowed-both-sides-owning-kind",
        "proposition",
        "proposition:p1",
        [],
        Relation(source="proposition:p1", predicate="supersedes", target="proposition:p1"),
        None,
    ),
    (
        "self-edge-disallowed-target-owning-kind",
        "run",
        "run:r1",
        [],
        Relation(source="run:r1", predicate="observes", target="run:r1"),
        "target-kind",
    ),
    (
        "own-target-cross-kind-alias-judged-by-owning-kind",
        "run",
        "run:r1",
        ["dataset:old"],
        Relation(source="run:r1", predicate="observes", target="dataset:old"),
        "target-kind",
    ),
    (
        "own-target-cross-kind-alias-allowed-for-owning-kind",
        "proposition",
        "proposition:p1",
        ["dataset:old"],
        Relation(source="proposition:p1", predicate="supersedes", target="dataset:old"),
        None,
    ),
    # Prose records
    (
        "prose-undeclared-predicate-admitted",
        "discussion",
        "discussion:d1",
        [],
        Relation(source="discussion:d1", predicate="cites", target="dataset:x"),
        None,
    ),
    (
        "prose-undeclared-predicate-other-source-admitted-before-clause2",
        "discussion",
        "discussion:d1",
        [],
        Relation(source="run:r1", predicate="cites", target="dataset:x"),
        None,
    ),
    (
        "prose-declared-predicate-owned-refused-as-source-kind",
        "discussion",
        "discussion:d1",
        [],
        Relation(source="discussion:d1", predicate="supersedes", target="discussion:d2"),
        "source-kind",
    ),
    (
        "prose-declared-predicate-other-source-refused-as-unowned",
        "discussion",
        "discussion:d1",
        [],
        Relation(source="proposition:p1", predicate="supersedes", target="proposition:p2"),
        "unowned-edge",
    ),
]


@pytest.mark.parametrize(
    ("kind", "node_id", "deprecated_ids", "rel", "expected_reason"),
    [row[1:] for row in VERDICT_TABLE],
    ids=[row[0] for row in VERDICT_TABLE],
)
def test_relation_faults_verdict_table(
    kind: str,
    node_id: str,
    deprecated_ids: list[str],
    rel: Relation,
    expected_reason: str | None,
) -> None:
    node = _node(kind, node_id, [rel], deprecated_ids=deprecated_ids)
    faults = relation_faults(node, PROFILE)
    if expected_reason is None:
        assert faults == ()
    else:
        assert faults == (
            RelationFault(
                reason=expected_reason,
                predicate=rel.predicate,
                source=rel.source,
                target=rel.target,
            ),
        )


def test_coordination_role_and_unknown_kind_return_empty() -> None:
    coord = _node(
        "project",
        "project:p.1",
        [Relation(source="project:p.1", predicate="supersedes", target="project:p.0")],
    )
    assert PROFILE.kinds["project"].role == "coordination"
    assert relation_faults(coord, PROFILE) == ()

    unknown = _node(
        "unregistered-kind",
        "unregistered-kind:u1",
        [Relation(source="run:r1", predicate="frobs", target="dataset:d1")],
    )
    assert "unregistered-kind" not in PROFILE.kinds
    assert relation_faults(unknown, PROFILE) == ()


def test_multiple_faults_returned_in_stored_order() -> None:
    r1 = Relation(source="proposition:p1", predicate="frobs", target="dataset:d1")
    r2 = Relation(source="proposition:p1", predicate="supersedes", target="proposition:p2")
    r3 = Relation(source="run:r1", predicate="observes", target="dataset:d1")
    r4 = Relation(source="proposition:p1", predicate="observes", target="dataset:d1")
    node = _node("proposition", "proposition:p1", [r1, r2, r3, r4])
    assert relation_faults(node, PROFILE) == (
        RelationFault("undeclared-predicate", "frobs", "proposition:p1", "dataset:d1"),
        RelationFault("unowned-edge", "observes", "run:r1", "dataset:d1"),
        RelationFault("source-kind", "observes", "proposition:p1", "dataset:d1"),
    )


class TestAssessmentEdgesMirror:
    def _assessment(
        self,
        relations: list[Relation],
        facet: Any = None,
    ) -> Node:
        facets: dict[str, Any] = {}
        if facet is not None:
            facets[stored.ASSESSMENT_FACET] = facet
        return _node("assessment", "assessment:a1", relations, facets=facets)

    def test_exact_pair_in_either_order_matches(self) -> None:
        r_assesses = Relation(source="assessment:a1", predicate=stored.ASSESSES, target="proposition:p1")
        r_produced = Relation(source="assessment:a1", predicate=stored.PRODUCED_BY, target="run:r1")
        facet = {"proposition": "proposition:p1", "run": "run:r1", "standing": "empirical"}

        assert not assessment_edges_mismatch(self._assessment([r_assesses, r_produced], facet))
        assert not assessment_edges_mismatch(self._assessment([r_produced, r_assesses], facet))

    def test_missing_edge_mismatches(self) -> None:
        r_assesses = Relation(source="assessment:a1", predicate=stored.ASSESSES, target="proposition:p1")
        facet = {"proposition": "proposition:p1", "run": "run:r1", "standing": "empirical"}
        assert assessment_edges_mismatch(self._assessment([r_assesses], facet))

    def test_extra_edge_mismatches(self) -> None:
        r_assesses = Relation(source="assessment:a1", predicate=stored.ASSESSES, target="proposition:p1")
        r_produced = Relation(source="assessment:a1", predicate=stored.PRODUCED_BY, target="run:r1")
        r_extra = Relation(source="assessment:a1", predicate=stored.PRODUCED_BY, target="run:r2")
        facet = {"proposition": "proposition:p1", "run": "run:r1", "standing": "empirical"}
        assert assessment_edges_mismatch(self._assessment([r_assesses, r_produced, r_extra], facet))

    def test_repeated_edge_mismatches(self) -> None:
        r_assesses = Relation(source="assessment:a1", predicate=stored.ASSESSES, target="proposition:p1")
        r_produced = Relation(source="assessment:a1", predicate=stored.PRODUCED_BY, target="run:r1")
        facet = {"proposition": "proposition:p1", "run": "run:r1", "standing": "empirical"}
        assert assessment_edges_mismatch(self._assessment([r_assesses, r_produced, r_produced], facet))

    def test_pre_grammar_facet_without_standing_is_still_compared(self) -> None:
        facet = {"proposition": "proposition:p1", "run": "run:r1"}
        assert assessment_edges_mismatch(self._assessment([], facet))

        r_assesses = Relation(source="assessment:a1", predicate=stored.ASSESSES, target="proposition:p1")
        r_produced = Relation(source="assessment:a1", predicate=stored.PRODUCED_BY, target="run:r1")
        assert not assessment_edges_mismatch(self._assessment([r_assesses, r_produced], facet))

    def test_non_mapping_or_non_string_fields_return_false(self) -> None:
        node_non_mapping = Node.model_construct(
            id="assessment:a1",
            uid="u1",
            kind="assessment",
            title="a1",
            relations=[],
            facets={stored.ASSESSMENT_FACET: "not-a-mapping"},  # type: ignore[dict-item]
        )
        assert not assessment_edges_mismatch(node_non_mapping)

        node_non_string_run = self._assessment([], {"proposition": "proposition:p1", "run": 123})
        assert not assessment_edges_mismatch(node_non_string_run)

        node_non_string_prop = self._assessment([], {"proposition": None, "run": "run:r1"})
        assert not assessment_edges_mismatch(node_non_string_prop)

        node_missing_facet = self._assessment([], None)
        assert not assessment_edges_mismatch(node_missing_facet)

        non_assessment = _node(
            "proposition",
            "proposition:p1",
            [],
            facets={stored.ASSESSMENT_FACET: {"proposition": "proposition:p1", "run": "run:r1"}},
        )
        assert not assessment_edges_mismatch(non_assessment)


class TestRefuseRelations:
    def test_raises_first_fault_with_structured_fields(self) -> None:
        r1 = Relation(source="proposition:p1", predicate="frobs", target="dataset:d1")
        r2 = Relation(source="proposition:p1", predicate="observes", target="dataset:d1")
        node = _node("proposition", "proposition:p1", [r1, r2])

        with pytest.raises(RelationSignatureRefused) as exc_info:
            refuse_relations(node, PROFILE)

        exc = exc_info.value
        assert isinstance(exc, SignatureRefused)
        assert exc.reason == "undeclared-predicate"
        assert exc.predicate == "frobs"
        assert exc.source == "proposition:p1"
        assert exc.target == "dataset:d1"
        assert str(exc) == "proposition:p1: undeclared-predicate: proposition:p1 frobs dataset:d1"

    def test_raises_mirror_only_when_no_signature_fault_exists(self) -> None:
        # Both a signature fault AND a mirror mismatch -> signature fault wins.
        bad_sig = _node(
            "assessment",
            "assessment:a1",
            [
                Relation(source="assessment:a1", predicate=stored.ASSESSES, target="proposition:p1"),
                Relation(source="assessment:a1", predicate=stored.PRODUCED_BY, target="proposition:p2"),
            ],
            facets={stored.ASSESSMENT_FACET: {"proposition": "proposition:p1", "run": "run:r1"}},
        )
        with pytest.raises(RelationSignatureRefused) as exc_info:
            refuse_relations(bad_sig, PROFILE)
        assert exc_info.value.reason == "target-kind"

        # Valid signatures, mismatched mirror -> SignatureRefused (not RelationSignatureRefused).
        bad_mirror = _node(
            "assessment",
            "assessment:a1",
            [
                Relation(source="assessment:a1", predicate=stored.ASSESSES, target="proposition:p1"),
                Relation(source="assessment:a1", predicate=stored.PRODUCED_BY, target="run:r2"),
            ],
            facets={stored.ASSESSMENT_FACET: {"proposition": "proposition:p1", "run": "run:r1"}},
        )
        with pytest.raises(SignatureRefused) as mirror_exc:
            refuse_relations(bad_mirror, PROFILE)
        assert not isinstance(mirror_exc.value, RelationSignatureRefused)
        assert ASSESSMENT_EDGE_MISMATCH in str(mirror_exc.value)
        assert "assessment:a1" in str(mirror_exc.value)

    def test_conforming_node_does_not_raise(self) -> None:
        good = _node(
            "assessment",
            "assessment:a1",
            [
                Relation(source="assessment:a1", predicate=stored.ASSESSES, target="proposition:p1"),
                Relation(source="assessment:a1", predicate=stored.PRODUCED_BY, target="run:r1"),
            ],
            facets={stored.ASSESSMENT_FACET: {"proposition": "proposition:p1", "run": "run:r1"}},
        )
        refuse_relations(good, PROFILE)

    def test_unknown_reason_raises_value_error(self) -> None:
        with pytest.raises(ValueError, match="reason"):
            RelationSignatureRefused(
                "bad",
                reason="not-a-reason",
                predicate="observes",
                source="run:r1",
                target="dataset:d1",
            )
