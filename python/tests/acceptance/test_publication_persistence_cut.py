"""Epoch publication under persistence cuts and process kills.

The claim is that a fresh world reads the prior epoch at every point of a publication
before the store's `committed` commit, and the new, complete one from it on. Two
instruments drive the real `build_epoch` on the certified volume, for the first
publication, which creates `epochs/current`, and for a later one, which replaces it:

- the sweep (`atoms.persistence_cut`) cuts the world root, recovers each crash state and
  asks a fresh world what it reads. From the `prepared` commit on it covers every state
  the engine's persistence model allows; before it, only a declared family of them
  (`BOUNDARY`), and the report counts the rest. The corpus root is never cut;
- the kills end a child process on each side of every store commit of the publication.

Recovery halts at some of the swept positions, so a sweep's verdict is `inconclusive`:
the tests below hold those positions to a pin and certify nothing about crash
atomicity (X2). Only a sweep with the verdict `zero-violation` would.
"""

from __future__ import annotations

import base64
import contextlib
import dataclasses
import fcntl
import json
import os
import pickle
import shutil
import signal
import subprocess
import sys
import traceback
from collections import Counter
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

import atoms.persistence_cut
import pytest
from atoms.core.effects import CreateFileNoClobber, ReplaceFile
from atoms.fs.backend import Backend
from atoms.fs.platform import select_backend
from atoms.fs.volume import (
    CERTIFIED_ALLOWLIST,
    build_configuration,
    kernel_identifier,
    read_mountinfo,
    resolve_mount_entry,
)
from atoms.persistence_cut import (
    CERTIFIED_EFFECT_KINDS,
    CutPolicy,
    CutRoot,
    KillPoint,
    Position,
    PositionIdentity,
    Recording,
    SweepReport,
    Workload,
    Workspace,
    allocate_workspace,
    enumerate_cells,
    halt_cause,
    kill_points,
    record,
    sweep,
)
from authority import FULL
from fixtures_cut6 import PINS
from nodes.core.corpus import Corpus
from profiles import WITH_BIOLOGY
from test_world_build import sample_nodes
from test_world_epoch_acceptance import _extra_record, _target_identity, shipped_bindings

from beliefs import root
from beliefs.errors import EpochUnknown
from beliefs.world import epoch, read, registry

Shape = Literal["first", "later"]

POINTER = f"epochs/{epoch.CURRENT_POINTER}"

# What `observe` answers where it can name no epoch: the world has published none, or its
# pointer names one it does not hold.
NONE = "none"
DANGLING = "dangling"
# What an attempt holds instead where reading the world raised.
UNREADABLE = "unreadable"

# Before the act's `prepared` commit there is nothing of it to recover, and the full
# powerset of the staged payloads is out of reach.
BOUNDARY = CutPolicy(pre_record="boundary")

TESTS = Path(__file__).resolve().parents[1]

# A child runs for about two seconds; the bound only turns a hang into a failure.
CHILD_SECONDS = 300

# The kill points of a shape are dealt out over this many tests, each with worlds of its
# own, so that they can run side by side.
KILL_GROUPS = 3

# --- the pins ----------------------------------------------------------------
#
# Every position at which recovery halts, so that no world can be read there, and why.
# Both causes are the engine's own and are tracked by atoms-7ab174, which takes entries
# out of these tables with whatever it changes. An entry is never added to make a test
# pass: a position that is not here is a finding.

FIRST_PIN: tuple[tuple[PositionIdentity, str], ...] = (
    (
        PositionIdentity(
            stage="op-0-started",
            offset=2,
            survivors=(("data", "op-0", "staging"), ("entry", "op-0", "staging")),
            pending=(("data", "op-0", "staging"), ("entry", "op-0", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-0-started",
            offset=3,
            survivors=(("data", "op-0", "staging"), ("entry", "op-0", "staging")),
            pending=(("data", "op-0", "staging"), ("entry", "op-0", "staging"), ("meta", "op-0", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-1-started",
            offset=2,
            survivors=(("data", "op-1", "staging"), ("entry", "op-1", "staging")),
            pending=(("data", "op-1", "staging"), ("entry", "op-1", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-1-started",
            offset=3,
            survivors=(("data", "op-1", "staging"), ("entry", "op-1", "staging")),
            pending=(("data", "op-1", "staging"), ("entry", "op-1", "staging"), ("meta", "op-1", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-2-started",
            offset=2,
            survivors=(("data", "op-2", "staging"), ("entry", "op-2", "staging")),
            pending=(("data", "op-2", "staging"), ("entry", "op-2", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-2-started",
            offset=3,
            survivors=(("data", "op-2", "staging"), ("entry", "op-2", "staging")),
            pending=(("data", "op-2", "staging"), ("entry", "op-2", "staging"), ("meta", "op-2", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-3-started",
            offset=2,
            survivors=(("data", "op-3", "staging"), ("entry", "op-3", "staging")),
            pending=(("data", "op-3", "staging"), ("entry", "op-3", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-3-started",
            offset=3,
            survivors=(("data", "op-3", "staging"), ("entry", "op-3", "staging")),
            pending=(("data", "op-3", "staging"), ("entry", "op-3", "staging"), ("meta", "op-3", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-4-started",
            offset=2,
            survivors=(("data", "op-4", "staging"), ("entry", "op-4", "staging")),
            pending=(("data", "op-4", "staging"), ("entry", "op-4", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-4-started",
            offset=3,
            survivors=(("data", "op-4", "staging"), ("entry", "op-4", "staging")),
            pending=(("data", "op-4", "staging"), ("entry", "op-4", "staging"), ("meta", "op-4", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-5-started",
            offset=2,
            survivors=(("data", "op-5", "staging"), ("entry", "op-5", "staging")),
            pending=(("data", "op-5", "staging"), ("entry", "op-5", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-5-started",
            offset=3,
            survivors=(("data", "op-5", "staging"), ("entry", "op-5", "staging")),
            pending=(("data", "op-5", "staging"), ("entry", "op-5", "staging"), ("meta", "op-5", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-6-started",
            offset=2,
            survivors=(("data", "op-6", "staging"), ("entry", "op-6", "staging")),
            pending=(("data", "op-6", "staging"), ("entry", "op-6", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-6-started",
            offset=3,
            survivors=(("data", "op-6", "staging"), ("entry", "op-6", "staging")),
            pending=(("data", "op-6", "staging"), ("entry", "op-6", "staging"), ("meta", "op-6", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-7-started",
            offset=2,
            survivors=(("data", "op-7", "staging"), ("entry", "op-7", "staging")),
            pending=(("data", "op-7", "staging"), ("entry", "op-7", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-7-started",
            offset=3,
            survivors=(("data", "op-7", "staging"), ("entry", "op-7", "staging")),
            pending=(("data", "op-7", "staging"), ("entry", "op-7", "staging"), ("meta", "op-7", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-8-started",
            offset=2,
            survivors=(("data", "op-8", "staging"), ("entry", "op-8", "staging")),
            pending=(("data", "op-8", "staging"), ("entry", "op-8", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-8-started",
            offset=3,
            survivors=(("data", "op-8", "staging"), ("entry", "op-8", "staging")),
            pending=(("data", "op-8", "staging"), ("entry", "op-8", "staging"), ("meta", "op-8", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-9-started",
            offset=2,
            survivors=(("data", "op-9", "staging"), ("entry", "op-9", "staging")),
            pending=(("data", "op-9", "staging"), ("entry", "op-9", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-9-started",
            offset=3,
            survivors=(("data", "op-9", "staging"), ("entry", "op-9", "staging")),
            pending=(("data", "op-9", "staging"), ("entry", "op-9", "staging"), ("meta", "op-9", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-10-started",
            offset=2,
            survivors=(("data", "op-10", "staging"), ("entry", "op-10", "staging")),
            pending=(("data", "op-10", "staging"), ("entry", "op-10", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-10-started",
            offset=3,
            survivors=(("data", "op-10", "staging"), ("entry", "op-10", "staging")),
            pending=(("data", "op-10", "staging"), ("entry", "op-10", "staging"), ("meta", "op-10", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-11-started",
            offset=2,
            survivors=(("data", "op-11", "staging"), ("entry", "op-11", "staging")),
            pending=(("data", "op-11", "staging"), ("entry", "op-11", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-11-started",
            offset=3,
            survivors=(("data", "op-11", "staging"), ("entry", "op-11", "staging")),
            pending=(("data", "op-11", "staging"), ("entry", "op-11", "staging"), ("meta", "op-11", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-12-started",
            offset=2,
            survivors=(("data", "op-12", "staging"), ("entry", "op-12", "staging")),
            pending=(("data", "op-12", "staging"), ("entry", "op-12", "staging")),
        ),
        "staging-at-creation-mode",
    ),
    (
        PositionIdentity(
            stage="op-12-started",
            offset=3,
            survivors=(("data", "op-12", "staging"), ("entry", "op-12", "staging")),
            pending=(("data", "op-12", "staging"), ("entry", "op-12", "staging"), ("meta", "op-12", "staging", "mode")),
        ),
        "staging-at-creation-mode",
    ),
)

# The later publication replaces the pointer: the same positions, and one of its own.
LATER_PIN: tuple[tuple[PositionIdentity, str], ...] = (
    *FIRST_PIN,
    (
        PositionIdentity(
            stage="op-11-started",
            offset=5,
            survivors=(("entry", "op-11", "live"),),
            pending=(("entry", "op-11", "live"), ("entry", "op-11", "staging")),
        ),
        "exchange-half-durable",
    ),
)


# --- the publishing world ----------------------------------------------------


@dataclass(frozen=True)
class PublishingWorld:
    """A durable world and its one corpus, side by side in a workspace of their own."""

    workspace: Workspace
    config: registry.WorldConfig
    corpus_id: str
    bindings: epoch.DerivationBindings

    @property
    def corpus_root(self) -> Path:
        [corpus_root] = self.config.corpus_roots
        return corpus_root

    @property
    def pointer(self) -> Path:
        return self.config.world_root / POINTER

    def open(self) -> registry.World:
        """A fresh world over this root, keeping nothing this process knew of it: a sweep
        rebuilds the root at one path, over and over."""
        registry._forget_worlds_under(self.config.world_root)
        return root.open_world(self.config, authority=FULL)

    def publish(self, world: registry.World) -> epoch.Epoch:
        return epoch.build_epoch(world, coverage=frozenset({self.corpus_id}), bindings=self.bindings)


def _build_world(workspace: Workspace) -> PublishingWorld:
    corpus_root = workspace.path / "corpus"
    config = registry.WorldConfig(workspace.path / "world", "7" * 32, (corpus_root,))
    root.init_world_root(config, authority=FULL)
    root.init_corpus_root(corpus_root, authority=FULL)
    root.open_corpus(corpus_root, authority=FULL, profile=WITH_BIOLOGY).adopt_manifest(profile=PINS)
    for node in sample_nodes():
        Corpus(corpus_root).add(node)
    world = root.open_world(config, authority=FULL)
    world.admit(corpus_root, provenance=registry.Fresh())
    corpus_id = registry.load_manifest(corpus_root).corpus_id
    return PublishingWorld(workspace, config, corpus_id, shipped_bindings(world))


@pytest.fixture()
def new_world(work_directory, durable_root) -> Iterator[Callable[[], PublishingWorld]]:
    """Builds unpublished worlds, each in a new workspace that goes with the test.

    `durable_root` is not used as a root here: it is the acceptance gate, an error and
    never a skip where the volume is not certified.
    """
    workspaces: list[Workspace] = []

    def build() -> PublishingWorld:
        workspaces.append(allocate_workspace(work_directory))
        return _build_world(workspaces[-1])

    yield build
    for workspace in workspaces:
        shutil.rmtree(workspace.path)


# --- the workload and what a fresh world reads -------------------------------


def observe(world: PublishingWorld) -> str:
    """The packaging identity a fresh world reads through `epochs/current`.

    `NONE` only where there is no pointer at all. A pointer that names a missing or
    emptied epoch raises the same `EpochUnknown` and is answered `DANGLING`, which no
    test is ever owed.
    """
    try:
        return read.current_epoch(world.open()).packaging_identity
    except EpochUnknown:
        return DANGLING if os.path.lexists(world.pointer) else NONE


@dataclass(frozen=True)
class Publication:
    """One recorded publication, with what a fresh world read before it and after it."""

    recording: Recording
    prior: str
    new: str


def _cut_root(directory: Path) -> CutRoot:
    return CutRoot(directory, root.metadata_root_for(directory))


def _pointer_effect(recording: Recording) -> CreateFileNoClobber | ReplaceFile:
    """The one effect of the publication that writes `epochs/current`."""
    [effect] = [
        effect
        for effect in recording.effects
        if isinstance(effect, CreateFileNoClobber | ReplaceFile) and effect.path == POINTER
    ]
    return effect


def _recorded(world: PublishingWorld, shape: Shape) -> Publication:
    """Record one `build_epoch` of `world`, which must be unpublished: its first
    publication, or the one after it over a corpus that has moved."""
    if shape == "later":
        world.publish(world.open())
        _extra_record(world.corpus_root, "later")
    prior = observe(world)
    writer = world.open()

    def act(backend: Backend) -> epoch.Epoch:
        # The composition root hands this global to the engine at every entry, for the
        # corpus as for the world.
        with pytest.MonkeyPatch.context() as patch:
            patch.setattr(root, "_PRODUCTION_BACKEND", backend)
            return world.publish(writer)

    recording = record(
        Workload(
            name=f"{shape}-publication",
            workspace=world.workspace,
            root=_cut_root(world.config.world_root),
            bystanders=(_cut_root(world.corpus_root),),
            act=act,
        ),
        backend=select_backend(),
        # Made for this one call: `record` undoes all of it before returning.
        patcher=pytest.MonkeyPatch(),
    )
    if recording.error is not None:
        raise recording.error
    assert isinstance(recording.result, epoch.Epoch)
    assert type(_pointer_effect(recording)) is (CreateFileNoClobber if shape == "first" else ReplaceFile)
    return Publication(recording, prior, recording.result.packaging_identity)


# --- the evidence ------------------------------------------------------------


def _provenance(work_directory: Path, home: Path) -> dict[str, object]:
    """What a report was made from: both checkouts and the volume's certified tuple."""

    def git(directory: Path, *arguments: str) -> str:
        return subprocess.run(
            # A status that refreshes no index: neither checkout is this test's to write.
            ["git", "--no-optional-locks", "-C", str(directory), *arguments],
            env={
                "PATH": os.environ["PATH"],
                "HOME": str(home),
                "GIT_CONFIG_GLOBAL": os.devnull,
                "GIT_CONFIG_NOSYSTEM": "1",
            },
            capture_output=True,
            text=True,
            timeout=CHILD_SECONDS,
            check=True,
        ).stdout.strip()

    def checkout(source: str) -> dict[str, object]:
        top = Path(git(Path(source).resolve().parent, "rev-parse", "--show-toplevel"))
        return {
            "source": Path(source).resolve().relative_to(top).as_posix(),
            "commit": git(top, "rev-parse", "HEAD"),
            "clean": git(top, "status", "--porcelain") == "",
        }

    directory = os.open(work_directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        mount = resolve_mount_entry(directory, read_mountinfo())
        configuration = build_configuration(mount, kernel_identifier(), directory_fd=directory)
    finally:
        os.close(directory)
    certified = CERTIFIED_ALLOWLIST.require_match(configuration, root.PRODUCTION_STORAGE)
    return {
        "atoms": checkout(atoms.persistence_cut.__file__),
        "beliefs": checkout(__file__),
        "volume": dataclasses.asdict(certified),
    }


@dataclass(frozen=True)
class Evidence:
    """Where a test writes what it saw, before it asserts anything of it."""

    directory: Path
    provenance: Mapping[str, object]

    def write(self, name: str, document: Mapping[str, object]) -> None:
        text = json.dumps({"provenance": self.provenance, **document}, indent=1)
        (self.directory / f"{name}.json").write_text(text + "\n", encoding="utf-8")

    def write_part(self, name: str, part: str, document: Mapping[str, object]) -> None:
        """Put one test's part into a report it shares with others, which may be writing
        theirs. Each part has its own provenance and replaces only itself."""
        with open(self.directory / f"{name}.json", "a+", encoding="utf-8") as report:
            fcntl.flock(report, fcntl.LOCK_EX)
            report.seek(0)
            parts = json.loads(report.read() or "{}")
            parts[part] = {"provenance": self.provenance, **document}
            report.truncate(0)
            report.write(json.dumps(dict(sorted(parts.items())), indent=1) + "\n")


@pytest.fixture()
def evidence(work_directory, durable_root, tmp_path) -> Evidence:
    """Evidence in `BELIEFS_SWEEP_REPORT_DIR`, or in this test's own directory."""
    directory = Path(os.environ.get("BELIEFS_SWEEP_REPORT_DIR") or tmp_path)
    directory.mkdir(parents=True, exist_ok=True)
    return Evidence(directory, _provenance(work_directory, tmp_path))


# --- the sweep ---------------------------------------------------------------


@dataclass(frozen=True)
class Swept:
    """One sweep, with what it asked: every value `observe` returned, in order, and every
    position whose owed value was compared with one."""

    report: SweepReport
    observations: tuple[str, ...]
    judged: tuple[Position, ...]


def _swept(world: PublishingWorld, recording: Recording, owed: Callable[[Position], str]) -> Swept:
    observations: list[str] = []
    judged: list[Position] = []

    def observed(under_cut: CutRoot) -> str:
        assert under_cut.project_root == world.config.world_root  # rebuilt in place
        observations.append(observe(world))
        return observations[-1]

    def expected(position: Position) -> str:
        judged.append(position)
        return owed(position)

    report = sweep(
        recording,
        observe=observed,
        expect=expected,
        storage=root.PRODUCTION_STORAGE,
        allowlist=CERTIFIED_ALLOWLIST,
        # Made for this one call: `sweep` undoes all of it before returning.
        patcher=pytest.MonkeyPatch(),
        policy=BOUNDARY,
    )
    return Swept(report, tuple(observations), tuple(judged))


def _positions(recording: Recording) -> list[Position]:
    """Every position of the declared domain, by cut."""
    cells, _accounting = enumerate_cells(recording, policy=BOUNDARY)
    return sorted((position for cell in cells for position in cell.positions), key=lambda position: position.cut)


def _check_the_sweep(
    world: PublishingWorld, shape: Shape, pin: Sequence[tuple[PositionIdentity, str]], evidence: Evidence
) -> None:
    publication = _recorded(world, shape)
    recording = publication.recording
    swept = _swept(world, recording, lambda position: publication.new if position.decided else publication.prior)
    report = swept.report
    positions = _positions(recording)
    names = [stage.name for stage in recording.stages]
    before_record = {"seed", *names[: names.index("prepared")]}
    mismatches = report.check_pin(pin)
    evidence.write(
        f"sweep-{shape}",
        {
            "shape": shape,
            "prior": publication.prior,
            "new": publication.new,
            "verdict": report.verdict,
            "pin_mismatches": mismatches,
            "causes": [halt_cause(entry) for entry in report.unobserved],
            "stages": names,
            "effects": [[effect.effect_id, type(effect).__name__] for effect in recording.effects],
            "positions_from_prepared": [
                dataclasses.asdict(position.identity)
                for position in positions
                if position.identity is not None and position.stage not in before_record
            ],
            "report": report.to_json(),
        },
    )

    assert report.verdict == "inconclusive"
    assert mismatches == ()
    # Everything but the pinned positions is held as strictly as under `zero-violation`.
    assert report.disagreements == ()
    assert report.second_pass_violations == ()
    assert report.side_assertion_failures == ()
    assert report.consumer_disagreements == ()
    assert report.residue == ()
    assert (report.refused_cells, report.failed_cells) == (0, 0)
    # Each position of the domain was compared with what it was owed or is pinned, once.
    accounted = [position.identity for position in swept.judged] + [entry.identity for entry in report.unobserved]
    assert len(accounted) == len(set(accounted)) == len(positions) == report.positions_covered
    assert set(accounted) == {position.identity for position in positions}
    # Both entries of every state that did not halt returned a value.
    assert len(swept.observations) == 2 * (report.cells - report.halted_cells)

    first = swept.judged[0]
    assert (first.cut, first.stage, first.survivors) == (recording.first_cut, "seed", frozenset())
    assert swept.observations[:2] == (publication.prior, publication.prior)

    # Of stages at one position the last names the cuts there, which cover them all.
    naming = {stage.position: stage.name for stage in recording.stages}
    observed_stages = {position.stage for position in swept.judged}
    assert [stage.name for stage in recording.stages if naming[stage.position] not in observed_stages] == []
    assert names.index("settlement-durable") < names.index("lease-released")

    assert recording.effect_kinds <= CERTIFIED_EFFECT_KINDS


# --- the kills ---------------------------------------------------------------


@dataclass(frozen=True)
class Attempt:
    """One child killed at `point`: its wait status, how many store transactions its
    observer saw entered and committed, and what a fresh world then read: `UNREADABLE`,
    with the read's own error, where it raised."""

    point: KillPoint
    prior: str
    target: str
    status: int
    entered: int
    committed: int
    value: str
    read_error: str
    stderr: str


def _attempt(world: PublishingWorld, point: KillPoint, prior: str, home: Path) -> Attempt:
    """Publish `world` in a child with `point` armed, then read it."""
    target = _target_identity(world.open(), world.corpus_id, world.bindings)
    reader, writer = os.pipe()
    with contextlib.closing(os.fdopen(reader, encoding="utf-8")) as lines:
        try:
            config = {
                "world_root": str(world.config.world_root),
                "world_id": world.config.world_id,
                "corpus_root": str(world.corpus_root),
                "corpus_id": world.corpus_id,
                "bindings": dataclasses.asdict(world.bindings),
                "point": base64.b64encode(pickle.dumps(point)).decode(),
                "report": writer,
            }
            child = subprocess.run(
                [sys.executable, "-m", "acceptance.publication_child", json.dumps(config)],
                cwd=TESTS,
                env={"PATH": os.environ["PATH"], "HOME": str(home)},
                pass_fds=(writer,),
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=CHILD_SECONDS,
                check=False,  # a killed child is the expected end
            )
        finally:
            os.close(writer)
        # The child is gone and this end is closed, so the pipe reads to its end.
        reported = lines.read().splitlines()
    read_error = ""
    try:
        value = observe(world)
    except Exception as raised:  # noqa: BLE001 - evidence of what the kill left; `_faults` fails it
        value, read_error = UNREADABLE, "".join(traceback.format_exception(raised))
    return Attempt(
        point=point,
        prior=prior,
        target=target,
        status=child.returncode,
        entered=reported.count("entered"),
        committed=reported.count("committed"),
        value=value,
        read_error=read_error,
        stderr=child.stderr,
    )


def _store_commits(recording: Recording) -> list[str]:
    """The labels of the publication's store commits, in order."""
    return [stage.name for stage in recording.stages if stage.kind == "commit"]


def _commit_points(recording: Recording) -> list[KillPoint]:
    """Both sides of every store commit, in order."""
    commits = _store_commits(recording)
    points = [point for point in kill_points(recording) if point.stage in commits]
    assert len(points) == len(set(points)) == 2 * len(commits)
    return points


def _group(recording: Recording, group: int) -> list[KillPoint]:
    """The points of one of the `KILL_GROUPS`, which between them hold each point once."""
    points = _commit_points(recording)
    groups = [points[number::KILL_GROUPS] for number in range(KILL_GROUPS)]
    assert Counter(point for dealt in groups for point in dealt) == Counter(points)
    return groups[group]


def _faults(commits: Sequence[str], point: KillPoint, attempt: Attempt) -> tuple[str, ...]:
    """Every way `attempt` is not a kill at `point`, of a publication with these commits.

    The counts place the kill. An effect is written between its `started` and `done`
    commits, so a kill after the one and a kill before the other have completed the same
    transactions and leave the same epoch; only the transactions entered differ.
    """
    index = commits.index(point.stage) + 1
    after = point.side == "after"
    decision = commits.index("committed") + 1
    decided = index > decision or (index == decision and after)
    owed = {
        "status": -signal.SIGKILL,
        "entered": index,
        "committed": index if after else index - 1,
        "value": attempt.target if decided else attempt.prior,
    }
    return tuple(
        f"{name}: {getattr(attempt, name)!r}, not {expected!r}"
        for name, expected in owed.items()
        if getattr(attempt, name) != expected
    )


def _check_the_kills(
    shape: Shape, recording: Recording, group: int, attempts: Iterator[Attempt], evidence: Evidence
) -> None:
    commits = _store_commits(recording)
    requested = _group(recording, group)
    made: list[Attempt] = []
    try:
        for attempt in attempts:  # one that raises leaves those before it reported
            made.append(attempt)
            if attempt.value == UNREADABLE:
                break
    finally:
        evidence.write_part(
            f"kills-{shape}",
            f"group {group + 1} of {KILL_GROUPS}",
            {
                "tier": "process",
                "shape": shape,
                "store_commits": commits,
                "requested": [[point.stage, point.side] for point in requested],
                "attempts": [
                    {
                        **{field.name: getattr(attempt, field.name) for field in dataclasses.fields(attempt)},
                        "point": [attempt.point.stage, attempt.point.side],
                        "faults": _faults(commits, attempt.point, attempt),
                    }
                    for attempt in made
                ],
            },
        )

    # First, so that a group cut short fails on what cut it short.
    assert [
        (attempt.point, faults, attempt.read_error, attempt.stderr)
        for attempt in made
        if (faults := _faults(commits, attempt.point, attempt))
    ] == []
    assert [attempt.point for attempt in made] == requested
    assert [attempt.point for attempt in made if attempt.target == attempt.prior] == []


# --- what a fresh world reads ------------------------------------------------


@pytest.mark.parametrize("left", ["missing", "emptied"])
def test_observe_reports_a_dangling_pointer(new_world, left):
    world = new_world()
    assert observe(world) == NONE
    published = world.publish(world.open()).packaging_identity
    assert observe(world) == published

    directory = world.config.world_root / "epochs" / published
    shutil.rmtree(directory)
    if left == "emptied":
        directory.mkdir()

    assert world.pointer.is_file()
    assert observe(world) == DANGLING


# --- every cut ---------------------------------------------------------------


def test_a_vacuous_oracle_fails(new_world):
    """An oracle that is always owed the new epoch disagrees with every world read before
    the decision, and with none after it."""
    world = new_world()
    publication = _recorded(world, "first")

    swept = _swept(world, publication.recording, lambda _position: publication.new)

    undecided = {position.identity for position in swept.judged if not position.decided}
    disagreeing = [entry.position.identity for entry in swept.report.consumer_disagreements]
    assert undecided and set(disagreeing) == undecided and len(disagreeing) == len(undecided)
    assert {(entry.expected, entry.observed) for entry in swept.report.consumer_disagreements} == {
        (publication.new, NONE)
    }
    assert swept.report.verdict == "violation"


def test_first_publication_under_every_cut(new_world, evidence):
    _check_the_sweep(new_world(), "first", FIRST_PIN, evidence)


def test_later_publication_under_every_cut(new_world, evidence):
    _check_the_sweep(new_world(), "later", LATER_PIN, evidence)


# --- every store commit ------------------------------------------------------


@pytest.mark.parametrize("group", range(KILL_GROUPS))
def test_first_publication_survives_a_kill_at_every_store_commit(new_world, tmp_path, evidence, group):
    recording = _recorded(new_world(), "first").recording
    assert {"dir-0-0-started", "dir-0-0-done"} <= set(_store_commits(recording))

    def attempts() -> Iterator[Attempt]:
        world = new_world()
        for point in _group(recording, group):
            # Recovery takes a world killed before the decision back to unpublished, and
            # it serves again; any other is left for a new one.
            if observe(world) != NONE:
                world = new_world()
            assert observe(world) == NONE and not os.path.lexists(world.pointer)
            yield _attempt(world, point, NONE, tmp_path)

    _check_the_kills("first", recording, group, attempts(), evidence)


@pytest.mark.parametrize("group", range(KILL_GROUPS))
def test_later_publication_survives_a_kill_at_every_store_commit(new_world, tmp_path, evidence, group):
    """One world throughout, each attempt publishing a corpus moved since the last."""
    world = new_world()
    publication = _recorded(world, "later")

    def attempts() -> Iterator[Attempt]:
        prior = publication.new
        for number, point in enumerate(_group(publication.recording, group)):
            _extra_record(world.corpus_root, f"kill-{number}")
            attempt = _attempt(world, point, prior, tmp_path)
            yield attempt
            prior = attempt.value

    _check_the_kills("later", publication.recording, group, attempts(), evidence)


def test_a_kill_that_leaves_an_unreadable_world_is_reported(new_world, tmp_path, monkeypatch):
    """The report keeps what the child did where the read after it raised, and the group
    ends there."""
    recording = _recorded(new_world(), "first").recording
    world = new_world()
    [first, *_rest] = _group(recording, 0)

    def halting(_world: PublishingWorld) -> str:
        raise RuntimeError("recovery halted")

    monkeypatch.setattr(sys.modules[__name__], "observe", halting)

    with pytest.raises(AssertionError):
        _check_the_kills(
            "first",
            recording,
            0,
            (_attempt(world, point, NONE, tmp_path) for point in _group(recording, 0)),
            Evidence(tmp_path, {}),
        )

    [(_part, report)] = json.loads((tmp_path / "kills-first.json").read_text(encoding="utf-8")).items()
    [attempt] = report["attempts"]
    assert attempt["point"] == [first.stage, first.side]
    assert (attempt["status"], attempt["entered"], attempt["committed"]) == (-signal.SIGKILL, 1, 0)
    assert attempt["value"] == UNREADABLE
    assert "recovery halted" in attempt["read_error"]
    assert attempt["faults"] == [f"value: {UNREADABLE!r}, not {NONE!r}"]


@pytest.mark.parametrize("shape", ["first", "later"])
def test_a_kill_on_the_other_side_of_the_pointer_write_is_caught(new_world, tmp_path, shape):
    """A child killed before it writes `epochs/current`, taken for one killed after.

    The two complete the same transactions and leave a world that reads the same, so
    everything but the transactions entered is what the wrong point expects.
    """
    world = new_world()
    publication = _recorded(world, shape)
    commits = _store_commits(publication.recording)
    pointer = _pointer_effect(publication.recording)
    armed = KillPoint(f"{pointer.effect_id}-started", "after")
    checked = KillPoint(f"{pointer.effect_id}-done", "before")
    if shape == "first":
        world, prior = new_world(), NONE
    else:
        _extra_record(world.corpus_root, "misplaced")
        prior = publication.new

    attempt = _attempt(world, armed, prior, tmp_path)

    assert _faults(commits, armed, attempt) == ()
    assert attempt.status == -signal.SIGKILL
    assert attempt.committed == commits.index(checked.stage)
    assert attempt.value == prior
    assert _faults(commits, checked, attempt) == (f"entered: {attempt.committed}, not {attempt.committed + 1}",)
