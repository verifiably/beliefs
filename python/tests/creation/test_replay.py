from dataclasses import FrozenInstanceError, replace

import pytest

from beliefs import root
from beliefs.creation._model import CorpusOrder, CreationOrder, OrderUnavailable
from beliefs.creation._replay import replay
from beliefs.world.logmodel import (
    GenesisEntryView,
    IntentEntryView,
    RegisteredEntryView,
    SettledEntryView,
    WellFormedView,
)

seam = replace(root.moment_seam(), absent_state=None, is_file=lambda state: isinstance(state, str))


def reg(name, **changes):
    return RegisteredEntryView(
        name, name, tuple((p, a) for p, (a, b) in changes.items()), tuple((p, b) for p, (a, b) in changes.items()), None
    )


def settle(name, committed=True):
    return SettledEntryView("end-" + name, name, name, committed)


def fold(entries, files, baseline=()):
    genesis = GenesisEntryView("g", b"", baseline)
    chain = WellFormedView(genesis, (genesis, *entries), entries[-1].digest if entries else "g", ())
    return replay("c", chain, files, seam)


def test_settlement_indices_and_current_lifetime():
    timeline = fold(
        [
            reg("a", x=(None, "1")),
            IntentEntryView("i", b""),
            reg("b", y=(None, "2"), z=(None, "3")),
            settle("b"),
            settle("a"),
            reg("edit", x=("1", "4")),
            settle("edit"),
            reg("abort", x=("4", None)),
            settle("abort", False),
        ],
        {"x": "4", "y": "2", "z": "3"},
    )
    assert not isinstance(timeline, OrderUnavailable)
    assert timeline.current["y"] is timeline.current["z"]
    assert timeline.current["y"] is not None and timeline.current["x"] is not None
    assert timeline.current["y"].index == 4
    assert timeline.current["x"].index == 5
    assert [event.registration.digest for event in timeline.transitions] == ["b", "a", "edit"]


def test_baseline_delete_recreate_and_address_change():
    timeline = fold(
        [
            reg("old", x=(None, "1")),
            settle("old"),
            reg("drop", x=("1", None)),
            settle("drop"),
            reg("new", x=(None, "1")),
            settle("new"),
            reg("address", a=("A", None), b=(None, "A")),
            settle("address"),
        ],
        {"x": "1", "b": "A", "held": "h"},
        (("held", "h"), ("a", "A")),
    )
    assert not isinstance(timeline, OrderUnavailable)
    assert timeline.current["x"] is not None and timeline.current["b"] is not None
    assert timeline.current["x"].registration.digest == "new"
    assert timeline.current["x"].index == 6
    assert timeline.current["held"] is None and "a" not in timeline.current
    assert timeline.current["b"].deletions == {"a"}


@pytest.mark.parametrize(
    "before,files", [("bad", {"x": "1"}), (None, {}), (None, {"x": "1", "extra": "1"}), (None, {"x": "2"})]
)
def test_disagreement_refuses_all_rows(before, files):
    result = fold([reg("a", x=(before, "1")), settle("a")], files)
    assert isinstance(result, OrderUnavailable) and result.reason == "history-violated" and result.corpus_id == "c"


def test_empty_and_immutable():
    result = fold([], {})
    assert not isinstance(result, OrderUnavailable) and not result.current
    entry = CorpusOrder("c", "g", "g", ())
    order = CreationOrder((entry,))
    assert isinstance(order.corpora[0], CorpusOrder)
    assert order.corpora[0].records == ()
    with pytest.raises(FrozenInstanceError):
        entry.tip = "later"  # pyright: ignore[reportAttributeAccessIssue]
