"""Registered-surface projection, history validation, committed removals, and replay.

None of this module imports the engine — the states it compares arrive through
the seam, and preimage evidence types live in `beliefs.world._log.seam`.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Literal, TypeAlias

from nodes.core.errors import NodesError
from nodes.core.frontmatter import node_from_markdown
from yaml import YAMLError

from beliefs.corpus import Finding
from beliefs.errors import MalformedRecord, PreimageMismatch
from beliefs.stored import verification_value
from beliefs.world._log.seam import PreimageEvidence, PreimageRead, PreimageUnavailable
from beliefs.world.logmodel import RegisteredEntryView, SettledEntryView, WellFormedView

__all__ = [
    "CONTENT_HASH",
    "CORPUS_MANIFEST",
    "NO_PREIMAGES",
    "RECORD_SUFFIX",
    "WORLD_MANIFEST",
    "WORLD_NAMESPACES",
    "Preimages",
    "Removal",
    "ReplayResult",
    "RootKind",
    "committed_removals",
    "held_states",
    "registered_surface_paths",
    "removed_digest",
    "replay",
    "validate_history",
]

# --- the registered-surface projection ------------------------

RootKind: TypeAlias = Literal["corpus", "world", "store"]

CORPUS_MANIFEST = "corpus.yaml"
WORLD_MANIFEST = "world.yaml"
WORLD_NAMESPACES = ("epochs", "registry", "rules")
"""The world root's three declared grammars: the registry, the epoch store and
the rules store. `epochs/current` is a member of `epochs/` and needs no entry
of its own."""

RECORD_SUFFIX = ".md"


def registered_surface_paths(root: Path, kind: RootKind) -> tuple[str, ...]:
    """The paths `root`'s declared layout claims, sorted, root-relative POSIX.

    One projection, instantiated per root kind: the
    genesis baseline fingerprints it, every transaction states its
    initial/final over it, and replay compares its accumulated state against
    exactly it.

    - **corpus:** every claimed node-layout path — `nodes`' own corpus-file
      claim, a `.md` leaf anywhere beneath the root — plus `corpus.yaml`. An
      undeclared foreign path (`notes.txt`) is outside the surface and outside
      what the log judges.
    - **world:** everything beneath the three declared grammars, plus
      `world.yaml`. A namespace is a namespace: a file beneath `registry/` is
      claimed whether or not it parses as a record, which is what makes a
      raw-created record there visible rather than foreign.

    Excluded either way is bookkeeping, which is every dot-prefixed leaf:
    `.nodes-index` (the substrate's index cache, written outside the
    executor), and the engine's own reserved leaves, which carry a
    dot-prefixed sigil and include the reserved log path. No declared layout
    names a dot-prefixed leaf — a node kind and a slug are identifiers, and
    the reserved names above are `corpus.yaml`, `world.yaml` and the three
    grammar roots — so the rule excludes exactly bookkeeping and nothing
    claimed.

    Enumeration **never follows symlinks**: a symlinked directory is a leaf,
    not a way into another tree, while a symlink *at* a claimed path is itself
    a claimed path, because its state is one the surface can disagree about.
    Only paths that presently exist are listed; a path the timeline knows and
    the disk does not is replay's union comparison to make, not this one's.

    A `root` that is not a directory raises `FileNotFoundError`, both kinds
    alike: an audit whose target root is missing must refuse loudly, and a
    projection that answered `()` would hand replay a wholly absent surface as
    if it had scanned one.
    """
    root = Path(root)
    if not root.is_dir():
        raise FileNotFoundError(f"{root}: a registered surface is projected from a root directory")
    if kind == "corpus":
        # Sorted over whole paths, not per directory: a walk's own order puts
        # `a/b.md` before `a.md`, and the projection's order is its caller's
        # capture order.
        return tuple(sorted(path for path in _files_beneath(root, "") if _claimed_by_the_corpus_layout(path)))
    if kind == "world":
        return _world_surface(root)
    if kind == "store":
        # The whole-namespace projection: a store's payload is opaque, so
        # every non-bookkeeping root-relative entry is claimed. The walker's
        # own dot-prefix rule already excludes exactly bookkeeping — the
        # chain leaf, the root claim, engine metadata — and nothing else,
        # and symlinks stay leaves here as everywhere.
        return tuple(sorted(_files_beneath(root, "")))
    raise ValueError(f"{kind!r} is not a projected root kind: the projection is instantiated per root kind")


def _claimed_by_the_corpus_layout(path: str) -> bool:
    return path == CORPUS_MANIFEST or path.endswith(RECORD_SUFFIX)


def _world_surface(root: Path) -> tuple[str, ...]:
    """The three grammars walked by name, so a foreign sibling tree in the
    world root is never walked at all."""
    found: list[str] = []
    if _present(root / WORLD_MANIFEST):
        found.append(WORLD_MANIFEST)
    for namespace in WORLD_NAMESPACES:
        directory = root / namespace
        if not _present(directory):
            continue
        if directory.is_dir() and not directory.is_symlink():
            found.extend(_files_beneath(directory, f"{namespace}/"))
        else:
            # Something that is not a directory occupies a declared grammar's
            # name. It is a claimed path in the state the disk holds it, and
            # replay's business rather than a reason to look away.
            found.append(namespace)
    return tuple(sorted(found))


def _files_beneath(directory: Path, prefix: str) -> tuple[str, ...]:
    """Every non-directory entry beneath `directory`, prefixed, sorted, with
    symlinks treated as leaves and never followed."""
    found: list[str] = []
    with os.scandir(directory) as scan:
        children = sorted(scan, key=lambda child: child.name)
    for child in children:
        if child.name.startswith("."):
            continue
        path = f"{prefix}{child.name}"
        if child.is_dir(follow_symlinks=False):
            found.extend(_files_beneath(Path(child.path), f"{path}/"))
        else:
            found.append(path)
    return tuple(found)


def _present(path: Path) -> bool:
    """Whether anything at all occupies `path` — a broken symlink included,
    since the surface states symlinks by their target."""
    return path.is_symlink() or path.exists()


# --- the supplied historical bytes ----------------------------

CONTENT_HASH = re.compile(r"^sha256:[0-9a-f]{64}$")
"""`atoms`' exact content-hash form. Spelled as a pattern rather than
reconstructed from the engine's constant: this side of the seam holds no
engine capability, and a key whose form Science guessed wrong refuses loudly
under `validate_history` rather than resolving something it should not."""


def validate_history(history: Mapping[str, bytes]) -> None:
    """Refuse a corrupt `history` input; return `None` when every pair holds.

    Three refusals, all `ValueError`: a key outside the content-hash form, a
    value that is not `bytes`, and bytes that do not hash to the key they are
    filed under. Corrupt evidence is never silently ignored, and it is never
    *partially* ignored either — the act refuses rather than classifying from
    the pairs that happened to hold.

    The evaluator calls this at entry, before any outcome is
    produced, so a corrupt history refuses even when evaluation would stop
    before replay; `replay` calls it again, so a digest it names is always one
    it checked.
    """
    for key, payload in history.items():
        if not CONTENT_HASH.fullmatch(key):
            raise ValueError(f"{key!r} is not a content hash: the form is 'sha256:<64 lowercase hex>'")
        if type(payload) is not bytes:
            raise ValueError(f"{key}: a held copy is bytes, not {type(payload).__name__}")
        actual = hashlib.sha256(payload).hexdigest()
        if key != f"sha256:{actual}":
            raise ValueError(f"{key}: the held bytes hash to sha256:{actual}")


# --- committed removals and their evidence -----------


@dataclass(frozen=True, slots=True)
class Removal:
    """One committed removal the chain declares.

    `state` is the transition's **declared** pre-state — the timeline's own
    claim about what it removed — never the accumulated surface, which past a
    divergence is no longer evidence of it. It stays opaque here: the only
    thing done with it is to hand it to the seam's codec.
    """

    txid: str
    path: str
    state: object


def _committed_registrations(view: WellFormedView) -> tuple[RegisteredEntryView, ...]:
    committed = {entry.registration for entry in view.entries if type(entry) is SettledEntryView and entry.committed}
    return tuple(entry for entry in view.entries if type(entry) is RegisteredEntryView and entry.digest in committed)


def committed_removals(view: WellFormedView, absent_state: object) -> tuple[Removal, ...]:
    """Every committed transition's removals, in chain order.

    A removal is a `final` pair stating `absent_state` for a path whose
    declared `initial` state is not absent. A rolled-back registration, and
    one nothing has settled, is no transition at all. The audit reads
    preimages for exactly this set and the policy pass classifies exactly this
    set, so the two name one inventory.
    """
    removals: list[Removal] = []
    for entry in _committed_registrations(view):
        declared = dict(entry.initial)
        for path, state in entry.final:
            if state == absent_state and declared.get(path, absent_state) != absent_state:
                removals.append(Removal(txid=entry.txid, path=path, state=declared[path]))
    return tuple(removals)


def _file_facts(state: object, state_facts: Callable[[object], tuple[tuple[str, str], ...]]) -> tuple[str, int] | None:
    """`(digest, byte_len)` of a file state as the seam's codec renders it, or
    `None` for any other kind. The one place the policy pass touches a state's
    facts, and it touches them through the engine-owned codec."""
    facts = dict(state_facts(state))
    if facts.get("kind") != "file":
        return None
    return f"sha256:{facts['content_hash']}", int(facts["byte_len"])


def removed_digest(state: object, state_facts: Callable[[object], tuple[tuple[str, str], ...]]) -> str | None:
    """The content digest a removed file state declares, in `history`'s key
    form, or `None` for a pre-state that is not a file."""
    facts = _file_facts(state, state_facts)
    return None if facts is None else facts[0]


Preimages: TypeAlias = Mapping[tuple[str, str], PreimageEvidence]
NO_PREIMAGES: Preimages = MappingProxyType({})
"""The evidence a caller that consulted no preimage supplies: arrival, restore,
and every evaluator caller but the audit."""


# --- replay and the policy pass --


@dataclass(frozen=True, slots=True)
class ReplayResult:
    """What replaying one chain over one disk surface established.

    `disagreements` names each one in the order replay found it: an
    initial-fingerprint disagreement as `initial:<path>@<txid>`, a head
    disagreement as `head:<path>`. `refuted` is exactly "there is at least
    one" — the evaluator turns that into the outcome, and never the reverse.
    `findings` is the policy pass's, which is a report field in every case:
    occurrence is not authorization, and a removal is neither a disagreement
    nor a refutation.
    """

    refuted: bool
    disagreements: tuple[str, ...]
    findings: tuple[Finding, ...]


def _fold_surface(
    view: WellFormedView,
    check_initial: Callable[[RegisteredEntryView, Mapping[str, object]], None] | None = None,
) -> dict[str, object]:
    modeled: dict[str, object] = dict(view.genesis.baseline)
    for entry in _committed_registrations(view):
        if check_initial is not None:
            check_initial(entry, modeled)
        modeled.update(entry.final)
    return modeled


def held_states(view: WellFormedView) -> dict[str, object]:
    """Fold the genesis and committed finals into the chain's claims at its head."""
    return _fold_surface(view)


def replay(
    view: WellFormedView,
    disk: tuple[tuple[str, object], ...],
    absent_state: object,
    history: Mapping[str, bytes] | None,
    *,
    state_facts: Callable[[object], tuple[tuple[str, str], ...]],
    preimages: Preimages = NO_PREIMAGES,
) -> ReplayResult:
    """Replay `view` from its genesis baseline and compare the result to `disk`.

    In chain order over **committed** registrations only: each entry's initial
    fingerprints are verified against the accumulated surface and its finals
    applied; a rolled-back registration, and one nothing has settled, is no
    transition at all.

    The comparison at the head runs over the **union** of the paths replay
    knows and the paths the disk projection discovered, an unknown state on
    either side reading as `absent_state` — so a path the timeline never
    produced disagrees, which is how a raw-created record inside the surface
    is caught, and a path the timeline produced that the disk has lost
    disagrees the same way.

    Every state here is the engine's own, carried opaquely: the only
    operations performed on one are `==` and, for a removed pre-state, the
    seam's own codec `state_facts`. Nothing is interpreted by this module and
    nothing is re-encoded — that is what keeps one summary model a mechanism.

    An initial-fingerprint disagreement is reported at the entry where the
    timeline stopped agreeing with itself, and it **skips the head
    comparison**: past that point the accumulated surface is no longer what
    the timeline claims, and comparing it against the disk would report
    consequences of the first disagreement as further evidence. The **policy
    pass still runs over the whole chain**, because a removal is the
    timeline's own claim about its transition and an inventory truncated at
    the first disagreement would be a silently short one.

    `preimages` is the audit's evidence, keyed by the removing `(txid, path)`;
    `history` is the caller's. Both resolve by the removed state's digest, and `state_facts` is required because a replay that
    could not render that digest would silently regress to no classification.
    """
    if history is not None:
        validate_history(history)
    held: Mapping[str, bytes] = history if history is not None else {}
    findings: list[Finding] = []
    for removal in committed_removals(view, absent_state):
        findings.extend(_removal_findings(removal, held, preimages, state_facts))

    diverged: tuple[str, ...] = ()

    def check_initial(entry: RegisteredEntryView, modeled: Mapping[str, object]) -> None:
        nonlocal diverged
        if not diverged:
            diverged = tuple(
                f"initial:{path}@{entry.txid}"
                for path, state in entry.initial
                if modeled.get(path, absent_state) != state
            )

    modeled = _fold_surface(view, check_initial)
    if diverged:
        return ReplayResult(refuted=True, disagreements=diverged, findings=tuple(findings))
    scanned = dict(disk)
    disagreements = tuple(
        f"head:{path}"
        for path in sorted(set(modeled) | set(scanned))
        if modeled.get(path, absent_state) != scanned.get(path, absent_state)
    )
    return ReplayResult(refuted=bool(disagreements), disagreements=disagreements, findings=tuple(findings))


def _removal_findings(
    removal: Removal,
    held: Mapping[str, bytes],
    preimages: Preimages,
    state_facts: Callable[[object], tuple[tuple[str, str], ...]],
) -> tuple[Finding, ...]:
    """One committed removal's findings: the removal, then exactly one of a
    classification or the stated absence.

    Logged is not permitted: the removal finding is emitted
    for every committed removal of a claimed path, including one a legitimate
    act made, because the judgment it supports is the consumer contract's and
    not the log's. Classification is the separate claim, and it is made
    only from bytes that hash to the digest the chain declares — the
    preimage first, the held copy otherwise — so every classification speaks
    about the removed bytes.
    """
    removed = Finding(
        severity="warning",
        code="record-removed",
        ref=removal.path,
        detail=f"txid={removal.txid}",
        message="a committed transaction removed a registered-surface record",
    )
    digest = removed_digest(removal.state, state_facts)
    if digest is None:
        return (removed, _unclassified(removal, "none", "not-consulted", None))
    evidence = preimages.get((removal.txid, removal.path))
    if type(evidence) is PreimageRead:
        actual = f"sha256:{hashlib.sha256(evidence.payload).hexdigest()}"
        if actual != digest:
            raise PreimageMismatch(
                f"{removal.path}: the engine's preimage for txid={removal.txid} hashes to {actual}, "
                f"but the inspected chain declares {digest} for the removed state"
            )
        return (removed, _classification(removal, digest, "preimage", evidence.payload))
    if digest in held:
        return (removed, _classification(removal, digest, "held-copy", held[digest]))
    if type(evidence) is PreimageUnavailable:
        return (removed, _unclassified(removal, digest, "refused", evidence.reason))
    return (removed, _unclassified(removal, digest, "not-consulted", None))


def _unclassified(removal: Removal, digest: str, consulted: str, reason: str | None) -> Finding:
    """The classification stated absent, with why. No
    `held=` token: this finding's existence says nothing was held under the
    removed digest, and copies under other digests support no removal."""
    message = "no historical content resolves the removed bytes; the classification is absent"
    if reason is not None:
        message = f"{message} (the engine declined the preimage: {reason})"
    return Finding(
        severity="warning",
        code="removal-unclassified",
        ref=removal.path,
        detail=f"txid={removal.txid} digest={digest} preimage={consulted}",
        message=message,
    )


def _classification(removal: Removal, digest: str, source: str, payload: bytes) -> Finding:
    """What the removed bytes, resolved by digest through `source`, are."""
    detail = f"txid={removal.txid} digest={digest} source={source}"
    try:
        node = node_from_markdown(payload.decode("utf-8"))
    except (NodesError, ValueError, YAMLError):
        return Finding(
            severity="warning",
            code="removal-classified",
            ref=removal.path,
            detail=f"{detail} kind=none",
            message="the removed bytes, resolved by digest, are not a Science record",
        )
    if node.kind != "verification":
        return Finding(
            severity="warning",
            code="removal-classified",
            ref=removal.path,
            detail=f"{detail} kind={node.kind}",
            message="the removed record's bytes, resolved by digest, are not a verification",
        )
    try:
        held = verification_value(node)
    except MalformedRecord:
        return Finding(
            severity="warning",
            code="removal-classified",
            ref=removal.path,
            detail=f"{detail} kind=verification verdict=unreadable",
            message="the removed record's bytes, resolved by digest, are a verification whose facet does not "
            "validate, so no verdict is read from them",
        )
    if held.verdict == "failed":
        return Finding(
            severity="error",
            code="failing-verification-removed",
            ref=removal.path,
            detail=detail,
            message="the removed record's bytes, resolved by digest, are a verification carrying a failing "
            "verdict, which the kernel's immutability rules keep",
        )
    return Finding(
        severity="warning",
        code="removal-classified",
        ref=removal.path,
        detail=f"{detail} kind=verification verdict={held.verdict}",
        message="the removed record's bytes, resolved by digest, are a verification carrying no failing verdict",
    )
