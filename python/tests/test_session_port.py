"""Guarded session operation port, ledgered commits, and pre-intent refusals."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from pathlib import Path

import pytest
from authority import FULL
from fixtures.boundary import _assessment
from fixtures_cut3 import (
    DATA_ADDRESS,
    freeze_context,
    run_assessment,
    run_production,
    spec_draft,
    spec_rules,
)
from nodes.core.frontmatter import node_from_markdown
from nodes.core.write_plan import DeleteOp
from profiles import BASE, pins_for
from session_route_fixtures import (
    DIGEST,
    RUNS,
    TracingLock,
    _plan,
    _registered,
    _registrations,
    _run_session_port,
)
from test_operation_writes import proposition
from test_session_writer import make_session

import beliefs.boundary as boundary_module
from beliefs.boundary import RunMinted, RunRefused
from beliefs.errors import ConfinementUnavailable, SessionProtocolError
from beliefs.permit import RequiredCapabilities
from beliefs.recipe import CONFINED_POLICY, RecipeInput
from beliefs.root import init_corpus_root, init_world_root, open_corpus
from beliefs.runrecord import GuardedCommit
from beliefs.session import open_attended_session, open_ledger_reader, reconcile_sessions
from beliefs.session.ledger import ledger_path
from beliefs.session.routes import plan_records
from beliefs.spec import SpecInput, freeze
from beliefs.world.registry import WorldConfig

INTENT = "1" * 64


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


@pytest.mark.parametrize("broken", ["zero-calls", "two-calls", "fallback-with-none-reason"])
def test_execute_fulfilling_guarded_refuses_wrong_fallback_call_count(tmp_path, monkeypatch, broken):
    session, _writer, port, inner = _run_port(tmp_path)
    node, other = proposition("p"), proposition("q")
    fulfills = port.append_intent(b"intent")
    fallback_calls: list[str] = []

    def broken_guarded(plan, fulfills_arg, *, guard, fallback):
        if broken == "zero-calls":
            return GuardedCommit("e" * 64, "stale")
        if broken == "two-calls":
            fallback("first")
            fallback("second")
            return GuardedCommit("e" * 64, "second")
        fallback("unused")
        return GuardedCommit("e" * 64, None)

    monkeypatch.setattr(inner, "execute_fulfilling_guarded", broken_guarded)
    with pytest.raises(SessionProtocolError, match="fallback"):
        port.execute_fulfilling_guarded(
            _plan(node),
            fulfills,
            guard=lambda _v: "stale",
            fallback=lambda reason: (fallback_calls.append(reason), _plan(other))[1],
        )
    if broken == "two-calls":
        assert fallback_calls == ["first"]
    assert session.invocation_acts("A") == ()


def test_close_waits_while_execute_fulfilling_guarded_holds_the_session_lock(tmp_path, monkeypatch):
    session, _writer, port, inner = _run_port(tmp_path)
    node = proposition("p")
    fulfills = port.append_intent(b"intent")
    committing, release, close_waiting = threading.Event(), threading.Event(), threading.Event()
    order: list[str] = []

    def on_attempt(name: str, outcome: str) -> None:
        if name == "close" and outcome == "held-by-another":
            close_waiting.set()

    monkeypatch.setattr(session, "_lock", TracingLock(on_attempt))
    real_guarded = inner.execute_fulfilling_guarded

    def blocking_guarded(plan, fulfills_arg, *, guard, fallback):
        committing.set()
        assert release.wait(10)
        commit = real_guarded(plan, fulfills_arg, guard=guard, fallback=fallback)
        order.append("commit")
        return commit

    monkeypatch.setattr(inner, "execute_fulfilling_guarded", blocking_guarded)

    def commit_guarded() -> None:
        port.execute_fulfilling_guarded(_plan(node), fulfills, guard=lambda _v: None, fallback=lambda _r: ())

    def close() -> None:
        assert committing.wait(10)
        session.close_invocation("A", {"done": []})
        order.append("close")

    committer = threading.Thread(target=commit_guarded, name="commit")
    closer = threading.Thread(target=close, name="close")
    committer.start()
    assert committing.wait(10)
    closer.start()
    assert close_waiting.wait(10)
    assert closer.is_alive()
    release.set()
    committer.join(10)
    closer.join(10)

    assert not committer.is_alive() and not closer.is_alive()
    assert order == ["commit", "close"]
    kinds = [
        json.loads(raw)["line"]
        for raw in ledger_path(session.operations_root, session.session_id).read_bytes().splitlines()
    ]
    assert kinds[-2:] == ["act", "invocation-close"]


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
