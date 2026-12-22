"""Compose opt-in observations with the ordinary capture holds."""

from collections.abc import Callable, Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path

from nodes.core.node import Node

from beliefs import root
from beliefs.corpus import ReadView, _operation_lock_for
from beliefs.errors import BuildContended
from beliefs.world.registry import CorpusManifest

from ._model import CorpusOrder, CreationOrder, OrderCapture, OrderUnavailable, Reason
from ._observation import observe

_Collector = Callable[[str, ReadView, tuple[Node, ...], CorpusManifest | None], CorpusOrder | OrderUnavailable]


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
    path = view._corpus.store.root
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
    return OrderCapture(frozen, CreationOrder((result,)))
