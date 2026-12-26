"""Shared world-construction and capture-harness builders for Python tests."""

from __future__ import annotations

import threading
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path

from authority import FULL
from dataset_fixtures import pinned
from fixtures_cut6 import PINS
from nodes.core.corpus import Corpus
from nodes.core.node import Node
from nodes.core.write_plan import DefaultExecutor

from beliefs import stored
from beliefs.world import epoch, registry, rules

__all__ = [
    "ALPHA",
    "BETA",
    "GAMMA",
    "JOIN_TIMEOUT",
    "RETRACTION_VERSIONS",
    "SYMBOL_KINDS",
    "ChainHeads",
    "build",
    "corpus_at",
    "genesis_of",
    "install_bindings",
    "make_world",
    "node_target",
    "sample_nodes",
    "slug_for",
    "stand_in_digest",
    "tip_of",
]

JOIN_TIMEOUT = 20.0
"""Every bounded join and event wait in this module. Long enough that a loaded
machine does not fail a passing arm, short enough that a genuine deadlock is a
failure rather than a hung suite."""

ALPHA = "a" * 32
BETA = "b" * 32
GAMMA = "c" * 32

SYMBOL_KINDS = {
    "derive_producer_snapshot": "producer",
    "enumerate_retractions": "retraction-enumeration",
    "enumerate_retractions_v2": "retraction-enumeration",
    "enumerate_certifications": "certification-enumeration",
    "reduce_coreference": "coreference-reduction",
}
RETRACTION_VERSIONS = {"v1": None, "v2": "science.rule-input.v2"}
"""The two shipped retraction-enumeration rules by the input version each declares."""
"""Which receipt kind each shipped rule's symbol derives. The build input is
keyed by receipt kind (the four kinds); the rules store is keyed by identity and
knows nothing of kinds, so the join is the caller's and is written out here
rather than guessed inside a helper."""


# --- the harness -------------------------------------------------------------


def stand_in_digest(label: str, target: Path) -> str:
    """A stand-in chain digest with the *form* a chain digest has.

    A chain digest is the 64-character lowercase SHA-256 of an entry envelope,
    and publication now mints registry log-head records from these values —
    where that form is validated. A stub answering `genesis:alpha` would be a
    double that no longer stands in for the thing it doubles, so the digest is
    derived from the root's name and then hashed into the real shape.
    """
    return sha256(f"{label}:{Path(target).name}".encode()).hexdigest()


def genesis_of(target: Path) -> str:
    return stand_in_digest("genesis", target)


def tip_of(target: Path) -> str:
    return stand_in_digest("tip", target)


class ChainHeads:
    """The injected `(genesis_digest, tip)` callback, recording every call.

    It is deliberately *not* a stub that ignores its argument: preflight calls
    it on the world root and capture calls it once per carrier, and several
    arms turn on which root it was handed and on what was true at that moment.
    """

    def __init__(self) -> None:
        self.roots: list[Path] = []
        self.observations: list[object] = []
        self.observe: Callable[[Path], object] | None = None
        self.gate: threading.Event | None = None
        self.gate_root: Path | None = None
        self.entered = threading.Event()

    def __call__(self, target: Path) -> tuple[str, str]:
        target = Path(target)
        self.roots.append(target)
        if self.observe is not None:
            self.observations.append(self.observe(target))
        if self.gate is not None and target == self.gate_root:
            self.entered.set()
            assert self.gate.wait(JOIN_TIMEOUT), "the gated capture was never released"
        return (genesis_of(target), tip_of(target))


def make_world(tmp_path: Path, *corpus_roots: Path, chain_head: ChainHeads | None = None) -> registry.World:
    """A world over `corpus_roots`, writing with the plain executor.

    The corpus executor factory is `DefaultExecutor`, the same object every
    `CorpusWriter` in this module is built with, because `_root_state_for`
    keeps one state — and therefore one operation lock — per root and refuses
    a second factory for a root it already holds.
    """
    return registry.World(
        registry.WorldConfig(tmp_path / "world", "f" * 32, corpus_roots),
        DefaultExecutor,
        chain_head=chain_head or ChainHeads(),
        corpus_executor_factory=DefaultExecutor,
        authority=FULL,
    )


def corpus_at(root: Path, corpus_id: str, nodes: tuple[Node, ...] = ()) -> Path:
    """A corpus root carrying a closed manifest and the given stored nodes."""
    root.mkdir(parents=True, exist_ok=True)
    (root / "corpus.yaml").write_bytes(registry.manifest_bytes(registry.CorpusManifest(2, corpus_id, PINS)))
    handle = Corpus(root)
    for node in nodes:
        handle.add(node)
    return root


def node_target(node: Node) -> stored.NodeTarget:
    """A retraction target naming `node` exactly as the write boundary would.

    The content identity is the target's *present* stamp, so a retraction built
    with this is one `corpus.standing_in_local_view` can judge. Arms that want
    a drifted target say so by not using this.
    """
    stamp = stored.stored_semantic_hash(node)
    assert stamp is not None, f"{node.id} carries no stamp to name"
    return stored.NodeTarget(ref=node.id, resolved=node.id, content_identity=stamp)


def sample_nodes(slug: str = "one") -> tuple[Node, ...]:
    """One dataset, one run producing it, one verification, and a retraction of
    the verification, all named after `slug`.

    Enough that all four derivations have something to say: the producer
    snapshot sees the `produces` edge, the retraction enumeration and the
    discovery map see the retraction, and the certification and coreference
    reductions see the empty enumerations that are deferred to them.

    The retraction is a *well-formed* one — an eligible target kind, resolving
    exactly, with a matching content identity — so the ordinary arms exercise
    the ordinary path. A retraction the corpus itself would refuse to judge is
    a separate arm, and it is written as one.
    """
    dataset = stored.dataset_node(title=f"dataset {slug}", resources=pinned(slug))
    run = stored.run_node(slug, title=f"run {slug}", spec=f"analysis-spec:{slug}", produces=[dataset.id])
    verification = stored.verification_node(
        slug,
        title=f"verification {slug}",
        assessment="i" * 64,
        assessment_ref=f"assessment:{slug}",
        scope="clean-environment",
        verdict="passed",
    )
    retraction = stored.retraction_node(
        title=f"retraction {slug}",
        target=node_target(verification),
        reason="authored-error",
        rationale="the verification was wrong",
        grounds=["source:ground"],
        actor="alice",
        event_token=f"event-{slug}",
    )
    return (dataset, run, verification, retraction)


def slug_for(corpus_id: str, coverage: tuple[str, ...]) -> str:
    """One record-name slug per corpus in a multi-corpus fixture.

    Two corpora claiming one canonical address is a duplicate location the
    address map refuses, even when their uids agree, so a fixture
    covering several corpora has to give each its
    own records. A single-corpus fixture keeps the plain `one` the arms that
    name records by hand were written against.
    """
    return "one" if len(coverage) == 1 else corpus_id[0]


def install_bindings(world: registry.World, *, retraction: str = "v2") -> dict[str, rules.RuleBinding]:
    """Hold every shipped rule and return one binding per receipt kind: for the
    retraction kind, the bundle whose input version is `retraction`'s."""
    wanted = RETRACTION_VERSIONS[retraction]
    held: dict[str, rules.RuleBinding] = {}
    for bundle in rules.shipped_rule_bundles():
        kind = SYMBOL_KINDS[bundle.symbol]
        binding = rules.install_rule_binding(world, bundle)
        if kind == "retraction-enumeration" and bundle.input_version != wanted:
            continue
        held[kind] = binding
    return held


def build(world: registry.World, coverage: tuple[str, ...], bindings: dict[str, rules.RuleBinding]):
    return epoch._capture_build_inputs(world, coverage=frozenset(coverage), bindings=bindings)
