"""Values retained after the capture holds have been released."""

from dataclasses import dataclass
from typing import Generic, Literal, TypeVar

Origin = Literal[
    "ordinary", "import", "move", "consolidation", "publication", "fork-baseline", "replica-baseline", "unestablished"
]
Reason = Literal[
    "not-bound",
    "capture-contended",
    "incomplete-view",
    "lifecycle-unavailable",
    "chain-absent",
    "chain-malformed",
    "chain-unreadable",
    "pending",
    "history-violated",
]
T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class RecordCreation:
    record_id: str
    uid: str
    registration: str | None
    settlement: int | None
    origin: Origin


@dataclass(frozen=True, slots=True)
class CorpusOrder:
    corpus_id: str
    genesis: str
    tip: str
    records: tuple[RecordCreation, ...]


@dataclass(frozen=True, slots=True)
class OrderUnavailable:
    reason: Reason
    corpus_id: str
    detail: str


@dataclass(frozen=True, slots=True)
class CreationOrder:
    corpora: tuple[CorpusOrder | OrderUnavailable, ...]


@dataclass(frozen=True, slots=True)
class OrderCapture(Generic[T]):
    view: T
    order: CreationOrder
