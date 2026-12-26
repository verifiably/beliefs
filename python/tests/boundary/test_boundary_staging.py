"""Staged input digest enforcement and multi-resource staging verification."""

from __future__ import annotations

from pathlib import Path

import pytest
from fixtures.boundary import _forbid_engines
from fixtures_cut3 import (
    DATA_ADDRESS,
    MEMORY_PORT,
    READS_ADDRESS,
    SNAKEFILE_PRODUCTION,
    definition,
    freeze_context,
    spec_draft,
    spec_rules,
    stage,
)

import beliefs.boundary as _boundary
from beliefs.boundary import RunMinted, RunRefused, execute_assessment_run, execute_production_run
from beliefs.errors import MalformedClosure
from beliefs.recipe import CONFINED_POLICY, MINIMAL_POLICY, RecipeInput
from beliefs.report import CLOSED, completion
from beliefs.spec import Deterministic, SpecInput, freeze

# --- staged input digest enforcement (beliefs-246cde) -------------------


def test_assessment_run_refuses_mismatched_expected_input_before_planning_or_execution(tmp_path, monkeypatch):
    code, held = stage(tmp_path / "mismatched")
    spec = freeze(spec_draft(), held_rules=spec_rules(), **freeze_context())
    supplied = {DATA_ADDRESS: held / "data.txt", READS_ADDRESS: held / "palette.txt"}

    _forbid_engines(monkeypatch)
    outcome = execute_assessment_run(
        spec=spec,
        port=MEMORY_PORT,
        boundary_policy=MINIMAL_POLICY,
        definition=definition(),
        code_roots=(code,),
        held_inputs=supplied,
        expected_inputs={DATA_ADDRESS: "sha256:" + "0" * 64},
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=tmp_path / "mismatched" / "scratch",
        cores=1,
    )
    assert isinstance(outcome, RunRefused)
    assert "does not match expected" in outcome.reason
    assert outcome.intent is not None
    assert outcome.report is not None
    assert outcome.registration is not None
    assert completion(outcome.intent, (outcome.registration,), {outcome.report.identity(): outcome.report}) == CLOSED

    monkeypatch.undo()
    code_ok, held_ok = stage(tmp_path / "matching")
    matching = execute_assessment_run(
        spec=spec,
        port=MEMORY_PORT,
        boundary_policy=MINIMAL_POLICY,
        definition=definition(),
        code_roots=(code_ok,),
        held_inputs={DATA_ADDRESS: held_ok / "data.txt", READS_ADDRESS: held_ok / "palette.txt"},
        expected_inputs={DATA_ADDRESS: _boundary._digest(held_ok / "data.txt")},
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=tmp_path / "matching" / "scratch",
        cores=1,
    )
    assert isinstance(matching, RunMinted)


def test_stage_inputs_hashes_copied_staged_bytes_not_source_file(tmp_path, monkeypatch):
    import shutil as _shutil

    code, held = stage(tmp_path)
    source_path = held / "data.txt"
    expected_digest = _boundary._digest(source_path)
    real_copy2 = _shutil.copy2

    def tampered_copy2(src, dst, *args, **kwargs):
        result = real_copy2(src, dst, *args, **kwargs)
        if Path(src) == source_path:
            Path(dst).write_bytes(b"tampered-during-copy\n")
        return result

    monkeypatch.setattr(_boundary.shutil, "copy2", tampered_copy2)
    _forbid_engines(monkeypatch)
    outcome = execute_assessment_run(
        spec=freeze(spec_draft(), held_rules=spec_rules(), **freeze_context()),
        port=MEMORY_PORT,
        boundary_policy=MINIMAL_POLICY,
        definition=definition(),
        code_roots=(code,),
        held_inputs={DATA_ADDRESS: source_path, READS_ADDRESS: held / "palette.txt"},
        expected_inputs={DATA_ADDRESS: expected_digest},
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=tmp_path / "scratch",
        cores=1,
    )
    assert _boundary._digest(source_path) == expected_digest
    assert isinstance(outcome, RunRefused)
    assert "does not match expected" in outcome.reason


@pytest.mark.parametrize("policy", [MINIMAL_POLICY, CONFINED_POLICY])
def test_planning_restage_refuses_source_mutated_after_initial_staging_and_cleans_planning_dir(
    tmp_path, monkeypatch, policy
):
    code, held = stage(tmp_path)
    source_path = held / "data.txt"
    scratch_base = tmp_path / "scratch"
    real_stage_inputs = _boundary._stage_inputs
    calls = 0

    def mutating_stage_inputs(*args, **kwargs):
        nonlocal calls
        calls += 1
        result = real_stage_inputs(*args, **kwargs)
        if calls == 1:
            source_path.write_bytes(b"mutated-before-planning\n")
        return result

    if policy == CONFINED_POLICY:
        monkeypatch.setattr(_boundary, "materialize_snapshot", lambda captured, root: root)
        # The host probe would refuse the run before staging where bwrap cannot run (as on hosted CI).
        monkeypatch.setattr(_boundary, "require_host", lambda: None)
    monkeypatch.setattr(_boundary, "_stage_inputs", mutating_stage_inputs)
    _forbid_engines(monkeypatch)

    outcome = execute_assessment_run(
        spec=freeze(spec_draft(), held_rules=spec_rules(), **freeze_context()),
        port=MEMORY_PORT,
        boundary_policy=policy,
        definition=definition(),
        code_roots=(code,),
        held_inputs={DATA_ADDRESS: source_path, READS_ADDRESS: held / "palette.txt"},
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=scratch_base,
        cores=1,
    )
    assert calls == 2
    assert isinstance(outcome, RunRefused)
    assert "does not match expected" in outcome.reason
    assert list(scratch_base.glob("planning-*")) == []


@pytest.mark.parametrize(
    ("bad_expected", "expected_Fragment"),
    [
        (["not-a-mapping"], "expected_inputs must be a mapping"),
        ({}, f"expected input {DATA_ADDRESS!r} is missing content identity"),
        ({DATA_ADDRESS: "not-a-sha256"}, f"expected input {DATA_ADDRESS!r} has malformed content identity"),
    ],
)
def test_stage_inputs_refuses_malformed_or_incomplete_expected_inputs(
    tmp_path, monkeypatch, bad_expected, expected_Fragment
):
    code, held = stage(tmp_path)
    _forbid_engines(monkeypatch)
    outcome = execute_assessment_run(
        spec=freeze(spec_draft(), held_rules=spec_rules(), **freeze_context()),
        port=MEMORY_PORT,
        boundary_policy=MINIMAL_POLICY,
        definition=definition(),
        code_roots=(code,),
        held_inputs={DATA_ADDRESS: held / "data.txt", READS_ADDRESS: held / "palette.txt"},
        expected_inputs=bad_expected,  # type: ignore[arg-type]
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=tmp_path / "scratch",
        cores=1,
    )
    assert isinstance(outcome, RunRefused)
    assert expected_Fragment in outcome.reason


@pytest.mark.parametrize("bad_expected", [["not-a-mapping"], "not-a-mapping", 123])
def test_bind_recipe_inputs_refuses_non_mapping_expected_inputs_on_empty_inputs(tmp_path, bad_expected):
    single = tmp_path / "single"
    double = tmp_path / "double"
    single.mkdir()
    double.mkdir()
    bound = _boundary._bind_recipe_inputs((), bad_expected)  # type: ignore[arg-type]
    with pytest.raises(MalformedClosure, match="expected_inputs must be a mapping"):
        _boundary._stage_inputs((), {}, single, bound, staged_trees=[])
    rebound = _boundary._bind_recipe_inputs((), bound)
    with pytest.raises(MalformedClosure, match="expected_inputs must be a mapping"):
        _boundary._stage_inputs((), {}, double, rebound, staged_trees=[])


def test_production_run_checks_expected_inputs_and_planning_restage(tmp_path, monkeypatch):
    code, held = stage(tmp_path / "disagree", snakefile=SNAKEFILE_PRODUCTION)
    actual_digest = _boundary._digest(held / "data.txt")
    _forbid_engines(monkeypatch)

    disagree = execute_production_run(
        inputs=(RecipeInput(role="transforms", dataset=DATA_ADDRESS, content=actual_digest),),
        parameters={},
        nondeterminism=Deterministic(),
        port=MEMORY_PORT,
        boundary_policy=MINIMAL_POLICY,
        definition=definition(snakefile=SNAKEFILE_PRODUCTION),
        code_roots=(code,),
        held_inputs={DATA_ADDRESS: held / "data.txt", READS_ADDRESS: held / "palette.txt"},
        expected_inputs={DATA_ADDRESS: "sha256:" + "b" * 64},
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=tmp_path / "disagree" / "scratch",
        cores=1,
    )
    assert isinstance(disagree, RunRefused)
    assert "does not match recipe input" in disagree.reason

    code_m, held_m = stage(tmp_path / "missing", snakefile=SNAKEFILE_PRODUCTION)
    missing = execute_production_run(
        inputs=(RecipeInput(role="transforms", dataset=DATA_ADDRESS, content=actual_digest),),
        parameters={},
        nondeterminism=Deterministic(),
        port=MEMORY_PORT,
        boundary_policy=MINIMAL_POLICY,
        definition=definition(snakefile=SNAKEFILE_PRODUCTION),
        code_roots=(code_m,),
        held_inputs={DATA_ADDRESS: held_m / "data.txt", READS_ADDRESS: held_m / "palette.txt"},
        expected_inputs={},
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=tmp_path / "missing" / "scratch",
        cores=1,
    )
    assert isinstance(missing, RunRefused)
    assert f"expected input {DATA_ADDRESS!r} is missing content identity" in missing.reason

    code_c, held_c = stage(tmp_path / "conflict", snakefile=SNAKEFILE_PRODUCTION)
    conflict = execute_production_run(
        inputs=(
            RecipeInput(role="transforms", dataset=DATA_ADDRESS, content=actual_digest),
            RecipeInput(role="reads", dataset=DATA_ADDRESS, content="sha256:" + "c" * 64),
        ),
        parameters={},
        nondeterminism=Deterministic(),
        port=MEMORY_PORT,
        boundary_policy=MINIMAL_POLICY,
        definition=definition(snakefile=SNAKEFILE_PRODUCTION),
        code_roots=(code_c,),
        held_inputs={DATA_ADDRESS: held_c / "data.txt", READS_ADDRESS: held_c / "palette.txt"},
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=tmp_path / "conflict" / "scratch",
        cores=1,
    )
    assert isinstance(conflict, RunRefused)
    assert "recipe inputs disagree on content identity" in conflict.reason


# --- multi-resource input staging & two-pass member verification (beliefs-98f1d7) ---

from beliefs.dataset import DatasetDeclaration, ResourceDeclaration, dataset_address

SNAKEFILE_MULTI_RESOURCE = """\
import pathlib

rule transform:
    input: "inputs/tables/expression.tsv", "inputs/tables/clinical.tsv"
    output: "outputs/result.txt"
    run:
        expr = pathlib.Path(input[0]).read_text()
        clin = pathlib.Path(input[1]).read_text()
        pathlib.Path(output[0]).write_text((expr + "|" + clin).upper())
"""

SNAKEFILE_SINGLE_NESTED_MEMBER = """\
import pathlib

rule transform:
    input: "inputs/tables/clinical.tsv"
    output: "outputs/result.txt"
    run:
        assert not pathlib.Path("inputs/clinical.tsv").exists()
        clin = pathlib.Path(input[0]).read_text()
        pathlib.Path(output[0]).write_text(clin.upper())
"""


def _stage_package_files(tmp_path: Path) -> tuple[Path, Path]:
    pkg_dir = tmp_path / "pkg"
    pkg_dir.mkdir(parents=True, exist_ok=True)
    expr_path = pkg_dir / "expression.tsv"
    clin_path = pkg_dir / "clinical.tsv"
    expr_path.write_text("gene\ttpm\nTP53\t42\n")
    clin_path.write_text("sample\tarm\nS1\tA\n")
    return expr_path, clin_path


def test_boundary_stages_multi_resource_dataset_and_folds_content_digest(tmp_path):
    code, _ = stage(tmp_path, snakefile=SNAKEFILE_MULTI_RESOURCE)
    expr_path, clin_path = _stage_package_files(tmp_path)
    expr_digest = _boundary._digest(expr_path)
    clin_digest = _boundary._digest(clin_path)
    expected_folded = dataset_address(
        DatasetDeclaration(
            resources=(
                ResourceDeclaration("tables/clinical.tsv", clin_digest),
                ResourceDeclaration("tables/expression.tsv", expr_digest),
            )
        )
    )
    assert expected_folded is not None
    expected_content = expected_folded.removeprefix("dataset:")

    spec = freeze(
        spec_draft(
            nondeterminism=Deterministic(),
            input_roles=(SpecInput(role="observes", dataset=DATA_ADDRESS, mode="observation"),),
        ),
        held_rules=spec_rules(),
        **freeze_context(),
    )
    outcome = execute_assessment_run(
        spec=spec,
        port=MEMORY_PORT,
        boundary_policy=MINIMAL_POLICY,
        definition=definition(snakefile=SNAKEFILE_MULTI_RESOURCE, family_streams={}),
        code_roots=(code,),
        held_inputs={
            DATA_ADDRESS: {
                "tables/expression.tsv": expr_path,
                "tables/clinical.tsv": clin_path,
            }
        },
        expected_inputs={
            DATA_ADDRESS: {
                "tables/expression.tsv": expr_digest,
                "tables/clinical.tsv": clin_digest,
            }
        },
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=tmp_path / "scratch",
        cores=1,
    )
    assert isinstance(outcome, RunMinted), outcome
    assert outcome.run.recipe.inputs[0].content == expected_content
    scratch = Path(outcome.run.occurrence.receipt.execution.scratch_mapping)
    assert (scratch / "inputs" / "tables" / "expression.tsv").read_text() == expr_path.read_text()
    assert (scratch / "inputs" / "tables" / "clinical.tsv").read_text() == clin_path.read_text()
    assert (scratch / "outputs" / "result.txt").read_text() == (
        expr_path.read_text() + "|" + clin_path.read_text()
    ).upper()


def test_boundary_preserves_nested_member_path_for_single_resource_mapping(tmp_path):
    code, _ = stage(tmp_path, snakefile=SNAKEFILE_SINGLE_NESTED_MEMBER)
    _, clin_path = _stage_package_files(tmp_path)
    clin_digest = _boundary._digest(clin_path)

    spec = freeze(
        spec_draft(
            nondeterminism=Deterministic(),
            input_roles=(SpecInput(role="observes", dataset=DATA_ADDRESS, mode="observation"),),
        ),
        held_rules=spec_rules(),
        **freeze_context(),
    )
    outcome = execute_assessment_run(
        spec=spec,
        port=MEMORY_PORT,
        boundary_policy=MINIMAL_POLICY,
        definition=definition(snakefile=SNAKEFILE_SINGLE_NESTED_MEMBER, family_streams={}),
        code_roots=(code,),
        held_inputs={DATA_ADDRESS: {"tables/clinical.tsv": clin_path}},
        expected_inputs={DATA_ADDRESS: {"tables/clinical.tsv": clin_digest}},
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=tmp_path / "scratch-assess",
        cores=1,
    )
    assert isinstance(outcome, RunMinted), outcome
    assert outcome.run.recipe.inputs[0].content == clin_digest
    scratch = Path(outcome.run.occurrence.receipt.execution.scratch_mapping)
    assert (scratch / "inputs" / "tables" / "clinical.tsv").is_file()
    assert not (scratch / "inputs" / "clinical.tsv").exists()

    prod_outcome = execute_production_run(
        inputs=(RecipeInput(role="transforms", dataset=DATA_ADDRESS, content=clin_digest),),
        parameters={},
        nondeterminism=Deterministic(),
        port=MEMORY_PORT,
        boundary_policy=MINIMAL_POLICY,
        definition=definition(snakefile=SNAKEFILE_SINGLE_NESTED_MEMBER, family_streams={}),
        code_roots=(code,),
        held_inputs={DATA_ADDRESS: {"tables/clinical.tsv": clin_path}},
        expected_inputs={DATA_ADDRESS: {"tables/clinical.tsv": clin_digest}},
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=tmp_path / "scratch-prod",
        cores=1,
    )
    assert isinstance(prod_outcome, RunMinted), prod_outcome
    assert prod_outcome.run.recipe.inputs[0].content == clin_digest


@pytest.mark.parametrize("policy", [MINIMAL_POLICY, CONFINED_POLICY])
def test_boundary_refuses_when_two_members_swap_bytes_between_initial_and_planning_staging(
    tmp_path, monkeypatch, policy
):
    code, _ = stage(tmp_path, snakefile=SNAKEFILE_MULTI_RESOURCE)
    expr_path = tmp_path / "expression.tsv"
    clin_path = tmp_path / "clinical.tsv"
    expr_bytes = b"gene\ttpm\nTP53\t42\n"
    clin_bytes = b"sample\tarm\nS1\tA\n"
    expr_path.write_bytes(expr_bytes)
    clin_path.write_bytes(clin_bytes)
    expr_digest = _boundary._digest(expr_path)
    clin_digest = _boundary._digest(clin_path)

    scratch_base = tmp_path / "scratch"
    real_stage_inputs = _boundary._stage_inputs
    calls = 0

    def swapping_stage_inputs(*args, **kwargs):
        nonlocal calls
        calls += 1
        result = real_stage_inputs(*args, **kwargs)
        if calls == 1:
            expr_path.write_bytes(clin_bytes)
            clin_path.write_bytes(expr_bytes)
        return result

    if policy == CONFINED_POLICY:
        monkeypatch.setattr(_boundary, "materialize_snapshot", lambda captured, root: root)
        # The host probe would refuse the run before staging where bwrap cannot run (as on hosted CI).
        monkeypatch.setattr(_boundary, "require_host", lambda: None)
    monkeypatch.setattr(_boundary, "_stage_inputs", swapping_stage_inputs)
    _forbid_engines(monkeypatch)

    spec = freeze(
        spec_draft(
            nondeterminism=Deterministic(),
            input_roles=(SpecInput(role="observes", dataset=DATA_ADDRESS, mode="observation"),),
        ),
        held_rules=spec_rules(),
        **freeze_context(),
    )
    outcome = execute_assessment_run(
        spec=spec,
        port=MEMORY_PORT,
        boundary_policy=policy,
        definition=definition(snakefile=SNAKEFILE_MULTI_RESOURCE, family_streams={}),
        code_roots=(code,),
        held_inputs={
            DATA_ADDRESS: {
                "expression.tsv": expr_path,
                "clinical.tsv": clin_path,
            }
        },
        expected_inputs={
            DATA_ADDRESS: {
                "expression.tsv": expr_digest,
                "clinical.tsv": clin_digest,
            }
        },
        entrypoint="code/workflow/Snakefile",
        targets=("outputs/result.txt",),
        declared_outputs=("outputs/result.txt",),
        observer="observer-1",
        started_at="2026-08-12T00:00:00Z",
        host_realization="host-a",
        scratch_base=scratch_base,
        cores=1,
    )
    assert calls == 2
    assert isinstance(outcome, RunRefused)
    assert "resource 'clinical.tsv' digest" in outcome.reason or "resource 'expression.tsv' digest" in outcome.reason
    assert outcome.intent is not None
    assert outcome.report is not None
    assert outcome.registration is not None
    assert completion(outcome.intent, (outcome.registration,), {outcome.report.identity(): outcome.report}) == CLOSED
    assert list(scratch_base.glob("planning-*")) == []


def test_multi_resource_validation_refusals_before_and_during_staging(tmp_path, monkeypatch):
    code, _ = stage(tmp_path, snakefile=SNAKEFILE_MULTI_RESOURCE)
    expr_path, clin_path = _stage_package_files(tmp_path)
    expr_digest = _boundary._digest(expr_path)
    spec = freeze(
        spec_draft(
            nondeterminism=Deterministic(),
            input_roles=(SpecInput(role="observes", dataset=DATA_ADDRESS, mode="observation"),),
        ),
        held_rules=spec_rules(),
        **freeze_context(),
    )
    _forbid_engines(monkeypatch)

    def _run(held_in, expected_in=None, spec_in=spec, sub="case"):
        return execute_assessment_run(
            spec=spec_in,
            port=MEMORY_PORT,
            boundary_policy=MINIMAL_POLICY,
            definition=definition(snakefile=SNAKEFILE_MULTI_RESOURCE, family_streams={}),
            code_roots=(code,),
            held_inputs=held_in,
            expected_inputs=expected_in,
            entrypoint="code/workflow/Snakefile",
            targets=("outputs/result.txt",),
            declared_outputs=("outputs/result.txt",),
            observer="observer-1",
            started_at="2026-08-12T00:00:00Z",
            host_realization="host-a",
            scratch_base=tmp_path / f"scratch-{sub}",
            cores=1,
        )

    # 1. Empty mapping refuses pre-intent with input-not-held
    empty = _run({DATA_ADDRESS: {}}, sub="empty")
    assert isinstance(empty, RunRefused)
    assert empty.reason == "input-not-held"
    assert empty.intent is None and empty.report is not None

    # 2. Per-resource digest mismatch refuses before engine launch
    bad_member = _run(
        {DATA_ADDRESS: {"tables/expression.tsv": expr_path, "tables/clinical.tsv": clin_path}},
        {DATA_ADDRESS: {"tables/expression.tsv": expr_digest, "tables/clinical.tsv": "sha256:" + "0" * 64}},
        sub="bad-member",
    )
    assert isinstance(bad_member, RunRefused)
    assert "resource 'tables/clinical.tsv' digest" in bad_member.reason

    # 3. Mismatched keys between held_inputs and expected_inputs
    key_mismatch = _run(
        {DATA_ADDRESS: {"a.tsv": expr_path}},
        {DATA_ADDRESS: {"b.tsv": expr_digest}},
        sub="key-mismatch",
    )
    assert isinstance(key_mismatch, RunRefused)
    assert key_mismatch.intent is not None

    # 4. Plain str expected_inputs for a Mapping held_inputs is refused
    plain_str_for_mapping = _run(
        {DATA_ADDRESS: {"a.tsv": expr_path}},
        {DATA_ADDRESS: expr_digest},
        sub="plain-str-for-mapping",
    )
    assert isinstance(plain_str_for_mapping, RunRefused)

    # 5. Mapping expected_inputs for a Path held_inputs is refused
    mapping_for_path = _run(
        {DATA_ADDRESS: expr_path},
        {DATA_ADDRESS: {"a.tsv": expr_digest}},
        sub="mapping-for-path",
    )
    assert isinstance(mapping_for_path, RunRefused)

    # 6. Unsafe relative paths in held_inputs
    for idx, unsafe_rel in enumerate(
        ("../escape.tsv", "/abs.tsv", ".#~scratch.tsv", "a/../b.tsv", "a//b.tsv", "a\\b.tsv")
    ):
        unsafe = _run(
            {DATA_ADDRESS: {unsafe_rel: expr_path}},
            None,
            sub=f"unsafe-{idx}",
        )
        assert isinstance(unsafe, RunRefused), unsafe_rel
        assert "relative input path" in unsafe.reason

    # 7. File-vs-file and file-vs-directory collisions across input datasets
    two_input_spec = freeze(
        spec_draft(
            nondeterminism=Deterministic(),
            input_roles=(
                SpecInput(role="observes", dataset=DATA_ADDRESS, mode="observation"),
                SpecInput(role="reads", dataset=READS_ADDRESS, mode="annotation"),
            ),
        ),
        held_rules=spec_rules(),
        **freeze_context(),
    )
    file_collision = _run(
        {
            DATA_ADDRESS: {"tables/clinical.tsv": expr_path},
            READS_ADDRESS: {"tables/clinical.tsv": clin_path},
        },
        spec_in=two_input_spec,
        sub="file-collision",
    )
    assert isinstance(file_collision, RunRefused)
    assert "collide" in file_collision.reason

    dir_collision = _run(
        {
            DATA_ADDRESS: {"tables": expr_path},
            READS_ADDRESS: {"tables/clinical.tsv": clin_path},
        },
        spec_in=two_input_spec,
        sub="dir-collision",
    )
    assert isinstance(dir_collision, RunRefused)
    assert "collide" in dir_collision.reason

    reverse_dir_collision = _run(
        {
            DATA_ADDRESS: {"tables/clinical.tsv": clin_path},
            READS_ADDRESS: {"tables": expr_path},
        },
        spec_in=two_input_spec,
        sub="reverse-dir-collision",
    )
    assert isinstance(reverse_dir_collision, RunRefused)
    assert "collide" in reverse_dir_collision.reason

    # 8. Symlink member in held_inputs is refused
    symlink_path = tmp_path / "symlink_expr.tsv"
    symlink_path.symlink_to(expr_path)
    symlink_refused = _run(
        {DATA_ADDRESS: {"tables/expression.tsv": symlink_path}},
        None,
        sub="symlink",
    )
    assert isinstance(symlink_refused, RunRefused)
    assert "is not a readable file" in symlink_refused.reason
