"""Confined jobs and staging under a run session."""

from __future__ import annotations

import errno
from pathlib import Path

import pytest
from authority import FULL
from fixtures_cut3 import MEMORY_PORT, run_assessment, run_production
from profiles import BASE, pins_for
from session_route_fixtures import DIGEST, RUNS, _registered, _run_session_port
from test_session_writer import make_session

from beliefs.boundary import RunMinted, RunRefused
from beliefs.confinement import DEVICES, host_prerequisites
from beliefs.errors import SessionRefused
from beliefs.permit import WritePermit
from beliefs.recipe import CONFINED_POLICY, MINIMAL_POLICY
from beliefs.root import init_corpus_root, init_world_root, open_corpus
from beliefs.session import open_ledger_reader, open_run_session
from beliefs.session.routes import LedgeredPort, run_staging_of
from beliefs.world.registry import WorldConfig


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
