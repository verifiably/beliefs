"""Bind a detached corpus history to the exact records and manifest in a capture."""

from pathlib import Path

from nodes.core.frontmatter import node_to_markdown
from nodes.core.node import Node

from beliefs import root
from beliefs.corpus import ReadView
from beliefs.errors import LogEvidenceRefused, ManifestMalformed
from beliefs.world.anchors import parse_corpus_genesis
from beliefs.world.logmodel import AbsentView, MalformedView
from beliefs.world.registry import CorpusManifest, _decode_manifest
from beliefs.world.verify import CORPUS_MANIFEST, registered_surface_paths

from ._model import CorpusOrder, OrderUnavailable
from ._origins import classify_records
from ._replay import replay


def observe(
    path: Path,
    corpus_id: str,
    lifecycle: str,
    view: ReadView,
    records: tuple[Node, ...],
    manifest: CorpusManifest | None,
) -> CorpusOrder | OrderUnavailable:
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
        files = dict(log.capture(path, registered_surface_paths(path, "corpus")))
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
        if not seam.file_matches(files.get(key), node_to_markdown(node).encode()):
            return OrderUnavailable("history-violated", corpus_id, f"{key}: captured bytes disagree")
        if any(view.resolve(ref) != node.id for ref in (node.id, *node.deprecated_ids)):
            return OrderUnavailable("history-violated", corpus_id, f"{key}: captured address disagreement")
        nodes[key] = node
    if files.keys() - {CORPUS_MANIFEST} != nodes.keys():
        return OrderUnavailable("history-violated", corpus_id, "captured record set disagrees with disk")
    rows = classify_records(corpus_id, timeline, nodes, lifecycle, fork)
    return CorpusOrder(corpus_id, chain.genesis.digest, chain.tip, rows)
