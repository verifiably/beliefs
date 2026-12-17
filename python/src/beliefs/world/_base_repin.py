"""Observations under the offline holds owned by beliefs.root."""

import os
import stat
import sys
from dataclasses import dataclass
from pathlib import Path

from beliefs.contract import DomainContract
from beliefs.errors import RepinRefused
from beliefs.profile import ProfileSpec
from beliefs.world import _repin_qualification as q
from beliefs.world import registry, verify
from beliefs.world._repin_evidence import Images, images, request_bytes
from beliefs.world.anchors import parse_corpus_genesis
from beliefs.world.logmodel import WellFormedView


def check_paths(roots: tuple[Path, ...], write_root: Path, managed: tuple[Path, ...]) -> None:
    if roots.count(write_root) != 1:
        raise RepinRefused("select exactly one write root")
    paths = [q.directory_ids(p) for p in managed]
    for i, ids in enumerate(paths):
        if any(ids[-1] in other for j, other in enumerate(paths) if j != i):
            raise RepinRefused(f"{managed[i]}: overlapping managed roots")


def _read(path: Path) -> bytes:
    with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK), "rb") as stream:
        info = os.fstat(stream.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise RepinRefused(f"{path}: expected one regular manifest")
        return stream.read()


@dataclass(frozen=True)
class Observation:
    holder: q.Holder
    pair: Images
    chain: WellFormedView


@dataclass(frozen=True)
class Offline:
    config: registry.WorldConfig
    managed: tuple[Path, ...]
    write_root: Path
    available: tuple[DomainContract, ...]
    writer: ProfileSpec
    log: verify.LogSeam
    world_tip: str

    def disk(self, path: Path, chain: WellFormedView, kind: verify.RootKind) -> dict[str, object]:
        if chain.pending:
            raise RepinRefused(f"{path}: pending registration")
        disk = self.log.capture(path, verify.registered_surface_paths(path, kind))
        result = verify.replay(chain, disk, self.log.absent_state, None, state_facts=self.log.state_facts)
        if result.refuted:
            raise RepinRefused(f"{path}: replay disagreements: {result.disagreements}")
        for finding in result.findings:
            print(f"{path}: replay: {finding}", file=sys.stderr)
        return dict(disk)

    def world(self) -> dict[str, registry.AdmissionRecord]:
        path = self.config.world_root
        chain = self.log.inspect_detached(path)
        if not isinstance(chain, WellFormedView) or chain.tip != self.world_tip:
            raise RepinRefused(f"{path}: world chain changed")
        self.disk(path, chain, "world")
        view = registry._scan_registry(path)
        live = registry._live_corpus_ids(view)
        admissions = {r.corpus_id: r for r in view.admissions}
        if len(admissions) != len(view.admissions) or not live or len(live) != len(self.config.corpus_roots):
            raise RepinRefused(f"{path}: duplicate admission or incomplete live coverage")
        return {cid: admissions[cid] for cid in live}

    def chain(self, path: Path) -> WellFormedView:
        chain = self.log.inspect_detached(path)
        if not isinstance(chain, WellFormedView):
            raise RepinRefused(f"{path}: require well-formed corpus chain")
        parse_corpus_genesis(chain.genesis.payload)
        return chain

    def observe(self, path: Path, admissions: dict[str, registry.AdmissionRecord]) -> Observation:
        chain = self.chain(path)
        disk = self.disk(path, chain, "corpus")
        manifest = path / "corpus.yaml"
        raw = _read(manifest)
        pair = images(raw, manifest)
        q.check_bytes(manifest, raw, self.log.state_facts(disk["corpus.yaml"]))
        if raw != pair.before:
            raise RepinRefused(f"{path}: expected v6")
        cid = pair.current.corpus_id
        if cid not in admissions or pair.current.forked_from != admissions[cid].manifest.forked_from:
            raise RepinRefused(f"{path}: unexpected admission or fork")
        registry._validate_provenance(pair.current, admissions[cid].provenance)
        if (parse_corpus_genesis(chain.genesis.payload) is None) != (pair.current.forked_from is None):
            raise RepinRefused(f"{path}: inconsistent fork genesis")
        q.check_intents(cid, chain.entries)
        files = q.records(path, disk, self.log.state_facts)
        holder = q.qualify(
            path, pair, files, chain.tip, self.managed, self.available, self.writer if path == self.write_root else None
        )
        return Observation(holder, pair, chain)

    def inspect(self) -> list[Observation]:
        admissions = self.world()
        observed = []
        for path in self.config.corpus_roots:
            try:
                item = self.observe(path, admissions)
            except Exception as exc:
                raise RepinRefused(f"{path}: {exc}") from exc
            observed.append(item)
        if {o.pair.current.corpus_id for o in observed} != admissions.keys():
            raise RepinRefused("require one carrier per live admission")
        q.check_set([o.holder for o in observed])
        return sorted(observed, key=lambda o: o.pair.current.corpus_id)

    def request(self, actor: str, observed: list[Observation]) -> bytes:
        write_id = next(o.pair.current.corpus_id for o in observed if o.holder.root == self.write_root)
        return request_bytes(actor, self.config.world_id, self.world_tip, write_id, [o.holder.row for o in observed])

    def prepare(self, actor: str) -> bytes:
        data = self.request(actor, self.inspect())
        if data != self.request(actor, self.inspect()):
            raise RepinRefused("inputs changed during qualification")
        return data
