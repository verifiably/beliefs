"""The session holdings route and ledgered store registrations."""

from __future__ import annotations

import threading
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest
from nodes.core.errors import ExecutionError
from session_route_fixtures import (
    BOTH,
    DIGEST,
    HOLDINGS,
    STATE,
    STORE_ID,
    FakeSeam,
    TracingLock,
    _holdings,
    _ledger_acts,
    _state_of,
)
from test_operation_writes import proposition
from test_session_writer import CORPUS, make_session

from beliefs.corpus import _operation_lock_for
from beliefs.errors import BuildContended, SessionLedgerFailed, SessionProtocolError, StoreWriteRefused
from beliefs.holdings.boundary import ActContext, delete, move, recheck, tree_write, write
from beliefs.holdings.records import StoreLocator, StoreTreeLocator
from beliefs.holdings.seam import EnsuredObjectsView, ObjectSource, StoreOutcomeView
from beliefs.session import open_ledger_reader


def test_the_ledgered_port_forwards_its_inner_ports_root(tmp_path):
    session, ports = make_session(tmp_path)
    session.claim_invocation("A", "audit", DIGEST)
    scoped = session.scoped(BOTH, "A")
    assert scoped.operation_port().root == ports[-1].root
    session.close_invocation("A", {"done": []})
    session.close()


def _published_pair(seam: FakeSeam) -> tuple[str, str]:
    from nodes.core.frontmatter import node_from_markdown

    ((op,),) = seam.published
    node = node_from_markdown(op.content.decode("utf-8"))  # type: ignore[attr-defined]
    return node.uid, node.id


def test_holdings_context_without_a_store_is_a_protocol_error(tmp_path):
    session, _ = make_session(tmp_path)
    session.claim_invocation("A", "hold", DIGEST)
    with pytest.raises(SessionProtocolError, match="no store"):
        session.scoped(HOLDINGS, "A").holdings_context(instrument="test")


def test_holdings_context_binds_the_session_and_the_scoped_authority(tmp_path):
    seam = FakeSeam(tmp_path / "corpus")
    session, writer, ctx, _ = _holdings(tmp_path, seam)
    assert type(ctx) is ActContext
    assert (ctx.observer_root, ctx.store_root) == (session.corpus_root, tmp_path / "store")
    assert (ctx.observer, ctx.instrument, ctx.actor) == (session.actor, "test", writer.actor)
    assert ctx.authority is writer._authority and ctx.profile is session.profile


def test_a_holdings_write_ledgers_an_act_naming_the_observation(tmp_path):
    seam = FakeSeam(tmp_path / "corpus")
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    write(ctx, StoreLocator(STORE_ID, "p.bin"), b"bytes")
    pair = _published_pair(seam)
    session.close_invocation("A", {"done": [list(pair)]})
    session.close()
    (_stored, act) = open_ledger_reader(session.operations_root, session.session_id).acts()
    ((intent,),) = (seam.intents,)
    assert (act.corpus, act.intent, act.entry, act.record_ids) == (CORPUS, intent, "2" * 64, (pair,))
    assert seam.reached == [
        "corpus_lock",
        "append_intent",
        "store_genesis",
        "corpus_lock",
        "store_write",
        "corpus_lock",
        "publish_fulfilling",
    ]


def test_ledgered_seam_guards_object_placement(tmp_path):
    seam = FakeSeam(tmp_path / "corpus")
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    ctx.seam.store_ensure_objects(tmp_path / "store", ())
    assert seam.reached == ["corpus_lock", "store_ensure_objects"]
    session.close_invocation("A", {"done": []})
    with pytest.raises(SessionProtocolError):
        ctx.seam.store_ensure_objects(tmp_path / "store", ())
    assert seam.reached == ["corpus_lock", "store_ensure_objects"]
    assert not session._ledger.failed


# --- ledgered store registrations ------------------------------------------


def test_each_store_call_ledgers_one_act_on_the_store_chain(tmp_path):
    seam = FakeSeam(tmp_path / "corpus")
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    write(ctx, StoreLocator(STORE_ID, "p.bin"), b"bytes")
    delete(ctx, StoreLocator(STORE_ID, "p.bin"))
    move(ctx, StoreLocator(STORE_ID, "q.bin"), StoreLocator(STORE_ID, "r.bin"))
    write_intent, delete_intent, source_intent, destination_intent = seam.intents
    assert len({write_intent, delete_intent, source_intent, destination_intent}) == 4
    written, deleted, moved = seam.entries
    session.close_invocation("A", {"done": []})
    session.close()
    acts = _ledger_acts(session)
    assert [(act.corpus, act.entry, act.intent, act.record_ids) for act in acts if act.corpus == STORE_ID] == [
        (STORE_ID, written, write_intent, ()),
        (STORE_ID, deleted, delete_intent, ()),
        (STORE_ID, moved, source_intent, ()),
    ]
    # Each store line comes before the corpus line of its act's publication.
    assert [(act.corpus, act.intent) for act in acts] == [
        (STORE_ID, write_intent),
        (CORPUS, write_intent),
        (STORE_ID, delete_intent),
        (CORPUS, delete_intent),
        (STORE_ID, source_intent),
        (CORPUS, source_intent),
        (CORPUS, destination_intent),
    ]


def _two_member_tree(tmp_path: Path):
    """A two-member tree, its member sources laid under `tmp_path`, and its locator."""
    from beliefs.tree import TreeMember, make_tree, tree_digest

    contents = {"a.txt": b"alpha", "d/b.txt": b"beta"}
    sources = {}
    for name, data in contents.items():
        source = tmp_path / "src" / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(data)
        sources[name] = source
    tree = make_tree(
        tuple(TreeMember(name, _state_of(data).content_hash, len(data)) for name, data in contents.items())
    )
    return tree, sources, StoreTreeLocator(STORE_ID, tree_digest(tree).split(":", 1)[1])


def test_a_tree_write_ledgers_the_tree_registration_under_its_one_intent(tmp_path):
    tree, sources, location = _two_member_tree(tmp_path)
    seam = FakeSeam(tmp_path / "corpus")
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    tree_write(ctx, location, tree, sources)
    ((intent,),) = (seam.intents,)
    assert seam.reached.count("store_ensure_objects") == 1
    assert seam.reached.count("store_register_tree") == 1
    acts = session.invocation_acts("A")
    assert [(act.corpus, act.entry, act.intent, act.record_ids) for act in acts] == [
        *((STORE_ID, entry, intent, ()) for entry in seam.entries),
        (CORPUS, "2" * 64, intent, (_published_pair(seam),)),
    ]


def test_a_tree_write_placement_failure_leaves_the_session_live(tmp_path):
    tree, sources, location = _two_member_tree(tmp_path)
    seam = FakeSeam(tmp_path / "corpus", raises=ExecutionError("placement failed", index=None, applied=None))
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    with pytest.raises(ExecutionError, match="placement failed"):
        tree_write(ctx, location, tree, sources)
    assert seam.reached[-1] == "store_ensure_objects"
    assert _ledger_acts(session) == ()
    assert not session._ledger.failed
    session.close_invocation("A", {"done": []})
    session.close()


def test_an_engine_refusal_fails_the_ledger(tmp_path):
    seam = FakeSeam(tmp_path / "corpus", raises=ExecutionError("refused", index=None, applied=0))
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    with pytest.raises(StoreWriteRefused):  # the boundary still reports a routine refusal as one
        write(ctx, StoreLocator(STORE_ID, "p.bin"), b"bytes")
    assert _ledger_acts(session) == ()
    assert session._ledger.failed is True
    with pytest.raises(SessionLedgerFailed):
        session.close_invocation("A", {"done": []})


def test_an_uncertain_store_failure_fails_the_ledger(tmp_path):
    seam = FakeSeam(tmp_path / "corpus", raises=ExecutionError("unproved", index=None, applied=None))
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    with pytest.raises(ExecutionError, match="unproved"):
        write(ctx, StoreLocator(STORE_ID, "p.bin"), b"bytes")
    assert _ledger_acts(session) == ()
    assert session._ledger.failed is True
    with pytest.raises(SessionLedgerFailed):
        session.close_invocation("A", {"done": []})


def test_a_store_argument_refusal_keeps_the_session_live(tmp_path):
    seam = FakeSeam(tmp_path / "corpus", raises=StoreWriteRefused("p.bin", "a malformed path"))
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    with pytest.raises(StoreWriteRefused, match="a malformed path"):
        write(ctx, StoreLocator(STORE_ID, "p.bin"), b"bytes")
    assert session._ledger.failed is False
    assert session.invocation_acts("A") == ()
    seam.raises = None
    write(ctx, StoreLocator(STORE_ID, "p.bin"), b"bytes")
    (entry,) = seam.entries
    assert [(act.corpus, act.entry) for act in session.invocation_acts("A")] == [
        (STORE_ID, entry),
        (CORPUS, "2" * 64),
    ]
    session.close_invocation("A", {"done": []})
    session.close()


def test_a_store_call_on_another_root_is_refused_before_the_store(tmp_path):
    seam = FakeSeam(tmp_path / "corpus")
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    with pytest.raises(SessionProtocolError, match="store root"):
        ctx.seam.store_write(tmp_path / "elsewhere", "p.bin", b"x", "f" * 64)
    assert seam.reached == [] and session._ledger.failed is False
    assert session.invocation_acts("A") == ()


@pytest.mark.parametrize("operation", ["write", "tree-write", "move"])
def test_a_store_act_holds_the_store_roots_operation_lock_through_its_line(tmp_path, monkeypatch, operation):
    lock = TracingLock()
    seam = FakeSeam(tmp_path / "corpus", lock=lock)
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    session._lock = lock  # type: ignore[assignment]
    append = session._ledger.append

    def recording(line):
        seam.events.append(("append", line["line"], line.get("corpus"), lock.held_by_me()))
        append(line)

    monkeypatch.setattr(session._ledger, "append", recording)
    if operation == "write":
        write(ctx, StoreLocator(STORE_ID, "p.bin"), b"bytes")
        expected_store_calls = [("store_write",)]
        expected_observer_locks_before = 1
    elif operation == "tree-write":
        tree, sources, location = _two_member_tree(tmp_path)
        tree_write(ctx, location, tree, sources)
        expected_store_calls = [("store_ensure_objects",), ("store_register_tree",)]
        expected_observer_locks_before = 1
    else:
        move(ctx, StoreLocator(STORE_ID, "p.bin"), StoreLocator(STORE_ID, "q.bin"))
        expected_store_calls = [("store_move",)]
        expected_observer_locks_before = 2

    store = tmp_path / "store"
    store_enters = [i for i, e in enumerate(seam.events) if e == ("corpus_lock-enter", store, True)]
    assert len(store_enters) == len(expected_store_calls)
    for idx, expected_call in zip(store_enters, expected_store_calls, strict=True):
        expected = [("corpus_lock-enter", store, True), expected_call]
        if expected_call != ("store_ensure_objects",):
            expected.append(("append", "act", STORE_ID, True))
        expected.append(("corpus_lock-exit", store))
        assert seam.events[idx : idx + len(expected)] == expected
    # The observer root's lock was taken and released before the store calls: one
    # operation lock at a time.
    before = seam.events[: store_enters[0]]
    observer_enters = [e for e in before if e[:2] == ("corpus_lock-enter", session.corpus_root)]
    observer_exits = [e for e in before if e == ("corpus_lock-exit", session.corpus_root)]
    assert len(observer_enters) == len(observer_exits) == expected_observer_locks_before


def test_a_context_kept_past_its_invocation_reaches_no_member(tmp_path):
    seam = FakeSeam(tmp_path / "corpus")
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    session.close_invocation("A", {"done": []})
    with pytest.raises(SessionProtocolError):
        write(ctx, StoreLocator(STORE_ID, "p.bin"), b"bytes")
    with pytest.raises(SessionProtocolError):
        recheck(ctx, StoreLocator(STORE_ID, "p.bin"))
    assert seam.reached == []


def test_a_close_inside_the_intent_append_is_refused_at_the_genesis_read(tmp_path):
    holder: dict[str, Any] = {}
    seam = FakeSeam(tmp_path / "corpus")
    original = seam.build

    def build():
        built = original()
        inner_append = built.append_intent

        def closing_append(root, payload):
            digest = inner_append(root, payload)
            holder["session"].close_invocation("A", {"done": []})
            return digest

        return replace(built, append_intent=closing_append)

    seam.build = build  # type: ignore[method-assign]
    session, _writer, ctx, _ = _holdings(tmp_path, seam)
    holder["session"] = session
    with pytest.raises(SessionProtocolError):
        write(ctx, StoreLocator(STORE_ID, "p.bin"), b"bytes")
    assert seam.reached == ["corpus_lock", "append_intent"]


def test_lock_order_is_session_then_corpus_everywhere(tmp_path):
    lock = TracingLock()
    seam = FakeSeam(tmp_path / "corpus", lock=lock)
    session, writer, ctx, _ = _holdings(tmp_path, seam, BOTH)
    session._lock = lock  # type: ignore[assignment]
    write(ctx, StoreLocator(STORE_ID, "p.bin"), b"bytes")
    writer.add(proposition("p"))
    assert {outcome for _, outcome in lock.attempts} == {"owned"}
    assert "publish_fulfilling" in seam.reached


def test_a_holdings_write_and_a_corpus_add_on_two_threads_both_complete(tmp_path):
    b_signalled, a_in_publication = threading.Event(), threading.Event()
    lock = TracingLock(on_attempt=lambda name, _outcome: b_signalled.set() if name == "B" else None)

    def on_corpus_lock(entered: int) -> None:
        if entered == 3:  # the intent's lock, the store root's, then the publication's
            a_in_publication.set()
            assert b_signalled.wait(5), "B never attempted the session lock"

    seam = FakeSeam(tmp_path / "corpus", on_corpus_lock=on_corpus_lock)
    session, writer, ctx, _ = _holdings(tmp_path, seam, BOTH)
    session._lock = lock  # type: ignore[assignment]
    failures: list[BaseException] = []

    def run(fn):
        try:
            fn()
        except BaseException as caught:  # noqa: BLE001
            failures.append(caught)

    a = threading.Thread(
        name="A", target=run, args=(lambda: write(ctx, StoreLocator(STORE_ID, "p.bin"), b"bytes"),), daemon=True
    )
    b = threading.Thread(name="B", target=run, args=(lambda: writer.add(proposition("p")),), daemon=True)
    a.start()
    assert a_in_publication.wait(5)
    b.start()
    a.join(5)
    b.join(5)
    assert not a.is_alive() and not b.is_alive(), "deadlock: the lock order is not session then corpus"
    assert failures == []
    assert ("B", "held-by-another") in lock.attempts


def test_ledgered_ensure_locks_the_store_and_writes_no_act(tmp_path, monkeypatch):
    fake = FakeSeam(tmp_path / "corpus")
    root = tmp_path / "store"
    source = ObjectSource(STATE.content_hash, STATE.byte_len, lambda: BytesIO(b"x"))
    reached = []

    def ensure(store, objects):
        with pytest.raises(BuildContended), _operation_lock_for(store).capture():
            pytest.fail("the ensure call did not hold the store lock")
        reached.append((store, objects))
        if fake.raises is not None:
            raise fake.raises
        return EnsuredObjectsView(tuple(obj.digest for obj in objects))

    build = fake.build
    monkeypatch.setattr(fake, "build", lambda: replace(build(), store_ensure_objects=ensure))
    session, _writer, ctx, _ = _holdings(tmp_path, fake)
    with pytest.raises(SessionProtocolError):
        ctx.seam.store_ensure_objects(tmp_path / "wrong", (source,))
    assert reached == []
    assert ctx.seam.store_ensure_objects(root, (source,)).created == (source.digest,)
    fake.raises = OSError("interrupted object placement")
    with pytest.raises(OSError, match="interrupted object placement"):
        ctx.seam.store_ensure_objects(root, (source,))
    assert reached == [(root, (source,)), (root, (source,))]
    assert _ledger_acts(session) == ()
    assert not session._ledger.failed
    session.close_invocation("A", {"done": []})
    session.close()


@pytest.mark.parametrize("case", ["register", "held", "refuse", "error"])
def test_ledgered_tree_registration_is_attributed_and_errors_are_classified(tmp_path, monkeypatch, case):
    fake = FakeSeam(tmp_path / "corpus")
    entry = "b" * 64
    root = tmp_path / "store"

    def register(_root, _tree, _intent):
        if case == "refuse":
            raise StoreWriteRefused("tree", "the record disagrees")
        if case == "error":
            raise OSError("registration outcome uncertain")
        if case == "held":
            return None
        return StoreOutcomeView("tx", (), entry)

    build = fake.build
    monkeypatch.setattr(fake, "build", lambda: replace(build(), store_register_tree=register))
    session, _writer, ctx, _ = _holdings(tmp_path, fake)
    if case == "refuse":
        with pytest.raises(StoreWriteRefused):
            ctx.seam.store_register_tree(root, "a" * 64, "f" * 64)
    elif case == "error":
        with pytest.raises(OSError, match="registration outcome uncertain"):
            ctx.seam.store_register_tree(root, "a" * 64, "f" * 64)
    else:
        outcome = ctx.seam.store_register_tree(root, "a" * 64, "f" * 64)
        if case == "register":
            assert outcome is not None and outcome.entry == entry
        else:
            assert outcome is None
    assert session._ledger.failed is (case == "error")
    assert [(act.corpus, act.entry, act.intent) for act in _ledger_acts(session)] == (
        [(STORE_ID, entry, "f" * 64)] if case == "register" else []
    )
    if not session._ledger.failed:
        session.close_invocation("A", {"done": []})
        session.close()


@pytest.mark.parametrize("phase", ["ensure", "register"])
def test_tree_write_non_writable_store_normalizes_location_and_keeps_session_live(tmp_path, monkeypatch, phase):
    from hashlib import sha256

    from beliefs.tree import OBJECT_PREFIX, TreeMember, make_tree, tree_digest, tree_record_path

    payload = tmp_path / "a.txt"
    payload.write_bytes(b"alpha")
    digest = f"sha256:{sha256(b'alpha').hexdigest()}"
    tree = make_tree((TreeMember("a.txt", digest, len(b"alpha")),))
    tree_hex = tree_digest(tree).split(":", 1)[1]
    location = StoreTreeLocator(STORE_ID, tree_hex)
    detail = "root lifecycle state metadata-less does not grant writability"

    fake = FakeSeam(tmp_path / "corpus")
    build = fake.build

    def ensure(_root, _objects):
        if phase == "ensure":
            raise StoreWriteRefused(f"{OBJECT_PREFIX}/", detail)
        return EnsuredObjectsView(())

    def register(_root, _tree, _intent):
        raise StoreWriteRefused(tree_record_path(tree_hex), detail)

    monkeypatch.setattr(
        fake, "build", lambda: replace(build(), store_ensure_objects=ensure, store_register_tree=register)
    )
    session, _writer, ctx, _ = _holdings(tmp_path, fake)
    with pytest.raises(StoreWriteRefused) as caught:
        tree_write(ctx, location, tree, {"a.txt": payload})
    assert caught.value.location == location.canonical()
    assert caught.value.detail == detail
    assert _ledger_acts(session) == ()
    assert not session._ledger.failed
    session.close_invocation("A", {"done": []})
    session.close()
