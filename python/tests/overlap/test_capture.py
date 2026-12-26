"""One selection and late comparison routing over the same frozen records."""

from dataclasses import replace

import pytest
from dataset_fixtures import dataset
from fixtures.world_build import ALPHA, BETA, GAMMA
from fixtures.world_receipts import corpora, hold_shipped, publish, world_over
from fixtures_cut4 import raw_write
from profiles import BASE, WITH_BIOLOGY, pins_for
from test_local_standing import retracts
from test_relation_audit import _seed_raw
from test_world_view import damage

from beliefs import evaluation, stored
from beliefs.belief import AcceptancePolicy, SuppliedContext
from beliefs.closure import RETRACTION_UPHELD
from beliefs.consulted import consulted_contracts
from beliefs.errors import ContractDisagreement, CorpusDamaged, MalformedRecord
from beliefs.lineage import LineageSnapshot
from beliefs.overlap import OverlapInputs, check_overlap_inputs
from beliefs.policy import BELIEF_V1, BELIEF_V1_RULE, PolicyBinding
from beliefs.world.view import WorldReadView, open_world_view

from .records import comparison

PAIR = ((comparison().left, comparison().right),)
OTHER = ((comparison("c", "d").left, comparison("c", "d").right),)


def _discover(view, counts=None):
    world = isinstance(view, WorldReadView)
    profile = WITH_BIOLOGY if world else BASE
    context = SuppliedContext(
        LineageSnapshot((), {}, {}), view.producer_snapshot_identity() if world else "local", {}, {}
    )
    selection = evaluation._AcceptanceSelection(None if counts is None else AcceptancePolicy(counts, "chosen"))
    result = evaluation._discover(
        view,
        "proposition:p",
        context=context,
        binding=PolicyBinding(rule=BELIEF_V1_RULE, implementation=BELIEF_V1.identity),
        profile=profile,
        selection=selection,
    )
    return result, selection.report


def _resolve(d, search=PAIR):
    return evaluation._resolve_overlap(d, search, set())


def _node(pin="a"):
    return stored.dataset_overlap_node(comparison(pin=pin * 64), title="Overlap")


def test_local_capture_freezes_rows_and_endpoints_before_late_reads(tmp_path):
    node = _node()
    view = _seed_raw(tmp_path, node, dataset("a"), dataset("b"))
    d, _ = _discover(view)
    node.relations.clear()
    raw_write(tmp_path, node)
    raw_write(tmp_path, dataset("c").model_copy(update={"id": dataset("a").id}))
    inputs, _, trace = _resolve(d)
    assert inputs.rows[0].accepted_holders == (view.corpus_id,)
    assert inputs.endpoint_holders == {k: (view.corpus_id,) for k in PAIR[0]}
    assert set(trace) == {("dataset-overlap", node.id), *(("dataset", k) for k in PAIR[0])}


@pytest.mark.parametrize("reject", [False, True])
def test_world_asks_once_per_copy_and_keeps_selected_and_endpoint_holders_distinct(tmp_path, reject):
    node = _node()
    a = dataset("a")
    roots = corpora(tmp_path, {ALPHA: (node, a), BETA: (dataset("b"),), GAMMA: (node, a)})
    world = world_over(tmp_path, roots)
    view = open_world_view(world, publish(world, tuple(roots), hold_shipped(world)))
    calls = set()

    def counts(holder, ref):
        assert (holder, ref) not in calls
        calls.add((holder, ref))
        return not reject or holder != ALPHA

    d, report = _discover(view, counts)
    assert calls == {(ALPHA, node.id), (GAMMA, node.id)}
    assert report is not None and report.complete
    assert report.excluded == (((ALPHA, node.id),) if reject else ())
    inputs, _, _ = _resolve(d)
    assert _resolve(d)[0] == inputs
    assert len(inputs.rows) == 1 and inputs.rows[0].accepted_holders == ((GAMMA,) if reject else (ALPHA, GAMMA))
    assert inputs.endpoint_holders == {a.id: (ALPHA, GAMMA), dataset("b").id: (BETA,)}


def test_damage_precedes_routing(tmp_path):
    roots = corpora(tmp_path, {ALPHA: (dataset("a"),), BETA: (_node(),)})
    world = world_over(tmp_path, roots)
    published = publish(world, tuple(roots), hold_shipped(world))
    damage(roots[BETA], "parse-error")
    with pytest.raises(CorpusDamaged):
        _discover(open_world_view(world, published, on_damage="report"))


@pytest.mark.parametrize("fault", ["route", "payload", "endpoint"])
def test_invalid_route_fails_all_searches_but_invalid_values_only_matching_keys(tmp_path, fault):
    node = _node()
    if fault == "route":
        node.relations.pop()
    elif fault == "payload":
        node.facets["dataset-overlap"]["basis"] = "unsupported"
    view = _seed_raw(tmp_path, node, dataset("a"), dataset("c" if fault == "endpoint" else "b"))
    rejected, _ = _discover(view, lambda *_: False)
    assert not _resolve(rejected)[0].rows
    d, _ = _discover(view)
    assert _resolve(d, ())[0] == OverlapInputs((), (), {})
    with pytest.raises(MalformedRecord, match=node.id):
        _resolve(d)
    if fault == "route":
        with pytest.raises(MalformedRecord, match=node.id):
            _resolve(d, OTHER)
    else:
        assert not _resolve(d, OTHER)[0].rows


def test_accepted_copies_cannot_disagree_even_on_an_unrelated_search(tmp_path, monkeypatch):
    node = _node()
    roots = corpora(tmp_path, {ALPHA: (node, dataset("a")), BETA: (node, dataset("b"))})
    world = world_over(tmp_path, roots)
    view = open_world_view(world, publish(world, tuple(roots), hold_shipped(world)))
    # Inject after world open, which separately checks content drift.
    original = WorldReadView._mapped_records

    def copies(self):
        for holder, n in original(self):
            if n.id == node.id and holder == BETA:
                n = n.model_copy(deep=True)
                n.facets["dataset-overlap"]["basis"] = "invalid"
            yield holder, n

    monkeypatch.setattr(WorldReadView, "_mapped_records", copies)
    d, _ = _discover(view)
    with pytest.raises(MalformedRecord, match=node.id):
        _resolve(d, OTHER)
    selected, _ = _discover(view, lambda holder, ref: holder == ALPHA)
    assert _resolve(selected)[0].rows[0].accepted_holders == (ALPHA,)


@pytest.mark.parametrize("standing", ["withdraw", "counter", "reject"])
def test_history_scoped_to_exact_id_including_counters(tmp_path, standing):
    first, second = _node(), _node("c")
    withdrawal = retracts(first, "withdraw")
    counter = retracts(withdrawal, "counter")
    nodes = [first, second, withdrawal, dataset("a"), dataset("b")]
    if standing == "counter":
        nodes.append(counter)
    view = _seed_raw(tmp_path, *nodes)
    d, _ = _discover(view, lambda holder, ref: standing != "reject" or ref != withdrawal.id)
    inputs, history, _ = _resolve(d)
    assert not _resolve(d, OTHER)[1].found
    assert len(history.found) == {"reject": 0, "counter": 2, "withdraw": 1}[standing]
    checked = check_overlap_inputs(inputs, searched=PAIR, upheld={r: s == RETRACTION_UPHELD for r, s in history.found})
    by_id = {row.id: row for row in checked}
    assert by_id[first.id].status == ("withdrawn" if standing == "withdraw" else "active")
    assert by_id[first.id].retractions == (() if standing == "reject" else (withdrawal.id,))
    assert by_id[second.id].status == "active"


@pytest.mark.parametrize("case", ["fallback", "missing", "extra", "conflict", "missing-pin", "valid"])
def test_extension_preserves_ordinary_corpora_and_validates_explicit_holders(tmp_path, case):
    node = _node()
    view = _seed_raw(tmp_path, node, dataset("a"), dataset("b"))
    inputs = _resolve(_discover(view)[0])[0]
    holders = dict(inputs.endpoint_holders)
    left = PAIR[0][0]
    ordinary = {"ordinary": (ALPHA,)}
    pin = pins_for(BASE)
    pins = {view.corpus_id: pin, ALPHA: pin}
    if case == "missing":
        del holders[left]
    elif case == "extra":
        holders["dataset:extra"] = (ALPHA,)
    elif case == "conflict":
        ordinary[left] = (ALPHA,)
    elif case == "missing-pin":
        del pins[view.corpus_id]
    elif case == "fallback":
        ordinary.clear()
        pins[ALPHA] = replace(pin, science_contract="other")
    before = ordinary.copy()

    def walk():
        return consulted_contracts(
            claims={},
            profile=BASE,
            node_corpus=ordinary,
            pins=pins,
            closure_nodes=("ordinary",),
            overlap=replace(inputs, endpoint_holders=holders),
        )

    if case == "valid":
        assert walk() == (("science", pin.science_contract),)
    elif case == "fallback":
        with pytest.raises(ContractDisagreement):
            walk()
    else:
        with pytest.raises(MalformedRecord, match="malformed-overlap-input"):
            walk()
    assert ordinary == before


def test_lazy_index_caches_route_failure_for_other_keys(tmp_path, monkeypatch):
    node = _node()
    node.relations.clear()
    d, _ = _discover(_seed_raw(tmp_path, node))
    original = evaluation._overlap_route
    calls = []

    def route(n):
        calls.append(n.id)
        return original(n)

    monkeypatch.setattr(evaluation, "_overlap_route", route)
    _resolve(d, ())
    assert not calls
    for search in (PAIR, OTHER):
        with pytest.raises(MalformedRecord, match=node.id):
            _resolve(d, search)
    assert calls == [node.id]
