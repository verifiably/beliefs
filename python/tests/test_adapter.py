"""The capture checks and the boundary's three input-safety rules.
The import-resolution negative and the confinement checks live in
acceptance/test_confinement_acceptance.py."""

import importlib.metadata
import inspect
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from fixtures_cut3 import SNAKEFILE_DETERMINISTIC, SNAKEFILE_NONDETERMINISTIC, definition
from fixtures_cut15 import SNAKEFILE_CHECKPOINT

from beliefs.adapter import (
    WORKFLOW_DEFINITION_DOMAIN,
    WorkflowDefinition,
    _canonical_distribution_name,
    build_argv,
    capture_bundle,
    create_scratch_root,
    distribution_digest,
    read_plan,
    read_realized_seeds,
    read_trace,
    run_engine,
    tree_digest,
    validate_entrypoint,
)
from beliefs.errors import ClosureUnsupported, MalformedClosure, PlanUnavailable, SeedClaimMalformed, UnsafeInvocation
from beliefs.recipe import PlannedJob, job_key
from beliefs.seeds import record_digest_of
from beliefs.spec import derive_seed


def _write_claim(directory: Path, record: dict[str, object]) -> None:
    directory.mkdir(exist_ok=True)
    (directory / f"{record_digest_of(record)}.json").write_text(
        json.dumps(record, sort_keys=True, separators=(",", ":"))
    )


def _claim(stream: str = "model-initialization", seed: int = 7) -> dict[str, object]:
    key = job_key("fit", (("sample", "a"),))
    return {
        "rule": "fit",
        "wildcards": {"sample": "a"},
        "job_key": key,
        "stream": stream,
        "seed": seed,
    }


def _seed_config(root: str) -> dict[str, str]:
    return {
        "seed_derivation_rule": "seed-derivation/v1",
        "seed_roots": json.dumps({"model-initialization": root}, separators=(",", ":")),
    }


def _plan_event(jobid, name, wildcards, output, is_checkpoint=False):
    return json.dumps(
        {
            "level": "job_info",
            "jobid": jobid,
            "name": name,
            "wildcards": wildcards,
            "input": [],
            "output": output,
            "is_checkpoint": is_checkpoint,
        }
    )


def test_a_job_emitted_twice_yields_one_planned_job(tmp_path) -> None:
    events = tmp_path / "dry.jsonl"
    event = _plan_event(1, "fit", {"sample": "a"}, ["outputs/a.txt"])
    events.write_text(f"{event}\n{event}\n")
    assert read_plan(events) == (
        PlannedJob(
            job_key=job_key("fit", (("sample", "a"),)),
            family="fit",
            outputs=("outputs/a.txt",),
            is_checkpoint=False,
        ),
    )


def test_two_records_for_one_key_that_disagree_are_a_planning_refusal(tmp_path) -> None:
    events = tmp_path / "dry.jsonl"
    events.write_text(
        _plan_event(1, "split", {}, ["splits"], is_checkpoint=True)
        + "\n"
        + _plan_event(1, "split", {}, ["splits"], is_checkpoint=False)
        + "\n"
    )
    with pytest.raises(PlanUnavailable):
        read_plan(events)


def test_a_plan_with_no_job_is_a_planning_refusal(tmp_path) -> None:
    events = tmp_path / "dry.jsonl"
    events.write_text("")
    with pytest.raises(PlanUnavailable):
        read_plan(events)


def test_the_planned_job_has_no_engine_job_id(tmp_path) -> None:
    events = tmp_path / "dry.jsonl"
    events.write_text(_plan_event(7, "fit", {"sample": "a"}, ["outputs/a.txt"]) + "\n")
    assert not hasattr(read_plan(events)[0], "job_id")


def test_claims_are_read_into_the_two_level_map(tmp_path) -> None:
    _write_claim(tmp_path / ".seeds", _claim())
    _write_claim(tmp_path / ".seeds", _claim(stream="resample-draws", seed=9))
    key = job_key("fit", (("sample", "a"),))
    assert read_realized_seeds(tmp_path).seeds == {key: {"model-initialization": 7, "resample-draws": 9}}


def test_a_claim_whose_name_disagrees_with_its_content_is_refused(tmp_path) -> None:
    directory = tmp_path / ".seeds"
    directory.mkdir()
    (directory / ("00" * 32 + ".json")).write_text(json.dumps(_claim(), sort_keys=True, separators=(",", ":")))
    with pytest.raises(SeedClaimMalformed):
        read_realized_seeds(tmp_path)


def test_a_claim_key_is_checked_against_its_rule_and_wildcards(tmp_path) -> None:
    record = _claim()
    record["job_key"] = job_key("fit", (("sample", "b"),))
    _write_claim(tmp_path / ".seeds", record)
    with pytest.raises(SeedClaimMalformed):
        read_realized_seeds(tmp_path)


def test_a_symlinked_claim_directory_is_still_refused(tmp_path) -> None:
    (tmp_path / "elsewhere").mkdir()
    (tmp_path / ".seeds").symlink_to(tmp_path / "elsewhere")
    with pytest.raises(MalformedClosure):
        read_realized_seeds(tmp_path)


def _definition(**overrides):
    fields = {
        "snakefile": b"rule fit:\n    output: 'out.txt'\n",
        "family_streams": {"fit": ("model-initialization",)},
        "checkpoint_expanded_families": (),
    }
    return WorkflowDefinition(**{**fields, **overrides})


def test_the_domain_is_v2_because_the_projection_gained_a_member():
    assert WORKFLOW_DEFINITION_DOMAIN == "science.workflow-definition.v2"


def test_the_snapshot_carries_the_declaration_not_the_bytes():
    snapshot = _definition().snapshot()
    assert snapshot.family_streams == {"fit": ("model-initialization",)}
    assert snapshot.snakefile_digest.startswith("sha256:")
    assert snapshot.checkpoint_expanded_families == ()


def test_declaring_a_checkpoint_expanded_family_moves_the_identity():
    plain = _definition().snapshot().identity()
    declared = _definition(checkpoint_expanded_families=("fit",)).snapshot().identity()
    assert plain != declared


def test_the_snapshot_identity_is_the_definition_identity():
    definition = _definition()
    assert definition.identity() == definition.snapshot().identity()


def test_a_malformed_checkpoint_declaration_is_refused():
    with pytest.raises(MalformedClosure):
        _definition(checkpoint_expanded_families=("fit", 3))


def make_code_root(tmp_path: Path) -> Path:
    root = tmp_path / "code"
    (root / "workflow").mkdir(parents=True)
    (root / "workflow" / "Snakefile").write_bytes(SNAKEFILE_DETERMINISTIC.encode())
    (root / "helper.py").write_text("VALUE = 1\n")
    return root


def test_modifying_an_untracked_file_changes_code_identity(tmp_path):
    root = make_code_root(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "helper.py"], cwd=root, check=True)
    (root / "untracked.py").write_text("X = 1\n")  # never added
    before = capture_bundle((root,), tmp_path / "b1")
    (root / "untracked.py").write_text("X = 2\n")
    after = capture_bundle((root,), tmp_path / "b2")
    assert before != after  # the capture is real — the bundle covers what ran


def test_modifying_a_tracked_but_uncommitted_file_does_the_same(tmp_path):
    root = make_code_root(tmp_path)
    subprocess.run(["git", "init", "-q"], cwd=root, check=True)
    subprocess.run(["git", "add", "-A"], cwd=root, check=True)
    before = capture_bundle((root,), tmp_path / "b1")
    (root / "helper.py").write_text("VALUE = 2\n")  # the tree changed; no commit moved
    after = capture_bundle((root,), tmp_path / "b2")
    assert before != after


def test_duplicate_bundle_destinations_are_refused_before_overwrite(tmp_path):
    first = tmp_path / "first" / "code"
    second = tmp_path / "second" / "code"
    first.mkdir(parents=True)
    second.mkdir(parents=True)
    (first / "same.py").write_text("FIRST = 1\n")
    (second / "same.py").write_text("SECOND = 2\n")
    with pytest.raises(MalformedClosure):
        capture_bundle((first, second), tmp_path / "bundle")


def test_an_option_like_target_is_rejected_before_any_argv_is_built(tmp_path):
    with pytest.raises(UnsafeInvocation):
        build_argv(
            interpreter=sys.executable,
            snakefile=str(tmp_path / "Snakefile"),
            directory=str(tmp_path),
            targets=("--unlock",),
            config={},
            log_handler=str(tmp_path / "h.py"),
            cores=1,
            in_process_jobs=False,
        )


def test_a_config_key_cannot_become_an_option_shaped_argument(tmp_path):
    with pytest.raises(UnsafeInvocation):
        build_argv(
            interpreter=sys.executable,
            snakefile=str(tmp_path / "Snakefile"),
            directory=str(tmp_path),
            targets=(),
            config={"--config-injection": "1"},
            log_handler=str(tmp_path / "h.py"),
            cores=1,
            in_process_jobs=False,
        )
    with pytest.raises(UnsafeInvocation):
        build_argv(
            interpreter=sys.executable,
            snakefile=str(tmp_path / "Snakefile"),
            directory=str(tmp_path),
            targets=(),
            config={"seed=extra": "1"},
            log_handler=str(tmp_path / "h.py"),
            cores=1,
            in_process_jobs=False,
        )


def test_the_entrypoint_must_be_a_regular_file_inside_the_bundle(tmp_path):
    root = make_code_root(tmp_path)
    bundle = tmp_path / "bundle"
    capture_bundle((root,), bundle)
    assert validate_entrypoint(bundle, "code/workflow/Snakefile").is_file()
    with pytest.raises(UnsafeInvocation):
        validate_entrypoint(bundle, "../outside/Snakefile")
    with pytest.raises(UnsafeInvocation):
        validate_entrypoint(bundle, "code/workflow")  # a directory is not an entrypoint


def test_execution_is_direct_argv_with_shell_false(tmp_path):
    argv = build_argv(
        interpreter=sys.executable,
        snakefile=str(tmp_path / "Snakefile"),
        directory=str(tmp_path),
        targets=("outputs/result.txt",),
        config=_seed_config("7"),
        cores=1,
        in_process_jobs=False,
    )
    assert argv[0] == sys.executable
    assert "--logger" in argv
    assert "--log-handler-script" not in argv
    assert argv[argv.index("--") + 1 :] == ("outputs/result.txt",)  # targets after the delimiter, always
    source = inspect.getsource(run_engine)  # the function a patching test would target
    assert "shell=False" in source and "shell=True" not in source


@pytest.mark.parametrize(
    ("version", "match"),
    [("8.12.0", "no trace adapter"), ("8.11.4", "requires a trace script")],
)
def test_argv_refuses_an_engine_without_a_trace_handler(version, match):
    with pytest.raises(ClosureUnsupported, match=match):
        build_argv(
            interpreter="/science/env/venv/bin/python",
            snakefile="/science/bundle/code/Snakefile",
            directory="/science/out",
            targets=("outputs/result.txt",),
            config={},
            cores=1,
            in_process_jobs=True,
            snakemake_version=version,
        )


def engine_run(scratch, entry, trace_dir, *, config):
    # One invocation with the handler channel wired up. The events file lives
    # in a boundary-owned directory outside the scratch root as staging
    # tidiness — the channel is trusted by convention, not enforced: this
    # suite's fixtures never touch it, and tampering defers with confinement.
    trace_dir.mkdir(exist_ok=True)
    events = trace_dir / "events.jsonl"
    home = scratch / "home"
    home.mkdir(exist_ok=True)
    argv = build_argv(
        interpreter=sys.executable,
        snakefile=str(entry),
        directory=str(scratch),
        targets=("outputs/result.txt",),
        config=config,
        cores=1,
        in_process_jobs=False,
    )
    code, log = run_engine(
        argv,
        cwd=scratch,
        env={"PATH": os.environ["PATH"], "HOME": str(home), "USER": "science", "SCIENCE_TRACE_FILE": str(events)},
    )
    return code, log, events


def test_the_adapter_executes_the_held_definition_and_observes_the_trace(tmp_path):
    # The smoke test runs a real subprocess through the locked Snakemake.
    root = make_code_root(tmp_path)
    bundle, scratch = tmp_path / "bundle", create_scratch_root(tmp_path / "scratch-base")
    capture_bundle((root,), bundle)
    (scratch / "inputs").mkdir()
    (scratch / "inputs" / "data.txt").write_text("hello")
    entry = validate_entrypoint(bundle, "code/workflow/Snakefile")
    code, log, events = engine_run(scratch, entry, tmp_path / "trace", config=_seed_config("7"))
    assert code == 0, log
    assert (scratch / "outputs" / "result.txt").read_text().startswith("HELLO:")
    trace = read_trace(events)
    assert [job.rule for job in trace] == ["transform"]
    assert all(job.job_id for job in trace)  # engine-reported, never an ordinal
    seeds = read_realized_seeds(scratch)
    key = job_key("transform", ())
    assert seeds.seeds[key]["model-initialization"] == derive_seed(7, key, "model-initialization")


def test_snakemake_9_keeps_checkpoint_and_wildcard_evidence(tmp_path):
    entry = tmp_path / "Snakefile"
    entry.write_text(SNAKEFILE_CHECKPOINT)
    (tmp_path / "inputs").mkdir()
    (tmp_path / "inputs" / "data.txt").write_text("hello")
    for dry_run in (True, False):
        events = tmp_path / f"events-{dry_run}.jsonl"
        argv = build_argv(
            interpreter=sys.executable,
            snakefile=str(entry),
            directory=str(tmp_path),
            targets=("all",),
            config={},
            cores=1,
            in_process_jobs=True,
            dry_run=dry_run,
        )
        code, log = run_engine(
            argv,
            cwd=tmp_path,
            env={
                "PATH": os.environ["PATH"],
                "HOME": str(tmp_path),
                "USER": "science",
                "SCIENCE_TRACE_FILE": str(events),
            },
        )
        assert code == 0, log
        if dry_run:
            assert [(job.family, job.outputs) for job in read_plan(events) if job.is_checkpoint] == [
                ("split", ("splits",)),
            ]
        else:
            assert sorted(
                (job.wildcards, job.inputs, job.outputs) for job in read_trace(events) if job.rule == "fit"
            ) == [
                ((("n", "a"),), ("splits/a.txt",), ("outputs/a.done",)),
                ((("n", "b"),), ("splits/b.txt",), ("outputs/b.done",)),
            ]


def test_the_computation_derives_from_the_seed_it_reports(tmp_path):
    # The sidecar is not decoration: two rendered seeds, two different output
    # bytes — a fixture reporting one seed while computing from another would
    # break this and the replay-equality arms together.
    outputs = {}
    for seed in ("7", "8"):
        root = make_code_root(tmp_path / f"code-{seed}")
        bundle = tmp_path / f"bundle-{seed}"
        capture_bundle((root,), bundle)
        scratch = create_scratch_root(tmp_path / f"scratch-{seed}")
        (scratch / "inputs").mkdir()
        (scratch / "inputs" / "data.txt").write_text("hello")
        entry = validate_entrypoint(bundle, "code/workflow/Snakefile")
        code, log, _ = engine_run(scratch, entry, tmp_path / f"trace-{seed}", config=_seed_config(seed))
        assert code == 0, log
        outputs[seed] = (scratch / "outputs" / "result.txt").read_text()
    assert outputs["7"] != outputs["8"]


def test_a_malformed_trace_or_seed_report_refuses_capture(tmp_path):
    events = tmp_path / "events.jsonl"
    events.write_text("this is not json\n")
    with pytest.raises(MalformedClosure):
        read_trace(events)
    events.write_text('{"level": "job_info", "name": "transform"}\n')  # no jobid — and no ordinal fallback
    with pytest.raises(MalformedClosure):
        read_trace(events)
    events.write_text('{"level": "job_info", "name": "transform", "jobid": 0}\n')
    with pytest.raises(MalformedClosure):
        read_trace(events)  # input/output/wildcards required too — never silently defaulted
    scratch = create_scratch_root(tmp_path / "s")
    _write_claim(scratch / ".seeds", _claim())
    second = _claim(seed=9)
    _write_claim(scratch / ".seeds", second)
    with pytest.raises(SeedClaimMalformed):
        read_realized_seeds(scratch)  # two different files claim the same (job, stream)
    (scratch / ".seeds" / f"{record_digest_of(second)}.json").write_text("garbage")
    with pytest.raises(MalformedClosure):
        read_realized_seeds(scratch)


def trace_record(jobid, *, output="outputs/result.txt"):
    return {
        "level": "job_info",
        "jobid": jobid,
        "name": "transform",
        "input": ["inputs/data.txt"],
        "output": [output],
        "wildcards": {},
    }


def test_trace_preserves_equal_required_fields_from_different_engine_job_ids(tmp_path):
    events = tmp_path / "events.jsonl"
    events.write_text("\n".join(json.dumps(trace_record(jobid)) for jobid in (0, 1)))
    assert [job.job_id for job in read_trace(events)] == ["0", "1"]


def test_trace_folds_an_exact_duplicate_from_the_same_engine_job_id(tmp_path):
    events = tmp_path / "events.jsonl"
    record = json.dumps(trace_record(0))
    events.write_text(f"{record}\n{record}\n")
    assert [job.job_id for job in read_trace(events)] == ["0"]


def test_trace_refuses_conflicting_required_fields_for_one_engine_job_id(tmp_path):
    events = tmp_path / "events.jsonl"
    events.write_text(json.dumps(trace_record(0)) + "\n" + json.dumps(trace_record(0, output="outputs/other.txt")))
    with pytest.raises(MalformedClosure):
        read_trace(events)


@pytest.mark.parametrize(
    "report",
    [
        '{"rule":"fit","rule":"other","wildcards":{},"job_key":"x","stream":"s","seed":1}',
        '{"rule":"fit","wildcards":{"s":"a","s":"b"},"job_key":"x","stream":"s","seed":1}',
    ],
)
def test_duplicate_keys_inside_one_seed_report_are_refused(tmp_path, report):
    scratch = create_scratch_root(tmp_path / "scratch")
    (scratch / ".seeds").mkdir()
    (scratch / ".seeds" / ("00" * 32 + ".json")).write_text(report)
    with pytest.raises(MalformedClosure):
        read_realized_seeds(scratch)


def test_a_seed_report_path_that_is_not_a_directory_is_refused(tmp_path):
    scratch = create_scratch_root(tmp_path / "scratch")
    (scratch / ".seeds").write_text("not a directory")
    with pytest.raises(MalformedClosure):
        read_realized_seeds(scratch)


def test_a_dangling_seed_report_symlink_is_refused(tmp_path):
    scratch = create_scratch_root(tmp_path / "scratch")
    (scratch / ".seeds").symlink_to(tmp_path / "missing", target_is_directory=True)
    with pytest.raises(MalformedClosure):
        read_realized_seeds(scratch)


def make_fixture_distribution(root: Path) -> Path:
    # A minimal purpose-built installed distribution: one module, one
    # dist-info with METADATA and a RECORD listing both files.
    root.mkdir(parents=True)
    (root / "demo_fixture.py").write_text("VALUE = 1\n")
    info = root / "demo_fixture-1.0.dist-info"
    info.mkdir(parents=True)
    (info / "METADATA").write_text("Metadata-Version: 2.1\nName: demo-fixture\nVersion: 1.0\n")
    (info / "RECORD").write_text("demo_fixture.py,,\ndemo_fixture-1.0.dist-info/METADATA,,\n")
    return info


def test_a_byte_mutation_in_a_held_artifact_moves_the_environment_identity(tmp_path):
    info = make_fixture_distribution(tmp_path / "site")
    before = distribution_digest(importlib.metadata.Distribution.at(info))
    (tmp_path / "site" / "demo_fixture.py").write_text("VALUE = 2\n")  # one mutated byte of content
    after = distribution_digest(importlib.metadata.Distribution.at(info))
    assert before != after  # the digest is over the artifact BYTES, not a name==version label


def test_relocated_identical_bytes_yield_the_same_environment_digest(tmp_path):
    info = make_fixture_distribution(tmp_path / "site-a")
    shutil.copytree(tmp_path / "site-a", tmp_path / "elsewhere" / "site-b")
    relocated = tmp_path / "elsewhere" / "site-b" / "demo_fixture-1.0.dist-info"
    assert distribution_digest(importlib.metadata.Distribution.at(info)) == distribution_digest(
        importlib.metadata.Distribution.at(relocated)
    )
    # …the same bytes reached via a different path are the same held content:
    # RECORD-relative names carry no mount point


def test_a_record_listed_site_packages_byte_moves_the_distribution_digest(tmp_path):
    info = make_fixture_distribution(tmp_path / "site")
    nested = tmp_path / "site" / "vendor" / "site-packages"
    nested.mkdir(parents=True)
    artifact = nested / "runtime.py"
    artifact.write_text("VALUE = 1\n")
    with (info / "RECORD").open("a") as record:
        record.write("vendor/site-packages/runtime.py,,\n")
    before = distribution_digest(importlib.metadata.Distribution.at(info))
    artifact.write_text("VALUE = 2\n")
    assert distribution_digest(importlib.metadata.Distribution.at(info)) != before


def test_distribution_names_use_pep_503_canonicalization():
    assert _canonical_distribution_name("Demo__Fixture.Name---Extra") == "demo-fixture-name-extra"


def make_fixture_stdlib(root: Path) -> Path:
    # A small tree standing in for a stdlib root — the real stdlib is never
    # touched; tree_digest is the fold capture_environment applies to it.
    (root / "lib-dynload").mkdir(parents=True)
    (root / "random.py").write_text("def seed(n): ...\n")
    (root / "json").mkdir()
    (root / "json" / "__init__.py").write_text("def loads(s): ...\n")
    (root / "lib-dynload" / "fake_ext.so").write_bytes(b"\x7fELF-fixture-extension")
    return root


def test_a_stdlib_byte_mutation_moves_the_environment_identity(tmp_path):
    original = make_fixture_stdlib(tmp_path / "stdlib-a")
    shutil.copytree(original, tmp_path / "elsewhere" / "stdlib-b")
    relocated = tmp_path / "elsewhere" / "stdlib-b"
    baseline = tree_digest(original, label="stdlib")
    assert baseline == tree_digest(relocated, label="stdlib")  # relocation-invariant
    (relocated / "random.py").write_text("def seed(n): return 0\n")  # one mutated source file
    assert tree_digest(relocated, label="stdlib") != baseline
    (relocated / "random.py").write_text("def seed(n): ...\n")  # restore the source…
    (relocated / "lib-dynload" / "fake_ext.so").write_bytes(b"\x7fELF-mutated")
    assert tree_digest(relocated, label="stdlib") != baseline  # …native extensions move it too
    # __pycache__ is a derived cache and never enters the fold:
    (original / "__pycache__").mkdir()
    (original / "__pycache__" / "random.cpython-311.pyc").write_bytes(b"varying bytes")
    assert tree_digest(original, label="stdlib") == baseline


def test_a_missing_record_listed_artifact_refuses_capture(tmp_path):
    info = make_fixture_distribution(tmp_path / "site")
    (tmp_path / "site" / "demo_fixture.py").unlink()  # RECORD still lists it
    with pytest.raises(MalformedClosure):
        distribution_digest(importlib.metadata.Distribution.at(info))
    bare = tmp_path / "bare" / "demo_fixture-1.0.dist-info"
    bare.mkdir(parents=True)
    (bare / "METADATA").write_text("Metadata-Version: 2.1\nName: demo-fixture\nVersion: 1.0\n")
    with pytest.raises(MalformedClosure):
        distribution_digest(importlib.metadata.Distribution.at(bare))  # no RECORD: unenumerable inventory


def test_the_definition_identity_covers_the_snakefile_and_the_family_streams():
    a = definition()
    assert a.identity() != definition(snakefile=SNAKEFILE_NONDETERMINISTIC).identity()
    assert a.identity() != definition(family_streams={"transform": ("resample-draws",)}).identity()


def test_the_definition_keeps_strict_immutable_members():
    streams = {"transform": ("model-initialization",)}
    value = WorkflowDefinition(snakefile=b"rule all:\n    input: []\n", family_streams=streams)
    streams["transform"] = ("resample-draws",)
    assert value.family_streams == {"transform": ("model-initialization",)}
    with pytest.raises(MalformedClosure):
        WorkflowDefinition(snakefile="not bytes", family_streams={})  # type: ignore[arg-type]
    with pytest.raises(MalformedClosure):
        WorkflowDefinition(snakefile=b"", family_streams={"transform": ["mutable"]})  # type: ignore[dict-item]


@pytest.mark.parametrize("reader", [read_plan, read_trace])
def test_metadata_reader_accepts_only_a_single_linked_regular_file(tmp_path, reader):
    events = tmp_path / "events.jsonl"
    events.write_text(_plan_event(1, "fit", {}, ["result"]) + "\n")
    os.link(events, tmp_path / "second-name")
    error = PlanUnavailable if reader is read_plan else MalformedClosure
    with pytest.raises(error):
        reader(events)


def test_seed_reader_requires_a_single_linked_regular_claim(tmp_path):
    directory = tmp_path / ".seeds"
    _write_claim(directory, _claim())
    (report,) = directory.iterdir()
    os.link(report, tmp_path / "other-name")
    with pytest.raises(MalformedClosure):
        read_realized_seeds(tmp_path)


@pytest.mark.parametrize("reader", [read_plan, read_trace])
def test_confined_events_use_the_original_pinned_output_directory(tmp_path, reader):
    from beliefs._job_reports import pinned_directory

    root = tmp_path / "output"
    trace = root / ".trace"
    trace.mkdir(parents=True)
    report = Path(".trace/events.jsonl")
    (root / report).write_text(_plan_event(1, "fit", {}, ["result"]) + "\n")
    with pinned_directory(root) as fd:
        root.rename(tmp_path / "original")
        (root / ".trace").mkdir(parents=True)
        (root / report).write_text("different directory")
        assert len(reader(report, output_fd=fd)) == 1


def test_combined_seed_bytes_are_bounded(tmp_path, monkeypatch):
    from beliefs import _job_reports

    seeds = tmp_path / ".seeds"
    _write_claim(seeds, _claim())
    _write_claim(seeds, _claim(stream="second"))
    monkeypatch.setattr(_job_reports, "_REPORT_BYTES", sum(p.stat().st_size for p in seeds.iterdir()) - 1)
    with pytest.raises(MalformedClosure):
        read_realized_seeds(tmp_path)


@pytest.mark.parametrize("reader,error", [(read_plan, PlanUnavailable), (read_trace, MalformedClosure)])
def test_reports_refuse_special_or_oversized_entries(tmp_path, reader, error, monkeypatch):
    from beliefs import _job_reports

    events = tmp_path / "events"
    os.mkfifo(events)
    with pytest.raises(error):
        reader(events)
    events.unlink()
    events.write_text(_plan_event(1, "fit", {}, ["out"]) + "\n")
    monkeypatch.setattr(_job_reports, "_REPORT_BYTES", events.stat().st_size - 1)
    with pytest.raises(error):
        reader(events)


@pytest.mark.parametrize("exit_stmt", ["sys.exit(1)", 'sys.exit("bad input")', "sys.exit(0)"])
def test_snakemake_9_run_block_system_exit_fails_promptly_as_job_error(tmp_path, exit_stmt):
    entry = tmp_path / "Snakefile"
    entry.write_text(
        f'import sys\nrule transform:\n    output: "outputs/result.txt"\n    run:\n        {exit_stmt}\n',
        encoding="utf-8",
    )
    events = tmp_path / "events.jsonl"
    argv = build_argv(
        interpreter=sys.executable,
        snakefile=str(entry),
        directory=str(tmp_path),
        targets=("outputs/result.txt",),
        config={},
        cores=1,
        in_process_jobs=True,
    )
    completed = subprocess.run(
        list(argv),
        shell=False,
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(tmp_path),
            "USER": "science",
            "SCIENCE_TRACE_FILE": str(events),
        },
        check=False,
        timeout=15,
    )
    combined = completed.stdout + completed.stderr
    assert completed.returncode != 0, combined
    assert "SystemExit" in combined or "RuleException" in combined, combined


def test_snakemake_9_logger_entrypoint_preserves_keyboard_interrupt():
    from beliefs.adapter import _LOGGER_ENTRYPOINT

    probe_code = (
        "import sys\n"
        "import snakemake.cli as _cli\n"
        "import snakemake.executors.local as _local\n"
        "_cli.main = lambda *a, **kw: 0\n"
        "try:\n"
        f"    exec({_LOGGER_ENTRYPOINT!r}, sys.modules['__main__'].__dict__)\n"
        "except SystemExit:\n"
        "    pass\n"
        "class _Rule:\n"
        "    name = 'k'\n"
        "    shellcmd = None\n"
        "    def run_func(self, *a):\n"
        "        raise KeyboardInterrupt()\n"
        "try:\n"
        "    _local.run_wrapper(\n"
        "        _Rule(), [], [], [], {}, 1, {}, [], None, None, None, None, None,\n"
        "        None, None, False, {}, False, True, None, 0, None, None, '.', None, None, None,\n"
        "    )\n"
        "except KeyboardInterrupt:\n"
        "    print('KBINT_OK')\n"
    )
    completed = subprocess.run(
        [sys.executable, "-c", probe_code],
        capture_output=True,
        text=True,
        check=False,
        timeout=15,
    )
    assert completed.returncode == 0, completed.stdout + completed.stderr
    assert "KBINT_OK" in completed.stdout, completed.stdout + completed.stderr
