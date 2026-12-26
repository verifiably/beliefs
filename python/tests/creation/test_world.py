"""Both halves of an order capture must describe the same epoch-mapped records."""

from contextlib import nullcontext
from dataclasses import replace

import pytest
from authority import FULL
from fixtures.world_receipts import hold_shipped
from test_source_address import A, B

from beliefs import root, stored
from beliefs.corpus import _operation_lock_for
from beliefs.creation import CorpusOrder, OrderUnavailable, _observation, capture_world
from beliefs.errors import (
    BuildContended,
    CaptureDrift,
    CorpusStateMalformed,
    WorldIdMismatch,
    WorldReadUnavailable,
    WorldUninitialized,
)
from beliefs.world import epoch, registry
from beliefs.world.view import open_world_view


@pytest.fixture
def publish(certified_work):
    def build(*holders):
        config = registry.WorldConfig(certified_work / "world", "7" * 32, tuple(h.root for h in holders))
        root.init_world_root(config, authority=FULL)
        world = root.open_world(config, authority=FULL)
        for holder in holders:
            world.admit(holder.root, provenance=registry.Fresh())
        published = epoch.build_epoch(
            world, coverage=frozenset(h.corpus_id for h in holders), bindings=hold_shipped(world)
        )
        return world, published

    return build


def by_holder(pair):
    entries = pair.order.corpora
    assert [e.corpus_id for e in entries] == sorted({e.corpus_id for e in entries})
    return {e.corpus_id: e for e in entries}


def refusal(entry) -> str:
    assert isinstance(entry, OrderUnavailable)
    return entry.reason


def rows(entry):
    assert isinstance(entry, CorpusOrder)
    return {row.record_id: row for row in entry.records}


@pytest.mark.parametrize("reverse", [False, True])
def test_mixed_coverage_and_shared_record(make_writer, publish, dataset, monkeypatch, reverse):
    a, b = sorted((make_writer("one"), make_writer("two")), key=lambda w: w.corpus_id, reverse=reverse)
    shared = dataset()
    for w in (a, b):
        w.operations.add(shared.model_copy(deep=True))
    first, second = dataset(3), dataset(2)
    for x in (first, second):
        a.operations.add(x)
    aid, bid = a.corpus_id, b.corpus_id
    world, published = publish(a, b)
    healthy = capture_world(world, published)
    both = by_holder(healthy)
    assert set(both) == {aid, bid}
    left_order, right_order = both[aid], both[bid]
    assert isinstance(left_order, CorpusOrder) and isinstance(right_order, CorpusOrder)
    assert left_order.genesis == right_order.genesis
    left, right = (rows(both[c])[shared.id] for c in (aid, bid))
    assert left.uid == right.uid and left.settlement == right.settlement
    assert left.origin == right.origin == "ordinary" and left.registration != right.registration
    earlier, later = rows(left_order)[first.id], rows(left_order)[second.id]
    assert earlier.origin == later.origin == "ordinary"
    assert earlier.settlement is not None and later.settlement is not None and earlier.settlement < later.settlement
    inspect = root.log_seam().inspect_detached
    for reason in ("capture-contended", "chain-unreadable", "incomplete-view"):
        visited = []

        def read(path, visited=visited):
            visited.append(path)
            if path == b.root:
                raise PermissionError("cannot inspect B")
            return inspect(path)

        if reason == "incomplete-view":
            (b.root / "corpus.yaml").unlink()
        with monkeypatch.context() as m:
            m.setattr(root, "_LOG_SEAM", replace(root.log_seam(), inspect_detached=read))
            with root._carrier_guard(b.root) if reason == "capture-contended" else nullcontext():
                pair = capture_world(world, published)
        assert (b.root in visited) == (reason == "chain-unreadable")
        assert pair.view.holders_of(shared.id) == tuple(sorted((aid, bid)))
        assert pair.view.holders_of(first.id) == (aid,)
        results = by_holder(pair)
        assert results[aid] == both[aid]
        assert refusal(results[bid]) == reason

    with root._carrier_guard(a.root):
        failures = by_holder(capture_world(world, published))
    assert (refusal(failures[aid]), refusal(failures[bid])) == ("capture-contended", "incomplete-view")


def test_one_read_no_default_cost_and_mapped_rows_only(make_writer, publish, dataset, fields, monkeypatch):
    a, b = make_writer("a"), make_writer("empty")
    x = dataset()
    a.import_bundle([x], **fields)
    world, published = publish(a, b)
    drift = dataset(4)
    a.operations.add(drift)
    counts = []
    inspect = root.log_seam().inspect_detached
    replay = _observation.replay

    def read(path):
        counts.append(path)
        return inspect(path)

    def fold(*args):
        counts.append(args[0])
        return replay(*args)

    monkeypatch.setattr(root, "_LOG_SEAM", replace(root.log_seam(), inspect_detached=read))
    monkeypatch.setattr(_observation, "replay", fold)
    ordinary = open_world_view(world, published)
    assert counts == []
    pair = capture_world(root.open_world_detached(world.config), published)
    result = by_holder(pair)
    assert pair.view.stamp == ordinary.stamp and pair.view.drift() == ordinary.drift()
    assert list(pair.view.iter_stored()) == list(ordinary.iter_stored())
    assert not rows(result[b.corpus_id])
    assert rows(result[a.corpus_id])[x.id].origin == "import"
    assert drift.id not in rows(result[a.corpus_id])
    assert len(counts) == 4 and set(counts) == {a.root, b.root, a.corpus_id, b.corpus_id}
    path = a.root / a._relative_path(drift)
    path.write_bytes(path.read_bytes() + b"\n")
    assert refusal(by_holder(capture_world(world, published))[a.corpus_id]) == "history-violated"


def test_ordinary_pair_does_not_widen_after_recreation(make_writer, publish, dataset):
    w = make_writer()
    x = dataset()
    first = w.operations.add(x)
    old = stored.source_node(title="paper", identifiers=A)
    w.operations.add(old)
    new = w.operations.correct_identifier(old.id, B, grounds="checked").record
    world, published = publish(w)
    pair = capture_world(world, published)
    w.operations.delete(x.id)
    later = w.operations.add(x)
    result = rows(pair.order.corpora[0])
    assert result[x.id].registration == first.entry_digest != later.entry_digest
    assert result[new.id].origin == "unestablished"
    assert pair.view.resolve(old.id) == new.id and pair.view.get(x.id).uid == x.uid


def test_world_lock_contention_is_distinct_from_other_errors(make_writer, publish, monkeypatch):
    w = make_writer()
    world, published = publish(w)
    config = world.config
    with root._existing_guard(config.world_root, "world", False), pytest.raises(WorldReadUnavailable) as busy:
        capture_world(world, published)
    assert busy.value.busy and busy.value.args == (f"{config.world_root}: the world is busy",)
    assert not WorldReadUnavailable("busy").busy

    def denied(*args, **kwargs):
        raise PermissionError("denied")

    with monkeypatch.context() as m:
        m.setattr(root, "acquire_existing_project_lock", denied)
        with pytest.raises(WorldReadUnavailable) as failure:
            capture_world(world, published)
        assert not failure.value.busy
    with monkeypatch.context() as m:
        m.setattr(root, "_load_world_mirror", lambda *_: "9" * 32)
        with pytest.raises(WorldIdMismatch):
            capture_world(world, published)
    with monkeypatch.context() as m:
        m.setattr(root, "_inspect_detached", lambda *_: root.AbsentView())
        with pytest.raises(WorldUninitialized):
            capture_world(world, published)


def test_carrier_exclusion_through_drift_check_and_release(make_writer, publish, monkeypatch):
    w = make_writer()
    world, published = publish(w)
    with _operation_lock_for(w.root).capture(), pytest.raises(BuildContended):
        capture_world(world, published)
    original = registry.corpus_state_identity
    visits = []

    def check(path):
        with pytest.raises(root._CarrierBusy), root._carrier_guard(path):
            pytest.fail("metadata lock released early")
        visits.append(path)
        return original(path) if len(visits) == 1 else "changed"

    with monkeypatch.context() as m:
        m.setattr(registry, "corpus_state_identity", check)
        with pytest.raises(CaptureDrift):
            capture_world(world, published)
    assert visits == [w.root, w.root]
    assert isinstance(capture_world(world, published).order.corpora[0], CorpusOrder)
    (w.root / "invalid.md").write_text("not a record")
    with root._carrier_guard(w.root), pytest.raises(CorpusStateMalformed):
        capture_world(world, published)


def test_manifest_changed_after_discovery_and_reader_exclusion(make_writer, publish, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor

    w = make_writer()
    world, published = publish(w)
    cid = w.corpus_id
    original = registry.load_manifest
    calls = []

    def changed(path):
        manifest = original(path)
        if not calls:
            try:
                with root._carrier_guard(path):
                    return manifest
            except root._CarrierBusy:
                calls.append(path)
                with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(BuildContended):
                    pool.submit(capture_world, world, published).result(timeout=5)
                return replace(manifest, corpus_id="a" * 32)
        return manifest

    monkeypatch.setattr(registry, "load_manifest", changed)
    assert refusal(by_holder(capture_world(world, published))[cid]) == "history-violated"
    assert calls == [w.root]


def test_corrupt_lifecycle_is_local_and_releases_lock(make_writer, dataset, publish):
    import sqlite3
    from contextlib import closing

    from beliefs.creation import capture_local

    a, b = make_writer("a"), make_writer("b")
    a.operations.add(dataset())
    b.operations.add(dataset(2))
    world, published = publish(a, b)
    expected = by_holder(capture_world(world, published))
    db = root.metadata_root_for(b.root) / "atoms.db"
    with closing(sqlite3.connect(db)) as connection:
        page = connection.execute("SELECT rootpage FROM sqlite_schema WHERE name='active'").fetchone()[0]
        size = connection.execute("PRAGMA page_size").fetchone()[0]
    # Damage only the active table, leaving the metadata header and lock intact.
    with db.open("r+b") as stream:
        stream.seek((page - 1) * size)
        stream.write(b"\0")
    pair = capture_world(world, published)
    assert pair.view.holders_of(dataset(2).id) == (b.corpus_id,)
    results = by_holder(pair)
    assert results[a.corpus_id] == expected[a.corpus_id]
    assert refusal(results[b.corpus_id]) == "lifecycle-unavailable"
    local = capture_local(b.read_view)
    assert local.view.holds(dataset(2).id)
    assert refusal(local.order.corpora[0]) == "lifecycle-unavailable"


@pytest.mark.parametrize("coordinated", [False, True])
def test_writer_after_observation_cannot_change_rendered_evidence(
    make_writer, publish, dataset, monkeypatch, coordinated
):
    from concurrent.futures import ThreadPoolExecutor

    from beliefs.creation import capture_local

    w = make_writer()
    x = dataset()
    w.operations.add(x)
    world, published = publish(w)

    def read():
        return capture_world(world, published) if coordinated else capture_local(w.read_view)

    before = read()
    render = _observation.node_to_markdown
    writes = []

    def replace_record(node):
        if not writes:
            with ThreadPoolExecutor(max_workers=1) as pool:
                pool.submit(w.operations.delete, x.id).result(timeout=5)
                writes.append(pool.submit(w.operations.add, x).result(timeout=5))
        return render(node)

    with monkeypatch.context() as m:
        m.setattr(_observation, "node_to_markdown", replace_record)
        pair = read()
    assert writes and pair.order == before.order
    assert list(pair.view.iter_stored()) == list(before.view.iter_stored())
    assert rows(capture_local(w.read_view).order.corpora[0])[x.id].registration == writes[0].entry_digest


def test_duplicate_snapshot_path_cannot_hide_bad_bytes(make_writer, publish, dataset, monkeypatch):
    from beliefs.corpus import ReadView

    w = make_writer()
    w.operations.add(dataset())
    world, published = publish(w)
    original = ReadView.iter_stored

    def duplicate(view):
        for node in original(view):
            yield node.model_copy(update={"title": "wrong bytes"})
            yield node

    monkeypatch.setattr(ReadView, "iter_stored", duplicate)
    pair = capture_world(world, published)
    assert refusal(pair.order.corpora[0]) == "history-violated"
