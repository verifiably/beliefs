"""Both sides of the offline boundary use real registered worlds."""

import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
from authority import FULL, narrowed
from fixtures.base_repin import offline, snapshot
from profiles import BASE

from beliefs import root
from beliefs.errors import PermitExceeded, ScienceError
from beliefs.identity import v1
from beliefs.world.logmodel import WellFormedView
from beliefs.world.registry import WorldConfig


def prepare(args):
    return root.prepare_base_repin(**args)


def test_denied():
    with pytest.raises(PermitExceeded):
        prepare(
            {
                "world_id": "bad",
                "world_root": None,
                "corpus_roots": (),
                "write_root": None,
                "write_profile": BASE,
                "available": (),
                "authority": narrowed(),
            }
        )


@pytest.mark.parametrize(
    "fault", ["duplicate", "relative", "missing", "nested", "symlink", "selector", "parent", "metadata"]
)
def test_raw_roots_before_claims(certified_work, monkeypatch, fault):
    args = offline(certified_work)
    a, b = args["corpus_roots"]
    link = certified_work / "link"
    link.symlink_to(b)
    if fault == "selector":
        args["write_root"] = link
    if fault == "metadata":
        m = root.metadata_root_for(b)
        m.rename(certified_work / "original")
        m.symlink_to(certified_work / "original")
    args["corpus_roots"] = (
        a,
        {
            "duplicate": a,
            "relative": Path("a"),
            "missing": certified_work / "gone",
            "nested": a / "n",
            "symlink": link,
            "parent": a / ".." / "b",
        }.get(fault, b),
    )
    if fault == "nested":
        (a / "n").mkdir()
        (a / "n.metadata").mkdir()
    monkeypatch.setattr(root, "claim_chain", lambda *a: pytest.fail("early claim"))
    with pytest.raises((ScienceError, OSError)):
        prepare(args)


def test_repeatable(certified_work, monkeypatch):
    args = offline(certified_work)
    before = snapshot(certified_work)

    def unexpected(*a, **kw):
        pytest.fail("registered read")

    monkeypatch.setattr(root, "read_lifecycle_state", unexpected)
    monkeypatch.setattr(root, "read_chain", unexpected)
    data = prepare(args)
    assert prepare(args | {"corpus_roots": tuple(reversed(args["corpus_roots"]))}) == data
    assert snapshot(certified_work) == before
    doc = v1.decode(data)
    assert isinstance(doc, dict)
    assert doc["write_corpus_id"] == "a" * 32
    assert [r["corpus_id"] for r in doc["corpora"]] == ["a" * 32, "b" * 32]


def reacquire(args):
    for p in args["corpus_roots"]:
        root.claim_chain(p, "write root").release()


@pytest.mark.parametrize("target", ["world", "a", "b"])
@pytest.mark.parametrize("operation", ["prepare", "apply"])
def test_busy_engine(certified_work, target, operation):
    args = offline(certified_work)
    request = prepare(args)
    script = """from pathlib import Path
from beliefs import root
from beliefs.errors import ScienceError
from beliefs.permit import Authority,WritePermit
from beliefs.profile import shipped_base
import sys
work=Path(sys.argv[1])
try:
    import hashlib
    request=bytes.fromhex(sys.argv[3])
    extra={} if sys.argv[2]=="prepare" else dict(request=request,sha256=hashlib.sha256(request).hexdigest())
    getattr(root,sys.argv[2]+"_base_repin")(**extra,world_id="f"*32,world_root=work/"world",corpus_roots=(work/"a",work/"b"),write_root=work/"a",available=(),write_profile=shipped_base(),authority=Authority(WritePermit.full(),"test-actor"))
except ScienceError as e:
    assert "busy" in str(e),str(e)
else:raise AssertionError("busy root accepted")
"""
    lock = root.acquire_existing_project_lock(
        root._PRODUCTION_BACKEND, str(root.metadata_root_for(certified_work / target)), blocking=False
    )
    assert lock is not None
    with lock:
        subprocess.run(
            [sys.executable, "-c", script, str(certified_work), operation, request.hex()],
            timeout=10,
            env={"HOME": str(certified_work), "PATH": "/usr/bin:/bin"},
            check=True,
        )
    reacquire(args)


def test_partial_claim(certified_work):
    args = offline(certified_work)
    claim = root.claim_chain(certified_work / "b", "write root")
    try:
        with pytest.raises(ScienceError):
            prepare(args)
    finally:
        claim.release()
    reacquire(args)


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "unadmitted",
        "depart",
        "retire",
        "mode",
        "hidden",
        "link",
        "added",
        "mirror",
        "nonwritable",
        "bad genesis",
        "moved",
    ],
)
def test_refuse(certified_work, monkeypatch, fault):
    args = offline(certified_work, admit=fault != "unadmitted")
    a, b = args["corpus_roots"]
    w = args["world_root"]
    if fault == "missing":
        args["corpus_roots"] = (a,)
    if fault in ("depart", "retire"):
        world = root.open_world(WorldConfig(w, args["world_id"], (a, b)), authority=FULL)
        getattr(world, fault)("b" * 32)
    if fault == "mode":
        (b / "corpus.yaml").chmod(0o700)
    if fault == "mirror":
        args["world_id"] = "e" * 32
    if fault == "hidden":
        (b / ".private").mkdir()
        (b / ".private/bad.md").write_text("bad")
    if fault == "added":
        (b / "bad.md").write_text("bad")
    if fault == "link":
        (b / "alias").hardlink_to(b / "corpus.yaml")
    if fault == "nonwritable":
        original = root.classify_carrier_under_lock

        def classify(*a):
            return replace(original(*a), state=root.LifecycleState.READ_ONLY_SERVICEABLE)

        monkeypatch.setattr(root, "classify_carrier_under_lock", classify)
    if fault in ("bad genesis", "moved"):
        seam = root.log_seam()
        calls = []

        def inspect(p):
            view = seam.inspect_detached(p)
            assert isinstance(view, WellFormedView)
            if p == a:
                calls.append(p)
                if fault == "bad genesis":
                    return replace(view, genesis=replace(view.genesis, payload=b"bad"))
                if len(calls) > 1:
                    return replace(view, tip="6" * 64)
            return view

        monkeypatch.setattr(root, "_LOG_SEAM", replace(seam, inspect_detached=inspect))
    before = snapshot(certified_work)
    with pytest.raises((ScienceError, ValueError)):
        prepare(args)
    assert snapshot(certified_work) == before
    reacquire(args)


def test_pending_world_unchanged(certified_work, monkeypatch):
    args = offline(certified_work)
    before = snapshot(certified_work)
    inspect = root._inspect_detached

    def pending(p):
        view = inspect(p)
        assert isinstance(view, WellFormedView)
        return replace(view, pending=(("tx", "digest"),))

    monkeypatch.setattr(root, "_inspect_detached", pending)
    with pytest.raises(ScienceError, match="pending"):
        prepare(args)
    assert snapshot(certified_work) == before
    reacquire(args)


def test_coherent_capture_exhaustion(certified_work, monkeypatch):
    args = offline(certified_work)
    seam = root.log_seam()

    def exhausted(p, paths):
        if p == args["write_root"]:
            raise OSError(24, "Too many open files")
        return seam.capture(p, paths)

    monkeypatch.setattr(root, "_LOG_SEAM", replace(seam, capture=exhausted))
    with pytest.raises(ScienceError, match="Too many open files"):
        prepare(args)
    reacquire(args)
