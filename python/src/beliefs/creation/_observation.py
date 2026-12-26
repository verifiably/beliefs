"""Bind a detached corpus history to the exact records and manifest in a capture."""

from dataclasses import dataclass
from pathlib import Path

from nodes.core.frontmatter import node_to_markdown
from nodes.core.node import Node

from beliefs import root
from beliefs.corpus import ReadView
from beliefs.errors import LogEvidenceRefused, ManifestMalformed
from beliefs.world._log.replay import CORPUS_MANIFEST, registered_surface_paths
from beliefs.world.anchors import parse_corpus_genesis
from beliefs.world.logmodel import AbsentView, MalformedView
from beliefs.world.registry import CorpusManifest, _decode_manifest

from ._model import CorpusOrder, OrderUnavailable
from ._origins import classify_records
from ._replay import Timeline, replay

# Each call pins one descriptor per identity. These states are compared only
# to the history and bytes at the same path. No identity tokens cross calls.
_CAPTURE_PATHS = 8


@dataclass(frozen=True, slots=True)
class Evidence:
    corpus_id: str
    genesis: str
    tip: str
    lifecycle: str
    fork: bool
    timeline: Timeline
    nodes: dict[str, Node]
    files: dict[str, object]


def finish(observed: Evidence | OrderUnavailable) -> CorpusOrder | OrderUnavailable:
    """Render and classify private snapshots after releasing both holds."""
    if isinstance(observed, OrderUnavailable):
        return observed
    seam = root.moment_seam()
    for key, node in observed.nodes.items():
        if not seam.file_matches(observed.files[key], node_to_markdown(node).encode()):
            return OrderUnavailable("history-violated", observed.corpus_id, f"{key}: captured bytes disagree")
    rows = classify_records(observed.corpus_id, observed.timeline, observed.nodes, observed.lifecycle, observed.fork)
    return CorpusOrder(observed.corpus_id, observed.genesis, observed.tip, rows)


def observe(
    path: Path,
    corpus_id: str,
    lifecycle: str,
    view: ReadView,
    records: tuple[Node, ...],
    manifest: CorpusManifest | None,
) -> Evidence | OrderUnavailable:
    """Caller holds both locks. The world supplies its already loaded manifest."""
    log = root.log_seam()
    try:
        chain = log.inspect_detached(path)
    except (LogEvidenceRefused, OSError) as error:
        return OrderUnavailable("chain-unreadable", corpus_id, str(error))
    if isinstance(chain, AbsentView):
        return OrderUnavailable("chain-absent", corpus_id, f"{path}: no registered chain")
    if isinstance(chain, MalformedView):
        return OrderUnavailable("chain-malformed", corpus_id, str(chain.defect))
    try:
        fork = parse_corpus_genesis(chain.genesis.payload) is not None
    except ValueError as error:
        return OrderUnavailable("chain-malformed", corpus_id, str(error))
    if chain.pending:
        return OrderUnavailable("pending", corpus_id, f"{len(chain.pending)} pending registrations")

    try:
        paths = registered_surface_paths(path, "corpus")
        files: dict[str, object] = {}
        for start in range(0, len(paths), _CAPTURE_PATHS):
            files.update(log.capture(path, paths[start : start + _CAPTURE_PATHS]))
        source = path / CORPUS_MANIFEST
        data = source.read_bytes()
    except (LogEvidenceRefused, OSError) as error:
        return OrderUnavailable("chain-unreadable", corpus_id, str(error))
    seam = root.moment_seam()
    timeline = replay(corpus_id, chain, files, seam)
    if isinstance(timeline, OrderUnavailable):
        return timeline
    try:
        decoded = _decode_manifest(data, source=source)
    except ManifestMalformed as error:
        return OrderUnavailable("history-violated", corpus_id, str(error))
    if (
        decoded.corpus_id != corpus_id
        or (manifest is not None and manifest != decoded)
        or not seam.file_matches(files.get(CORPUS_MANIFEST), data)
    ):
        return OrderUnavailable("history-violated", corpus_id, "manifest disagrees with captured identity or bytes")

    store = view._corpus.store
    nodes = {}
    for node in records:
        key = store.path_for(node.id).relative_to(store.root).as_posix()
        if any(view.resolve(ref) != node.id for ref in (node.id, *node.deprecated_ids)):
            return OrderUnavailable("history-violated", corpus_id, f"{key}: captured address disagreement")
        nodes[key] = node
    if len(nodes) != len(records) or files.keys() - {CORPUS_MANIFEST} != nodes.keys():
        return OrderUnavailable("history-violated", corpus_id, "captured record set disagrees with disk")
    return Evidence(corpus_id, chain.genesis.digest, chain.tip, lifecycle, fork, timeline, nodes, files)
