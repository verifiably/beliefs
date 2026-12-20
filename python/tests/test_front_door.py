"""Exercise the adopted front door without running the gates inside the gates.

Every case runs in an isolated fixture checkout (route_fixtures.Checkout) with stub
tools and an environment built key by key, never at the repository root.
"""

import json
import shlex
import sys
from pathlib import Path

import pytest
from route_fixtures import Checkout


@pytest.mark.parametrize(
    ("path", "recipe"),
    [
        ("AGENTS.md", "hook-pre-commit-docs"),
        ("tasks/task.md", "hook-pre-commit"),
        ("justfile", "hook-pre-commit"),
        ("README.md", "hook-pre-commit-docs"),
        ("docs/guide.md", "hook-pre-commit-docs"),
    ],
)
def test_staged_paths_choose_the_gate(tmp_path: Path, path: str, recipe: str) -> None:
    checkout = Checkout(tmp_path)
    checkout.capture_hook_recipe()
    staged = checkout.root / path
    staged.parent.mkdir(parents=True, exist_ok=True)
    if path != "justfile":
        staged.write_text("document\n")
    assert checkout.run("git", "add", "--", path).returncode == 0
    result = checkout.run("sh", ".githooks/pre-commit", stdin="")
    assert result.returncode == 0, result.stderr
    assert checkout.chosen() == recipe


def _push_lines(refs: tuple[str, ...]) -> str:
    return "".join(f"refs/heads/{ref} {'a' * 40} refs/heads/{ref} {'b' * 40}\n" for ref in refs)


@pytest.mark.parametrize(
    ("suite_refs", "remote", "refs", "recipe"),
    [
        ("refs/heads/main", "origin", ("main",), "hook-pre-push-fast"),
        ("refs/heads/main", "origin", ("feature",), "hook-pre-push"),
        ("refs/heads/main", "origin", ("main", "feature"), "hook-pre-push"),
        ("refs/heads/main", "backup", ("main",), "hook-pre-push"),
        ("refs/heads/main", "origin", (), "hook-pre-push"),
        ("refs/heads/*", "origin", ("feature/x",), "hook-pre-push-fast"),
        ("refs/heads/*", "backup", ("main",), "hook-pre-push"),
    ],
)
def test_push_refs_choose_the_gate(
    tmp_path: Path, suite_refs: str, remote: str, refs: tuple[str, ...], recipe: str
) -> None:
    # Each case declares its own coverage, so widening the live value moves no case.
    checkout = Checkout(tmp_path)
    checkout.set_suite_refs(suite_refs)
    checkout.capture_hook_recipe()
    stdin = _push_lines(refs)
    result = checkout.run("sh", ".githooks/pre-push", remote, "https://example.test/repo", stdin=stdin)
    assert result.returncode == 0, result.stderr
    assert checkout.chosen() == recipe
    assert (checkout.root / "refs.actual").read_text() == stdin


def _forwarding_runner(tmp_path: Path) -> Path:
    runner = tmp_path / "runner.py"
    runner.write_text("import json, sys\nprint(json.dumps(sys.argv[1:]))\nprint('1 passed in 0.01s')\n")
    return runner


def test_one_preserves_arguments_and_records_the_run(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    command = ("--set", "one_cmd", f"python3 {shlex.quote(str(_forwarding_runner(tmp_path)))}", "test-one")
    args = ["-k", "a and b", "tests/p q.py", "it's", "$HOME", "renders *"]
    result = checkout.just(*command, *args)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout.splitlines()[0]) == args
    row = checkout.rows()[-1]
    assert (row["target"], row["tests"]) == ("test-one", 1)
    assert [event[1][:2] for event in checkout.events() if event[0] == "host-budget"] == [["run", "--"]]
    assert checkout.just(*command).returncode != 0


_HYGIENE = ["ops-check", "ops-docs", "check-doc-links", "check-shipped-contracts", "tasks"]
_CHECK_CODE = ["uv", "uv", "uv", "npm", "npm"]
# check-code is not a broad target, so policy-off skips only the suites.
_BROAD_CHILDREN = {
    "hook-pre-commit": set(),
    "check": set(),
    "hook-pre-push": {"test"},
    "hook-pre-push-fast": {"test-push"},
}


def _outcomes(rows: list[dict]) -> list[tuple[str, str, str]]:
    return [(row["target"], row["execution"], row["execution_reason"]) for row in rows]


@pytest.mark.parametrize("recipe", sorted(_BROAD_CHILDREN))
def test_policy_off_keeps_hygiene_and_code_checks_and_skips_broad_children(tmp_path: Path, recipe: str) -> None:
    checkout = Checkout(tmp_path)
    checkout.policy()
    result = checkout.just(recipe)
    assert result.returncode == 0, result.stderr
    assert checkout.names() == _HYGIENE + _CHECK_CODE
    assert ("check-code", "ran", "default") in _outcomes(checkout.rows())
    skipped = [row for row in checkout.rows() if row["execution"] == "skipped"]
    assert {row["target"] for row in skipped} == _BROAD_CHILDREN[recipe]
    assert all(row[key] is None for row in skipped for key in ("exit", "tests", "selection", "slowest"))


@pytest.mark.parametrize("recipe", ["hook-pre-commit", "hook-pre-push", "hook-pre-push-fast"])
def test_failing_hygiene_stops_the_broad_children(tmp_path: Path, recipe: str) -> None:
    # No policy, so a started check-code would log uv.
    checkout = Checkout(tmp_path)
    checkout.env["FAIL_STEP"] = "ops-check"
    assert checkout.just(recipe).returncode != 0
    assert checkout.names() == ["ops-check"]
    assert [(row["target"], row["exit"]) for row in checkout.rows()] == [(recipe, 7)]


@pytest.mark.parametrize("recipe", ["hook-pre-push", "hook-pre-push-fast"])
def test_failing_code_check_stops_the_suite(tmp_path: Path, recipe: str) -> None:
    checkout = Checkout(tmp_path)
    checkout.env["FAIL_STEP"] = "uv"
    assert checkout.just(recipe).returncode != 0
    assert "host-budget" not in checkout.names()
    assert ("check-code", 7) in [(row["target"], row["exit"]) for row in checkout.rows()]


@pytest.mark.parametrize(
    ("recipe", "events", "targets"),
    [
        ("hook-pre-commit", _HYGIENE + _CHECK_CODE, ["hook-pre-commit", "check-code"]),
        (
            "hook-pre-push",
            _HYGIENE + _CHECK_CODE + ["host-budget", "uv", "npm"],
            ["hook-pre-push", "check-code", "test"],
        ),
        (
            "hook-pre-push-fast",
            _HYGIENE + _CHECK_CODE + ["host-budget", "uv", "npm"],
            ["hook-pre-push-fast", "check-code", "test-push"],
        ),
    ],
)
def test_enabled_hooks_run_every_child_in_order(
    tmp_path: Path, recipe: str, events: list[str], targets: list[str]
) -> None:
    # No .tt.toml: the state before activation and after a lost policy file.
    checkout = Checkout(tmp_path)
    result = checkout.just(recipe)
    assert result.returncode == 0, result.stderr
    assert checkout.names() == events
    assert _outcomes(checkout.rows()) == [(target, "ran", "default") for target in targets]


def test_test_full_records_one_forced_test_row(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    checkout.policy()
    result = checkout.just("test-full")
    assert result.returncode == 0, result.stderr
    assert _outcomes(checkout.rows()) == [("test", "ran", "forced")]
    checkout.env["FAIL_STEP"] = "uv"
    assert checkout.just("test-full").returncode != 0
    assert [(row["target"], row["exit"]) for row in checkout.rows()[1:]] == [("test", 7)]


def test_forced_gate_records_three_forced_rows(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    checkout.policy()
    checkout.env["TT_FORCE"] = "1"
    result = checkout.just("gate")
    assert result.returncode == 0, result.stderr
    assert _outcomes(checkout.rows()) == [
        ("check-hygiene", "ran", "forced"),
        ("check-code", "ran", "forced"),
        ("test", "ran", "forced"),
    ]
    before = len(checkout.rows())
    checkout.env["FAIL_STEP"] = "npm"
    assert checkout.just("gate").returncode != 0
    assert [(row["target"], row["exit"]) for row in checkout.rows()[before:]] == [
        ("check-hygiene", 0),
        ("check-code", 7),
    ]


@pytest.mark.parametrize(("target", "tool"), [("ci-python", "uv"), ("ci-typescript", "npm")])
def test_hosted_refuses_missing_force(tmp_path: Path, target: str, tool: str) -> None:
    checkout = Checkout(tmp_path)
    checkout.policy()
    checkout.env["GITHUB_ACTIONS"] = "true"
    result = checkout.just(target)
    assert result.returncode != 0 and "TT_FORCE=1" in result.stderr
    assert checkout.events() == [] and checkout.rows() == []
    checkout.env.update(TT_FORCE="1", FAIL_STEP=tool)
    assert checkout.just(target).returncode != 0
    assert checkout.rows()[-1]["exit"] == 7


def test_nested_hosted_refuses_missing_force(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    checkout.policy()
    with (checkout.root / "justfile").open("a") as justfile:
        justfile.write("\nnested:\n    {{tt}} outer -- just ci-python\n")
    checkout.env["GITHUB_ACTIONS"] = "true"
    result = checkout.just("nested")
    assert result.returncode != 0 and "TT_FORCE=1" in result.stderr
    assert checkout.events() == []
    rows = checkout.rows()
    assert [(row["target"], row["execution"]) for row in rows] == [("outer", "ran")] and rows[0]["exit"] != 0
    checkout.env.update(TT_FORCE="1", FAIL_STEP="uv")
    assert checkout.just("nested").returncode != 0
    assert checkout.rows()[-1]["exit"] == 7


def test_focused_route_runs_under_policy_off(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    checkout.policy()
    runner = _forwarding_runner(tmp_path)
    result = checkout.just("--set", "one_cmd", f"python3 {shlex.quote(str(runner))}", "test-one", "tests/a.py")
    assert result.returncode == 0, result.stderr
    assert _outcomes(checkout.rows()) == [("test-one", "ran", "default")]


_WARNING = "remote full-suite coverage is not declared for this push"
_MAIN = f"refs/heads/main {'1' * 40} refs/heads/main {'2' * 40}\n"


@pytest.mark.parametrize(
    ("policy", "remote", "force", "recipe", "warns"),
    [
        (True, "backup", False, "hook-pre-push", True),
        (False, "backup", False, "hook-pre-push", False),
        (True, "origin", False, "hook-pre-push-fast", False),
        (True, "backup", True, "hook-pre-push", False),
    ],
)
def test_uncovered_push_warns_only_under_policy_off(
    tmp_path: Path, policy: bool, remote: str, force: bool, recipe: str, warns: bool
) -> None:
    checkout = Checkout(tmp_path)
    if policy:
        checkout.policy()
    if force:
        checkout.env["TT_FORCE"] = "1"
    checkout.capture_hook_recipe()
    result = checkout.run("sh", ".githooks/pre-push", remote, "https://example.test/repo", stdin=_MAIN)
    assert result.returncode == 0, result.stderr
    assert checkout.chosen() == recipe
    assert (_WARNING in result.stderr) is warns


def test_unreadable_policy_refuses_push(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    (checkout.root / ".tt.toml").write_text('automatic_broad = "no"\nbroad_targets = ["test"]\n')
    checkout.capture_hook_recipe()
    result = checkout.run("sh", ".githooks/pre-push", "backup", "https://example.test/repo", stdin=_MAIN)
    assert result.returncode == 2
    assert "cannot inspect test execution policy" in result.stderr
    assert checkout.chosen() is None


@pytest.mark.parametrize(
    ("stage", "force", "warns"),
    [
        ("experimental", False, True),
        ("pre-release", False, True),
        ("supported", False, False),
        ("pre-release", True, False),
    ],
)
def test_uncovered_push_warns_under_stage_derived_policy_without_tt_toml(
    tmp_path: Path, stage: str, force: bool, warns: bool
) -> None:
    checkout = Checkout(tmp_path)
    checkout.env["FIXTURE_STAGE"] = stage
    if force:
        checkout.env["TT_FORCE"] = "1"
    checkout.capture_hook_recipe()
    result = checkout.run("sh", ".githooks/pre-push", "backup", "https://example.test/repo", stdin=_MAIN)
    assert result.returncode == 0, result.stderr
    assert checkout.chosen() == "hook-pre-push"
    assert (_WARNING in result.stderr) is warns


def test_invalid_stage_without_tt_toml_refuses_push(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    checkout.env["FIXTURE_STAGE"] = "invalid"
    checkout.capture_hook_recipe()
    result = checkout.run("sh", ".githooks/pre-push", "backup", "https://example.test/repo", stdin=_MAIN)
    assert result.returncode == 2
    assert "cannot inspect test execution policy" in result.stderr
    assert checkout.chosen() is None


def test_tt_force_bypasses_stage_lookup_but_still_validates_tt_toml(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    checkout.env["FIXTURE_STAGE"] = "invalid"
    checkout.env["TT_FORCE"] = "1"
    checkout.capture_hook_recipe()
    forced = checkout.run("sh", ".githooks/pre-push", "backup", "https://example.test/repo", stdin=_MAIN)
    assert forced.returncode == 0, forced.stderr
    assert checkout.chosen() == "hook-pre-push"
    assert _WARNING not in forced.stderr

    (checkout.root / "chosen").unlink()
    (checkout.root / ".tt.toml").write_text('automatic_broad = "no"\nbroad_targets = ["test"]\n')
    refused = checkout.run("sh", ".githooks/pre-push", "backup", "https://example.test/repo", stdin=_MAIN)
    assert refused.returncode == 2
    assert "cannot inspect test execution policy" in refused.stderr
    assert checkout.chosen() is None


@pytest.mark.parametrize(
    ("refs", "coverage", "recipe"),
    [
        ("malformed\n", "refs/heads/*", "hook-pre-push"),
        (_MAIN + "\n", "refs/heads/*", "hook-pre-push"),
        (f"local {'0' * 40} refs/heads/gone {'2' * 40}\n", "refs/heads/*", "hook-pre-push-fast"),
        (_MAIN, "", "hook-pre-push"),
        (_MAIN + f"local {'1' * 40} refs/tags/other {'2' * 40}\n", "refs/heads/*", "hook-pre-push"),
    ],
)
def test_push_validates_every_ref_and_preserves_bytes(tmp_path: Path, refs: str, coverage: str, recipe: str) -> None:
    checkout = Checkout(tmp_path)
    checkout.policy()
    checkout.set_suite_refs(coverage)
    checkout.capture_hook_recipe()
    result = checkout.run("sh", ".githooks/pre-push", "origin", "https://example.test/repo", stdin=refs)
    assert result.returncode == 0, result.stderr
    assert checkout.chosen() == recipe
    assert (checkout.root / "refs.actual").read_text() == refs


def test_hook_clears_git_local_environment(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    checkout.policy()
    checkout.env["GIT_DIR"] = str(checkout.root / ".git")
    checkout.env["GIT_WORK_TREE"] = str(checkout.root)
    result = checkout.run("sh", ".githooks/pre-push", "origin", "git@example.invalid:repo", stdin="bad\n")
    assert result.returncode == 0, result.stderr
    children = [event for event in checkout.events() if event[0] != "ssh"]
    assert [event[0] for event in children] == _HYGIENE + _CHECK_CODE
    assert all(event[3] is None for event in children)


def test_missing_keepalive_refuses_before_the_gate(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    checkout.capture_hook_recipe()
    checkout.env["SSH_INTERVAL"] = "0"
    result = checkout.run("sh", ".githooks/pre-push", "origin", "git@example.invalid:repo", stdin=_MAIN)
    assert result.returncode == 1
    assert checkout.chosen() is None
    assert [event[1] for event in checkout.events()] == [["-G", "example.invalid"]]


def test_check_code_suppresses_only_pyright_update_notifier(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    recorded = checkout.root / "uv-env.jsonl"
    (checkout.root / "bin/uv").write_text(
        f"#!{sys.executable}\n"
        "import json, os, sys\n"
        f"with open({str(recorded)!r}, 'a') as f:\n"
        "    f.write(json.dumps([sys.argv[1:], os.environ.get('PYRIGHT_PYTHON_IGNORE_WARNINGS')]) + '\\n')\n"
    )
    result = checkout.just("check-code")
    assert result.returncode == 0, result.stderr
    calls = [json.loads(line) for line in recorded.read_text().splitlines()]
    assert calls == [
        [["run", "--frozen", "ruff", "check", "."], None],
        [["run", "--frozen", "ruff", "format", "--check", "."], None],
        [["run", "--frozen", "pyright"], "1"],
    ]


@pytest.mark.parametrize("var", ["one_cmd", "py_fast_cmd", "ts_fast_cmd", "ts_test_cmd"])
def test_junit_commands_fail_without_tt_before_starting_runner(tmp_path: Path, var: str) -> None:
    checkout = Checkout(tmp_path)
    evaluated = checkout.just("--evaluate", var)
    assert evaluated.returncode == 0, evaluated.stderr
    command = evaluated.stdout
    if var == "one_cmd":
        result = checkout.run("sh", "-c", f'{command} "$@"', "test-one", "tests/a.py")
    else:
        result = checkout.run("sh", "-c", command)
    assert result.returncode != 0
    assert "TT_JUNIT_DIR" in result.stderr and "run through tt" in result.stderr
    assert checkout.events() == []


def _junit_writer_stub(name: str, summary: str, testcase: str, seconds: float) -> str:
    return (
        f"#!{sys.executable}\n"
        "import json, os, pathlib, sys\n"
        f"name = {name!r}\n"
        "args = sys.argv[1:]\n"
        "with open(os.environ['EVENTS'], 'a') as f:\n"
        "    f.write(json.dumps([name, args, os.getcwd(), os.environ.get('GIT_DIR')]) + '\\n')\n"
        "junit_dir = os.environ.get('TT_JUNIT_DIR')\n"
        "assert junit_dir, 'TT_JUNIT_DIR missing'\n"
        "xml_path = None\n"
        "for arg in args:\n"
        "    if arg.startswith('--junitxml='):\n"
        "        xml_path = pathlib.Path(arg.split('=', 1)[1])\n"
        "    elif arg.startswith('--outputFile.junit='):\n"
        "        xml_path = pathlib.Path(arg.split('=', 1)[1])\n"
        "assert xml_path is not None, f'missing JUnit flag in {args!r}'\n"
        "assert xml_path.parent == pathlib.Path(junit_dir), (xml_path, junit_dir)\n"
        f'xml_path.write_text(\'<testsuites><testsuite name="s"><testcase classname="m" name="{testcase}" time="{seconds}"/></testsuite></testsuites>\\n\')\n'
        f"print({summary!r})\n"
    )


def test_default_test_one_writes_junit_and_records_slowest(tmp_path: Path) -> None:
    checkout = Checkout(tmp_path)
    stub = checkout.root / "bin/uv"
    stub.write_text(_junit_writer_stub("uv", "1 passed in 0.12s", "test_one_slow", 0.12))
    stub.chmod(0o755)
    result = checkout.just("test-one", "tests/test_front_door.py")
    assert result.returncode == 0, result.stdout + result.stderr
    row = checkout.rows()[-1]
    assert row["target"] == "test-one"
    assert row["slowest"] == [{"test": "m › test_one_slow", "seconds": 0.12}]


@pytest.mark.parametrize(("recipe", "ts_tool"), [("test-fast", "npx"), ("test", "npm")])
def test_suite_recipes_pass_junit_flags_and_record_slowest(tmp_path: Path, recipe: str, ts_tool: str) -> None:
    checkout = Checkout(tmp_path)
    uv_stub = checkout.root / "bin/uv"
    uv_stub.write_text(_junit_writer_stub("uv", "1 passed in 0.40s", "test_py_slow", 0.4))
    uv_stub.chmod(0o755)
    ts_stub = checkout.root / "bin" / ts_tool
    ts_stub.write_text(_junit_writer_stub(ts_tool, "Tests  1 passed (1)", "ts_slow", 0.25))
    ts_stub.chmod(0o755)
    result = checkout.just(recipe)
    assert result.returncode == 0, result.stdout + result.stderr
    row = checkout.rows()[-1]
    assert row["target"] == recipe
    assert row["slowest"] == [
        {"test": "m › test_py_slow", "seconds": 0.4},
        {"test": "m › ts_slow", "seconds": 0.25},
    ]
    ts_args = next(event[1] for event in checkout.events() if event[0] == ts_tool)
    if ts_tool == "npm":
        assert ts_args[:4] == ["test", "--", "--reporter=default", "--reporter=junit"]
    else:
        assert "--reporter=default" in ts_args and "--reporter=junit" in ts_args


def test_documented_vitest_one_cmd_records_slowest_and_requires_tt(tmp_path: Path) -> None:
    import re

    from route_fixtures import ROOT

    pattern = re.compile(r"just --set one_cmd '([^']+)' test-one")
    docs = ("AGENTS.md", "docs/development.md", "ts/AGENTS.md")
    commands = {}
    for doc in docs:
        match = pattern.search((ROOT / doc).read_text(encoding="utf-8"))
        assert match is not None, f"{doc} must document single-quoted Vitest one_cmd"
        commands[doc] = match.group(1)
    one_cmd = commands["AGENTS.md"]
    assert all(cmd == one_cmd for cmd in commands.values()), commands

    checkout = Checkout(tmp_path)
    without_tt = checkout.run("sh", "-c", f'{one_cmd} "$@"', "test-one", "tests/a.test.ts")
    assert without_tt.returncode != 0
    assert "TT_JUNIT_DIR" in without_tt.stderr and "run through tt" in without_tt.stderr
    assert checkout.events() == []

    npx_stub = checkout.root / "bin/npx"
    npx_stub.write_text(_junit_writer_stub("npx", "Tests  1 passed (1)", "vitest_one_slow", 0.33))
    npx_stub.chmod(0o755)
    result = checkout.just("--set", "one_cmd", one_cmd, "test-one", "tests/a.test.ts", "-t", "a case")
    assert result.returncode == 0, result.stdout + result.stderr
    row = checkout.rows()[-1]
    assert row["target"] == "test-one"
    assert row["slowest"] == [{"test": "m › vitest_one_slow", "seconds": 0.33}]
    npx_args = checkout.events()[-1][1]
    assert npx_args[-3:] == ["tests/a.test.ts", "-t", "a case"]
