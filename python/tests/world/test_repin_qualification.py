"""Private construction and exhaustive verification before the first write."""

import tempfile
from hashlib import sha256
from pathlib import Path
from typing import Any, cast

import pytest
from closure_fixtures import make_closure
from fixtures.base_repin import old_manifest
from nodes.core.frontmatter import node_from_markdown, node_to_markdown
from nodes.core.node import Node
from overlap.records import witness
from profiles import BASE, WITH_BIOLOGY, biology
from test_publish_intent import intent

from beliefs import root, runrecord, stored
from beliefs.corpus import Finding
from beliefs.errors import CorpusStateMalformed, MountPinUnresolved, RecordError, RepinRefused, ResolutionRefused
from beliefs.identity import v1
from beliefs.intents.publish import encode_publish_intent
from beliefs.world._log.replay import registered_surface_paths
from beliefs.world._repin_evidence import images
from beliefs.world.logmodel import EntryView, IntentEntryView, RegisteredEntryView, SettledEntryView


def note():
    return Node(id="story:x", kind="story", title="dataset-overlap: prose compares-dataset")


def holder(path, profile=BASE, node=None):
    path.mkdir()
    raw = old_manifest(path.name * 32, profile)
    (path / "corpus.yaml").write_bytes(raw)
    if node:
        (path / "story").mkdir()
        (path / "story/x.md").write_text(node_to_markdown(node))
    return images(raw, path)


def capture(path):
    return dict(root._capture(path, registered_surface_paths(path, "corpus")))


def qualify(path, pair, writer=None, available=()):
    from beliefs.world import _repin_qualification as q

    files = q.records(path, capture(path), root._state_facts)
    return q.qualify(path, pair, files, "a" * 64, (path,), available, writer)


@pytest.mark.parametrize(
    "fault", ["missing", "extra", "content", "mode", "link", "symlink", "unsafe", "hidden", "duplicate", "malformed"]
)
def test_inventory(tmp_path, fault):
    from beliefs.world import _repin_qualification as q

    path = tmp_path / "b"
    pair = holder(path, node=note())
    disk = capture(path)
    p = path / "story/x.md"
    if fault == "missing":
        p.unlink()
    if fault == "extra":
        (path / "another.md").write_text("more")
    if fault == "content":
        p.write_text("bad")
    if fault == "mode":
        p.chmod(0o700)
    if fault == "link":
        (path / "link").hardlink_to(p)
    if fault == "symlink":
        (path / "dir").symlink_to(path)
    if fault == "unsafe":
        (path / "a:b.md").write_text("bad")
    if fault == "hidden":
        (path / ".private").mkdir()
        (path / ".private/bad.md").write_text("bad")
    if fault in {"duplicate", "malformed"}:
        (path / "bad.md").write_text(p.read_text() if fault == "duplicate" else "bad")
        with pytest.raises(CorpusStateMalformed):
            qualify(path, pair)
    else:
        with pytest.raises(RepinRefused):
            q.records(path, disk, root._state_facts)


def test_private_and_mixed(tmp_path, monkeypatch):
    from beliefs.world import _repin_qualification as q

    a, b = tmp_path / "a", tmp_path / "b"
    x = holder(a, WITH_BIOLOGY)
    y = holder(b, node=note())
    with pytest.raises(MountPinUnresolved):
        qualify(a, x)
    docs = (biology("fixture"),)
    with pytest.raises(RepinRefused, match="profile"):
        qualify(b, y, WITH_BIOLOGY, docs)
    writes = []
    write = Path.write_bytes

    def observe(p, data):
        writes.append(p)
        assert tmp_path not in p.parents
        return write(p, data)

    monkeypatch.setattr(Path, "write_bytes", observe)
    for ambient in [a, b, tmp_path / "metadata"]:
        ambient.mkdir(exist_ok=True)
        monkeypatch.setattr(tempfile, "tempdir", str(ambient))
        monkeypatch.setenv("TMPDIR", str(ambient))
        first = qualify(a, x, WITH_BIOLOGY, docs)
        second = qualify(b, y, None, docs)
        q.check_set([first, second])
        assert first.row["records"] == 0 and first.row["missing_registers"] == ["biology"]
        assert second.row["records"] == 1 and second.row["missing_registers"] == []
        assert second.row["before_state"] != second.row["after_state"]
        assert (
            second.row["files_sha256"]
            == sha256(v1.encode([["story/x.md", sha256((b / "story/x.md").read_bytes()).hexdigest()]])).hexdigest()
        )
    assert writes and all(not p.exists() for p in writes)
    monkeypatch.setattr(q, "SCRATCH", b)
    with pytest.raises(RepinRefused):
        qualify(b, y)


@pytest.mark.parametrize(
    "case",
    [
        "kind",
        "valid",
        "facet",
        "compares-dataset",
        "retracts",
        "ref",
        "resolved",
        "bad",
        "null",
        "valid-run",
        "absent",
        "text",
    ],
)
def test_predecessor_and_closures(case):
    from beliefs.world import _repin_qualification as q

    n = note()
    if case == "kind":
        n.kind = "dataset-overlap"
    if case == "valid":
        n = stored.dataset_overlap_node(witness(), title="Overlap")
    if case == "facet":
        n.facets["dataset-overlap"] = {}
    if case in ("compares-dataset", "retracts"):
        n.relations.append(stored.Relation(source=n.id, predicate=case, target="dataset-overlap:x"))
    if case in ("ref", "resolved"):
        n.facets["retraction"] = {"target": {"arm": "node", case: "dataset-overlap:x"}}
    if case in ("bad", "null", "valid-run", "absent"):
        _, _, (op,) = runrecord.publication_plan(make_closure())
        n = node_from_markdown(op.content.decode())
        if case == "absent":
            del n.facets["run-closure"]
        if case in ("bad", "null"):
            cast(dict[str, Any], n.facets)["run-closure"] = None if case == "null" else {}
    if case in ("text", "valid-run", "absent"):
        q.check_record(n)
    else:
        with pytest.raises((RepinRefused, RecordError)):
            q.check_record(n)


def test_cross_holder_conflict(tmp_path, monkeypatch):
    from beliefs.world import _repin_qualification as q

    a, b = tmp_path / "a", tmp_path / "b"
    other = note()
    h = [qualify(a, holder(a, node=other)), qualify(b, holder(b, node=other))]
    with pytest.raises(ResolutionRefused):
        q.check_set(h)
    monkeypatch.setattr(
        q,
        "audit_corpus",
        lambda *a, **kw: (Finding("warning", "register-missing", "corpus.yaml", "unused", "unknown"),),
    )
    with pytest.raises(RepinRefused, match="unused"):
        qualify(a, images((a / "corpus.yaml").read_bytes(), a))


@pytest.mark.parametrize(
    "case",
    [
        "missing",
        "selected",
        "requested",
        "rollback",
        "committed",
        "domain",
        "domainless",
        "garbage",
        "unknown",
        "audit",
    ],
)
def test_last_corpus_intent(case):
    from beliefs.world import _repin_qualification as q

    payload = {
        "domain": b'{"domain":"science.publish-intent.v1"}',
        "domainless": v1.encode({"kind": "publish", "event_token": "x", "actor": "A"}),
        "garbage": b"bad",
        "unknown": b'{"domain":"other"}',
        "audit": v1.encode({"kind": "audit", "event_token": "x", "actor": "A"}),
    }.get(case, encode_publish_intent(intent()))
    entries: list[EntryView] = [IntentEntryView("digest", payload)]
    if case not in ("missing", "selected", "requested", "audit"):
        entries.extend(
            [RegisteredEntryView("r", "t", (), (), "digest"), SettledEntryView("s", "t", "r", case != "rollback")]
        )
    if case in ("audit", "committed"):
        q.check_intents("last", tuple(entries))
    else:
        with pytest.raises(RepinRefused, match="last.*(digest|dddd)"):
            q.check_intents("last", tuple(entries))
