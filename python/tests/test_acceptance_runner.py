"""The acceptance runner: one process per module, concurrent under OPS_WORKERS, probe first, old roots refused."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

import acceptance_runner as runner
import pytest


def _python_root(tmp_path: Path, names: list[str] | dict[str, str]) -> Path:
    acceptance = tmp_path / "python" / "tests" / "acceptance"
    acceptance.mkdir(parents=True)
    if isinstance(names, dict):
        for name, content in names.items():
            (acceptance / name).write_text(content)
    else:
        for name in names:
            (acceptance / name).write_text("")
    return tmp_path / "python"


class _FakePipe:
    def __init__(self) -> None:
        self.closed = False

    def close(self) -> None:
        self.closed = True


class _FakePopen:
    def __init__(self, returncode: int, stdout: str = "", *, on_communicate=None) -> None:
        self.returncode: int | None = None
        self._final_code = returncode
        self._stdout = stdout
        self._on_communicate = on_communicate
        self.stdout: _FakePipe | None = _FakePipe()
        self.terminated = False
        self.killed = False
        self.waited = False

    def communicate(self) -> tuple[str, None]:
        if self._on_communicate is not None:
            self._on_communicate(self)
        self.returncode = self._final_code
        return (self._stdout, None)

    def poll(self) -> int | None:
        return self.returncode

    def terminate(self) -> None:
        self.terminated = True

    def kill(self) -> None:
        self.killed = True

    def wait(self, timeout: float | None = None) -> int:
        self.waited = True
        if self.returncode is None:
            self.returncode = -15
        return self.returncode


def _record(
    monkeypatch,
    statuses: dict[str, int] | None = None,
    outputs: dict[str, str] | None = None,
    *,
    env: dict[str, str] | None = None,
) -> tuple[list[list[str]], list[dict[str, str]]]:
    commands: list[list[str]] = []
    envs: list[dict[str, str]] = []
    lock = threading.Lock()

    def fake_popen(command, **kwargs):
        assert kwargs.get("stdout") == runner.subprocess.PIPE
        assert kwargs.get("stderr") == runner.subprocess.STDOUT
        assert kwargs.get("text") is True
        with lock:
            commands.append(list(command))
            envs.append(dict(kwargs.get("env") or {}))
        name = Path(command[3]).name
        return _FakePopen(
            (statuses or {}).get(name, 0),
            (outputs or {}).get(name, "1 passed in 0.10s\n"),
        )

    monkeypatch.setattr(runner.os, "environ", dict(env) if env is not None else {"PATH": "/usr/bin", "HOME": "/tmp"})
    monkeypatch.setattr(runner.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(runner, "_probe", lambda _run, _actor: None)
    return commands, envs


def test_runs_every_acceptance_module_in_its_own_process_in_sorted_order(tmp_path, monkeypatch, capsys):
    root = _python_root(
        tmp_path,
        {
            "test_c.py": "x" * 2000,
            "test_a.py": "x\n",
            "test_b.py": "x" * 200,
        },
    )
    commands, envs = _record(
        monkeypatch,
        outputs={
            "test_a.py": "body-a\n2 passed in 0.10s\n",
            "test_b.py": "body-b\n3 passed in 0.20s\n",
            "test_c.py": "body-c\n4 passed in 0.30s\n",
        },
    )
    status = runner.run_acceptance(python_root=root, work=tmp_path / "work")
    out = capsys.readouterr().out
    assert status == 0
    assert [Path(c[3]).name for c in commands] == ["test_a.py", "test_b.py", "test_c.py"]
    assert all(c[1:3] == ["-m", "pytest"] for c in commands)
    for command, child_env in zip(commands, envs, strict=True):
        module_root = Path(child_env["BELIEFS_ACCEPTANCE_ROOT"])
        assert Path(child_env["XDG_CACHE_HOME"]) == module_root / ".cache"
        assert command[4:] == ["-o", f"cache_dir={module_root / '.pytest_cache'}"]
    assert len({e["BELIEFS_ACCEPTANCE_ROOT"] for e in envs}) == 3
    assert "[acceptance] running " not in out
    assert "body-a" in out and "body-b" in out and "body-c" in out
    assert "3 modules: 3 passed, 0 failed" in out
    assert "test_a.py" in out and "2 passed in 0.10s" in out
    assert "test_b.py" in out and "3 passed in 0.20s" in out
    assert "test_c.py" in out and "4 passed in 0.30s" in out


def test_runs_every_module_when_some_fail_and_reports_the_failing_set(tmp_path, monkeypatch, capsys):
    root = _python_root(tmp_path, ["test_a.py", "test_b.py", "test_c.py", "test_d.py"])
    commands, _ = _record(
        monkeypatch,
        statuses={"test_b.py": 1, "test_d.py": 2},
        outputs={
            "test_a.py": "3 passed in 0.20s\n",
            "test_b.py": "FAILED tests/acceptance/test_b.py::test_x\n=== 1 failed, 2 passed in 0.40s ===\n",
            "test_c.py": "4 passed in 0.30s\n",
            "test_d.py": "=== 1 error in 0.10s ===\n",
        },
    )
    status = runner.run_acceptance(python_root=root, work=tmp_path / "work")
    out = capsys.readouterr().out
    assert status == 1
    assert [Path(c[3]).name for c in commands] == ["test_a.py", "test_b.py", "test_c.py", "test_d.py"]
    assert "4 modules: 2 passed, 2 failed" in out
    for expected in (
        "PASS       0  test_a.py  3 passed in 0.20s",
        "FAIL       1  test_b.py  1 failed, 2 passed in 0.40s",
        "PASS       0  test_c.py  4 passed in 0.30s",
        "FAIL       2  test_d.py  1 error in 0.10s",
        "failed modules (2): test_b.py (exit 1), test_d.py (exit 2)",
    ):
        assert expected in out


def test_real_pytest_processes_continue_past_a_failing_module(tmp_path, monkeypatch, capsys):
    root = _python_root(tmp_path, ["test_a_fail.py", "test_b_pass.py"])
    (root / "tests" / "acceptance" / "test_a_fail.py").write_text("def test_boom():\n    assert False\n")
    (root / "tests" / "acceptance" / "test_b_pass.py").write_text("def test_ok():\n    assert True\n")
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(runner.os, "environ", {"PATH": os.environ["PATH"], "HOME": str(home)})
    monkeypatch.setattr(runner, "_probe", lambda _run, _actor: None)
    status = runner.run_acceptance(python_root=root, work=tmp_path / "work")
    out = capsys.readouterr().out
    assert status == 1
    assert "2 modules: 1 passed, 1 failed" in out
    assert "FAIL       1  test_a_fail.py  1 failed in " in out
    assert "PASS       0  test_b_pass.py  1 passed in " in out
    assert "failed modules (1): test_a_fail.py (exit 1)" in out


def test_probe_refusal_is_an_error_naming_the_variable(tmp_path, monkeypatch, capsys):
    root = _python_root(tmp_path, ["test_a.py"])
    commands, _ = _record(monkeypatch)
    monkeypatch.setattr(runner, "_probe", lambda _run, _actor: "CapabilityUnavailable: tmpfs")
    status = runner.run_acceptance(python_root=root, work=tmp_path / "work")
    err = capsys.readouterr().err
    assert status == runner.PROBE_REFUSED and commands == []
    assert "BELIEFS_ACCEPTANCE_ROOT" in err and "not a skip" in err and "tmpfs" in err


def test_an_old_cut_root_variable_is_refused(tmp_path, monkeypatch, capsys):
    message = runner.refuse_old_roots({"SCIENCE_CUT4_ROOT": "/x"})
    assert message is not None
    assert "SCIENCE_CUT4_ROOT" in message and "BELIEFS_ACCEPTANCE_ROOT" in message
    ten = runner.refuse_old_roots({"SCIENCE_CUT10_ROOT": ""})
    assert ten is not None and "SCIENCE_CUT10_ROOT" in ten and "BELIEFS_TEST_ROOT" in ten
    other = runner.refuse_old_roots({"SCIENCE_CUT7_ROOT": "/x"})
    assert other is not None and "BELIEFS_ACCEPTANCE_ROOT" in other and "BELIEFS_TEST_ROOT" in other
    assert runner.refuse_old_roots({"BELIEFS_TEST_ROOT": "/x", "SCIENCE_ROOT": "/y"}) is None

    called: list[object] = []
    monkeypatch.setattr(runner, "run_acceptance", lambda **kw: called.append(kw) or 0)
    monkeypatch.setenv("SCIENCE_CUT4_ROOT", "/x")
    assert runner.main([]) == runner.OLD_ROOT_REFUSED
    assert called == [] and "SCIENCE_CUT4_ROOT" in capsys.readouterr().err


def test_arguments_are_refused_not_forwarded(monkeypatch, capsys):
    called: list[object] = []
    monkeypatch.setattr(runner, "run_acceptance", lambda **kw: called.append(kw) or 0)
    assert runner.main(["-k", "x"]) == runner.ARGUMENTS_REFUSED
    err = capsys.readouterr().err
    assert called == []
    assert "just test-one tests/acceptance/" in err and "-k x" in err
    assert runner.main([]) == 0 and len(called) == 1


@pytest.mark.parametrize("create", [True, False])
def test_no_acceptance_modules_is_an_error(tmp_path, monkeypatch, capsys, create):
    root = tmp_path / "python"
    if create:
        (root / "tests" / "acceptance").mkdir(parents=True)
    else:
        root.mkdir()
    commands, _ = _record(monkeypatch)
    status = runner.run_acceptance(python_root=root, work=tmp_path / "work")
    err = capsys.readouterr().err
    assert status == runner.NO_MODULES and status != 0 and commands == []
    assert str(root / "tests" / "acceptance") in err


def test_ops_workers_runs_modules_concurrently_up_to_the_grant_with_sorted_summary(tmp_path, monkeypatch, capsys):
    root = _python_root(tmp_path, ["test_a.py", "test_b.py", "test_c.py", "test_d.py"])
    active = 0
    peak = 0
    seen_roots: dict[str, str] = {}
    lock = threading.Lock()
    barrier = threading.Barrier(2, timeout=2.0)

    def fake_popen(command, **kwargs):
        name = Path(command[3]).name
        code = 1 if name == "test_c.py" else 0
        output = f"detail-{name}\n1 {'failed' if code else 'passed'} in 0.01s\n"

        def on_communicate(_proc):
            nonlocal active, peak
            with lock:
                active += 1
                peak = max(peak, active)
                seen_roots[name] = kwargs["env"]["BELIEFS_ACCEPTANCE_ROOT"]
            try:
                if name in ("test_a.py", "test_b.py"):
                    barrier.wait()
                if name == "test_a.py":
                    time.sleep(0.05)
            finally:
                with lock:
                    active -= 1

        return _FakePopen(code, output, on_communicate=on_communicate)

    monkeypatch.setattr(runner.os, "environ", {"PATH": "/usr/bin", "HOME": "/tmp", "OPS_WORKERS": "2"})
    monkeypatch.setattr(runner.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(runner, "_probe", lambda _run, _actor: None)

    status = runner.run_acceptance(python_root=root, work=tmp_path / "work")
    out = capsys.readouterr().out
    assert status == 1
    assert peak == 2
    assert len(set(seen_roots.values())) == 4
    assert "[acceptance] running 4 modules with 2 workers" in out
    assert "detail-test_c.py" in out
    summary_start = out.index("[acceptance summary] 4 modules: 3 passed, 1 failed")
    summary_lines = out[summary_start:].splitlines()
    assert summary_lines[1:5] == [
        "  PASS       0  test_a.py  1 passed in 0.01s",
        "  PASS       0  test_b.py  1 passed in 0.01s",
        "  FAIL       1  test_c.py  1 failed in 0.01s",
        "  PASS       0  test_d.py  1 passed in 0.01s",
    ]
    assert "failed modules (1): test_c.py (exit 1)" in out


def test_concurrent_scheduling_starts_larger_modules_first_and_preserves_sorted_summary(tmp_path, monkeypatch, capsys):
    root = _python_root(
        tmp_path,
        {
            "test_a_small.py": "x\n",
            "test_m_medium.py": "x" * 200,
            "test_z_large.py": "x" * 2000,
        },
    )
    started: list[str] = []
    lock = threading.Lock()
    barrier = threading.Barrier(2, timeout=2.0)

    def fake_popen(command, **kwargs):
        name = Path(command[3]).name
        with lock:
            started.append(name)

        def on_communicate(_proc):
            if name in ("test_z_large.py", "test_m_medium.py"):
                barrier.wait()

        return _FakePopen(0, "1 passed in 0.01s\n", on_communicate=on_communicate)

    monkeypatch.setattr(runner.os, "environ", {"PATH": "/usr/bin", "HOME": "/tmp", "OPS_WORKERS": "2"})
    monkeypatch.setattr(runner.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(runner, "_probe", lambda _run, _actor: None)

    status = runner.run_acceptance(python_root=root, work=tmp_path / "work")
    out = capsys.readouterr().out
    assert status == 0
    assert set(started[:2]) == {"test_z_large.py", "test_m_medium.py"}
    assert started[2] == "test_a_small.py"
    summary_start = out.index("[acceptance summary] 3 modules: 3 passed, 0 failed")
    summary_lines = out[summary_start:].splitlines()
    assert [line.split()[2] for line in summary_lines[1:4]] == [
        "test_a_small.py",
        "test_m_medium.py",
        "test_z_large.py",
    ]


@pytest.mark.parametrize("raw", ["", "0", "-1", "abc", "2.5", " 0 ", "true", "²"])
def test_invalid_ops_workers_is_refused_without_probing_or_running(tmp_path, monkeypatch, capsys, raw):
    root = _python_root(tmp_path, ["test_a.py"])
    probed: list[bool] = []
    commands, _ = _record(monkeypatch, env={"PATH": "/usr/bin", "HOME": "/tmp", "OPS_WORKERS": raw})
    monkeypatch.setattr(runner, "_probe", lambda _run, _actor: probed.append(True) or None)

    status = runner.run_acceptance(python_root=root, work=tmp_path / "work")
    err = capsys.readouterr().err
    assert status == runner.INVALID_WORKERS
    assert probed == [] and commands == []
    assert "OPS_WORKERS" in err


def test_interrupt_terminates_active_children_and_removes_run_directory(tmp_path, monkeypatch):
    root = _python_root(tmp_path, ["test_a.py", "test_b.py"])
    work = tmp_path / "work"
    created: list[_FakePopen] = []
    started = threading.Event()
    release = threading.Event()

    def fake_popen(command, **kwargs):
        name = Path(command[3]).name

        def on_communicate(proc):
            if name == "test_a.py":
                started.set()
                release.wait(timeout=2.0)
            else:
                started.wait(timeout=2.0)
                raise KeyboardInterrupt

        proc = _FakePopen(0, "1 passed in 0.01s\n", on_communicate=on_communicate)
        if name == "test_a.py":
            orig_terminate = proc.terminate

            def terminate_and_release():
                orig_terminate()
                release.set()

            proc.terminate = terminate_and_release  # type: ignore[method-assign]
        created.append(proc)
        return proc

    monkeypatch.setattr(runner.os, "environ", {"PATH": "/usr/bin", "HOME": "/tmp", "OPS_WORKERS": "2"})
    monkeypatch.setattr(runner.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(runner, "_probe", lambda _run, _actor: None)

    with pytest.raises(KeyboardInterrupt):
        runner.run_acceptance(python_root=root, work=work)

    assert len(created) == 2
    assert all(proc.terminated and proc.waited for proc in created)
    assert all(proc.stdout is not None and proc.stdout.closed for proc in created)
    assert list(work.iterdir()) == []


def test_serial_interrupt_terminates_active_child_and_removes_run_directory(tmp_path, monkeypatch):
    root = _python_root(tmp_path, ["test_a.py", "test_b.py"])
    work = tmp_path / "work"
    created: list[_FakePopen] = []

    def fake_popen(command, **kwargs):
        def on_communicate(_proc):
            raise KeyboardInterrupt

        proc = _FakePopen(0, "1 passed in 0.01s\n", on_communicate=on_communicate)
        created.append(proc)
        return proc

    monkeypatch.setattr(runner.os, "environ", {"PATH": "/usr/bin", "HOME": "/tmp"})
    monkeypatch.setattr(runner.subprocess, "Popen", fake_popen)
    monkeypatch.setattr(runner, "_probe", lambda _run, _actor: None)

    with pytest.raises(KeyboardInterrupt):
        runner.run_acceptance(python_root=root, work=work)

    assert len(created) == 1
    assert created[0].terminated and created[0].waited
    assert created[0].stdout is not None and created[0].stdout.closed
    assert list(work.iterdir()) == []


def test_process_registry_skips_completed_children_and_refuses_new_starts_after_stop(tmp_path, monkeypatch):
    spawned: list[list[str]] = []
    finished = _FakePopen(0, "ok\n")
    finished.returncode = 0
    running = _FakePopen(0, "ok\n")
    queue = iter([finished, running])

    def fake_popen(command, **kwargs):
        spawned.append(list(command))
        return next(queue)

    monkeypatch.setattr(runner.subprocess, "Popen", fake_popen)
    registry = runner._ProcessRegistry()
    p1 = registry.start(["cmd1"], cwd=tmp_path, env={})
    p2 = registry.start(["cmd2"], cwd=tmp_path, env={})
    assert p1 is finished and p2 is running
    registry.terminate_all()
    assert not finished.terminated and finished.waited
    assert running.terminated and running.waited
    assert registry.start(["cmd3"], cwd=tmp_path, env={}) is None
    assert len(spawned) == 2

    mod_path = tmp_path / "test_skipped.py"
    mod_path.write_text("")
    result = runner._run_module(
        index=1,
        module=mod_path,
        python_root=tmp_path,
        run=tmp_path / "run",
        base_env={"PATH": "/usr/bin", "HOME": "/tmp"},
        registry=registry,
    )
    assert result == ("test_skipped.py", -1, "")
    assert len(spawned) == 2


def test_real_concurrent_pytest_modules_get_isolated_work_roots_and_caches(tmp_path, monkeypatch, capsys):
    root = _python_root(tmp_path, ["test_one.py", "test_two.py"])
    body = (
        "import os\n"
        "from pathlib import Path\n"
        "def test_isolated():\n"
        "    marker = Path(os.environ['BELIEFS_ACCEPTANCE_ROOT']) / 'shared-name'\n"
        "    assert not marker.exists()\n"
        "    marker.write_text('mine')\n"
        "    assert marker.read_text() == 'mine'\n"
    )
    (root / "tests" / "acceptance" / "test_one.py").write_text(body)
    (root / "tests" / "acceptance" / "test_two.py").write_text(body)
    home = tmp_path / "home"
    home.mkdir()
    monkeypatch.setattr(
        runner.os,
        "environ",
        {"PATH": os.environ["PATH"], "HOME": str(home), "OPS_WORKERS": "2"},
    )
    monkeypatch.setattr(runner, "_probe", lambda _run, _actor: None)

    status = runner.run_acceptance(python_root=root, work=tmp_path / "work")
    out = capsys.readouterr().out
    assert status == 0
    assert "2 modules: 2 passed, 0 failed" in out
    assert not (root / ".pytest_cache").exists()
