"""Interrupt actual registered replacements on certified storage."""

from hashlib import sha256
from shutil import copytree

import pytest
from fixtures.base_repin import frozen, offline, snapshot
from nodes.core.errors import ExecutionError
from test_corpus_repin import ManifestFaultBackend, chain

from beliefs import root
from beliefs.errors import ScienceError
from beliefs.world.logmodel import RegisteredEntryView, SettledEntryView


def run(args, data):
    return root.apply_base_repin(**args, request=data, sha256=sha256(data).hexdigest())


@pytest.mark.parametrize("stop", [11, 12, "between", "lost"])
def test_interrupted_apply(certified_work, monkeypatch, stop):
    args = offline(certified_work)
    data = root.prepare_base_repin(**args)
    a, b = args["corpus_roots"]
    initial = {p: chain(p).tip for p in (a, b)}
    with monkeypatch.context() as patch:
        if isinstance(stop, int):
            backend = ManifestFaultBackend(root._PRODUCTION_BACKEND, a / "corpus.yaml", stop=stop)
            patch.setattr(root, "_PRODUCTION_BACKEND", backend)
            before = (a / "corpus.yaml").read_bytes()
            with pytest.raises(ExecutionError):
                run(args, data)
            assert ((a / "corpus.yaml").read_bytes() == before) == (stop == 11)
            assert chain(a).pending
        else:
            execute = root.DurableExecutor.execute

            def interrupt(self, plan):
                execute(self, plan)
                if self.root == (a if stop == "between" else b):
                    raise RuntimeError("lost reply")

            patch.setattr(root.DurableExecutor, "execute", interrupt)
            with pytest.raises(RuntimeError, match="lost reply"):
                run(args, data)
    with pytest.raises(ScienceError):
        root.prepare_base_repin(**args)
    receipt = run(args, data)
    completed = snapshot(certified_work)
    assert run(args, data) == receipt
    assert completed == snapshot(certified_work)
    for p in (a, b):
        view = chain(p)
        assert not view.pending
        entries = view.entries
        begin = next(i for i, e in enumerate(entries) if e.digest == initial[p]) + 1
        pairs = list(zip(entries[begin::2], entries[begin + 1 :: 2], strict=True))
        assert all(
            isinstance(r, RegisteredEntryView)
            and isinstance(s, SettledEntryView)
            and r.digest == s.registration
            and r.txid == s.txid
            for r, s in pairs
        )
        assert [s.committed for _, s in pairs if isinstance(s, SettledEntryView)] == [False] * (len(pairs) - 1) + [True]


def test_backup_readback(certified_work):
    work = certified_work / "original"
    args = offline(work)
    expected = snapshot(work)
    backup = copytree(work, certified_work / "backup")
    run(args, root.prepare_base_repin(**args))
    work.rename(certified_work / "target")
    copytree(backup, work)
    assert snapshot(work) == snapshot(backup) == expected
    assert (
        frozen(
            work,
            """
from beliefs.mount import compile_mount_profile
for p in [work/"a",work/"b"]:
    assert compile_mount_profile(p).compiled_identity==BASE.compiled_identity
print("verified")
""",
        )
        == "verified"
    )


def test_interrupted_publish_on_last_holder(certified_work, monkeypatch):
    import json

    from authority import FULL

    from beliefs.profile import compile_profile, shipped_base_contract, shipped_coordination
    from beliefs.world import _repin_qualification as q

    world_id, token = json.loads(
        frozen(
            certified_work,
            """
import json
from session_doors_fixture import published_source,publish_locally
from beliefs import publish
class Stop(Exception):pass
s=published_source(work)
def interrupt(attempt):
    print(json.dumps([s.config.world_id,attempt.request.event_token]))
    raise Stop
publish._run=interrupt
try:publish_locally(s)
except Stop:pass
""",
        )
    )
    op = certified_work / "ops" / "publish" / token
    assert sorted(p.name for p in op.iterdir()) == ["request.v1", "selection.v1"]
    written = certified_work / "written"
    assert not chain(written).pending
    args = {
        "world_id": world_id,
        "world_root": certified_work / "world",
        "write_root": written,
        "corpus_roots": (certified_work / "alpha", written),
        "available": (),
        "authority": FULL,
        "write_profile": compile_profile(shipped_base_contract(), [], coordination=shipped_coordination(2)),
    }
    before = snapshot(certified_work)
    with pytest.raises(ScienceError, match=token):
        root.prepare_base_repin(**args)
    # Even an otherwise exact request forged by omitting this check cannot pass apply.
    with monkeypatch.context() as patch:
        patch.setattr(q, "check_intents", lambda *a: None)
        data = root.prepare_base_repin(**args)
    with pytest.raises(ScienceError, match=token):
        run(args, data)
    assert before == snapshot(certified_work)


@pytest.mark.parametrize("damage", ["late", "stale", "mixed"])
def test_readback_and_precondition(certified_work, monkeypatch, damage):
    args = offline(certified_work)
    data = root.prepare_base_repin(**args)
    a, b = args["corpus_roots"]
    original = root.DurableExecutor.execute
    calls = []

    def intercept(self, plan):
        calls.append(self.root)
        manifest = a / "corpus.yaml"
        if damage == "stale":
            manifest.write_bytes(b"# stale\n" + manifest.read_bytes())
        original(self, plan)
        if damage == "mixed":
            manifest.write_bytes(b"# changed\n" + manifest.read_bytes())
            raise RuntimeError("interrupt")
        if self.root == b:
            (a / ".extra.md").write_text("drift")

    with monkeypatch.context() as patch:
        patch.setattr(root.DurableExecutor, "execute", intercept)
        with pytest.raises({"mixed": RuntimeError, "stale": ExecutionError, "late": ScienceError}[damage]):
            run(args, data)
    assert calls == ([a, b] if damage == "late" else [a])
    with pytest.raises(ScienceError):
        run(args, data)


def test_world_pending_does_not_recover(certified_work, monkeypatch):
    from nodes.core.write_plan import ReplaceOp

    args = offline(certified_work)
    data = root.prepare_base_repin(**args)
    w = args["world_root"]
    mirror = w / "world.yaml"
    raw = mirror.read_bytes()
    backend = ManifestFaultBackend(root._PRODUCTION_BACKEND, mirror, stop=5)
    with monkeypatch.context() as patch:
        patch.setattr(root, "_PRODUCTION_BACKEND", backend)
        with pytest.raises(ExecutionError):
            root._world_executor_factory()(w).execute([ReplaceOp("world.yaml", raw + b"\n", sha256(raw).hexdigest())])
    assert chain(w).pending
    before = snapshot(certified_work)
    with pytest.raises(ScienceError, match="pending"):
        root.prepare_base_repin(**args)
    with pytest.raises(ScienceError, match="pending"):
        run(args, data)
    assert before == snapshot(certified_work) and chain(w).pending


@pytest.mark.parametrize("fault", ["overlap", "closure"])
def test_standalone_on_last_holder(certified_work, fault):
    from closure_fixtures import make_closure
    from nodes.core.frontmatter import node_from_markdown, node_to_markdown
    from nodes.core.write_plan import CreateOp
    from overlap.records import witness

    from beliefs import runrecord, stored

    args = offline(certified_work)
    b = certified_work / "b"
    if fault == "overlap":
        n = stored.dataset_overlap_node(witness(), title="Stored v7 comparison")
    else:
        _, _, (op,) = runrecord.publication_plan(make_closure())
        n = node_from_markdown(op.content.decode())
        n.facets["run-closure"] = {}
    root.durable_executor_factory()(b).execute([CreateOp(n.id.replace(":", "/") + ".md", node_to_markdown(n).encode())])
    before = snapshot(certified_work)
    with pytest.raises(ScienceError, match="v7 structure|closure"):
        root.prepare_base_repin(**args)
    assert snapshot(certified_work) == before


def test_unadmitted_request_id_refuses_before_settlement(certified_work, monkeypatch):
    from beliefs.identity import v1

    args = offline(certified_work)
    doc = v1.decode(root.prepare_base_repin(**args))
    assert isinstance(doc, dict)
    doc["corpora"][1]["corpus_id"] = "c" * 32
    monkeypatch.setattr(root.durable_executor_factory(), "recover", lambda p: pytest.fail("early recovery"))
    with pytest.raises(ScienceError, match="cover live admissions"):
        run(args, v1.encode(doc))


def test_duplicate_identity_refuses_at_prepare(certified_work):
    from nodes.core.write_plan import ReplaceOp

    args = offline(certified_work)
    a, b = args["corpus_roots"]
    raw = (b / "corpus.yaml").read_bytes()
    root.durable_executor_factory()(b).execute(
        [ReplaceOp("corpus.yaml", (a / "corpus.yaml").read_bytes(), sha256(raw).hexdigest())]
    )
    with pytest.raises(ScienceError, match="one carrier per live admission"):
        root.prepare_base_repin(**args)
