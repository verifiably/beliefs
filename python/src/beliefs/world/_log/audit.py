"""Audit and restore boundaries over the single log evaluator."""

from __future__ import annotations

from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from types import MappingProxyType
from typing import TYPE_CHECKING

from beliefs.errors import (
    AuditTargetUnconfigured,
    ManifestMalformed,
    ManifestMissing,
    WorldUninitialized,
)
from beliefs.world._log.replay import (
    NO_PREIMAGES,
    Preimages,
    RootKind,
    _file_facts,
    committed_removals,
    registered_surface_paths,
    validate_history,
)
from beliefs.world._log.seam import (
    LogSeam,
    PreimageEvidence,
    PresentedIdentity,
    PresentedManifest,
    PresentedWorldIds,
)
from beliefs.world.logmodel import ChainView, WellFormedView
from beliefs.world.records import capture_records
from beliefs.world.verify import (
    LogReport,
    ObserverSet,
    SubjectKind,
    _held_tree_records,
    _subject_kind,
    evaluate_log,
)

if TYPE_CHECKING:  # pragma: no cover - the cycle below is real at run time
    from beliefs.world.anchors import Subject
    from beliefs.world.registry import WorldConfig

__all__ = [
    "_assemble_evaluation_inputs",
    "_audit_log",
    "_restore_root",
]

# --- the audit boundary ----------------------------------------
#
# Like the two acts in `anchors`, the cores below take the seam as a parameter
# and hold no capability of their own, and they reach `beliefs.world.registry`
# and `beliefs.world.epoch` **at call time, in the module form** — the same
# edge treatment every cycle in this package uses.


def _audit_log(
    config: WorldConfig,
    subject: Subject,
    target_root: Path,
    observers: ObserverSet,
    *,
    actor: str,
    history: Mapping[str, bytes] | None = None,
    seam: LogSeam,
) -> LogReport:
    """The evaluator plus a report, and **nothing else**. Writes nothing.

    **The configuration, never an opened `World`.** The act needs the
    configured root set and the world id, and it must stay callable when
    ordinary `open_world` refuses a genesis/configuration/mirror disagreement —
    auditing a broken world is the point. So it is built from `config`
    directly, which also keeps `World` methods out of the lock by construction: there is no `World` here
    to call a method on under the lock.

    **The target root is explicit and never associated by manifest.** The
    configuration holds an unassociated root tuple and ordinary resolution
    associates a root to a subject by reading its `corpus.yaml`, so a
    manifest-based lookup could not locate the root whose manifest was
    rewritten to another id — the exact mismatch this audit exists to report.
    What is checked is only that the root is *configured*: one of the corpus
    roots for a corpus subject, the world root for a world subject. Anything
    else refuses `AuditTargetUnconfigured`.

    **One hold across inspection and capture**, so the verdict and the surface
    it judged are one view: the corpus's own operation lock through the
    lock-only lookup — an audit must remain possible over damaged node bytes,
    which constructing a `Corpus` would refuse before judging — or the world
    root's lock, the identical object an opened `World` takes. Taking a
    corpus's lock in writer mode can refuse `BuildHold` while an epoch build
    holds that root's capture, exactly as the export act can: a surface
    stated from the far side of a capture would not be the surface the chain
    was inspected against.

    **Inside the hold the order is inspection, then the claim, then the
    surface** — the same pinned order `_epochs_ordered` takes below, and for
    the same reason. Registered-mode inspection runs recovery, which applies a
    settled transaction's finals to disk; a manifest or mirror read *before*
    that is a pre-recovery claim standing beside a post-recovery surface, and
    the report would then state a subject mismatch about bytes the act's own
    inspection had already replaced. **Then the preimage reads, still inside
    the hold**: one per committed removal the inspected
    view declares, so the bytes and the chain that names them are one view.
    Arrival and restore make none. **Evaluation is outside the hold**: the
    evaluator is pure over values already captured, and the hold exists to make
    those reads one view rather than to serialize the judgment.

    **The caller's own inputs are checked before the root is touched**: an
    unencodable actor, a target root outside the
    configuration, and a `history` that does not validate are all facts
    about the call rather than about the root, and refusing them after a lock
    and an inspection would state a surface nobody could be told about. The
    evaluator validates the history again — it is the judgment surface and
    keeps its own guarantee — exactly as `replay` does after it.

    A `LogEvidenceRefused` from either seam call propagates untranslated: the
    act refused to judge, it did not judge.
    """
    from beliefs.world import registry

    registry._require_actor(actor)
    if history is not None:
        validate_history(history)
    kind = _subject_kind(subject)
    root = Path(target_root).resolve()
    _configured_target(config, kind, root)
    root_kind: RootKind = kind
    with _subject_hold(seam, root_kind, root):
        view, disk, records, presented = _assemble_evaluation_inputs(seam, root_kind, root, config)
        preimages = _read_preimages(seam, root, view) if type(view) is WellFormedView else NO_PREIMAGES
    return evaluate_log(
        subject,
        view,
        observers,
        disk,
        records,
        presented,
        seam.absent_state,
        seam.state_facts,
        history,
        preimages=preimages,
    )


def _assemble_evaluation_inputs(
    seam: LogSeam, kind: RootKind, root: Path, config: WorldConfig | None
) -> tuple[
    ChainView,
    tuple[tuple[str, object], ...],
    tuple[tuple[str, bytes], ...],
    PresentedIdentity | None,
]:
    """The evaluator's inputs, assembled in the one pinned order — inspection,
    then the presented claim, then both captures — under the caller's hold.

    The exact boundary between the two judging acts: `_audit_log` calls it
    with the world configuration (its world arm reads the configured id), and
    the restore core calls it with `None` — a restore's subjects are corpus
    and store, whose claims live in the root itself. No third assembly
    exists.
    """
    view = seam.inspect_registered(root)
    presented = _presented_identity(config, kind, root)
    disk = seam.capture(root, registered_surface_paths(root, kind))
    if kind == "store" and isinstance(view, WellFormedView):
        records = capture_records(
            root, kind, held_trees=tuple(record for record, _ in _held_tree_records(view, seam.state_facts))
        )
    else:
        records = capture_records(root, kind)
    return view, disk, records, presented


def _read_preimages(seam: LogSeam, root: Path, view: WellFormedView) -> Preimages:
    """The audit's preimage reads: one per committed removal whose
    declared pre-state is a file, in chain order, with the chain's own `txid`,
    `path` and `byte_len` — never a caller's — made under the caller's hold.

    A removal whose pre-state is not a file has no digest to match and is not
    read. A `LogEvidenceRefused` from the seam propagates: the act refused to
    judge. A refusal that is evidence about availability arrives as a
    `PreimageUnavailable` value and is carried to the policy pass.
    """
    evidence: dict[tuple[str, str], PreimageEvidence] = {}
    for removal in committed_removals(view, seam.absent_state):
        facts = _file_facts(removal.state, seam.state_facts)
        if facts is None:
            continue
        _digest, byte_len = facts
        evidence[(removal.txid, removal.path)] = seam.read_preimage(root, removal.txid, removal.path, byte_len)
    return MappingProxyType(evidence)


def _restore_subject_agrees(
    subject: Subject, kind: SubjectKind, view: ChainView, presented: PresentedIdentity | None
) -> bool:
    """The separate lifecycle precondition, never a verdict.

    Store: the validated chain's own genesis names the subject's `store_id`.
    Corpus: the presented manifest names the subject's `corpus_id` — the
    genesis is form-validated only, because a corpus genesis names nobody. A
    `validated` report with a disagreeing identity stays a validated report;
    what it does not do is admit.
    """
    from beliefs.world import anchors

    if kind == "store":
        if type(view) is not WellFormedView:
            return False
        try:
            named, _forked_from = anchors.parse_store_genesis(view.genesis.payload)
        except ValueError:
            return False
        return named == subject.store_id  # pyright: ignore[reportAttributeAccessIssue]
    if type(presented) is not PresentedManifest:
        return False
    return presented.corpus_id == subject.corpus_id  # pyright: ignore[reportAttributeAccessIssue]


def _restore_root(
    dest_root: Path,
    subject: Subject,
    observers: ObserverSet,
    *,
    seam: LogSeam,
    grant: Callable[[Path], None],
) -> LogReport:
    """The one held restore boundary — inspect, claim, capture,
    evaluate, gate, grant — and the existing report, unwrapped.

    Admission is observed through the lifecycle state, never the return
    value: the report is the evaluator's judgment of the copy, and the grant
    is a separate structural act taken only on `validated` **and** subject
    agreement. A malformed copy flows into the evaluator and comes back a
    `malformed` outcome, never a pre-evaluation exception. A world subject
    has no restore: a world root is reconstructed, not admitted.
    """
    kind = _subject_kind(subject)
    if kind == "world":
        raise TypeError("a world root is never restored; restore admits corpus and store copies")
    if type(observers) is not ObserverSet:
        raise TypeError("observers is an ObserverSet, which is the whole of what the evaluator may consult")
    root = Path(dest_root).resolve()
    with _subject_hold(seam, kind, root):
        view, disk, records, presented = _assemble_evaluation_inputs(
            seam,
            kind,
            root,
            None,
        )
        report = evaluate_log(
            subject,
            view,
            observers,
            disk,
            records,
            presented,
            seam.absent_state,
            seam.state_facts,
        )
        if report.outcome == "validated" and _restore_subject_agrees(subject, kind, view, presented):
            grant(root)
    return report


def _subject_hold(seam: LogSeam, kind: RootKind, root: Path) -> AbstractContextManager[object]:
    """The one hold, per root kind: the world root's own lock, or — for a
    corpus and a store alike — the root's operation lock through the
    lock-only lookup, which is per-root state and constructs nothing."""
    return seam.world_lock(root) if kind == "world" else seam.corpus_lock(root)


def _configured_target(config: WorldConfig, kind: SubjectKind, root: Path) -> None:
    """The target-root rule, and the whole of it.

    Membership of the configured tuple, compared as resolved paths —
    `WorldConfig` resolves both members on construction — and **never** a
    manifest read: associating the root to the subject by what its manifest
    claims is precisely what this act must not do.
    """
    if kind == "store":
        # A store is configured nowhere: the configuration holds corpus and
        # world roots, and a store subject's audit is over exactly the root
        # the caller supplied — which is also why the manifest-lookup trap
        # this rule exists to close cannot arise for one.
        return
    if kind == "world":
        if root != Path(config.world_root):
            raise AuditTargetUnconfigured(
                f"{root}: a world subject's audit targets the configured world root {config.world_root}"
            )
        return
    if root not in config.corpus_roots:
        configured = ",".join(sorted(str(path) for path in config.corpus_roots)) or "none"
        raise AuditTargetUnconfigured(
            f"{root}: a corpus subject's audit targets one of the configured corpus roots; configured={configured}"
        )


def _presented_identity(config: WorldConfig | None, kind: RootKind, root: Path) -> PresentedIdentity | None:
    """What the root under audit *claims* to be, read from where it is written.

    Called after the inspection and before the capture, so the claim is the one
    the recovered root makes — see `_audit_log`.

    A claim that cannot be read is `None` — "no claim was supplied" — rather
    than a mismatch: a missing or malformed `corpus.yaml`, and a world root
    carrying no readable `world.yaml`, say nothing about which subject the
    operator believes they hold, and reporting them as a disagreeing claim
    would put words in a root's mouth. The bytes themselves are still judged:
    an edited manifest or mirror is a path on the registered surface, and
    replay compares it like any other.
    """
    from beliefs.world import registry

    if kind == "store":
        # A store root writes its identity nowhere but its genesis: no
        # manifest, no mirror, so there is no claim to read and nothing to
        # put in a root's mouth.
        return None
    if kind == "corpus":
        try:
            return PresentedManifest(registry.load_manifest(root).corpus_id)
        except (ManifestMissing, ManifestMalformed):
            return None
    if config is None:
        raise TypeError("a world root's presented identity reads the configuration")
    try:
        mirrored: str | None = registry._load_world_mirror(root)
    except WorldUninitialized:
        mirrored = None
    return PresentedWorldIds(config.world_id, mirrored)
