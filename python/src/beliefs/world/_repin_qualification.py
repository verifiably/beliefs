"""Private, offline checks shared by preparation, recovery and actual readback."""

import stat
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from nodes.core.node import Node
from nodes.core.paths import is_portable_relative_path
from nodes.core.snapshot import CorpusFile, iter_corpus_files

from beliefs import runrecord, stored
from beliefs.audit import audit_corpus
from beliefs.contract import DomainContract
from beliefs.corpus import ReadView, coordination_history
from beliefs.errors import RepinRefused
from beliefs.evidence import NO_EVIDENCE
from beliefs.identity import v1
from beliefs.intents.publish import PublishIntent
from beliefs.intents.shapes import Unrecognized, decode_intent
from beliefs.mount import compile_mount_profile
from beliefs.profile import ProfileSpec
from beliefs.world import live
from beliefs.world._log.replay import registered_surface_paths
from beliefs.world._repin_evidence import Images, Row
from beliefs.world.logmodel import EntryView, IntentEntryView, RegisteredEntryView, SettledEntryView
from beliefs.world.registry import corpus_state_identity

SCRATCH = Path("/tmp")
StateFacts = Callable[[object], tuple[tuple[str, str], ...]]


@dataclass(frozen=True)
class Holder:
    root: Path
    profile: ProfileSpec
    nodes: tuple[Node, ...]
    row: Row


def check_intents(cid: str, entries: tuple[EntryView, ...]) -> None:
    committed = {e.registration for e in entries if isinstance(e, SettledEntryView) and e.committed}
    fulfilled = {e.fulfills for e in entries if isinstance(e, RegisteredEntryView) and e.digest in committed}
    outstanding = []
    for e in entries:
        if not isinstance(e, IntentEntryView):
            continue
        try:
            intent = decode_intent(e.digest, e.payload)
        except Exception as exc:
            raise RepinRefused(f"{cid}: intent {e.digest}: {exc}") from exc
        if isinstance(intent, Unrecognized):
            raise RepinRefused(f"{cid}: intent {e.digest}: {intent}")
        if isinstance(intent.value, PublishIntent) and e.digest not in fulfilled:
            outstanding.append(intent.value.event_token)
    if outstanding:
        raise RepinRefused(f"{cid}: unfinished publication: {sorted(outstanding)}")


def check_record(node: Node) -> None:
    facet = node.facets.get(stored.RETRACTION_FACET)
    target = facet.get("target") if isinstance(facet, dict) else None
    if (
        node.kind == "dataset-overlap"
        or "dataset-overlap" in node.facets
        or any(
            r.predicate == "compares-dataset" or (r.predicate == "retracts" and r.target.startswith("dataset-overlap:"))
            for r in node.relations
        )
        or (
            isinstance(target, dict)
            and target.get("arm") == "node"
            and any(str(target.get(key)).startswith("dataset-overlap:") for key in ("ref", "resolved"))
        )
    ):
        raise RepinRefused(f"{node.id}: v7 structure in v6 predecessor")
    if node.kind == "run" and stored.RUN_CLOSURE_FACET in node.facets:
        runrecord.decode_run_closure(node)


def _check_layout(root: Path, directory: Path) -> None:
    for path in directory.iterdir():
        info = path.lstat()
        if stat.S_ISLNK(info.st_mode):
            raise RepinRefused(f"{path}: linked input")
        if stat.S_ISDIR(info.st_mode):
            if path != root / ".nodes-index":
                _check_layout(root, path)
        elif path.name.endswith(".md") and (
            not stat.S_ISREG(info.st_mode)
            or info.st_nlink != 1
            or not is_portable_relative_path(path.relative_to(root).as_posix())
        ):
            raise RepinRefused(f"{path}: unsafe record")


def check_bytes(path: Path, data: bytes, facts: tuple[tuple[str, str], ...]) -> None:
    info = path.lstat()
    if (
        not stat.S_ISREG(info.st_mode)
        or info.st_nlink != 1
        or dict(facts)
        != {
            "kind": "file",
            "mode": oct(stat.S_IMODE(info.st_mode)),
            "byte_len": str(len(data)),
            "content_hash": sha256(data).hexdigest(),
        }
    ):
        raise RepinRefused(f"{path}: captured file changed")


def records(root: Path, disk: dict[str, object], facts: StateFacts) -> list[CorpusFile]:
    _check_layout(root, root)
    files = iter_corpus_files(root)
    paths = {f.path for f in files} | {"corpus.yaml"}
    if len(paths) != len(files) + 1 or paths != disk.keys() or paths != set(registered_surface_paths(root, "corpus")):
        raise RepinRefused(f"{root}: record inventory disagrees with registered surface")
    for f in files:
        check_bytes(root / f.path, f.data, facts(disk[f.path]))
    return files


def directory_ids(path: Path) -> list[tuple[int, int]]:
    if not path.is_absolute() or ".." in path.parts:
        raise RepinRefused(f"{path}: unsafe directory path")
    ids = []
    for part in (*reversed(path.parents), path):
        info = part.lstat()
        if not stat.S_ISDIR(info.st_mode):
            raise RepinRefused(f"{part}: directory required without links")
        ids.append((info.st_dev, info.st_ino))
    return ids


def _validate(root: Path, count: int, available: tuple[DomainContract, ...], writer: ProfileSpec | None):
    profile = compile_mount_profile(root, available=available)
    if writer is not None and (
        profile.compiled_identity != writer.compiled_identity
        or profile.activated_contracts != writer.activated_contracts
    ):
        raise RepinRefused(f"{root}: write profile differs")
    view = ReadView.opened_at(root)
    nodes = tuple(view.iter_stored())
    if len(nodes) != count or len({n.id for n in nodes}) != count or len({n.uid for n in nodes}) != count:
        raise RepinRefused(f"{root}: inconsistent record count, IDs or UIDs")
    for node in nodes:
        check_record(node)
        if view.get(node.id).uid != node.uid:
            raise RepinRefused(f"{node.id}: inconsistent uid")
    missing = set()
    for finding in audit_corpus(view, evidence=NO_EVIDENCE, profile=profile):
        if (
            finding.severity != "warning"
            or finding.code != "register-missing"
            or finding.detail not in profile.activated_contracts
        ):
            raise RepinRefused(f"{root}: {finding}")
        missing.add(finding.detail)
    return profile, nodes, sorted(missing)


def qualify(
    root: Path,
    pair: Images,
    files: list[CorpusFile],
    tip: str,
    managed: tuple[Path, ...],
    available: tuple[DomainContract, ...],
    writer: ProfileSpec | None,
    *,
    readback: bool = False,
) -> Holder:
    parents = directory_ids(SCRATCH)
    if any(directory_ids(p)[-1] in parents for p in managed):
        raise RepinRefused(f"{root}: scratch overlaps managed storage")
    with TemporaryDirectory(dir=SCRATCH) as private:
        stage = Path(private)
        for f in files:
            if not is_portable_relative_path(f.path):
                raise RepinRefused(f"unsafe path {f.path}")
            target = stage / f.path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(f.data)
        manifest = stage / "corpus.yaml"
        manifest.write_bytes(pair.before)
        before = corpus_state_identity(stage)
        manifest.write_bytes(pair.after)
        after = corpus_state_identity(stage)
        if readback and corpus_state_identity(root) != after:
            raise RepinRefused(f"{root}: target state differs")
        profile, nodes, missing = _validate(root if readback else stage, len(files), available, writer)
    row = Row(
        corpus_id=pair.current.corpus_id,
        source_tip=tip,
        before_sha256=sha256(pair.before).hexdigest(),
        after_sha256=sha256(pair.after).hexdigest(),
        before_state=before,
        after_state=after,
        profile=profile.compiled_identity,
        records=len(nodes),
        files_sha256=sha256(v1.encode([[f.path, f.sha256] for f in files])).hexdigest(),
        missing_registers=missing,
    )
    return Holder(root, profile, nodes, row)


def check_set(holders: list[Holder]) -> None:
    captured = {h.row["corpus_id"]: h.nodes for h in holders}
    live._address_map(captured, {h.row["corpus_id"]: h.row["after_state"] for h in holders})
    live._require_unmapped_uids_unique(captured)
    history = coordination_history((h.root, h.profile, h.nodes) for h in holders)
    if history.defects:
        raise RepinRefused(f"coordination history: {history.defects}")
