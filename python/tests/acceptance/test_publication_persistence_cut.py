"""Epoch publication under persistence cuts and process kills.

The claim is that a fresh world reads the prior epoch at every point of a publication
before the store's `committed` commit, and the new, complete one from it on; and that the
log says the same: one registration, one settlement of it, both named by the record, and
every registered file as that settlement says. Two instruments drive the real
`build_epoch` on the certified volume, for the first publication, which creates
`epochs/current`, and for a later one, which replaces it:

- the sweep (`atoms.persistence_cut`) cuts the world root, recovers each crash state and
  asks a fresh world what it reads. From the `prepared` commit on it covers every state
  the engine's persistence model allows; before it, only a declared family of them
  (`BOUNDARY`), and the report counts the rest. It sweeps a publication that commits and
  one whose last effect fails, which reads the prior epoch throughout. The corpus root is
  never cut;
- the kills end a child process on each side of every store commit of a publication that
  commits, and of its registration's flush, its settlement's and its lease's release. The
  chain is read before anything recovers it, and the entries there must be the ones
  recovery leaves.

The independent model can split a rename. The later publication pins one split pointer
exchange and the first rolled-back one twelve half-undone creates; both stay
inconclusive. Both committing shapes must observe the former interrupted builds. These
regression runs grant no sign-off by themselves.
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
from typing import Literal, cast

import atoms.persistence_cut
import pytest
from atoms.core.effects import CreateFileNoClobber, ReplaceFile
from atoms.core.errors import CapabilityUnavailable
from atoms.core.scratch import scratch_leaf
from atoms.fs.backend import Backend
from atoms.fs.platform import select_backend
from atoms.fs.volume import (
    CERTIFIED_ALLOWLIST,
    AllowlistEntry,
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
    require_ext4_jbd2,
    sweep,
)
from atoms.persistence_cut.projection import inspect
from authority import FULL
from fixtures.world_build import sample_nodes
from fixtures_cut6 import PINS
from nodes.core.corpus import Corpus
from nodes.core.errors import ExecutionError
from profiles import WITH_BIOLOGY
from test_world_epoch_acceptance import _extra_record, _target_identity, shipped_bindings

from beliefs import root
from beliefs.errors import EpochUnknown
from beliefs.world import epoch, read, registry
from beliefs.world.logmodel import RegisteredEntryView, SettledEntryView, WellFormedView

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
PAIRED = CutPolicy(pre_record="boundary", rename_model="ext4-jbd2")

# How the stages of every act end, whatever its outcome.
CLOSING = ("settlement-durable", "settlement-binding", "detach", "lease-released")

TESTS = Path(__file__).resolve().parents[1]

# A child runs for about two seconds; the bound only turns a hang into a failure.
CHILD_SECONDS = 300

# The kill points of a shape are dealt out over this many tests, each with worlds of its
# own, so that they can run side by side.
KILL_GROUPS = 3

# --- the pins ----------------------------------------------------------------
#
# Every one of these formerly halting positions is now owed a judgement in both shapes.
FORMER_STAGING: tuple[PositionIdentity, ...] = (
    PositionIdentity(
        stage="op-0-started",
        offset=2,
        survivors=(("data", "op-0", "staging"), ("entry", "op-0", "staging")),
        pending=(("data", "op-0", "staging"), ("entry", "op-0", "staging")),
    ),
    PositionIdentity(
        stage="op-0-started",
        offset=3,
        survivors=(("data", "op-0", "staging"), ("entry", "op-0", "staging")),
        pending=(("data", "op-0", "staging"), ("entry", "op-0", "staging"), ("meta", "op-0", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-1-started",
        offset=2,
        survivors=(("data", "op-1", "staging"), ("entry", "op-1", "staging")),
        pending=(("data", "op-1", "staging"), ("entry", "op-1", "staging")),
    ),
    PositionIdentity(
        stage="op-1-started",
        offset=3,
        survivors=(("data", "op-1", "staging"), ("entry", "op-1", "staging")),
        pending=(("data", "op-1", "staging"), ("entry", "op-1", "staging"), ("meta", "op-1", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-2-started",
        offset=2,
        survivors=(("data", "op-2", "staging"), ("entry", "op-2", "staging")),
        pending=(("data", "op-2", "staging"), ("entry", "op-2", "staging")),
    ),
    PositionIdentity(
        stage="op-2-started",
        offset=3,
        survivors=(("data", "op-2", "staging"), ("entry", "op-2", "staging")),
        pending=(("data", "op-2", "staging"), ("entry", "op-2", "staging"), ("meta", "op-2", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-3-started",
        offset=2,
        survivors=(("data", "op-3", "staging"), ("entry", "op-3", "staging")),
        pending=(("data", "op-3", "staging"), ("entry", "op-3", "staging")),
    ),
    PositionIdentity(
        stage="op-3-started",
        offset=3,
        survivors=(("data", "op-3", "staging"), ("entry", "op-3", "staging")),
        pending=(("data", "op-3", "staging"), ("entry", "op-3", "staging"), ("meta", "op-3", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-4-started",
        offset=2,
        survivors=(("data", "op-4", "staging"), ("entry", "op-4", "staging")),
        pending=(("data", "op-4", "staging"), ("entry", "op-4", "staging")),
    ),
    PositionIdentity(
        stage="op-4-started",
        offset=3,
        survivors=(("data", "op-4", "staging"), ("entry", "op-4", "staging")),
        pending=(("data", "op-4", "staging"), ("entry", "op-4", "staging"), ("meta", "op-4", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-5-started",
        offset=2,
        survivors=(("data", "op-5", "staging"), ("entry", "op-5", "staging")),
        pending=(("data", "op-5", "staging"), ("entry", "op-5", "staging")),
    ),
    PositionIdentity(
        stage="op-5-started",
        offset=3,
        survivors=(("data", "op-5", "staging"), ("entry", "op-5", "staging")),
        pending=(("data", "op-5", "staging"), ("entry", "op-5", "staging"), ("meta", "op-5", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-6-started",
        offset=2,
        survivors=(("data", "op-6", "staging"), ("entry", "op-6", "staging")),
        pending=(("data", "op-6", "staging"), ("entry", "op-6", "staging")),
    ),
    PositionIdentity(
        stage="op-6-started",
        offset=3,
        survivors=(("data", "op-6", "staging"), ("entry", "op-6", "staging")),
        pending=(("data", "op-6", "staging"), ("entry", "op-6", "staging"), ("meta", "op-6", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-7-started",
        offset=2,
        survivors=(("data", "op-7", "staging"), ("entry", "op-7", "staging")),
        pending=(("data", "op-7", "staging"), ("entry", "op-7", "staging")),
    ),
    PositionIdentity(
        stage="op-7-started",
        offset=3,
        survivors=(("data", "op-7", "staging"), ("entry", "op-7", "staging")),
        pending=(("data", "op-7", "staging"), ("entry", "op-7", "staging"), ("meta", "op-7", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-8-started",
        offset=2,
        survivors=(("data", "op-8", "staging"), ("entry", "op-8", "staging")),
        pending=(("data", "op-8", "staging"), ("entry", "op-8", "staging")),
    ),
    PositionIdentity(
        stage="op-8-started",
        offset=3,
        survivors=(("data", "op-8", "staging"), ("entry", "op-8", "staging")),
        pending=(("data", "op-8", "staging"), ("entry", "op-8", "staging"), ("meta", "op-8", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-9-started",
        offset=2,
        survivors=(("data", "op-9", "staging"), ("entry", "op-9", "staging")),
        pending=(("data", "op-9", "staging"), ("entry", "op-9", "staging")),
    ),
    PositionIdentity(
        stage="op-9-started",
        offset=3,
        survivors=(("data", "op-9", "staging"), ("entry", "op-9", "staging")),
        pending=(("data", "op-9", "staging"), ("entry", "op-9", "staging"), ("meta", "op-9", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-10-started",
        offset=2,
        survivors=(("data", "op-10", "staging"), ("entry", "op-10", "staging")),
        pending=(("data", "op-10", "staging"), ("entry", "op-10", "staging")),
    ),
    PositionIdentity(
        stage="op-10-started",
        offset=3,
        survivors=(("data", "op-10", "staging"), ("entry", "op-10", "staging")),
        pending=(("data", "op-10", "staging"), ("entry", "op-10", "staging"), ("meta", "op-10", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-11-started",
        offset=2,
        survivors=(("data", "op-11", "staging"), ("entry", "op-11", "staging")),
        pending=(("data", "op-11", "staging"), ("entry", "op-11", "staging")),
    ),
    PositionIdentity(
        stage="op-11-started",
        offset=3,
        survivors=(("data", "op-11", "staging"), ("entry", "op-11", "staging")),
        pending=(("data", "op-11", "staging"), ("entry", "op-11", "staging"), ("meta", "op-11", "staging", "mode")),
    ),
    PositionIdentity(
        stage="op-12-started",
        offset=2,
        survivors=(("data", "op-12", "staging"), ("entry", "op-12", "staging")),
        pending=(("data", "op-12", "staging"), ("entry", "op-12", "staging")),
    ),
    PositionIdentity(
        stage="op-12-started",
        offset=3,
        survivors=(("data", "op-12", "staging"), ("entry", "op-12", "staging")),
        pending=(("data", "op-12", "staging"), ("entry", "op-12", "staging"), ("meta", "op-12", "staging", "mode")),
    ),
)

# Only a later publication replaces the pointer.
FIRST_PIN: tuple[tuple[PositionIdentity, str], ...] = ()
LATER_PIN: tuple[tuple[PositionIdentity, str], ...] = (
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

# Undoing a create moves the live entry back to its staging name, and the independent model
# can keep the one half of that without the other. A publication whose last effect fails
# undoes the twelve before it; in a first one all twelve are creates.
FIRST_ROLLBACK_PIN: tuple[tuple[PositionIdentity, str], ...] = tuple(
    (
        PositionIdentity(
            stage=f"op-{number}-undo_started",
            offset=1,
            survivors=(("entry", f"op-{number}", "staging"),),
            pending=(("entry", f"op-{number}", "live"), ("entry", f"op-{number}", "staging")),
        ),
        "undo-half-durable",
    )
    for number in range(12)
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


# --- what the log says of one transaction ------------------------------------


class LogUnreadable(Exception):
    """The log of a world gave no reading: a chain that is not well formed, or two reads
    of it that disagree."""


@dataclass(frozen=True)
class Reference:
    """The registration a log reading is held to, with each registered path's state before
    the act and after it as the engine's own values."""

    digest: str
    txid: str
    initial: tuple[tuple[str, object], ...]
    final: tuple[tuple[str, object], ...]


@dataclass(frozen=True)
class LogReading:
    """What the store and the chain hold of one transaction, and whether the files it
    registered are as its settlement says.

    `bound` says the record holds a registration and a settlement digest and they are the
    chain's. `pending` counts the unsettled registrations of the whole chain.
    `registration` is `none` where no registration names the transaction, `same` where the
    one that does is the reference, by digest, and the record and every settlement name
    it, and `other` otherwise. `surface` holds each registered path that is not in the
    state owed, with the owed state and the one found.
    """

    record: str
    registrations: int
    settlements: tuple[str, ...]
    bound: bool
    pending: int
    active: bool
    registration: str
    surface: tuple[tuple[str, str, str], ...]


# The only readings any test is owed: of a publication that never came to have a record,
# of one that was rolled back, and of one that committed.
NO_RECORD = LogReading("absent", 0, (), False, 0, False, "none", ())
ROLLED_BACK = LogReading("ROLLED_BACK", 1, ("rolled back",), True, 0, False, "same", ())
COMMITTED = LogReading("COMMITTED", 1, ("committed",), True, 0, False, "same", ())


@dataclass(frozen=True)
class Reading:
    """What a fresh world reads through `epochs/current`, with the log's own account."""

    epoch: str
    log: LogReading


def _chain(world: PublishingWorld, *, detached: bool) -> WellFormedView:
    """The world's chain as verification reads it. A detached read takes no lock and runs
    no recovery, so it shows what a kill left."""
    seam = root.log_seam()
    view = (seam.inspect_detached if detached else seam.inspect_registered)(world.config.world_root)
    if not isinstance(view, WellFormedView):
        raise LogUnreadable(f"the chain is not well formed: {view!r}")
    return view


def _reference_of(entry: RegisteredEntryView, identity: str) -> Reference:
    """`entry` as a reference, once it registers the publication of epoch `identity` and
    nothing else: the epoch's members, the pointer and one log-head record."""
    named = {f"epochs/{identity}/{member}" for member in epoch.EPOCH_MEMBERS} | {POINTER}
    for states in (entry.initial, entry.final):
        paths = [path for path, _state in states]
        assert len(paths) == len(set(paths)) and named <= set(paths)
        [log_head] = set(paths) - named
        assert Path(log_head).parent == Path("registry") and Path(log_head).suffix == ".yaml"
    return Reference(entry.digest, entry.txid, entry.initial, entry.final)


def _reference(world: PublishingWorld, txid: str, identity: str) -> Reference:
    """The one registration of `txid` the chain holds now, as a reference."""
    [entry] = [
        entry
        for entry in _chain(world, detached=False).entries
        if isinstance(entry, RegisteredEntryView) and entry.txid == txid
    ]
    return _reference_of(entry, identity)


def _differing(world: PublishingWorld, owed: Sequence[tuple[str, object]]) -> tuple[tuple[str, str, str], ...]:
    """Each path whose state on disk is not the owed one, with both states."""
    seam = root.log_seam()
    found = dict(seam.capture(world.config.world_root, tuple(path for path, _state in owed)))

    def stated(state: object) -> str:
        return " ".join(f"{name}={value}" for name, value in seam.state_facts(state))

    return tuple((path, stated(state), stated(found[path])) for path, state in owed if found[path] != state)


def _inspected(world: PublishingWorld, txid: str | None) -> dict:
    """What the harness reads back of the world, of `txid` where one is named."""
    return inspect(
        world.config.world_root,
        root.metadata_root_for(world.config.world_root),
        root.PRODUCTION_STORAGE,
        CERTIFIED_ALLOWLIST,
        txid,
    )


def _log_reading(world: PublishingWorld, txid: str, reference: Reference | None) -> LogReading:
    """Read the log of `txid` through the store and the chain, which must agree on it.

    Without a reference no path is compared, and a registration found is `other`.
    """
    view = _chain(world, detached=False)
    found = _inspected(world, txid)
    record, chain = found["record"], found["chain"]
    if chain["failures"]:
        raise LogUnreadable(f"the chain pairs its entries wrongly: {chain['failures']}")
    registrations = {digest for digest, named in chain["registrations"].items() if named == txid}
    settlements = {digest for digest, named in chain["settlements"].items() if named == txid}
    registered = [e for e in view.entries if isinstance(e, RegisteredEntryView) and e.txid == txid]
    settled = [e for e in view.entries if isinstance(e, SettledEntryView) and e.txid == txid]
    if {e.digest for e in registered} != registrations or {e.digest for e in settled} != settlements:
        raise LogUnreadable(f"the two reads of the chain hold different entries of {txid}")

    outcomes = tuple("committed" if entry.committed else "rolled back" for entry in settled)
    if not registrations:
        registration = "none"
    elif (
        reference is not None
        and record is not None
        and registrations == {reference.digest}
        and record.registration_digest == reference.digest
        and all(entry.registration == reference.digest for entry in settled)
    ):
        registration = "same"
    else:
        registration = "other"
    if reference is None:
        surface = ()
    else:
        surface = _differing(world, reference.final if outcomes == ("committed",) else reference.initial)
    return LogReading(
        record="absent" if record is None else record.state.name,
        registrations=len(registrations),
        settlements=outcomes,
        bound=record is not None
        and registrations == {record.registration_digest}
        and settlements == {record.settlement_digest},
        pending=len(view.pending),
        active=record is not None and found["projection"][-1],
        registration=registration,
        surface=surface,
    )


# --- the recording -----------------------------------------------------------


@dataclass(frozen=True)
class Publication:
    """One recorded publication: the epoch a fresh world read before it, the one it was to
    publish, the one a fresh world read once the act had returned or raised, and the
    registration the recorded execution wrote."""

    recording: Recording
    prior: str
    new: str
    after: str
    reference: Reference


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


def _recorded(world: PublishingWorld, shape: Shape, *, fail_effect: int | None = None) -> Publication:
    """Record one `build_epoch` of `world`, which must be unpublished: its first
    publication, or the one after it over a corpus that has moved.

    With `fail_effect` that effect is made to fail, and what the act raised is kept on the
    recording for `_rollback_faults` to judge.
    """
    if shape == "later":
        world.publish(world.open())
        _extra_record(world.corpus_root, "later")
    prior = observe(world)
    new = _target_identity(world.open(), world.corpus_id, world.bindings)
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
        fail_effect=fail_effect,
    )
    if fail_effect is None:
        if recording.error is not None:
            raise recording.error
        assert isinstance(recording.result, epoch.Epoch)
        assert recording.result.packaging_identity == new
    assert type(_pointer_effect(recording)) is (CreateFileNoClobber if shape == "first" else ReplaceFile)
    after = observe(world)
    return Publication(recording, prior, new, after, _reference(world, recording.txid, new))


def _last_effect(world: PublishingWorld, shape: Shape) -> int:
    """The ordinal of a publication's last effect, whose failure undoes every other,
    counted on one that commits. `world` must be unpublished and is used up."""
    return len(_recorded(world, shape).recording.effects) - 1


def _rollback_faults(publication: Publication) -> tuple[str, ...]:
    """Every way `publication` is not one whose act raised the executor's error and was
    rolled back, settled and released before it did."""
    recording = publication.recording
    names = [stage.name for stage in recording.stages]
    undone = names[names.index("rolling_back") :] if "rolling_back" in names else []
    started = [effect.effect_id for effect in recording.effects if f"{effect.effect_id}-started" in names]
    left = [name for name in started if not {f"{name}-undo_started", f"{name}-undone"} <= set(undone)]
    faults = {
        f"error: {recording.error!r}, not an ExecutionError": not isinstance(recording.error, ExecutionError),
        f"result: {recording.result!r}, not None": recording.result is not None,
        f"decision: at {recording.decision_position}, not None": recording.decision_position is not None,
        f"stages: {names}": "rolled_back" not in names or "committed" in names,
        f"undo: {left} started and not undone": bool(left) or not started,
        f"closing: {names[-len(CLOSING) :]}, not {CLOSING}": tuple(names[-len(CLOSING) :]) != CLOSING,
        f"after: {publication.after!r}, not {publication.prior!r}": publication.after != publication.prior,
    }
    return tuple(fault for fault, holds in faults.items() if holds)


# --- the evidence ------------------------------------------------------------


def _certified(work_directory: Path) -> AllowlistEntry:
    directory = os.open(work_directory, os.O_RDONLY | os.O_DIRECTORY)
    try:
        mount = resolve_mount_entry(directory, read_mountinfo())
        configuration = build_configuration(mount, kernel_identifier(), directory_fd=directory)
    finally:
        os.close(directory)
    return CERTIFIED_ALLOWLIST.require_match(configuration, root.PRODUCTION_STORAGE)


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
            "clean": not git(top, "status", "--porcelain", "--untracked-files=no")
            and not git(top, "ls-files", "--others", "--exclude-standard", "--", "python/"),
        }

    certified = _certified(work_directory)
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
    """One sweep, with what it asked: every value `observe` returned, in order, every
    position whose owed value was compared with one, and the value each was compared with."""

    report: SweepReport
    observations: tuple[Reading, ...]
    judged: tuple[Position, ...]
    readings: tuple[Reading, ...]


def _check_volume(under_cut: CutRoot, evidence: Evidence, policy: CutPolicy) -> None:
    project = _certified(under_cut.project_root)
    metadata = _certified(under_cut.metadata_root)
    assert project == metadata
    assert evidence.provenance.get("volume") == dataclasses.asdict(project)
    if policy.rename_model == "ext4-jbd2":
        require_ext4_jbd2(project)


def _before_record(recording: Recording) -> set[str]:
    """The stages of the positions cut before the act's `prepared` commit."""
    names = [stage.name for stage in recording.stages]
    return {"seed", *names[: names.index("prepared")]}


def _owed(publication: Publication) -> Callable[[Position], Reading]:
    """What a fresh world reads at each position: the prior epoch until the decision is
    durable and the new one from it on, with the log's account of either."""
    before = _before_record(publication.recording)

    def owed(position: Position) -> Reading:
        if position.stage in before:
            return Reading(publication.prior, NO_RECORD)
        if position.decided:
            return Reading(publication.new, COMMITTED)
        return Reading(publication.prior, ROLLED_BACK)

    return owed


def _swept(
    world: PublishingWorld,
    publication: Publication,
    owed: Callable[[Position], Reading],
    evidence: Evidence,
    policy: CutPolicy,
) -> Swept:
    recording = publication.recording
    _check_volume(recording.workload.root, evidence, policy)
    observations: list[Reading] = []
    judged: list[tuple[Position, Reading]] = []

    def observed(under_cut: CutRoot) -> Reading:
        assert under_cut.project_root == world.config.world_root  # rebuilt in place
        _check_volume(under_cut, evidence, policy)
        # The epoch first: opening the world is what recovers it.
        value = observe(world)
        observations.append(Reading(value, _log_reading(world, recording.txid, publication.reference)))
        return observations[-1]

    def expected(position: Position) -> Reading:
        judged.append((position, owed(position)))
        return judged[-1][1]

    report = sweep(
        recording,
        observe=observed,
        expect=expected,
        storage=root.PRODUCTION_STORAGE,
        allowlist=CERTIFIED_ALLOWLIST,
        # Made for this one call: `sweep` undoes all of it before returning.
        patcher=pytest.MonkeyPatch(),
        policy=policy,
    )
    # A position the harness reports no disagreement at read what it was owed.
    found = {entry.position: cast(Reading, entry.observed) for entry in report.consumer_disagreements}
    return Swept(
        report,
        tuple(observations),
        tuple(position for position, _value in judged),
        tuple(found.get(position, value) for position, value in judged),
    )


def _naming(recording: Recording) -> dict[str, str]:
    """The stage that names the cuts at each stage: of those at one position, the last."""
    last = {stage.position: stage.name for stage in recording.stages}
    return {stage.name: last[stage.position] for stage in recording.stages}


def _log_evidence(publication: Publication, swept: Swept) -> dict[str, object]:
    """What a sweep's report says of the log: each reading a judged position gave, with how
    many gave it, and what the readings were held to."""
    judged = {position.stage for position in swept.judged}
    return {
        "log_readings": [
            {"reading": dataclasses.asdict(reading), "positions": count}
            for reading, count in Counter(reading.log for reading in swept.readings).items()
        ],
        "reference": {
            "digest": publication.reference.digest,
            "txid": publication.reference.txid,
            "paths": [path for path, _state in publication.reference.final],
        },
        "surfaces_named": sorted({named for reading in swept.observations for named in reading.log.surface}),
        "judged_stages": [
            {"stage": name, "cuts_named": named}
            for name, named in _naming(publication.recording).items()
            if named in judged
        ],
    }


def _check_the_stages(recording: Recording, swept: Swept, terminal: str) -> None:
    """The recording passed the log's stages in their order, and the sweep judged the cuts
    of each stage a registration or a settlement could be lost at."""
    names = [stage.name for stage in recording.stages]
    naming = _naming(recording)
    judged = {position.stage for position in swept.judged}
    assert [name for name in names if naming[name] not in judged] == []
    # The entry is durable and the record does not name it yet.
    assert "registration-durable" in judged
    assert [name for name in (terminal, *CLOSING) if naming[name] not in judged] == []
    assert names.index("registration-durable") < names.index("applying")
    # A recording holds what happened while the act ran, so the settlement was durable and
    # the lease released before the act returned or raised.
    assert tuple(names[-len(CLOSING) :]) == CLOSING and names.index(terminal) < len(names) - len(CLOSING)


def _positions(recording: Recording, policy: CutPolicy):
    """Keep both pointer images at the replacement cut alongside the ordered positions."""
    cells, accounting = enumerate_cells(recording, policy=policy)
    positions = sorted((p for cell in cells for p in cell.positions), key=lambda p: p.cut)
    endpoints = {}
    if policy == PAIRED and isinstance(pointer := _pointer_effect(recording), ReplaceFile):
        slot = scratch_leaf(recording.txid, pointer.effect_id, "staging")
        window = LATER_PIN[0][0]
        for cell in cells:
            for position in cell.positions:
                label = position.identity
                if label is None or (label.stage, label.offset) != (window.stage, window.offset):
                    continue
                tree = cell.state.tree
                endpoints[label] = (
                    tree[f"project/{POINTER}"][1],
                    tree.get(f"project/epochs/{slot}", (None, None))[1],
                )
    return positions, accounting, endpoints


def _check_pointer(endpoints, prior: str, new: str) -> None:
    exchange = LATER_PIN[0][0]
    before = dataclasses.replace(exchange, survivors=())
    staged = dataclasses.replace(before, predecessors=(exchange.pending[1],))
    published = dataclasses.replace(staged, survivors=exchange.pending)
    old_bytes, new_bytes = (prior + "\n").encode(), (new + "\n").encode()
    assert endpoints == {
        before: (old_bytes, None),
        staged: (old_bytes, new_bytes),
        published: (new_bytes, old_bytes),
    }


def _check_policy(report: SweepReport, policy: CutPolicy) -> None:
    assert report.rename_model == policy.rename_model
    assert report.cells + report.deduped == report.positions_covered
    for row in report.rename_cuts:
        assert row.independent - row.removed + row.added == row.legal
        assert row.legal == row.new_cells + row.deduped + sum(row.skips.values())


def _check_the_pin_is_exact(report: SweepReport, pin: Sequence[tuple[PositionIdentity, str]]) -> None:
    """A pin that is empty, or right but for one position or one cause, is refused."""
    (identity, cause), *rest = pin
    other = "undo-half-durable" if cause == "exchange-half-durable" else "exchange-half-durable"
    assert len(report.check_pin(())) == len(pin)
    [unpinned] = report.check_pin(rest)
    assert unpinned.startswith(f"unobserved and not pinned: {identity} ")
    [miscaused] = report.check_pin([(identity, other), *rest])
    assert miscaused.startswith(f"pinned as {other}, unobserved for another cause: {identity} ")


def _judged_sweep(
    world: PublishingWorld,
    publication: Publication,
    pin: Sequence[tuple[PositionIdentity, str]],
    evidence: Evidence,
    policy: CutPolicy,
    name: str,
    stated: Mapping[str, object],
):
    """Sweep `publication`, report it as `name` with what the caller has `stated` of it, and
    hold the sweep to its pin and to the whole of its domain. Returns the sweep, and the
    pointer's images at the replacement cut."""
    recording = publication.recording
    swept = _swept(world, publication, _owed(publication), evidence, policy)
    report = swept.report
    positions, accounting, endpoints = _positions(recording, policy)
    names = [stage.name for stage in recording.stages]
    before_record = _before_record(recording)
    mismatches = report.check_pin(pin)
    evidence.write(
        name,
        {
            **stated,
            "model": policy.rename_model,
            "accounting": dataclasses.asdict(accounting),
            "observations": len(swept.observations),
            "judged": len(swept.judged),
            "stage_details": [dataclasses.asdict(s) for s in recording.stages],
            "pointer_endpoints": [
                [dataclasses.asdict(label), repr(live), repr(stage)] for label, (live, stage) in endpoints.items()
            ],
            "prior": publication.prior,
            "new": publication.new,
            "after": publication.after,
            "verdict": report.verdict,
            "pin": [[dataclasses.asdict(identity), cause] for identity, cause in pin],
            "pin_mismatches": mismatches,
            "causes": [halt_cause(entry) for entry in report.unobserved],
            "stages": names,
            "effects": [[effect.effect_id, type(effect).__name__] for effect in recording.effects],
            "positions_from_prepared": [
                dataclasses.asdict(position.identity)
                for position in positions
                if position.identity is not None and position.stage not in before_record
            ],
            **_log_evidence(publication, swept),
            "report": report.to_json(),
        },
    )

    _check_policy(report, policy)
    assert report.rename_model == accounting.rename_model and report.rename_cuts == accounting.rename_cuts
    assert report.cells == accounting.cells and report.left_out == accounting.left_out
    assert report.skips == accounting.skips and report.probe_folded == accounting.probe_folded
    if pin:
        _check_the_pin_is_exact(report, pin)
    assert report.verdict == ("inconclusive" if pin else "zero-violation")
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
    assert swept.observations[:2] == (Reading(publication.prior, NO_RECORD),) * 2
    assert recording.effect_kinds <= CERTIFIED_EFFECT_KINDS
    return swept, endpoints


def _check_the_sweep(
    world: PublishingWorld,
    shape: Shape,
    pin: Sequence[tuple[PositionIdentity, str]],
    evidence: Evidence,
    policy: CutPolicy,
) -> None:
    """Sweep a publication that commits."""
    publication = _recorded(world, shape)
    name = f"sweep-{policy.rename_model}-{shape}"
    swept, endpoints = _judged_sweep(world, publication, pin, evidence, policy, name, {"shape": shape})

    if policy == PAIRED and shape == "later":
        _check_pointer(endpoints, publication.prior, publication.new)
    observed = Counter(position.identity for position in swept.judged)
    assert len(set(FORMER_STAGING)) == 26
    assert all(observed[identity] == 1 for identity in FORMER_STAGING)
    assert set(swept.readings) == {
        Reading(publication.prior, NO_RECORD),
        Reading(publication.prior, ROLLED_BACK),
        Reading(publication.new, COMMITTED),
    }
    _check_the_stages(publication.recording, swept, "committed")
    assert isinstance(publication.recording.result, epoch.Epoch)


def _check_the_rolled_back_sweep(
    world: PublishingWorld,
    publication: Publication,
    shape: Shape,
    pin: Sequence[tuple[PositionIdentity, str]],
    evidence: Evidence,
    policy: CutPolicy,
) -> None:
    """Sweep a publication whose last effect failed: no position of it reads the epoch it
    was to publish."""
    recording = publication.recording
    names = {stage.name for stage in recording.stages}
    effects = [effect.effect_id for effect in recording.effects]
    failed = [name for name in effects if f"{name}-started" in names and f"{name}-done" not in names]
    # Of this very recording, before the sweep rebuilds its world.
    faults = _rollback_faults(publication)
    stated = {
        "shape": shape,
        "failed_effects": failed,
        "error": [type(recording.error).__name__, str(recording.error)],
        "rollback_faults": faults,
    }
    name = f"sweep-{policy.rename_model}-{shape}-rollback"
    swept, _endpoints = _judged_sweep(world, publication, pin, evidence, policy, name, stated)

    assert faults == ()
    assert failed == effects[-1:]
    assert not any(position.decided for position in swept.judged)
    assert set(swept.readings) == {
        Reading(publication.prior, NO_RECORD),
        Reading(publication.prior, ROLLED_BACK),
    }
    _check_the_stages(recording, swept, "rolled_back")


# --- the kills ---------------------------------------------------------------


@dataclass(frozen=True)
class Gained:
    """What a chain view shows that the chain did not hold before the child ran: each
    pending pair (transaction, registration), each registration with its transaction, and
    each settlement with the registration it names."""

    pending: tuple[tuple[str, str], ...]
    registrations: tuple[tuple[str, str], ...]
    settlements: tuple[tuple[str, str], ...]


NOTHING = Gained((), (), ())


@dataclass(frozen=True)
class Held:
    """What the store and the chain held before the child ran, by id and digest."""

    records: tuple[str, ...]
    entries: tuple[str, ...]
    pending: tuple[tuple[str, str], ...]


@dataclass(frozen=True)
class Recovered:
    """What is new once a fresh world has read: the records, the chain's gain, and the two
    digests the one new record holds."""

    records: tuple[str, ...]
    chain: Gained
    registration_digest: str | None
    settlement_digest: str | None


@dataclass(frozen=True)
class Attempt:
    """One child killed at `point`: its wait status, how many store transactions its
    observer saw entered and committed, the chain it left before anything recovered it,
    and what a fresh world then read, `UNREADABLE` where that raised.

    `reference` and `log` are of the attempt's own transaction, and `None` where it left
    none. `read_error` is the error of whichever read raised; what was to follow that read
    is `None`.
    """

    point: KillPoint
    prior: str
    target: str
    status: int
    entered: int
    committed: int
    before: Held
    detached: Gained | None
    value: str
    after: Recovered | None
    reference: Reference | None
    log: LogReading | None
    read_error: str
    stderr: str


def _held(world: PublishingWorld) -> Held:
    view = _chain(world, detached=False)
    return Held(
        records=tuple(sorted(_inspected(world, None)["records"])),
        entries=tuple(entry.digest for entry in view.entries),
        pending=view.pending,
    )


def _gained(view: WellFormedView, before: Held) -> Gained:
    new = [entry for entry in view.entries if entry.digest not in before.entries]
    return Gained(
        pending=tuple(pair for pair in view.pending if pair not in before.pending),
        registrations=tuple((entry.digest, entry.txid) for entry in new if isinstance(entry, RegisteredEntryView)),
        settlements=tuple((entry.digest, entry.registration) for entry in new if isinstance(entry, SettledEntryView)),
    )


def _attempt(world: PublishingWorld, point: KillPoint, prior: str, home: Path) -> Attempt:
    """Publish `world` in a child with `point` armed, then read it: its chain before
    anything enters the root, then what a fresh world reads, then the log."""
    target = _target_identity(world.open(), world.corpus_id, world.bindings)
    before = _held(world)
    reader, writer = os.pipe()
    with contextlib.closing(os.fdopen(reader, encoding="utf-8")) as lines:
        try:
            config = {
                "atoms_source": str(Path(atoms.persistence_cut.__file__).resolve()),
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
    detached, value, after, reference, log, read_error = None, UNREADABLE, None, None, None, ""
    try:
        left = _chain(world, detached=True)
        detached = _gained(left, before)
        value = observe(world)
        records = tuple(sorted(set(_inspected(world, None)["records"]) - set(before.records)))
        txid = records[0] if len(records) == 1 else None
        record = None if txid is None else _inspected(world, txid)["record"]
        after = Recovered(
            records=records,
            chain=_gained(_chain(world, detached=False), before),
            registration_digest=None if record is None else record.registration_digest,
            settlement_digest=None if record is None else record.settlement_digest,
        )
        if txid is not None:
            seen = [e for e in left.entries if isinstance(e, RegisteredEntryView) and e.txid == txid]
            reference = _reference_of(seen[0], target) if seen else _reference(world, txid, target)
            log = _log_reading(world, txid, reference)
    except Exception as raised:  # noqa: BLE001 - evidence of what the kill left; `_faults` fails it
        read_error = "".join(traceback.format_exception(raised))
    return Attempt(
        point=point,
        prior=prior,
        target=target,
        status=child.returncode,
        entered=reported.count("entered"),
        committed=reported.count("committed"),
        before=before,
        detached=detached,
        value=value,
        after=after,
        reference=reference,
        log=log,
        read_error=read_error,
        stderr=child.stderr,
    )


def _store_commits(recording: Recording) -> list[str]:
    """The labels of the publication's store commits, in order."""
    return [stage.name for stage in recording.stages if stage.kind == "commit"]


def _points(recording: Recording) -> list[KillPoint]:
    """Both sides of every store commit and of the three marks a call makes, in order."""
    points = list(kill_points(recording))
    assert len(points) == len(set(points)) == 2 * len(_store_commits(recording)) + 6
    return points


def _point(recording: Recording, stage: str, side: Literal["before", "after"]) -> KillPoint:
    """The recording's own point there, which for a mark says where a child finds it."""
    [point] = [point for point in _points(recording) if (point.stage, point.side) == (stage, side)]
    return point


def _group(recording: Recording, group: int) -> list[KillPoint]:
    """The points of one of the `KILL_GROUPS`, which between them hold each point once."""
    points = _points(recording)
    groups = [points[number::KILL_GROUPS] for number in range(KILL_GROUPS)]
    assert Counter(point for dealt in groups for point in dealt) == Counter(points)
    return groups[group]


@dataclass(frozen=True)
class OwedKill:
    """What a kill at one point leaves of a publication that commits.

    `entered` and `committed` count its store transactions. `registered` and `settled` say
    whether the chain already holds those entries of it, `recorded` whether the store holds
    its record, and `decided` whether that record is committed.
    """

    entered: int
    committed: int
    recorded: bool
    registered: bool
    decided: bool
    settled: bool


def _owed_kill(recording: Recording, point: KillPoint) -> OwedKill:
    """The place of `point` in the recording's stage order.

    An effect is written between its `started` and `done` commits, so a kill after the one
    and a kill before the other have completed the same transactions and leave the same
    epoch; only the transactions entered differ. The two sides of a mark leave the same
    world: the entry a flush makes durable is in the page cache before it.
    """
    names = [stage.name for stage in recording.stages]
    place, after = names.index(point.stage), point.side == "after"
    earlier = sum(stage.kind == "commit" for stage in recording.stages[:place])
    commit = recording.stages[place].kind == "commit"

    def passed(stage: str) -> bool:
        return place > names.index(stage) or (point.stage == stage and after)

    return OwedKill(
        entered=earlier + commit,
        committed=earlier + (commit and after),
        recorded=passed("prepared"),
        registered=place >= names.index("registration-durable"),
        decided=passed("committed"),
        settled=place >= names.index("settlement-durable"),
    )


def _shows(detached: Gained | None, owed: OwedKill) -> bool:
    """Whether the chain before recovery holds the entries owed at the point: none, one
    registration that is pending, or one that its settlement names."""
    if detached is None or not owed.registered:
        return detached == NOTHING
    if len(detached.registrations) != 1:
        return False
    [(digest, txid)] = detached.registrations
    if not owed.settled:
        return detached.settlements == () and detached.pending == ((txid, digest),)
    return [named for _digest, named in detached.settlements] == [digest] and detached.pending == ()


def _continues(detached: Gained, after: Recovered) -> bool:
    """Whether the entries seen before recovery are, by digest, the ones there after it
    and the ones the record names."""
    if detached.registrations:
        digests = {digest for digest, _txid in detached.registrations}
        if (
            after.chain.registrations != detached.registrations
            or {after.registration_digest} != digests
            or {named for _digest, named in after.chain.settlements} != digests
        ):
            return False
    if detached.settlements:
        digests = {digest for digest, _named in detached.settlements}
        return after.chain.settlements == detached.settlements and {after.settlement_digest} == digests
    return True


def _faults(recording: Recording, point: KillPoint, attempt: Attempt) -> tuple[str, ...]:
    """Every way `attempt` is not a kill at `point`, of a publication recorded as
    `recording`. It reads the attempt alone, and no world."""
    owed = _owed_kill(recording, point)
    expected = {
        "status": -signal.SIGKILL,
        "entered": owed.entered,
        "committed": owed.committed,
        "value": attempt.target if owed.decided else attempt.prior,
    }
    if not owed.recorded:
        expected |= {"after": Recovered((), NOTHING, None, None), "log": None}
    faults = [
        f"{name}: {getattr(attempt, name)!r}, not {value!r}"
        for name, value in expected.items()
        if getattr(attempt, name) != value
    ]
    if not _shows(attempt.detached, owed):
        faults.append(f"window: {attempt.detached!r} before recovery, owed {owed!r}")
    if attempt.detached is not None and attempt.after is not None and not _continues(attempt.detached, attempt.after):
        faults.append(f"continuity: {attempt.detached!r} before recovery, {attempt.after!r} after it")
    if owed.recorded:
        records = None if attempt.after is None else attempt.after.records
        if records is None or len(records) != 1:
            faults.append(f"records: {records!r} new, not one")
        reading = COMMITTED if owed.decided else ROLLED_BACK
        if attempt.log != reading:
            faults.append(f"log: {attempt.log!r}, not {reading!r}")
    return tuple(faults)


def _attempt_evidence(recording: Recording, attempt: Attempt) -> dict[str, object]:
    reference = attempt.reference
    return {
        **{field.name: getattr(attempt, field.name) for field in dataclasses.fields(attempt)},
        "point": [attempt.point.stage, attempt.point.side],
        "before": dataclasses.asdict(attempt.before),
        "detached": attempt.detached and dataclasses.asdict(attempt.detached),
        "after": attempt.after and dataclasses.asdict(attempt.after),
        "reference": reference
        and {"digest": reference.digest, "txid": reference.txid, "paths": [path for path, _state in reference.final]},
        "log": attempt.log and dataclasses.asdict(attempt.log),
        "faults": _faults(recording, attempt.point, attempt),
    }


def _check_the_kills(
    shape: Shape, recording: Recording, group: int, attempts: Iterator[Attempt], evidence: Evidence
) -> None:
    requested = _group(recording, group)
    made: list[Attempt] = []
    try:
        for attempt in attempts:  # one that raises leaves those before it reported
            made.append(attempt)
            if attempt.read_error:
                break
    finally:
        evidence.write_part(
            f"kills-{shape}",
            f"group {group + 1} of {KILL_GROUPS}",
            {
                "tier": "process",
                "shape": shape,
                "store_commits": _store_commits(recording),
                "stages": [[stage.name, stage.kind] for stage in recording.stages],
                "marks": "The two sides of a mark leave the same world and the same counts: with the page"
                " cache intact nothing here tells them apart.",
                "requested": [[point.stage, point.side] for point in requested],
                "attempts": [_attempt_evidence(recording, attempt) for attempt in made],
            },
        )

    # First, so that a group cut short fails on what cut it short.
    assert [
        (attempt.point, faults, attempt.read_error, attempt.stderr)
        for attempt in made
        if (faults := _faults(recording, attempt.point, attempt))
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


# --- what a log reading can name ---------------------------------------------


def _registry_path(reference: Reference) -> str:
    """The one record under `registry/` that the publication registers."""
    [path] = [path for path, _state in reference.final if path.startswith("registry/")]
    return path


def _one_character_changed(digest: str) -> str:
    return digest[:-1] + ("0" if digest[-1] != "0" else "1")


def test_the_log_reading_names_a_missing_registry_record(new_world):
    """Neither the epoch nor the chain shows that a registered file is gone; the surface
    names it, and nothing else."""
    world = new_world()
    publication = _recorded(world, "first")
    txid = publication.recording.txid
    reference = _reference(world, txid, publication.new)
    assert observe(world) == publication.new
    assert _log_reading(world, txid, reference) == COMMITTED

    path = _registry_path(reference)
    (world.config.world_root / path).unlink()

    assert observe(world) == publication.new
    reading = _log_reading(world, txid, reference)
    assert dataclasses.replace(reading, surface=()) == COMMITTED
    assert [(named, owed != found) for named, owed, found in reading.surface] == [(path, True)]


def test_the_log_reading_refuses_another_registration(new_world):
    world = new_world()
    publication = _recorded(world, "first")
    txid = publication.recording.txid
    reference = _reference(world, txid, publication.new)
    assert _log_reading(world, txid, reference) == COMMITTED

    other = dataclasses.replace(reference, digest=_one_character_changed(reference.digest))
    assert _log_reading(world, txid, other) == dataclasses.replace(COMMITTED, registration="other")
    assert _log_reading(world, txid, None).registration == "other"


# --- a publication that rolls back -------------------------------------------


@pytest.fixture()
def rolled_back(new_world) -> Callable[[Shape], tuple[PublishingWorld, Publication]]:
    """Records a publication of a new world whose last effect is made to fail."""

    def build(shape: Shape) -> tuple[PublishingWorld, Publication]:
        last = _last_effect(new_world(), shape)
        world = new_world()
        return world, _recorded(world, shape, fail_effect=last)

    return build


@pytest.mark.parametrize("shape", ["first", "later"])
def test_a_rolled_back_publication_is_recorded(rolled_back, shape):
    _world, publication = rolled_back(shape)
    assert _rollback_faults(publication) == ()


@pytest.mark.parametrize("shape", ["first", "later"])
def test_a_committing_recording_is_not_a_rolled_back_one(new_world, shape):
    faults = _rollback_faults(_recorded(new_world(), shape))
    assert {fault.partition(":")[0] for fault in faults} == {"error", "result", "decision", "stages", "undo", "after"}


def test_a_rollback_that_raised_another_error_is_refused(rolled_back):
    """The stream, the stages and the recovered log are the same whatever the act raised."""
    _world, publication = rolled_back("first")
    assert _rollback_faults(publication) == ()
    other = dataclasses.replace(publication.recording, error=RuntimeError("not the executor's"))
    assert _rollback_faults(dataclasses.replace(publication, recording=other)) == (
        'error: RuntimeError("not the executor\'s"), not an ExecutionError',
    )


def test_the_log_reading_names_a_file_at_a_rolled_back_registry_path(rolled_back):
    """The other side of the missing record: nothing was to be left where the act rolled
    back, and the surface names the one path that holds something."""
    world, publication = rolled_back("first")
    txid, reference = publication.recording.txid, publication.reference
    assert observe(world) == publication.prior
    assert _log_reading(world, txid, reference) == ROLLED_BACK

    path = _registry_path(reference)
    (world.config.world_root / path).write_bytes(b"not the record\n")

    assert observe(world) == publication.prior
    reading = _log_reading(world, txid, reference)
    assert dataclasses.replace(reading, surface=()) == ROLLED_BACK
    assert [(named, owed != found) for named, owed, found in reading.surface] == [(path, True)]


# --- every cut ---------------------------------------------------------------


def test_a_vacuous_oracle_fails(new_world, evidence):
    """An oracle that is always owed the new epoch disagrees with every world read before
    the decision, and with none after it."""
    world = new_world()
    publication = _recorded(world, "first")
    owed = _owed(publication)

    swept = _swept(
        world, publication, lambda p: dataclasses.replace(owed(p), epoch=publication.new), evidence, BOUNDARY
    )

    undecided = {position.identity for position in swept.judged if not position.decided}
    disagreeing = [entry.position.identity for entry in swept.report.consumer_disagreements]
    assert undecided and set(disagreeing) == undecided and len(disagreeing) == len(undecided)
    assert {(entry.expected, entry.observed) for entry in swept.report.consumer_disagreements} == {
        (Reading(publication.new, log), Reading(NONE, log)) for log in (NO_RECORD, ROLLED_BACK)
    }
    assert swept.report.verdict == "violation"


def test_a_vacuous_log_oracle_fails(new_world, evidence):
    """An oracle owed a committed transaction wherever there is a record disagrees with
    every rolled-back one, though the epoch it owes there is the right one."""
    world = new_world()
    publication = _recorded(world, "first")
    owed, before = _owed(publication), _before_record(publication.recording)

    swept = _swept(
        world,
        publication,
        lambda p: owed(p) if p.stage in before else dataclasses.replace(owed(p), log=COMMITTED),
        evidence,
        BOUNDARY,
    )

    undecided = {p.identity for p in swept.judged if not p.decided and p.stage not in before}
    disagreeing = [entry.position.identity for entry in swept.report.consumer_disagreements]
    assert undecided and set(disagreeing) == undecided and len(disagreeing) == len(undecided)
    assert {(entry.expected, entry.observed) for entry in swept.report.consumer_disagreements} == {
        (Reading(NONE, COMMITTED), Reading(NONE, ROLLED_BACK))
    }
    assert swept.report.verdict == "violation"


@pytest.mark.parametrize("policy", [BOUNDARY, PAIRED], ids=["independent", "ext4-jbd2"])
def test_first_publication_under_every_cut(new_world, evidence, policy):
    _check_the_sweep(new_world(), "first", FIRST_PIN, evidence, policy)


@pytest.mark.parametrize("policy", [BOUNDARY, PAIRED], ids=["independent", "ext4-jbd2"])
def test_later_publication_under_every_cut(new_world, evidence, policy):
    _check_the_sweep(new_world(), "later", LATER_PIN if policy == BOUNDARY else (), evidence, policy)


# The later shape is not swept under the independent model: the halves of the exchange that
# undoes its pointer write halt with a cause no pin can name yet.
@pytest.mark.parametrize(
    ("shape", "policy", "pin"),
    [("first", PAIRED, ()), ("later", PAIRED, ()), ("first", BOUNDARY, FIRST_ROLLBACK_PIN)],
    ids=["first-ext4-jbd2", "later-ext4-jbd2", "first-independent"],
)
def test_rolled_back_publication_under_every_cut(rolled_back, evidence, shape, policy, pin):
    world, publication = rolled_back(shape)
    _check_the_rolled_back_sweep(world, publication, shape, pin, evidence, policy)


# --- every kill point --------------------------------------------------------


@pytest.mark.parametrize("shape", ["first", "later"])
def test_every_kill_point_is_dealt_once(new_world, shape):
    recording = _recorded(new_world(), shape).recording
    marks = [stage.name for stage in recording.stages if stage.kind == "mark" and stage.name != "lease-acquired"]
    assert marks == ["registration-durable", "settlement-durable", "lease-released"]

    points = _points(recording)
    stages = [*_store_commits(recording), *marks]
    assert Counter(points) == Counter(KillPoint(stage, side) for stage in stages for side in ("before", "after"))
    assert len(points) == 2 * len(_store_commits(recording)) + 6
    assert Counter(point for group in range(KILL_GROUPS) for point in _group(recording, group)) == Counter(points)


def test_a_kill_point_is_owed_the_commits_and_the_decision_before_it(new_world):
    recording = _recorded(new_world(), "first").recording
    commits = _store_commits(recording)
    decision = commits.index("committed")

    def owed(stage: str) -> list[tuple[int, int, bool]]:
        sides = [_owed_kill(recording, KillPoint(stage, side)) for side in ("before", "after")]
        return [(kill.entered, kill.committed, kill.decided) for kill in sides]

    assert owed("prepared") == [(1, 0, False), (1, 1, False)]
    assert owed("registration-durable") == [(1, 1, False)] * 2
    assert owed("registration-binding") == [(2, 1, False), (2, 2, False)]
    assert owed("committed") == [(decision + 1, decision, False), (decision + 1, decision + 1, True)]
    assert owed("settlement-durable") == [(decision + 1, decision + 1, True)] * 2
    assert owed("lease-released") == [(len(commits), len(commits), True)] * 2


@pytest.mark.parametrize("group", range(KILL_GROUPS))
def test_first_publication_survives_a_kill_at_every_kill_point(new_world, tmp_path, evidence, group):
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
def test_later_publication_survives_a_kill_at_every_kill_point(new_world, tmp_path, evidence, group):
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
    """The report keeps what the child did, and the chain it left, where the read after it
    raised, and the group ends there."""
    recording = _recorded(new_world(), "first").recording
    world = new_world()
    point = _point(recording, "registration-binding", "before")
    group = next(number for number in range(KILL_GROUPS) if point in _group(recording, number))

    def halting(_world: PublishingWorld) -> str:
        raise RuntimeError("recovery halted")

    monkeypatch.setattr(sys.modules[__name__], "observe", halting)

    with pytest.raises(AssertionError):
        _check_the_kills(
            "first",
            recording,
            group,
            (_attempt(world, point, NONE, tmp_path) for _again in range(2)),
            Evidence(tmp_path, {}),
        )

    [(_part, report)] = json.loads((tmp_path / "kills-first.json").read_text(encoding="utf-8")).items()
    [attempt] = report["attempts"]
    assert attempt["point"] == [point.stage, point.side]
    assert (attempt["status"], attempt["entered"], attempt["committed"]) == (-signal.SIGKILL, 2, 1)
    [[digest, txid]] = attempt["detached"]["registrations"]
    assert attempt["detached"]["pending"] == [[txid, digest]] and attempt["detached"]["settlements"] == []
    assert attempt["value"] == UNREADABLE
    assert "recovery halted" in attempt["read_error"]
    assert (attempt["after"], attempt["reference"], attempt["log"]) == (None, None, None)
    assert [fault.partition(":")[0] for fault in attempt["faults"]] == ["value", "records", "log"]


@pytest.mark.parametrize("shape", ["first", "later"])
def test_a_kill_on_the_other_side_of_the_pointer_write_is_caught(new_world, tmp_path, shape):
    """A child killed before it writes `epochs/current`, taken for one killed after.

    The two complete the same transactions and leave a world that reads the same, so
    everything but the transactions entered is what the wrong point expects.
    """
    world = new_world()
    publication = _recorded(world, shape)
    recording = publication.recording
    pointer = _pointer_effect(recording)
    armed = KillPoint(f"{pointer.effect_id}-started", "after")
    checked = KillPoint(f"{pointer.effect_id}-done", "before")
    if shape == "first":
        world, prior = new_world(), NONE
    else:
        _extra_record(world.corpus_root, "misplaced")
        prior = publication.new

    attempt = _attempt(world, armed, prior, tmp_path)

    assert attempt.read_error == ""
    assert _faults(recording, armed, attempt) == ()
    assert attempt.status == -signal.SIGKILL
    assert attempt.committed == _store_commits(recording).index(checked.stage)
    assert attempt.value == prior
    assert _faults(recording, checked, attempt) == (f"entered: {attempt.committed}, not {attempt.committed + 1}",)


@pytest.mark.parametrize("stage", ["prepared", "committed"])
def test_a_kill_before_the_log_changes_is_not_one_after(new_world, tmp_path, stage):
    """A child killed before the record exists, or before the decision, taken for one
    killed after: the log tells the two apart."""
    recording = _recorded(new_world(), "first").recording
    armed, checked = _point(recording, stage, "before"), _point(recording, stage, "after")

    attempt = _attempt(new_world(), armed, NONE, tmp_path)

    assert _faults(recording, armed, attempt) == ()
    owed = {"prepared": ["committed", "records", "log"], "committed": ["committed", "value", "log"]}
    assert [fault.partition(":")[0] for fault in _faults(recording, checked, attempt)] == owed[stage]


@pytest.mark.parametrize(
    ("armed", "checked"),
    [
        (("registration-durable", "before"), ("prepared", "after")),
        (("committed", "after"), ("settlement-durable", "before")),
    ],
    ids=["registration", "settlement"],
)
def test_a_kill_with_another_chain_before_recovery_is_caught(new_world, tmp_path, armed, checked):
    """Two neighbouring points with the same transactions behind them and the same world
    after recovery: only the chain as the kill left it tells them apart."""
    recording = _recorded(new_world(), "first").recording

    attempt = _attempt(new_world(), _point(recording, *armed), NONE, tmp_path)

    assert _faults(recording, attempt.point, attempt) == ()
    [fault] = _faults(recording, _point(recording, *checked), attempt)
    assert fault.startswith("window: ")


def test_a_changed_digest_before_recovery_is_caught(new_world, tmp_path):
    """The entries recovery leaves are the ones the detached view showed, by digest: a
    recovery that wrote another of the same transaction would differ in nothing else."""
    recording = _recorded(new_world(), "first").recording

    pending = _attempt(new_world(), _point(recording, "registration-binding", "before"), NONE, tmp_path)
    assert _faults(recording, pending.point, pending) == ()
    assert pending.detached is not None
    [(digest, txid)] = pending.detached.registrations
    other = _one_character_changed(digest)
    changed = dataclasses.replace(pending.detached, registrations=((other, txid),), pending=((txid, other),))
    [fault] = _faults(recording, pending.point, dataclasses.replace(pending, detached=changed))
    assert fault.startswith("continuity: ")

    settled = _attempt(new_world(), _point(recording, "settlement-binding", "before"), NONE, tmp_path)
    assert _faults(recording, settled.point, settled) == ()
    assert settled.detached is not None
    [(digest, registration)] = settled.detached.settlements
    changed = dataclasses.replace(settled.detached, settlements=((_one_character_changed(digest), registration),))
    [fault] = _faults(recording, settled.point, dataclasses.replace(settled, detached=changed))
    assert fault.startswith("continuity: ")


def test_provenance_child_refuses_a_different_checkout(tmp_path):
    child = subprocess.run(
        [sys.executable, "-m", "acceptance.publication_child", json.dumps({"atoms_source": "wrong"})],
        cwd=TESTS,
        env={"PATH": os.environ["PATH"], "HOME": str(tmp_path)},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=CHILD_SECONDS,
        check=False,
    )
    assert child.returncode != 0 and "different Atoms source" in child.stderr


@pytest.mark.parametrize(
    ("dirty", "clean"),
    [
        ("README.md", False),
        ("?? workspace/", True),
        ("?? python/src/extra.py", False),
    ],
)
def test_provenance_cleanliness_checks_tracked_and_python_sources(monkeypatch, work_directory, tmp_path, dirty, clean):
    def run(command, **kwargs):
        assert kwargs["env"]["GIT_CONFIG_GLOBAL"] == os.devnull
        if "status" in command:
            changed = dirty
            if "--untracked-files=no" in command and dirty.startswith("??"):
                changed = ""
        elif "ls-files" in command:
            assert command[-1] == "python/"
            changed = dirty if dirty.startswith("?? python/") else ""
        else:
            changed = "/" if command[-1] == "--show-toplevel" else "revision"
        return subprocess.CompletedProcess(command, 0, stdout=changed)

    monkeypatch.setattr(subprocess, "run", run)
    provenance = _provenance(work_directory, tmp_path)
    for key in ("atoms", "beliefs"):
        checkout = provenance[key]
        assert isinstance(checkout, dict) and checkout["clean"] is clean


@pytest.mark.parametrize("fault", ["absent", "other", "metadata", "unreviewed"])
def test_provenance_required_without_output(work_directory, tmp_path, monkeypatch, fault):
    monkeypatch.delenv("BELIEFS_SWEEP_REPORT_DIR", raising=False)
    dirs = CutRoot(work_directory, work_directory / "other")
    current = _certified(work_directory)
    other = next(e for e in CERTIFIED_ALLOWLIST.entries if e != current)
    claimed = {"volume": dataclasses.asdict(current)}
    actual = [current, current]
    refusal = AssertionError
    if fault == "absent":
        claimed = {}
    elif fault == "other":
        actual = [other, other]
    elif fault == "metadata":
        actual[1] = other
    else:
        future = dataclasses.replace(
            current, configuration=dataclasses.replace(current.configuration, kernel_identifier="future")
        )
        actual = [future, future]
        claimed = {"volume": dataclasses.asdict(future)}
        refusal = CapabilityUnavailable
    seen = []

    def match(path):
        seen.append(path)
        return actual[len(seen) - 1]

    monkeypatch.setitem(globals(), "_certified", match)
    with pytest.raises(refusal):
        _check_volume(dirs, Evidence(tmp_path, claimed), PAIRED)
    assert seen == [dirs.project_root, dirs.metadata_root]


def test_policy_rejects_mislabelling_and_unreconciled_counts():
    report = SweepReport(cells=1, rename_model="independent", positions_covered=1)
    with pytest.raises(AssertionError):
        _check_policy(report, PAIRED)
    with pytest.raises(AssertionError):
        _check_policy(dataclasses.replace(report, positions_covered=0), BOUNDARY)


def test_policy_lost_or_half_exchange_fails():
    identity = LATER_PIN[0][0]
    neither = dataclasses.replace(identity, survivors=())
    insertion = dataclasses.replace(neither, predecessors=(identity.pending[1],))
    both = dataclasses.replace(insertion, survivors=identity.pending)
    prior, new = b"old\n", b"new\n"
    for wrong in [{}, {identity: (new, None)}, {both: (new, None)}]:
        with pytest.raises(AssertionError):
            _check_pointer({neither: (prior, None), insertion: (prior, new), **wrong}, "old", "new")
