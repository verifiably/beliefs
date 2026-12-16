"""Shared test doubles, fixtures, and constants for session-route tests."""

from __future__ import annotations

import threading
from contextlib import contextmanager
from dataclasses import dataclass, field
from hashlib import sha256
from pathlib import Path
from typing import Any

from authority import FULL
from nodes.core.errors import ExecutionError
from nodes.core.frontmatter import node_to_markdown
from nodes.core.write_plan import CreateOp
from profiles import BASE, pins_for
from test_session_writer import DIGEST, make_session

from beliefs import root as science_root
from beliefs.corpus import _operation_lock_for
from beliefs.holdings.acquire import AcquisitionRequest, ResourceRequest
from beliefs.holdings.records import url_locator
from beliefs.holdings.seam import (
    AbsentStateView,
    EnsuredObjectsView,
    FileStateView,
    PathObservedView,
    StoreActSeam,
    StoreOutcomeView,
)
from beliefs.holdings.transport import RetrievalBounds
from beliefs.permit import RequiredCapabilities
from beliefs.root import init_corpus_root, init_store_root, open_corpus
from beliefs.session import open_attended_session, open_ledger_reader
from beliefs.world.logmodel import RegisteredEntryView, WellFormedView
from beliefs.world.registry import WorldConfig

RUNS = RequiredCapabilities.for_kinds({"run", "dataset", "act-report"}, {"run": "run", "act-report": "run"})
HOLDINGS = RequiredCapabilities.for_kinds({"holdings-observation"}, {})
BOTH = RequiredCapabilities.for_kinds({"holdings-observation", "proposition"}, {})
ACQUIRES = RequiredCapabilities.for_kinds(
    {"holdings-observation", "dataset", "act-report"}, {"act-report": "corpus-write"}
)
ACQUIRES_AND_ADDS = RequiredCapabilities.for_kinds(
    {"holdings-observation", "dataset", "act-report", "proposition"}, {"act-report": "corpus-write"}
)
RECHECKS = RequiredCapabilities.for_kinds({"holdings-observation", "act-report"}, {"act-report": "corpus-write"})

STORE_ID = "1" * 32
GENESIS = b'{"domain":"science.store-root.v1","store_id":"' + STORE_ID.encode() + b'"}'
STATE = FileStateView("sha256:" + "a" * 64, 1)


def _state_of(content: bytes) -> FileStateView:
    return FileStateView("sha256:" + sha256(content).hexdigest(), len(content))


class TracingLock:
    """A re-entrant lock that reports attempts blocked by another thread."""

    def __init__(self, on_attempt=None) -> None:
        self._inner = threading.RLock()
        self._holder: int | None = None
        self._depth = 0
        self.attempts: list[tuple[str, str]] = []
        self._on_attempt = on_attempt

    def acquire(self, blocking: bool = True, timeout: float = -1) -> bool:
        name = threading.current_thread().name
        if self._inner.acquire(blocking=False):
            outcome = "owned"
        else:
            outcome = "held-by-another"
        self.attempts.append((name, outcome))
        if self._on_attempt is not None:
            self._on_attempt(name, outcome)
        if outcome == "held-by-another" and not self._inner.acquire(blocking, timeout):
            return False
        self._holder = threading.get_ident()
        self._depth += 1
        return True

    def release(self) -> None:
        self._depth -= 1
        if self._depth == 0:
            self._holder = None
        self._inner.release()

    def __enter__(self):
        self.acquire()
        return self

    def __exit__(self, *exc) -> None:
        self.release()

    def held_by_me(self) -> bool:
        return self._holder == threading.get_ident()


@dataclass
class FakeSeam:
    """A holdings seam over no engine. Each intent is its payload's digest, so two
    intents differ; each store call returns a fresh registration digest, recorded
    in `entries`; `raises`, when set, is raised by every store call instead."""

    root: Path
    lock: TracingLock | None = None
    on_corpus_lock: Any = None
    raises: BaseException | None = None
    reached: list[str] = field(default_factory=list)
    events: list[tuple[object, ...]] = field(default_factory=list)
    published: list[tuple[object, ...]] = field(default_factory=list)
    intents: list[str] = field(default_factory=list)
    entries: list[str] = field(default_factory=list)
    created: set[str] = field(default_factory=set)
    entered: int = 0

    def _touch(self, name: str) -> None:
        if self.lock is not None:
            assert self.lock.held_by_me(), f"{name} entered without the session lock"
        self.reached.append(name)

    def _store(self, name: str, final_states) -> StoreOutcomeView:
        self._touch(name)
        self.events.append((name,))
        if self.raises is not None:
            raise self.raises
        entry = sha256(f"{name}:{len(self.entries)}".encode()).hexdigest()
        self.entries.append(entry)
        return StoreOutcomeView("tx", tuple(final_states), entry)

    def build(self) -> StoreActSeam:
        @contextmanager
        def corpus_lock(root):
            self._touch("corpus_lock")
            with _operation_lock_for(root):
                self.entered += 1
                self.events.append(("corpus_lock-enter", Path(root), self.lock is None or self.lock.held_by_me()))
                if self.on_corpus_lock is not None:
                    self.on_corpus_lock(self.entered)
                yield
                self.events.append(("corpus_lock-exit", Path(root)))

        def append_intent(_root, payload):
            self._touch("append_intent")
            digest = sha256(payload).hexdigest()
            self.intents.append(digest)
            return digest

        def publish_fulfilling(_root, plan, _intent):
            self._touch("publish_fulfilling")
            self.published.append(tuple(plan))
            return "2" * 64

        def read_path(_root, path):
            self._touch("read_path")
            if path.startswith("objects/") and path not in self.created:
                return PathObservedView(AbsentStateView())
            return PathObservedView(STATE)

        def store_write(_root, path, content, _intent):
            return self._store("store_write", ((path, _state_of(content)),))

        def store_delete(_root, path, _intent):
            return self._store("store_delete", ((path, AbsentStateView()),))

        def store_move(_root, source, destination, _intent):
            return self._store("store_move", ((source, AbsentStateView()), (destination, STATE)))

        def store_ensure_objects(_root, objects):
            from beliefs.tree import object_path

            self._touch("store_ensure_objects")
            self.events.append(("store_ensure_objects",))
            if self.raises is not None:
                raise self.raises
            created = []
            for obj in objects:
                path = object_path(obj.digest)
                if path not in self.created:
                    self.created.add(path)
                    created.append(obj.digest)
            return EnsuredObjectsView(tuple(created))

        def store_register_tree(_root, tree, _intent):
            from beliefs.tree import tree_record_bytes, tree_record_path

            return self._store("store_register_tree", ((tree_record_path(tree), _state_of(tree_record_bytes(tree))),))

        def store_genesis(_root):
            self._touch("store_genesis")
            return GENESIS

        return StoreActSeam(
            corpus_lock,
            append_intent,
            publish_fulfilling,
            read_path,
            store_write,
            store_delete,
            store_move,
            store_genesis,
            lambda caught: isinstance(caught, ExecutionError) and caught.applied == 0,
            store_ensure_objects,
            store_register_tree,
        )


def _plan(*nodes) -> tuple[CreateOp, ...]:
    return tuple(CreateOp(f"{n.kind}/{n.id.split(':', 1)[1]}.md", node_to_markdown(n).encode()) for n in nodes)


def _registrations(root: Path) -> list[RegisteredEntryView]:
    view = science_root.log_seam().inspect_detached(root)
    assert type(view) is WellFormedView
    return [entry for entry in view.entries if type(entry) is RegisteredEntryView]


def _registered(root: Path, fulfills: str) -> list[RegisteredEntryView]:
    return [entry for entry in _registrations(root) if entry.fulfills == fulfills]


def _holdings(tmp_path: Path, seam: FakeSeam, scope: RequiredCapabilities = HOLDINGS):
    session, ports = make_session(
        tmp_path, store_root=tmp_path / "store", store_id=STORE_ID, holdings_seam=seam.build()
    )
    session.claim_invocation("A", "hold", DIGEST)
    writer = session.scoped(scope, "A")
    return session, writer, writer.holdings_context(instrument="test"), ports[-1]


def _ledger_acts(session):
    return open_ledger_reader(session.operations_root, session.session_id).acts()


def _acquisition_request():
    return AcquisitionRequest(
        title="t",
        locator="url:https://example.org/dataset",
        resources=(ResourceRequest("a", url_locator("https://example.org/a")),),
        bounds=RetrievalBounds(5.0, 1 << 20, 3),
    )


def _durable_session(certified_work):
    corpus_root, store_root = certified_work / "corpus", certified_work / "store"
    init_corpus_root(corpus_root, authority=FULL)
    open_corpus(corpus_root, authority=FULL, profile=BASE).adopt_manifest(profile=pins_for(BASE))
    init_store_root(store_root, authority=FULL)
    config = WorldConfig(certified_work / "world", "a" * 32, (corpus_root,))
    return open_attended_session(
        config, certified_work / "ops", write_root=corpus_root, profile=BASE, store_root=store_root
    )


def _run_session_port(tmp_path: Path, *, run: bool = True):
    session, ports = make_session(tmp_path, run=run)
    session.claim_invocation("A", "run", DIGEST)
    port = session.scoped(RUNS, "A").operation_port()
    return session, port, ports[-1]
