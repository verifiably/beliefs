"""`beliefs.composite` — construction, classification, identity, the stored shape."""

from __future__ import annotations

from pathlib import Path

import pytest
from fixtures_cut4 import raw_write, reopen
from nodes.core.node import Node

from beliefs import composite, stored
from beliefs.claim import Member, Referent, build_claim
from beliefs.composite import CompositeError, CompositeNode, build_composite
from beliefs.contract import parse_base_contract, parse_domain_contract
from beliefs.contract.domain import ReleaseBinding
from beliefs.errors import MalformedRecord
from beliefs.profile import compile_profile
from beliefs.projection import claim_identity, project_claim
from beliefs.resolution import TermOutcome, build_snapshot

REPO = Path(__file__).resolve().parents[2]
BASE = parse_base_contract(
    __import__("yaml").safe_load((REPO / "contracts/science/CONTRACT.yaml").read_text()), source="<base>"
)
TESTING = parse_domain_contract(
    __import__("yaml").safe_load((REPO / "fixtures/contracts/testing.yaml").read_text()),
    source="<t>",
    base=BASE,
    predecessor=None,
)
PROFILE = compile_profile(BASE, [TESTING])
EX = ReleaseBinding(namespace="EX", release="2026-01-01")

ENTITY, OUTCOME = "testing/entity", "testing/outcome"
A, B, C = CompositeNode(ENTITY, "EX:a"), CompositeNode(ENTITY, "EX:b"), CompositeNode(OUTCOME, "EX:y")
CONSULTED = build_snapshot(readable={EX: ["EX:a", "EX:b", "EX:y", "EX:isolated"]})
EXCLUDING = build_snapshot(readable={EX: ["EX:a", "EX:b", "EX:y"]})
UNCONSULTED = build_snapshot()


def _claim(operator: str, cause: str, effect: str, *, polarity: str | None = "positive", layer: str = "causal"):
    """A claim over an operator whose roles are `cause: entity` and `effect: outcome`."""
    return build_claim(
        PROFILE,
        operator=operator,
        roles={"cause": Referent(ENTITY, cause), "effect": Referent(OUTCOME, effect)},
        layer=layer,
        polarity=polarity,
    )


def _proposition(slug: str, claim) -> Node:
    return stored.proposition_node(slug, title=slug, claim=project_claim(claim))


def _corpus(tmp_path: Path, *nodes: Node):
    root = tmp_path / "corpus"
    root.mkdir()
    for node in nodes:
        raw_write(root, node)
    return reopen(root)


AB = _claim("testing/affects", "EX:a", "EX:y")  # a → y, positive
NEG = _claim("testing/affects", "EX:b", "EX:y", polarity="negative")


class TestConstruction:
    def test_a_dag_of_two_edges_builds_and_reports_signs(self, tmp_path):
        view = _corpus(tmp_path, _proposition("ab", AB), _proposition("neg", NEG))
        value, receipt = build_composite(
            PROFILE,
            view,
            shape="dag",
            nodes=[A, B, C],
            members=["proposition:ab", "proposition:neg"],
            snapshot=CONSULTED,
            slug="two",
        )
        assert value.facet.nodes == (A, B, C)  # sorted by (sort, term): entity before outcome
        assert value.facet.members == tuple(sorted([claim_identity(AB), claim_identity(NEG)]))
        assert {(e.cause, e.effect, e.sign) for e in value.edges} == {(A, C, "positive"), (B, C, "negative")}
        assert receipt.identity == value.identity
        assert receipt.outcomes == {
            "node:0": TermOutcome.MEMBER,
            "node:1": TermOutcome.MEMBER,
            "node:2": TermOutcome.MEMBER,
        }

    def test_authoring_order_does_not_move_identity_but_an_isolated_node_does(self, tmp_path):
        view = _corpus(tmp_path, _proposition("ab", AB), _proposition("neg", NEG))
        one, _ = build_composite(
            PROFILE,
            view,
            shape="dag",
            nodes=[C, B, A],
            members=["proposition:neg", "proposition:ab"],
            snapshot=CONSULTED,
            slug="one",
        )
        two, _ = build_composite(
            PROFILE,
            view,
            shape="dag",
            nodes=[A, B, C],
            members=["proposition:ab", "proposition:neg"],
            snapshot=CONSULTED,
            slug="two",
        )
        three, _ = build_composite(
            PROFILE,
            view,
            shape="dag",
            nodes=[A, B, C, CompositeNode(ENTITY, "EX:isolated")],
            members=["proposition:ab", "proposition:neg"],
            snapshot=CONSULTED,
            slug="three",
        )
        assert one.identity == two.identity != three.identity

    def test_nodes_and_no_members_is_legal(self, tmp_path):
        value, receipt = build_composite(
            PROFILE, _corpus(tmp_path), shape="dag", nodes=[A, B], members=[], snapshot=CONSULTED, slug="empty"
        )
        assert value.edges == () and value.facet.members == ()
        assert set(receipt.outcomes) == {"node:0", "node:1"}

    @pytest.mark.parametrize(
        ("nodes", "members", "code"),
        [
            ([], [], "composite-nodes-empty"),
            ([A, A], [], "composite-duplicate"),
            ([A, C], ["proposition:ab", "proposition:ab"], "composite-duplicate"),
            ([A], ["proposition:ab"], "composite-member-outside-nodes"),
            ([A, C], ["proposition:missing"], "composite-member-unresolvable"),
        ],
    )
    def test_form_refusals(self, tmp_path, nodes, members, code):
        view = _corpus(tmp_path, _proposition("ab", AB))
        with pytest.raises(CompositeError) as caught:
            build_composite(PROFILE, view, shape="dag", nodes=nodes, members=members, snapshot=CONSULTED, slug="x")
        assert caught.value.code == code

    def test_an_unknown_shape_refuses(self, tmp_path):
        with pytest.raises(CompositeError) as caught:
            build_composite(
                PROFILE, _corpus(tmp_path), shape="pag", nodes=[A], members=[], snapshot=CONSULTED, slug="x"
            )
        assert caught.value.code == "composite-shape"

    def test_a_member_that_is_not_a_proposition_refuses(self, tmp_path):
        dataset = stored.dataset_node(title="d", resources=[{"name": "m", "digest": "sha256:" + "1" * 64}])
        with pytest.raises(CompositeError) as caught:
            build_composite(
                PROFILE,
                _corpus(tmp_path, dataset),
                shape="dag",
                nodes=[A, C],
                members=[dataset.id],
                snapshot=CONSULTED,
                slug="x",
            )
        assert caught.value.code == "composite-member-kind"

    def test_an_operator_whose_template_declares_no_edge_refuses(self, tmp_path):
        stat = build_claim(
            PROFILE,
            operator="testing/correlates-with",
            roles={"parties": [Member(Referent(ENTITY, "EX:a")), Member(Referent(OUTCOME, "EX:y"))]},
            layer="statistical",
            polarity="positive",
        )
        measured = build_claim(
            PROFILE,
            operator="testing/measured-by",
            roles={"subject": Referent(ENTITY, "EX:a"), "instrument": Referent("testing/method", "EX:m")},
            layer="methodological",
        )
        view = _corpus(tmp_path, _proposition("stat", stat), _proposition("measured", measured))
        for ref in ("proposition:stat", "proposition:measured"):
            with pytest.raises(CompositeError) as caught:
                build_composite(PROFILE, view, shape="dag", nodes=[A, C], members=[ref], snapshot=CONSULTED, slug="x")
            assert caught.value.code == "composite-member-undeclared"  # no edge; the layer check never runs

    def test_a_causal_operator_member_at_another_layer_refuses_on_layer(self, tmp_path):
        # `affects` declares an edge, but this claim asserts it at the statistical layer.
        member = _claim("testing/affects", "EX:a", "EX:y", layer="statistical")
        view = _corpus(tmp_path, _proposition("m", member))
        with pytest.raises(CompositeError) as caught:
            build_composite(
                PROFILE, view, shape="dag", nodes=[A, C], members=["proposition:m"], snapshot=CONSULTED, slug="x"
            )
        assert caught.value.code == "composite-member-layer"

    def test_a_null_form_causal_member_refuses_and_forms_no_edge(self, tmp_path):
        # `affects` admits both forms and declares an edge; a `"null"` claim
        # asserts the effect is absent, so it is no arrow of the graph.
        member = build_claim(
            PROFILE,
            operator="testing/affects",
            roles={"cause": Referent(ENTITY, "EX:a"), "effect": Referent(OUTCOME, "EX:y")},
            layer="causal",
            form="null",
        )
        view = _corpus(tmp_path, _proposition("m", member))
        with pytest.raises(CompositeError) as caught:
            build_composite(
                PROFILE, view, shape="dag", nodes=[A, C], members=["proposition:m"], snapshot=CONSULTED, slug="x"
            )
        assert caught.value.code == "composite-member-not-polar"

    def test_an_isolated_node_with_an_undeclared_sort_refuses_in_shared_classification(self, tmp_path):
        from beliefs.composite import CompositeFacet, classify
        from beliefs.contract.base import COMPOSITE_GRAMMAR

        facet = CompositeFacet(
            grammar=COMPOSITE_GRAMMAR, shape="dag", nodes=(CompositeNode("nowhere/sort", "EX:z"),), members=()
        )
        with pytest.raises(CompositeError) as caught:
            classify(PROFILE, facet, {})
        assert caught.value.code == "composite-node-sort"

    @pytest.mark.parametrize(("family", "name"), [("templates", "affects"), ("bridges", "promotes")])
    def test_a_retired_operator_refuses(self, tmp_path, family, name):
        import copy

        import yaml

        document = yaml.safe_load((REPO / "fixtures/contracts/testing.yaml").read_text())
        successor = copy.deepcopy(document)
        successor["lineage"] = {"successor": TESTING.content_identity}
        successor[family][name]["retired"] = True
        retired = compile_profile(
            BASE, [parse_domain_contract(successor, source="<r>", base=BASE, predecessor=TESTING)]
        )
        claim = _claim(f"testing/{name}", "EX:a", "EX:y")
        view = _corpus(tmp_path, _proposition("ab", claim))
        with pytest.raises(CompositeError) as caught:
            build_composite(
                retired, view, shape="dag", nodes=[A, C], members=["proposition:ab"], snapshot=CONSULTED, slug="x"
            )
        assert caught.value.code == "composite-member-retired"

    def test_a_member_whose_stored_claim_fails_typing_is_unrestorable_not_an_escape(self, tmp_path):
        node = _proposition("bad", AB)
        node.facets[stored.PROPOSITION_FACET]["layer"] = "methodological"  # affects admits causal only
        stored.stamp_semantic_identity(node)
        view = _corpus(tmp_path, node)
        with pytest.raises(CompositeError) as caught:
            build_composite(
                PROFILE, view, shape="dag", nodes=[A, C], members=["proposition:bad"], snapshot=CONSULTED, slug="x"
            )
        assert caught.value.code == "composite-member-unrestorable"

    def test_an_isolated_node_a_consulted_vocabulary_excludes_refuses(self, tmp_path):
        view = _corpus(tmp_path, _proposition("ab", AB))
        with pytest.raises(CompositeError) as caught:
            build_composite(
                PROFILE,
                view,
                shape="dag",
                nodes=[A, C, CompositeNode(ENTITY, "EX:isolated")],
                members=["proposition:ab"],
                snapshot=EXCLUDING,
                slug="x",
            )
        assert caught.value.code == "composite-node-not-member"
        assert "EX:isolated" in str(caught.value)

    def test_an_isolated_node_under_an_unconsulted_vocabulary_is_admitted_and_recorded(self, tmp_path):
        view = _corpus(tmp_path, _proposition("ab", AB))
        value, receipt = build_composite(
            PROFILE,
            view,
            shape="dag",
            nodes=[A, C, CompositeNode(ENTITY, "EX:isolated")],
            members=["proposition:ab"],
            snapshot=UNCONSULTED,
            slug="x",
        )
        assert (
            receipt.outcomes["node:1"] == TermOutcome.NOT_CONSULTED
        )  # (entity, EX:isolated) sorts after (entity, EX:a)
        assert receipt.snapshot_identity == UNCONSULTED.identity
        assert len(value.facet.nodes) == 3

    def test_a_snapshot_is_required(self, tmp_path):
        with pytest.raises(TypeError):
            build_composite(PROFILE, _corpus(tmp_path), shape="dag", nodes=[A], members=[], slug="x")  # type: ignore[call-arg]

    def test_the_value_has_no_public_constructor(self):
        with pytest.raises(CompositeError):
            composite.Composite()  # type: ignore[call-arg]


class TestTemplateEdges:
    """A member's edge is its template's `edge` role pair (R8, §6.6)."""

    def test_edge_uses_template_roles_and_excludes_the_scoping_procedure(self, tmp_path):
        # Role names, not positions, carry direction: the claim names `effect` first.
        claim = build_claim(
            PROFILE,
            operator="testing/affects",
            roles={
                "effect": Referent(OUTCOME, "EX:y"),
                "within-model": Referent("testing/procedure-spec", "procedure:" + "a" * 64),
                "cause": Referent(ENTITY, "EX:b"),
            },
            layer="causal",
            polarity="negative",
        )
        view = _corpus(tmp_path, _proposition("by", claim))
        value, _ = build_composite(
            PROFILE, view, shape="dag", nodes=[B, C], members=["proposition:by"], snapshot=CONSULTED, slug="x"
        )
        assert PROFILE.templates["testing/affects"].edge == ("cause", "effect")
        assert [(e.cause, e.effect, e.sign) for e in value.edges] == [(B, C, "negative")]

    def test_bridge_member_forms_template_edge(self, tmp_path):
        # `promotes` is a bridge over `affects`; it declares no edge of its own and inherits its template's.
        bridged = _claim("testing/promotes", "EX:a", "EX:y")
        assert PROFILE.bridges["testing/promotes"].template == "testing/affects"
        view = _corpus(tmp_path, _proposition("bridged", bridged))
        value, _ = build_composite(
            PROFILE, view, shape="dag", nodes=[A, C], members=["proposition:bridged"], snapshot=CONSULTED, slug="x"
        )
        assert [(e.cause, e.effect, e.sign, e.member) for e in value.edges] == [
            (A, C, "positive", claim_identity(bridged))
        ]

    def test_many_edge_role_reports_code(self, tmp_path):
        transforms = build_claim(
            PROFILE,
            operator="testing/transforms",
            roles={
                "inputs": [Member(Referent(ENTITY, "EX:a"))],
                "outputs": [Member(Referent(ENTITY, "EX:b"))],
                "facilitators": [],
            },
            layer="causal",
        )
        view = _corpus(tmp_path, _proposition("t", transforms))
        with pytest.raises(CompositeError) as caught:
            build_composite(
                PROFILE, view, shape="dag", nodes=[A, B], members=["proposition:t"], snapshot=CONSULTED, slug="x"
            )
        assert caught.value.code == "composite-edge-role-many"
        assert "inputs" in str(caught.value) and "outputs" in str(caught.value)


class TestStoredShape:
    def test_composite_node_writes_the_facet_and_one_composes_edge_per_member(self, tmp_path):
        view = _corpus(tmp_path, _proposition("ab", AB), _proposition("neg", NEG))
        value, _ = build_composite(
            PROFILE,
            view,
            shape="dag",
            nodes=[A, B, C],
            members=["proposition:neg", "proposition:ab"],
            snapshot=CONSULTED,
            slug="two",
        )
        node = stored.composite_node(value, title="two")
        assert node.id == "composite:two" and node.kind == "composite"
        facet = stored.composite_value(node)
        assert facet == value.facet
        assert [r.predicate for r in node.relations] == [stored.COMPOSES, stored.COMPOSES]
        assert [r.target for r in node.relations] == list(value.refs)  # facet order, i.e. sorted by member identity
        assert stored.stored_semantic_hash(node) == value.identity == composite.composite_identity(value.facet)

    def test_composite_node_refuses_a_hand_built_value(self):
        with pytest.raises(MalformedRecord):
            stored.composite_node(object(), title="x")  # type: ignore[arg-type]

    @pytest.mark.parametrize(
        "mutate",
        [
            lambda f: f.__setitem__("grammar", "science.composite.v2"),
            lambda f: f.__setitem__("shape", 1),
            lambda f: f.__setitem__("nodes", []),
            lambda f: f.__setitem__("nodes", [{"sort": ENTITY, "term": "EX:a"}, {"sort": ENTITY, "term": "EX:a"}]),
            lambda f: f.__setitem__(
                "nodes", [{"sort": OUTCOME, "term": "EX:y"}, {"sort": ENTITY, "term": "EX:a"}]
            ),  # unsorted
            lambda f: f.__setitem__("members", ["b", "a"]),
            lambda f: f.__setitem__("members", ["a", 7]),
            lambda f: f.__setitem__("extra", 1),
            lambda f: f.pop("members"),
        ],
    )
    def test_composite_value_refuses_a_malformed_facet(self, tmp_path, mutate):
        view = _corpus(tmp_path, _proposition("ab", AB))
        value, _ = build_composite(
            PROFILE, view, shape="dag", nodes=[A, C], members=["proposition:ab"], snapshot=CONSULTED, slug="x"
        )
        node = stored.composite_node(value, title="x")
        mutate(node.facets[stored.COMPOSITE_FACET])
        with pytest.raises(MalformedRecord):
            stored.composite_value(node)
