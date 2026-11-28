"""The certified-tuple gate.

Everything under `tests/acceptance` runs against the **real engine on a real
volume**, and the gate below **errors** when that volume's configuration tuple
is not certified. It never skips, and the distinction is the whole point: a
skip reports green for a guarantee that was not exercised, and an environment
where durability cannot be exercised must not be able to report a discharged durability claim.

**The work directory has to sit on the certified volume**, which the platform
temporary directory generally does not — `/tmp` is a tmpfs on most hosts, and a
tmpfs has no barrier-option table at all. So the default is a directory beside
the main checkout, and `BELIEFS_ACCEPTANCE_ROOT` overrides it for a host that keeps its
certified volume elsewhere.
"""

from __future__ import annotations

import os
import shutil
from collections.abc import Iterator
from itertools import count
from pathlib import Path

import pytest
from acceptance_runner import refuse_old_roots
from authority import FULL
from checkout import MAIN_CHECKOUT
from fixtures_cut3 import TESTING_PROFILE

from beliefs.root import (
    init_corpus_root,
    init_world_root,
    metadata_root_for,
    open_corpus,
    open_world,
)
from beliefs.world import Fresh, WorldConfig

DEFAULT_WORK = MAIN_CHECKOUT / ".work" / "acceptance"

_refusal = refuse_old_roots(os.environ)
if _refusal is not None:
    raise pytest.UsageError(_refusal)

_counter = count()


class UncertifiedVolume(Exception):
    """The acceptance run's own error, raised rather than skipped."""


@pytest.fixture(scope="session")
def work_directory() -> Path:
    """The shared directory the per-test roots live under.

    **It is created and never removed here.** Concurrent acceptance processes
    share it — the acceptance runner starts one `pytest` per module — and a
    session teardown that deleted the directory would delete the roots of every
    other process still running. Each root cleans up after itself; the work
    directory is the acceptance command's to remove.
    """
    configured = os.environ.get("BELIEFS_ACCEPTANCE_ROOT")
    work = Path(configured) if configured else DEFAULT_WORK
    work.mkdir(parents=True, exist_ok=True)
    return work


@pytest.fixture()
def durable_root(work_directory) -> Iterator[Path]:
    """A registered corpus root on the certified volume, or a loud failure.

    The registration is the acceptance run's own smoke test: `init_corpus_root`
    reaches the engine's volume binding, so an uncertified tuple fails here,
    once, with the engine's own words rather than as a puzzling refusal inside
    some later assertion.
    """
    root = work_directory / f"corpus-{os.getpid()}-{next(_counter)}"
    try:
        init_corpus_root(root, authority=FULL)
    except Exception as refused:
        raise UncertifiedVolume(
            f"the durable acceptance tests need a certified volume under {work_directory}; "
            f"the engine refused: {refused}. Set BELIEFS_ACCEPTANCE_ROOT to a certified volume. "
            "This is an error and not a skip: an environment that cannot exercise durability "
            "must not be able to report a discharged durability claim."
        ) from refused
    yield root
    shutil.rmtree(root, ignore_errors=True)
    shutil.rmtree(metadata_root_for(root), ignore_errors=True)


@pytest.fixture()
def durable_writer(durable_root):
    """The composition root's own product, bound to a registered root.

    `TESTING_PROFILE`, not BASE: every acceptance test that mints an assessment
    (directly, or through the portable `test_deletion_rows.py` builders this
    module shares) carries a typed estimand against `testing/affects`, which
    BASE does not declare, and the audit's recomputation
    (`stored.assessment_value`, `check_assessment`) decodes it under the
    writer's own profile."""
    return open_corpus(durable_root, authority=FULL, profile=TESTING_PROFILE)


@pytest.fixture()
def durable_coordination_roots(work_directory, base_contract):
    from coordination_fixtures import coordination_profile, pins_for

    profile = coordination_profile(base_contract)
    roots = tuple(work_directory / f"coordination-{os.getpid()}-{next(_counter)}-{side}" for side in ("left", "right"))
    try:
        for root in roots:
            init_corpus_root(root, authority=FULL)
            open_corpus(root, authority=FULL, profile=profile).adopt_manifest(profile=pins_for(profile))
        yield roots, profile
    finally:
        for root in roots:
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(metadata_root_for(root), ignore_errors=True)


@pytest.fixture()
def durable_mixed_coordination_roots(work_directory, base_contract):
    """One durable root pinning coordination v3 and one pinning v4, each with its own profile."""
    from coordination_fixtures import coordination_profile, pins_for

    profiles = {version: coordination_profile(base_contract, version=version) for version in (3, 4)}
    roots = {
        version: work_directory / f"coordination-{os.getpid()}-{next(_counter)}-v{version}" for version in profiles
    }
    try:
        for version, root in roots.items():
            init_corpus_root(root, authority=FULL)
            open_corpus(root, authority=FULL, profile=profiles[version]).adopt_manifest(
                profile=pins_for(profiles[version])
            )
        yield roots, profiles
    finally:
        for root in roots.values():
            shutil.rmtree(root, ignore_errors=True)
            shutil.rmtree(metadata_root_for(root), ignore_errors=True)


@pytest.fixture()
def durable_v4_coordination_world(work_directory, durable_mixed_coordination_roots):
    """A world admitting one durable corpus pinning coordination v4."""
    roots, profiles = durable_mixed_coordination_roots
    yield from _coordination_world(work_directory, roots[4], profiles[4])


@pytest.fixture()
def durable_coordination_world(work_directory, durable_coordination_roots):
    (corpus_root, _), profile = durable_coordination_roots
    yield from _coordination_world(work_directory, corpus_root, profile)


def _coordination_world(work_directory, corpus_root, profile):
    world_root = work_directory / f"coordination-world-{os.getpid()}-{next(_counter)}"
    config = WorldConfig(world_root, "e" * 32, (corpus_root,))
    try:
        init_world_root(config, authority=FULL)
        world = open_world(config, authority=FULL)
        world.admit(corpus_root, provenance=Fresh())
        yield world, corpus_root, profile
    finally:
        shutil.rmtree(world_root, ignore_errors=True)
        shutil.rmtree(metadata_root_for(world_root), ignore_errors=True)


@pytest.fixture(scope="session")
def minted_corpus(work_directory) -> Iterator[Path]:
    """The fixture records, minted **once** through the add path into one
    registered root and never written to again.

    Shared by the read-only tests, which is what they are: every one of them
    reopens the store from disk. A test that writes — the raw-write act, a
    second mint — takes its own root instead, so no test can observe another's
    construction.
    """
    from durable_fixture import mint_cut4_corpus

    root = work_directory / f"minted-{os.getpid()}"
    try:
        init_corpus_root(root, authority=FULL)
    except Exception as refused:
        raise UncertifiedVolume(
            f"the durable acceptance tests need a certified volume under {work_directory}; the engine refused: {refused}"
        ) from refused
    mint_cut4_corpus(open_corpus(root, authority=FULL, profile=TESTING_PROFILE))
    yield root
    shutil.rmtree(root, ignore_errors=True)
    shutil.rmtree(metadata_root_for(root), ignore_errors=True)


class ConfinementUnavailableHost(Exception):
    """The confined tests' own error, raised rather than skipped."""


@pytest.fixture()
def confined_host() -> None:
    """The confinement gate: bubblewrap with --info-fd, unprivileged user
    namespaces, and the loader's --list. It errors and never skips — an
    environment that cannot exercise confinement must not be able to report
    a discharged confinement claim. No durable root is involved."""
    from beliefs.confinement import host_prerequisites

    reason = host_prerequisites()
    if reason is not None:
        raise ConfinementUnavailableHost(
            f"the confined acceptance tests need bubblewrap and user namespaces on this host; {reason}. "
            "This is an error and not a skip."
        )
