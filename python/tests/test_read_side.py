"""The read side, portably: the one algorithm, its two adapters, the facade's
node-read path, and the corpus check.

**These cannot claim durable discharge and do not try to.** Every corpus here is
seeded by the raw-write fixture act and read back through a fresh facade, which
exercises the read code and nothing about durability. The arms that require a
record to have been *minted* through the add path into a durable root run under
the acceptance command, on the certified tuple, where they error rather than
skip.
"""

from __future__ import annotations

import inspect
from dataclasses import replace

import pytest
from authority import ACTOR
from dataset_fixtures import dataset_ref, pinned
from fixtures_cut3 import (
    MEASUREMENT_RECORDS,
    TESTING_CLAIM,
    TESTING_PROFILE,
    frozen_fixture_spec,
    typed_applicability,
    typed_estimand,
    typed_target,
)
from fixtures_cut4 import raw_write, reopen
from nodes.core.corpus import Corpus
from nodes.core.node import Node
from nodes.core.relations import Relation
from profiles import BASE, pins_for

from beliefs import stored
from beliefs.corpus import LineageAdjacency, ReadView, RelationAdjacency, corpus_check, derived_from, lineage_snapshot
from beliefs.errors import SemanticHashMissing, SemanticHashStale
from beliefs.lineage import certify
from beliefs.projection import project_claim
from beliefs.register import AssumptionsRegister
from beliefs.spec import SpecInput
from beliefs.traversal import LineageEntry, RelationEntry, closure
from beliefs.world import CorpusManifest, manifest_bytes

CITES = "cites"
PINNED = [{"name": "matrix", "digest": "sha256:" + "1" * 64}]


def discussion(slug: str, *, relations=()) -> Node:
    """A prose node with relations and no governed facet — the plain carrier for
    the relation fixtures, which are about edges and not about payload."""
    node_id = f"discussion:{slug}"
    return Node(id=node_id, kind="discussion", title=slug, relations=list(relations))


def cites(source: str, target: str, *, directed: bool = True, predicate: str = CITES) -> Relation:
    return Relation(source=source, predicate=predicate, target=target, directed=directed)


def seed(root, *nodes: Node, pins=None, science_contract=None):
    for node in nodes:
        raw_write(root, node)
    root.mkdir(parents=True, exist_ok=True)
    pins = pins_for(BASE) if pins is None else pins
    if science_contract is not None:
        pins = replace(pins, science_contract=science_contract)
    (root / "corpus.yaml").write_bytes(manifest_bytes(CorpusManifest(2, "1" * 32, pins)))
    return ReadView(Corpus(root))


def relation_walk(view, start: str, predicate: str = CITES, direction: str = "outbound"):
    return closure(start, RelationAdjacency(view, predicate, direction))


class TestTheOneAlgorithmsSharedBehaviour:
    def test_a_chain_is_walked_transitively(self, tmp_path):
        view = seed(
            tmp_path,
            discussion("a", relations=[cites("discussion:a", "discussion:b")]),
            discussion("b", relations=[cites("discussion:b", "discussion:c")]),
            discussion("c"),
        )
        assert relation_walk(view, "discussion:a").reached == ("discussion:b", "discussion:c")

    def test_a_diamond_reaches_each_node_once(self, tmp_path):
        view = seed(
            tmp_path,
            discussion("a", relations=[cites("discussion:a", "discussion:b"), cites("discussion:a", "discussion:c")]),
            discussion("b", relations=[cites("discussion:b", "discussion:d")]),
            discussion("c", relations=[cites("discussion:c", "discussion:d")]),
            discussion("d"),
        )
        assert relation_walk(view, "discussion:a").reached == ("discussion:b", "discussion:c", "discussion:d")

    def test_a_cycle_terminates_and_does_not_readmit_the_start(self, tmp_path):
        view = seed(
            tmp_path,
            discussion("a", relations=[cites("discussion:a", "discussion:b")]),
            discussion("b", relations=[cites("discussion:b", "discussion:a")]),
        )
        assert relation_walk(view, "discussion:a").reached == ("discussion:b",)

    def test_the_start_is_never_in_the_reached_set(self, tmp_path):
        # Start-excluding: the substrate's inspected set writes the union out
        # because the walk does not, and a walk that quietly included its start
        # would make `{root} ∪ closure` a no-op nobody could see fail.
        view = seed(tmp_path, discussion("a", relations=[cites("discussion:a", "discussion:a")]), discussion("b"))
        assert relation_walk(view, "discussion:a").reached == ()

    def test_an_unresolvable_step_is_skipped_and_reported_with_its_source_and_position(self, tmp_path):
        view = seed(
            tmp_path,
            discussion(
                "a", relations=[cites("discussion:a", "discussion:gone"), cites("discussion:a", "discussion:b")]
            ),
            discussion("b"),
        )
        walk = relation_walk(view, "discussion:a")
        assert walk.reached == ("discussion:b",)  # skipped, not fatal
        assert walk.unresolved == (
            RelationEntry(source="discussion:a", position=0, predicate=CITES, target="discussion:gone"),
        )

    def test_two_dangling_edges_from_different_sources_are_two_entries(self, tmp_path):
        # Without the source and the position, `X ─cites→ M` and `Y ─cites→ M`
        # produce one identical entry and two defects deduplicate into one.
        view = seed(
            tmp_path,
            discussion(
                "a", relations=[cites("discussion:a", "discussion:b"), cites("discussion:a", "discussion:gone")]
            ),
            discussion("b", relations=[cites("discussion:b", "discussion:gone")]),
        )
        walk = relation_walk(view, "discussion:a")
        assert [(entry.source, entry.position) for entry in walk.unresolved if isinstance(entry, RelationEntry)] == [
            ("discussion:a", 1),
            ("discussion:b", 0),
        ]


class TestTheRelationAdapter:
    def test_an_unrelated_predicate_is_not_followed(self, tmp_path):
        view = seed(
            tmp_path,
            discussion("a", relations=[cites("discussion:a", "discussion:b", predicate="mentions")]),
            discussion("b"),
        )
        assert relation_walk(view, "discussion:a").reached == ()

    def test_a_deprecated_ref_resolves_to_the_live_node(self, tmp_path):
        live = discussion("b")
        live.deprecated_ids = ["discussion:old"]
        view = seed(tmp_path, discussion("a", relations=[cites("discussion:a", "discussion:old")]), live)
        assert relation_walk(view, "discussion:a").reached == ("discussion:b",)

    def test_an_undirected_relation_is_reached_from_its_stored_source(self, tmp_path):
        view = seed(
            tmp_path,
            discussion("a", relations=[cites("discussion:a", "discussion:b", directed=False)]),
            discussion("b"),
        )
        assert relation_walk(view, "discussion:a").reached == ("discussion:b",)

    def test_an_undirected_relation_is_not_reached_from_its_stored_target(self, tmp_path):
        # `directed` is read, never reinterpreted: walking an undirected edge
        # backwards invents an edge the author did not write.
        view = seed(
            tmp_path,
            discussion("a", relations=[cites("discussion:a", "discussion:b", directed=False)]),
            discussion("b"),
        )
        assert relation_walk(view, "discussion:b").reached == ()

    def test_nodes_exposes_no_transitive_operation(self):
        # A static reading of that package's surface, depending on nothing this
        # cut builds: the traversal was withdrawn from `nodes` and relocated, so
        # a transitive primitive reappearing there is a boundary violation.
        surface = [name for name in dir(Corpus) if not name.startswith("_")]
        assert [name for name in surface if "transitive" in name or "closure" in name] == []


class TestTheLineageAdapter:
    @staticmethod
    def basis(*routes, tag: str = "single"):
        return {"tag": tag, "routes": [dict(route) for route in routes]}

    @staticmethod
    def route(run: str, ancestor: str, transforms=()):
        return {"run": run, "ancestor": ancestor, "transforms": list(transforms)}

    def test_the_basis_chain_is_walked_as_a_facet(self, tmp_path):
        view = seed(
            tmp_path,
            stored.dataset_node(
                title="c", resources=pinned("c"), basis=self.basis(self.route("run:r", dataset_ref("b")))
            ),
            stored.dataset_node(
                title="b", resources=pinned("b"), basis=self.basis(self.route("run:r", dataset_ref("a")))
            ),
            stored.dataset_node(title="a", resources=pinned("a")),
            stored.run_node("r", title="r", spec="analysis-spec:s"),
        )
        assert closure(dataset_ref("c"), LineageAdjacency(view)).reached == (dataset_ref("a"), dataset_ref("b"))

    def test_a_conflict_basis_yields_every_route(self, tmp_path):
        view = seed(
            tmp_path,
            stored.dataset_node(
                title="c",
                resources=pinned("c"),
                basis=self.basis(
                    self.route("run:r", dataset_ref("a")),
                    self.route("run:s", dataset_ref("b")),
                    tag="conflict",
                ),
            ),
            stored.dataset_node(title="a", resources=pinned("a")),
            stored.dataset_node(title="b", resources=pinned("b")),
            stored.run_node("r", title="r", spec="analysis-spec:s"),
            stored.run_node("s", title="s", spec="analysis-spec:s"),
        )
        assert closure(dataset_ref("c"), LineageAdjacency(view)).reached == (dataset_ref("a"), dataset_ref("b"))

    def test_an_unresolvable_ancestor_is_reported_at_its_route_position(self, tmp_path):
        view = seed(
            tmp_path,
            stored.dataset_node(
                title="c", resources=pinned("c"), basis=self.basis(self.route("run:r", "dataset:gone"))
            ),
            stored.run_node("r", title="r", spec="analysis-spec:s"),
        )
        assert closure(dataset_ref("c"), LineageAdjacency(view)).unresolved == (
            LineageEntry(dataset=dataset_ref("c"), route=0, position="ancestor", target="dataset:gone"),
        )

    def test_an_unresolvable_producing_run_is_told_apart_from_an_unresolvable_ancestor(self, tmp_path):
        # The distinction the relation adapter cannot express, and the one
        # the substrate decides on.
        view = seed(
            tmp_path,
            stored.dataset_node(
                title="c", resources=pinned("c"), basis=self.basis(self.route("run:gone", dataset_ref("a")))
            ),
            stored.dataset_node(title="a", resources=pinned("a")),
        )
        walk = closure(dataset_ref("c"), LineageAdjacency(view))
        assert walk.reached == (dataset_ref("a"),)
        assert [entry.position for entry in walk.unresolved] == ["run"]

    def test_a_resolvable_producing_run_is_checked_and_not_walked_into(self, tmp_path):
        view = seed(
            tmp_path,
            stored.dataset_node(
                title="c", resources=pinned("c"), basis=self.basis(self.route("run:r", dataset_ref("a")))
            ),
            stored.dataset_node(title="a", resources=pinned("a")),
            stored.run_node("r", title="r", spec="analysis-spec:s"),
        )
        assert closure(dataset_ref("c"), LineageAdjacency(view)).reached == (dataset_ref("a"),)

    def test_the_lineage_adapter_accepts_no_predicate_and_no_direction(self):
        parameters = set(inspect.signature(LineageAdjacency.__init__).parameters)
        assert parameters == {"self", "view"}
        assert {"predicate", "direction"} & parameters == set()

    def test_one_algorithm_serves_both_adapters(self, tmp_path):
        # Cycle-safety and start-exclusion are certified once because one
        # function performs both closures: the adapters supply steps, and
        # nothing in either of them decides when to stop.
        view = seed(
            tmp_path,
            discussion("a", relations=[cites("discussion:a", "discussion:a")]),
            stored.dataset_node(
                title="c", resources=pinned("c"), basis=self.basis(self.route("run:r", dataset_ref("c")))
            ),
            stored.run_node("r", title="r", spec="analysis-spec:s"),
        )
        assert closure("discussion:a", RelationAdjacency(view, CITES, "outbound")).reached == ()
        assert closure(dataset_ref("c"), LineageAdjacency(view)).reached == ()


def observed_dataset(seed="raw"):
    return stored.dataset_node(
        title=seed,
        resources=pinned(seed),
        empirical_observation={"locator": "instrument:fixture", "attested_by": ACTOR},
    )


def admissible_corpus(tmp_path, extra: tuple[Node, ...] = (), **run_kwargs):
    dataset = observed_dataset()
    roles = {"observes": [dataset.id], **run_kwargs}
    inputs = tuple(
        SpecInput(role, ref, "observation" if role == "observes" else "literature-extraction")
        for role in stored.INPUT_ROLES
        for ref in sorted(set(roles.get(role, ())))
    )
    spec = frozen_fixture_spec("proposition:p1", inputs)
    run = stored.run_node("r1", title="r1", spec=spec.identity, **roles)
    assessment = stored.assessment_node(
        "a1",
        title="a1",
        spec=spec.identity,
        run=run.id,
        proposition="proposition:p1",
        outcome="supported",
        interpretation_rule=spec.interpretation_rule,
        target=spec.assessed_target,
    )
    proposition = stored.proposition_node("p1", title="p1", claim=project_claim(TESTING_CLAIM))
    register = stored.assumptions_register_node(
        AssumptionsRegister("testing:" + TESTING_PROFILE.activated_contracts["testing"], None, {})
    )
    return seed(
        tmp_path,
        dataset,
        run,
        assessment,
        proposition,
        stored.analysis_spec_node(spec),
        register,
        *(MEASUREMENT_RECORDS.read(d.id) for d in spec.assessed_target.dependencies),
        *extra,
        pins=pins_for(TESTING_PROFILE),
    )


class TestTheFacadesNodeReadPath:
    def test_a_stale_semantic_hash_is_refused_on_get(self, tmp_path):
        node = observed_dataset()
        node.facets[stored.DATASET_FACET]["resources"] = []  # fields moved, stamp did not
        view = seed(tmp_path, node)
        with pytest.raises(SemanticHashStale):
            view.get(node.id)

    def test_a_stale_semantic_hash_is_refused_when_a_traversal_resolves_the_node(self, tmp_path):
        node = observed_dataset()
        node.facets[stored.DATASET_FACET]["resources"] = []
        view = seed(tmp_path, node, discussion("a", relations=[cites("discussion:a", node.id)]))
        with pytest.raises(SemanticHashStale):
            relation_walk(view, "discussion:a")

    def test_a_self_consistent_raw_write_is_not_refused(self, tmp_path):
        # The recorded-history bound, pinned: the hash agrees because the writer
        # computed it, and the store compares a state against itself.
        forged = observed_dataset()
        forged.facets[stored.DATASET_FACET]["resources"] = [{"name": "other", "digest": "sha256:" + "cd" * 32}]
        stored.stamp_semantic_identity(forged)
        view = seed(tmp_path, forged)
        assert view.get(forged.id).facets[stored.DATASET_FACET]["resources"][0]["name"] == "other"

    def test_an_unstamped_governed_record_is_refused_on_get(self, tmp_path):
        # Post-freeze strengthening (2026-08-18 review): a forger who omits the
        # stamp on a governed kind is statically detectable, and the
        # recorded-history bound covers only fields and stamp moved *together*.
        node = observed_dataset()
        del node.facets[stored.SEMANTIC_IDENTITY_FACET]
        view = seed(tmp_path, node)
        with pytest.raises(SemanticHashMissing):
            view.get(node.id)

    def test_an_unstamped_prose_node_is_not_refused(self, tmp_path):
        # Prose kinds carry no semantic domain; requiring a stamp there would
        # refuse every hand-authored discussion in the corpus.
        view = seed(tmp_path, discussion("a"))
        assert view.get("discussion:a").kind == "discussion"

    def test_iteration_does_not_refuse_so_the_check_can_report(self, tmp_path):
        node = observed_dataset()
        node.facets[stored.DATASET_FACET]["resources"] = []
        view = seed(tmp_path, node)
        assert [stored_node.id for stored_node in view.iter_stored()] == [node.id]


class TestTheCorpusCheck:
    def test_the_check_takes_the_profile_and_reports_facet_findings(self, tmp_path):
        bad = stored.dataset_node(title="b", resources=PINNED, empirical_observation={"boundary": "x"})
        assert [(f.code, f.ref) for f in corpus_check(seed(tmp_path, bad), BASE)] == [
            ("facet-payload-malformed", bad.id)
        ]

    def test_a_raw_written_bearer_conflict_is_reported_once(self, tmp_path):
        d = observed_dataset()
        r = stored.run_node("r", title="r", spec="analysis-spec:s", produces=[d.id])
        findings = [(f.code, f.ref) for f in corpus_check(seed(tmp_path, d, r), BASE)]
        assert findings.count(("facet-bearer-produced", d.id)) == 1

    def test_an_unknown_kind_and_an_undeclared_key_are_reported(self, tmp_path):
        from nodes.core.node import Node

        stray = Node(id="divergence:x", kind="divergence", title="x", facets={})
        keyed = stored.proposition_node("p", title="p", claim={"operator": "affects"})
        keyed.facets["biology/gene-axis"] = {}
        codes = {
            (f.code, f.ref) for f in corpus_check(seed(tmp_path, stray, stored.stamp_semantic_identity(keyed)), BASE)
        }
        assert ("kind-unknown", "divergence:x") in codes and ("facet-unexpected", keyed.id) in codes

    def test_a_stale_neighbour_is_a_finding_not_a_raise(self, tmp_path):
        d = observed_dataset()
        r = stored.run_node("r", title="r", spec="analysis-spec:s", produces=[d.id])
        r.facets["run"]["spec"] = "analysis-spec:tampered"  # stamp now disagrees
        findings = corpus_check(seed(tmp_path, d, r), BASE)
        codes = {(f.code, f.ref) for f in findings}
        assert ("semantic-hash-stale", r.id) in codes and ("facet-bearer-produced", d.id) in codes

    def test_a_domain_only_mismatch_withholds_namespaced_judgments_and_keeps_base_ones(self, tmp_path):
        from profiles import WITH_BIOLOGY

        bad = stored.dataset_node(title="b", resources=PINNED, empirical_observation={"boundary": "x"})
        bad.facets["biology/gene-axis"] = {"axis": "rows"}
        findings = corpus_check(seed(tmp_path, stored.stamp_semantic_identity(bad), pins=pins_for(WITH_BIOLOGY)), BASE)
        codes = [f.code for f in findings]
        assert (
            codes.count("profile-mismatch") == 1
            and "facet-payload-malformed" in codes
            and "facet-unexpected" not in codes
        )

    def test_a_coordination_pin_disagreement_withholds_only_what_needs_the_contract(self, tmp_path):
        from coordination_fixtures import coordination_profile  # the profile compiled with the coordination contract
        from nodes.core.node import Node

        pins = pins_for(coordination_profile(None))
        assert "coordination" in pins.domains
        malformed_task = Node(id="task:t", kind="task", title="t", facets={"coordination": {"nonsense": True}})
        facetless_task = Node(id="task:u", kind="task", title="u", facets={})
        findings = corpus_check(seed(tmp_path, malformed_task, facetless_task, pins=pins), BASE)
        assert [f.code for f in findings] == ["profile-mismatch"]  # both withheld by kind, facet or no facet
        raw = stored.dataset_node(title="b", resources=PINNED, empirical_observation={"boundary": "x"})
        raw.facets["coordination"] = {"nonsense": True}
        del raw.facets[stored.SEMANTIC_IDENTITY_FACET]
        findings = corpus_check(seed(tmp_path / "second", raw, pins=pins), BASE)
        codes = {f.code for f in findings}
        assert codes == {"profile-mismatch", "semantic-hash-missing", "facet-unexpected", "facet-payload-malformed"}

    def test_a_base_mismatch_withholds_everything_but_the_mismatch(self, tmp_path):
        node = observed_dataset()
        del node.facets[stored.SEMANTIC_IDENTITY_FACET]
        assert [f.code for f in corpus_check(seed(tmp_path, node, science_contract="science:" + "f" * 64), BASE)] == [
            "profile-mismatch"
        ]

    def test_a_malformed_manifest_is_two_findings_and_no_judgment(self, tmp_path):
        node = observed_dataset()
        del node.facets[stored.SEMANTIC_IDENTITY_FACET]
        view = seed(tmp_path, node)
        (tmp_path / "corpus.yaml").write_text("manifest_version: 3\n")
        assert sorted(f.code for f in corpus_check(view, BASE)) == ["manifest-malformed", "profile-mismatch"]

    def test_eligibility_keeps_the_existential_rule(self, tmp_path):
        good = observed_dataset()
        bad = stored.dataset_node(title="b", resources=PINNED, empirical_observation={"boundary": "x"})
        view = admissible_corpus(tmp_path, extra=(bad,), observes=(good.id, bad.id))
        codes = [f.code for f in corpus_check(view, TESTING_PROFILE)]
        assert "eligibility-unmet" not in codes and codes == ["facet-payload-malformed"]

    def test_a_valid_record_is_reported_by_nothing(self, tmp_path):
        assert corpus_check(admissible_corpus(tmp_path), TESTING_PROFILE) == ()

    def test_an_assesses_edge_whose_run_has_no_observes_input_is_reported_eligibility_unmet(self, tmp_path):
        view = admissible_corpus(tmp_path, observes=[])
        findings = corpus_check(view, TESTING_PROFILE)
        assert [(f.severity, f.code, f.ref, f.detail) for f in findings] == [
            ("error", "eligibility-unmet", "assessment:a1", "proposition:p1")
        ]

    def test_reads_inputs_confer_no_eligibility_in_any_quantity(self, tmp_path):
        view = admissible_corpus(tmp_path, observes=[], reads=[dataset_ref("raw"), dataset_ref("raw")])
        assert [f.code for f in corpus_check(view, TESTING_PROFILE)] == ["eligibility-unmet"]

    def test_an_observes_input_without_the_empirical_observation_facet_is_reported(self, tmp_path):
        plain = stored.dataset_node(title="plain", resources=[{"name": "x", "digest": "sha256:" + "ef" * 32}])
        view = seed(
            tmp_path,
            plain,
            stored.run_node("r1", title="r1", spec="analysis-spec:s1", observes=[plain.id]),
            stored.assessment_node(
                "a1",
                title="a1",
                spec="analysis-spec:s1",
                run="run:r1",
                proposition="proposition:p1",
                outcome="supported",
                interpretation_rule="rule:threshold",
                target=typed_target(estimand=typed_estimand(), applicability=typed_applicability()),
            ),
            stored.proposition_node("p1", title="p1", claim={"operator": "affects"}),
        )
        findings = corpus_check(view, BASE)
        assert [f.code for f in findings] == ["eligibility-unmet"]
        assert "no-empirical-observation-facet" in findings[0].message

    def test_an_observes_input_with_an_invalid_facet_is_reported_distinctly(self, tmp_path):
        plain = stored.dataset_node(
            title="plain",
            resources=[{"name": "x", "digest": "sha256:" + "ef" * 32}],
            empirical_observation={"boundary": "x"},
        )
        view = seed(
            tmp_path,
            plain,
            stored.run_node("r1", title="r1", spec="analysis-spec:s1", observes=[plain.id]),
            stored.assessment_node(
                "a1",
                title="a1",
                spec="analysis-spec:s1",
                run="run:r1",
                proposition="proposition:p1",
                outcome="supported",
                interpretation_rule="rule:threshold",
                target=typed_target(estimand=typed_estimand(), applicability=typed_applicability()),
            ),
            stored.proposition_node("p1", title="p1", claim={"operator": "affects"}),
        )
        findings = corpus_check(view, BASE)
        assert [f.code for f in findings] == ["eligibility-unmet", "facet-payload-malformed"]
        assert "facet-payload-malformed" in findings[0].message

    def test_an_unstamped_governed_record_is_reported_semantic_hash_missing(self, tmp_path):
        node = observed_dataset()
        del node.facets[stored.SEMANTIC_IDENTITY_FACET]
        view = seed(tmp_path, node)
        assert [(f.severity, f.code, f.ref, f.detail) for f in corpus_check(view, BASE)] == [
            ("error", "semantic-hash-missing", node.id, "unstamped")
        ]

    def test_an_unstamped_prose_node_is_reported_by_nothing(self, tmp_path):
        assert corpus_check(seed(tmp_path, discussion("a")), BASE) == ()

    def test_a_stale_node_is_reported_rather_than_raised(self, tmp_path):
        node = observed_dataset()
        node.facets[stored.DATASET_FACET]["resources"] = []
        view = seed(tmp_path, node)
        assert [(f.code, f.ref, f.detail) for f in corpus_check(view, BASE)] == [
            ("semantic-hash-stale", node.id, "mismatch")
        ]

    def test_a_raw_written_malformed_display_facet_is_reported(self, tmp_path):
        node = stored.proposition_node("p1", title="p1", claim={"operator": "affects"})
        node.facets[stored.DISPLAY_FACET] = {"display_statement": "shown", "extra": "not allowed"}
        raw_write(tmp_path, node)

        findings = corpus_check(reopen(tmp_path), BASE)

        assert [(finding.severity, finding.code) for finding in findings] == [("error", "display-malformed")]

    def test_a_raw_written_supersession_to_a_missing_target_is_reported(self, tmp_path):
        node = stored.proposition_node("new", title="new", claim={"operator": "affects"})
        node.relations.append(Relation(source=node.id, predicate=stored.SUPERSEDES, target="proposition:missing"))
        raw_write(tmp_path, node)

        findings = corpus_check(reopen(tmp_path), BASE)

        assert [(finding.severity, finding.code) for finding in findings] == [("error", "supersession-target-missing")]

    def test_findings_are_ordered_by_ref_then_code_then_detail(self, tmp_path):
        stale = observed_dataset()
        stale.facets[stored.DATASET_FACET]["resources"] = []
        admissible_corpus(tmp_path, observes=[])
        raw_write(tmp_path, stale)
        findings = corpus_check(reopen(tmp_path), TESTING_PROFILE)
        assert [f.sort_key for f in findings] == sorted(f.sort_key for f in findings)
        assert {f.ref for f in findings} == {"assessment:a1", dataset_ref("raw")}


def test_a_dataset_the_corpus_does_not_hold_is_eligibility_unresolved(tmp_path):
    view = admissible_corpus(tmp_path, observes=[dataset_ref("elsewhere")])
    findings = corpus_check(view, TESTING_PROFILE)
    assert [(f.severity, f.code, f.ref, f.detail) for f in findings] == [
        ("warning", "eligibility-unresolved", "assessment:a1", dataset_ref("elsewhere"))
    ]


def test_an_unheld_run_is_eligibility_unresolved(tmp_path):
    """Review Focus 4."""
    view = admissible_corpus(tmp_path)
    node = view.get("assessment:a1").model_copy(deep=True)
    node.facets[stored.ASSESSMENT_FACET]["run"] = "run:elsewhere"
    raw_write(view._corpus.store.root, stored.stamp_semantic_identity(node))
    findings = corpus_check(reopen(view._corpus.store.root), TESTING_PROFILE)
    assert ("warning", "eligibility-unresolved", "assessment:a1", "run:elsewhere") in [
        (f.severity, f.code, f.ref, f.detail) for f in findings
    ]


def test_one_held_invalid_and_one_unheld_dataset_is_unresolved(tmp_path):
    plain = stored.dataset_node(title="plain", resources=[{"name": "x", "digest": "sha256:" + "ef" * 32}])
    view = admissible_corpus(tmp_path, observes=[plain.id, dataset_ref("elsewhere")], extra=(plain,))
    assert [(f.severity, f.code) for f in corpus_check(view, TESTING_PROFILE)] == [
        ("warning", "eligibility-unresolved")
    ]


class TestTheSnapshotWalk:
    @staticmethod
    def basis(*routes, tag: str = "single"):
        return {"tag": tag, "routes": [dict(route) for route in routes]}

    def test_the_inspected_set_is_the_root_plus_its_closure(self, tmp_path):
        view = seed(
            tmp_path,
            stored.dataset_node(
                title="b",
                resources=pinned("b"),
                basis=self.basis({"run": "run:r", "ancestor": dataset_ref("a"), "transforms": [dataset_ref("a")]}),
            ),
            stored.dataset_node(title="a", resources=pinned("a")),
            stored.run_node(
                "r", title="r", spec="analysis-spec:s", transforms=[dataset_ref("a")], produces=[dataset_ref("b")]
            ),
        )
        snapshot = lineage_snapshot(view, [dataset_ref("b")])
        assert set(snapshot.producers) == {dataset_ref("a"), dataset_ref("b")}
        assert certify(snapshot, (dataset_ref("b"),), (dataset_ref("b"),)).state == "shared-source"

    def test_a_conflict_tag_short_circuits_to_lineage_divergent(self, tmp_path):
        view = seed(
            tmp_path,
            stored.dataset_node(
                title="b",
                resources=pinned("b"),
                basis=self.basis(
                    {"run": "run:r", "ancestor": dataset_ref("a"), "transforms": []},
                    {"run": "run:s", "ancestor": dataset_ref("a2"), "transforms": []},
                    tag="conflict",
                ),
            ),
            stored.dataset_node(title="a", resources=pinned("a")),
            stored.dataset_node(title="a2", resources=pinned("a2")),
            stored.run_node("r", title="r", spec="analysis-spec:s"),
            stored.run_node("s", title="s", spec="analysis-spec:s"),
        )
        certification = certify(
            lineage_snapshot(view, [dataset_ref("b")]), (dataset_ref("b"),), (dataset_ref("other"),)
        )
        assert certification.state == "not-certified"
        assert certification.findings == ("lineage-divergent",)

    def test_snapshot_orders_decoded_routes_by_the_lineage_value(self, tmp_path):
        view = seed(
            tmp_path,
            stored.dataset_node(
                title="b",
                resources=pinned("b"),
                basis=self.basis(
                    {"run": "run:z", "ancestor": dataset_ref("a"), "transforms": []},
                    {"run": "run:a", "ancestor": dataset_ref("z"), "transforms": []},
                    tag="conflict",
                ),
            ),
            stored.dataset_node(title="a", resources=pinned("a")),
            stored.dataset_node(title="z", resources=pinned("z")),
            stored.run_node("a", title="a", spec="analysis-spec:s"),
            stored.run_node("z", title="z", spec="analysis-spec:s"),
        )

        snapshot = lineage_snapshot(view, [dataset_ref("b")])

        assert [route.stored_run for route in snapshot.bases[dataset_ref("b")].routes] == [
            "run:a",
            "run:z",
        ]

    def test_an_unresolvable_basis_entry_yields_lineage_incomplete_and_no_certificate(self, tmp_path):
        view = seed(
            tmp_path,
            stored.dataset_node(
                title="b",
                resources=pinned("b"),
                basis=self.basis({"run": "run:r", "ancestor": "dataset:gone", "transforms": []}),
            ),
            stored.run_node("r", title="r", spec="analysis-spec:s"),
        )
        certification = certify(lineage_snapshot(view, [dataset_ref("b")]), (dataset_ref("b"),), (dataset_ref("b"),))
        assert certification.state == "not-certified"
        assert certification.findings == ("lineage-incomplete",)

    def test_an_unresolvable_entry_with_an_empty_closure_still_yields_incomplete(self, tmp_path):
        view = seed(
            tmp_path,
            stored.dataset_node(
                title="b",
                resources=pinned("b"),
                basis=self.basis({"run": "run:gone", "ancestor": "dataset:gone", "transforms": []}),
            ),
        )
        snapshot = lineage_snapshot(view, [dataset_ref("b")])
        assert certify(snapshot, (dataset_ref("b"),), (dataset_ref("b"),)).findings == ("lineage-incomplete",)


class TestTheDerivedFromView:
    def test_derived_from_resolves_as_a_view_over_produces_then_transforms(self, tmp_path):
        view = seed(
            tmp_path,
            stored.dataset_node(title="out", resources=pinned("out")),
            stored.dataset_node(title="in", resources=pinned("in")),
            stored.run_node(
                "r", title="r", spec="analysis-spec:s", transforms=[dataset_ref("in")], produces=[dataset_ref("out")]
            ),
        )
        assert derived_from(view, dataset_ref("out")).reached == (dataset_ref("in"),)

    def test_no_derived_from_edge_is_stored_anywhere(self, tmp_path):
        view = seed(
            tmp_path,
            stored.dataset_node(title="out", resources=pinned("out")),
            stored.dataset_node(title="in", resources=pinned("in")),
            stored.run_node(
                "r", title="r", spec="analysis-spec:s", transforms=[dataset_ref("in")], produces=[dataset_ref("out")]
            ),
        )
        predicates = {relation.predicate for node in view.iter_stored() for relation in node.relations}
        assert "derived_from" not in predicates

    def test_independence_follows_the_stamped_basis_not_the_composition(self, tmp_path):
        # Basis and composition made to disagree by the fixture write: the run
        # transforms `in`, and the stamped basis names `other`. Independence
        # walks the basis, so the certification follows `other`.
        view = seed(
            tmp_path,
            stored.dataset_node(
                title="out",
                resources=pinned("out"),
                basis={
                    "tag": "single",
                    "routes": [{"run": "run:r", "ancestor": dataset_ref("other"), "transforms": []}],
                },
            ),
            stored.dataset_node(title="in", resources=pinned("in")),
            stored.dataset_node(title="other", resources=pinned("other")),
            stored.run_node(
                "r", title="r", spec="analysis-spec:s", transforms=[dataset_ref("in")], produces=[dataset_ref("out")]
            ),
        )
        assert derived_from(view, dataset_ref("out")).reached == (dataset_ref("in"),)
        snapshot = lineage_snapshot(view, [dataset_ref("out")])
        assert snapshot.bases[dataset_ref("out")].routes[0].resolved_ancestor == dataset_ref("other")


@pytest.mark.parametrize("manifest", ["absent", "agree", "extra", "missing", "changed", "base", "malformed", "symlink"])
def test_profile_mismatch_compares_manifest_pins_at_the_root(tmp_path, manifest):
    from profiles import WITH_BIOLOGY, WITH_BIOLOGY_OTHER

    from beliefs.corpus import profile_mismatch

    profile = BASE
    pins = pins_for(BASE)
    if manifest in {"extra", "changed"}:
        pins = pins_for(WITH_BIOLOGY)
    if manifest == "missing":
        profile = WITH_BIOLOGY
    if manifest == "changed":
        profile = WITH_BIOLOGY_OTHER
    seed(tmp_path, pins=pins)
    path = tmp_path / "corpus.yaml"
    if manifest == "absent":
        path.unlink()
    elif manifest == "base":
        path.write_text(path.read_text().replace(pins.science_contract, "science:" + "f" * 64))
    elif manifest == "malformed":
        path.write_text("manifest_version: 3\n")
    elif manifest == "symlink":
        path.unlink()
        path.symlink_to("missing.yaml")
    scope, detail, disagreeing = profile_mismatch(tmp_path, profile)
    expected = (
        "domains"
        if manifest in {"extra", "missing", "changed"}
        else "base"
        if manifest == "base"
        else "malformed"
        if manifest in {"malformed", "symlink"}
        else "none"
    )
    assert scope == expected
    assert bool(detail) == (scope != "none")
    assert disagreeing == (frozenset({"biology"}) if scope == "domains" else frozenset())


@pytest.mark.parametrize("agree", [True, False])
def test_namespaced_payload_judgments_require_agreeing_domain_pins(tmp_path, agree):
    from profiles import WITH_BIOLOGY

    node = observed_dataset()
    node.facets["biology/gene-axis"] = {}
    view = seed(tmp_path, stored.stamp_semantic_identity(node), pins=pins_for(WITH_BIOLOGY if agree else BASE))
    findings = corpus_check(view, WITH_BIOLOGY)
    # Under agreeing pins the seeded corpus also owes `biology` an assumptions
    # register (design section 9.2); under a disagreeing one nothing is judged.
    expected = ["register-missing", "facet-payload-malformed"] if agree else ["profile-mismatch"]
    assert [f.code for f in findings] == expected


def test_missing_base_facet_is_reported_even_without_a_stamp(tmp_path):
    node = Node(id="dataset:missing", kind="dataset", title="missing", facets={})
    findings = corpus_check(seed(tmp_path, node), BASE)
    assert {(f.code, f.detail) for f in findings} == {
        ("facet-missing", "dataset"),
        ("semantic-hash-missing", "unstamped"),
    }


@pytest.mark.parametrize("retrieval", ["absent", "wrong", "stale-acquisition"])
def test_retrieval_checks_use_unvalidated_neighbours(tmp_path, retrieval):
    node = observed_dataset()
    node.facets[stored.EMPIRICAL_OBSERVATION_FACET]["retrieval"] = "act-report:retrieval"
    neighbour = Node(
        id="act-report:retrieval",
        kind="act-report",
        title="retrieval",
        facets={"act-report": {"operation": "acquisition" if retrieval == "stale-acquisition" else "delete"}},
    )
    view = seed(tmp_path, stored.stamp_semantic_identity(node), *(() if retrieval == "absent" else (neighbour,)))
    findings = corpus_check(view, BASE)
    own_codes = [f.code for f in findings if f.ref == node.id]
    assert own_codes == ([] if retrieval == "stale-acquisition" else ["facet-retrieval-unresolved"])
    if retrieval != "absent":
        assert any(f.ref == neighbour.id and f.code == "semantic-hash-missing" for f in findings)


def test_produces_reports_a_malformed_bearer_by_alias_once(tmp_path):
    node = stored.dataset_node(title="b", resources=PINNED, empirical_observation={"boundary": "x"})
    node.deprecated_ids = ["dataset:old"]
    producer = stored.run_node(
        "producer",
        title="producer",
        spec="analysis-spec:s",
        produces=[node.id, "dataset:old"],
    )
    findings = corpus_check(seed(tmp_path, node, producer), BASE)
    assert [(f.code, f.ref) for f in findings] == [
        ("facet-bearer-produced", node.id),
        ("facet-payload-malformed", node.id),
    ]


def test_biology_mismatch_does_not_withhold_coordination_checks(tmp_path):
    from coordination_fixtures import coordination_profile

    profile = coordination_profile(None)
    pins = replace(pins_for(profile), domains={**pins_for(profile).domains, "biology": "biology:" + "f" * 64})
    node = Node(id="task:t", kind="task", title="t", facets={"coordination": {"nonsense": True}})
    assert [f.code for f in corpus_check(seed(tmp_path, node, pins=pins), profile)] == [
        "profile-mismatch",
        "coordination-facet-malformed",
    ]


@pytest.mark.parametrize("agree", [True, False])
def test_coordination_cycle_judgment_requires_its_pin(tmp_path, agree):
    from coordination_fixtures import coordination_profile, raw_coordination_node

    profile = coordination_profile(None)
    first = raw_coordination_node("project", "a" * 32, "b" * 32)
    second = raw_coordination_node("project", "a" * 32, "c" * 32)
    first.relations = [Relation(source=first.id, predicate=stored.SUPERSEDES, target=second.id)]
    second.relations = [Relation(source=second.id, predicate=stored.SUPERSEDES, target=first.id)]
    view = seed(tmp_path, first, second, pins=pins_for(profile))
    findings = corpus_check(view, profile if agree else BASE)
    assert [f.code for f in findings] == (["coordination-supersession-cycle"] if agree else ["profile-mismatch"])


def test_malformed_coordination_cannot_hide_an_unknown_kind(tmp_path):
    node = Node(id="task:t", kind="task", title="t", facets={"coordination": {"nonsense": True}})
    findings = corpus_check(seed(tmp_path, node), BASE)
    assert {(f.code, f.ref) for f in findings} == {("coordination-facet-malformed", node.id), ("kind-unknown", node.id)}


@pytest.mark.parametrize("stray_coordination", [False, True])
def test_coordination_mismatch_preserves_base_supersession_findings(tmp_path, stray_coordination):
    from coordination_fixtures import coordination_profile

    node = stored.proposition_node("p1", title="p1", claim={"operator": "affects"})
    node.relations.append(Relation(source=node.id, predicate=stored.SUPERSEDES, target="proposition:missing"))
    if stray_coordination:
        node.facets[stored.COORDINATION_FACET] = {"nonsense": True}
    pins = pins_for(coordination_profile(None))
    assert "coordination" in pins.domains
    findings = corpus_check(seed(tmp_path, stored.stamp_semantic_identity(node), pins=pins), BASE)
    expected = {
        ("profile-mismatch", "corpus.yaml", "domains"),
        ("supersession-target-missing", node.id, "proposition:missing"),
    }
    if stray_coordination:
        expected.add(("facet-unexpected", node.id, stored.COORDINATION_FACET))
    assert {(f.code, f.ref, f.detail) for f in findings} == expected


def test_corpus_check_accepts_derived_dataset_and_warns_unresolved_when_ancestor_is_unheld(tmp_path):
    """Empirical standing inherited through lineage, read corpus-locally (beliefs-8ecbb5)."""
    import lineage_fixtures as lineage

    d0 = lineage.acquired("d0")
    d1 = lineage.derived("d1", lineage.route("run:p1", d0.id))
    p1 = lineage.production("p1", d0.id, d1.id)

    def checked(root, observed, *nodes):
        return [
            (f.severity, f.code, f.ref, f.detail)
            for f in corpus_check(admissible_corpus(root, observes=(observed,), extra=nodes), TESTING_PROFILE)
        ]

    assert checked(tmp_path / "complete", d1.id, d0, d1, p1) == []
    assert checked(tmp_path / "no-ancestor", d1.id, d1, p1) == [
        ("warning", "eligibility-unresolved", "assessment:a1", d0.id)
    ]
    assert checked(tmp_path / "no-producer", d1.id, d0, d1) == [
        ("warning", "eligibility-unresolved", "assessment:a1", "run:p1")
    ]

    both = stored.dataset_node(
        title="both",
        resources=pinned("both"),
        empirical_observation=lineage.OBSERVATION,
        basis={"tag": "single", "routes": [lineage.route("run:pb", d0.id)]},
    )
    d2 = lineage.derived("d2", lineage.route("run:p2", both.id))
    walked = checked(
        tmp_path / "intermediate",
        d2.id,
        d0,
        both,
        d2,
        lineage.production("pb", d0.id, both.id),
        lineage.production("p2", both.id, d2.id),
    )
    assert [(severity, code, ref) for severity, code, ref, _detail in walked] == [
        ("error", "facet-bearer-produced", both.id)
    ]

    unobserved = lineage.plain("d0")
    findings = checked(tmp_path / "unobserved", d1.id, unobserved, d1, p1)
    assert [(severity, code, ref) for severity, code, ref, _detail in findings] == [
        ("error", "eligibility-unmet", "assessment:a1")
    ]


def test_corpus_check_reports_retraction_unreadable_on_route_identitied_basis_only(tmp_path):
    """`retraction-unreadable` exercised through `corpus_check` (`_CheckView`)
    on a route-identitied derived dataset, with an identity-free contrast."""
    import lineage_fixtures as lineage

    d0 = lineage.acquired("d0")
    stale = lineage.node_retraction(lineage.assessment_over("other", "run:other"), "s1")
    stale.facets[stored.RETRACTION_FACET]["rationale"] = "changed after stamping"

    identitied = lineage.derived("d1", lineage.route("run:p1", d0.id, identity="route:1"))
    p1 = lineage.production("p1", d0.id, identitied.id)
    findings = corpus_check(
        admissible_corpus(tmp_path / "identitied", observes=(identitied.id,), extra=(d0, identitied, p1, stale)),
        TESTING_PROFILE,
    )
    elig = [f for f in findings if f.code.startswith("eligibility")]
    assert [(f.severity, f.code, f.ref) for f in elig] == [("error", "eligibility-unmet", "assessment:a1")]
    assert "retraction-unreadable" in elig[0].message

    boundary = lineage.derived("d1", lineage.route("run:p1", d0.id))
    p1_plain = lineage.production("p1", d0.id, boundary.id)
    plain_findings = corpus_check(
        admissible_corpus(tmp_path / "identity-free", observes=(boundary.id,), extra=(d0, boundary, p1_plain, stale)),
        TESTING_PROFILE,
    )
    assert [f for f in plain_findings if f.code.startswith("eligibility")] == []
