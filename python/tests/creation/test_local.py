from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace

import pytest
from authority import FULL
from test_after import _unsettle
from test_source_address import A, B

from beliefs import root, stored
from beliefs.corpus import ReadView, _operation_lock_for
from beliefs.creation import CorpusOrder, OrderUnavailable, _observation, capture_local
from beliefs.errors import BuildHold
from beliefs.world.logmodel import WellFormedView


def snapshot(path):
    return {p.relative_to(path): p.read_bytes() for p in path.rglob("*") if p.is_file()}


def success(pair) -> CorpusOrder:
    (entry,) = pair.order.corpora
    assert isinstance(entry, CorpusOrder)
    return entry


def refused(pair, reason):
    (entry,) = pair.order.corpora
    assert isinstance(entry, OrderUnavailable) and (entry.reason, entry.corpus_id) == (reason, pair.view.corpus_id)
    assert entry.detail


def test_frozen_bound_and_one_observation(make_writer, dataset, monkeypatch):
    w = make_writer()
    empty = capture_local(w.read_view)
    assert success(empty).records == ()
    x = dataset()
    commit = w.operations.add(x)
    before = snapshot(w.root)
    counts = []
    inspect = root.log_seam().inspect_detached
    fold = _observation.replay

    def observe(path):
        counts.append("chain")
        return inspect(path)

    def track(*args):
        counts.append("fold")
        return fold(*args)

    monkeypatch.setattr(root, "_LOG_SEAM", replace(root.log_seam(), inspect_detached=observe))
    monkeypatch.setattr(_observation, "replay", track)
    ordinary = w.read_view.captured()
    assert not counts
    pair = capture_local(w.read_view)
    (entry,) = pair.order.corpora
    assert isinstance(entry, CorpusOrder)
    assert snapshot(w.root) == before
    assert pair.view.get(x.id) == ordinary.get(x.id)
    assert entry.records[0].registration == commit.entry_digest
    chain = inspect(w.root)
    assert isinstance(chain, WellFormedView) and (entry.genesis, entry.tip) == (chain.genesis.digest, chain.tip)
    w.operations.delete(x.id)
    assert pair.view.holds(x.id) and not w.read_view.holds(x.id)
    later = w.operations.add(x)
    assert entry.records[0].registration != later.entry_digest
    again = capture_local(pair.view)
    assert again.view is pair.view
    refused(again, "not-bound")
    assert counts == ["chain", "fold"]
    assert success(capture_local(w.read_view)).records[0].registration == later.entry_digest


def test_stale_resolution_despite_matching_files(make_writer, dataset):
    w = make_writer()
    stale = ReadView.opened_at(w.root)
    x = dataset()
    w.operations.add(x)
    pair = capture_local(stale)
    assert [n.id for n in pair.view.iter_stored()] == [x.id]
    assert pair.view.resolve(x.id) is None
    refused(pair, "history-violated")


def test_alias_resolution_is_part_of_binding(make_writer, monkeypatch):
    w = make_writer()
    x = stored.source_node(title="paper", identifiers=A)
    w.operations.add(x)
    y = w.operations.correct_identifier(x.id, B, grounds="checked").record
    good = capture_local(w.read_view)
    assert good.view.resolve(x.id) == y.id and success(good).records[0].origin == "unestablished"
    resolve = w.read_view.resolve
    monkeypatch.setattr(w.read_view, "resolve", lambda ref: None if ref == x.id else resolve(ref))
    refused(capture_local(w.read_view), "history-violated")


def test_guards_span_freeze_and_scan_and_refuse_writers(make_writer, dataset, monkeypatch):
    w = make_writer()
    original = w.read_view.captured
    capture = root.log_seam().capture
    observed = []

    def check():
        with pytest.raises(root._CarrierBusy), root._carrier_guard(w.root):
            pytest.fail("unlocked")
        with ThreadPoolExecutor(max_workers=1) as pool, pytest.raises(BuildHold):
            pool.submit(w.add, dataset()).result(timeout=5)

    def freeze():
        check()
        observed.append("freeze")
        return original()

    def scan(*args):
        check()
        observed.append("scan")
        return capture(*args)

    monkeypatch.setattr(w.read_view, "captured", freeze)
    monkeypatch.setattr(root, "_LOG_SEAM", replace(root.log_seam(), capture=scan))
    assert isinstance(capture_local(w.read_view).order.corpora[0], CorpusOrder)
    assert observed == ["freeze", "scan"]
    w.add(dataset())


def test_contention_and_failed_freeze(make_writer, monkeypatch):
    w = make_writer()
    with _operation_lock_for(w.root).capture():
        refused(capture_local(w.read_view), "capture-contended")
    with root._carrier_guard(w.root):
        refused(capture_local(w.read_view), "capture-contended")

    def fail():
        raise OSError("view failed")

    with monkeypatch.context() as m:
        m.setattr(w.read_view, "captured", fail)
        with pytest.raises(OSError, match="view failed"):
            capture_local(w.read_view)
    assert isinstance(capture_local(w.read_view).order.corpora[0], CorpusOrder)


@pytest.mark.parametrize(
    "reason", ["pending", "chain-absent", "chain-malformed", "history-violated", "lifecycle-unavailable"]
)
def test_damaged_evidence_leaves_records_and_files(make_writer, dataset, reason):
    w = make_writer()
    w.operations.add(dataset())
    chain = root.log_seam().inspect_detached(w.root)
    assert isinstance(chain, WellFormedView)
    directory = w.root / ".#~chain"
    if reason == "pending":
        _unsettle(w.root, chain.tip)
    elif reason == "chain-absent":
        directory.rename(w.root / ".saved")
    elif reason == "chain-malformed":
        next(directory.iterdir()).write_bytes(b"broken")
    elif reason == "lifecycle-unavailable":
        root.metadata_root_for(w.root).rename(w.root.parent / "missing")
    else:
        manifest = w.root / "corpus.yaml"
        manifest.write_bytes(manifest.read_bytes() + b"\n")
    before = snapshot(w.root)
    pair = capture_local(w.read_view)
    assert pair.view.holds(dataset().id)
    refused(pair, reason)
    assert snapshot(w.root) == before


def test_evidence_io_refused_and_bug_escapes(make_writer, monkeypatch):
    w = make_writer()

    def denied(*args):
        raise PermissionError("denied")

    def bug(*args):
        raise RuntimeError("broken")

    for fn in (denied, bug):
        with monkeypatch.context() as m:
            m.setattr(root, "_LOG_SEAM", replace(root.log_seam(), capture=fn))
            if fn is denied:
                refused(capture_local(w.read_view), "chain-unreadable")
            else:
                with pytest.raises(RuntimeError, match="broken"):
                    capture_local(w.read_view)
    assert isinstance(capture_local(w.read_view).order.corpora[0], CorpusOrder)


def test_replica_is_read_without_recovery(make_writer, certified_work, dataset):
    w = make_writer()
    w.operations.add(dataset())
    path = certified_work / "replica"
    root.replicate_root(w.root, path, authority=FULL)
    result = capture_local(ReadView.opened_at(path))
    (row,) = success(result).records
    assert row.origin == "replica-baseline" and row.registration is None


@pytest.mark.parametrize("fault", ["omitted", "bytes", "genesis", "binding"])
def test_incomplete_or_unrelated_evidence(make_writer, dataset, monkeypatch, fault):
    w = make_writer()
    w.operations.add(dataset())
    if fault == "binding":
        from types import SimpleNamespace

        monkeypatch.setattr(
            root,
            "classify_carrier_under_lock",
            lambda *args: SimpleNamespace(state=root.LifecycleState.BINDING_MISMATCHED),
        )
        refused(capture_local(w.read_view), "lifecycle-unavailable")
    elif fault == "genesis":
        chain = root.log_seam().inspect_detached(w.root)
        assert isinstance(chain, WellFormedView)
        broken = replace(chain, genesis=replace(chain.genesis, payload=b"{}"))
        monkeypatch.setattr(root, "_LOG_SEAM", replace(root.log_seam(), inspect_detached=lambda path: broken))
        refused(capture_local(w.read_view), "chain-malformed")
    else:
        original = w.read_view.get(dataset().id)
        changed = original.model_copy(update={"title": "stale"})
        monkeypatch.setattr(w.read_view, "iter_stored", lambda: iter([] if fault == "omitted" else [changed]))
        refused(capture_local(w.read_view), "history-violated")


@pytest.mark.parametrize("alias", ["parent", "symlink"])
def test_root_spelling_does_not_change_order(make_writer, dataset, alias):
    w = make_writer()
    w.operations.add(dataset())
    expected = success(capture_local(w.read_view))
    path = w.root / ".." / w.root.name
    if alias == "symlink":
        path = w.root.parent / "alias"
        path.symlink_to(w.root, target_is_directory=True)
    pair = capture_local(ReadView.opened_at(path))
    assert pair.view.holds(dataset().id)
    assert success(pair) == expected


def test_bounded_scan_keeps_one_tip_and_checks_the_last_file(make_writer, dataset, fields, monkeypatch):
    from errno import EMFILE

    from beliefs.world._log.replay import registered_surface_paths

    w = make_writer()
    w.import_bundle([dataset(i) for i in range(17)], **fields)
    paths = registered_surface_paths(w.root, "corpus")
    capture = root.log_seam().capture
    expected = success(capture_local(w.read_view))
    assert len(expected.records) == 18
    seen = []

    def limited(path, batch):
        with pytest.raises(root._CarrierBusy), root._carrier_guard(path):
            pytest.fail("metadata lock released between batches")
        if len(batch) > 8:
            raise OSError(EMFILE, "descriptor budget exceeded")
        seen.extend(batch)
        return capture(path, batch)

    monkeypatch.setattr(root, "_LOG_SEAM", replace(root.log_seam(), capture=limited))
    assert success(capture_local(w.read_view)) == expected
    assert tuple(seen) == paths

    last = w.root / paths[-1]
    last.chmod(last.stat().st_mode ^ 0o100)
    refused(capture_local(w.read_view), "history-violated")


def test_late_scan_failure_discards_earlier_rows(make_writer, dataset, fields, monkeypatch):
    w = make_writer()
    w.import_bundle([dataset(i) for i in range(12)], **fields)
    capture = root.log_seam().capture
    calls = []

    def fail_later(path, batch):
        if calls:
            raise PermissionError("unreadable later file")
        calls.append(batch)
        return capture(path, batch)

    with monkeypatch.context() as m:
        m.setattr(root, "_LOG_SEAM", replace(root.log_seam(), capture=fail_later))
        refused(capture_local(w.read_view), "chain-unreadable")
    assert len(success(capture_local(w.read_view)).records) == 13
