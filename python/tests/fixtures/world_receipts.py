"""Shared receipt, epoch-publication, and repackaging builders for Python tests."""

from __future__ import annotations

from pathlib import Path

import yaml
from authority import FULL
from dataset_fixtures import pinned
from nodes.core.node import Node
from nodes.core.write_plan import DefaultExecutor

from beliefs import stored
from beliefs.world import derive, epoch, read, registry, rules
from fixtures.world_build import (
    ALPHA,
    ChainHeads,
    corpus_at,
    install_bindings,
    sample_nodes,
    slug_for,
)

__all__ = [
    "PRODUCER_ARM",
    "PRODUCER_FOLD",
    "TEST_RECEIPT_KINDS",
    "corpora",
    "document",
    "extra_node",
    "hold_shipped",
    "outcomes",
    "producer_successor",
    "publish",
    "published_world",
    "repackage",
    "sample_corpora",
    "world_over",
]


def corpora(tmp_path: Path, placement: dict[str, tuple[Node, ...]], *, prefix: str = "corpus") -> dict[str, Path]:
    """One corpus root per entry, carrying exactly the nodes named for it."""
    return {
        corpus_id: corpus_at(tmp_path / f"{prefix}-{corpus_id[:6]}", corpus_id, nodes)
        for corpus_id, nodes in placement.items()
    }


def sample_corpora(tmp_path: Path, coverage: tuple[str, ...], *, prefix: str = "corpus") -> dict[str, Path]:
    return corpora(
        tmp_path,
        {corpus_id: sample_nodes(slug_for(corpus_id, coverage)) for corpus_id in coverage},
        prefix=prefix,
    )


def world_over(
    tmp_path: Path,
    roots: dict[str, Path],
    *,
    name: str = "world",
    world_id: str = "f" * 32,
    chain_head: ChainHeads | None = None,
    also_configured: tuple[Path, ...] = (),
) -> registry.World:
    """A world configured over `roots`, with every one of them admitted.

    `also_configured` adds roots the world can see but has not admitted — the
    seam the duplicate-carrier arms need, because a second root claiming an
    admitted `corpus_id` is a configuration fault rather than a second
    admission.
    """
    world = registry.World(
        registry.WorldConfig(tmp_path / name, world_id, (*roots.values(), *also_configured)),
        DefaultExecutor,
        chain_head=chain_head or ChainHeads(),
        corpus_executor_factory=DefaultExecutor,
        authority=FULL,
    )
    for corpus_root in roots.values():
        world.admit(corpus_root, provenance=registry.Fresh())
    return world


def hold_shipped(world: registry.World, *, retraction: str = "v2") -> epoch.DerivationBindings:
    """Install every shipped rule and name one per kind as one build input;
    `retraction` picks the retraction-enumeration version."""
    held = install_bindings(world, retraction=retraction)
    return epoch.DerivationBindings(
        producer=held["producer"],
        retraction=held["retraction-enumeration"],
        certification=held["certification-enumeration"],
        coreference=held["coreference-reduction"],
    )


def publish(world: registry.World, coverage: tuple[str, ...], bindings: epoch.DerivationBindings) -> epoch.Epoch:
    return epoch.build_epoch(world, coverage=frozenset(coverage), bindings=bindings)


def published_world(
    tmp_path: Path, coverage: tuple[str, ...] = (ALPHA,)
) -> tuple[registry.World, epoch.DerivationBindings, dict[str, Path], epoch.Epoch]:
    """The ordinary starting point: one world, one published epoch over
    `coverage`, every rule held and every corpus standing where it stood."""
    roots = sample_corpora(tmp_path, coverage)
    world = world_over(tmp_path, roots)
    bindings = hold_shipped(world)
    return world, bindings, roots, publish(world, coverage, bindings)


def document(published: epoch.Epoch, member: str) -> dict:
    """One member of a published epoch, parsed back to a plain document.

    Plain rather than the `Epoch`'s own deep-frozen view, because these are
    what the repackaging helper edits and re-dumps.
    """
    return yaml.safe_load(published.members[member].decode("utf-8"))


def repackage(world: registry.World, published: epoch.Epoch, changes: dict[str, object]) -> epoch.Epoch:
    """A second retained epoch, identical to `published` but for `changes`.

    The packaging identity is **recomputed** from the edited members with
    the packaging formula, so the carrier this returns is well-formed by
    construction and every arm below turns on the receipt contract rather than
    on a carrier failure. No digest is written down anywhere: that
    is forbidden, and a repackaging that hard-coded one would stop being a
    repackaging the first time a rule identity moved.
    """
    members = dict(published.members)
    for member, edited in changes.items():
        members[member] = yaml.safe_dump(edited, sort_keys=True, allow_unicode=True).encode("utf-8")
    packaging_identity = epoch.packaging_identity_of(members)
    directory = world.config.world_root / "epochs" / packaging_identity
    directory.mkdir(parents=True, exist_ok=True)
    for member, content in members.items():
        (directory / member).write_bytes(content)
    return read.open_epoch(world, packaging_identity)


TEST_RECEIPT_KINDS: tuple[derive.ReceiptKind, ...] = (
    "producer",
    "retraction-enumeration",
    "certification-enumeration",
    "coreference-reduction",
)
"""The four kinds, named as literals so the arms below type-check.

Not `epoch.RECEIPT_KINDS`, which is the differently-shaped member-to-kind
mapping this module also reads.

`epoch.DERIVATION_KINDS` stays the authority on which four there are and in
what order; `outcomes` asserts the two agree rather than trusting this copy.
"""


def outcomes(world: registry.World, published: epoch.Epoch) -> dict[str, str]:
    """Every receipt kind's outcome, in member order."""
    assert TEST_RECEIPT_KINDS == epoch.DERIVATION_KINDS
    return {kind: read.validate_receipt(world, published, kind).outcome for kind in TEST_RECEIPT_KINDS}


PRODUCER_FOLD = '            producers.setdefault(dataset, set()).add(record["address"])\n'
PRODUCER_ARM = (
    '        if record["kind"] == "verification":\n'
    '            producers.setdefault(record["address"], set()).add(record["address"])\n'
)


def producer_successor(*, behavioural: bool) -> rules.RuleBundle:
    """A sibling implementation of the shipped producer rule.

    Same symbol and same fixture members, so it recomputes the *same* rule
    identity and installs as a second implementation of one rule rather than
    as a different rule. `behavioural` decides whether it computes anything
    differently: the extra arm folds in `verification` records, a kind no
    producer fixture carries, so the successor satisfies every normative
    fixture and still disagrees with its sibling on the sample corpus.
    """
    bundle = next(
        candidate for candidate in rules.shipped_rule_bundles() if candidate.symbol == "derive_producer_snapshot"
    )
    source = bundle.implementation.decode("utf-8")
    if behavioural:
        assert source.count(PRODUCER_FOLD) == 1
        source = source.replace(PRODUCER_FOLD, PRODUCER_FOLD + PRODUCER_ARM)
    else:
        source = source + "\n# A successor that changes nothing this rule computes.\n"
    return rules.RuleBundle(bundle.symbol, bundle.fixtures, source.encode("utf-8"))


def extra_node(corpus_root: Path, slug: str) -> None:
    """Move a corpus's state by adding one record to it."""
    from nodes.core.corpus import Corpus

    Corpus(corpus_root).add(stored.dataset_node(title=f"dataset {slug}", resources=pinned(slug)))
