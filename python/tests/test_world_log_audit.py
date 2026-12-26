"""The audit boundary and the ordered-cuts predicate.

**Audit is the evaluator plus a report and nothing else.** It takes the world
*configuration* rather than an opened `World`, and an **explicit** target root,
and those two choices are what the arms below turn on: the act has to stay
callable on exactly the worlds `open_world` refuses, and it must reach the root
whose `corpus.yaml` was rewritten to another id — which a manifest-based lookup
by definition cannot find.

**The seam is a stand-in and the locks are real.** As in
`test_world_anchor_act`, every arm builds a `LogSeam` whose inspection and
capture answer from tables while `world_lock` and `corpus_lock` are the
production lookups, so an arm claiming a lock was held claims it about the very
object a writer or an opened `World` contends for. The one exception is the
`LogEvidenceRefused` arm at the foot of the module, which drives the production
seam itself with the engine command raising.

**Why the states are inert objects.** Replay compares path states by equality
and by nothing else, so the arms state a disk with `Opaque` values keyed by
path: a chain fabricated over the projection of a root agrees with a capture of
that same root exactly when nothing moved between them.
"""

from __future__ import annotations

import hashlib
import inspect
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any, cast

import pytest
import yaml
from atoms.chain.errors import ChainStateInvalid
from atoms.chain.inspect import STAGING_LEAF
from atoms.chain.model import GenesisEntry, RegisteredEntry, encode_entry, entry_digest, state_to_json
from atoms.core.scratch import CHAIN_LEAF
from authority import FULL
from fixtures.world_build import ALPHA, BETA, ChainHeads, corpus_at
from fixtures_cut6 import PINS
from nodes.core.errors import ValidationError
from nodes.core.frontmatter import node_to_markdown
from nodes.core.node import Node
from nodes.core.write_plan import DefaultExecutor
from test_world_epoch import admitted_world, publish
from test_world_log_codecs import (
    CUT8_OTHER_WORLD_ID,
    CUT8_WORLD_ID,
    WORLD_MIRROR,
    coordinated_truncation,
    populated_root,
    rewritten_world,
    settled_world,
)
from test_world_log_evaluator import epoch_members
from test_world_log_replay import Opaque

from beliefs import root as science_root
from beliefs.corpus import _operation_lock_for, _root_state_for
from beliefs.errors import (
    AuditTargetUnconfigured,
    BuildContended,
    EpochUnknown,
    LogEvidenceRefused,
    WorldIdMismatch,
)
from beliefs.world import anchors, epoch, logmodel, registry, verify
from beliefs.world._log import arrival as log_arrival
from beliefs.world._log import audit as log_audit
from beliefs.world._log import order as log_order
from beliefs.world._log import replay as log_replay
from beliefs.world._log import seam as log_seam

WORLD_ID = "f" * 32
OTHER_WORLD_ID = "e" * 32


def digest(label: str) -> str:
    """A stand-in chain digest with the *form* a chain digest has — the
    64-character lowercase hexadecimal an entry envelope hashes to. Derived
    from a label so an arm can name the same entry twice and mean it."""
    return hashlib.sha256(label.encode()).hexdigest()


# --- the disk, as states that answer equality and nothing else ----------------

_STATES: dict[str, object] = {}
ABSENT = Opaque("absent")


def state(path: str) -> object:
    """One state object per path, so a chain fabricated over a projection and a
    capture of the same projection compare equal."""
    return _STATES.setdefault(path, Opaque(path))


def held_verification(slug: str, verdict: str) -> bytes:
    node = Node(
        id=f"verification:{slug}",
        uid="0" * 32,
        kind="verification",
        title="a held copy",
        facets={"verification": {"assessment": "assessment:a1", "scope": "clean-environment", "verdict": verdict}},
    )
    return node_to_markdown(node).encode("utf-8")


def keys_of(value: object) -> set[str]:
    """Every mapping key anywhere inside a parsed document."""
    if isinstance(value, dict):
        return set(map(str, value)) | {key for item in value.values() for key in keys_of(item)}
    if isinstance(value, list):
        return {key for item in value for key in keys_of(item)}
    return set()


# --- the seam ------------------------------------------------------------------


class Inspections:
    """The seam's `inspect_registered`, answering from a table per root.

    Per root rather than one answer for all: the audit must inspect the root it
    was *given*, and an arm configuring two roots could not tell that apart from
    a stub that answered every root alike.
    """

    def __init__(self) -> None:
        self.views: dict[Path, logmodel.ChainView] = {}
        self.roots: list[Path] = []
        self.probe: object = None

    def set(self, root: Path, view: logmodel.ChainView) -> None:
        self.views[Path(root).resolve()] = view

    def __call__(self, root: Path) -> logmodel.ChainView:
        resolved = Path(root).resolve()
        self.roots.append(resolved)
        if callable(self.probe):
            self.probe(resolved)
        view = self.views.get(resolved)
        assert view is not None, f"{resolved}: this arm set no chain for that root"
        return view


class Captures:
    """The seam's `capture`: exactly the named paths, in the caller's order.

    `overrides` is how an arm states a disk that disagrees with the timeline;
    every other path answers the one state object it is keyed by.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[Path, tuple[str, ...]]] = []
        self.overrides: dict[str, object] = {}
        self.probe: object = None

    def __call__(self, root: Path, paths: tuple[str, ...]) -> tuple[tuple[str, object], ...]:
        self.calls.append((Path(root).resolve(), paths))
        if callable(self.probe):
            self.probe(Path(root).resolve())
        return tuple((path, self.overrides.get(path, state(path))) for path in paths)


class Preimages:
    """The seam's `read_preimage`, answering from a table per `(txid, path)`
    and recording every request with the lock state it was made under."""

    def __init__(self) -> None:
        self.evidence: dict[tuple[str, str], log_seam.PreimageEvidence] = {}
        self.calls: list[tuple[Path, str, str, int]] = []
        self.probe: object = None

    def set(self, txid: str, path: str, evidence: log_seam.PreimageEvidence) -> None:
        self.evidence[(txid, path)] = evidence

    def __call__(self, root: Path, txid: str, path: str, max_bytes: int) -> log_seam.PreimageEvidence:
        self.calls.append((Path(root).resolve(), txid, path, max_bytes))
        if callable(self.probe):
            self.probe(Path(root).resolve())
        return self.evidence.get(
            (txid, path),
            log_seam.PreimageUnavailable("this arm set no preimage for that removal"),
        )


FACT_BYTES: dict[str, bytes] = {}
"""What a fabricated path's state 'is', for arms that hold or read its bytes."""


def opaque_facts(value: object) -> tuple[tuple[str, str], ...]:
    """Encode this module's inert states as absent or regular-file facts."""
    if value is ABSENT:
        return (("kind", "absent"),)
    label = cast(str, value.__dict__["_label"])
    payload = FACT_BYTES.get(label, label.encode())
    return (
        ("kind", "file"),
        ("content_hash", hashlib.sha256(payload).hexdigest()),
        ("mode", "0o644"),
        ("byte_len", str(len(payload))),
    )


def unreached_detached(root: Path) -> logmodel.ChainView:
    raise AssertionError(f"{root}: audit consumes registered mode, never detached")


def unreached_head(root: Path) -> logmodel.ChainHead:
    raise AssertionError(f"{root}: these acts inspect a chain — they do not read a head")


def make_seam(
    inspections: Inspections,
    captures: Captures,
    *,
    detached: Inspections | None = None,
    preimages: Preimages | None = None,
    state_facts=opaque_facts,
) -> log_seam.LogSeam:
    """A seam over the production locks, with inspection and capture stubbed.

    `detached` is the arrival boundary's mode: audit consumes registered
    mode and leaves the detached slot refusing, and an arm that wires both wires
    a *different* table into each, so a boundary reaching for the wrong mode
    reads an empty table rather than a plausible answer.
    """

    @contextmanager
    def world_lock(root: Path) -> Iterator[None]:
        with registry._world_lock_for(Path(root)):
            yield

    return log_seam.LogSeam(
        inspect_registered=inspections,
        inspect_detached=detached if detached is not None else unreached_detached,
        capture=captures,
        read_head=unreached_head,
        absent_state=ABSENT,
        world_lock=world_lock,
        corpus_lock=_operation_lock_for,
        # Audit never reads it; the arrival arms that reuse this seam model
        # arriving copies, whose state keeps the detached inspection selected.
        lifecycle_state=lambda _root: "metadata-less",
        state_facts=state_facts,
        read_preimage=preimages if preimages is not None else Preimages(),
    )


def stand_in_read_chain(view: logmodel.WellFormedView):
    """`read_chain`'s answer for a world root, in the shape `_read_head` reads.

    The genesis entry is the engine's own class, because that is what
    `_read_head` type-checks before handing the payload on; nothing else of the
    validated view is read at that boundary.
    """

    class View:
        genesis_digest = view.genesis.digest
        tip = view.tip
        entries = ((view.genesis.digest, GenesisEntry(view.genesis.payload, ())),)

    return lambda *_args: View()


# --- chain fabrication over a real projection ----------------------------------


def genesis_entry(payload: bytes, *, label: str = "genesis") -> logmodel.GenesisEntryView:
    """A genesis with the **empty** baseline required: both Science
    initializers register `()`, so a populated baseline is a chain no Science
    path mints — and the evaluator calls one malformed."""
    return logmodel.GenesisEntryView(digest=digest(label), payload=payload, baseline=())


def chain(head: logmodel.GenesisEntryView, *rest: logmodel.EntryView) -> logmodel.WellFormedView:
    """The genesis is `entries[0]`, the same object."""
    entries = (head, *rest)
    return logmodel.WellFormedView(genesis=head, entries=entries, tip=entries[-1].digest, pending=())


def registration(
    entry_digest: str,
    txid: str,
    initial: tuple[tuple[str, object], ...],
    final: tuple[tuple[str, object], ...],
) -> logmodel.RegisteredEntryView:
    return logmodel.RegisteredEntryView(
        digest=entry_digest,
        txid=txid,
        intent_digest="sha256:" + "0" * 64,
        consumer_tag="science-corpus-write-v1",
        initial=initial,
        final=final,
        fulfills=None,
    )


def settlement(entry_digest: str, registration_digest: str, txid: str, *, committed: bool) -> logmodel.SettledEntryView:
    return logmodel.SettledEntryView(
        digest=entry_digest, txid=txid, registration=registration_digest, committed=committed
    )


def surfaced(root: Path, kind: log_replay.RootKind, payload: bytes) -> logmodel.WellFormedView:
    """The chain that brought `root`'s present surface into existence.

    The required empty genesis, then one committed transaction creating
    every path the projection presently finds — which is the smallest timeline
    that agrees with a populated root, and the shape every arm wanting a
    verdict over one starts from.

    **The timeline is derived from the surface as the arm has already damaged
    it**, so replay cannot disagree by construction: an arm calling this after
    deleting or rewriting a file is stating a chain that cooperatively logged
    that change, and a `validated` outcome beneath it is evidence about the
    *claim* being judged, never evidence that the change was undetectable.
    Replay's own detection is `test_world_log_replay`'s to arm.
    """
    paths = log_replay.registered_surface_paths(root, kind)
    created = registration(
        digest(f"creation:{root}"),
        "tx-0",
        tuple((path, ABSENT) for path in paths),
        tuple((path, state(path)) for path in paths),
    )
    return chain(
        genesis_entry(payload, label=f"genesis:{root}"),
        created,
        settlement(digest(f"settled:{root}"), created.digest, "tx-0", committed=True),
    )


def publication(entry_digest: str, txid: str, packaging_identity: str) -> logmodel.RegisteredEntryView:
    """One epoch publication's registration, as the world chain carries it.

    The member named is the one the predicate reads on the other side — an
    epoch's `anchors.yaml` — so a layout change that stopped publishing it
    fails both halves of the predicate together rather than one silently.
    """
    path = f"epochs/{packaging_identity}/anchors.yaml"
    return registration(entry_digest, txid, ((path, ABSENT),), ((path, state(path)),))


# --- the roots and the act ------------------------------------------------------


def corpus_root(tmp_path: Path, corpus_id: str = ALPHA, *, name: str = "carrier") -> Path:
    return corpus_at(tmp_path / name, corpus_id)


def world_root(tmp_path: Path, *, mirrored: str = WORLD_ID, name: str = "world") -> Path:
    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    (root / "world.yaml").write_bytes(registry._world_mirror_bytes(mirrored))
    return root


def config_for(
    tmp_path: Path, *corpus_roots: Path, world_id: str = WORLD_ID, name: str = "world"
) -> registry.WorldConfig:
    return registry.WorldConfig(tmp_path / name, world_id, corpus_roots)


def audit(
    config: registry.WorldConfig,
    subject: anchors.Subject,
    target_root: Path,
    inspections: Inspections,
    captures: Captures,
    *,
    observers: tuple[verify.ObserverCarrier, ...] = (),
    actor: str = "alice",
    history: Mapping[str, bytes] | None = None,
    preimages: Preimages | None = None,
) -> verify.LogReport:
    return log_audit._audit_log(
        config,
        subject,
        target_root,
        verify.ObserverSet(observers),
        actor=actor,
        history=history,
        seam=make_seam(inspections, captures, preimages=preimages),
    )


def corpus_anchor(view: logmodel.WellFormedView, corpus_id: str = ALPHA) -> verify.RegistryCarrier:
    """A registry log-head record anchoring `view`'s tip — `named-local`, which
    is an eligible provenance for a corpus subject."""
    return verify.RegistryCarrier.from_record(
        anchors.LogHeadRecord(
            anchors.CorpusSubject(corpus_id),
            view.genesis.digest,
            view.tip,
            anchors.AnchorActOrigin("alice"),
        )
    )


def world_anchor(view: logmodel.WellFormedView, world_id: str = WORLD_ID) -> verify.ArtifactCarrier:
    """An exported head artifact anchoring `view`'s tip — the only eligible
    carrier for a world subject."""
    return verify.ArtifactCarrier.from_bytes(
        anchors.head_artifact_bytes(anchors.HeadArtifact(anchors.WorldSubject(world_id), view.genesis.digest, view.tip))
    )


def tree(*roots: Path) -> dict[str, bytes]:
    return {
        str(path): path.read_bytes()
        for root in roots
        if root.exists()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


# --- the audit act -------------------------------------------------------


class TestTheAuditAct:
    def test_the_shared_assembly_forwards_the_captured_records(self, tmp_path, monkeypatch):
        root = corpus_root(tmp_path)
        inspections, captures = Inspections(), Captures()
        inspections.set(root, surfaced(root, "corpus", science_root.GENESIS_PAYLOAD))
        captured = (("run/a.md", b"record"),)
        monkeypatch.setattr(log_audit, "capture_records", lambda _root, _kind: captured)

        _, _, records, _ = log_audit._assemble_evaluation_inputs(
            make_seam(inspections, captures),
            "corpus",
            root,
            config_for(tmp_path, root),
        )

        assert records is captured

    def test_a_corpus_with_damaged_node_bytes_is_lockable_and_judged(self, tmp_path):
        # The lock-only lookup is the whole point: `_root_state_for` constructs
        # and parses a `Corpus`, so on exactly the damaged root an audit exists
        # to judge, asking it for the lock would raise before the verdict.
        root = corpus_root(tmp_path)
        (root / "verification").mkdir(parents=True, exist_ok=True)
        (root / "verification" / "v1.md").write_text("---\nnot: [a valid record\n---\n", encoding="utf-8")
        with pytest.raises(ValidationError):
            _root_state_for(root, DefaultExecutor)
        view = surfaced(root, "corpus", science_root.GENESIS_PAYLOAD)
        inspections, captures = Inspections(), Captures()
        inspections.set(root, view)

        report = audit(
            config_for(tmp_path, root),
            anchors.CorpusSubject(ALPHA),
            root,
            inspections,
            captures,
            observers=(corpus_anchor(view),),
        )

        assert report.outcome == "validated"
        assert "verification/v1.md" in captures.calls[0][1]

    def test_the_target_root_is_never_associated_by_manifest(self, tmp_path):
        # The exact mismatch the audit exists to report: a `corpus.yaml`
        # rewritten to another id. Ordinary resolution associates a root to a
        # subject *by that manifest*, so it cannot locate this root at all —
        # which is why the target is explicit.
        root = corpus_root(tmp_path)
        (root / "corpus.yaml").write_bytes(registry.manifest_bytes(registry.CorpusManifest(2, BETA, PINS)))
        config = config_for(tmp_path, root)
        assert registry._carrier_roots(config, ALPHA) == ()
        view = surfaced(root, "corpus", science_root.GENESIS_PAYLOAD)
        inspections, captures = Inspections(), Captures()
        inspections.set(root, view)

        report = audit(
            config,
            anchors.CorpusSubject(ALPHA),
            root,
            inspections,
            captures,
            observers=(corpus_anchor(view),),
        )

        assert [(finding.code, finding.ref, finding.detail) for finding in report.findings] == [
            ("subject-mismatch", "manifest", f"claims={BETA} subject=corpus:{ALPHA}")
        ]
        # At audit the mismatch is a finding, never a refusal, and the
        # chain verdict is whatever the chain says — a cooperatively logged
        # rewrite replays consistently.
        assert report.outcome == "validated"

    def test_the_presented_claim_is_the_one_the_recovered_root_makes(self, tmp_path):
        # Registered-mode inspection runs recovery, which applies a settled
        # transaction's finals to disk. A manifest read *before* that is a
        # pre-recovery claim standing beside a post-recovery surface: the two
        # reads in one hold would not be one view, and the report would name an
        # identity the act's own inspection had already replaced. The probe
        # rewrites the manifest during the inspection, exactly as recovering a
        # pending settled transaction over `corpus.yaml` would.
        root = corpus_root(tmp_path)
        view = surfaced(root, "corpus", science_root.GENESIS_PAYLOAD)
        inspections, captures = Inspections(), Captures()
        inspections.set(root, view)

        def recover(_root: Path) -> None:
            (root / "corpus.yaml").write_bytes(registry.manifest_bytes(registry.CorpusManifest(2, BETA, PINS)))

        inspections.probe = recover

        report = audit(
            config_for(tmp_path, root),
            anchors.CorpusSubject(ALPHA),
            root,
            inspections,
            captures,
            observers=(corpus_anchor(view),),
        )

        # Read before the inspection this would be `ALPHA`, agreeing with the
        # subject, and the mismatch would go unreported.
        assert [(finding.code, finding.ref, finding.detail) for finding in report.findings] == [
            ("subject-mismatch", "manifest", f"claims={BETA} subject=corpus:{ALPHA}")
        ]

    def test_a_manifest_that_cannot_be_read_states_no_claim(self, tmp_path):
        # `None` is "no claim was supplied", which is neither agreement nor
        # disagreement: an audit must not report a root as claiming something
        # its manifest never said.
        root = corpus_root(tmp_path)
        (root / "corpus.yaml").unlink()
        view = surfaced(root, "corpus", science_root.GENESIS_PAYLOAD)
        inspections, captures = Inspections(), Captures()
        inspections.set(root, view)

        report = audit(
            config_for(tmp_path, root),
            anchors.CorpusSubject(ALPHA),
            root,
            inspections,
            captures,
            observers=(corpus_anchor(view),),
        )

        assert [finding.code for finding in report.findings] == []
        assert report.outcome == "validated"

    def test_an_unconfigured_corpus_target_root_refuses(self, tmp_path):
        configured = corpus_root(tmp_path)
        stranger = corpus_root(tmp_path, ALPHA, name="stranger")
        inspections, captures = Inspections(), Captures()

        with pytest.raises(AuditTargetUnconfigured):
            audit(
                config_for(tmp_path, configured),
                anchors.CorpusSubject(ALPHA),
                stranger,
                inspections,
                captures,
            )

        assert inspections.roots == []
        assert captures.calls == []

    def test_a_world_target_that_is_not_the_configured_world_root_refuses(self, tmp_path):
        world_root(tmp_path)
        other = world_root(tmp_path, name="elsewhere")
        inspections, captures = Inspections(), Captures()

        with pytest.raises(AuditTargetUnconfigured):
            audit(
                config_for(tmp_path, world_id=WORLD_ID),
                anchors.WorldSubject(WORLD_ID),
                other,
                inspections,
                captures,
            )

        assert inspections.roots == []

    def test_a_store_subject_reaches_the_evaluator(self, tmp_path):
        # The shape-only refusal was the log slice's; the root-lifecycle slice
        # judges store subjects through the same four-outcome evaluator, over
        # exactly the supplied root — a store is configured nowhere, so the
        # target rule has nothing to check. The verdict arms themselves are
        # `test_store_subjects.py`'s.
        root = corpus_root(tmp_path)
        inspections, captures = Inspections(), Captures()
        payload = science_root._store_genesis_payload("5" * 32, None)
        inspections.set(root, surfaced(root, "store", payload))

        report = audit(config_for(tmp_path, root), anchors.StoreSubject("5" * 32), root, inspections, captures)

        assert report.outcome == "unresolvable"
        assert inspections.roots == [root]

    def test_an_unencodable_actor_refuses_before_any_read(self, tmp_path):
        root = corpus_root(tmp_path)
        inspections, captures = Inspections(), Captures()

        with pytest.raises(TypeError):
            audit(
                config_for(tmp_path, root),
                anchors.CorpusSubject(ALPHA),
                root,
                inspections,
                captures,
                actor=object(),  # type: ignore[arg-type]
            )

        assert inspections.roots == []

    def test_the_audit_writes_nothing(self, tmp_path):
        root = corpus_root(tmp_path)
        world = world_root(tmp_path)
        inspections, captures = Inspections(), Captures()
        inspections.set(root, surfaced(root, "corpus", science_root.GENESIS_PAYLOAD))
        inspections.set(world, surfaced(world, "world", science_root._world_genesis_payload(WORLD_ID)))
        config = config_for(tmp_path, root)
        before = tree(root, world)

        audit(config, anchors.CorpusSubject(ALPHA), root, inspections, captures)
        audit(config, anchors.WorldSubject(WORLD_ID), world, inspections, captures)

        assert tree(root, world) == before

    def test_it_holds_the_corpus_operation_lock_across_inspection_and_capture(self, tmp_path, monkeypatch):
        root = corpus_root(tmp_path)
        inspections, captures = Inspections(), Captures()
        inspections.set(root, surfaced(root, "corpus", science_root.GENESIS_PAYLOAD))
        held = _operation_lock_for(root)
        observed: list[tuple[str, str]] = []

        def probe(label: str):
            def record(_root: Path) -> None:
                # A build's capture arriving to any holder refuses at once, so
                # this observes the writer hold rather than inferring it.
                with pytest.raises(BuildContended), held.capture():
                    pass
                observed.append((label, str(held._holder)))

            return record

        inspections.probe = probe("inspect")
        captures.probe = probe("disk")
        real_records = log_audit.capture_records

        def capture_records(target: Path, kind: log_replay.RootKind):
            probe("records")(target)
            return real_records(target, kind)

        monkeypatch.setattr(log_audit, "capture_records", capture_records)

        audit(config_for(tmp_path, root), anchors.CorpusSubject(ALPHA), root, inspections, captures)

        assert observed == [
            ("inspect", "writer"),
            ("disk", "writer"),
            ("records", "writer"),
        ]
        assert held._holder is None

    def test_it_holds_the_world_lock_across_inspection_and_capture(self, tmp_path, monkeypatch):
        root = world_root(tmp_path)
        inspections, captures = Inspections(), Captures()
        inspections.set(root, surfaced(root, "world", science_root._world_genesis_payload(WORLD_ID)))
        held = registry._world_lock_for(root)
        observed: list[tuple[str, bool]] = []

        def probe(label: str):
            def record(_root: Path) -> None:
                observed.append((label, held.acquire(blocking=False)))

            return record

        inspections.probe = probe("inspect")
        captures.probe = probe("disk")
        real_records = log_audit.capture_records

        def capture_records(target: Path, kind: log_replay.RootKind):
            probe("records")(target)
            return real_records(target, kind)

        monkeypatch.setattr(log_audit, "capture_records", capture_records)

        audit(config_for(tmp_path, world_id=WORLD_ID), anchors.WorldSubject(WORLD_ID), root, inspections, captures)

        assert observed == [
            ("inspect", False),
            ("disk", False),
            ("records", False),
        ]
        assert held.acquire(blocking=False) is True
        held.release()

    def test_it_calls_no_world_method_under_the_world_lock(self, tmp_path):
        # The seam's world lock is the very lock `World.registry()` takes,
        # and it is not reentrant. The audit is handed a configuration and never
        # a `World`, which is what makes the rule unbreakable here rather than
        # merely unbroken — and the opened world still answers afterwards.
        root = world_root(tmp_path)
        config = config_for(tmp_path, world_id=WORLD_ID)
        world = registry.World(
            config,
            DefaultExecutor,
            chain_head=ChainHeads(),
            corpus_executor_factory=DefaultExecutor,
            authority=FULL,
        )
        inspections, captures = Inspections(), Captures()
        inspections.set(root, surfaced(root, "world", science_root._world_genesis_payload(WORLD_ID)))

        report = audit(config, anchors.WorldSubject(WORLD_ID), root, inspections, captures)

        assert report.outcome == "unresolvable"
        assert "world" not in inspect.signature(log_audit._audit_log).parameters
        assert world.registry() == registry.RegistryView()

    def test_the_lock_is_released_when_the_act_refuses(self, tmp_path):
        root = corpus_root(tmp_path)
        inspections, captures = Inspections(), Captures()  # no view set: the stub refuses

        with pytest.raises(AssertionError):
            audit(config_for(tmp_path, root), anchors.CorpusSubject(ALPHA), root, inspections, captures)

        assert _operation_lock_for(root)._holder is None

    def test_a_missing_target_root_refuses_rather_than_judging_an_empty_surface(self, tmp_path):
        root = tmp_path / "gone"
        inspections, captures = Inspections(), Captures()
        inspections.set(
            root,
            chain(logmodel.GenesisEntryView(digest=digest("g"), payload=science_root.GENESIS_PAYLOAD, baseline=())),
        )

        with pytest.raises(FileNotFoundError):
            audit(config_for(tmp_path, root), anchors.CorpusSubject(ALPHA), root, inspections, captures)

    def test_the_history_reaches_the_policy_pass(self, tmp_path):
        # The optional typed input is carried through to replay rather than
        # dropped: the classification names the digest the copy was filed under.
        root = corpus_root(tmp_path)
        removed = "verification/v1.md"
        payload = held_verification("v1", "failed")
        FACT_BYTES[removed] = payload
        history = {f"sha256:{hashlib.sha256(payload).hexdigest()}": payload}
        created = registration(
            digest("create"),
            "tx-0",
            (("corpus.yaml", ABSENT), (removed, ABSENT)),
            (("corpus.yaml", state("corpus.yaml")), (removed, state(removed))),
        )
        view = chain(
            genesis_entry(science_root.GENESIS_PAYLOAD, label="history-genesis"),
            created,
            settlement(digest("settle-0"), created.digest, "tx-0", committed=True),
            registration(digest("r"), "tx-1", ((removed, state(removed)),), ((removed, ABSENT),)),
            settlement(digest("s"), digest("r"), "tx-1", committed=True),
        )
        inspections, captures = Inspections(), Captures()
        inspections.set(root, view)

        report = audit(
            config_for(tmp_path, root),
            anchors.CorpusSubject(ALPHA),
            root,
            inspections,
            captures,
            observers=(corpus_anchor(view),),
            history=history,
        )

        assert [finding.code for finding in report.findings] == [
            "record-removed",
            "failing-verification-removed",
        ]
        assert report.findings[1].detail.endswith("source=held-copy")
        del FACT_BYTES[removed]

    def test_a_corrupt_history_refuses_before_the_root_is_read_at_all(self, tmp_path):
        # Corrupt evidence is never silently ignored — and the pairs are
        # the caller's own input, so the refusal comes before the lock rather
        # than after a root has been inspected and stated.
        root = corpus_root(tmp_path)
        inspections, captures = Inspections(), Captures()

        with pytest.raises(ValueError):
            audit(
                config_for(tmp_path, root),
                anchors.CorpusSubject(ALPHA),
                root,
                inspections,
                captures,
                history={"sha256:nope": b"a record"},
            )

        assert inspections.roots == []
        assert captures.calls == []
        assert _operation_lock_for(root)._holder is None

    def test_the_audit_judges_through_the_one_evaluator_in_registered_mode(self, tmp_path, monkeypatch):
        # One read-only function is the entire judgment surface. Audit
        # calls it exactly once, over the registered-mode view — the detached
        # stub in this module's seam refuses, which is the other half.
        root = corpus_root(tmp_path)
        view = surfaced(root, "corpus", science_root.GENESIS_PAYLOAD)
        inspections, captures = Inspections(), Captures()
        inspections.set(root, view)
        seen: list[tuple[object, ...]] = []
        evaluate = verify.evaluate_log

        def recording(
            subject,
            chain_view,
            observers,
            disk,
            records,
            presented,
            absent_state,
            state_facts,
            history=None,
            *,
            preimages=log_replay.NO_PREIMAGES,
        ):
            seen.append(
                (
                    subject,
                    chain_view,
                    disk,
                    records,
                    presented,
                    absent_state,
                    state_facts,
                    history,
                    preimages,
                )
            )
            return evaluate(
                subject,
                chain_view,
                observers,
                disk,
                records,
                presented,
                absent_state,
                state_facts,
                history,
                preimages=preimages,
            )

        monkeypatch.setattr(log_audit, "evaluate_log", recording)

        report = audit(config_for(tmp_path, root), anchors.CorpusSubject(ALPHA), root, inspections, captures)

        assert len(seen) == 1
        subject, chain_view, disk, records, presented, absent_state, state_facts, history, preimages = seen[0]
        assert (subject, chain_view, presented) == (
            anchors.CorpusSubject(ALPHA),
            view,
            log_seam.PresentedManifest(ALPHA),
        )
        assert disk == tuple((path, state(path)) for path in log_replay.registered_surface_paths(root, "corpus"))
        assert records == ()
        assert state_facts is make_seam(inspections, captures).state_facts
        assert (absent_state, history) == (ABSENT, None)
        assert preimages == {}
        assert report.outcome == "unresolvable"


# --- the audit's owned preimage reads ------------------


class TestThePreimageReads:
    """Reads stay inside the hold, after captures, and name chain removals."""

    def _removed(self, tmp_path):
        root = corpus_root(tmp_path)
        removed = "verification/v1.md"
        payload = held_verification("v1", "failed")
        FACT_BYTES[removed] = payload
        created = registration(
            digest("create"),
            "tx-0",
            (("corpus.yaml", ABSENT), (removed, ABSENT)),
            (("corpus.yaml", state("corpus.yaml")), (removed, state(removed))),
        )
        view = chain(
            genesis_entry(science_root.GENESIS_PAYLOAD, label="preimage-genesis"),
            created,
            settlement(digest("settle-0"), created.digest, "tx-0", committed=True),
            registration(digest("r"), "tx-1", ((removed, state(removed)),), ((removed, ABSENT),)),
            settlement(digest("s"), digest("r"), "tx-1", committed=True),
        )
        return root, removed, payload, view

    def test_one_read_per_committed_removal_with_the_chains_txid_path_and_byte_len(self, tmp_path):
        root, removed, payload, view = self._removed(tmp_path)
        inspections, captures, preimages = Inspections(), Captures(), Preimages()
        inspections.set(root, view)
        preimages.set("tx-1", removed, log_seam.PreimageRead(payload))

        report = audit(
            config_for(tmp_path, root),
            anchors.CorpusSubject(ALPHA),
            root,
            inspections,
            captures,
            observers=(corpus_anchor(view),),
            preimages=preimages,
        )

        assert preimages.calls == [(root.resolve(), "tx-1", removed, len(payload))]
        assert [finding.code for finding in report.findings] == [
            "record-removed",
            "failing-verification-removed",
        ]
        assert report.findings[1].detail.endswith("source=preimage")
        del FACT_BYTES[removed]

    def test_the_reads_are_made_under_the_writer_hold_after_the_captures(self, tmp_path, monkeypatch):
        root, removed, payload, view = self._removed(tmp_path)
        inspections, captures, preimages = Inspections(), Captures(), Preimages()
        inspections.set(root, view)
        preimages.set("tx-1", removed, log_seam.PreimageRead(payload))
        held = _operation_lock_for(root)
        observed: list[tuple[str, str]] = []

        def probe(label: str):
            def record(_root: Path) -> None:
                with pytest.raises(BuildContended), held.capture():
                    pass
                observed.append((label, str(held._holder)))

            return record

        inspections.probe = probe("inspect")
        captures.probe = probe("disk")
        preimages.probe = probe("preimage")
        real_records = log_audit.capture_records

        def capture_records(target: Path, kind: log_replay.RootKind):
            probe("records")(target)
            return real_records(target, kind)

        monkeypatch.setattr(log_audit, "capture_records", capture_records)

        audit(
            config_for(tmp_path, root),
            anchors.CorpusSubject(ALPHA),
            root,
            inspections,
            captures,
            observers=(corpus_anchor(view),),
            preimages=preimages,
        )

        assert observed == [
            ("inspect", "writer"),
            ("disk", "writer"),
            ("records", "writer"),
            ("preimage", "writer"),
        ]
        assert held._holder is None
        del FACT_BYTES[removed]

    def test_no_read_for_a_malformed_or_absent_view_and_reads_for_a_pending_one(self, tmp_path):
        root, removed, _payload, view = self._removed(tmp_path)
        inspections, captures, preimages = Inspections(), Captures(), Preimages()
        for bad in (
            logmodel.MalformedView(logmodel.DefectView("cycle", "x", "")),
            logmodel.AbsentView(),
        ):
            inspections.set(root, bad)
            audit(
                config_for(tmp_path, root),
                anchors.CorpusSubject(ALPHA),
                root,
                inspections,
                captures,
                preimages=preimages,
            )
            assert preimages.calls == []
        pending = logmodel.WellFormedView(
            genesis=view.genesis,
            entries=view.entries,
            tip=view.tip,
            pending=(("tx-9", digest("p")),),
        )
        inspections.set(root, pending)
        report = audit(
            config_for(tmp_path, root),
            anchors.CorpusSubject(ALPHA),
            root,
            inspections,
            captures,
            observers=(corpus_anchor(view),),
            preimages=preimages,
        )
        assert report.outcome == "unresolvable"
        assert [call[1:3] for call in preimages.calls] == [("tx-1", removed)]
        del FACT_BYTES[removed]

    def test_no_read_for_a_removal_whose_pre_state_is_not_a_file(self, tmp_path):
        root = corpus_root(tmp_path)
        removed = "verification/link.md"
        link = Opaque(f"{removed}@symlink")

        def facts(value: object):
            if value is link:
                return (("kind", "symlink"), ("target", "elsewhere"))
            return opaque_facts(value)

        created = registration(
            digest("create-link"),
            "tx-0",
            (("corpus.yaml", ABSENT), (removed, ABSENT)),
            (("corpus.yaml", state("corpus.yaml")), (removed, link)),
        )
        view = chain(
            genesis_entry(science_root.GENESIS_PAYLOAD, label="link-genesis"),
            created,
            settlement(digest("settle-link"), created.digest, "tx-0", committed=True),
            registration(digest("r"), "tx-1", ((removed, link),), ((removed, ABSENT),)),
            settlement(digest("s"), digest("r"), "tx-1", committed=True),
        )
        inspections, captures, preimages = Inspections(), Captures(), Preimages()
        inspections.set(root, view)

        report = log_audit._audit_log(
            config_for(tmp_path, root),
            anchors.CorpusSubject(ALPHA),
            root,
            verify.ObserverSet((corpus_anchor(view),)),
            actor="alice",
            seam=make_seam(inspections, captures, preimages=preimages, state_facts=facts),
        )

        assert preimages.calls == []
        assert [finding.code for finding in report.findings][-1] == "removal-unclassified"
        assert report.findings[-1].detail.endswith("digest=none preimage=not-consulted")

    def test_a_preimage_refusal_propagates_untranslated_and_no_report_is_made(self, tmp_path):
        root, removed, _payload, view = self._removed(tmp_path)
        inspections, captures = Inspections(), Captures()
        inspections.set(root, view)

        def refusing(_root: Path, _txid: str, _path: str, _max_bytes: int):
            raise LogEvidenceRefused("preimage", "MetadataStoreInvalid", "leaf hash mismatch")

        with pytest.raises(LogEvidenceRefused) as caught:
            log_audit._audit_log(
                config_for(tmp_path, root),
                anchors.CorpusSubject(ALPHA),
                root,
                verify.ObserverSet((corpus_anchor(view),)),
                actor="alice",
                seam=make_seam(inspections, captures, preimages=cast(Preimages, refusing)),
            )
        assert caught.value.phase == "preimage"
        assert caught.value.engine_error == "MetadataStoreInvalid"
        assert _operation_lock_for(root)._holder is None
        del FACT_BYTES[removed]

    def test_the_wrapper_maps_the_engine_exceptions_and_passes_the_rest(self, monkeypatch):
        from atoms.chain.errors import ChainStateInvalid
        from atoms.core.errors import PreconditionRefused, ProtocolError, TransactionHalted
        from atoms.store.errors import MetadataStoreInvalid

        def raising(error):
            def read(*_args, **_kwargs):
                raise error

            return read

        monkeypatch.setattr(science_root, "read_preimage", lambda *a, **k: b"bytes")
        assert science_root._read_preimage(Path("/r"), "t", "p", 5) == log_seam.PreimageRead(b"bytes")
        monkeypatch.setattr(
            science_root,
            "read_preimage",
            raising(PreconditionRefused("root lifecycle state read-only-serviceable does not grant writability")),
        )
        assert science_root._read_preimage(Path("/r"), "t", "p", 5) == log_seam.PreimageUnavailable(
            "root lifecycle state read-only-serviceable does not grant writability"
        )
        for error, name in (
            (MetadataStoreInvalid("leaf"), "MetadataStoreInvalid"),
            (ChainStateInvalid("bind"), "ChainStateInvalid"),
            (TransactionHalted("halt"), "TransactionHalted"),
        ):
            monkeypatch.setattr(science_root, "read_preimage", raising(error))
            with pytest.raises(LogEvidenceRefused) as caught:
                science_root._read_preimage(Path("/r"), "t", "p", 5)
            assert (caught.value.phase, caught.value.engine_error) == ("preimage", name)
            assert caught.value.__cause__ is error
        monkeypatch.setattr(science_root, "read_preimage", raising(ProtocolError("wrong type")))
        with pytest.raises(ProtocolError):
            science_root._read_preimage(Path("/r"), "t", "p", 5)

    def test_the_production_seam_wires_the_reader_and_the_wrapper_passes_the_chain_arguments(self, monkeypatch):
        seen: list[tuple] = []

        def read(backend, project_root, metadata_root, storage, txid, path, *, max_bytes):
            seen.append((project_root, metadata_root, txid, path, max_bytes))
            return b""

        monkeypatch.setattr(science_root, "read_preimage", read)
        assert science_root._log_seam().read_preimage is science_root._read_preimage
        science_root._read_preimage(Path("/some/root"), "tx", "verification/v.md", 0)
        assert seen == [
            (
                "/some/root",
                str(science_root.metadata_root_for(Path("/some/root"))),
                "tx",
                "verification/v.md",
                0,
            )
        ]


# --- the world genesis↔mirror agreement, as audit reports it -------------


class TestTheWorldMirrorIsReportedAndNeverRaised:
    def test_mirror_branch_refuses_open_world_and_audit_stays_callable(self, tmp_path):
        # The detection/refusal split: `open_world` refuses the disagreement,
        # and the audit of exactly that world answers, with the mismatch stated
        # as a finding. Auditing a broken world is the point.
        root = world_root(tmp_path, mirrored=OTHER_WORLD_ID)
        config = config_for(tmp_path, world_id=WORLD_ID)
        view = surfaced(root, "world", science_root._world_genesis_payload(WORLD_ID))
        inspections, captures = Inspections(), Captures()
        inspections.set(root, view)

        with pytest.raises(WorldIdMismatch):
            science_root.open_world(config, authority=FULL)

        report = audit(
            config,
            anchors.WorldSubject(WORLD_ID),
            root,
            inspections,
            captures,
            observers=(world_anchor(view),),
        )

        assert [(finding.code, finding.ref, finding.detail) for finding in report.findings] == [
            ("subject-mismatch", "mirror", f"claims={OTHER_WORLD_ID} subject=world:{WORLD_ID}")
        ]
        assert report.outcome == "validated"

    def test_a_genesis_naming_another_world_is_a_finding_and_not_malformed(self, tmp_path):
        # A valid world genesis naming a different `world_id` is a subject
        # mismatch, never step 1's malformed exit.
        root = world_root(tmp_path)
        view = surfaced(root, "world", science_root._world_genesis_payload(OTHER_WORLD_ID))
        inspections, captures = Inspections(), Captures()
        inspections.set(root, view)

        report = audit(
            config_for(tmp_path, world_id=WORLD_ID),
            anchors.WorldSubject(WORLD_ID),
            root,
            inspections,
            captures,
            observers=(world_anchor(view),),
        )

        assert [(finding.code, finding.ref) for finding in report.findings] == [("subject-mismatch", "genesis")]
        assert report.outcome == "validated"

    def test_edited_world_configuration_mismatch_and_refusal(self, tmp_path, monkeypatch):
        # The configuration's `world_id` edited to another world, and the
        # mirror edited to agree with it: the two claims a reader crosses now
        # both say the second world, and only the chain genesis still says the first. Both halves of
        # the split, over that one root — `open_world` **refuses** the
        # disagreement, and the audit of the same world **reports** it.
        root = world_root(tmp_path, mirrored=OTHER_WORLD_ID)
        config = config_for(tmp_path, world_id=OTHER_WORLD_ID)
        view = surfaced(root, "world", science_root._world_genesis_payload(WORLD_ID))
        monkeypatch.setattr(science_root, "read_chain", stand_in_read_chain(view))

        with pytest.raises(WorldIdMismatch) as caught:
            science_root.open_world(config, authority=FULL)

        # The mirror agrees with the configuration, so the refusal is the
        # genesis's: it names the id the chain itself was minted under.
        assert WORLD_ID in str(caught.value)
        assert registry._load_world_mirror(root) == config.world_id

        inspections, captures = Inspections(), Captures()
        inspections.set(root, view)
        report = audit(
            config,
            anchors.WorldSubject(OTHER_WORLD_ID),
            root,
            inspections,
            captures,
            observers=(world_anchor(view, OTHER_WORLD_ID),),
        )

        assert [(finding.code, finding.ref, finding.detail) for finding in report.findings] == [
            ("subject-mismatch", "genesis", f"claims={WORLD_ID} subject=world:{OTHER_WORLD_ID}")
        ]
        assert report.outcome == "validated"

    def test_a_world_root_with_no_mirror_at_all_claims_nothing(self, tmp_path):
        root = world_root(tmp_path)
        (root / "world.yaml").unlink()
        view = surfaced(root, "world", science_root._world_genesis_payload(WORLD_ID))
        inspections, captures = Inspections(), Captures()
        inspections.set(root, view)

        report = audit(
            config_for(tmp_path, world_id=WORLD_ID),
            anchors.WorldSubject(WORLD_ID),
            root,
            inspections,
            captures,
            observers=(world_anchor(view),),
        )

        assert [finding.code for finding in report.findings] == []
        assert report.outcome == "validated"


# --- the ordered-cuts predicate --------------------------------------------


class MovingWorldHead(ChainHeads):
    """`ChainHeads`, with the world root's tip under the arm's control.

    Every build reads the world head at preflight and stores it in its
    `anchors.yaml`, and the predicate compares exactly that recorded value
    against the chain. An arm that could not move the tip between two builds
    could not state a sequence at all.
    """

    def __init__(self, target: Path) -> None:
        super().__init__()
        self.target = Path(target).resolve()
        self.tip: str | None = None

    def __call__(self, target: Path) -> tuple[str, str]:
        genesis_digest, tip = super().__call__(target)
        if Path(target).resolve() == self.target and self.tip is not None:
            return (genesis_digest, self.tip)
        return (genesis_digest, tip)


WORLD_GENESIS = digest("world-genesis")
FIRST_REGISTRATION = digest("registration-1")
FIRST_SETTLEMENT = digest("settlement-1")
LATER_ENTRY = digest("registration-2")


class Sequence:
    """Two epochs published in sequence over one world.

    The heads the builds record are this module's own digests, so the
    fabricated world chain and the published `anchors.yaml` members name the
    same entries — which is the whole of what the predicate joins.
    """

    def __init__(self, tmp_path: Path) -> None:
        self.heads = MovingWorldHead(tmp_path / "world")
        self.world, _recorder, self.bindings, _roots = admitted_world(tmp_path, (ALPHA,), chain_head=self.heads)
        self.heads.tip = WORLD_GENESIS
        self.first = publish(self.world, (ALPHA,), self.bindings).packaging_identity
        self.heads.tip = FIRST_SETTLEMENT
        self.second = publish(self.world, (ALPHA,), self.bindings).packaging_identity
        assert self.first != self.second

    @property
    def config(self) -> registry.WorldConfig:
        return self.world.config

    def build_at(self, tip: str) -> str:
        self.heads.tip = tip
        return publish(self.world, (ALPHA,), self.bindings).packaging_identity

    def recorded_head(self, packaging_identity: str) -> str:
        with registry._world_lock_for(self.config.world_root):
            return epoch._locked_open_epoch(self.config.world_root, packaging_identity).world_anchor.head_digest


def world_chain(first_identity: str, *, committed: bool = True, trailing: bool = False) -> logmodel.WellFormedView:
    """A world chain that published `first_identity` and settled it."""
    genesis = logmodel.GenesisEntryView(
        digest=WORLD_GENESIS, payload=science_root._world_genesis_payload(WORLD_ID), baseline=()
    )
    entries: list[logmodel.EntryView] = [
        publication(FIRST_REGISTRATION, "tx-1", first_identity),
        settlement(FIRST_SETTLEMENT, FIRST_REGISTRATION, "tx-1", committed=committed),
    ]
    if trailing:
        entries.append(publication(LATER_ENTRY, "tx-2", "9" * 64))
    return chain(genesis, *entries)


def ordered(config: registry.WorldConfig, first: str, second: str, view: logmodel.ChainView) -> str:
    inspections, captures = Inspections(), Captures()
    inspections.set(config.world_root, view)
    return log_order._epochs_ordered(config, first, second, seam=make_seam(inspections, captures))


class TestTheOrderedCutsPredicate:
    def test_ordered_by_descent_is_the_pure_half_and_the_predicate_calls_it(self, tmp_path, monkeypatch):
        """The relation asks the pure helper of one captured
        view; `_epochs_ordered` keeps its contract and routes through it."""
        sequence = Sequence(tmp_path)
        view = world_chain(sequence.first)
        assert log_order._ordered_by_descent(view, sequence.first, FIRST_SETTLEMENT, ABSENT) == "ordered"
        assert log_order._ordered_by_descent(view, sequence.first, WORLD_GENESIS, ABSENT) == "unordered"
        assert (
            log_order._ordered_by_descent(
                world_chain(sequence.first, committed=False), sequence.first, FIRST_SETTLEMENT, ABSENT
            )
            == "unordered"
        )
        assert log_order._ordered_by_descent(view, sequence.first, digest("not-in-the-chain"), ABSENT) == "unordered"

        seen: list[tuple[str, str]] = []
        original = log_order._ordered_by_descent

        def spy(view_, e1, built_from, absent_state):
            seen.append((e1, built_from))
            return original(view_, e1, built_from, absent_state)

        monkeypatch.setattr(log_order, "_ordered_by_descent", spy)
        assert ordered(sequence.config, sequence.first, sequence.second, view) == "ordered"
        assert seen == [(sequence.first, FIRST_SETTLEMENT)]

    def test_epochs_ordered_by_descent_and_unordered_without_settled_publication(self, tmp_path):
        sequence = Sequence(tmp_path)
        assert sequence.recorded_head(sequence.first) == WORLD_GENESIS
        assert sequence.recorded_head(sequence.second) == FIRST_SETTLEMENT

        assert ordered(sequence.config, sequence.first, sequence.second, world_chain(sequence.first)) == "ordered"

        # The same pair and the same recorded heads, one fact changed: E1's
        # publication settled as a rollback. Asserted by entry class, because
        # "rolled back" is a property of the settlement entry rather than of a
        # string in a report.
        rolled_back = world_chain(sequence.first, committed=False)
        (settled,) = [entry for entry in rolled_back.entries if type(entry) is logmodel.SettledEntryView]
        assert settled.committed is False
        assert ordered(sequence.config, sequence.first, sequence.second, rolled_back) == "unordered"

    def test_a_head_strictly_beyond_the_settlement_descends_from_it(self, tmp_path):
        sequence = Sequence(tmp_path)

        third = sequence.build_at(LATER_ENTRY)

        assert sequence.recorded_head(third) == LATER_ENTRY
        assert ordered(sequence.config, sequence.first, third, world_chain(sequence.first, trailing=True)) == "ordered"

    def test_an_unpublished_first_epoch_is_unordered(self, tmp_path):
        sequence = Sequence(tmp_path)

        # A chain that published something else can place no settlement for E1.
        assert ordered(sequence.config, sequence.first, sequence.second, world_chain("8" * 64)) == "unordered"

    def test_a_build_start_head_the_chain_does_not_carry_is_unordered(self, tmp_path):
        sequence = Sequence(tmp_path)
        # E1 recorded `WORLD_GENESIS` as its own build-start head, and this
        # chain — a replacement under another genesis — carries no such entry,
        # though it does carry E1's publication and its settlement.
        replaced = chain(
            logmodel.GenesisEntryView(
                digest=digest("another-genesis"),
                payload=science_root._world_genesis_payload(WORLD_ID),
                baseline=(),
            ),
            publication(FIRST_REGISTRATION, "tx-1", sequence.first),
            settlement(FIRST_SETTLEMENT, FIRST_REGISTRATION, "tx-1", committed=True),
        )

        assert ordered(sequence.config, sequence.first, sequence.first, replaced) == "unordered"

    def test_an_absent_or_malformed_world_chain_is_unordered(self, tmp_path):
        sequence = Sequence(tmp_path)

        assert ordered(sequence.config, sequence.first, sequence.second, logmodel.AbsentView()) == "unordered"
        malformed = logmodel.MalformedView(logmodel.DefectView(kind="cycle", subject=digest("x"), detail="a cycle"))
        assert ordered(sequence.config, sequence.first, sequence.second, malformed) == "unordered"

    def test_an_unknown_second_epoch_refuses(self, tmp_path):
        sequence = Sequence(tmp_path)

        with pytest.raises(EpochUnknown):
            ordered(sequence.config, sequence.first, "4" * 64, world_chain(sequence.first))

    def test_a_first_value_that_is_not_a_packaging_identity_refuses(self, tmp_path):
        sequence = Sequence(tmp_path)

        with pytest.raises(EpochUnknown):
            ordered(sequence.config, "not-an-identity", sequence.second, world_chain(sequence.first))

    def test_it_holds_the_world_lock_across_the_inspection_and_the_epoch_read(self, tmp_path):
        sequence = Sequence(tmp_path)
        held = registry._world_lock_for(sequence.config.world_root)
        inspections, captures = Inspections(), Captures()
        inspections.set(sequence.config.world_root, world_chain(sequence.first))
        observed: list[bool] = []
        inspections.probe = lambda _root: observed.append(held.acquire(blocking=False))

        answer = log_order._epochs_ordered(
            sequence.config, sequence.first, sequence.second, seam=make_seam(inspections, captures)
        )

        assert answer == "ordered"
        assert observed == [False]
        assert held.acquire(blocking=False) is True
        held.release()

    def test_epoch_sequence_numbers_are_read_by_nothing(self, tmp_path):
        sequence = Sequence(tmp_path)

        # No published member carries one, and no sequence file sits beside the
        # carriers: `epochs/` holds the two content-addressed directories and
        # the one-line pointer.
        base = sequence.config.world_root / "epochs"
        assert sorted(entry.name for entry in base.iterdir()) == sorted(
            [sequence.first, sequence.second, epoch.CURRENT_POINTER]
        )
        for identity in (sequence.first, sequence.second):
            for member in epoch.EPOCH_MEMBERS:
                document = yaml.safe_load((base / identity / member).read_text(encoding="utf-8"))
                assert "sequence" not in keys_of(document), (identity, member)

        # And the predicate reads none: its answer follows the chain's own
        # ancestry, so the pair published second-then-first in the chain is
        # `unordered` in the order the epochs were actually built.
        reversed_chain = world_chain(sequence.second)
        assert ordered(sequence.config, sequence.second, sequence.first, reversed_chain) == "unordered"

        # Nothing in the epoch type or in the predicate's code names one; the
        # docstring is stripped because it says so in prose, which is the one
        # place the word belongs.
        assert [name for name in dir(epoch.Epoch) if "sequence" in name] == []
        code, _docstring, rest = inspect.getsource(log_order._epochs_ordered).split('"""')
        assert "sequence" not in code + rest


# --- the event-level relation -----------------------------------------

from beliefs.errors import (  # grouped with the section it serves
    BuildHold,
    EpochMalformed,
    EventCorpusUnknown,
    EventCorpusUnresolvable,
    EventUnknown,
)
from beliefs.world.events import Event


class ScriptedHeads(MovingWorldHead):
    """`MovingWorldHead`, plus a scripted `(genesis, tip)` per corpus root, so a
    build's `anchors.yaml` names entries of the corpus views the arm fabricates."""

    def __init__(self, target: Path) -> None:
        super().__init__(target)
        self.corpus: dict[Path, tuple[str, str]] = {}

    def __call__(self, target: Path) -> tuple[str, str]:
        scripted = self.corpus.get(Path(target).resolve())
        if scripted is not None:
            return scripted
        return super().__call__(target)


def intent_entry(label: str) -> logmodel.IntentEntryView:
    return logmodel.IntentEntryView(digest=digest(label), payload=b"{}")


A_GENESIS = genesis_entry(b"a", label="a-genesis")
A_INTENT = intent_entry("a-intent")
A_REG = registration(digest("a-reg"), "a-tx", (("spec.md", ABSENT),), (("spec.md", state("spec.md")),))
A_SETTLED = settlement(digest("a-settled"), A_REG.digest, "a-tx", committed=True)
A_LATER = intent_entry("a-later")
A_VIEW = chain(A_GENESIS, A_INTENT, A_REG, A_SETTLED, A_LATER)
B_GENESIS = genesis_entry(b"b", label="b-genesis")
B_INTENT = intent_entry("b-intent")
B_VIEW = chain(B_GENESIS, B_INTENT)
A = Event  # readability below: every construction is A(ALPHA, ...) or A(BETA, ...)
SECOND_REGISTRATION = digest("registration-2")
SECOND_SETTLEMENT = digest("settlement-2")


class Relation:
    """A world with two admitted corpora, real epochs, and stubbed chains.

    `e1` captures A after the spec freeze and B before the intent; `e2` is
    built from `e1`'s settlement and captures B after the intent. The world
    chain published both.
    """

    def __init__(self, tmp_path: Path) -> None:
        self.heads = ScriptedHeads(tmp_path / "world")
        self.world, _recorder, self.bindings, self.roots = admitted_world(
            tmp_path, (ALPHA, BETA), chain_head=self.heads
        )
        self.alpha, self.beta = self.roots[ALPHA].resolve(), self.roots[BETA].resolve()
        self.inspections, self.captures = Inspections(), Captures()
        self.inspections.set(self.alpha, A_VIEW)
        self.inspections.set(self.beta, B_VIEW)

    def build(self, *, world_tip: str, a_head: str, b_head: str, coverage: tuple[str, ...] = (ALPHA, BETA)) -> str:
        self.heads.tip = world_tip
        self.heads.corpus[self.alpha] = (A_GENESIS.digest, a_head)
        self.heads.corpus[self.beta] = (B_GENESIS.digest, b_head)
        return publish(self.world, coverage, self.bindings).packaging_identity

    def world_chain(self, *published: str) -> logmodel.WellFormedView:
        """The world chain that published `published` in order, each settled."""
        genesis = logmodel.GenesisEntryView(
            digest=WORLD_GENESIS, payload=science_root._world_genesis_payload(WORLD_ID), baseline=()
        )
        entries: list[logmodel.EntryView] = []
        for index, identity in enumerate(published, start=1):
            entries.append(publication(digest(f"registration-{index}"), f"tx-{index}", identity))
            entries.append(
                settlement(
                    digest(f"settlement-{index}"), digest(f"registration-{index}"), f"tx-{index}", committed=True
                )
            )
        return chain(genesis, *entries)

    def order(self, a: Event, b: Event, *, world_view: logmodel.ChainView | None = None) -> str:
        self.inspections.set(self.world.config.world_root, world_view if world_view is not None else self.world_chain())
        return log_order._event_order(self.world.config, a, b, seam=make_seam(self.inspections, self.captures))


def l8_pair(tmp_path: Path) -> tuple[Relation, Event, Event, str, str]:
    """The positive case: freeze in A, E1, intent in B, E2 from E1's settlement."""
    relation = Relation(tmp_path)
    e1 = relation.build(world_tip=WORLD_GENESIS, a_head=A_SETTLED.digest, b_head=B_GENESIS.digest)
    e2 = relation.build(world_tip=FIRST_SETTLEMENT, a_head=A_LATER.digest, b_head=B_INTENT.digest)
    return relation, A(ALPHA, A_REG.digest), A(BETA, B_INTENT.digest), e1, e2


class TestTheEventLevelRelation:
    def test_the_event_order_positive_orders_and_is_antisymmetric(self, tmp_path):
        relation, a, b, e1, e2 = l8_pair(tmp_path)
        view = relation.world_chain(e1, e2)
        assert relation.order(a, b, world_view=view) == "a-precedes-b"
        assert relation.order(b, a, world_view=view) == "b-precedes-a"

    def test_both_first_appearing_in_one_cut_is_unordered(self, tmp_path):
        relation = Relation(tmp_path)
        e1 = relation.build(world_tip=WORLD_GENESIS, a_head=A_SETTLED.digest, b_head=B_INTENT.digest)
        e2 = relation.build(world_tip=FIRST_SETTLEMENT, a_head=A_LATER.digest, b_head=B_INTENT.digest)
        view = relation.world_chain(e1, e2)
        a, b = A(ALPHA, A_REG.digest), A(BETA, B_INTENT.digest)
        assert relation.order(a, b, world_view=view) == "unordered"
        assert relation.order(b, a, world_view=view) == "unordered"

    def test_a_second_cut_not_ordered_after_the_first_witnesses_nothing(self, tmp_path):
        relation, a, b, e1, e2 = l8_pair(tmp_path)
        # The chain published e2 first: e1's settlement is after e2's recorded head.
        assert relation.order(a, b, world_view=relation.world_chain(e2, e1)) == "unordered"

    def test_a_cut_missing_one_corpus_establishes_nothing(self, tmp_path):
        relation = Relation(tmp_path)
        e1 = relation.build(
            world_tip=WORLD_GENESIS, a_head=A_SETTLED.digest, b_head=B_GENESIS.digest, coverage=(ALPHA,)
        )
        e2 = relation.build(world_tip=FIRST_SETTLEMENT, a_head=A_LATER.digest, b_head=B_INTENT.digest)
        a, b = A(ALPHA, A_REG.digest), A(BETA, B_INTENT.digest)
        assert relation.order(a, b, world_view=relation.world_chain(e1, e2)) == "unordered"

    def test_a_genesis_mismatch_and_an_unplaceable_head_establish_nothing(self, tmp_path):
        relation, a, b, e1, e2 = l8_pair(tmp_path)
        view = relation.world_chain(e1, e2)
        replaced = chain(genesis_entry(b"a2", label="a-genesis-2"), A_INTENT, A_REG, A_SETTLED, A_LATER)
        relation.inspections.set(relation.alpha, replaced)
        assert relation.order(a, b, world_view=view) == "unordered"
        truncated = chain(A_GENESIS, A_INTENT, A_REG, A_SETTLED)  # e2's A head (A_LATER) is gone
        relation.inspections.set(relation.alpha, truncated)
        assert relation.order(a, b, world_view=view) == "unordered"

    def test_a_malformed_corpus_chain_or_world_chain_is_unordered(self, tmp_path):
        relation, a, b, e1, e2 = l8_pair(tmp_path)
        defect = logmodel.DefectView(kind="cycle", subject=None, detail="fabricated")
        relation.inspections.set(relation.alpha, logmodel.MalformedView(defect=defect))
        assert relation.order(a, b, world_view=relation.world_chain(e1, e2)) == "unordered"
        relation.inspections.set(relation.alpha, A_VIEW)
        assert relation.order(a, b, world_view=logmodel.MalformedView(defect=defect)) == "unordered"

    def test_a_malformed_first_chain_answers_before_the_second_lock_is_taken(self, tmp_path):
        """With A malformed and B under
        a capture hold, the answer is `unordered`, never `BuildHold`."""
        relation, a, b, e1, e2 = l8_pair(tmp_path)
        defect = logmodel.DefectView(kind="cycle", subject=None, detail="fabricated")
        relation.inspections.set(relation.alpha, logmodel.MalformedView(defect=defect))
        with _operation_lock_for(relation.beta).capture():
            assert relation.order(a, b, world_view=relation.world_chain(e1, e2)) == "unordered"
        assert relation.beta not in relation.inspections.roots

    def test_the_double_witness_is_unordered(self, tmp_path):
        """e1 witnesses a before b, e3 (built from the same world
        head) witnesses b before a; e4 is built from e2's settlement, so it
        follows e2, and through it, both e1 and e3. Neither direction."""
        relation = Relation(tmp_path)
        e3 = relation.build(world_tip=WORLD_GENESIS, a_head=A_INTENT.digest, b_head=B_INTENT.digest)
        e1 = relation.build(world_tip=WORLD_GENESIS, a_head=A_SETTLED.digest, b_head=B_GENESIS.digest)
        e2 = relation.build(world_tip=SECOND_SETTLEMENT, a_head=A_LATER.digest, b_head=B_INTENT.digest)
        e4 = relation.build(world_tip=digest("settlement-3"), a_head=A_LATER.digest, b_head=B_INTENT.digest)
        view = relation.world_chain(e3, e1, e2, e4)
        a, b = A(ALPHA, A_REG.digest), A(BETA, B_INTENT.digest)
        assert relation.order(a, b, world_view=view) == "unordered"
        assert relation.order(b, a, world_view=view) == "unordered"

    def test_same_chain_orders_by_ancestry_and_equal_moments_are_unordered(self, tmp_path):
        relation = Relation(tmp_path)
        assert relation.order(A(ALPHA, A_INTENT.digest), A(ALPHA, A_LATER.digest)) == "a-precedes-b"
        assert relation.order(A(ALPHA, A_LATER.digest), A(ALPHA, A_INTENT.digest)) == "b-precedes-a"
        assert relation.order(A(ALPHA, A_REG.digest), A(ALPHA, A_SETTLED.digest)) == "unordered"
        assert relation.order(A(ALPHA, A_REG.digest), A(ALPHA, A_REG.digest)) == "unordered"
        assert relation.order(A(ALPHA, A_GENESIS.digest), A(ALPHA, A_INTENT.digest)) == "a-precedes-b"

    def test_no_moment_is_unordered(self, tmp_path):
        relation = Relation(tmp_path)
        pending = registration(digest("a-pending"), "a-tx-2", (("x.md", ABSENT),), (("x.md", state("x.md")),))
        rolled = registration(digest("a-rolled-reg"), "a-tx-3", (("y.md", ABSENT),), (("y.md", state("y.md")),))
        rolled_back = settlement(digest("a-rolled"), rolled.digest, "a-tx-3", committed=False)
        relation.inspections.set(relation.alpha, chain(A_GENESIS, A_INTENT, pending, rolled, rolled_back))
        assert relation.order(A(ALPHA, A_INTENT.digest), A(ALPHA, pending.digest)) == "unordered"
        assert relation.order(A(ALPHA, A_INTENT.digest), A(ALPHA, rolled.digest)) == "unordered"
        assert relation.order(A(ALPHA, A_INTENT.digest), A(ALPHA, rolled_back.digest)) == "unordered"

    def test_same_chain_opens_no_epoch_and_ignores_the_world_view(self, tmp_path, monkeypatch):
        relation = Relation(tmp_path)
        relation.build(world_tip=WORLD_GENESIS, a_head=A_SETTLED.digest, b_head=B_GENESIS.digest)
        opened: list[str] = []
        original = epoch._locked_open_epoch
        monkeypatch.setattr(
            epoch, "_locked_open_epoch", lambda root, identity: opened.append(identity) or original(root, identity)
        )
        defect = logmodel.DefectView(kind="cycle", subject=None, detail="fabricated")
        assert (
            relation.order(
                A(ALPHA, A_INTENT.digest), A(ALPHA, A_LATER.digest), world_view=logmodel.MalformedView(defect=defect)
            )
            == "a-precedes-b"
        )
        assert opened == []
        assert relation.order(A(ALPHA, A_INTENT.digest), A(BETA, B_INTENT.digest)) == "unordered"
        assert opened  # the cross-chain question opened the retained epoch

    def test_the_world_inspection_precedes_the_registry_scan_on_both_paths(self, tmp_path, monkeypatch):
        relation = Relation(tmp_path)
        relation.build(world_tip=WORLD_GENESIS, a_head=A_SETTLED.digest, b_head=B_GENESIS.digest)
        order: list[str] = []
        relation.inspections.probe = lambda root: order.append(f"inspect:{root.name}")
        original = registry._scan_registry
        monkeypatch.setattr(registry, "_scan_registry", lambda root: order.append("scan") or original(root))
        relation.order(A(ALPHA, A_INTENT.digest), A(ALPHA, A_LATER.digest))
        assert order[:2] == ["inspect:world", "scan"]
        order.clear()
        relation.order(A(ALPHA, A_INTENT.digest), A(BETA, B_INTENT.digest))
        assert order[:2] == ["inspect:world", "scan"]

    def test_the_world_chain_is_inspected_once_and_the_world_lock_is_released_before_corpus_locks(self, tmp_path):
        relation, a, b, e1, e2 = l8_pair(tmp_path)
        relation.inspections.roots.clear()
        world_lock = registry._world_lock_for(relation.world.config.world_root)
        held_during_corpus: list[bool] = []
        corpus_roots: list[Path] = []

        def probe(root: Path) -> None:
            if root != relation.world.config.world_root:
                corpus_roots.append(root)
                held_during_corpus.append(world_lock.acquire(blocking=False) is False)
                if not held_during_corpus[-1]:
                    world_lock.release()

        relation.inspections.probe = probe
        assert relation.order(a, b, world_view=relation.world_chain(e1, e2)) == "a-precedes-b"
        assert relation.inspections.roots.count(relation.world.config.world_root) == 1
        assert held_during_corpus == [False, False]  # the world lock was free at each corpus inspection
        assert corpus_roots == sorted(
            (relation.alpha, relation.beta), key=lambda root: {relation.alpha: ALPHA, relation.beta: BETA}[root]
        )

    def test_refusals_are_caller_input_facts(self, tmp_path):
        relation = Relation(tmp_path)
        with pytest.raises(EventCorpusUnknown):
            relation.order(A("0" * 32, A_INTENT.digest), A(ALPHA, A_LATER.digest))
        with pytest.raises(EventUnknown):
            relation.order(A(ALPHA, digest("never")), A(ALPHA, A_LATER.digest))
        twin = corpus_at(tmp_path / "twin", ALPHA)
        two_carriers = registry.WorldConfig(
            relation.world.config.world_root,
            relation.world.config.world_id,
            (*relation.world.config.corpus_roots, twin),
        )
        relation.inspections.set(relation.world.config.world_root, relation.world_chain())
        with pytest.raises(EventCorpusUnresolvable):
            log_order._event_order(
                two_carriers,
                A(ALPHA, A_INTENT.digest),
                A(ALPHA, A_LATER.digest),
                seam=make_seam(relation.inspections, relation.captures),
            )
        repeated = registry.WorldConfig(
            relation.world.config.world_root,
            relation.world.config.world_id,
            (*relation.world.config.corpus_roots, relation.alpha),
        )
        assert (
            log_order._event_order(
                repeated,
                A(ALPHA, A_INTENT.digest),
                A(ALPHA, A_LATER.digest),
                seam=make_seam(relation.inspections, relation.captures),
            )
            == "a-precedes-b"
        )
        none = registry.WorldConfig(relation.world.config.world_root, relation.world.config.world_id, (relation.beta,))
        with pytest.raises(EventCorpusUnresolvable):
            log_order._event_order(
                none,
                A(ALPHA, A_INTENT.digest),
                A(ALPHA, A_LATER.digest),
                seam=make_seam(relation.inspections, relation.captures),
            )

    def test_a_terminal_corpus_still_answers(self, tmp_path):
        relation = Relation(tmp_path)
        relation.world.retire(ALPHA)
        assert relation.order(A(ALPHA, A_INTENT.digest), A(ALPHA, A_LATER.digest)) == "a-precedes-b"

    def test_the_reads_own_refusals_propagate(self, tmp_path, monkeypatch):
        relation, a, b, e1, e2 = l8_pair(tmp_path)
        view = relation.world_chain(e1, e2)
        monkeypatch.setattr(
            epoch, "_locked_open_epoch", lambda root, identity: (_ for _ in ()).throw(EpochMalformed(identity))
        )
        with pytest.raises(EpochMalformed):
            relation.order(a, b, world_view=view)
        monkeypatch.undo()
        lock = _operation_lock_for(relation.beta)
        with lock.capture(), pytest.raises(BuildHold):
            relation.order(a, b, world_view=view)

    def test_a_refused_inspection_propagates_untranslated(self, tmp_path):
        """`LogEvidenceRefused` is one of the reads'
        own refusals too, alongside `EpochMalformed` and `BuildHold` above —
        untranslated, for the world root's inspection (the cross-chain
        question `l8_pair` asks) and for a corpus root's."""
        relation, a, b, e1, e2 = l8_pair(tmp_path)
        view = relation.world_chain(e1, e2)

        world_refusal = LogEvidenceRefused("inspect", "ChainStateInvalid", "world chain contradiction")

        def refuse_world(root: Path) -> None:
            if root == relation.world.config.world_root:
                raise world_refusal

        relation.inspections.probe = refuse_world
        with pytest.raises(LogEvidenceRefused) as caught:
            relation.order(a, b, world_view=view)
        assert caught.value is world_refusal

        corpus_refusal = LogEvidenceRefused("inspect", "TransactionHalted", "corpus chain halted")

        def refuse_corpus(root: Path) -> None:
            if root == relation.alpha:
                raise corpus_refusal

        relation.inspections.probe = refuse_corpus
        with pytest.raises(LogEvidenceRefused) as caught:
            relation.order(a, b, world_view=view)
        assert caught.value is corpus_refusal

    def test_sequence_numbers_are_read_by_nothing(self):
        for core in (log_order._ordered_by_descent, log_order._witnessed, log_order._event_order):
            code, _docstring, rest = inspect.getsource(core).split('"""', 2)
            assert "sequence" not in code + rest, core.__name__


# --- the public wrappers ---------------------------------------------------------


class TestThePublicWrappers:
    def test_the_wrappers_hand_the_cores_the_production_seam(self, tmp_path, monkeypatch):
        seen: list[tuple[object, ...]] = []
        monkeypatch.setattr(
            science_root,
            "_audit_log",
            lambda config, subject, target_root, observers, *, actor, history, seam: seen.append(
                ("audit", config, subject, target_root, observers, actor, history, seam)
            ),
        )
        monkeypatch.setattr(
            science_root,
            "_epochs_ordered",
            lambda config, e1, e2, *, seam: seen.append(("ordered", config, e1, e2, seam)) or "unordered",
        )
        root = corpus_root(tmp_path)
        config = config_for(tmp_path, root)
        observers = verify.ObserverSet(())

        science_root.audit_log(config, anchors.CorpusSubject(ALPHA), root, observers, actor="alice")
        science_root.epochs_ordered(config, "1" * 64, "2" * 64)

        assert seen == [
            (
                "audit",
                config,
                anchors.CorpusSubject(ALPHA),
                root,
                observers,
                "alice",
                None,
                science_root._log_seam(),
            ),
            ("ordered", config, "1" * 64, "2" * 64, science_root._log_seam()),
        ]

    def test_the_wrapper_signatures_are_the_ruled_ones(self):
        audit_parameters = inspect.signature(science_root.audit_log).parameters
        assert list(audit_parameters) == ["config", "subject", "target_root", "observers", "actor", "history"]
        assert audit_parameters["actor"].kind is inspect.Parameter.KEYWORD_ONLY
        assert audit_parameters["history"].default is None
        # The configuration, never an opened `World`: the audit must run on the
        # very worlds `open_world` refuses.
        assert "world" not in audit_parameters

        ordered_parameters = inspect.signature(science_root.epochs_ordered).parameters
        assert list(ordered_parameters) == ["config", "e1", "e2"]

    def test_both_wrappers_are_exported_by_the_composition_root(self):
        assert {"audit_log", "epochs_ordered"} <= set(science_root.__all__)

    def test_the_act_cores_take_the_seam_as_a_parameter(self):
        for core in (log_audit._audit_log, log_order._epochs_ordered):
            parameters = inspect.signature(core).parameters
            assert parameters["seam"].kind is inspect.Parameter.KEYWORD_ONLY
            assert parameters["seam"].default is inspect.Parameter.empty

    def test_event_order_is_a_wrapper_with_the_seam_injected(self, monkeypatch, tmp_path):
        seen: list[object] = []
        monkeypatch.setattr(
            science_root,
            "_event_order",
            lambda config, a, b, *, seam: seen.append((config, a, b, seam)) or "unordered",
        )
        config = config_for(tmp_path, corpus_root(tmp_path))
        a, b = Event(ALPHA, "1" * 64), Event(ALPHA, "2" * 64)
        assert science_root.event_order(config, a, b) == "unordered"
        assert seen == [(config, a, b, science_root._log_seam())]
        assert list(inspect.signature(science_root.event_order).parameters) == ["config", "a", "b"]
        assert {"event_order", "Event", "Order"} <= set(science_root.__all__)
        assert inspect.signature(log_order._event_order).parameters["seam"].kind is inspect.Parameter.KEYWORD_ONLY


# --- one evaluator, two boundaries ----------------------------------------


def test_one_evaluator_one_inspection_contract(tmp_path, monkeypatch):
    """All four clauses of the evaluator contract.

    1. **Audit and arrival share the one read-only evaluator, and no third path
       evaluates.** Each boundary calls `evaluate_log` exactly once, over the
       inspection mode it is contracted to consume — registered for a live root
       under audit, detached for an arriving one — and the "no third path" half
       is asserted over the package's own source rather than promised in a
       docstring.
    2. **The staging leaf is never a foreign-leaf defect.** A `.#~stage` holding
       a readable regular file is bookkeeping: inert when it is not a staged
       registration, `pending` when it is, and never a defect either
       way. The tightening is the other side of the same claim and is shown
       beside it: the exemption covers regular files only, so a directory
       squatting on the reserved name *is* a foreign leaf.
    3. **A malformed chain carries one deterministic first defect.** The Science
       view holds exactly one `DefectView` — one field, not a list — and it is
       the sorted-first offending leaf, stable across repeated inspections and
       independent of which foreign leaf was written when.
    4. **Detached mode requires no metadata root.** Neither over a root with no
       chain at all nor over a populated one does any metadata root come into
       existence.

    Clauses 2–4 are driven through the **production** seam over chains written
    to disk as real canonical envelopes: `atoms` certifies its own interior, but
    This is a Science declaration, so what is shown here is the Science
    evaluator's view of each fact.
    """
    root = corpus_root(tmp_path)
    view = surfaced(root, "corpus", science_root.GENESIS_PAYLOAD)
    config = config_for(tmp_path, root)
    world = registry.World(
        config,
        DefaultExecutor,
        chain_head=ChainHeads(),
        corpus_executor_factory=DefaultExecutor,
        authority=FULL,
    )
    observers = verify.ObserverSet((corpus_anchor(view),))
    seen: list[tuple[object, object]] = []
    evaluate = verify.evaluate_log

    def recording(
        subject,
        chain_view,
        carriers,
        disk,
        records,
        presented,
        absent_state,
        state_facts,
        history=None,
        *,
        preimages=log_replay.NO_PREIMAGES,
    ):
        seen.append((subject, chain_view))
        return evaluate(
            subject,
            chain_view,
            carriers,
            disk,
            records,
            presented,
            absent_state,
            state_facts,
            history,
            preimages=preimages,
        )

    monkeypatch.setattr(log_audit, "evaluate_log", recording)
    monkeypatch.setattr(log_arrival, "evaluate_log", recording)

    registered, unreached_at_audit = Inspections(), Inspections()
    registered.set(root, view)
    log_audit._audit_log(
        config,
        anchors.CorpusSubject(ALPHA),
        root,
        observers,
        actor="alice",
        seam=make_seam(registered, Captures(), detached=unreached_at_audit),
    )

    detached, unreached_at_arrival = Inspections(), Inspections()
    detached.set(root, view)
    record, report = log_arrival._admit_arrival(
        world,
        root,
        registry.ReplicaOf(ALPHA),
        observers,
        seam=make_seam(unreached_at_arrival, Captures(), detached=detached),
    )

    assert (record.corpus_id, report.outcome) == (ALPHA, "validated")
    assert [subject for subject, _ in seen] == [anchors.CorpusSubject(ALPHA)] * 2
    assert [chain_view for _, chain_view in seen] == [view, view]
    assert registered.roots == [root.resolve()] and detached.roots == [root.resolve()]
    assert unreached_at_audit.roots == [] and unreached_at_arrival.roots == []

    import ast

    package = Path(verify.__file__).parent.parent
    allowed_modules = {"world/verify.py", "world/_log/audit.py", "world/_log/arrival.py"}
    elsewhere = sorted(
        path.relative_to(package).as_posix()
        for path in package.rglob("*.py")
        if path.relative_to(package).as_posix() not in allowed_modules
        and "evaluate_log(" in path.read_text(encoding="utf-8")
    )
    assert elsewhere == []
    callers: set[str] = set()
    for rel_mod in sorted(allowed_modules):
        tree = ast.parse((package / rel_mod).read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.FunctionDef) and any(
                isinstance(sub, ast.Call) and isinstance(sub.func, ast.Name) and sub.func.id == "evaluate_log"
                for sub in ast.walk(node)
            ):
                callers.add(f"{rel_mod}:{node.name}")
    assert callers == {
        "world/_log/audit.py:_audit_log",
        "world/_log/audit.py:_restore_root",
        "world/_log/arrival.py:_admit_arrival",
    }

    # --- clause 4: detached mode requires no metadata root ----------------------
    seam = science_root._log_seam()
    bare = tmp_path / "bare"
    bare.mkdir()
    assert seam.inspect_detached(bare) == logmodel.AbsentView()
    assert not science_root.metadata_root_for(bare).exists()

    (tmp_path / "detached").mkdir()
    populated, captured, _digests = populated_root(tmp_path / "detached")
    clean = seam.inspect_detached(populated)
    assert type(clean) is logmodel.WellFormedView
    assert not science_root.metadata_root_for(populated).exists()

    # --- clause 2: the staging leaf is never a foreign-leaf defect --------------
    stage = populated / CHAIN_LEAF / STAGING_LEAF
    stage.write_bytes(b"bytes that are not an entry envelope")
    inert = seam.inspect_detached(populated)
    # Inert: not a defect, not an entry, not pending — and the rest of the view
    # is untouched, which is what "bookkeeping" means here.
    assert inert == clean

    staged_registration = encode_entry(
        clean.tip,
        RegisteredEntry(
            txid="tx-staged",
            intent_digest="sha256:" + "c" * 64,
            consumer_tag="science-corpus-write-v1",
            initial=(("f.txt", state_to_json(cast("Any", captured[0][1]))),),
            final=(("f.txt", state_to_json(cast("Any", captured[0][1]))),),
            fulfills=None,
        ),
    )
    stage.write_bytes(staged_registration)
    carried = seam.inspect_detached(populated)
    # Still well-formed, and now the leaf is read as the evidence it is: the
    # detached rule keeps staged registration evidence in `pending`, which is
    # exactly the state arrival refuses an arrival on.
    assert type(carried) is logmodel.WellFormedView
    assert carried.pending == (("tx-staged", entry_digest(staged_registration)),)

    # The tightening, the other side of the same claim: the exemption is
    # readable, no-follow **regular** files only, so a directory squatting on the
    # reserved name is a foreign leaf after all.
    stage.unlink()
    stage.mkdir()
    occupied = seam.inspect_detached(populated)
    assert type(occupied) is logmodel.MalformedView
    assert (occupied.defect.kind, occupied.defect.subject) == ("foreign-leaf", STAGING_LEAF)
    stage.rmdir()
    assert seam.inspect_detached(populated) == clean

    # --- clause 3: one deterministic first defect -------------------------------
    # One field, not a list: the Science view cannot carry a second defect, so
    # "the first" is the whole of what a caller is ever told.
    assert list(logmodel.MalformedView.__dataclass_fields__) == ["defect"]
    for name in ("zzz-foreign", "aaa-foreign", "mmm-foreign"):
        (populated / CHAIN_LEAF / name).write_bytes(b"")
    damaged = seam.inspect_detached(populated)
    assert type(damaged) is logmodel.MalformedView
    # The lowest offending leaf in sorted-name order — not whichever `readdir`
    # happened to hand back first, and not the last one written. The defect
    # *class* is asserted beside its subject, as the fabricated-chain checks
    # ask of every case.
    assert (damaged.defect.kind, damaged.defect.subject) == ("foreign-leaf", "aaa-foreign")
    assert seam.inspect_detached(populated) == damaged
    (populated / CHAIN_LEAF / "aaa-foreign").unlink()
    next_lowest = seam.inspect_detached(populated)
    assert type(next_lowest) is logmodel.MalformedView
    assert (next_lowest.defect.kind, next_lowest.defect.subject) == ("foreign-leaf", "mmm-foreign")


# --- the engine refusal, in the audit's context -------------------------------


def test_a_chain_record_contradiction_at_audit_refuses_with_no_report(tmp_path, monkeypatch):
    """The `ChainStateInvalid` case, reached through the audit.

    The state being modelled is a live transaction record standing beside an
    empty chain — the engine's own chain/store contradiction, which keeps
    raising rather than returning `AbsentChain`.

    **The engine's decision to raise is injected, deliberately.** Whether that
    disk state produces `ChainStateInvalid` is the engine's own contract,
    certified in `atoms` and outside this module's reach; what is
    Science's to arm is what the audit does with the exception — the seam
    adapter's translation reaching the caller as a refusal to judge,
    outside every precedence, with no `LogReport` produced and the lock
    released. The `TransactionHalted` and `PreconditionRefused` cases are
    injected on the same ground.
    """
    root = corpus_root(tmp_path)
    invalid = ChainStateInvalid("a live transaction record exists without its project chain")

    def raising(backend, project_root, metadata_root, storage):
        raise invalid

    monkeypatch.setattr(science_root, "inspect_chain", raising)

    with pytest.raises(LogEvidenceRefused) as caught:
        science_root.audit_log(
            config_for(tmp_path, root),
            anchors.CorpusSubject(ALPHA),
            root,
            verify.ObserverSet(()),
            actor="alice",
        )

    assert (caught.value.phase, caught.value.engine_error) == ("inspect", "ChainStateInvalid")
    assert caught.value.__cause__ is invalid
    assert _operation_lock_for(root)._holder is None


# --- declarations audited over real chains -----------------------------
#
# The cases above build chain
# *views* and hand them to a stubbed inspection, which is what lets them state
# lock order, precedence and refusal without a disk; the three declarations
# below judge **real directories of canonical entry envelopes** instead, so
# `inspect_chain` itself says whether the fabrication is well formed.


def real_seam() -> log_seam.LogSeam:
    """A seam whose inspection and capture are the production ones.

    The registered slot is wired to the production seam's *detached* inspection:
    registered mode resolves recovery through a metadata root these fabricated
    roots do not have, and both modes share one validation core, so
    the substitution changes nothing the audit reads and buys the engine's own
    verdict over the chain. The locks are the production lookups, as everywhere
    in this module.
    """
    production = science_root._log_seam()
    return log_seam.LogSeam(
        inspect_registered=production.inspect_detached,
        inspect_detached=unreached_detached,
        capture=production.capture,
        read_head=unreached_head,
        absent_state=production.absent_state,
        world_lock=production.world_lock,
        corpus_lock=production.corpus_lock,
        lifecycle_state=lambda _root: "metadata-less",
    )


def real_audit(
    config: registry.WorldConfig,
    subject: anchors.Subject,
    target_root: Path,
    *,
    observers: tuple[verify.ObserverCarrier, ...] = (),
) -> verify.LogReport:
    return log_audit._audit_log(
        config,
        subject,
        target_root,
        verify.ObserverSet(observers),
        actor="alice",
        history=None,
        seam=real_seam(),
    )


def world_config_at(root: Path, world_id: str) -> registry.WorldConfig:
    return registry.WorldConfig(root, world_id, ())


def exported_world_epoch(genesis_digest: str, head_digest: str) -> verify.EpochCarrier:
    """An epoch supplied as an export, holding one world anchor — the only
    eligible carrier for a world subject."""
    members = epoch_members(world_head=head_digest, world_genesis=genesis_digest)
    return verify.EpochCarrier.from_export(members, epoch.packaging_identity_of(members))


def codes_of(report: verify.LogReport) -> list[str]:
    return [finding.code for finding in report.findings]


def test_exported_head_refutes_rewritten_world(tmp_path):
    """A head of the first world exported, the local world subject and genesis then
    rewritten to the second world's, and verification run explicitly selecting the first → refuted
    as removal/replacement. Selecting the second is a *separate-world audit* and never a
    verdict about the first: its artifact is filtered out by the subject, so nothing
    in that report speaks about the world the holder anchored.
    """
    chain = rewritten_world(tmp_path)
    w1_genesis, w1_head = chain.removed[0], chain.anchor
    exported_w1 = verify.ArtifactCarrier.from_bytes(
        anchors.head_artifact_bytes(anchors.HeadArtifact(anchors.WorldSubject(CUT8_WORLD_ID), w1_genesis, w1_head))
    )
    exported_w2 = verify.ArtifactCarrier.from_bytes(
        anchors.head_artifact_bytes(
            anchors.HeadArtifact(anchors.WorldSubject(CUT8_OTHER_WORLD_ID), chain.digests[0], chain.tip)
        )
    )
    assert w1_genesis != chain.digests[0]
    assert registry._load_world_mirror(chain.root) == CUT8_OTHER_WORLD_ID

    about_w1 = real_audit(
        world_config_at(chain.root, CUT8_WORLD_ID),
        anchors.WorldSubject(CUT8_WORLD_ID),
        chain.root,
        observers=(exported_w1,),
    )
    about_w2 = real_audit(
        world_config_at(chain.root, CUT8_OTHER_WORLD_ID),
        anchors.WorldSubject(CUT8_OTHER_WORLD_ID),
        chain.root,
        observers=(exported_w2, exported_w1),
    )

    assert about_w1.outcome == "refuted"
    assert "anchor-genesis-mismatch" in codes_of(about_w1)
    assert [finding.ref for finding in about_w1.findings if finding.code == "anchor-genesis-mismatch"] == [w1_head]

    assert about_w2.outcome == "validated"
    assert len(about_w2.observer_bound) == 1
    assert w1_head not in about_w2.observer_bound[0]
    assert "anchor-genesis-mismatch" not in codes_of(about_w2)


def test_coordinated_truncation_without_exported_holder_is_undetected(tmp_path):
    """The surviving-observer **negative**. World chain, registry records
    and in-root epochs truncated together, with no exported holder → undetected.

    That is asserted rather than assumed: all three in-root
    carriers really were truncated, so the negative is not a partial truncation
    refuting for the wrong reason.

    **The negative is bounded by observer survival, not by the audit being
    blind**, and the arm shows both sides of that bound. The truncated root's
    verdict is compared against an untouched world's — the two agree on outcome
    and findings, which is what *undetected* means — and then the same audit is
    run over the untouched world **with an exported holder supplied**, where it
    answers `validated` over a bound of one. So the audit does reach a verdict
    when a holder survives; here the coordinated truncation left none to reach
    one with. The truncated-root-with-a-holder case is covered elsewhere and is cited, not
    re-declared.
    """
    chain = coordinated_truncation(tmp_path)
    assert not (chain.root / "registry").exists()
    assert not (chain.root / "epochs").exists()
    assert len(chain.removed) == 2
    assert chain.anchor in chain.removed
    assert log_replay.registered_surface_paths(chain.root, "world") == (WORLD_MIRROR,)

    truncated = real_audit(world_config_at(chain.root, CUT8_WORLD_ID), anchors.WorldSubject(CUT8_WORLD_ID), chain.root)
    untouched_chain = settled_world(tmp_path / "untouched")
    untouched = real_audit(
        world_config_at(untouched_chain.root, CUT8_WORLD_ID),
        anchors.WorldSubject(CUT8_WORLD_ID),
        untouched_chain.root,
    )
    with_a_holder = real_audit(
        world_config_at(untouched_chain.root, CUT8_WORLD_ID),
        anchors.WorldSubject(CUT8_WORLD_ID),
        untouched_chain.root,
        observers=(exported_world_epoch(untouched_chain.digests[0], untouched_chain.tip),),
    )

    assert truncated.outcome == "unresolvable"
    assert codes_of(truncated) == ["unanchored"]
    assert truncated.observer_bound == ()
    assert (truncated.outcome, codes_of(truncated)) == (untouched.outcome, codes_of(untouched))

    # The bound: a surviving exported holder is what turns an unresolvable audit
    # into a verdict, so the negative above is the holder's absence and not the
    # audit's silence.
    assert with_a_holder.outcome == "validated"
    assert len(with_a_holder.observer_bound) == 1
    assert "provenance=supplied-export" in with_a_holder.observer_bound[0]


def test_coordinated_truncation_with_one_exported_epoch_refutes(tmp_path):
    """The **same** truncation, with one exported epoch supplied →
    refuted. The bound is the surviving observer, and one is enough."""
    chain = coordinated_truncation(tmp_path)
    assert not (chain.root / "registry").exists()
    assert not (chain.root / "epochs").exists()
    holder = exported_world_epoch(chain.digests[0], chain.anchor)

    report = real_audit(
        world_config_at(chain.root, CUT8_WORLD_ID),
        anchors.WorldSubject(CUT8_WORLD_ID),
        chain.root,
        observers=(holder,),
    )

    assert report.outcome == "refuted"
    assert codes_of(report) == ["anchor-unreachable"]
    assert report.findings[0].ref == chain.anchor
    assert len(report.observer_bound) == 1
    assert "provenance=supplied-export" in report.observer_bound[0]
