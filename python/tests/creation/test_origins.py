from dataclasses import replace

import pytest
from authority import FULL
from profiles import BASE
from test_operation_writes import proposition
from test_source_address import A, B

from beliefs import relocation, root, stored
from beliefs.errors import BundleMemberHeld
from beliefs.holdings import boundary
from beliefs.holdings.records import StoreLocator


def test_linked_supersede_direct_add_and_revision(make_writer, classify, dataset):
    w = make_writer()
    first = w.operations.add(proposition("p"))
    w.operations.supersede(proposition("q", "inhibits"), of="proposition:p")
    w.add(dataset())
    w.operations.revise(w.read_view.get("proposition:p").model_copy(update={"title": "renamed"}))
    rows = classify(w)
    assert {r.origin for r in rows.values()} == {"ordinary"}
    assert rows["proposition:p"].registration == first.entry_digest
    assert rows["proposition:p"].settlement < rows["proposition:q"].settlement < rows[dataset().id].settlement


def test_identifier_correction_is_not_a_new_source(make_writer, classify):
    w = make_writer()
    original = stored.source_node(title="paper", identifiers=A)
    w.operations.add(original)
    correction = w.operations.correct_identifier(original.id, B, grounds="checked DOI")
    new = correction.record
    assert new is not None and new.id != original.id
    row = classify(w)[new.id]
    assert row.origin == "unestablished" and row.registration == correction.entry_digest and row.settlement is not None
    assert w.read_view.resolve(original.id) == new.id
    w.operations.correct_identifier(new.id, {**B, "isbn": "9780306406157"}, grounds="checked edition")
    assert classify(w)[new.id] == row


def test_import_payload_and_terminal_report(make_writer, classify, dataset, fields):
    w = make_writer()
    x, y = dataset(), dataset(2)
    w.import_bundle([x, y], **fields)
    rows = classify(w)
    assert len(rows) == 3 and {r.origin for r in rows.values()} == {"import"}
    assert rows[x.id].settlement == rows[y.id].settlement == 5
    report = next(r for r in rows.values() if r.record_id.startswith("act-report:"))
    assert report.settlement == 7
    with pytest.raises(BundleMemberHeld):
        w.import_bundle([x], **fields)
    assert {r.settlement for r in classify(w).values() if r.origin == "import"} == {5, 7, 10}


def test_move_and_identical_consolidation(make_writer, classify, dataset, fields):
    a, b = make_writer("a"), make_writer("b")
    x = dataset()
    a.operations.add(x)
    relocation.move(a, b, x.id, **fields)
    assert [r.origin for r in classify(a).values()] == ["move"]
    rows = classify(b)
    assert sorted((r.settlement, r.origin) for r in rows.values()) == [(5, "move"), (7, "move")]
    a.operations.add(x.model_copy(deep=True))
    assert classify(a)[x.id].origin == "ordinary"
    relocation.consolidate((a, x.id), (b, x.id), rationale="duplicate", **fields)
    row = classify(a)[x.id]
    assert (row.origin, row.registration, row.settlement) == ("consolidation", None, None)
    assert x.id not in classify(b)
    assert all(any(r.origin == "consolidation" and r.settlement for r in classify(w).values()) for w in (a, b))

    def interrupted(t):
        last = t.transitions[-1]
        t.transitions[-1] = replace(last, registration=replace(last.registration, fulfills=None))
        return t

    assert classify(a, interrupted)[x.id].origin == "unestablished"


@pytest.mark.parametrize(
    "fault", ["open", "unknown", "overlap", "late-overlap", "later", "bytes", "tag", "wrong-token"]
)
def test_uncertain_import_does_not_become_ordinary(make_writer, classify, dataset, fields, fault):
    w = make_writer()
    x = dataset()
    w.import_bundle([x], **fields)
    w.operations.add(dataset(2))

    def corrupt(t):
        events = t.transitions
        report = events[2]
        digest = report.registration.fulfills
        offset, intent = t.intents[digest]
        if fault == "open":
            events[2] = replace(report, registration=replace(report.registration, fulfills=None))
        elif fault == "unknown":
            t.intents[digest] = (offset, replace(intent, payload=b"?"))
        elif fault in {"overlap", "late-overlap"}:
            opening = offset if fault == "overlap" else report.index - 1
            t.intents["other"] = (opening, replace(intent, digest="other"))
            return replace(t, intents=dict(sorted(t.intents.items(), key=lambda item: item[1][0])))
        elif fault == "later":
            events.append(replace(report, index=100, registration=replace(report.registration, fulfills=None)))
            t.current[next(iter(report.creations))] = events[-1]
        elif fault == "wrong-token":
            from beliefs.identity import v1

            t.intents[digest] = (
                offset,
                replace(intent, payload=v1.encode({"actor": FULL.actor, "kind": "import", "event_token": "x"})),
            )
        else:
            reg = report.registration
            broken = (
                replace(reg, consumer_tag="unknown")
                if fault == "tag"
                else replace(reg, final=((reg.final[0][0], None),))
            )
            events[2] = replace(report, registration=broken)
            t.current[next(iter(report.creations))] = events[2]
        return t

    rows = classify(w, corrupt)
    assert rows[x.id].origin == "unestablished" and rows[x.id].settlement == 5
    assert rows[dataset(2).id].origin == "ordinary"


def test_open_holdings_is_not_a_transfer(make_writer, certified_work, dataset, classify, monkeypatch):
    w = make_writer()
    store = certified_work / "store"
    store_id = root.init_store_root(store, authority=FULL)
    ctx = boundary.ActContext(w.root, store, "o", "i", FULL, root.holdings_seam(), profile=BASE)
    append = boundary._append

    def interleave(*args, **kwargs):
        result = append(*args, **kwargs)
        w.add(dataset())
        return result

    monkeypatch.setattr(boundary, "_append", interleave)
    boundary.write(ctx, StoreLocator(store_id, "held.bin"), b"abc")
    rows = classify(w)
    assert len(rows) == 2 and all(r.origin == "ordinary" for r in rows.values())


def test_replica_and_writable_fork(make_writer, certified_work, classify, dataset):
    w = make_writer()
    w.operations.add(dataset())
    for state in ("read-only-serviceable", "read-only-unserviceable"):
        row = classify(w, lifecycle=state)[dataset().id]
        assert row.origin == "replica-baseline" and row.settlement is row.registration is None
    fork = certified_work / "fork"
    root.fork_corpus(w.root, fork, authority=FULL)
    child = root.open_corpus(fork, authority=FULL, profile=BASE)
    child.add(dataset(2))
    rows = classify(child)
    assert rows[dataset().id].origin == "fork-baseline" and rows[dataset().id].registration is None
    assert rows[dataset(2).id].origin == "ordinary"


def test_session_creation_and_wrong_tag(certified_work, classify):
    from session_doors_fixture import published_source
    from test_session_publish_door import publishing_session

    from beliefs.permit import RequiredCapabilities

    s = published_source(certified_work)
    session, writer = publishing_session(s, required=RequiredCapabilities.for_kinds({"proposition"}, {}))
    try:
        record = writer.add(proposition("session"))
        session.close_invocation("A", {"done": []})
    finally:
        session.close()
    observer = root.open_corpus(s.written, authority=FULL, profile=s.profile, coordination_resolver=s.resolver)
    assert classify(observer)[record.id].origin == "ordinary"

    def corrupt(t):
        last = t.transitions[-1]
        t.transitions[-1] = replace(last, registration=replace(last.registration, consumer_tag="wrong"))
        return t

    assert classify(observer, corrupt)[record.id].origin == "unestablished"


@pytest.mark.parametrize("shape", ["holdings", "publish"])
def test_unsupported_fulfillment_cannot_establish_order(make_writer, dataset, shape):
    from test_publish_intent import intent

    from beliefs.corpus import ReadView
    from beliefs.creation import CorpusOrder, capture_local
    from beliefs.intents.publish import encode_publish_intent

    w = make_writer()
    payload = (
        boundary.intent_payload(
            location=StoreLocator("1" * 32, "p.bin"), act_kind="write", event_token="tok", actor=FULL.actor
        )
        if shape == "holdings"
        else encode_publish_intent(intent())
    )
    port = root.durable_operation_port(w.root, FULL, profile=BASE)
    digest = port.append_intent(payload)
    port.execute_fulfilling([w._create_op(dataset())], digest)
    (entry,) = capture_local(ReadView.opened_at(w.root)).order.corpora
    assert isinstance(entry, CorpusOrder)
    (row,) = entry.records
    assert row.record_id == dataset().id and row.origin == "unestablished"


def test_nested_intent_keeps_only_independent_command_order(make_writer, dataset):
    from beliefs.corpus import ReadView
    from beliefs.creation import CorpusOrder, capture_local

    w = make_writer()
    port = root.durable_operation_port(w.root, FULL, profile=BASE)
    port.append_intent(b"[" * 1200 + b"0" + b"]" * 1200)
    port.execute([w._create_op(dataset())])
    w.operations.add(dataset(2))
    (entry,) = capture_local(ReadView.opened_at(w.root)).order.corpora
    assert isinstance(entry, CorpusOrder)
    assert {r.record_id: r.origin for r in entry.records} == {
        dataset().id: "unestablished",
        dataset(2).id: "ordinary",
    }
