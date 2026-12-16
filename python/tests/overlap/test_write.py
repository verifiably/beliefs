"""Structural checks and held dataset checks at the overlap write boundary."""

import pytest
from authority import lacking
from dataset_fixtures import dataset
from fixtures_cut4 import path_for, raw_write
from nodes.core.write_plan import DefaultExecutor
from test_relation_boundary import _import, _open_writer

from beliefs import stored
from beliefs.corpus import CorpusWriter
from beliefs.errors import ActorMismatch, MalformedRecord, PermitExceeded

from .records import comparison


def test_comparison_round_trip(tmp_path):
    writer = _open_writer(tmp_path)
    for name in "ab":
        writer.add(dataset(name))
    value = comparison()
    node = stored.dataset_overlap_node(value, title="Repeated measurements")
    assert node.id == value.id
    assert stored.stored_semantic_hash(node) != value.identity()
    assert [edge.target for edge in node.relations] == [value.left, value.right]
    node.relations.reverse()
    assert stored.dataset_overlap_value(writer.add(node)) == value


@pytest.mark.parametrize(
    "fault", ["missing", "duplicate", "owner", "predicate", "target", "stamp", "basis", "display", "address"]
)
def test_structural_reader(fault):
    node = stored.dataset_overlap_node(comparison(), title="Comparison")
    edge = node.relations[0]
    if fault == "missing":
        node.relations.pop()
    elif fault == "duplicate":
        node.relations.append(edge)
    elif fault in {"owner", "predicate", "target"}:
        field = "source" if fault == "owner" else fault
        node.relations[0] = edge.model_copy(update={field: "dataset:wrong"})
    elif fault == "stamp":
        node.facets[stored.SEMANTIC_IDENTITY_FACET]["digest"] = "f" * 64
    elif fault == "display":
        node.facets["display"] = {"extra": "bad"}
    else:
        node.facets["dataset-overlap"]["basis" if fault == "basis" else "recorded_by"] = "other"
        stored.stamp_semantic_identity(node)
    with pytest.raises(MalformedRecord):
        stored.dataset_overlap_value(node)


def test_mint_checks_actor_and_permit_before_writing(tmp_path):
    writer = _open_writer(tmp_path)
    for name in "ab":
        writer.add(dataset(name))
    node = stored.dataset_overlap_node(comparison(actor="curator"), title="Foreign")
    denied = CorpusWriter(
        tmp_path, DefaultExecutor, authority=lacking(kinds={"dataset-overlap"}), profile=writer.profile
    )
    with pytest.raises(PermitExceeded):
        denied.add(node)
    with pytest.raises(ActorMismatch):
        writer.add(node)
    assert not path_for(tmp_path, node.id).exists()


@pytest.mark.parametrize("fault", ["missing", "drift", "redirect"])
def test_both_declarations_must_resolve_exactly(tmp_path, fault):
    writer = _open_writer(tmp_path)
    writer.add(dataset("a"))
    if fault != "missing":
        changed = dataset("c")
        if fault == "drift":
            changed.id = dataset("b").id
        else:
            changed.deprecated_ids = [dataset("b").id]
        raw_write(tmp_path, changed)
        writer._reconstruct()
    node = stored.dataset_overlap_node(comparison(), title="Unresolved")
    with pytest.raises(MalformedRecord, match="endpoint"):
        writer.add(node)
    assert not path_for(tmp_path, node.id).exists()


def test_import_resolves_overlay_and_preserves_issuer(tmp_path):
    writer = _open_writer(tmp_path)
    value = comparison(actor="original")
    node = stored.dataset_overlap_node(value, title="Imported")
    _import(writer, [node, dataset("b"), dataset("a")])
    assert stored.dataset_overlap_value(writer.read_view.get(node.id)) == value


def test_whole_reader_leaves_namespaced_facets_to_the_profile():
    node = stored.dataset_overlap_node(comparison(), title="Comparison")
    node.facets["example/note"] = {"detail": "opaque"}
    assert stored.dataset_overlap_value(node) == comparison()
    node.facets["source"] = {"identifiers": []}
    with pytest.raises(MalformedRecord, match="unexpected facet"):
        stored.dataset_overlap_value(node)


def test_extra_base_facet_refuses_only_matching_reads(tmp_path):
    from dataclasses import replace

    from fixtures_cut4 import reopen
    from test_evaluation import OTHER_PROPOSITION_REF, _observations

    from beliefs import evaluation
    from beliefs.belief import Belief, Refused

    from .records import captured, gathered, witness

    f = captured(tmp_path)
    node = f.view.get(witness().id)
    node.facets["source"] = {"identifiers": []}
    raw_write(tmp_path, node)
    f = replace(
        f, view=reopen(tmp_path), availability=replace(f.availability, observations=_observations("a", "b", "c"))
    )
    answer = evaluation.evaluate_over(f.view, f.proposition, **f.kwargs)
    assert isinstance(answer, Refused) and answer.reason.startswith("malformed-input:")
    with pytest.raises(MalformedRecord, match="unexpected facet"):
        gathered(f)
    other = evaluation.evaluate_over(f.view, OTHER_PROPOSITION_REF, **f.kwargs)
    assert isinstance(other, Belief) and other.value == -1
