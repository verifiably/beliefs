"""A seal's `standing` and `unsettled`, read from one holdings reduction."""

from __future__ import annotations

from typing import cast

import pytest
from authority import FULL
from test_holdings_seal import (
    MEMBERS,
    _interrupted_seal,
    fetched_log,
    request_for,
    sealing,  # noqa: F401 - the fixture
    tree_location,
    world_over,
)

from beliefs import root as science_root
from beliefs.corpus import ReadView
from beliefs.errors import AcquisitionRefused
from beliefs.holdings.heads import seal_heads
from beliefs.holdings.receipt import derive_holdings
from beliefs.holdings.records import Found
from beliefs.holdings.seal import seal_acquisition
from beliefs.root import init_corpus_root


def _reduced(world, binding, corpus_id):
    seam = science_root._log_seam()
    active, blocked, _ = derive_holdings(
        world, frozenset({corpus_id}), binding, chain_view=seam.inspect_detached, state_facts=seam.state_facts
    )
    return active, blocked


def test_an_interrupted_tree_reads_unsettled_with_no_heads(sealing, certified_work):  # noqa: F811 - the imported fixture
    ctx, store_id, writer, work = sealing
    location = tree_location(store_id, MEMBERS).canonical()
    _interrupted_seal(ctx, writer, request_for(work, MEMBERS, fetched_log(MEMBERS)))
    world, binding = world_over(certified_work, ctx.observer_root)
    active, blocked = _reduced(world, binding, writer.corpus_id)

    standing, unsettled = seal_heads(active, blocked, [ReadView.opened_at(writer.root)], locations=[location])

    assert unsettled == {location}
    assert standing == {location: ()}  # every named location appears, headless ones empty


def test_heads_resolve_in_whichever_view_holds_them(sealing, certified_work):  # noqa: F811 - the imported fixture
    ctx, _store_id, writer, work = sealing
    outcome = seal_acquisition(ctx, writer, request_for(work, MEMBERS, fetched_log(MEMBERS)))
    world, binding = world_over(certified_work, ctx.observer_root)
    active, blocked = _reduced(world, binding, writer.corpus_id)
    other = certified_work / "other"
    init_corpus_root(other, authority=FULL)

    standing, unsettled = seal_heads(active, blocked, [ReadView.opened_at(other), ReadView.opened_at(writer.root)])

    assert unsettled == frozenset()
    written = {entry.subject for entry in outcome.entries[:2]}  # the log and the store-tree location
    assert set(standing) == written
    for location, (head,) in standing.items():
        assert head.location.canonical() == location and isinstance(head.outcome, Found)


def test_locations_narrow_the_answer(sealing, certified_work):  # noqa: F811 - the imported fixture
    ctx, store_id, writer, work = sealing
    seal_acquisition(ctx, writer, request_for(work, MEMBERS, fetched_log(MEMBERS)))
    world, binding = world_over(certified_work, ctx.observer_root)
    active, blocked = _reduced(world, binding, writer.corpus_id)
    location = tree_location(store_id, MEMBERS).canonical()

    standing, _ = seal_heads(active, blocked, [ReadView.opened_at(writer.root)], locations=[location])

    assert list(standing) == [location]


def test_a_head_no_view_holds_refuses(sealing, certified_work):  # noqa: F811 - the imported fixture
    ctx, _store_id, writer, work = sealing
    seal_acquisition(ctx, writer, request_for(work, MEMBERS, fetched_log(MEMBERS)))
    world, binding = world_over(certified_work, ctx.observer_root)
    active, blocked = _reduced(world, binding, writer.corpus_id)
    other = certified_work / "other"
    init_corpus_root(other, authority=FULL)
    head = cast(str, active[0]["head"])

    with pytest.raises(AcquisitionRefused, match=f"holdings-observation:{head}"):
        seal_heads(active, blocked, [ReadView.opened_at(other)])


def test_a_head_observing_another_location_refuses(sealing, certified_work):  # noqa: F811 - the imported fixture
    ctx, _store_id, writer, work = sealing
    seal_acquisition(ctx, writer, request_for(work, MEMBERS, fetched_log(MEMBERS)))
    world, binding = world_over(certified_work, ctx.observer_root)
    active, blocked = _reduced(world, binding, writer.corpus_id)
    first, second = active
    swapped = [{**first, "location": second["location"]}, second]

    with pytest.raises(AcquisitionRefused, match="observes another location"):
        seal_heads(swapped, blocked, [ReadView.opened_at(writer.root)])


class _Disagreeing:
    """A view holding every ref with one fixed node: another corpus's copy that differs."""

    def __init__(self, node):
        self._node = node

    def holds(self, ref: str) -> bool:
        return True

    def get(self, ref: str):
        return self._node


def test_views_that_disagree_on_a_head_refuse(sealing, certified_work):  # noqa: F811 - the imported fixture
    ctx, _store_id, writer, work = sealing
    seal_acquisition(ctx, writer, request_for(work, MEMBERS, fetched_log(MEMBERS)))
    world, binding = world_over(certified_work, ctx.observer_root)
    active, blocked = _reduced(world, binding, writer.corpus_id)
    view = ReadView.opened_at(writer.root)
    other = view.get("holdings-observation:" + cast(str, active[1]["head"]))
    stub = cast(ReadView, _Disagreeing(other))

    with pytest.raises(AcquisitionRefused, match="disagree"):
        seal_heads(active[:1], blocked, [view, stub])
