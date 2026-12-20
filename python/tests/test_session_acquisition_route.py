"""The session acquisition, seal, audit, and recheck routes."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from authority import FULL
from holdings_transport_fixtures import Scripted, scripted_seam
from profiles import BASE, pins_for
from session_route_fixtures import (
    ACQUIRES,
    ACQUIRES_AND_ADDS,
    DIGEST,
    RECHECKS,
    _acquisition_request,
    _durable_session,
    _registrations,
)
from test_operation_writes import proposition
from test_session_writer import make_session

from beliefs import root as science_root
from beliefs.errors import SessionLedgerFailed, SessionProtocolError, StoreWriteRefused
from beliefs.holdings.boundary import write
from beliefs.holdings.records import StoreLocator
from beliefs.permit import RequiredCapabilities
from beliefs.report import PublishedObservation
from beliefs.root import init_corpus_root, init_store_root, init_world_root, open_corpus
from beliefs.session import open_attended_session, open_ledger_reader
from beliefs.world.logmodel import RegisteredEntryView, SettledEntryView, WellFormedView
from beliefs.world.registry import WorldConfig


def test_acquire_through_a_session_ledgers_every_commit(certified_work, tmp_path):
    session = _durable_session(certified_work)
    session.claim_invocation("A", "acquire", DIGEST)
    scoped = session.scoped(ACQUIRES, "A")
    transport, log = scripted_seam({"/a": Scripted(200, {"Content-Length": "1"}, (b"x",))})
    outcome = scoped.acquire(_acquisition_request(), instrument="inst", scratch=tmp_path / "scratch", seam=transport)
    assert outcome.dataset is not None and len(log.requests) == 1
    session.close_invocation("A", {"done": []})
    session.close()
    acts = open_ledger_reader(session.operations_root, session.session_id).acts()
    assert len(acts) == 2  # the look's fulfilling publication and the closing transaction
    assert {pair[1] for act in acts for pair in act.record_ids} >= {outcome.report_ref, outcome.dataset.id}


def test_seal_route_ledgers_its_acts(certified_work, tmp_path):
    from test_holdings_seal import MEMBERS, fetched_log, request_for

    session = _durable_session(certified_work)
    session.claim_invocation("A", "seal-acquisition", DIGEST)
    scoped = session.scoped(ACQUIRES, "A")
    outcome = scoped.seal_acquisition(request_for(tmp_path / "work", MEMBERS, fetched_log(MEMBERS)), instrument="inst")
    assert outcome.dataset is not None
    assert outcome.report.instrument == "inst" and outcome.report.observer == session.actor
    session.close_invocation("A", {"done": []})
    session.close()
    acts = open_ledger_reader(session.operations_root, session.session_id).acts()
    corpus_acts = [act for act in acts if act.corpus == session.corpus_id]
    store_acts = [act for act in acts if act.corpus == scoped.store_id]
    assert len(corpus_acts) == 3  # the log write's publication, the tree write's publication, the closing transaction
    assert len(store_acts) == 2  # the log write and the held-tree registration
    assert len(acts) == len(corpus_acts) + len(store_acts)
    assert {pair[1] for act in acts for pair in act.record_ids} >= {outcome.report_ref, outcome.dataset.id}


# A seal whose process dies mid tree-write: the child seals MEMBERS under invocation A
# and kills itself before the third object, so no close, no ledger failure mark.
_STOPPED_SEAL_CHILD = textwrap.dedent(
    """
    import os
    import signal
    import sys
    from pathlib import Path

    tests, work = sys.argv[1], Path(sys.argv[2])
    sys.path.insert(0, tests)

    from profiles import BASE
    from test_holdings_seal import MEMBERS, fetched_log, request_for

    from dataclasses import replace

    from beliefs import root as kernel
    from beliefs.permit import RequiredCapabilities
    from beliefs.session import open_attended_session
    from beliefs.world.registry import WorldConfig

    seam = kernel.holdings_seam()


    def stopping(root, objects):
        seam.store_ensure_objects(root, objects[:2])
        os.kill(os.getpid(), signal.SIGKILL)


    kernel._HOLDINGS_SEAM = replace(seam, store_ensure_objects=stopping)
    config = WorldConfig(work / "world", "a" * 32, (work / "corpus",))
    session = open_attended_session(
        config, work / "ops", write_root=work / "corpus", profile=BASE, store_root=work / "store"
    )
    session.claim_invocation("A", "seal-acquisition", "d" * 64)
    acquires = RequiredCapabilities.for_kinds(
        {"holdings-observation", "dataset", "act-report"}, {"act-report": "corpus-write"}
    )
    request = request_for(work / "area", MEMBERS, fetched_log(MEMBERS))
    session.scoped(acquires, "A").seal_acquisition(request, instrument="inst")
    """
)


def test_a_killed_attended_seal_is_resealed_from_a_new_session(certified_work):
    from test_holdings_boundary import _intents
    from test_holdings_seal import MEMBERS, fetched_log, reduce, request_for, tree_location, world_over

    corpus_root, store_root, ops = certified_work / "corpus", certified_work / "store", certified_work / "ops"
    init_corpus_root(corpus_root, authority=FULL)
    writer = open_corpus(corpus_root, authority=FULL, profile=BASE)
    writer.adopt_manifest(profile=pins_for(BASE))
    store_id = init_store_root(store_root, authority=FULL)
    home = certified_work / "child-home"
    home.mkdir()
    child = subprocess.run(
        [sys.executable, "-c", _STOPPED_SEAL_CHILD, str(Path(__file__).parent), str(certified_work)],
        env={"PATH": os.environ["PATH"], "HOME": str(home)},
        cwd=str(home),
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )
    assert child.returncode == -signal.SIGKILL, child.stderr
    assert (
        len([path for path in (store_root / "objects").rglob("*") if path.is_file()]) == 2
    )  # the two placed before the kill

    location = tree_location(store_id, MEMBERS)
    world, binding = world_over(certified_work / "reduction", corpus_root)
    reduced = reduce(world, binding, writer)
    assert reduced.blocked == [{"location": location.canonical(), "reasons": ["unsettled"], "heads": []}]

    config = WorldConfig(certified_work / "world", "a" * 32, (corpus_root,))
    session = open_attended_session(config, ops, write_root=corpus_root, profile=BASE, store_root=store_root)
    stopped_codes = ["session-outcome-unknown", "session-outcome-unknown", "session-unclosed"]
    assert (
        sorted(finding.code for finding in session.findings) == stopped_codes
    )  # the acquisition and tree-write intents
    assert {finding.severity for finding in session.findings} == {"warning"}
    (unclosed,) = [finding for finding in session.findings if finding.code == "session-unclosed"]
    assert unclosed.detail == "open_invocations=['A']"
    unknown = [finding for finding in session.findings if finding.code == "session-outcome-unknown"]
    assert {finding.detail for finding in unknown} == {f"session={unclosed.ref} invocations=['A']"}
    kinds = {entry.digest: json.loads(entry.payload).get("kind") for entry in _intents(corpus_root)}
    assert sorted(kinds[finding.ref] for finding in unknown) == ["acquisition", "tree-write"]

    session.claim_invocation("B", "seal-acquisition", DIGEST)
    scoped = session.scoped(ACQUIRES, "B")
    request = request_for(certified_work / "area", MEMBERS, fetched_log(MEMBERS))
    outcome = scoped.seal_acquisition(
        request, instrument="inst", standing=reduced.standing, unsettled=reduced.unsettled
    )
    assert outcome.dataset is not None
    session.close_invocation("B", {"done": []})
    session.close()

    after = reduce(world, binding, writer)
    assert after.blocked == []
    assert [head["outcome"] for head in after.active if head["location"] == location.canonical()] == [
        {"finding": "found", "digest": location.digest()}
    ]
    store_acts = [act for act in open_ledger_reader(ops, session.session_id).acts() if act.corpus == scoped.store_id]
    assert len(store_acts) == 2  # the log again and the held-tree registration
    stopped = open_ledger_reader(ops, unclosed.ref)
    assert not stopped.closed and list(stopped.open_invocations) == ["A"]
    again = open_attended_session(config, ops, write_root=corpus_root, profile=BASE, store_root=store_root)
    assert sorted(finding.code for finding in again.findings) == stopped_codes  # nothing closes a stopped ledger
    again.close()


AUDITS = RequiredCapabilities.for_kinds({"act-report"}, {"act-report": "corpus-write"})


def test_audit_through_a_session_ledgers_its_one_commit_and_names_the_session_actor(certified_work):
    from beliefs.audit import NO_EVIDENCE

    session = _durable_session(certified_work)
    session.claim_invocation("A", "audit", DIGEST)
    scoped = session.scoped(AUDITS, "A")
    outcome = scoped.audit(instrument="inst", evidence=NO_EVIDENCE)
    assert outcome.report.observer == session.actor and outcome.report.actor == session.actor
    session.close_invocation("A", {"done": []})
    session.close()
    acts = open_ledger_reader(session.operations_root, session.session_id).acts()
    assert len(acts) == 1
    assert {pair[1] for act in acts for pair in act.record_ids} == {outcome.report_ref}


def test_recheck_through_a_session_ledgers_every_commit(certified_work):
    session = _durable_session(certified_work)
    session.claim_invocation("A", "recheck", DIGEST)
    scoped = session.scoped(RECHECKS, "A")
    ctx = scoped.holdings_context(instrument="inst")
    location = StoreLocator(scoped.store_id, "a.bin")
    write(ctx, location, b"alpha")
    outcome = scoped.recheck((location,), instrument="inst")
    assert outcome.report.observer == session.actor
    session.close_invocation("A", {"done": []})
    session.close()
    acts = open_ledger_reader(session.operations_root, session.session_id).acts()
    # The write's store registration and its publication, the re-check's publication, the closing transaction.
    assert [act.corpus for act in acts] == [scoped.store_id, session.corpus_id, session.corpus_id, session.corpus_id]
    stored, published = acts[0], acts[1]
    assert session.store_root is not None
    assert [entry.digest for entry in _registrations(session.store_root)] == [stored.entry]
    assert (stored.intent, stored.record_ids) == (published.intent, ())
    assert isinstance(outcome.entries[0].outcome, PublishedObservation)
    assert {pair[1] for act in acts for pair in act.record_ids} >= {outcome.report_ref, outcome.entries[0].outcome.ref}


def test_an_effect_time_rollback_fails_the_ledger_and_leaves_its_registration(certified_work, monkeypatch):
    """The engine registers before it applies effects; an effect that meets drift
    rolls back and settles the registration as not committed. A routine refusal
    therefore does not prove nothing registered, so the session ledger fails."""
    from atoms.coordinator import execute as engine_execute
    from atoms.coordinator.effects.common import EffectMismatch

    session = _durable_session(certified_work)
    session.claim_invocation("A", "write", DIGEST)
    scoped = session.scoped(RECHECKS, "A")
    ctx = scoped.holdings_context(instrument="inst")
    store_root = session.store_root
    assert store_root is not None
    before = science_root.log_seam().inspect_detached(store_root)
    assert type(before) is WellFormedView
    real = engine_execute._apply_effect
    calls: list[object] = []

    def mismatching(lease, approved, table, effect):
        calls.append(effect)
        if len(calls) == 1:
            raise EffectMismatch("create", "op-0")
        return real(lease, approved, table, effect)

    monkeypatch.setattr(engine_execute, "_apply_effect", mismatching)
    with pytest.raises(StoreWriteRefused):
        write(ctx, StoreLocator(scoped.store_id, "a.bin"), b"alpha")
    assert len(calls) == 1
    after = science_root.log_seam().inspect_detached(store_root)
    assert type(after) is WellFormedView
    added = after.entries[len(before.entries) :]
    (registered,) = [entry for entry in added if type(entry) is RegisteredEntryView]
    (settled,) = [entry for entry in added if type(entry) is SettledEntryView]
    assert (settled.registration, settled.committed) == (registered.digest, False)
    assert len(added) == 2
    assert open_ledger_reader(session.operations_root, session.session_id).acts() == ()
    assert session._ledger.failed is True
    with pytest.raises(SessionLedgerFailed):
        session.close_invocation("A", {"done": []})


def test_a_store_write_against_a_non_writable_store_root_keeps_the_session_live(certified_work):
    """A store root whose lifecycle state does not grant writability is refused
    before anything reaches the engine: no store registration is appended, the
    act raises `StoreWriteRefused` with the canonical locator, and the session
    stays live so the invocation and session can close cleanly."""
    from beliefs.world.anchors import StoreSubject
    from beliefs.world.verify import ArtifactCarrier, ObserverSet

    corpus_root, source_store, replica = (
        certified_work / "corpus",
        certified_work / "source-store",
        certified_work / "replica-store",
    )
    init_corpus_root(corpus_root, authority=FULL)
    open_corpus(corpus_root, authority=FULL, profile=BASE).adopt_manifest(profile=pins_for(BASE))
    store_id = init_store_root(source_store, authority=FULL)
    config = WorldConfig(certified_work / "world", "a" * 32, (corpus_root,))
    init_world_root(config, authority=FULL)
    world = science_root.open_world(config, authority=FULL)
    science_root.anchor_heads(world, frozenset(), store_roots=((store_id, source_store),))
    subject = StoreSubject(store_id)
    artifact = science_root.export_head_artifact(world, subject, store_root=source_store)
    science_root.replicate_root(source_store, replica, authority=FULL)
    science_root.restore_root(replica, subject, ObserverSet((ArtifactCarrier.from_bytes(artifact),)), authority=FULL)
    assert science_root.read_lifecycle_state(replica) is science_root.LifecycleState.READ_ONLY_SERVICEABLE
    before = science_root.log_seam().inspect_detached(replica)
    assert type(before) is WellFormedView

    session = open_attended_session(
        config, certified_work / "ops", write_root=corpus_root, profile=BASE, store_root=replica
    )
    session.claim_invocation("A", "write", DIGEST)
    scoped = session.scoped(RECHECKS, "A")
    ctx = scoped.holdings_context(instrument="inst")
    location = StoreLocator(scoped.store_id, "a.bin")

    with pytest.raises(StoreWriteRefused) as caught:
        write(ctx, location, b"alpha")
    assert caught.value.location == location.canonical()
    assert "does not grant writability" in caught.value.detail
    assert science_root.log_seam().inspect_detached(replica) == before
    assert session.invocation_acts("A") == ()
    assert session._ledger.failed is False
    session.close_invocation("A", {"done": []})
    session.close()


def test_a_store_less_session_audits_and_cannot_recheck(certified_work):
    from beliefs.audit import NO_EVIDENCE

    corpus_root = certified_work / "corpus"
    init_corpus_root(corpus_root, authority=FULL)
    open_corpus(corpus_root, authority=FULL, profile=BASE).adopt_manifest(profile=pins_for(BASE))
    config = WorldConfig(certified_work / "world", "a" * 32, (corpus_root,))
    session = open_attended_session(config, certified_work / "ops", write_root=corpus_root, profile=BASE)
    session.claim_invocation("A", "audit", DIGEST)
    scoped = session.scoped(RECHECKS, "A")
    assert scoped.audit(instrument="inst", evidence=NO_EVIDENCE).entries == ()
    with pytest.raises(SessionProtocolError, match="no store root"):
        scoped.recheck((StoreLocator("a" * 32, "a.bin"),), instrument="inst")
    session.close_invocation("A", {"done": []})
    session.close()


def test_the_routes_refuse_after_the_invocation_closes(certified_work):
    from beliefs.audit import NO_EVIDENCE

    session = _durable_session(certified_work)
    session.claim_invocation("A", "audit", DIGEST)
    scoped = session.scoped(RECHECKS, "A")
    session.close_invocation("A", {"done": []})
    with pytest.raises(SessionProtocolError):
        scoped.audit(instrument="inst", evidence=NO_EVIDENCE)
    with pytest.raises(SessionProtocolError):
        scoped.recheck((StoreLocator(scoped.store_id, "a.bin"),), instrument="inst")
    session.close()


def test_the_close_takes_the_session_lock_before_the_root_lock_and_a_concurrent_act_completes(
    certified_work, tmp_path, monkeypatch
):
    """Session, then root, is the only order `_act` takes; the close takes the same
    one, and holds neither around the request — so an act on another thread
    completes while the acquisition is open, and the close never waits on a
    thread that waits on it."""
    from beliefs import corpus as corpus_module

    session = _durable_session(certified_work)
    session.claim_invocation("A", "acquire", DIGEST)
    scoped = session.scoped(ACQUIRES_AND_ADDS, "A")
    owned: list[bool] = []
    real_enter = corpus_module._SettlingHold.__enter__

    def probing(self):
        owned.append(session._lock._is_owned())  # type: ignore[attr-defined]
        return real_enter(self)

    monkeypatch.setattr(corpus_module._SettlingHold, "__enter__", probing)
    transport, _ = scripted_seam({"/a": Scripted(200, {"Content-Length": "1"}, (b"x",))})
    opened, added = threading.Event(), threading.Event()

    def gated_connect(approved, timeout):
        opened.set()  # the operation intent is open and the request is about to go out
        assert added.wait(30), "the concurrent add did not complete while the request was open"
        return transport.connect(approved, timeout)

    def add_while_open():
        assert opened.wait(30)
        scoped.add(proposition("p"))
        added.set()

    partner = threading.Thread(target=add_while_open, daemon=True)
    partner.start()
    outcome = scoped.acquire(
        _acquisition_request(),
        instrument="inst",
        scratch=tmp_path / "scratch",
        seam=replace(transport, connect=gated_connect),
    )
    partner.join(30)
    assert not partner.is_alive() and outcome.dataset is not None
    assert owned and all(owned)  # every root-lock entry under the session saw the session lock owned first
    session.close_invocation("A", {"done": []})
    session.close()
    assert (
        len(open_ledger_reader(session.operations_root, session.session_id).acts()) == 3
    )  # the add, the look, the close


@pytest.mark.parametrize("advance", [False, True], ids=["closed", "advanced"])
def test_closing_an_acquisition_refuses_a_non_current_invocation_before_step_four(
    certified_work, tmp_path, monkeypatch, advance
):
    """Closing (or advancing) the invocation before step 4 makes `_closing_hold`
    refuse with `SessionProtocolError` before `writer._operation`,
    `writer._reconstruct()`, or `writer._refuse_acquired_dataset()` run — even
    though `LedgeredPort.execute_fulfilling` would also refuse at the end of
    step 4."""
    from beliefs import corpus as corpus_module
    from beliefs.holdings import acquire as acquire_module

    session = _durable_session(certified_work)
    session.claim_invocation("A", "acquire", DIGEST)
    scoped = session.scoped(ACQUIRES, "A")
    transport, _ = scripted_seam({"/a": Scripted(200, {"Content-Length": "1"}, (b"x",))})

    after_look = False
    step4_calls: list[str] = []
    real_look = acquire_module.look
    real_enter = corpus_module._SettlingHold.__enter__
    real_reconstruct = corpus_module.CorpusWriter._reconstruct
    real_refuse = corpus_module.CorpusWriter._refuse_acquired_dataset

    def close_after_look(*args, **kwargs):
        nonlocal after_look
        result = real_look(*args, **kwargs)
        # Step 2 opened the intent and step 3 published the look while A was current;
        # now make A non-current right before step 4 enters `_closing_hold`.
        session.close_invocation("A", {"done": []})
        if advance:
            session.claim_invocation("B", "acquire", DIGEST)
        after_look = True
        return result

    def spy_enter(self):
        if after_look:
            step4_calls.append("_operation")
        return real_enter(self)

    def spy_reconstruct(self):
        if after_look:
            step4_calls.append("_reconstruct")
        return real_reconstruct(self)

    def spy_refuse(self, dataset, report_node):
        if after_look:
            step4_calls.append("_refuse_acquired_dataset")
        return real_refuse(self, dataset, report_node)

    monkeypatch.setattr(acquire_module, "look", close_after_look)
    monkeypatch.setattr(corpus_module._SettlingHold, "__enter__", spy_enter)
    monkeypatch.setattr(corpus_module.CorpusWriter, "_reconstruct", spy_reconstruct)
    monkeypatch.setattr(corpus_module.CorpusWriter, "_refuse_acquired_dataset", spy_refuse)

    try:
        with pytest.raises(SessionProtocolError):
            scoped.acquire(
                _acquisition_request(),
                instrument="inst",
                scratch=tmp_path / "scratch",
                seam=transport,
            )
        assert after_look
        assert step4_calls == []
        if advance:
            session.close_invocation("B", {"done": []})
    finally:
        session.close()
    assert len(open_ledger_reader(session.operations_root, session.session_id).acts()) == 1  # only step 3's look


def test_acquire_on_a_store_less_session_refuses_before_any_intent(tmp_path):
    session, ports = make_session(tmp_path)
    session.claim_invocation("A", "acquire", DIGEST)
    scoped = session.scoped(ACQUIRES, "A")
    transport, log = scripted_seam({})
    with pytest.raises(SessionProtocolError, match="no store"):
        scoped.acquire(_acquisition_request(), instrument="inst", scratch=tmp_path / "scratch", seam=transport)
    assert ports[-1].calls == [] and log.requests == []
