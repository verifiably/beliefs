"""The one acceptance runner: every `tests/acceptance` module, each in its own process."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Mapping
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

from checkout import MAIN_CHECKOUT

__all__ = [
    "ARGUMENTS_REFUSED",
    "DEFAULT_ACCEPTANCE_ROOT",
    "INVALID_WORKERS",
    "NO_MODULES",
    "OLD_ROOT_REFUSED",
    "PROBE_REFUSED",
    "main",
    "refuse_old_roots",
    "resolve_workers",
    "run_acceptance",
]

PROBE_REFUSED = 2
OLD_ROOT_REFUSED = 3
# No `test_*.py` module under tests/acceptance: running nothing is never success.
NO_MODULES = 4
# Any argument at all: the runner has no narrowing option, and a silent one would run
# every module but narrow only the last.
ARGUMENTS_REFUSED = 5
# OPS_WORKERS set to something other than a positive integer.
INVALID_WORKERS = 6

DEFAULT_ACCEPTANCE_ROOT = MAIN_CHECKOUT / ".work" / "acceptance"

_OLD_ROOT = re.compile(r"SCIENCE_CUT(\d+)_ROOT")
_REPLACEMENTS = {
    "4": "BELIEFS_ACCEPTANCE_ROOT",
    "10": "BELIEFS_TEST_ROOT",
    "12": "BELIEFS_TEST_ROOT",
    "13": "BELIEFS_TEST_ROOT",
}


def refuse_old_roots(environ: Mapping[str, str]) -> str | None:
    """The refusal message when any `SCIENCE_CUT<n>_ROOT` is present (even empty), else None."""
    found = sorted((match.group(1), key) for key in environ if (match := _OLD_ROOT.fullmatch(key)))
    if not found:
        return None
    lines = ["the cut-named work-root variables were renamed and are no longer read:"]
    for number, key in found:
        replacement = _REPLACEMENTS.get(number, "BELIEFS_ACCEPTANCE_ROOT or BELIEFS_TEST_ROOT")
        lines.append(f"  {key} is set: use {replacement} instead")
    lines.append("Unset the old variable(s); this is an error, not a fallback.")
    return "\n".join(lines)


def resolve_workers(environ: Mapping[str, str]) -> int:
    """Return the worker count from `OPS_WORKERS`, defaulting to 1 when unset.

    Raises ValueError when `OPS_WORKERS` is set to anything other than a positive base-10 integer.
    """
    if "OPS_WORKERS" not in environ:
        return 1
    raw = environ["OPS_WORKERS"]
    if not raw or not raw.isascii() or not raw.isdigit() or int(raw) < 1:
        raise ValueError(
            f"OPS_WORKERS must be a positive integer, got {raw!r}. "
            "Set a positive integer or unset OPS_WORKERS for serial execution."
        )
    return int(raw)


def _probe(run: Path, actor: str) -> str | None:
    from beliefs.permit import Authority, WritePermit
    from beliefs.root import init_corpus_root, metadata_root_for

    corpus_root = run / "probe-corpus"
    try:
        init_corpus_root(corpus_root, authority=Authority(WritePermit.full(), actor))
        return None
    except Exception as refused:  # noqa: BLE001 - report the engine's refusal
        return f"{type(refused).__name__}: {refused}"
    finally:
        shutil.rmtree(corpus_root, ignore_errors=True)
        shutil.rmtree(metadata_root_for(corpus_root), ignore_errors=True)


def _summary_line(output: str) -> str:
    for raw in reversed(output.splitlines()):
        stripped = raw.strip().strip("=").strip()
        if stripped:
            return stripped
    return "-"


def _terminate_proc(proc: subprocess.Popen[str]) -> None:
    if proc.poll() is None:
        proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    if proc.stdout is not None:
        proc.stdout.close()


class _ProcessRegistry:
    """Track live child processes so an interrupt terminates every child before cleanup."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._active: set[subprocess.Popen[str]] = set()
        self._stopping = False

    def start(self, command: list[str], *, cwd: Path, env: dict[str, str]) -> subprocess.Popen[str] | None:
        with self._lock:
            if self._stopping:
                return None
            proc = subprocess.Popen(
                command,
                cwd=cwd,
                env=env,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                text=True,
            )
            self._active.add(proc)
            return proc

    def finish(self, proc: subprocess.Popen[str]) -> None:
        with self._lock:
            self._active.discard(proc)

    def terminate_all(self) -> None:
        with self._lock:
            self._stopping = True
            procs = list(self._active)
        for proc in procs:
            if proc.poll() is None:
                proc.terminate()
        for proc in procs:
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()
            if proc.stdout is not None:
                proc.stdout.close()


def _run_module(
    *,
    index: int,
    module: Path,
    python_root: Path,
    run: Path,
    base_env: Mapping[str, str],
    registry: _ProcessRegistry,
) -> tuple[str, int, str]:
    module_run = run / f"mod-{index:03d}-{module.stem}"
    module_run.mkdir(parents=True, exist_ok=True)
    environment = {
        **base_env,
        "XDG_CACHE_HOME": str(module_run / ".cache"),
        "BELIEFS_ACCEPTANCE_ROOT": str(module_run),
    }
    command = [
        sys.executable,
        "-m",
        "pytest",
        str(module),
        "-o",
        f"cache_dir={module_run / '.pytest_cache'}",
    ]
    proc = registry.start(command, cwd=python_root, env=environment)
    if proc is None:
        return (module.name, -1, "")
    try:
        output, _ = proc.communicate()
        returncode = proc.returncode if proc.returncode is not None else 1
        return (module.name, returncode, output or "")
    except BaseException:
        _terminate_proc(proc)
        raise
    finally:
        if proc.stdout is not None:
            proc.stdout.close()
        registry.finish(proc)


def _schedule_order(modules: list[Path], workers: int) -> list[tuple[int, Path]]:
    indexed = list(enumerate(modules, start=1))
    if workers <= 1:
        return indexed
    # Schedule larger modules first under concurrency to minimize straggler tail latency.
    return sorted(indexed, key=lambda item: (-item[1].stat().st_size, item[1].name))


def run_acceptance(*, python_root: Path, work: Path) -> int:
    try:
        workers = resolve_workers(os.environ)
    except ValueError as invalid:
        print(str(invalid), file=sys.stderr)
        return INVALID_WORKERS

    acceptance = python_root / "tests" / "acceptance"
    modules = sorted(acceptance.glob("test_*.py"))
    if not modules:
        print(
            f"no acceptance modules found under {acceptance}. This is an error, not a skip.",
            file=sys.stderr,
        )
        return NO_MODULES
    work.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="run-", dir=work))
    registry = _ProcessRegistry()
    try:
        refusal = _probe(run, "acceptance-probe")
        if refusal is not None:
            print(
                "acceptance cannot run here: its durable corpus prerequisite refused.\n"
                f"  {refusal}\n"
                "  Set BELIEFS_ACCEPTANCE_ROOT to a certified volume or recertify the tuple. "
                "This is an error, not a skip.",
                file=sys.stderr,
            )
            return PROBE_REFUSED

        pool_size = min(workers, len(modules))
        base_env = dict(os.environ)
        scheduled = _schedule_order(modules, pool_size)
        outcomes: dict[str, tuple[int, str]] = {}

        try:
            if pool_size == 1:
                for done_count, (index, module) in enumerate(scheduled, start=1):
                    print(f"[acceptance {done_count}/{len(modules)}] {module.name}", flush=True)
                    name, code, output = _run_module(
                        index=index,
                        module=module,
                        python_root=python_root,
                        run=run,
                        base_env=base_env,
                        registry=registry,
                    )
                    if output:
                        print(output, end="" if output.endswith("\n") else "\n", flush=True)
                    outcomes[name] = (code, _summary_line(output))
            else:
                print(
                    f"[acceptance] running {len(modules)} modules with {pool_size} workers",
                    flush=True,
                )
                pool = ThreadPoolExecutor(max_workers=pool_size)
                try:
                    futures = [
                        pool.submit(
                            _run_module,
                            index=index,
                            module=module,
                            python_root=python_root,
                            run=run,
                            base_env=base_env,
                            registry=registry,
                        )
                        for index, module in scheduled
                    ]
                    for done_count, future in enumerate(as_completed(futures), start=1):
                        name, code, output = future.result()
                        print(f"[acceptance {done_count}/{len(modules)}] {name}", flush=True)
                        if output:
                            print(output, end="" if output.endswith("\n") else "\n", flush=True)
                        outcomes[name] = (code, _summary_line(output))
                except BaseException:
                    registry.terminate_all()
                    raise
                finally:
                    pool.shutdown(wait=True, cancel_futures=True)
        except BaseException:
            registry.terminate_all()
            raise

        results = [(module.name, *outcomes[module.name]) for module in modules]
        failed = [(name, code) for name, code, _ in results if code != 0]
        passed_count = len(results) - len(failed)
        width = max(len(name) for name, _, _ in results)
        print(
            f"[acceptance summary] {len(results)} modules: {passed_count} passed, {len(failed)} failed",
            flush=True,
        )
        for name, code, summary in results:
            verdict = "PASS" if code == 0 else "FAIL"
            print(f"  {verdict}  {code:>6}  {name:<{width}}  {summary}", flush=True)
        if failed:
            listed = ", ".join(f"{name} (exit {code})" for name, code in failed)
            print(f"failed modules ({len(failed)}): {listed}", flush=True)
            return 1
        return 0
    finally:
        shutil.rmtree(run, ignore_errors=True)


def main(argv: list[str]) -> int:
    if argv:
        print(
            f"test-acceptance takes no arguments (got: {' '.join(argv)}). "
            "For a focused run use `just test-one tests/acceptance/<module>.py`. "
            "This is an error, not a narrowing.",
            file=sys.stderr,
        )
        return ARGUMENTS_REFUSED
    refusal = refuse_old_roots(os.environ)
    if refusal is not None:
        print(refusal, file=sys.stderr)
        return OLD_ROOT_REFUSED
    configured = os.environ.get("BELIEFS_ACCEPTANCE_ROOT")
    work = Path(configured) if configured else DEFAULT_ACCEPTANCE_ROOT
    return run_acceptance(python_root=Path(__file__).resolve().parents[1], work=work)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
