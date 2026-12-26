"""Write-boundary enforcement of declared relation signatures and assessment edge mirroring."""

from __future__ import annotations

import pytest
from authority import ACTOR, FULL
from dataset_fixtures import pinned
from fixtures.corpus_write import OperationRecorder, Recorder
from fixtures_cut4 import raw_write
from nodes.core.node import Node
from nodes.core.relations import Relation
from nodes.core.write_plan import DefaultExecutor
from profiles import WITH_BIOLOGY, pins_for
from test_relocation import CONSOLIDATE_FIELDS, _writer
from test_retract import content_identity, mint_eligible_assessment
from test_source_assertion_boundary import _assertion

from beliefs import corpus, relocation, stored
from beliefs.corpus import CorpusWriter, ReadView
from beliefs.errors import (
    ImportRefused,
    RecordAlreadyMinted,
    RelationSignatureRefused,
    SignatureRefused,
    SourceAssertionRefused,
    ValidationRefused,
)
from beliefs.projection import project_claim
from beliefs.relation_signature import ASSESSMENT_EDGE_MISMATCH


def _import(writer: CorpusWriter, records: list[Node]):
    return writer.import_bundle(
        records,
        observer="o",
        instrument="i",
        opened_at="2026-09-12T00:00:00Z",
        closed_at="2026-09-12T00:00:01Z",
    )


def _open_writer(tmp_path, profile=WITH_BIOLOGY) -> CorpusWriter:
    port = OperationRecorder(tmp_path, authority=FULL, profile=profile)
    w = CorpusWriter(tmp_path, DefaultExecutor, authority=FULL, profile=profile, operation_port=port)
    w.adopt_manifest(profile=pins_for(profile))
    return w


def _eligible_assessment_env(tmp_path) -> tuple[CorpusWriter, Node]:
    from fixtures.corpus_write import admissible

    writer = _open_writer(tmp_path)
    assessment = admissible(writer)
    return writer, assessment


class TestMatrixProbesRefused:
    def test_run_observing_proposition_refused_on_add_and_import(self, tmp_path):
        writer = _open_writer(tmp_path / "w")
        bad = stored.run_node("r1", title="r1", spec="analysis-spec:s1", observes=["proposition:p1"])

        with pytest.raises(RelationSignatureRefused) as caught:
            writer.add(bad)
        assert caught.value.reason == "target-kind"

        with pytest.raises(ImportRefused) as imp:
            _import(writer, [bad])
        assert imp.value.member == bad.id
        assert isinstance(imp.value.__cause__, RelationSignatureRefused)
        assert imp.value.__cause__.reason == "target-kind"

    def test_proposition_carrying_observes_and_frobs_refused_on_add_and_import(self, tmp_path):
        writer = _open_writer(tmp_path / "w")
        bad_src = stored.proposition_node("p-src", title="p-src", claim={"operator": "affects"})
        bad_src.relations = [Relation(source=bad_src.id, predicate=stored.OBSERVES, target="dataset:d1")]

        with pytest.raises(RelationSignatureRefused) as caught:
            writer.add(bad_src)
        assert caught.value.reason == "source-kind"
        with pytest.raises(ImportRefused) as imp:
            _import(writer, [bad_src])
        assert imp.value.member == bad_src.id
        assert isinstance(imp.value.__cause__, RelationSignatureRefused)
        assert imp.value.__cause__.reason == "source-kind"

        bad_pred = stored.proposition_node("p-pred", title="p-pred", claim={"operator": "affects"})
        bad_pred.relations = [Relation(source=bad_pred.id, predicate="frobs", target="dataset:d1")]

        with pytest.raises(RelationSignatureRefused) as caught2:
            writer.add(bad_pred)
        assert caught2.value.reason == "undeclared-predicate"
        with pytest.raises(ImportRefused) as imp2:
            _import(writer, [bad_pred])
        assert imp2.value.member == bad_pred.id
        assert isinstance(imp2.value.__cause__, RelationSignatureRefused)
        assert imp2.value.__cause__.reason == "undeclared-predicate"

    def test_assessment_produced_by_proposition_refused_on_add_and_import(self, tmp_path):
        writer, assessment = _eligible_assessment_env(tmp_path / "w")
        assessment.relations = [
            Relation(source=assessment.id, predicate=stored.PRODUCED_BY, target="proposition:p2")
            if r.predicate == stored.PRODUCED_BY
            else r
            for r in assessment.relations
        ]
        with pytest.raises(RelationSignatureRefused) as caught:
            writer.add(assessment)
        assert caught.value.reason == "target-kind"

        with pytest.raises(ImportRefused) as imp:
            _import(writer, [assessment])
        assert imp.value.member == assessment.id
        assert isinstance(imp.value.__cause__, RelationSignatureRefused)
        assert imp.value.__cause__.reason == "target-kind"


class TestClausesThroughAdd:
    def test_unowned_edges_including_target_carried_are_refused(self, tmp_path):
        writer = _open_writer(tmp_path / "w")

        # Edge between two other records
        foreign = stored.proposition_node("p-foreign", title="p-foreign", claim={"operator": "affects"})
        foreign.relations = [Relation(source="run:r1", predicate=stored.OBSERVES, target="dataset:d1")]
        with pytest.raises(RelationSignatureRefused) as c1:
            writer.add(foreign)
        assert c1.value.reason == "unowned-edge"

        # Target-carried `run produces dataset` on the dataset
        ds = stored.dataset_node(title="d1", resources=pinned("d1"))
        ds.relations = [Relation(source="run:r1", predicate=stored.PRODUCES, target=ds.id)]
        with pytest.raises(RelationSignatureRefused) as c2:
            writer.add(ds)
        assert c2.value.reason == "unowned-edge"

        # Target-carried `proposition supersedes proposition` on the target proposition
        prop = stored.proposition_node("p-target", title="p-target", claim={"operator": "affects"})
        prop.relations = [Relation(source="proposition:other", predicate=stored.SUPERSEDES, target=prop.id)]
        with pytest.raises(RelationSignatureRefused) as c3:
            writer.add(prop)
        assert c3.value.reason == "unowned-edge"

    def test_same_kind_on_unresolved_target_and_empty_local_and_self_edge(self, tmp_path):
        writer = _open_writer(tmp_path / "w")

        cross = stored.proposition_node("p1", title="p1", claim={"operator": "affects"})
        cross.relations = [Relation(source=cross.id, predicate=stored.SUPERSEDES, target="composite:nowhere")]
        with pytest.raises(RelationSignatureRefused) as c1:
            writer.add(cross)
        assert c1.value.reason == "target-kind"

        empty_local = stored.run_node("r-empty", title="r-empty", spec="s", observes=["dataset:"])
        with pytest.raises(RelationSignatureRefused) as c2:
            writer.add(empty_local)
        assert c2.value.reason == "target-kind"

        self_bad = stored.run_node("r-self", title="r-self", spec="s", observes=["run:r-self"])
        with pytest.raises(RelationSignatureRefused) as c3:
            writer.add(self_bad)
        assert c3.value.reason == "target-kind"

        # Valid self-edge (proposition supersedes proposition) passes signature check.
        self_ok = stored.proposition_node("p-self", title="p-self", claim={"operator": "affects"})
        self_ok.relations = [Relation(source=self_ok.id, predicate=stored.SUPERSEDES, target=self_ok.id)]
        assert writer.add(self_ok).id == self_ok.id


class TestOwnAliasAndIdentifierCorrection:
    def test_corrected_source_imports_cleanly_and_retains_add_refusals(self, tmp_path):
        origin = _open_writer(tmp_path / "origin")
        ds = origin.add(stored.dataset_node(title="d1", resources=pinned("d1")))
        src = stored.source_node(title="paper", identifiers={"pmid": "12345"})
        old_id = src.id
        src.relations = [Relation(source=old_id, predicate=stored.MEMBER_OF, target=ds.id)]
        src = stored.stamp_semantic_identity(src)
        origin.add(src)

        corrected = origin.correct_identifier(old_id, {"doi": "10.1234/corrected"}, grounds="canonical DOI")
        assert old_id in corrected.deprecated_ids
        assert [(r.source, r.predicate, r.target) for r in corrected.relations] == [(old_id, stored.MEMBER_OF, ds.id)]

        # Ordinary add retains both already-minted refusal (same writer) and correction-history refusal (fresh writer).
        with pytest.raises(RecordAlreadyMinted):
            origin.add(corrected)

        fresh = _open_writer(tmp_path / "fresh")
        with pytest.raises(ValidationRefused):
            fresh.add(corrected)

        # Provenance-bearing import_bundle admits the corrected source on a fresh writer,
        # resolves the old address to the new one, preserves the edge, and audits clean.
        _import(fresh, [corrected])
        assert fresh.read_view.resolve(old_id) == corrected.id
        loaded = fresh.read_view.get(corrected.id)
        assert [(r.source, r.predicate, r.target) for r in loaded.relations] == [(old_id, stored.MEMBER_OF, ds.id)]
        rel_findings = [
            f
            for f in corpus.corpus_check(ReadView.opened_at(fresh.root), WITH_BIOLOGY)
            if f.ref == corrected.id and f.code.startswith("relation-")
        ]
        assert rel_findings == []

    def test_run_with_deprecated_id_owns_alias_under_run_kind_and_refuses_cross_kind_alias(self, tmp_path):
        from fixtures_cut4 import raw_write

        from beliefs.errors import ValidationRefused

        w_ok = _open_writer(tmp_path / "ok")
        run_ok = stored.run_node("r-ok", title="r-ok", spec="analysis-spec:s1").model_copy(
            update={
                "deprecated_ids": ["run:old"],
                "relations": [Relation(source="run:old", predicate=stored.OBSERVES, target="dataset:d1")],
            }
        )
        run_ok = stored.stamp_semantic_identity(run_ok)
        admitted = w_ok.add(run_ok)
        assert admitted.id == run_ok.id
        assert [(r.source, r.predicate, r.target) for r in admitted.relations] == [
            ("run:old", stored.OBSERVES, "dataset:d1")
        ]

        w_bad = _open_writer(tmp_path / "bad")
        run_bad = stored.run_node("r-bad", title="r-bad", spec="analysis-spec:s1").model_copy(
            update={
                "deprecated_ids": ["run:old"],
                "relations": [Relation(source="run:old", predicate=stored.MEMBER_OF, target="dataset:d1")],
            }
        )
        run_bad = stored.stamp_semantic_identity(run_bad)
        with pytest.raises(RelationSignatureRefused) as caught:
            w_bad.add(run_bad)
        assert caught.value.reason == "source-kind"

        w_cross = _open_writer(tmp_path / "cross")
        cross_ok = stored.stamp_semantic_identity(
            stored.run_node("r-cross", title="r-cross", spec="analysis-spec:s1").model_copy(
                update={
                    "deprecated_ids": ["source:old"],
                    "relations": [Relation(source="source:old", predicate=stored.OBSERVES, target="dataset:d1")],
                }
            )
        )
        with pytest.raises(ValidationRefused, match="source:old"):
            w_cross.add(cross_ok)
        cross_bad = stored.stamp_semantic_identity(
            stored.run_node("r-cross-bad", title="r-cross-bad", spec="analysis-spec:s1").model_copy(
                update={
                    "deprecated_ids": ["source:old-bad"],
                    "relations": [Relation(source="source:old-bad", predicate=stored.MEMBER_OF, target="dataset:d1")],
                }
            )
        )
        with pytest.raises(ValidationRefused, match="source:old-bad"):
            w_cross.add(cross_bad)
        raw_write(w_cross.root, cross_ok)
        raw_write(w_cross.root, cross_bad)
        findings = [
            (f.ref, f.code)
            for f in corpus.corpus_check(ReadView.opened_at(w_cross.root), WITH_BIOLOGY)
            if f.code.startswith("relation-")
        ]
        assert findings == [(cross_bad.id, "relation-source-kind")]


class TestProseConsolidateAssessmentAndRetraction:
    def test_prose_admits_free_predicate_and_refuses_declared_supersedes(self, tmp_path):
        writer = _open_writer(tmp_path / "w")
        free = Node(
            id="discussion:free",
            kind="discussion",
            title="free",
            relations=[Relation(source="discussion:free", predicate="cites", target="dataset:d1")],
        )
        assert writer.add(free).id == free.id

        declared = Node(
            id="discussion:declared",
            kind="discussion",
            title="declared",
            relations=[Relation(source="discussion:declared", predicate=stored.SUPERSEDES, target="discussion:free")],
        )
        with pytest.raises(RelationSignatureRefused) as caught:
            writer.add(declared)
        assert caught.value.reason == "source-kind"

    def test_consolidate_refuses_reconciled_relation_fault_before_either_intent(self, tmp_path):
        keep_writer = _writer(tmp_path / "keep")
        other_writer = _writer(tmp_path / "other")
        keep = keep_writer.add(stored.dataset_node(title="kept", resources=pinned("dup")))
        other = stored.dataset_node(title="other", resources=pinned("dup"))
        other.relations = [Relation(source=other.id, predicate="frobs", target="dataset:d1")]
        raw_write(other_writer.root, other)
        other_writer._reconstruct()

        with pytest.raises(RelationSignatureRefused) as caught:
            relocation.consolidate((keep_writer, keep.id), (other_writer, other.id), **CONSOLIDATE_FIELDS)
        assert caught.value.reason == "undeclared-predicate"
        for w in (keep_writer, other_writer):
            port = w._operation_port
            assert isinstance(port, OperationRecorder)
            assert port.intents == []

    def test_add_refuses_both_current_assessment_mirror_variants(self, tmp_path):
        # Variant 1: duplicate identical produced_by triple
        w1, a1 = _eligible_assessment_env(tmp_path / "dup")
        produced = [r for r in a1.relations if r.predicate == stored.PRODUCED_BY]
        a1.relations = [*a1.relations, produced[0]]
        with pytest.raises(SignatureRefused) as exc1:
            w1.add(a1)
        assert not isinstance(exc1.value, RelationSignatureRefused)
        assert ASSESSMENT_EDGE_MISMATCH in str(exc1.value)

        # Variant 2: produced_by pointing to a different run: ref while keeping original facet
        w2, a2 = _eligible_assessment_env(tmp_path / "wrong_run")
        a2.relations = [
            Relation(source=a2.id, predicate=stored.PRODUCED_BY, target="run:other-run")
            if r.predicate == stored.PRODUCED_BY
            else r
            for r in a2.relations
        ]
        with pytest.raises(SignatureRefused) as exc2:
            w2.add(a2)
        assert not isinstance(exc2.value, RelationSignatureRefused)
        assert ASSESSMENT_EDGE_MISMATCH in str(exc2.value)

    def test_retraction_with_dataset_ground_builds_and_retract_refuses_target_kind(self, tmp_path):
        writer = CorpusWriter(tmp_path / "w", Recorder, authority=FULL, profile=WITH_BIOLOGY)
        target = mint_eligible_assessment(writer)
        ret = stored.retraction_node(
            title="bad ground",
            target=stored.NodeTarget(target.id, target.id, content_identity(target)),
            reason="defective-code",
            rationale="invalid",
            grounds=("dataset:d1",),
            actor=ACTOR,
            event_token="tok-bad-ground",
        )
        assert ret.kind == "retraction"
        with pytest.raises(RelationSignatureRefused) as caught:
            writer.retract(ret)
        assert caught.value.reason == "target-kind"

    def test_family_check_precedes_signature_check(self, tmp_path):
        # 1. Source assertion breaking BOTH source-assertion-edge-mismatch and signature gets SourceAssertionRefused.
        writer = _open_writer(tmp_path / "sa")
        src = writer.add(stored.source_node(title="s", identifiers={"doi": "10.1000/rf1"}))
        from test_source_assertion_boundary import AFFECTS, GENE

        from beliefs.claim import Referent, build_claim

        prop = writer.add(
            stored.proposition_node(
                "p",
                title="p",
                claim=project_claim(
                    build_claim(
                        WITH_BIOLOGY,
                        operator=AFFECTS,
                        roles={"cause": Referent(GENE, "EX:a"), "effect": Referent(GENE, "EX:b")},
                        layer="causal",
                        polarity="positive",
                    )
                ),
            )
        )
        sa = stored.source_assertion_node(_assertion(src, prop), title="sa")
        sa.relations = [*sa.relations, Relation(source=sa.id, predicate="frobs", target="dataset:d1")]
        with pytest.raises(SourceAssertionRefused) as sa_exc:
            writer.add(sa)
        assert sa_exc.value.code == "source-assertion-edge-mismatch"

        # 2. Assessment breaking BOTH assesses-target-kind and an undeclared frobs edge gets assesses-target-kind.
        w2, a2 = _eligible_assessment_env(tmp_path / "assesses")
        ds = w2.add(stored.dataset_node(title="d-target", resources=pinned("d-target")))
        a2.relations = [
            Relation(source=a2.id, predicate=stored.ASSESSES, target=ds.id),
            Relation(source=a2.id, predicate=stored.PRODUCED_BY, target="run:r1"),
            Relation(source=a2.id, predicate="frobs", target=ds.id),
        ]
        with pytest.raises(SignatureRefused) as assess_exc:
            w2.add(a2)
        assert not isinstance(assess_exc.value, RelationSignatureRefused)
        assert "assesses-target-kind" in str(assess_exc.value)
