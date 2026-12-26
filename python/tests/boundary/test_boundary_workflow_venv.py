"""Workflow environment (workflow_venv) selection and refusal precedence."""

from __future__ import annotations

import os
import sys
from pathlib import Path
from typing import Any

import pytest
from authority import FULL, narrowed
from fixtures.boundary import _assessment, _NarrowPort
from fixtures_cut3 import (
    DATA_ADDRESS,
    SNAKEFILE_PRODUCTION,
    MemoryPort,
    definition,
    stage,
)
from fixtures_cut3 import memory_production as run_production

from beliefs import boundary
from beliefs.boundary import RunRefused, execute_production_run
from beliefs.recipe import CONFINED_POLICY, MINIMAL_POLICY, RecipeInput
from beliefs.report import CLOSED, completion
from beliefs.spec import Deterministic


# --- workflow_venv selection & refusal precedence ----------------------------
def _production_with(tmp_path: Path, port, **overrides):
    code, held = stage(tmp_path)
    data = held / "data.txt"
    kwargs: dict[str, Any] = {
        "inputs": (RecipeInput(role="transforms", dataset=DATA_ADDRESS, content=boundary._digest(data)),),
        "port": port,
        "boundary_policy": MINIMAL_POLICY,
        "parameters": {},
        "nondeterminism": Deterministic(),
        "definition": definition(snakefile=SNAKEFILE_PRODUCTION, family_streams={}),
        "code_roots": (code,),
        "held_inputs": {DATA_ADDRESS: data},
        "entrypoint": "code/workflow/Snakefile",
        "targets": ("outputs/result.txt",),
        "declared_outputs": ("outputs/result.txt",),
        "observer": "observer-1",
        "started_at": "2026-08-12T00:00:00Z",
        "host_realization": "host-a",
        "scratch_base": tmp_path / "scratch",
    }
    kwargs.update(overrides)
    return execute_production_run(**kwargs)


@pytest.mark.parametrize("shape", ["assessment", "production"])
@pytest.mark.parametrize("session_port", [False, True])
def test_workflow_venv_with_minimal_policy_refuses_policy_unconfined_before_intent(
    tmp_path, monkeypatch, shape, session_port
):
    from beliefs.session import routes as session_routes

    class RecordingPort(MemoryPort):
        authority = FULL
        run_staging = None

        def __init__(self) -> None:
            self.appended: list[bytes] = []
            self.executed: list[object] = []

        def append_intent(self, payload: bytes) -> str:
            self.appended.append(payload)
            return super().append_intent(payload)

        def execute(self, plan) -> None:
            self.executed.append(plan)

    port = RecordingPort()
    monkeypatch.setattr(session_routes, "is_session_port", lambda candidate: session_port and candidate is port)
    venv = tmp_path / "selected-venv"
    venv.mkdir()
    outcome = (
        _assessment(tmp_path, port, boundary_policy=MINIMAL_POLICY, workflow_venv=venv)
        if shape == "assessment"
        else _production_with(tmp_path, port, boundary_policy=MINIMAL_POLICY, workflow_venv=venv)
    )
    assert isinstance(outcome, RunRefused)
    assert outcome.reason == "policy-unconfined"
    assert outcome.intent is None and outcome.registration is None
    assert port.appended == []
    if session_port:
        assert outcome.report is None and port.executed == []
    else:
        assert outcome.report is not None and len(port.executed) == 1


@pytest.mark.parametrize("shape", ["assessment", "production"])
def test_workflow_venv_preserves_permit_and_unknown_policy_precedence(tmp_path, shape):
    from beliefs.recipe import BoundaryPolicy

    venv = tmp_path / "selected-venv"
    venv.mkdir()
    narrow = _NarrowPort(narrowed(kinds=("run", "act-report", "dataset"), families=("corpus-write",)))
    permit_outcome = (
        _assessment(tmp_path / "p", narrow, boundary_policy=MINIMAL_POLICY, workflow_venv=venv)
        if shape == "assessment"
        else _production_with(tmp_path / "p", narrow, boundary_policy=MINIMAL_POLICY, workflow_venv=venv)
    )
    assert isinstance(permit_outcome, RunRefused) and permit_outcome.reason == "permit-exceeded"

    unknown_policy = BoundaryPolicy(identity="boundary-policy/unknown-v9", scope_rule="scope-derivation/v1")
    port = MemoryPort()
    unknown_outcome = (
        _assessment(tmp_path / "u", port, boundary_policy=unknown_policy, workflow_venv=venv)
        if shape == "assessment"
        else _production_with(tmp_path / "u", port, boundary_policy=unknown_policy, workflow_venv=venv)
    )
    assert isinstance(unknown_outcome, RunRefused) and unknown_outcome.reason == "boundary-policy-unsupported"
    assert unknown_outcome.intent is None


@pytest.mark.parametrize("shape", ["assessment", "production"])
def test_invalid_workflow_venv_with_confined_policy_refuses_closure_unsupported_after_intent(
    tmp_path, monkeypatch, shape
):

    monkeypatch.setattr(boundary, "require_host", lambda: None)
    launches: list[object] = []
    monkeypatch.setattr(boundary, "launch_confined", lambda **kw: launches.append(kw))

    class RecordingPort(MemoryPort):
        authority = FULL
        run_staging = None

        def __init__(self) -> None:
            self.appended: list[bytes] = []
            self.fulfilled: list[object] = []

        def append_intent(self, payload: bytes) -> str:
            self.appended.append(payload)
            return super().append_intent(payload)

        def execute_fulfilling(self, plan, fulfills: str) -> str:
            self.fulfilled.append((plan, fulfills))
            return super().execute_fulfilling(plan, fulfills)

    port = RecordingPort()
    bad_venv = tmp_path / "not-a-venv"
    bad_venv.mkdir()
    export_dir = tmp_path / "export"
    export_dir.mkdir()
    outcome = (
        _assessment(tmp_path, port, boundary_policy=CONFINED_POLICY, workflow_venv=bad_venv)
        if shape == "assessment"
        else _production_with(
            tmp_path, port, boundary_policy=CONFINED_POLICY, workflow_venv=bad_venv, output_dir=export_dir
        )
    )
    assert isinstance(outcome, RunRefused)
    assert outcome.reason == "closure-unsupported"
    assert outcome.intent is not None and outcome.report is not None and outcome.registration is not None
    assert len(port.appended) == 1 and len(port.fulfilled) == 1
    assert launches == []
    assert list(export_dir.iterdir()) == []


@pytest.mark.parametrize("shape", ["assessment", "production"])
@pytest.mark.parametrize("damage", ["invalid_utf8_record", "unterminated_quote_record"])
def test_damaged_selected_venv_metadata_refuses_closure_unsupported_and_fulfills_intent(
    tmp_path, monkeypatch, shape, damage
):

    from beliefs.recipe import CONFINED_POLICY

    monkeypatch.setattr(boundary, "require_host", lambda: None)
    launches: list[object] = []
    monkeypatch.setattr(boundary, "launch_confined", lambda **kw: launches.append(kw))

    class RecordingPort(MemoryPort):
        authority = FULL
        run_staging = None

        def __init__(self) -> None:
            self.appended: list[bytes] = []
            self.fulfilled: list[object] = []

        def append_intent(self, payload: bytes) -> str:
            self.appended.append(payload)
            return super().append_intent(payload)

        def execute_fulfilling(self, plan, fulfills: str) -> str:
            self.fulfilled.append((plan, fulfills))
            return super().execute_fulfilling(plan, fulfills)

    # Build a structurally valid selected workflow venv with damaged RECORD metadata.
    real_exe = Path(os.path.realpath(sys.executable))
    version_dir = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    venv = tmp_path / "damaged-venv"
    (venv / "bin").mkdir(parents=True)
    site = venv / "lib" / version_dir / "site-packages"
    site.mkdir(parents=True)
    (venv / "pyvenv.cfg").write_text(
        f"home = {real_exe.parent}\n"
        "implementation = CPython\n"
        f"version_info = {sys.version_info[0]}.{sys.version_info[1]}\n"
        "include-system-site-packages = false\n",
        encoding="utf-8",
    )
    (venv / "bin" / "python").symlink_to(real_exe)
    (site / "snakemake").mkdir()
    (site / "snakemake" / "__init__.py").write_text("__version__ = '8.11.4'\n", encoding="utf-8")
    dist_info = site / "snakemake-8.11.4.dist-info"
    dist_info.mkdir()
    (dist_info / "METADATA").write_text("Metadata-Version: 2.1\nName: snakemake\nVersion: 8.11.4\n", encoding="utf-8")
    if damage == "invalid_utf8_record":
        (dist_info / "RECORD").write_bytes(b"\xff\xfe\xfd")
    else:
        (dist_info / "RECORD").write_text(
            'snakemake-8.11.4.dist-info/METADATA,"sha256=abc,10\nsnakemake/__init__.py,,\nsnakemake-8.11.4.dist-info/RECORD,,\n',
            encoding="utf-8",
        )

    port = RecordingPort()
    export_dir = tmp_path / "export"
    export_dir.mkdir()
    outcome = (
        _assessment(tmp_path, port, boundary_policy=CONFINED_POLICY, workflow_venv=venv)
        if shape == "assessment"
        else _production_with(
            tmp_path, port, boundary_policy=CONFINED_POLICY, workflow_venv=venv, output_dir=export_dir
        )
    )
    assert isinstance(outcome, RunRefused)
    assert outcome.reason == "closure-unsupported"
    assert outcome.intent is not None and outcome.report is not None and outcome.registration is not None
    assert completion(outcome.intent, (outcome.registration,), {outcome.report.identity(): outcome.report}) == CLOSED
    assert len(port.appended) == 1 and len(port.fulfilled) == 1
    assert launches == []
    assert list(export_dir.iterdir()) == []


@pytest.mark.parametrize("shape", ["assessment", "production"])
@pytest.mark.parametrize("param", ["planning_timeout", "execution_timeout"])
@pytest.mark.parametrize("bad,exc", [(True, TypeError), ("1", TypeError), (0, ValueError), (-2.0, ValueError)])
def test_execute_run_rejects_invalid_timeouts_before_intent(tmp_path, shape, param, bad, exc):

    class RecordingPort(MemoryPort):
        authority = FULL
        run_staging = None

        def __init__(self) -> None:
            self.appended: list[bytes] = []

        def append_intent(self, payload: bytes) -> str:
            self.appended.append(payload)
            return super().append_intent(payload)

    port = RecordingPort()
    with pytest.raises(exc):
        if shape == "assessment":
            _assessment(tmp_path, port, boundary_policy=CONFINED_POLICY, **{param: bad})
        else:
            _production_with(tmp_path, port, boundary_policy=CONFINED_POLICY, **{param: bad})
    assert port.appended == []


@pytest.mark.parametrize(
    "phase,output,expected_reason,expected_detail,excluded_detail",
    [
        ("planning", "", "the confined planning launch timed out after 1.5 s", "", None),
        (
            "execution",
            "  partial-line\n",
            "execution-failed",
            "the confined execution launch timed out after 2.5 s; sandbox output: partial-line",
            None,
        ),
        (
            "execution",
            "   \n",
            "execution-failed",
            "the confined execution launch timed out after 2.5 s",
            "sandbox output:",
        ),
    ],
)
def test_confined_boundary_maps_timed_out_launches_to_typed_refusals(
    tmp_path, monkeypatch, phase, output, expected_reason, expected_detail, excluded_detail
):
    from test_confinement import synthetic

    from beliefs.confinement import InstanceFacts, Launch
    from beliefs.recipe import CAPABILITIES, NAMESPACES

    env_root = tmp_path / "env"
    env_root.mkdir()
    captured = synthetic(env_root)
    monkeypatch.setattr(boundary, "require_host", lambda: None)
    monkeypatch.setattr(boundary, "capture_closure", lambda **kw: captured)
    monkeypatch.setattr(boundary, "materialize_snapshot", lambda captured, root: root)
    monkeypatch.setattr(boundary, "check_closure_intact", lambda **kw: None)
    monkeypatch.setattr(boundary, "read_plan", lambda path, **kw: ())
    monkeypatch.setattr(boundary, "check_checkpoint_declaration", lambda *a: None)
    monkeypatch.setattr(boundary, "resolve_targets", lambda *a: ())
    monkeypatch.setattr(boundary, "_confined_attestation", lambda **kw: None)
    facts = InstanceFacts(NAMESPACES, ())
    seen_timeouts: list[float] = []

    def fake_launch(*, timeout, **kw):
        seen_timeouts.append(timeout)
        if phase == "planning" or len(seen_timeouts) == 2:
            return Launch(-9, output, CAPABILITIES, facts, {}, timed_out=True)
        return Launch(0, "", CAPABILITIES, facts, {}, timed_out=False)

    monkeypatch.setattr(boundary, "launch_confined", fake_launch)
    outcome = run_production(
        tmp_path,
        boundary_policy=CONFINED_POLICY,
        planning_timeout=1.5,
        execution_timeout=2.5,
    )
    assert isinstance(outcome, RunRefused)
    assert outcome.reason == expected_reason
    if expected_detail:
        assert outcome.detail == expected_detail
    if excluded_detail is not None:
        assert excluded_detail not in outcome.detail
    assert seen_timeouts == ([1.5] if phase == "planning" else [1.5, 2.5])
