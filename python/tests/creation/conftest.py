"""Disposable managed writers and classification of their actual chains."""

import pytest
from authority import FULL
from profiles import BASE, pins_for

from beliefs import root, stored
from beliefs.world._log.replay import registered_surface_paths


@pytest.fixture
def make_writer(certified_work):
    def make(name="corpus", profile=BASE):
        path = certified_work / name
        root.init_corpus_root(path, authority=FULL)
        writer = root.open_corpus(path, authority=FULL, profile=profile)
        writer.adopt_manifest(profile=pins_for(profile))
        return writer

    return make


@pytest.fixture
def dataset():
    def build(number=1):
        return stored.dataset_node(title=str(number), resources=[{"name": "matrix", "digest": f"sha256:{number:064x}"}])

    return build


@pytest.fixture
def fields():
    return {
        "observer": "observer",
        "instrument": "instrument",
        "opened_at": "2026-09-03T10:00:00Z",
        "closed_at": "2026-09-03T10:00:01Z",
    }


@pytest.fixture
def classify():
    from beliefs.creation._origins import classify_records
    from beliefs.creation._replay import Timeline, replay
    from beliefs.world.anchors import parse_corpus_genesis
    from beliefs.world.logmodel import WellFormedView

    def read(writer, transform=lambda t: t, lifecycle=None):
        path = writer.root
        chain = root.log_seam().inspect_detached(path)
        assert isinstance(chain, WellFormedView)
        files = dict(root.log_seam().capture(path, registered_surface_paths(path, "corpus")))
        timeline = replay(writer.corpus_id, chain, files, root.moment_seam())
        assert isinstance(timeline, Timeline)
        nodes = {writer._relative_path(n): n for n in writer.read_view.iter_stored()}
        rows = classify_records(
            writer.corpus_id,
            transform(timeline),
            nodes,
            lifecycle or root.log_seam().lifecycle_state(path),
            parse_corpus_genesis(chain.genesis.payload) is not None,
        )
        assert [r.record_id for r in rows] == sorted(n.id for n in nodes.values())
        return {r.record_id: r for r in rows}

    return read
