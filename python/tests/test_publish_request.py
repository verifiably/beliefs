"""Step 0's pure pieces."""

from __future__ import annotations

from dataclasses import replace

import pytest
from authority import ACTOR
from nodes.core.frontmatter import node_from_markdown, node_to_markdown
from nodes.core.relations import Relation
from test_reservation import _knowledge_event as _shared_knowledge_event

from beliefs import stored
from beliefs.consulted import CorpusPins
from beliefs.coordination import CoordinationAddress
from beliefs.errors import MalformedRecord, PublicationRefused
from beliefs.intents.publish import Destination
from beliefs.profile import shipped_coordination
from beliefs.publish_request import (
    PublishRequest,
    Snapshot,
    TransportMark,
    closure_missing,
    decode_mark,
    decode_request,
    decode_snapshot,
    derive_pins,
    encode_mark,
    encode_request,
    encode_snapshot,
    require_usable,
    staging_world_id_for,
)
from beliefs.reservation import Group, IntervalUnit, ReservationAssignment
from beliefs.source_assertion import Bearing, Reading, Representation, SourceAssertion, Span

V2 = "coordination:" + shipped_coordination(2).content_identity
V1 = "coordination:" + shipped_coordination(1).content_identity
BASE_PIN = "science:" + "b" * 64
PINNED = [{"name": "matrix", "digest": "sha256:" + "1" * 64}]
"""A dataset needs at least one accepted digest to mint an id (`test_audit.py`'s fixture)."""


class FakeView:
    """`get` and `resolve` over a dict; an alias maps to a live id."""

    def __init__(self, nodes, aliases=None):
        self._nodes = {n.id: n for n in nodes}
        self._aliases = aliases or {}

    def get(self, ref):
        return self._nodes[ref]

    def resolve(self, ref):
        ref = self._aliases.get(ref, ref)
        return ref if ref in self._nodes else None


def _run(name, produces=()):
    return stored.run_node(name, title=name, spec="s", produces=list(produces))


def test_a_complete_closure_misses_nothing():
    d = stored.dataset_node(title="d", resources=PINNED)
    r = _run("r", produces=[d.id])
    assert closure_missing(FakeView([d, r]), (d.id, r.id)) == ()


def test_an_unselected_relation_target_is_missing():
    d = stored.dataset_node(title="d", resources=PINNED)
    r = _run("r", produces=[d.id])
    assert closure_missing(FakeView([d, r]), (r.id,)) == (d.id,)


def test_closure_reads_both_endpoints_and_resolves_aliases():
    """Review Focus 1: a relation carried by its target names its source; an alias resolves first."""
    d = stored.dataset_node(title="d", resources=PINNED)
    r = _run("r")
    d.relations.append(Relation(source=r.id, predicate="produces", target=d.id))
    assert closure_missing(FakeView([d, r]), (d.id,)) == (r.id,)
    assert closure_missing(FakeView([d, r], aliases={"run:old": r.id}), (d.id, r.id)) == ()


def test_a_composite_missing_a_member_is_closure_incomplete():
    """The 2026-09-16 amendment: `composes` is a world relation, read by the one rule."""
    p1 = stored.proposition_node("p1", title="p1", claim={"terms": []})
    composite = stored.proposition_node("c", title="c", claim={"terms": []}).model_copy(
        update={"kind": "composite", "id": "composite:c"}
    )
    composite.relations.append(Relation(source=composite.id, predicate="composes", target=p1.id))
    assert closure_missing(FakeView([p1, composite]), (composite.id,)) == (p1.id,)


def _knowledge_event(observed_at: str):
    """A knowledge-channel event: it names no subject and no evidence, so it carries no edge of its own."""
    return stored.exposure_event_node(_shared_knowledge_event(observed_at), title="e")


def _assignment_chain():
    """Three events, a root considering the first, and a successor considering the first two and
    naming the third as evidence; the successor carries the `supersedes` edge `supersede` authors."""
    events = [_knowledge_event(f"2026-11-0{day}T00:00:00Z") for day in (1, 2, 3)]
    first, second, third = (event.id for event in events)
    reserved = Group((IntervalUnit("2020-01-01T00:00:00Z", "2021-01-01T00:00:00Z"),), "reserved", None, None)
    root = ReservationAssignment(
        chain="sun-epochs",
        rule_name="epoch-reservation-rule",
        rule_version="3",
        inputs=(("rule", "sha256:" + "a" * 64),),
        events=(first,),
        scope=None,
        applies=None,
        groups=(reserved,),
        predecessor=None,
        evidence=(),
        flagged=None,
        account=None,
        participants=(),
        prior_runs=(),
        assigned_at="2026-11-06T10:00:00Z",
        assigned_by=ACTOR,
    )
    successor = replace(
        root,
        events=tuple(sorted((first, second))),
        evidence=(third,),
        predecessor=root.id,
        assigned_at="2026-11-07T10:00:00Z",
    )
    root_node = stored.reservation_assignment_node(root, title="root")
    successor_node = stored.reservation_assignment_node(successor, title="successor")
    successor_node.relations.append(Relation(source=successor.id, predicate=stored.SUPERSEDES, target=root.id))
    return events, root_node, successor_node


def test_an_assignment_missing_a_considered_event_is_closure_incomplete():
    """Ruling R2: a selected successor needs every considered event, its evidence events and its predecessor,
    which the destination resolves when it decodes the facet."""
    events, root, successor = _assignment_chain()
    view = FakeView([*events, root, successor])
    assert closure_missing(view, (successor.id,)) == tuple(sorted([*(event.id for event in events), root.id]))
    assert closure_missing(view, (successor.id, root.id)) == tuple(sorted(event.id for event in events))
    assert closure_missing(view, (successor.id, *(event.id for event in events))) == (root.id,)


def test_a_proposition_successor_still_publishes_without_its_predecessor():
    """`supersedes` stays a lifecycle relation for every other kind: closure does not follow it."""
    old = stored.proposition_node("old", title="old", claim={"terms": []})
    new = stored.proposition_node("new", title="new", claim={"terms": []})
    new.relations.append(Relation(source=new.id, predicate=stored.SUPERSEDES, target=old.id))
    assert closure_missing(FakeView([old, new]), (new.id,)) == ()


def test_an_assignment_with_its_events_and_predecessor_is_closure_complete():
    events, root, successor = _assignment_chain()
    selected = (successor.id, root.id, *(event.id for event in events))
    assert closure_missing(FakeView([*events, root, successor]), selected) == ()
    assert closure_missing(FakeView([*events, root, successor]), (root.id, events[0].id)) == ()


def test_an_unresolvable_endpoint_is_missing_by_its_stored_spelling():
    r = _run("r", produces=["dataset:gone"])
    assert closure_missing(FakeView([r]), (r.id,)) == ("dataset:gone",)


def _source_and_proposition():
    source = stored.source_node(title="A paper", identifiers={"doi": "10.1234/abc"})
    proposition = stored.proposition_node("p1", title="p1", claim={"terms": []})
    return source, proposition


def _source_assertion(source_id: str, proposition_id: str, *, quote: str = "PHF19 is overexpressed"):
    value = SourceAssertion(
        source=source_id,
        read=Reading(
            representation=Representation(sha256="a" * 64, media_type="application/pdf", extent="full"),
            span=Span(quote=quote, locator="Results, para 2"),
            extracted_by=ACTOR,
        ),
        bears_on=Bearing(sign="asserts", proposition=proposition_id),
        recorded_by=ACTOR,
    )
    return value, stored.source_assertion_node(value, title="assertion")


def test_an_assertion_without_its_source_and_proposition_is_closure_incomplete():
    source, proposition = _source_and_proposition()
    _, assertion = _source_assertion(source.id, proposition.id)
    view = FakeView([source, proposition, assertion])
    assert closure_missing(view, (assertion.id,)) == tuple(sorted((source.id, proposition.id)))
    assert closure_missing(view, (assertion.id, source.id)) == (proposition.id,)
    assert closure_missing(view, (assertion.id, proposition.id)) == (source.id,)


def test_an_assertion_with_its_source_and_proposition_is_closure_complete():
    source, proposition = _source_and_proposition()
    _, assertion = _source_assertion(source.id, proposition.id)
    view = FakeView([source, proposition, assertion])
    assert closure_missing(view, (assertion.id, source.id, proposition.id)) == ()


def test_selecting_a_source_does_not_pull_in_its_assertions():
    source, proposition = _source_and_proposition()
    _, assertion = _source_assertion(source.id, proposition.id)
    assert closure_missing(FakeView([source, proposition, assertion]), (source.id,)) == ()
    source_with_reverse_edge = source.model_copy(
        update={"relations": [Relation(source=assertion.id, predicate=stored.ANCHORED_IN, target=source.id)]}
    )
    assert closure_missing(FakeView([source_with_reverse_edge, proposition, assertion]), (source.id,)) == ()
    prop_with_anchor = proposition.model_copy(
        update={"relations": [Relation(source=proposition.id, predicate=stored.ANCHORED_IN, target=source.id)]}
    )
    assert closure_missing(FakeView([source, prop_with_anchor, assertion]), (proposition.id,)) == ()


def test_an_assertion_proposition_is_missing_by_its_live_address():
    source, proposition = _source_and_proposition()
    old_prop = "proposition:old-alias"
    _, assertion = _source_assertion(source.id, old_prop)
    view = FakeView([source, proposition, assertion], aliases={old_prop: proposition.id})
    assert closure_missing(view, (assertion.id, source.id)) == (proposition.id,)
    assert closure_missing(view, (assertion.id, source.id, proposition.id)) == ()
    assert closure_missing(FakeView([source, assertion]), (assertion.id, source.id)) == (old_prop,)


def test_a_malformed_assertion_does_not_make_closure_raise():
    source, proposition = _source_and_proposition()
    _, assertion = _source_assertion(source.id, proposition.id)
    facet = {k: v for k, v in assertion.facets[stored.SOURCE_ASSERTION_FACET].items() if k != "bears_on"}
    malformed = assertion.model_copy(update={"facets": {stored.SOURCE_ASSERTION_FACET: facet}})
    view = FakeView([source, proposition, malformed])
    assert closure_missing(view, (malformed.id,)) == (source.id,)
    assert closure_missing(view, (malformed.id, source.id)) == ()


def test_pins_union_domains_and_add_the_written_coordination_pin():
    derived = derive_pins(
        {"a" * 32: CorpusPins(BASE_PIN, {"biology": "biology:1"}), "b" * 32: CorpusPins(BASE_PIN, {})},
        CorpusPins(BASE_PIN, {"coordination": V2}),
    )
    assert derived == CorpusPins(BASE_PIN, {"biology": "biology:1", "coordination": V2})


@pytest.mark.parametrize(
    "manifests, written, reason, field",
    [
        (
            {"a" * 32: CorpusPins(BASE_PIN, {}), "b" * 32: CorpusPins("science:" + "c" * 64, {})},
            CorpusPins(BASE_PIN, {"coordination": V2}),
            "pins-disagree",
            "science_contract",
        ),
        (
            {
                "a" * 32: CorpusPins(BASE_PIN, {"biology": "biology:1"}),
                "b" * 32: CorpusPins(BASE_PIN, {"biology": "biology:2"}),
            },
            CorpusPins(BASE_PIN, {"coordination": V2}),
            "pins-disagree",
            "biology",
        ),
        ({"a" * 32: CorpusPins(BASE_PIN, {})}, CorpusPins(BASE_PIN, {}), "coordination-unpinned", ""),
        ({"a" * 32: CorpusPins(BASE_PIN, {})}, CorpusPins(BASE_PIN, {"coordination": V1}), "coordination-unpinned", ""),
        (
            {"a" * 32: CorpusPins(BASE_PIN, {"coordination": V1})},
            CorpusPins(BASE_PIN, {"coordination": V2}),
            "pins-disagree",
            "coordination",
        ),
        (
            {"a" * 32: CorpusPins(BASE_PIN, {})},
            CorpusPins("science:" + "c" * 64, {"coordination": V2}),
            "pins-disagree",
            "science_contract",
        ),
    ],
    ids=["contract", "domain", "no-coordination", "v1-coordination", "coordination-disagrees", "written-contract"],
)
def test_pins_refusals(manifests, written, reason, field):
    with pytest.raises(PublicationRefused) as caught:
        derive_pins(manifests, written)
    assert caught.value.reason == reason and caught.value.field == field


def test_destination_checks(tmp_path):
    """Review Focus 2: every unusable destination refuses before the intent."""
    ops, dest, corpus = tmp_path / "ops", tmp_path / "dest", tmp_path / "corpus"
    for directory in (ops, dest, corpus):
        directory.mkdir()
    (tmp_path / "file").write_bytes(b"")
    (tmp_path / "link").symlink_to(dest)
    assert require_usable(ops, Destination.local(str(dest)), forbidden=(corpus,)) == (
        ops.resolve(),
        Destination.local(str(dest.resolve())),
    )
    # finding 4: a symlinked destination answers its resolved target, which step 0 freezes
    assert require_usable(ops, Destination.local(str(tmp_path / "link")), forbidden=(corpus,)) == (
        ops.resolve(),
        Destination.local(str(dest.resolve())),
    )
    for bad in (tmp_path / "missing", tmp_path / "file", ops, ops / "inner", corpus / "inner"):
        if bad == ops / "inner":
            bad.mkdir()
        if bad == corpus / "inner":
            bad.mkdir()
        with pytest.raises(PublicationRefused) as caught:
            require_usable(ops, Destination.local(str(bad)), forbidden=(corpus,))
        assert caught.value.reason == "destination-unusable", bad
    with pytest.raises(PublicationRefused) as caught:
        require_usable(dest / "ops-inside", Destination.local(str(dest)), forbidden=())
    assert caught.value.reason == "operations-root-unusable"
    with pytest.raises(PublicationRefused) as caught:
        require_usable(corpus, Destination.local(str(dest)), forbidden=(corpus,))
    assert caught.value.reason == "operations-root-unusable"


def _snapshot():
    d = stored.dataset_node(title="d", resources=PINNED)
    r = _run("r", produces=[d.id])
    records = tuple(sorted((n.id, node_to_markdown(n)) for n in (d, r)))
    return Snapshot("e" * 32, records)


def test_the_snapshot_round_trips_and_its_identity_is_stable():
    snapshot = _snapshot()
    assert decode_snapshot(encode_snapshot(snapshot)) == snapshot
    assert snapshot.identity() == decode_snapshot(encode_snapshot(snapshot)).identity()


def test_a_record_with_hand_edited_prose_is_accepted_and_round_trips():
    """`body` is hand-editable prose on world records (stored.py), outside the
    semantic hash; a snapshot record carrying one is not malformed."""
    d = stored.dataset_node(title="d", resources=PINNED)
    r = _run("r", produces=[d.id]).model_copy(update={"body": "A note."})
    assert node_from_markdown(node_to_markdown(r)).body == "A note."
    records = tuple(sorted((n.id, node_to_markdown(n)) for n in (d, r)))
    snapshot = Snapshot("e" * 32, records)
    assert decode_snapshot(encode_snapshot(snapshot)) == snapshot


def test_a_composed_quote_round_trips_through_the_snapshot():
    source, proposition = _source_and_proposition()
    _, assertion = _source_assertion(source.id, proposition.id, quote="caf\u00e9")
    records = tuple(sorted((n.id, node_to_markdown(n)) for n in (source, proposition, assertion)))
    snapshot = Snapshot("e" * 32, records)
    decoded = decode_snapshot(encode_snapshot(snapshot))
    assert decoded == snapshot
    decoded_node = node_from_markdown(dict(decoded.records)[assertion.id])
    assert stored.source_assertion_value(decoded_node).read.span.quote == "caf\u00e9"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda s: replace(s, records=()),
        lambda s: replace(s, records=tuple(reversed(s.records))),
        lambda s: replace(s, records=(s.records[0], s.records[0])),
        lambda s: replace(s, records=((s.records[0][0], s.records[1][1]), s.records[1])),  # text is another id's
        # parses to the same id but is not the canonical rendering: an extra
        # space after `title:` is legal YAML and does not survive re-encoding
        lambda s: replace(
            s, records=((s.records[0][0], s.records[0][1].replace("\ntitle:", "\ntitle: ", 1)), s.records[1])
        ),
        lambda s: replace(s, event_token="x"),
    ],
)
def test_a_malformed_snapshot_is_refused(mutate):
    with pytest.raises(MalformedRecord):
        mutate(_snapshot())


def test_a_non_canonical_snapshot_encoding_is_refused():
    with pytest.raises(MalformedRecord):
        decode_snapshot(encode_snapshot(_snapshot()) + b" ")


def _request(**changes):
    value = PublishRequest(
        event_token="e" * 32,
        view=CoordinationAddress("a" * 32, "b" * 32, "c" * 32),
        destination=Destination.local("/srv/published"),
        epoch="f" * 64,
        world_id="d" * 32,
        pins=CorpusPins(BASE_PIN, {"coordination": V2}),
        selection="0" * 64,
        staging_world_id=staging_world_id_for("e" * 32),
    )
    return replace(value, **changes) if changes else value


def test_the_request_round_trips():
    assert decode_request(encode_request(_request())) == _request()


@pytest.mark.parametrize(
    "changes",
    [
        {"event_token": "E" * 32},
        {"view": CoordinationAddress("a" * 32, "b" * 32)},  # unpinned
        {"epoch": "f" * 63},
        {"world_id": "d" * 31},
        {"selection": "0" * 63},
        {"staging_world_id": "1" * 32},  # not the token's
    ],
)
def test_a_malformed_request_is_refused(changes):
    with pytest.raises(MalformedRecord):
        _request(**changes)


def test_staging_world_id_is_a_domain_separated_function_of_the_token():
    assert staging_world_id_for("e" * 32) == staging_world_id_for("e" * 32) != staging_world_id_for("f" * 32)
    assert len(staging_world_id_for("e" * 32)) == 32


# --- the request ---------------------------------------------

REMOTE = Destination.remote("https://remote.test/pub")


def _mark(**changes) -> TransportMark:
    values = {
        "event_token": "d" * 32,
        "destination": REMOTE,
        "corpus_id": "1" * 32,
        "marker": "2" * 32,
        "artifact": "3" * 64,
        "records": 2,
    }
    values.update(changes)
    return TransportMark(**values)


def test_a_remote_destination_is_returned_as_given(tmp_path):
    ops = tmp_path / "ops"
    ops.mkdir()
    assert require_usable(ops, REMOTE, forbidden=()) == (ops.resolve(), REMOTE)


def test_a_remote_destination_still_checks_the_operations_root(tmp_path):
    corpus = tmp_path / "corpus"
    corpus.mkdir()
    for bad in (tmp_path / "missing", corpus):
        with pytest.raises(PublicationRefused) as caught:
            require_usable(bad, REMOTE, forbidden=(corpus,))
        assert caught.value.reason == "operations-root-unusable"


def test_the_mark_round_trips_canonically():
    mark = _mark()
    assert decode_mark(encode_mark(mark)) == mark


@pytest.mark.parametrize(
    "change",
    [
        {"destination": Destination.local("/srv/published")},
        {"event_token": "D" * 32},
        {"corpus_id": "1" * 31},
        {"marker": "x" * 32},
        {"artifact": "3" * 63},
        {"records": 0},
        {"records": True},
    ],
    ids=["local", "token", "corpus", "marker", "artifact", "records-zero", "records-bool"],
)
def test_a_malformed_mark_is_refused(change):
    with pytest.raises(MalformedRecord):
        _mark(**change)


@pytest.mark.parametrize(
    "tamper",
    [
        lambda d: {**d, "extra": 1},
        lambda d: {k: v for k, v in d.items() if k != "records"},
        lambda d: {**d, "domain": "science.publish-request.v1"},
        lambda d: {**d, "records": "2"},
    ],
    ids=["extra-field", "missing-field", "wrong-domain", "records-text"],
)
def test_a_mark_that_is_not_its_closed_shape_does_not_decode(tamper):
    from beliefs.identity import v1

    value = v1.decode(encode_mark(_mark()))
    with pytest.raises(MalformedRecord):
        decode_mark(v1.encode(tamper(value)))


def test_a_mark_that_is_not_canonical_does_not_decode():
    with pytest.raises(MalformedRecord):
        decode_mark(encode_mark(_mark()) + b" ")

