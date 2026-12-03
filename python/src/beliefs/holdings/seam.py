"""Stdlib-only values and callables for the holdings store boundary."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO, TypeAlias

WritePlan: TypeAlias = Sequence[object]


@dataclass(frozen=True)
class FileStateView:
    content_hash: str
    byte_len: int


@dataclass(frozen=True)
class AbsentStateView:
    pass


@dataclass(frozen=True)
class NonRegularStateView:
    kind: str


PathStateView = FileStateView | AbsentStateView | NonRegularStateView


@dataclass(frozen=True)
class PathObservedView:
    state: PathStateView


@dataclass(frozen=True)
class ReadNotAttemptedView:
    reason: str
    lifecycle_state: str | None
    detail: str


@dataclass(frozen=True)
class ReadUnestablishedView:
    reason: str
    detail: str


PathReadView = PathObservedView | ReadNotAttemptedView | ReadUnestablishedView


@dataclass(frozen=True)
class StoreOutcomeView:
    txid: str
    final_states: tuple[tuple[str, PathStateView], ...]
    entry: str
    """The store registration entry's digest, as the engine returned it."""


@dataclass(frozen=True)
class ObjectSource:
    digest: str
    size: int
    open: Callable[[], BinaryIO]


@dataclass(frozen=True)
class EnsuredObjectsView:
    created: tuple[str, ...]


@dataclass(frozen=True)
class StoreActSeam:
    corpus_lock: Callable[[Path], AbstractContextManager[None]]
    append_intent: Callable[[Path, bytes], str]
    publish_fulfilling: Callable[[Path, WritePlan, str], str]
    read_path: Callable[[Path, str], PathReadView]
    store_write: Callable[[Path, str, bytes, str], StoreOutcomeView]
    store_delete: Callable[[Path, str, str], StoreOutcomeView]
    store_move: Callable[[Path, str, str, str], StoreOutcomeView]
    store_genesis: Callable[[Path], bytes]
    store_refusal: Callable[[Exception], bool]
    """`True` for a routine engine refusal of `store_write` — the predicate
    lives in the composition root, which alone may name the engine's own
    exception types."""
    store_create: Callable[[Path, str, bytes, str], StoreOutcomeView]
    """Create-only write of a content-addressed object under `objects/sha256/`."""
    store_ensure_objects: Callable[[Path, tuple[ObjectSource, ...]], EnsuredObjectsView]
    store_register_tree: Callable[[Path, str, str], StoreOutcomeView | None]
