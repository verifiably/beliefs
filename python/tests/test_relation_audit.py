"""Audit tests for relation signature findings and assessment edge mirror mismatches."""

from __future__ import annotations

from coordination_fixtures import coordination_profile, raw_coordination_node
from dataset_fixtures import pinned
from fixtures.world_build import ALPHA, BETA
from fixtures.world_receipts import corpora, hold_shipped, publish, world_over
from fixtures_cut3 import TESTING_PROFILE, carry_registers, freeze_context, typed_target
from fixtures_cut4 import raw_write
from nodes.core.node import Node
from nodes.core.relations import Relation
from profiles import BASE, WITH_BIOLOGY, pins_for
from test_stored import _testing_writer
from test_world_view import make_absent

from beliefs import corpus, stored
from beliefs.audit import NO_EVIDENCE, audit_corpus, audit_world
from beliefs.corpus import CorpusWriter, ReadView
from beliefs.profile import shipped_base_contract
from beliefs.projection import project_claim
from beliefs.relation_signature import ASSESSMENT_EDGE_MISMATCH
from beliefs.spec import freeze


def _seed_raw(tmp_path, *nodes: Node, profile=BASE) -> ReadView:
    from authority import FULL
    from nodes.core.write_plan import DefaultExecutor

    writer = CorpusWriter(tmp_path, DefaultExecutor, authority=FULL, profile=profile)
    writer.adopt_manifest(profile=pins_for(profile))
    for node in nodes:
        raw_write(tmp_path, node)
    return ReadView.opened_at(tmp_path)


def _stamped_current_assessment(tmp_path) -> tuple[CorpusWriter, Node]:
    from fixtures_cut3 import TESTING_CLAIM, spec_draft, spec_rules

    writer = carry_registers(_testing_writer(tmp_path))
    prop = writer.add(stored.proposition_node("p1", title="p1", claim=project_claim(TESTING_CLAIM)))
    spec = freeze(spec_draft(target=prop.id), held_rules=spec_rules(), **freeze_context())
    writer.add(stored.analysis_spec_node(spec))
    ds = writer.add(stored.dataset_node(title="obs", resources=pinned("obs")))
    run = writer.add(stored.run_node("r1", title="r1", spec=spec.identity, observes=[ds.id]))
    assessment = stored.assessment_node(
        "a1",
        title="a1",
        spec=spec.identity,
        run=run.id,
        proposition=prop.id,
        outcome="supported",
        interpretation_rule="median-difference/v1",
        target=typed_target(),
    )
    return writer, assessment


def test_matrix_probes_yield_matching_relation_findings(tmp_path):
    run_bad = stored.stamp_semantic_identity(
        stored._node(
            "run",
            "r1",
            "r1",
            {stored.RUN_FACET: {"spec": "analysis-spec:s1"}},
            [Relation(source="run:r1", predicate=stored.OBSERVES, target="proposition:p1")],
        )
    )
    prop_bad = stored.proposition_node("p1", title="p1", claim={"operator": "affects"})
    prop_bad.relations = [
        Relation(source="proposition:p1", predicate=stored.OBSERVES, target="dataset:d1"),
        Relation(source="proposition:p1", predicate="frobs", target="dataset:d1"),
    ]
    assess_bad = stored.stamp_semantic_identity(
        stored._node(
            "assessment",
            "a1",
            "a1",
            {
                stored.ASSESSMENT_FACET: {
                    "spec": "s1",
                    "run": "run:r1",
                    "proposition": "proposition:p1",
                    "outcome": "supported",
                    "interpretation_rule": "r",
                }
            },
            [
                Relation(source="assessment:a1", predicate=stored.ASSESSES, target="proposition:p1"),
                Relation(source="assessment:a1", predicate=stored.PRODUCED_BY, target="proposition:p2"),
            ],
        )
    )

    view = _seed_raw(tmp_path, run_bad, prop_bad, assess_bad)
    findings = corpus.corpus_check(view, BASE)
    rel_findings = [
        (f.severity, f.code, f.ref, f.detail)
        for f in findings
        if f.code.startswith("relation-") or f.code == ASSESSMENT_EDGE_MISMATCH
    ]

    assert ("error", "relation-target-kind", "run:r1", "run:r1 observes proposition:p1") in rel_findings
    assert ("error", "relation-source-kind", "proposition:p1", "proposition:p1 observes dataset:d1") in rel_findings
    assert (
        "error",
        "relation-undeclared-predicate",
        "proposition:p1",
        "proposition:p1 frobs dataset:d1",
    ) in rel_findings
    assert (
        "error",
        "relation-target-kind",
        "assessment:a1",
        "assessment:a1 produced_by proposition:p2",
    ) in rel_findings
    assert ("error", ASSESSMENT_EDGE_MISMATCH, "assessment:a1", stored.ASSESSMENT_FACET) in rel_findings


def test_unowned_edge_and_unresolved_same_kind_yield_findings(tmp_path):
    prop_foreign = stored.proposition_node("p1", title="p1", claim={"operator": "affects"})
    prop_foreign.relations = [
        Relation(source="run:r1", predicate=stored.OBSERVES, target="dataset:d1"),
        Relation(source="proposition:p1", predicate=stored.SUPERSEDES, target="composite:nowhere"),
    ]
    ds_target_carried = stored.dataset_node(title="d1", resources=pinned("d1"))
    ds_target_carried.relations = [
        Relation(source="run:r1", predicate=stored.PRODUCES, target=ds_target_carried.id),
    ]

    view = _seed_raw(tmp_path, prop_foreign, ds_target_carried)
    rel_findings = {
        (f.code, f.ref, f.detail) for f in corpus.corpus_check(view, BASE) if f.code.startswith("relation-")
    }
    assert rel_findings == {
        ("relation-unowned-edge", "proposition:p1", "run:r1 observes dataset:d1"),
        ("relation-target-kind", "proposition:p1", "proposition:p1 supersedes composite:nowhere"),
        ("relation-unowned-edge", ds_target_carried.id, f"run:r1 produces {ds_target_carried.id}"),
    }


def test_malformed_record_and_family_violation_both_keep_relation_findings(tmp_path):
    # 1. Stale/unstamped (malformed facet) record STILL reports its relation fault before continue.
    unstamped = stored.proposition_node("unstamped", title="unstamped", claim={"operator": "affects"})
    del unstamped.facets[stored.SEMANTIC_IDENTITY_FACET]
    unstamped.relations = [Relation(source=unstamped.id, predicate="frobs", target="dataset:d1")]

    # 2. Record breaking both a family rule (supersedes-cross-kind) and a relation signature gets BOTH.
    held_target = stored.dataset_node(title="d1", resources=pinned("d1"))
    cross_prop = stored.proposition_node("cross", title="cross", claim={"operator": "affects"})
    cross_prop.relations = [Relation(source=cross_prop.id, predicate=stored.SUPERSEDES, target=held_target.id)]

    view = _seed_raw(tmp_path, unstamped, held_target, cross_prop)
    check_codes = {(f.code, f.ref) for f in corpus.corpus_check(view, BASE)}
    assert ("semantic-hash-missing", unstamped.id) in check_codes
    assert ("relation-undeclared-predicate", unstamped.id) in check_codes

    audit_codes = {(f.code, f.ref) for f in audit_corpus(view, evidence=NO_EVIDENCE, profile=BASE)}
    assert ("relation-target-kind", cross_prop.id) in audit_codes
    assert ("supersedes-cross-kind", cross_prop.id) in audit_codes


def test_record_with_relation_finding_is_still_recomputed_by_audit_corpus(tmp_path):
    from fixtures_cut3 import spec_draft, spec_rules
    from test_audit import OTHER_CLAIM

    writer = carry_registers(_testing_writer(tmp_path))
    prop = writer.add(stored.proposition_node("p1", title="p1", claim=project_claim(OTHER_CLAIM)))
    spec = freeze(spec_draft(target=prop.id), held_rules=spec_rules(), **freeze_context())
    spec_node = stored.analysis_spec_node(spec)
    spec_node.relations = [Relation(source=spec_node.id, predicate="frobs", target="dataset:d1")]
    raw_write(writer.root, spec_node)

    view = ReadView.opened_at(writer.root)
    findings = audit_corpus(view, evidence=NO_EVIDENCE, profile=TESTING_PROFILE)
    codes_for_spec = {f.code for f in findings if f.ref == spec_node.id}
    assert "relation-undeclared-predicate" in codes_for_spec
    assert "spec-target-contradicted" in codes_for_spec


def test_coordination_and_prose_controls(tmp_path):
    profile = coordination_profile(shipped_base_contract(), version=2)
    coord = raw_coordination_node("project", "proj", "rev2", supersedes=("project:proj.rev1",))
    prose_free = Node(
        id="discussion:free",
        kind="discussion",
        title="free",
        relations=[Relation(source="discussion:free", predicate="cites", target="dataset:d1")],
    )
    prose_declared = Node(
        id="discussion:declared",
        kind="discussion",
        title="declared",
        relations=[Relation(source="discussion:declared", predicate=stored.SUPERSEDES, target="discussion:free")],
    )

    view = _seed_raw(tmp_path, coord, prose_free, prose_declared, profile=profile)
    rel_findings = [
        (f.code, f.ref, f.detail) for f in corpus.corpus_check(view, profile) if f.code.startswith("relation-")
    ]
    assert rel_findings == [
        ("relation-source-kind", "discussion:declared", "discussion:declared supersedes discussion:free"),
    ]


def test_audit_world_with_absent_corpus_reports_relation_finding_without_raising(tmp_path):
    bad_prop = stored.proposition_node("p-bad", title="p-bad", claim={"operator": "affects"})
    bad_prop.relations = [Relation(source=bad_prop.id, predicate="frobs", target="dataset:d1")]
    bystander = stored.dataset_node(title="bystander", resources=pinned("bystander"))

    roots = corpora(tmp_path, {ALPHA: (bad_prop,), BETA: (bystander,)})
    world = world_over(tmp_path, roots)
    epoch = publish(world, (ALPHA, BETA), hold_shipped(world))
    make_absent(roots, BETA)

    result = audit_world(world, epoch, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    alpha_rel = [(f.code, f.ref, f.detail) for f in result.corpora[ALPHA] if f.code.startswith("relation-")]
    assert alpha_rel == [("relation-undeclared-predicate", bad_prop.id, f"{bad_prop.id} frobs dataset:d1")]


def test_pre_grammar_assessment_without_edges_reports_both_findings(tmp_path):
    pre_grammar = stored.stamp_semantic_identity(
        stored._node(
            "assessment",
            "old",
            "old",
            {
                stored.ASSESSMENT_FACET: {
                    "spec": "old",
                    "run": "run:x",
                    "proposition": "proposition:p",
                    "outcome": "supported",
                    "interpretation_rule": "r",
                    "estimand": "prose",
                }
            },
            (),
        )
    )
    view = _seed_raw(tmp_path, pre_grammar, profile=TESTING_PROFILE)
    check_codes = [f.code for f in corpus.corpus_check(view, TESTING_PROFILE) if f.ref == pre_grammar.id]
    assert ASSESSMENT_EDGE_MISMATCH in check_codes
    assert not any(c.startswith("relation-") for c in check_codes)

    audit_codes = [
        f.code for f in audit_corpus(view, evidence=NO_EVIDENCE, profile=TESTING_PROFILE) if f.ref == pre_grammar.id
    ]
    assert ASSESSMENT_EDGE_MISMATCH in audit_codes
    assert "assessment-pre-grammar" in audit_codes


def test_current_assessment_duplicate_produced_by_reports_only_mirror_mismatch(tmp_path):
    writer, assessment = _stamped_current_assessment(tmp_path / "dup")
    produced = [r for r in assessment.relations if r.predicate == stored.PRODUCED_BY]
    assert len(produced) == 1
    assessment.relations = [*assessment.relations, produced[0]]
    raw_write(writer.root, assessment)

    view = ReadView.opened_at(writer.root)
    reloaded = view.get(assessment.id)
    assert len([r for r in reloaded.relations if r.predicate == stored.PRODUCED_BY]) == 2

    check_codes = [f.code for f in corpus.corpus_check(view, TESTING_PROFILE) if f.ref == assessment.id]
    assert ASSESSMENT_EDGE_MISMATCH in check_codes
    assert not any(c.startswith("relation-") for c in check_codes)

    audit_codes = [
        f.code for f in audit_corpus(view, evidence=NO_EVIDENCE, profile=TESTING_PROFILE) if f.ref == assessment.id
    ]
    assert ASSESSMENT_EDGE_MISMATCH in audit_codes
    assert not any(c.startswith("relation-") for c in audit_codes)


def test_current_assessment_wrong_run_ref_of_right_kind_reports_only_mirror_mismatch(tmp_path):
    writer, assessment = _stamped_current_assessment(tmp_path / "wrong_run")
    original_run = assessment.facets[stored.ASSESSMENT_FACET]["run"]
    other_run = "run:other-run"
    assert other_run != original_run
    assessment.relations = [
        Relation(source=assessment.id, predicate=stored.PRODUCED_BY, target=other_run)
        if r.predicate == stored.PRODUCED_BY
        else r
        for r in assessment.relations
    ]
    raw_write(writer.root, assessment)

    view = ReadView.opened_at(writer.root)
    reloaded = view.get(assessment.id)
    assert reloaded.facets[stored.ASSESSMENT_FACET]["run"] == original_run
    assert [r.target for r in reloaded.relations if r.predicate == stored.PRODUCED_BY] == [other_run]

    check_codes = [f.code for f in corpus.corpus_check(view, TESTING_PROFILE) if f.ref == assessment.id]
    assert ASSESSMENT_EDGE_MISMATCH in check_codes
    assert not any(c.startswith("relation-") for c in check_codes)

    audit_codes = [
        f.code for f in audit_corpus(view, evidence=NO_EVIDENCE, profile=TESTING_PROFILE) if f.ref == assessment.id
    ]
    assert ASSESSMENT_EDGE_MISMATCH in audit_codes
    assert not any(c.startswith("relation-") for c in audit_codes)
