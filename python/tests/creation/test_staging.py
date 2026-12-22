import pytest
from authority import FULL
from nodes.core.frontmatter import node_to_markdown
from session_doors_fixture import V2, published_source
from test_publish_intent import intent
from test_session_publish_door import _door_publish, publishing_session

import beliefs.publish as act
from beliefs import root, stored
from beliefs.publication import marker_record


def test_cross_kind_prefix_and_breaker(make_writer, classify, dataset):
    w = make_writer()
    w.add(dataset())
    w.add(stored.run_node("one", title="r", spec="s", produces=[]))
    w.add(dataset(2))
    w.add(dataset(3))
    rows = classify(w)
    assert rows[dataset().id].origin == rows["run:one"].origin == "unestablished"
    assert rows[dataset(2).id].origin == rows[dataset(3).id].origin == "ordinary"


@pytest.mark.parametrize("consistent", [True, False])
def test_staging_prefix_and_marker(make_writer, classify, dataset, consistent):
    w = make_writer(profile=V2)
    x = dataset()
    w._stage_record(node_to_markdown(x))
    assert classify(w)[x.id].origin == "unestablished"
    marker = marker_record(
        intent(), world_id="d" * 32, epoch="f" * 64, selection=(x.id if consistent else dataset(2).id,)
    )
    w._stage_marker(marker)
    rows = classify(w)
    assert {r.origin for r in rows.values()} == ({"publication"} if consistent else {"unestablished"})
    assert rows[x.id].settlement < rows[marker.id].settlement


@pytest.mark.parametrize("refused", [True, False])
def test_publish_source_and_interleaved_direct_add(certified_work, classify, dataset, monkeypatch, refused):
    s = published_source(certified_work)
    session, writer = publishing_session(s)
    source = root.open_corpus(s.written, authority=FULL, profile=V2, coordination_resolver=s.resolver)
    original = act._write_sibling

    def interleave(a, corpus_id, artifact):
        source.add(dataset(88))
        if refused:
            (s.dest / f"{corpus_id}.head-artifact.v1").write_bytes(b"occupied")
        return original(a, corpus_id, artifact)

    monkeypatch.setattr(act, "_write_sibling", interleave)
    try:
        result = _door_publish(writer, s)
        assert isinstance(result, act.PublishRefused if refused else act.Published)
        (line,) = session.invocation_acts("A")
        rows = classify(source)
        assert rows[dataset(88).id].origin == "ordinary"
        linked = [rows[ref] for _, ref in line.record_ids]
        assert len(linked) == (1 if refused else 2)
        assert {r.origin for r in linked} == {"ordinary"} and len({r.settlement for r in linked}) == 1
        session.close_invocation("A", {"done": []})
    finally:
        session.close()


def test_lost_id_cannot_prove_break(make_writer, classify, dataset):
    w = make_writer()
    w.add(dataset(2))
    w.add(dataset(1))
    w.operations.delete(dataset(2).id)
    assert classify(w)[dataset(1).id].origin == "unestablished"
