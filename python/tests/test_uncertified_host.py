"""The opt-in that lets CI report a missing capability instead of failing.

The conversion itself is exercised by every capability-dependent test on a
runner; what is easy to get wrong, and cheap to pin here, is the gate in front
of it. Anything but an explicit "1" must leave the suite closed, because a
half-set variable disarming the gate is the failure nobody would notice.
"""

import subprocess
import sys
from pathlib import Path

import pytest
from atoms.core.errors import CapabilityUnavailable
from fixtures.base_repin import frozen
from uncertified_host import UNCERTIFIED_HOST_VAR, uncertified_host


def test_only_an_explicit_one_declares_an_uncertified_host():
    assert uncertified_host({UNCERTIFIED_HOST_VAR: "1"})


def test_absent_empty_or_stray_values_keep_the_suite_closed():
    for value in ("", "0", "yes", "true", "TRUE", " 1", "1 "):
        assert not uncertified_host({UNCERTIFIED_HOST_VAR: value}), value
    assert not uncertified_host({})


def test_frozen_propagates_genuine_capability_unavailable(tmp_path):
    detail = "7.0.0-1020-azure ext4 nobarrier"
    with pytest.raises(CapabilityUnavailable) as caught:
        frozen(
            tmp_path,
            f"from atoms.core.errors import CapabilityUnavailable\nraise CapabilityUnavailable({detail!r})\n",
        )
    assert detail in str(caught.value)
    assert sorted(p.name for p in tmp_path.iterdir()) == ["home"]


@pytest.mark.parametrize(
    "source",
    [
        "raise RuntimeError('unrelated failure')\n",
        "class CapabilityUnavailable(Exception): pass\nraise CapabilityUnavailable('spoofed')\n",
        "raise SystemExit(86)\n",
    ],
    ids=["runtime-error", "spoofed-capability-class", "bare-sentinel-exit"],
)
def test_frozen_keeps_unrelated_failures_as_called_process_error(tmp_path, source):
    with pytest.raises(subprocess.CalledProcessError):
        frozen(tmp_path, source)


@pytest.mark.parametrize(
    "flag, source, expected_outcome, expected_error",
    [
        (
            "1",
            "from atoms.core.errors import CapabilityUnavailable\nraise CapabilityUnavailable('ext4 nobarrier')\n",
            "skipped",
            None,
        ),
        (
            None,
            "from atoms.core.errors import CapabilityUnavailable\nraise CapabilityUnavailable('ext4 nobarrier')\n",
            "failed",
            "CapabilityUnavailable",
        ),
        (
            "0",
            "from atoms.core.errors import CapabilityUnavailable\nraise CapabilityUnavailable('ext4 nobarrier')\n",
            "failed",
            "CapabilityUnavailable",
        ),
        ("1", "raise RuntimeError('unrelated failure')\n", "failed", "CalledProcessError"),
        ("1", "raise SystemExit(86)\n", "failed", "CalledProcessError"),
    ],
    ids=[
        "uncertified-1-skips-genuine",
        "flag-absent-fails-closed",
        "flag-0-fails-closed",
        "uncertified-1-fails-runtime-error",
        "uncertified-1-fails-bare-exit-86",
    ],
)
def test_frozen_conftest_hook_skips_only_genuine_capability_under_explicit_flag(
    tmp_path, flag, source, expected_outcome, expected_error
):
    tests_dir = Path(__file__).resolve().parent
    probe = tmp_path / "test_frozen_probe.py"
    work = tmp_path / "work"
    work.mkdir()
    probe.write_text(
        f"from pathlib import Path\n"
        f"from fixtures.base_repin import frozen\n"
        f"def test_probe():\n"
        f"    frozen(Path({str(work)!r}), {source!r})\n",
        encoding="utf-8",
    )
    home = tmp_path / "pytest-home"
    home.mkdir()
    tools_dir = tests_dir.parent / "tools"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONPATH": f"{tests_dir}:{tools_dir}"}
    if flag is not None:
        env[UNCERTIFIED_HOST_VAR] = flag
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-rs",
            "-o",
            "addopts=",
            "-p",
            "no:cacheprovider",
            "-p",
            "conftest",
            str(probe),
        ],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
    )
    output = result.stdout + "\n" + result.stderr
    if expected_outcome == "skipped":
        assert result.returncode == 0, output
        assert "1 skipped" in output and "certified tuple unavailable on this host: ext4 nobarrier" in output, output
    else:
        assert result.returncode == 1, output
        assert "1 failed" in output and "skipped" not in output and expected_error in output, output
