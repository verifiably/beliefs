"""Observations under the offline holds owned by beliefs.root."""

import os
import stat
import sys
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path

from nodes.core.write_plan import ReplaceOp, WritePlan

from beliefs.contract import DomainContract
from beliefs.errors import RepinRefused
from beliefs.profile import ProfileSpec
from beliefs.world import _repin_qualification as q
from beliefs.world import registry
from beliefs.world._log import replay as _log_replay
from beliefs.world._log.seam import LogSeam
from beliefs.world._repin_evidence import Images, Result, Row, images, receipt_bytes, request_bytes
from beliefs.world.anchors import parse_corpus_genesis
from beliefs.world.logmodel import RegisteredEntryView, SettledEntryView, WellFormedView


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


def replacement(pair: Images) -> ReplaceOp:
    return ReplaceOp("corpus.yaml", pair.after, sha256(pair.before).hexdigest())


IntentDigest = Callable[[WritePlan], str]


def suffix(
    chain: WellFormedView, tip: str, pair: Images, tag: str, digest: IntentDigest, facts: q.StateFacts
) -> str | None:
    """Return the committed registration, if any, after the saved source."""
    indices = [i for i, e in enumerate(chain.entries) if e.digest == tip]
    if chain.pending or len(indices) != 1:
        raise RepinRefused("pending or ambiguous chain prefix")
    rest = chain.entries[indices[0] + 1 :]
    if len(rest) % 2:
        raise RepinRefused("unpaired entry after source")
    expected = digest([replacement(pair)])
    committed = None

    def matches(surface: tuple[tuple[str, object], ...], data: bytes) -> bool:
        if len(surface) != 1 or surface[0][0] != "corpus.yaml":
            return False
        state = dict(facts(surface[0][1]))
        return (
            state.get("kind") == "file"
            and state.get("content_hash") == sha256(data).hexdigest()
            and state.get("byte_len") == str(len(data))
        )

    for i in range(0, len(rest), 2):
        r, s = rest[i : i + 2]
        if (
            committed is not None
            or not isinstance(r, RegisteredEntryView)
            or not isinstance(s, SettledEntryView)
            or r.consumer_tag != tag
            or r.fulfills is not None
            or r.intent_digest != expected
            or s.txid != r.txid
            or s.registration != r.digest
            or not matches(r.initial, pair.before)
            or not matches(r.final, pair.after)
        ):
            raise RepinRefused("unexpected chain suffix")
        if s.committed:
            committed = r.digest
    return committed


@dataclass(frozen=True)
class Bound:
    rows: dict[Path, Row]
    tag: str
    digest: IntentDigest


@dataclass(frozen=True)
class Observation:
    holder: q.Holder
    pair: Images
    chain: WellFormedView
    registration: str | None


@dataclass(frozen=True)
class Offline:
    config: registry.WorldConfig
    managed: tuple[Path, ...]
    write_root: Path
    available: tuple[DomainContract, ...]
    writer: ProfileSpec
    log: LogSeam
    world_tip: str

    def disk(self, path: Path, chain: WellFormedView, kind: _log_replay.RootKind) -> dict[str, object]:
        if chain.pending:
            raise RepinRefused(f"{path}: pending registration")
        disk = self.log.capture(path, _log_replay.registered_surface_paths(path, kind))
        result = _log_replay.replay(chain, disk, self.log.absent_state, None, state_facts=self.log.state_facts)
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

    def observe(
        self, path: Path, admissions: dict[str, registry.AdmissionRecord], bound: Bound | None, readback: bool
    ) -> Observation:
        chain = self.chain(path)
        disk = self.disk(path, chain, "corpus")
        manifest = path / "corpus.yaml"
        raw = _read(manifest)
        pair = images(raw, manifest)
        q.check_bytes(manifest, raw, self.log.state_facts(disk["corpus.yaml"]))
        cid = pair.current.corpus_id
        tip = chain.tip
        registration = None
        if bound is not None:
            row = bound.rows[path]
            if row["corpus_id"] != cid:
                raise RepinRefused("settled ID differs from prefix")
            tip = row["source_tip"]
            registration = suffix(chain, tip, pair, bound.tag, bound.digest, self.log.state_facts)
        if raw != (pair.after if registration else pair.before) or (readback and not registration):
            raise RepinRefused("settled pin disagrees with committed replacements")
        if cid not in admissions or pair.current.forked_from != admissions[cid].manifest.forked_from:
            raise RepinRefused(f"{path}: unexpected admission or fork")
        registry._validate_provenance(pair.current, admissions[cid].provenance)
        if (parse_corpus_genesis(chain.genesis.payload) is None) != (pair.current.forked_from is None):
            raise RepinRefused(f"{path}: inconsistent fork genesis")
        q.check_intents(cid, chain.entries)
        files = q.records(path, disk, self.log.state_facts)
        holder = q.qualify(
            path,
            pair,
            files,
            tip,
            self.managed,
            self.available,
            self.writer if path == self.write_root else None,
            readback=readback,
        )
        return Observation(holder, pair, chain, registration)

    def inspect(self, bound: Bound | None = None, *, readback: bool = False) -> list[Observation]:
        admissions = self.world()
        observed = []
        for path in self.config.corpus_roots:
            try:
                item = self.observe(path, admissions, bound, readback)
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

    def bind(self, actor: str, data: bytes, rows: list[Row], tag: str, digest: IntentDigest) -> Bound:
        if self.world().keys() != {r["corpus_id"] for r in rows}:
            raise RepinRefused("request does not cover live admissions")
        by_path = {}
        for path in self.config.corpus_roots:
            entries = {e.digest for e in self.chain(path).entries}
            matches = [row for row in rows if row["source_tip"] in entries]
            if len(matches) != 1:
                raise RepinRefused(f"{path}: missing or ambiguous chain prefix")
            by_path[path] = matches[0]
        if len({r["corpus_id"] for r in by_path.values()}) != len(rows):
            raise RepinRefused("duplicate carrier")
        if (
            request_bytes(actor, self.config.world_id, self.world_tip, by_path[self.write_root]["corpus_id"], rows)
            != data
        ):
            raise RepinRefused("world tip or write selector disagrees")
        return Bound(by_path, tag, digest)

    def settled(self, bound: Bound, actor: str, data: bytes, *, readback: bool = False) -> list[Observation]:
        observed = self.inspect(bound, readback=readback)
        if self.request(actor, observed) != data:
            raise RepinRefused("qualified inputs differ from request")
        return observed

    def recheck(self, items: list[Observation], bound: Bound) -> None:
        admissions = self.world()
        for item in items:
            path = item.holder.root
            current = self.observe(path, admissions, bound, False)
            if current.chain.tip != item.chain.tip or current.holder.row != item.holder.row:
                raise RepinRefused(f"{path}: changed since qualification")

    def receipt(self, bound: Bound, actor: str, data: bytes, digest: str) -> bytes:
        results = []
        for item in self.settled(bound, actor, data, readback=True):
            row = item.holder.row
            if item.registration is None:
                raise RepinRefused("missing commit")
            results.append(
                Result(
                    corpus_id=row["corpus_id"],
                    registration=item.registration,
                    tip=item.chain.tip,
                    state=row["after_state"],
                    manifest_sha256=row["after_sha256"],
                )
            )
        return receipt_bytes(actor, self.config.world_id, digest, results)
