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
