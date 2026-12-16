"""Withdrawal, relocation and the publication selection boundary."""

from types import SimpleNamespace

import pytest
from authority import lacking
from dataset_fixtures import dataset
from fixtures_cut4 import raw_write
from test_publication_attribution import wrapper_fixture
from test_publish_request import FakeView
from test_relation_boundary import _import
from test_relocation import CONSOLIDATE_FIELDS, MOVE_FIELDS, _rebind, _recording_port, _writer
from test_retract import retraction_for

from beliefs import errors, publish, relocation, stored
from beliefs.publish_request import closure_missing
from beliefs.world import load_manifest

from .records import comparison


def _copy(writer):
    node = stored.dataset_overlap_node(comparison(actor="original"), title="Overlap")
    _import(writer, [dataset("a"), dataset("b"), node])
    return writer.read_view.get(node.id)


def test_display_withdraw_counter_and_correct(tmp_path):
    writer = _writer(tmp_path)
    node = _copy(writer)
    with pytest.raises(errors.DeletionKindExcluded):
        writer.delete(node.id)
    revised = writer.revise(node.model_copy(update={"title": "New title"}))
    assert revised.id == node.id and revised.facets == node.facets
    with pytest.raises(errors.PermitExceeded):
        _rebind(writer, lacking(kinds={"retraction"})).retract(retraction_for(revised))
    wrong = stored.dataset_overlap_node(comparison(), title="Wrong")
    wrong.id = node.id
    with pytest.raises(errors.RetractionTargetUnresolvable):
        writer.retract(retraction_for(wrong))
    withdrawal = writer.retract(retraction_for(revised))
    assert writer.retract(retraction_for(withdrawal)).kind == "retraction"
    correction = writer.add(stored.dataset_overlap_node(comparison(relation="disjoint"), title="Correction"))
    assert correction.id != node.id and writer.read_view.holds(node.id)


def _snapshot(writer):
    return (
        tuple(sorted((p.relative_to(writer.root), p.read_bytes()) for p in writer.root.rglob("*.md"))),
        tuple(_recording_port(writer).intents),
    )


@pytest.mark.parametrize("bad", ["move", "keep", "other"])
def test_failed_preflight_leaves_both_copies_and_logs_alone(tmp_path, bad):
    a, b = _writer(tmp_path / "a"), _writer(tmp_path / "b")
    node = _copy(a)
    if bad != "move":
        other = _copy(b)
        writer, broken = (a, node) if bad == "keep" else (b, other)
        broken = broken.model_copy(deep=True)
        broken.relations.pop()
        raw_write(writer.root, broken)
        writer._reconstruct()
    before = _snapshot(a), _snapshot(b)
    with pytest.raises(errors.MalformedRecord):
        if bad == "move":
            relocation.move(a, b, node.id, **MOVE_FIELDS)
        else:
            relocation.consolidate((a, node.id), (b, node.id), **CONSOLIDATE_FIELDS)
    assert before == (_snapshot(a), _snapshot(b))


def test_move_and_consolidate_preserve_issuer_and_pair_reports(tmp_path):
    a, b, c = (_writer(tmp_path / name) for name in "abc")
    node = _copy(a)
    _copy(c)
    for name in "ab":
        b.add(dataset(name))
    moved, first, second = relocation.move(a, b, node.id, **MOVE_FIELDS)
    assert not a.read_view.holds(node.id)
    kept, third, fourth = relocation.consolidate((b, node.id), (c, node.id), **CONSOLIDATE_FIELDS)
    assert not c.read_view.holds(node.id)
    for copy in (moved, kept, b.read_view.get(node.id)):
        assert copy.id == node.id and copy.facets == node.facets
    for left, right, op in ((first, second, "move"), (third, fourth, "consolidate")):
        assert left.operation == right.operation == op
        assert left.event_token == right.event_token
        assert left.entries[0].subject == right.entries[0].subject == node.id


def test_closure_requires_both_endpoints():
    node = stored.dataset_overlap_node(comparison(), title="Overlap")
    a, b = dataset("a"), dataset("b")
    view = FakeView([node, a, b])
    for included in ((), (a.id,), (b.id,), (a.id, b.id)):
        assert closure_missing(view, (node.id, *included)) == tuple(sorted({a.id, b.id} - set(included)))


@pytest.mark.parametrize("fault", ["omitted", "edge", "endpoint", "address", "extra-facet"])
def test_preview_and_publish_refuse_before_intent(tmp_path, monkeypatch, fault):
    s = wrapper_fixture(tmp_path, monkeypatch)
    node = stored.dataset_overlap_node(comparison(), title="Overlap")
    a, b = dataset("a"), dataset("b")
    if fault == "edge":
        node.relations.pop()
    elif fault == "extra-facet":
        node.facets["source"] = {"identifiers": []}
    elif fault == "endpoint":
        b = dataset("c").model_copy(update={"id": b.id})
    elif fault == "address":
        node.id = comparison(pin="f" * 64).id
        node.relations = [r.model_copy(update={"source": node.id}) for r in node.relations]
    view = FakeView([node, a, b])
    s.read.resolve = view.resolve
    s.read.get = view.get
    selected = (node.id, a.id) if fault == "omitted" else (node.id, a.id, b.id)
    monkeypatch.setattr(
        publish, "evaluate_query", lambda *_: SimpleNamespace(complete=True, selected=selected, contributing=(s.a, s.b))
    )

    def preview():
        return publish.publication_preview(s.world, s.resolver, s.view, own_pins=load_manifest(s.writer.root).profile)

    for run in (preview, s.run):
        with pytest.raises(errors.PublicationRefused) as caught:
            run()
        assert caught.value.reason == ("closure-incomplete" if fault == "omitted" else "signature-refused")
        assert caught.value.refs == ((b.id,) if fault == "omitted" else (node.id,))
    assert not s.calls and not list(s.ops.iterdir())


def test_false_target_rejected_on_create_import_and_staging(tmp_path):
    from nodes.core.frontmatter import node_to_markdown

    writer = _writer(tmp_path)
    node = stored.dataset_overlap_node(comparison(), title="Comparison")
    node.relations[0] = node.relations[0].model_copy(update={"target": "run:wrong"})
    with pytest.raises(errors.MalformedRecord):
        writer.add(node)
    with pytest.raises(errors.ImportRefused) as caught:
        _import(writer, [node])
    assert isinstance(caught.value.__cause__, errors.MalformedRecord)
    with pytest.raises(errors.MalformedRecord):
        writer._stage_record(node_to_markdown(node))
    assert not writer.read_view.holds(node.id)


def test_complete_preview_stages_without_dependency_order(tmp_path, monkeypatch):
    s = wrapper_fixture(tmp_path, monkeypatch)
    node = stored.dataset_overlap_node(comparison(actor="original"), title="Overlap")
    records = [node, dataset("a"), dataset("b")]
    selected = tuple(sorted(n.id for n in records))
    view = FakeView(records)
    s.read.resolve = view.resolve
    s.read.get = view.get
    s.read.holders_of = lambda ref: (s.a,)
    s.captures[s.a] = tuple(records)
    monkeypatch.setattr(
        publish, "evaluate_query", lambda *_: SimpleNamespace(complete=True, selected=selected, contributing=(s.a,))
    )
    preview = publish.publication_preview(
        s.world, s.resolver, s.view, own_pins=load_manifest(s.writer.root).profile, own_corpora=frozenset({s.a})
    )
    writer = _writer(tmp_path / "staging")
    assert preview.selected == selected
    for ref, text in preview.records:
        assert writer._stage_record(text).id == ref
    assert stored.dataset_overlap_value(writer.read_view.get(node.id)) == comparison(actor="original")
