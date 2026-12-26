"""Recompute held comparisons against the local or captured world view."""

import pytest
from dataset_fixtures import dataset
from fixtures.world_build import ALPHA, BETA
from fixtures.world_receipts import corpora, hold_shipped, publish, world_over
from profiles import BASE, WITH_BIOLOGY
from test_relation_audit import _seed_raw
from test_world_view import make_absent

from beliefs import audit, corpus, stored
from beliefs.world.view import open_world_view

from .records import comparison

ERROR = "dataset-overlap-endpoint"


def _findings(findings, node):
    return {f.code for f in findings if f.ref == node.id}


@pytest.mark.parametrize("fault", ["edge", "id", "stamp", "owner", "target"])
def test_structural_findings_precede_recomputation(tmp_path, fault):
    node = stored.dataset_overlap_node(comparison(), title="Comparison")
    if fault == "edge":
        node.relations.pop()
    elif fault == "id":
        node.id = comparison(pin="c" * 64).id
    elif fault == "stamp":
        node.facets[stored.SEMANTIC_IDENTITY_FACET]["digest"] = "f" * 64
    else:
        field = "source" if fault == "owner" else "target"
        node.relations[0] = node.relations[0].model_copy(update={field: "run:wrong"})
    local = _seed_raw(tmp_path / "local", node)
    roots = corpora(tmp_path, {ALPHA: (node,)})
    world = world_over(tmp_path, roots)
    epoch = publish(world, (ALPHA,), hold_shipped(world))
    result = audit.audit_world(world, epoch, evidence=audit.NO_EVIDENCE, profile=WITH_BIOLOGY)
    for findings in (corpus.corpus_check(local, BASE), result.corpora[ALPHA]):
        codes = _findings(findings, node)
        assert codes & audit.MALFORMEDNESS_CODES
        assert ERROR not in codes
        if fault in {"owner", "target"}:
            assert any(c.startswith("relation-") for c in codes)


@pytest.mark.parametrize("fault", ["missing", "redirect", "drift"])
def test_complete_coverage_contradicts_bad_endpoint_in_both_audits(tmp_path, fault):
    node = stored.dataset_overlap_node(comparison(), title="Comparison")
    neighbor = dataset("c")
    if fault == "drift":
        neighbor.id = dataset("b").id
    if fault == "redirect":
        neighbor.deprecated_ids = [dataset("b").id]
    local = _seed_raw(tmp_path / "local", node, dataset("a"), neighbor)
    findings = audit.audit_corpus(local, evidence=audit.NO_EVIDENCE, profile=BASE)
    assert ERROR in _findings(findings, node)
    roots = corpora(tmp_path, {ALPHA: (node, dataset("a")), BETA: (neighbor,)})
    world = world_over(tmp_path, roots)
    epoch = publish(world, (ALPHA, BETA), hold_shipped(world))
    result = audit.audit_world(world, epoch, evidence=audit.NO_EVIDENCE, profile=WITH_BIOLOGY)
    assert ERROR in _findings(result.corpora[ALPHA], node)


@pytest.mark.parametrize("absent", [False, True])
def test_remote_endpoint_checked_only_with_a_carrier(tmp_path, absent):
    node = stored.dataset_overlap_node(comparison(), title="Comparison")
    roots = corpora(tmp_path, {ALPHA: (node, dataset("a")), BETA: (dataset("b"),)})
    world = world_over(tmp_path, roots)
    epoch = publish(world, (ALPHA, BETA), hold_shipped(world))
    if absent:
        make_absent(roots, BETA)
    result = audit.audit_world(world, epoch, evidence=audit.NO_EVIDENCE, profile=WITH_BIOLOGY)
    assert not _findings(result.corpora[ALPHA], node)
    outcome = audit.check_dataset_overlap(open_world_view(world, epoch), node)
    assert outcome.checked is not absent
    assert outcome.contradiction is None


def test_malformed_neighbor_is_not_read_during_recomputation(tmp_path, monkeypatch):
    node = stored.dataset_overlap_node(comparison(), title="Comparison")
    bad = dataset("b")
    bad.facets[stored.SEMANTIC_IDENTITY_FACET]["digest"] = "f" * 64
    local = _seed_raw(tmp_path, node, dataset("a"), bad)
    original = local.get

    def read(ref):
        assert ref != bad.id
        return original(ref)

    monkeypatch.setattr(local, "get", read)
    findings = audit.audit_corpus(local, evidence=audit.NO_EVIDENCE, profile=BASE)
    assert "semantic-hash-stale" in _findings(findings, bad)
    assert not _findings(findings, node)
