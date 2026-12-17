"""A retry is authorized by the same request and the exact suffix only."""

from dataclasses import replace
from hashlib import sha256

import pytest
from authority import narrowed
from fixtures.base_repin import offline, snapshot
from nodes.core.write_plan import ReplaceOp
from profiles import WITH_BIOLOGY

from beliefs import root
from beliefs.errors import PermitExceeded, ScienceError
from beliefs.identity import v1
from beliefs.world._repin_evidence import images
from beliefs.world.logmodel import IntentEntryView, RegisteredEntryView, SettledEntryView, WellFormedView


def apply(args, data):
    return root.apply_base_repin(**args, request=data, sha256=sha256(data).hexdigest())


def chain(p):
    view = root.log_seam().inspect_detached(p)
    assert isinstance(view, WellFormedView)
    return view


def test_apply_and_lost_reply(certified_work, monkeypatch):
    args = offline(certified_work)
    data = root.prepare_base_repin(**args)
    world = chain(args["world_root"])
    factory = root.durable_executor_factory()
    recovered = []
    original = factory.recover

    def recover(p):
        recovered.append(p)
        original(p)

    monkeypatch.setattr(factory, "recover", recover)
    receipt = apply(args, data)
    before = snapshot(certified_work)
    assert receipt == apply(args, data)
    assert recovered == list(args["corpus_roots"]) * 2
    assert snapshot(certified_work) == before and chain(args["world_root"]) == world
    doc = v1.decode(receipt)
    assert isinstance(doc, dict)
    for row, path in zip(doc["corpora"], args["corpus_roots"], strict=True):
        view = chain(path)
        assert len(view.entries) == 5
        assert row["registration"] == view.entries[-2].digest and row["tip"] == view.tip
        assert row["manifest_sha256"] == sha256((path / "corpus.yaml").read_bytes()).hexdigest()
    with pytest.raises(ScienceError):
        root.prepare_base_repin(**args)


@pytest.mark.parametrize(
    "fault",
    [
        "permit",
        "malformed",
        "world_tip",
        "actor",
        "selector",
        "prefix",
        "missing recovery",
        "pending world",
        "readonly",
    ],
)
def test_before_recovery(certified_work, monkeypatch, fault):
    args = offline(certified_work)
    data = root.prepare_base_repin(**args)
    doc = v1.decode(data)
    assert isinstance(doc, dict)
    if fault == "permit":
        args["authority"] = narrowed()
    if fault == "world_tip":
        doc["world_tip"] = "1" * 64
    if fault == "selector":
        args["write_root"] = certified_work / "b"
    if fault == "prefix":
        doc["corpora"][1]["source_tip"] = "0" * 64
    if fault == "actor":
        doc["actor"] = "other"
    if fault == "pending world":
        view = chain(args["world_root"])
        monkeypatch.setattr(root, "_inspect_detached", lambda p: replace(view, pending=(("tx", "pending"),)))
    if fault == "readonly":
        original = root.classify_carrier_under_lock

        def classify(*a):
            return replace(original(*a), state=root.LifecycleState.READ_ONLY_SERVICEABLE)

        monkeypatch.setattr(root, "classify_carrier_under_lock", classify)
    monkeypatch.setattr(
        root.durable_executor_factory(),
        "recover",
        None if fault == "missing recovery" else lambda p: pytest.fail("early recovery"),
    )
    before = snapshot(certified_work)
    with pytest.raises(PermitExceeded if fault == "permit" else ScienceError):
        apply(args, v1.encode(doc) + (b"\n" if fault == "malformed" else b""))
    assert snapshot(certified_work) == before


@pytest.mark.parametrize("fault", ["hidden", "profile", "source", "target", "wrong state", "suffix"])
def test_last_corpus_refuses_before_submission(certified_work, monkeypatch, fault):
    args = offline(certified_work)
    data = root.prepare_base_repin(**args)
    b = certified_work / "b"
    if fault == "hidden":
        (b / ".private").mkdir()
        (b / ".private/bad.md").write_text("bad")
    if fault == "profile":
        args["write_profile"] = WITH_BIOLOGY
    if fault == "wrong state":
        doc = v1.decode(data)
        assert isinstance(doc, dict)
        doc["corpora"][-1]["after_state"] = "0" * 64
        data = v1.encode(doc)
    path = b / "corpus.yaml"
    if fault in ("target", "source", "suffix"):
        old = path.read_bytes()
        new = images(old, path).after if fault == "target" else old
        if fault != "suffix":
            new = b"# comment\n" + new
        root.durable_executor_factory()(b).execute([ReplaceOp("corpus.yaml", new, sha256(old).hexdigest())])
    monkeypatch.setattr(root.DurableExecutor, "execute", lambda *a: pytest.fail("submitted too early"))
    with pytest.raises(ScienceError):
        apply(args, data)


def test_suffix_refusal(certified_work):
    from beliefs.world._base_repin import suffix

    args = offline(certified_work, ids=("a",))
    data = root.prepare_base_repin(**args)
    p = args["write_root"]
    prefix = chain(p)
    pair = images((p / "corpus.yaml").read_bytes(), p)
    apply(args, data)
    view = chain(p)
    r, s = view.entries[-2:]
    assert isinstance(r, RegisteredEntryView) and isinstance(s, SettledEntryView)
    rollback = replace(s, committed=False)

    def check(entries, **kw):
        return suffix(
            replace(view, entries=prefix.entries + entries, **kw),
            prefix.tip,
            pair,
            root.CONSUMER_TAG,
            root.write_intent_digest,
            root._state_facts,
        )

    assert check((r, rollback)) is None
    assert check((r, rollback, r, s)) == r.digest
    for bad in [
        (r,),
        (IntentEntryView("x", b"bad"), s),
        (r, s, r, s),
        (r, s, r, rollback),
        (r, replace(s, txid="other")),
        (r, replace(s, registration="other")),
    ]:
        with pytest.raises(ScienceError):
            check(bad)
    for changes in [
        {"initial": ()},
        {"final": r.initial},
        {"initial": r.final},
        {"consumer_tag": "other"},
        {"intent_digest": "other"},
        {"fulfills": "other"},
        {"final": (("wrong", r.final[0][1]),)},
    ]:
        with pytest.raises(ScienceError):
            check((replace(r, **changes), s))
    with pytest.raises(ScienceError):
        check((), pending=(("tx", "pending"),))


@pytest.mark.parametrize("operation", ["prepare", "apply"])
@pytest.mark.parametrize("profile", [None, object()])
def test_require_compiled_writer_before_holds(certified_work, monkeypatch, operation, profile):
    args = offline(certified_work)
    data = root.prepare_base_repin(**args)
    args["write_profile"] = profile
    before = snapshot(certified_work)
    monkeypatch.setattr(root, "claim_chain", lambda *a: pytest.fail("early claim"))
    monkeypatch.setattr(root.durable_executor_factory(), "recover", lambda p: pytest.fail("early recovery"))
    with pytest.raises(ScienceError, match="compiled write profile"):
        if operation == "prepare":
            root.prepare_base_repin(**args)
        else:
            apply(args, data)
    assert snapshot(certified_work) == before
