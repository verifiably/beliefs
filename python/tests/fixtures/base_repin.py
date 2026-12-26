"""Offline transition fixtures with genuine contract identities."""

from dataclasses import replace

from authority import FULL, narrowed
from nodes.core.write_plan import CreateOp
from profiles import BASE, pins_for

from beliefs import root
from beliefs.contract.base import BASE_REPIN
from beliefs.world.registry import CorpusManifest, Fresh, WorldConfig, manifest_bytes


def old_manifest(cid, profile=BASE):
    return manifest_bytes(CorpusManifest(2, cid, replace(pins_for(profile), science_contract=BASE_REPIN[0])))


def offline(work, *, ids=("a", "b"), admit=True, manifest=old_manifest):
    roots = tuple(work / name for name in ids)
    config = WorldConfig(work / "world", "f" * 32, roots)
    root.init_world_root(config, authority=FULL)
    world = root.open_world(config, authority=FULL)
    for p in roots:
        root.init_corpus_root(p, authority=FULL)
        root.durable_executor_factory()(p).execute([CreateOp("corpus.yaml", manifest(p.name * 32))])
        if admit:
            world.admit(p, provenance=Fresh())
    return {
        "world_root": config.world_root,
        "world_id": config.world_id,
        "corpus_roots": roots,
        "write_root": roots[0],
        "write_profile": BASE,
        "available": (),
        "authority": narrowed(families=("lifecycle",)),
    }


def snapshot(work):
    return {p.relative_to(work): (p.stat().st_mode, p.read_bytes()) for p in work.rglob("*") if p.is_file()}


_CAPABILITY_EXIT = 86


def frozen(work, source):
    """Bind the actual frozen contract before importing the writer in a fresh interpreter."""
    import subprocess
    import sys
    import tempfile
    from pathlib import Path

    from atoms.core.errors import CapabilityUnavailable

    home = work / "home"
    home.mkdir(exist_ok=True)
    tests = Path(__file__).resolve().parents[1]
    preamble = f"""
import sys
from pathlib import Path
from atoms.core.errors import CapabilityUnavailable
_work = Path(sys.argv[1])
_tests = Path(sys.argv[2])
_marker = Path(sys.argv[3])
_source = sys.argv[4]
try:
    from beliefs.contract import base, load_base_contract
    old = load_base_contract(_tests / "fixtures/science-v6.yaml")
    base.packaged_base = lambda: old
    from beliefs.profile import shipped_base_contract
    assert "science:" + shipped_base_contract().content_identity == base.BASE_REPIN[0]
    import fixtures.base_repin as _br
    _ns = {{k: v for k, v in vars(_br).items() if not k.startswith("_")}}
    _ns["work"] = _work
    exec(compile(_source, "<frozen>", "exec"), _ns)
except CapabilityUnavailable as exc:
    _marker.write_text(str(exc), encoding="utf-8")
    raise SystemExit({_CAPABILITY_EXIT})
"""
    with tempfile.TemporaryDirectory() as handoff:
        marker = Path(handoff) / "capability-unavailable.txt"
        result = subprocess.run(
            [sys.executable, "-c", preamble, str(work), str(tests), str(marker), source],
            cwd=work,
            env={"PATH": "/usr/bin:/bin", "HOME": str(home), "PYTHONPATH": str(tests)},
            stdout=subprocess.PIPE,
            text=True,
            timeout=90,
            check=False,
        )
        if result.returncode == _CAPABILITY_EXIT and marker.is_file():
            raise CapabilityUnavailable(marker.read_text(encoding="utf-8"))
        result.check_returncode()
        return result.stdout.strip()


def exercise(args):
    from hashlib import sha256

    data = root.prepare_base_repin(**args)
    return root.apply_base_repin(**args, request=data, sha256=sha256(data).hexdigest())


def scientific_profile():
    from domain_facet_fixtures import testing_contract
    from profiles import biology

    from beliefs.profile import compile_profile, shipped_base_contract, shipped_coordination

    docs = (testing_contract(), biology("fixture"))
    return compile_profile(shipped_base_contract(), docs, coordination=shipped_coordination(2)), docs


def scientific_world(work):
    from coordination_fixtures import content_for
    from domain_facet_fixtures import seed
    from nodes.core.node import Node

    from beliefs.coordination import coordination_revision
    from beliefs.corpus import CoordinationResolver
    from fixtures.world_receipts import hold_shipped, publish

    p = work / "a"
    profile, _ = scientific_profile()
    root.init_corpus_root(p, authority=FULL)
    m = root.open_corpus(p, authority=FULL, profile=profile).adopt_manifest(profile=pins_for(profile))
    resolver = CoordinationResolver({p: profile})
    writer = root.open_corpus(p, authority=FULL, profile=profile, coordination_resolver=resolver)
    seed(writer)
    writer.add(Node(id="story:x", kind="story", title="Retained", deprecated_ids=["story:earlier"]))
    first = writer.mint_coordination("project", content=content_for("project"))
    address = coordination_revision(first, shared_view_kinds=()).address
    writer.revise_coordination(
        "project", address, predecessors=(first.uid,), content=content_for("project", name="New")
    )
    cfg = WorldConfig(work / "world", "f" * 32, (p,))
    root.init_world_root(cfg, authority=FULL)
    world = root.open_world(cfg, authority=FULL)
    world.admit(p, provenance=Fresh())
    return publish(world, (m.corpus_id,), hold_shipped(world)).packaging_identity


def scientific_result(work, epoch_id):
    from domain_facet_fixtures import kwargs_for, over_kwargs
    from fixtures_cut3 import only_assessed_key

    from beliefs.belief import Belief
    from beliefs.corpus import ReadView
    from beliefs.evaluation import evaluate_over, gather
    from beliefs.world import open_epoch
    from beliefs.world.registry import corpus_state_identity, load_manifest
    from beliefs.world.view import open_world_view

    p = work / "a"
    view = ReadView.opened_at(p)
    assert view.get("story:earlier").id == "story:x"
    project = [n for n in view.iter_stored() if n.kind == "project"]
    assert len(project) == 2 and any(n.relations for n in project)
    cfg = WorldConfig(work / "world", "f" * 32, (p,))
    world = root.open_world(cfg, authority=FULL)
    published = open_epoch(world, epoch_id)
    profile, _ = scientific_profile()
    fresh = open_world_view(world, published)
    cid = load_manifest(p).corpus_id
    kwargs = over_kwargs(kwargs_for(fresh, profile))
    kwargs["context"] = replace(
        kwargs["context"],
        node_corpus={},
        pins={cid: fresh.captured_manifest(cid).profile},
        producer_snapshot_identity=fresh.producer_snapshot_identity(),
    )
    result = evaluate_over(fresh, "proposition:p", **kwargs)
    assert isinstance(result, Belief), result
    inputs = gather(
        fresh,
        "proposition:p",
        key=only_assessed_key(fresh, "proposition:p", profile=profile),
        observations={},
        context=kwargs["context"],
        profile=profile,
        resolution=kwargs["resolution"],
        binding=kwargs["binding"],
    )
    return {
        "digest": result.belief_input_digest,
        "base": dict(inputs.consulted)["science"],
        "profile": profile.compiled_identity,
        "state": corpus_state_identity(p),
        "ids": sorted([[n.id, n.uid] for n in view.iter_stored()]),
    }
