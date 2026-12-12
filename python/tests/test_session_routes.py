"""The invocation-scoped run and holdings routes."""

from __future__ import annotations

import errno
import json
import os
import signal
import subprocess
import sys
import textwrap
import threading
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from hashlib import sha256
from pathlib import Path
from typing import Any

import pytest
from authority import FULL
from fixtures_cut3 import (
    DATA_ADDRESS,
    MEMORY_PORT,
    freeze_context,
    run_assessment,
    run_production,
    spec_draft,
    spec_rules,
)
from holdings_transport_fixtures import Scripted, scripted_seam
from nodes.core.errors import ExecutionError
from nodes.core.frontmatter import node_from_markdown, node_to_markdown
from nodes.core.write_plan import CreateOp, DeleteOp
from profiles import BASE, pins_for
from test_boundary import _assessment
from test_operation_writes import proposition
from test_session_writer import CORPUS, DIGEST, make_session

import beliefs.boundary as boundary_module
from beliefs import root as science_root
from beliefs.boundary import RunMinted, RunRefused
from beliefs.confinement import DEVICES, host_prerequisites
from beliefs.corpus import _operation_lock_for
from beliefs.errors import (
    ConfinementUnavailable,
    SessionLedgerFailed,
    SessionProtocolError,
    SessionRefused,
    StoreWriteRefused,
)
from beliefs.holdings.acquire import AcquisitionRequest, ResourceRequest
from beliefs.holdings.boundary import ActContext, delete, move, recheck, tree_write, write
from beliefs.holdings.records import StoreLocator, StoreTreeLocator, url_locator
from beliefs.holdings.seam import (
    AbsentStateView,
    EnsuredObjectsView,
    FileStateView,
    PathObservedView,
    StoreActSeam,
    StoreOutcomeView,
)
from beliefs.holdings.transport import RetrievalBounds
from beliefs.permit import RequiredCapabilities, WritePermit
from beliefs.recipe import CONFINED_POLICY, MINIMAL_POLICY, RecipeInput
from beliefs.report import PublishedObservation
from beliefs.root import init_corpus_root, init_store_root, init_world_root, open_corpus
from beliefs.runrecord import GuardedCommit
from beliefs.session import open_attended_session, open_ledger_reader, open_run_session, reconcile_sessions
from beliefs.session.routes import LedgeredPort, plan_records, run_staging_of
from beliefs.spec import SpecInput, freeze
from beliefs.world.logmodel import RegisteredEntryView, SettledEntryView, WellFormedView
from beliefs.world.registry import WorldConfig

RUNS = RequiredCapabilities.for_kinds({"run", "dataset", "act-report"}, {"run": "run", "act-report": "run"})
INTENT = "1" * 64


class TracingLock:
    """A re-entrant lock that reports attempts blocked by another thread."""

    def __init__(self, on_attempt=None) -> None:
        self._inner = threading.RLock()
        self._holder: int | None = None
        self._depth = 0
        self.attempts: list[tuple[str, str]] = []
        self._on_attempt = on_attempt

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        name = threading.current_thread().name
        if self._inner.acquire(blocking=False):
            outcome = "owned"
        else:
            outcome = "held-by-another"
        self.attempts.append((name, outcome))
        if self._on_attempt is not None:
            self._on_attempt(name, outcome)
        if outcome == "held-by-another" and not self._inner.acquire(blocking, timeout):
            return False
        self._holder = threading.get_ident()
        self._depth += 1
        return True

    def release(self) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._holder = None
        self._inner.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()

    def held_by_me(self) -> bool:
        return self._holder == threading.get_ident()


def _plan(*nodes) -> tuple[CreateOp, ...]:
    return tuple(CreateOp(f"{n.kind}/{n.id.split(':', 1)[1]}.md", node_to_markdown(n).encode()) for n in nodes)


def test_plan_records_reads_uid_and_id_from_each_create(tmp_path):
    a, b = proposition("one"), proposition("two")
    assert plan_records(_plan(a, b)) == ((a.uid, a.id), (b.uid, b.id))


def test_plan_records_refuses_any_other_op():
    with pytest.raises(SessionProtocolError, match="creates only"):
        plan_records((DeleteOp("x.md", expected_digest="a" * 64),))


def _run_port(tmp_path: Path):
    session, ports = make_session(tmp_path)
    session.claim_invocation("A", "run", DIGEST)
    writer = session.scoped(RUNS, "A")
    return session, writer, writer.operation_port(), ports[-1]


def test_execute_fulfilling_ledgers_an_act_with_the_plan_records(tmp_path):
    session, _writer, port, inner = _run_port(tmp_path)
    node = proposition("p")
    fulfills = port.append_intent(b"intent")
    entry = port.execute_fulfilling(_plan(node), fulfills)
    session.close_invocation("A", {"done": [[node.uid, node.id]]})
    session.close()

    (act,) = open_ledger_reader(session.operations_root, session.session_id).acts()
    assert (act.intent, act.entry, act.record_ids) == (fulfills, entry, ((node.uid, node.id),))
    assert [kind for kind, _ in inner.calls] == ["append_intent", "execute_fulfilling"]


def test_execute_is_refused_before_the_inner_port(tmp_path):
    _session, _writer, port, inner = _run_port(tmp_path)
    with pytest.raises(SessionProtocolError, match="fulfilling"):
        port.execute(_plan(proposition("p")))
    assert inner.calls == []


# --- the guarded ledgered commit ----------


def test_the_guarded_form_ledgers_the_primary_plan_when_the_guard_passes(tmp_path):
    session, _writer, port, inner = _run_port(tmp_path)
    node = proposition("p")
    fulfills = port.append_intent(b"intent")
    commit = port.execute_fulfilling_guarded(_plan(node), fulfills, guard=lambda _v: None, fallback=lambda _r: ())
    assert type(commit) is GuardedCommit
    (act,) = session.invocation_acts("A")
    assert commit.reason is None
    assert (act.intent, act.entry, act.record_ids) == (fulfills, commit.entry, ((node.uid, node.id),))
    assert inner.calls[-1] == ("execute_fulfilling", (_plan(node), fulfills))


def test_the_guarded_form_ledgers_the_fallback_plan_when_the_guard_refuses(tmp_path):
    session, _writer, port, inner = _run_port(tmp_path)
    node, other = proposition("p"), proposition("q")
    fulfills = port.append_intent(b"intent")
    reasons: list[str] = []

    def fallback(reason: str):
        reasons.append(reason)
        return _plan(other)

    commit = port.execute_fulfilling_guarded(_plan(node), fulfills, guard=lambda _v: "stale", fallback=fallback)
    (act,) = session.invocation_acts("A")
    assert commit.reason == "stale" and reasons == ["stale"]
    assert (act.intent, act.entry, act.record_ids) == (fulfills, commit.entry, ((other.uid, other.id),))
    assert inner.calls[-1] == ("execute_fulfilling", (_plan(other), fulfills))


def test_a_non_current_invocation_refuses_the_guarded_form_before_the_inner_port(tmp_path):
    session, _writer, port, inner = _run_port(tmp_path)
    session.close_invocation("A", {"done": []})
    guarded: list[object] = []
    with pytest.raises(SessionProtocolError, match="current invocation"):
        port.execute_fulfilling_guarded(
            _plan(proposition("p")), INTENT, guard=lambda view: guarded.append(view), fallback=lambda _r: ()
        )
    assert inner.calls == [] and guarded == []
    assert session.invocation_acts("A") == ()


def test_a_non_create_primary_plan_is_refused_before_the_inner_port(tmp_path):
    session, _writer, port, inner = _run_port(tmp_path)
    guarded: list[object] = []
    with pytest.raises(SessionProtocolError, match="creates only"):
        port.execute_fulfilling_guarded(
            (DeleteOp("x.md", expected_digest="a" * 64),),
            INTENT,
            guard=lambda view: guarded.append(view),
            fallback=lambda _r: (),
        )
    assert inner.calls == [] and guarded == []
    assert session.invocation_acts("A") == () and session.current_invocation == "A"


def test_a_non_create_fallback_plan_is_refused_before_it_commits(tmp_path):
    session, _writer, port, inner = _run_port(tmp_path)
    fulfills = port.append_intent(b"intent")
    with pytest.raises(SessionProtocolError, match="creates only"):
        port.execute_fulfilling_guarded(
            _plan(proposition("p")),
            fulfills,
            guard=lambda _v: "r",
            fallback=lambda _r: [DeleteOp("x.md", expected_digest="a" * 64)],
        )
    assert "execute_fulfilling" not in [kind for kind, _ in inner.calls]
    assert session.invocation_acts("A") == () and session.current_invocation == "A"


def test_a_raising_guard_commits_and_ledgers_nothing(tmp_path):
    session, _writer, port, inner = _run_port(tmp_path)
    fulfills = port.append_intent(b"intent")

    def guard(_view):
        raise RuntimeError("the guard failed")

    with pytest.raises(RuntimeError, match="the guard failed"):
        port.execute_fulfilling_guarded(_plan(proposition("p")), fulfills, guard=guard, fallback=lambda _r: ())
    assert "execute_fulfilling" not in [kind for kind, _ in inner.calls]
    assert session.invocation_acts("A") == () and session.current_invocation == "A"


def durable_session(work: Path):
    """A durable attended session over one adopted corpus root, invocation "A"
    claimed and scoped to RUNS, and its ledgered operation port."""
    root = work / "corpus"
    init_corpus_root(root, authority=FULL)
    open_corpus(root, authority=FULL, profile=BASE).adopt_manifest(profile=pins_for(BASE))
    config = WorldConfig(work / "world", "e" * 32, (root,))
    init_world_root(config, authority=FULL)
    session = open_attended_session(config, work / "ops", write_root=root, profile=BASE, mounts={root: BASE})
    session.claim_invocation("A", "run", DIGEST)
    writer = session.scoped(RUNS, "A")
    return session, writer, writer.operation_port()


def _registrations(root: Path) -> list[RegisteredEntryView]:
    view = science_root.log_seam().inspect_detached(root)
    assert type(view) is WellFormedView
    return [entry for entry in view.entries if type(entry) is RegisteredEntryView]


def _registered(root: Path, fulfills: str) -> list[RegisteredEntryView]:
    return [entry for entry in _registrations(root) if entry.fulfills == fulfills]


def _record_path(root: Path, node) -> Path:
    return root / node.kind / f"{node.id.split(':', 1)[1]}.md"


def test_a_production_run_through_the_session_port_commits_and_ledgers(certified_work):
    session, _writer, port = durable_session(certified_work)
    root = session.corpus_root
    result = run_production(certified_work / "work", port=port)
    assert type(result) is RunMinted
    registrations = [entry for entry in _registrations(root) if entry.fulfills is not None]
    (act,) = session.invocation_acts("A")
    assert [(r.digest, r.fulfills) for r in registrations] == [(act.entry, act.intent)]
    from nodes.core.paths import path_for_node_id

    from beliefs.production import mint_dataset

    run_node = node_from_markdown((root / "run" / f"{result.run.address()}.md").read_text())
    minted = mint_dataset(result.run, existing_bases={})
    dataset_node = node_from_markdown((root / path_for_node_id(minted.address)).read_text())
    assert act.record_ids == ((run_node.uid, run_node.id), (dataset_node.uid, dataset_node.id))
    session.close_invocation("A", {"done": [list(pair) for pair in act.record_ids]})
    session.close()
    config = WorldConfig(certified_work / "world", "e" * 32, (root,))
    assert reconcile_sessions(config, certified_work / "ops") == ()


def test_the_ledgered_guarded_commit_over_the_durable_port_ledgers_the_primary_plan(certified_work):
    session, _writer, port = durable_session(certified_work)
    root = session.corpus_root
    node = proposition("p")
    fulfills = port.append_intent(b"intent")
    commit = port.execute_fulfilling_guarded(_plan(node), fulfills, guard=lambda _v: None, fallback=lambda _r: ())
    assert [entry.digest for entry in _registered(root, fulfills)] == [commit.entry] and commit.reason is None
    (act,) = session.invocation_acts("A")
    assert (act.entry, act.intent, act.record_ids) == (commit.entry, fulfills, ((node.uid, node.id),))
    assert _record_path(root, node).exists()


def test_the_ledgered_guarded_commit_over_the_durable_port_ledgers_the_fallback_plan(certified_work):
    session, _writer, port = durable_session(certified_work)
    root = session.corpus_root
    node, other = proposition("p"), proposition("q")
    fulfills = port.append_intent(b"intent")
    commit = port.execute_fulfilling_guarded(
        _plan(node), fulfills, guard=lambda _v: "stale", fallback=lambda _r: _plan(other)
    )
    assert [entry.digest for entry in _registered(root, fulfills)] == [commit.entry] and commit.reason == "stale"
    (act,) = session.invocation_acts("A")
    assert (act.entry, act.intent, act.record_ids) == (commit.entry, fulfills, ((other.uid, other.id),))
    assert _record_path(root, other).exists() and not _record_path(root, node).exists()


def test_an_invalid_fallback_over_the_durable_port_commits_registers_and_ledgers_nothing(certified_work):
    session, _writer, port = durable_session(certified_work)
    root = session.corpus_root
    node = proposition("p")
    fulfills = port.append_intent(b"intent")
    with pytest.raises(SessionProtocolError, match="creates only"):
        port.execute_fulfilling_guarded(
            _plan(node),
            fulfills,
            guard=lambda _v: "stale",
            fallback=lambda _r: [DeleteOp(f"{node.kind}/x.md", expected_digest="a" * 64)],
        )
    assert _registered(root, fulfills) == []
    assert not _record_path(root, node).exists() and not (root / node.kind / "x.md").exists()
    assert session.invocation_acts("A") == () and session.current_invocation == "A"


def test_a_non_create_plan_is_refused_before_the_inner_port(tmp_path):
    _session, _writer, port, inner = _run_port(tmp_path)
    with pytest.raises(SessionProtocolError, match="creates only"):
        port.execute_fulfilling((DeleteOp("x.md", expected_digest="a" * 64),), INTENT)
    assert inner.calls == []


def test_a_closed_invocation_refuses_both_port_steps(tmp_path):
    session, _writer, port, inner = _run_port(tmp_path)
    session.close_invocation("A", {"done": []})
    with pytest.raises(SessionProtocolError):
        port.append_intent(b"intent")
    with pytest.raises(SessionProtocolError):
        port.execute_fulfilling(_plan(proposition("p")), INTENT)
    assert inner.calls == []


def test_close_waits_while_append_intent_holds_the_session_lock(tmp_path, monkeypatch):
    session, _writer, port, inner = _run_port(tmp_path)
    appending, release, close_waiting = threading.Event(), threading.Event(), threading.Event()
    order: list[str] = []

    def on_attempt(name: str, outcome: str) -> None:
        if name == "close" and outcome == "held-by-another":
            close_waiting.set()

    monkeypatch.setattr(session, "_lock", TracingLock(on_attempt))
    append_intent = inner.append_intent

    def blocking_append(payload: bytes) -> str:
        appending.set()
        assert release.wait(10)
        digest = append_intent(payload)
        order.append("append")
        return digest

    monkeypatch.setattr(inner, "append_intent", blocking_append)

    def append() -> None:
        port.append_intent(b"intent")

    def close() -> None:
        assert appending.wait(10)
        session.close_invocation("A", {"done": []})
        order.append("close")

    appender = threading.Thread(target=append, name="append")
    closer = threading.Thread(target=close, name="close")
    appender.start()
    assert appending.wait(10)
    closer.start()
    assert close_waiting.wait(10)
    assert closer.is_alive()
    release.set()
    appender.join(10)
    closer.join(10)

    assert not appender.is_alive() and not closer.is_alive()
    assert order == ["append", "close"]


def test_the_port_carries_the_scoped_authority_and_profile(tmp_path):
    _session, writer, port, inner = _run_port(tmp_path)
    assert port.authority is inner.authority
    assert port.authority.actor == writer.actor
    assert port.profile is inner.profile


def test_a_permit_below_run_is_refused_by_the_boundary_before_any_intent(tmp_path):
    session, ports = make_session(tmp_path)
    session.claim_invocation("A", "run", DIGEST)
    port = session.scoped(RequiredCapabilities.for_kinds({"proposition"}, {}), "A").operation_port()
    refused = run_assessment(tmp_path, port=port)
    assert isinstance(refused, RunRefused) and refused.reason == "permit-exceeded"
    assert refused.report is None and refused.intent is None and refused.registration is None
    assert ports[-1].calls == []


def _acquisition_spec():
    return freeze(
        spec_draft(input_roles=(SpecInput(role="observes", dataset="accession:GSE00001", mode="observation"),)),
        held_rules=spec_rules(),
        **freeze_context(),
    )


def _non_dataset_spec():
    return freeze(
        spec_draft(input_roles=(SpecInput(role="observes", dataset="proposition:p", mode="observation"),)),
        held_rules=spec_rules(),
        **freeze_context(),
    )


def _transforms(dataset: str) -> tuple[RecipeInput, ...]:
    return (RecipeInput(role="transforms", dataset=dataset, content="sha256:" + "0" * 64),)


_NO_HOST = "injected: no confinement substrate on this host"


def _no_host() -> None:
    raise ConfinementUnavailable(_NO_HOST)


# The refusals the executors reach before their intent under both session kinds,
# past the permit and run-staging refusals (`boundary-policy-unsupported`, which a
# run session refuses earlier as `policy-unconfined`, has its own test below):
# (case, reason, call). Each call takes the work directory, the
# port, and the staging keywords its session kind needs, under the confined policy.
PRE_INTENT_REFUSALS = [
    (
        "assessment-no-frozen-spec",
        "no-frozen-spec",
        lambda w, port, staging: run_assessment(w, port=port, spec="not-a-frozen-spec", **staging),
    ),
    (
        "assessment-acquisition",
        "acquisition-not-a-run",
        lambda w, port, staging: run_assessment(w, port=port, spec=_acquisition_spec(), **staging),
    ),
    (
        "assessment-non-dataset-input",
        "input-not-a-dataset",
        lambda w, port, staging: run_assessment(w, port=port, spec=_non_dataset_spec(), **staging),
    ),
    (
        "assessment-unheld-input",
        "input-not-held",
        lambda w, port, staging: _assessment(
            w, port, boundary_policy=CONFINED_POLICY, held_inputs={}, scratch_base=staging.get("scratch_base")
        ),
    ),
    ("assessment-no-host", "confinement-unavailable", lambda w, port, staging: run_assessment(w, port=port, **staging)),
    (
        "production-malformed-inputs",
        "malformed-inputs",
        lambda w, port, staging: run_production(w, port=port, inputs=(), **staging),
    ),
    (
        "production-acquisition",
        "acquisition-not-a-run",
        lambda w, port, staging: run_production(w, port=port, inputs=_transforms("accession:GSE00001"), **staging),
    ),
    (
        "production-non-dataset-input",
        "input-not-a-dataset",
        lambda w, port, staging: run_production(w, port=port, inputs=_transforms("proposition:p"), **staging),
    ),
    (
        "production-unheld-input",
        "input-not-held",
        lambda w, port, staging: run_production(
            w, port=port, inputs=_transforms(DATA_ADDRESS), held_inputs={}, **staging
        ),
    ),
    ("production-no-host", "confinement-unavailable", lambda w, port, staging: run_production(w, port=port, **staging)),
]


@pytest.mark.parametrize("run", [False, True], ids=["attended", "run-session"])
@pytest.mark.parametrize(
    ("reason", "call"), [case[1:] for case in PRE_INTENT_REFUSALS], ids=[case[0] for case in PRE_INTENT_REFUSALS]
)
def test_a_session_port_returns_every_pre_intent_refusal_with_no_report(tmp_path, monkeypatch, run, reason, call):
    """A session port commits only fulfilling writes, so a refusal before the
    intent returns `RunRefused` with no report, intent or registration, as
    `permit-exceeded` does, and nothing reaches the chain or the ledger."""
    if reason == "confinement-unavailable":
        monkeypatch.setattr(boundary_module, "require_host", _no_host)
    session, port, inner = _run_session_port(tmp_path, run=run)
    staging = (
        {"boundary_policy": CONFINED_POLICY, "kernel_scratch": True}
        if run
        else {"boundary_policy": CONFINED_POLICY, "scratch_base": tmp_path / "scratch"}
    )
    refused = call(tmp_path / "w", port, staging)
    assert type(refused) is RunRefused and refused.reason == reason
    assert refused.report is None and refused.intent is None and refused.registration is None
    if reason == "confinement-unavailable":
        assert refused.detail == _NO_HOST
    assert inner.calls == []  # no intent, no chain entry
    assert session.invocation_acts("A") == ()
    session.close()
    assert open_ledger_reader(session.operations_root, session.session_id).acts() == ()


UNSUPPORTED_POLICY = replace(CONFINED_POLICY, scope_rule="scope-derivation/v2")


@pytest.mark.parametrize(
    ("run", "reason"),
    [(False, "boundary-policy-unsupported"), (True, "policy-unconfined")],
    ids=["attended", "run-session"],
)
@pytest.mark.parametrize("execute", [run_assessment, run_production], ids=["assessment", "production"])
def test_a_session_port_returns_an_unsupported_policy_refusal_with_no_report(tmp_path, run, reason, execute):
    session, port, inner = _run_session_port(tmp_path, run=run)
    staging = {"kernel_scratch": True} if run else {"scratch_base": tmp_path / "scratch"}
    refused = execute(tmp_path / "w", port=port, boundary_policy=UNSUPPORTED_POLICY, **staging)
    assert type(refused) is RunRefused and refused.reason == reason
    assert refused.report is None and refused.intent is None and refused.registration is None
    assert inner.calls == []
    session.close()
    assert open_ledger_reader(session.operations_root, session.session_id).acts() == ()


# --- the holdings route ---------------------------------------------
HOLDINGS = RequiredCapabilities.for_kinds({"holdings-observation"}, {})
STORE_ID = "1" * 32
GENESIS = b'{"domain":"science.store-root.v1","store_id":"' + STORE_ID.encode() + b'"}'
STATE = FileStateView("sha256:" + "a" * 64, 1)


def _state_of(content: bytes) -> FileStateView:
    return FileStateView("sha256:" + sha256(content).hexdigest(), len(content))


@dataclass
class FakeSeam:
    """A holdings seam over no engine. Each intent is its payload's digest, so two
    intents differ; each store call returns a fresh registration digest, recorded
    in `entries`; `raises`, when set, is raised by every store call instead."""

    root: Path
    lock: TracingLock | None = None
    on_corpus_lock: Any = None
    raises: BaseException | None = None
    reached: list[str] = field(default_factory=list)
    events: list[tuple[object, ...]] = field(default_factory=list)
    published: list[tuple[object, ...]] = field(default_factory=list)
    intents: list[str] = field(default_factory=list)
    entries: list[str] = field(default_factory=list)
    created: set[str] = field(default_factory=set)
    entered: int = 0

    def _touch(self, name: str) -> None:
        if self.lock is not None:
            assert self.lock.held_by_me(), f"{name} entered without the session lock"
        self.reached.append(name)

    def _store(self, name: str, final_states) -> StoreOutcomeView:
        self._touch(name)
        self.events.append((name,))
        if self.raises is not None:
            raise self.raises
        entry = sha256(f"{name}:{len(self.entries)}".encode()).hexdigest()
        self.entries.append(entry)
        return StoreOutcomeView("tx", tuple(final_states), entry)

    def build(self) -> StoreActSeam:
        @contextmanager
        def corpus_lock(root):
            self._touch("corpus_lock")
            with _operation_lock_for(root):
                self.entered += 1
                self.events.append(("corpus_lock-enter", Path(root), self.lock is None or self.lock.held_by_me()))
                if self.on_corpus_lock is not None:
                    self.on_corpus_lock(self.entered)
                yield
                self.events.append(("corpus_lock-exit", Path(root)))

        def append_intent(_root, payload):
            self._touch("append_intent")
            digest = sha256(payload).hexdigest()
            self.intents.append(digest)
            return digest

        def publish_fulfilling(_root, plan, _intent):
            self._touch("publish_fulfilling")
            self.published.append(tuple(plan))
            return "2" * 64

        def read_path(_root, path):
            self._touch("read_path")
            if path.startswith("objects/") and path not in self.created:
                return PathObservedView(AbsentStateView())
            return PathObservedView(STATE)

        def store_write(_root, path, content, _intent):
            return self._store("store_write", ((path, _state_of(content)),))

        def store_delete(_root, path, _intent):
            return self._store("store_delete", ((path, AbsentStateView()),))

        def store_move(_root, source, destination, _intent):
            return self._store("store_move", ((source, AbsentStateView()), (destination, STATE)))

        def store_ensure_objects(_root, objects):
            from beliefs.tree import object_path

            self._touch("store_ensure_objects")
            self.events.append(("store_ensure_objects",))
            if self.raises is not None:
                raise self.raises
            created = []
            for obj in objects:
                path = object_path(obj.digest)
                if path not in self.created:
                    self.created.add(path)
                    created.append(obj.digest)
            return EnsuredObjectsView(tuple(created))

        def store_register_tree(_root, tree, _intent):
            from beliefs.tree import tree_record_bytes, tree_record_path

            return self._store("store_register_tree", ((tree_record_path(tree), _state_of(tree_record_bytes(tree))),))

        def store_genesis(_root):
            self._touch("store_genesis")
            return GENESIS

        return StoreActSeam(
            corpus_lock,
            append_intent,
            publish_fulfilling,
            read_path,
            store_write,
            store_delete,
            store_move,
            store_genesis,
            lambda caught: isinstance(caught, ExecutionError) and caught.applied == 0,
            store_ensure_objects,
            store_register_tree,
        )


BOTH = RequiredCapabilities.for_kinds({"holdings-observation", "proposition"}, {})


def _holdings(tmp_path: Path, seam: FakeSeam, scope: RequiredCapabilities = HOLDINGS):
    session, ports = make_session(
        tmp_path, store_root=tmp_path / "store", store_id=STORE_ID, holdings_seam=seam.build()
    )
    session.claim_invocation("A", "hold", DIGEST)
    writer = session.scoped(scope, "A")
    return session, writer, writer.holdings_context(instrument="test"), ports[-1]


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


def _ledger_acts(session):
    return open_ledger_reader(session.operations_root, session.session_id).acts()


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
        from dataclasses import replace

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


# --- the session acquisition route -----------------------

ACQUIRES = RequiredCapabilities.for_kinds(
    {"holdings-observation", "dataset", "act-report"}, {"act-report": "corpus-write"}
)


def _acquisition_request():
    return AcquisitionRequest(
        title="t",
        locator="url:https://example.org/dataset",
        resources=(ResourceRequest("a", url_locator("https://example.org/a")),),
        bounds=RetrievalBounds(5.0, 1 << 20, 3),
    )


def _durable_session(certified_work):
    corpus_root, store_root = certified_work / "corpus", certified_work / "store"
    init_corpus_root(corpus_root, authority=FULL)
    open_corpus(corpus_root, authority=FULL, profile=BASE).adopt_manifest(profile=pins_for(BASE))
    init_store_root(store_root, authority=FULL)
    config = WorldConfig(certified_work / "world", "a" * 32, (corpus_root,))
    return open_attended_session(
        config, certified_work / "ops", write_root=corpus_root, profile=BASE, store_root=store_root
    )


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
RECHECKS = RequiredCapabilities.for_kinds({"holdings-observation", "act-report"}, {"act-report": "corpus-write"})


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


ACQUIRES_AND_ADDS = RequiredCapabilities.for_kinds(
    {"holdings-observation", "dataset", "act-report", "proposition"}, {"act-report": "corpus-write"}
)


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


def test_acquire_on_a_store_less_session_refuses_before_any_intent(tmp_path):
    session, ports = make_session(tmp_path)
    session.claim_invocation("A", "acquire", DIGEST)
    scoped = session.scoped(ACQUIRES, "A")
    transport, log = scripted_seam({})
    with pytest.raises(SessionProtocolError, match="no store"):
        scoped.acquire(_acquisition_request(), instrument="inst", scratch=tmp_path / "scratch", seam=transport)
    assert ports[-1].calls == [] and log.requests == []


# --- confined jobs under a run session ------------------------------------------------
def _run_session_port(tmp_path: Path, *, run: bool = True):
    session, ports = make_session(tmp_path, run=run)
    session.claim_invocation("A", "run", DIGEST)
    port = session.scoped(RUNS, "A").operation_port()
    return session, port, ports[-1]


@pytest.mark.parametrize(
    ("kwargs", "reason"),
    [
        ({"boundary_policy": CONFINED_POLICY}, "scratch-not-staging"),
        ({"boundary_policy": MINIMAL_POLICY, "kernel_scratch": True}, "policy-unconfined"),
    ],
    ids=["caller-scratch", "minimal-policy"],
)
@pytest.mark.parametrize("execute", [run_assessment, run_production], ids=["assessment", "production"])
def test_a_run_port_refuses_caller_scratch_and_an_unconfined_policy_before_the_intent(
    tmp_path, execute, kwargs, reason
):
    session, port, inner = _run_session_port(tmp_path)
    refused = execute(tmp_path / "w", port=port, **kwargs)
    assert type(refused) is RunRefused and refused.reason == reason
    assert refused.report is None and refused.intent is None and refused.registration is None
    assert inner.calls == []  # no intent, no chain entry
    assert session.invocation_acts("A") == ()
    session.close()
    assert open_ledger_reader(session.operations_root, session.session_id).acts() == ()
    assert not (session.operations_root / "scratch").exists()


@pytest.mark.parametrize("execute", [run_assessment, run_production], ids=["assessment", "production"])
def test_an_attended_port_takes_caller_scratch_and_the_minimal_policy_as_today(tmp_path, execute):
    session, port, inner = _run_session_port(tmp_path, run=False)
    result = execute(tmp_path / "w", port=port, boundary_policy=MINIMAL_POLICY, scratch_base=tmp_path / "scratch")
    assert type(result) is RunMinted
    assert inner.calls[0][0] == "append_intent"
    assert Path(result.run.occurrence.receipt.execution.scratch_mapping).parent == tmp_path / "scratch"
    session.close()


@pytest.mark.parametrize("execute", [run_assessment, run_production], ids=["assessment", "production"])
def test_a_port_outside_a_run_session_needs_a_scratch_base(tmp_path, execute):
    with pytest.raises(TypeError, match="scratch_base"):
        execute(tmp_path / "w", port=MEMORY_PORT, kernel_scratch=True)
    _session, port, _inner = _run_session_port(tmp_path, run=False)
    with pytest.raises(TypeError, match="scratch_base"):
        execute(tmp_path / "w2", port=port, kernel_scratch=True)


def test_run_staging_of_returns_the_ports_bound_invocation(tmp_path):
    session, ports = make_session(tmp_path, run=True)
    session.claim_invocation("i1", "run", DIGEST)
    first = session.scoped(RUNS, "i1").operation_port()
    session.close_invocation("i1", {"done": []})
    session.claim_invocation("i2", "run", DIGEST)
    second = session.scoped(RUNS, "i2").operation_port()
    one, two = run_staging_of(first), run_staging_of(second)
    assert one is not None and two is not None
    assert one[1] == "i1" and two[1] == "i2" and one[0] is two[0]
    assert type(first) is LedgeredPort and first.run_staging is one[0]
    session.close()

    (tmp_path / "attended").mkdir()
    attended, _ = make_session(tmp_path / "attended", run=False)
    attended.claim_invocation("A", "run", DIGEST)
    attended_port = attended.scoped(RUNS, "A").operation_port()
    assert type(attended_port) is LedgeredPort and attended_port.run_staging is None
    assert run_staging_of(attended_port) is None
    assert run_staging_of(ports[-1]) is None and run_staging_of(MEMORY_PORT) is None
    attended.close()


RUN_CEILING = WritePermit(frozenset({"run", "dataset", "act-report"}), frozenset({"corpus-write", "run"}))


def _durable_run_session(work: Path):
    root = work / "corpus"
    init_corpus_root(root, authority=FULL)
    open_corpus(root, authority=FULL, profile=BASE).adopt_manifest(profile=pins_for(BASE))
    config = WorldConfig(work / "world", "e" * 32, (root,))
    init_world_root(config, authority=FULL)
    session = open_run_session(
        config, work / "ops", write_root=root, profile=BASE, ceiling=RUN_CEILING, mounts={root: BASE}
    )
    reason = host_prerequisites()
    if reason is not None:  # an error, never a skip: this host cannot exercise confinement
        session.close()
        raise AssertionError(f"the confined run-session tests need bubblewrap and user namespaces: {reason}")
    return session


def _confined_run(session, work: Path, invocation: str, data: str):
    session.claim_invocation(invocation, "run", DIGEST)
    port = session.scoped(RUNS, invocation).operation_port()
    result = run_production(
        work / invocation, port=port, boundary_policy=CONFINED_POLICY, data=data, kernel_scratch=True
    )
    assert type(result) is RunMinted, result
    (act,) = session.invocation_acts(invocation)
    session.close_invocation(invocation, {"done": [list(pair) for pair in act.record_ids]})
    return result


def _bind_sources(result: RunMinted) -> list[str]:
    receipt = result.run.occurrence.receipt
    assert receipt.confined
    sources: list[str] = []
    for launch in (receipt.planning, receipt.execution):
        assert launch.mounts is not None
        sources.extend(host for _sandbox, host in launch.mounts if host not in DEVICES)
    return sources


def _beneath(source: str, *anchors: Path) -> bool:
    return any(Path(source).is_relative_to(anchor) and Path(source) != anchor for anchor in anchors)


def test_confined_runs_under_a_run_session_stage_beneath_their_own_invocations_kernel_staging(certified_work):
    """Two successive production runs, under invocations i1 then i2: each stages in
    `<ops>/scratch/<session>/<iN>`, and every non-device bind of both its plans lies
    beneath that directory or the shared cache. (One test for both claims: each
    confined run costs seconds.)"""
    session = _durable_run_session(certified_work)
    try:
        first = _confined_run(session, certified_work, "i1", "hello")
        second = _confined_run(session, certified_work, "i2", "world")
        ops = certified_work / "ops"
        cache = ops / "scratch" / "environments"
        one, two = (ops / "scratch" / session.session_id / name for name in ("i1", "i2"))
        assert one != two
        for result, staged in ((first, one), (second, two)):
            assert Path(result.run.occurrence.receipt.execution.scratch_mapping).parent == staged
            sources = _bind_sources(result)
            assert len(sources) == 12  # loader, environment, bundle, output, inputs and probe, in each plan
            assert all(_beneath(source, staged, cache) for source in sources), sources
        assert not any(_beneath(source, one) for source in _bind_sources(second))
    finally:
        session.close()


def test_the_bind_check_runs_before_each_of_the_two_launches(certified_work, monkeypatch):
    """The planning launch and the execution launch each follow a bind check of
    the very plan they launch, for the run's own invocation."""
    import beliefs.boundary as boundary_module
    from beliefs.session.staging import RunStaging

    events: list[tuple[str, object, str | None]] = []
    real_check, real_launch = RunStaging.check_binds, boundary_module.launch_confined

    def checking(self, plan, invocation):
        events.append(("check", plan, invocation))
        return real_check(self, plan, invocation)

    def launching(**kwargs):
        events.append(("launch", kwargs["plan"], None))
        return real_launch(**kwargs)

    monkeypatch.setattr(RunStaging, "check_binds", checking)
    monkeypatch.setattr(boundary_module, "launch_confined", launching)
    session = _durable_run_session(certified_work)
    try:
        _confined_run(session, certified_work, "i1", "hello")
    finally:
        session.close()
    assert [(kind, invocation) for kind, _plan, invocation in events] == [
        ("check", "i1"),
        ("launch", None),
        ("check", "i1"),
        ("launch", None),
    ]
    planning, execution = events[0][1], events[2][1]
    assert planning is not execution
    assert events[1][1] is planning and events[3][1] is execution


def test_the_bind_check_gates_the_launch_and_refuses_after_the_intent(tmp_path, monkeypatch):
    import beliefs.boundary as boundary_module
    from beliefs.errors import ConfinementNotEstablished
    from beliefs.session.staging import RunStaging

    checked: list[str] = []

    def refusing_check(self, plan, invocation):
        checked.append(invocation)
        raise ConfinementNotEstablished("injected bind-check refusal")

    def no_launch(**_kwargs):
        raise AssertionError("a launch ran past a refused bind check")

    monkeypatch.setattr(RunStaging, "check_binds", refusing_check)
    monkeypatch.setattr(boundary_module, "launch_confined", no_launch)
    monkeypatch.setattr(boundary_module, "materialize_snapshot", lambda captured, root: root)
    monkeypatch.setattr(boundary_module, "require_host", lambda: None)
    session, port, inner = _run_session_port(tmp_path)
    refused = run_production(tmp_path / "w", port=port, boundary_policy=CONFINED_POLICY, kernel_scratch=True)
    assert type(refused) is RunRefused and refused.reason == "confinement-not-established"
    assert refused.intent is not None and checked == ["A"]
    assert [kind for kind, _ in inner.calls] == ["append_intent", "execute_fulfilling"]
    assert (session.operations_root / "scratch" / session.session_id / "A").is_dir()
    session.close()


def test_a_failed_staging_pin_releases_the_claims(certified_work, monkeypatch):
    from test_session_claim import _claimable, _one_corpus, _store

    import beliefs.session as session_module

    config, root = _one_corpus(certified_work)
    store = _store(certified_work)

    def refused_pin(*_args, **_kwargs):
        raise OSError(errno.EIO, "injected staging-pin failure")

    monkeypatch.setattr(session_module, "RunStaging", refused_pin)
    with pytest.raises(SessionRefused, match="injected staging-pin failure"):
        open_run_session(
            config, certified_work / "ops", write_root=root, profile=BASE, ceiling=RUN_CEILING, store_root=store
        )
    assert _claimable(root, "write root") and _claimable(store, "store root")


@pytest.mark.parametrize("cut_launch", [1, 2], ids=["planning", "execution"])
def test_governed_job_can_be_cut_in_either_confined_launch(certified_work, monkeypatch, cut_launch):
    from beliefs import confinement

    session = _durable_run_session(certified_work)
    issued = 0
    write = confinement.os.write

    def write_and_cut(fd, data):
        nonlocal issued
        count = write(fd, data)
        if data == b"GO\n":
            issued += 1
            if issued == cut_launch:
                session.begin_close("stop", 5).sweep()
        return count

    try:
        session.claim_invocation("A", "run", DIGEST)
        session.govern_job("A", "original")
        port = session.scoped(RUNS, "A").operation_port()
        monkeypatch.setattr(confinement.os, "write", write_and_cut)
        result = run_production(certified_work / "A", port=port, boundary_policy=CONFINED_POLICY, kernel_scratch=True)
        assert issued == cut_launch
        assert type(result) is RunRefused and result.reason == "run-cancelled"
        assert session.begin_close("lease", 5).observation() is None
        (act,) = session.invocation_acts("A")
        assert len(_registered(session.corpus_root, act.intent)) == 1
        session.close_invocation("A", {"done": [list(pair) for pair in act.record_ids]})
        session.seal(5)
    finally:
        session.close()


def test_governed_job_timeout_returns_execution_failed_not_cancelled(certified_work):
    session = _durable_run_session(certified_work)
    hanging = (
        "import pathlib, time\n"
        "rule transform:\n"
        '    input: "inputs/data.txt"\n'
        '    output: "outputs/result.txt"\n'
        "    run:\n"
        "        time.sleep(60)\n"
    )
    try:
        session.claim_invocation("A", "run", DIGEST)
        session.govern_job("A", "original")
        port = session.scoped(RUNS, "A").operation_port()
        result = run_production(
            certified_work / "A",
            port=port,
            boundary_policy=CONFINED_POLICY,
            snakefile=hanging,
            kernel_scratch=True,
            execution_timeout=1.5,
        )
        assert type(result) is RunRefused and result.reason == "execution-failed"
        assert "timed out" in result.detail
        assert session.begin_close("lease", 5).observation() is None
        (act,) = session.invocation_acts("A")
        assert len(_registered(session.corpus_root, act.intent)) == 1
        session.close_invocation("A", {"done": [list(pair) for pair in act.record_ids]})
        session.seal(5)
    finally:
        session.close()


def test_ledgered_ensure_locks_the_store_and_writes_no_act(tmp_path, monkeypatch):
    from io import BytesIO

    from beliefs.errors import BuildContended
    from beliefs.holdings.seam import ObjectSource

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
