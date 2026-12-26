"""Shared port, assessment, and engine-refusal helpers for boundary tests."""

from __future__ import annotations

from typing import Any

from fixtures_cut3 import (
    DATA_ADDRESS,
    READS_ADDRESS,
    MemoryPort,
    definition,
    freeze_context,
    spec_draft,
    spec_rules,
    stage,
)

import beliefs.boundary as _boundary
from beliefs.boundary import execute_assessment_run
from beliefs.recipe import MINIMAL_POLICY
from beliefs.spec import freeze

__all__ = ["_NarrowPort", "_assessment", "_forbid_engines"]


class _NarrowPort(MemoryPort):
    def __init__(self, authority):
        self.authority = authority
        self.appended = []

    def append_intent(self, payload: bytes) -> str:
        self.appended.append(payload)
        return super().append_intent(payload)

    def execute(self, plan) -> None:
        raise AssertionError("a refused run must not write")

    def execute_fulfilling(self, plan, fulfills: str) -> str:
        raise AssertionError("a refused run must not write")


def _assessment(tmp_path, port, **overrides):
    code, held = stage(tmp_path)
    kwargs: dict[str, Any] = {
        "spec": freeze(spec_draft(), held_rules=spec_rules(), **freeze_context()),
        "port": port,
        "boundary_policy": MINIMAL_POLICY,
        "definition": definition(),
        "code_roots": (code,),
        "held_inputs": {DATA_ADDRESS: held / "data.txt", READS_ADDRESS: held / "palette.txt"},
        "entrypoint": "code/workflow/Snakefile",
        "targets": ("outputs/result.txt",),
        "declared_outputs": ("outputs/result.txt",),
        "observer": "observer-1",
        "started_at": "2026-08-12T00:00:00Z",
        "host_realization": "host-a",
        "scratch_base": tmp_path / "scratch",
    }
    kwargs.update(overrides)
    return execute_assessment_run(**kwargs)


def _forbid_engines(monkeypatch):
    def _never_engine(*args, **kwargs):
        raise AssertionError("engine must not launch when staged input digest check refuses")

    monkeypatch.setattr(_boundary, "run_engine", _never_engine)
    monkeypatch.setattr(_boundary, "launch_confined", _never_engine)
