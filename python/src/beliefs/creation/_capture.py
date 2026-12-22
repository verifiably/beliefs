"""Compose opt-in observations with the ordinary capture holds."""

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from pathlib import Path

from nodes.core.node import Node

from beliefs import root
from beliefs.corpus import ReadView, _operation_lock_for
from beliefs.errors import BuildContended
from beliefs.world.epoch import Epoch
from beliefs.world.registry import CorpusManifest, World
from beliefs.world.view import WorldReadView, _open_world_view

from ._model import CorpusOrder, CreationOrder, OrderCapture, OrderUnavailable, Reason
from ._observation import Evidence, finish, observe

_Collector = Callable[[str, ReadView, tuple[Node, ...], CorpusManifest | None], Evidence | OrderUnavailable]


@contextmanager
def _collector(path: Path) -> Iterator[_Collector]:
    """Acquisition can fail before a local freeze supplies its corpus id."""
    with ExitStack() as stack:
        try:
            lifecycle = stack.enter_context(root._carrier_guard(path))
        except (root._CarrierBusy, root._LifecycleUnavailable) as error:
            reason: Reason = "capture-contended" if isinstance(error, root._CarrierBusy) else "lifecycle-unavailable"
            detail = str(error)
            yield lambda cid, *_: OrderUnavailable(reason, cid, detail)
        else:
            yield lambda cid, view, records, manifest: observe(path, cid, lifecycle, view, records, manifest)


def capture_local(view: ReadView) -> OrderCapture[ReadView]:
    """Freeze a live view and read order at that hold. Never rebind a frozen view."""
    if view._capture is not None:
        refusal = OrderUnavailable("not-bound", view.corpus_id, "already frozen without an order bound")
        return OrderCapture(view, CreationOrder((refusal,)))
    path = view._corpus.store.root.resolve()
    with ExitStack() as stack:
        try:
            stack.enter_context(_operation_lock_for(path).capture())
        except BuildContended as error:
            frozen = view.captured()
            result = OrderUnavailable("capture-contended", frozen.corpus_id, str(error))
        else:
            with _collector(path) as collect:
                frozen = view.captured()
                result = collect(frozen.corpus_id, frozen, tuple(frozen.iter_stored()), None)
    return OrderCapture(frozen, CreationOrder((finish(result),)))


def capture_world(world: World, published: Epoch) -> OrderCapture[WorldReadView]:
    """Open once, detached, and keep order only for this epoch's mapped rows."""
    results: dict[str, Evidence | OrderUnavailable] = {}

    @contextmanager
    def carrier(cid: str, path: Path) -> Iterator[Callable[[CorpusManifest, ReadView, tuple[Node, ...]], None]]:
        with _collector(path) as collect:

            def record(manifest: CorpusManifest, view: ReadView, records: tuple[Node, ...]) -> None:
                results[cid] = collect(cid, view, records, manifest)

            yield record

    detached = root.open_world_detached(world.config)
    view = _open_world_view(detached, published, on_damage="refuse", carrier_context=carrier)
    mapped: dict[str, set[tuple[str, str]]] = {}
    for cid, node in view._mapped_records():
        mapped.setdefault(cid, set()).add((node.id, node.uid))
    for cid in view.absent():
        results[cid] = OrderUnavailable("incomplete-view", cid, "no carrier is present for the covered corpus")
    entries = []
    for cid, _ in sorted(published.coverage):
        result = finish(results.pop(cid))
        if isinstance(result, CorpusOrder):
            keys = mapped.get(cid, set())
            rows = tuple(row for row in result.records if (row.record_id, row.uid) in keys)
            if len(rows) != len(keys):
                result = OrderUnavailable("history-violated", cid, "mapped records disagree with captured evidence")
            else:
                result = replace(result, records=rows)
        entries.append(result)
    return OrderCapture(view, CreationOrder(tuple(entries)))
