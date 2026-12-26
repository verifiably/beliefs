"""Record units: a reservation or exposure unit that names a world `source:` or `dataset:` record, compared
by the record it resolves to, so a source correction neither breaks an import nor fakes a suspension."""

from __future__ import annotations

from dataclasses import replace

import pytest
from authority import FULL
from fixtures.corpus_write import OperationRecorder
from fixtures_cut3 import carry_registers
from fixtures_cut4 import reopen
from nodes.core.node import Node
from nodes.core.write_plan import DefaultExecutor
from profiles import WITH_BIOLOGY, pins_for
from test_reservation import _event
from test_reservation_boundary import _code, _import, _node, _root, _successor, _supersede

from beliefs import audit, stored
from beliefs.audit import NO_EVIDENCE, audit_corpus
from beliefs.corpus import CorpusWriter
from beliefs.errors import ImportRefused, MalformedRecord, ReservationRefused
from beliefs.publish_request import closure_missing
from beliefs.reservation import (
    Group,
    IntervalUnit,
    RecordUnit,
    ReservationAssignment,
    TermUnit,
    assignment_changes,
    assignment_changes_of,
    exposure_event_from_facet,
    record_unit_refs,
    reservation_assignment_from_facet,
    unit_facet,
    unit_from_facet,
)

_OPEN = "2020-01-01T00:00:00Z"


def _writer(root) -> CorpusWriter:
    port = OperationRecorder(root, authority=FULL, profile=WITH_BIOLOGY)
    w = CorpusWriter(root, DefaultExecutor, authority=FULL, profile=WITH_BIOLOGY, operation_port=port)
    w.adopt_manifest(profile=pins_for(WITH_BIOLOGY))
    return carry_registers(w)


@pytest.fixture()
def writer(tmp_path) -> CorpusWriter:
    return _writer(tmp_path / "corpus")


def _doi(n: int) -> str:
    return f"10.1000/cohort-{n}"


def _address(doi: str) -> str:
    return stored.source_node(title="s", identifiers={"doi": doi}).id


def _source(writer: CorpusWriter, doi: str) -> str:
    return writer.add(stored.source_node(title="s", identifiers={"doi": doi})).id


def _units(*refs: str) -> tuple[RecordUnit, ...]:
    return tuple(sorted((RecordUnit(ref) for ref in refs), key=lambda unit: unit.record))


def _group(role: str, *refs: str, label: str | None = None) -> Group:
    return Group(_units(*refs), role, label, None)


def _assignment(*groups: Group, **changes: object) -> ReservationAssignment:
    ordered = tuple(sorted(groups, key=lambda group: group.first.record))  # type: ignore[union-attr]
    return _root((), groups=ordered, **changes)


def _corrected(writer: CorpusWriter, ref: str, doi: str) -> str:
    return writer.correct_identifier(ref, {"doi": doi}, grounds="the first DOI was erroneous").id


def _reordering_dois() -> tuple[str, str, str]:
    """Three DOIs whose addresses order as `kept < old` and `new < kept`: a group holding `old` and `kept`
    has `kept` first, and the same group respelled to `new` has `new` first."""
    for n in range(1000):
        old, kept, new = _doi(3 * n), _doi(3 * n + 1), _doi(3 * n + 2)
        if _address(kept) < _address(old) and _address(new) < _address(kept):
            return old, kept, new
    raise AssertionError("no reordering triple among the candidates")


# --- the grammar ---------------------------------------------------------------


def test_a_record_unit_round_trips_and_names_only_a_source_or_dataset():
    unit = RecordUnit("source:" + "a" * 64)
    assert unit_facet(unit) == {"record": unit.record}
    assert unit_from_facet(unit_facet(unit)) == unit
    assert unit_from_facet({"record": "dataset:sha256:" + "b" * 64}) == RecordUnit("dataset:sha256:" + "b" * 64)
    with pytest.raises(MalformedRecord):
        RecordUnit("proposition:x")
    with pytest.raises(MalformedRecord):
        unit_from_facet({"record": "source:x", "term": "y"})


def test_a_list_or_an_assignment_mixing_record_units_with_another_shape_is_malformed():
    record = {"record": "source:" + "a" * 64}
    interval = {"start": "open", "end": _OPEN}
    facet = _assignment(_group("open", record["record"])).facet()
    facet["groups"] = [{"units": [interval, record], "role": "open"}]
    with pytest.raises(MalformedRecord, match="mixes unit shapes"):
        reservation_assignment_from_facet(facet)
    facet["groups"] = [{"units": [interval], "role": "open"}, {"units": [record], "role": "reserved"}]
    with pytest.raises(MalformedRecord, match="one unit shape"):
        reservation_assignment_from_facet(facet)
    event = _event(units=(RecordUnit(record["record"]),)).facet()
    assert exposure_event_from_facet(event).units == (RecordUnit(record["record"]),)
    assert record_unit_refs(exposure_event_from_facet(event)) == (record["record"],)


# --- fresh writes ----------------------------------------------------------------


def test_a_root_naming_held_sources_is_admitted_and_an_unresolved_unit_is_refused(writer):
    a, b = _source(writer, _doi(1)), _source(writer, _doi(2))
    root = _assignment(_group("open", a), _group("reserved", b))
    assert writer.add(_node(root)).id == root.id
    missing = "source:" + "0" * 64
    with pytest.raises(ReservationRefused) as caught:
        writer.add(_node(_assignment(_group("open", a), _group("reserved", missing), chain="other-program")))
    assert _code(caught) == "assignment-ref-unresolved"
    assert missing in str(caught.value)


def test_an_exposure_event_naming_an_unresolved_record_unit_is_refused(writer):
    held = _source(writer, _doi(1))
    missing = "source:" + "0" * 64
    event = _event(subjects=(held,), units=(RecordUnit(missing),), propositions=(), evidence=())
    with pytest.raises(ReservationRefused) as caught:
        writer.add(stored.exposure_event_node(replace(event, recorded_by=writer.authority.actor), title="e"))
    assert _code(caught) == "exposure-ref-unresolved"


def test_a_fresh_write_naming_a_superseded_address_is_refused_with_the_live_one(writer):
    old = _source(writer, _doi(1))
    new = _corrected(writer, old, _doi(2))
    assert new != old
    with pytest.raises(ReservationRefused) as caught:
        writer.add(_node(_assignment(_group("reserved", old))))
    assert _code(caught) == "assignment-ref-unresolved"
    assert f"superseded address of {new!r}" in str(caught.value)
    event = _event(subjects=(new,), units=(RecordUnit(old),), propositions=(), evidence=())
    with pytest.raises(ReservationRefused) as caught:
        writer.add(stored.exposure_event_node(replace(event, recorded_by=writer.authority.actor), title="e"))
    assert _code(caught) == "exposure-ref-unresolved"
    assert writer.add(_node(_assignment(_group("reserved", new)))).id


def test_two_spellings_of_one_record_in_two_groups_refuse_wherever_they_are_judged(writer, tmp_path):
    old = _source(writer, _doi(1))
    new = _corrected(writer, old, _doi(2))
    split = _assignment(_group("reserved", old), _group("open", new))
    with pytest.raises(ReservationRefused) as caught:
        writer.add(_node(split))
    assert _code(caught) == "assignment-ref-unresolved"

    view = writer.read_view
    outcome = audit.check_reservation_assignment(view, _node(split), profile=WITH_BIOLOGY)
    assert outcome.contradiction is not None and outcome.contradiction.code == "assignment-unit-duplicated"

    destination = _writer(tmp_path / "destination")
    with pytest.raises(ImportRefused) as refused:
        _import(destination, [view.get(new), _node(split)])
    cause = refused.value.__cause__
    assert isinstance(cause, ReservationRefused) and cause.code == "assignment-unit-duplicated"


def test_a_record_unit_root_refuses_a_term_unit_successor(writer):
    root = _assignment(_group("reserved", _source(writer, _doi(1))))
    writer.add(_node(root))
    terms = (Group((TermUnit("biology/gene", "EX:a"),), "reserved", None, None),)
    with pytest.raises(ReservationRefused) as caught:
        _supersede(writer, _successor(root, groups=terms, evidence=("task:x-1",)))
    assert _code(caught) == "assignment-scope-mismatch"


# --- succession across a correction ----------------------------------------------


def test_a_successor_respelling_a_reserved_cohort_reports_only_the_real_change(writer):
    old_doi, kept_doi, new_doi = _reordering_dois()
    old, kept = _source(writer, old_doi), _source(writer, kept_doi)
    other = _source(writer, _doi(5000))
    root = _assignment(_group("reserved", old, kept, label="cohort"), _group("open", other, label="other"))
    writer.add(_node(root))
    new = _corrected(writer, old, new_doi)
    assert _address(new_doi) == new

    respelled = _group("reserved", new, kept, label="cohort")
    assert respelled.first == RecordUnit(new)
    assert root.groups[[g.label for g in root.groups].index("cohort")].first == RecordUnit(kept)
    successor = _successor(
        root,
        groups=tuple(sorted((respelled, _group("withheld", other, label="other")), key=lambda g: g.first.record)),  # type: ignore[union-attr]
        evidence=("task:x-1",),
    )
    minted = _supersede(writer, successor)

    view = writer.read_view
    live = lambda ref: view.get(ref).id if view.holds(ref) else None
    changes = assignment_changes_of(view, minted.id, canonical=live)
    assert [(c.kind, c.unit, c.previous_role, c.suspended) for c in changes] == [
        ("changed", RecordUnit(other), "open", False)
    ]
    literal = assignment_changes(root, successor)
    assert any(c.unit == RecordUnit(kept) and c.suspended for c in literal)

    assert not [
        f
        for f in audit_corpus(reopen(writer.root), evidence=NO_EVIDENCE, profile=writer.profile)
        if f.ref in (root.id, minted.id)
    ]


def test_a_respelled_successor_with_no_other_change_needs_no_evidence_or_flag(writer):
    old = _source(writer, _doi(1))
    root = _assignment(_group("reserved", old))
    writer.add(_node(root))
    new = _corrected(writer, old, _doi(2))
    minted = _supersede(writer, _successor(root, groups=(_group("reserved", new),)))
    assert minted.id


# --- import and audit after a correction -----------------------------------------


def test_an_assignment_written_before_a_correction_imports_where_the_source_moved(writer, tmp_path):
    old = _source(writer, _doi(1))
    root = _assignment(_group("reserved", old))
    writer.add(_node(root))
    new = _corrected(writer, old, _doi(2))
    source = writer.read_view.get(new)
    assert old in source.deprecated_ids
    assignment = writer.read_view.get(root.id)

    destination = _writer(tmp_path / "destination")
    _import(destination, [source, assignment])
    assert destination.read_view.holds(root.id)
    view = destination.read_view
    outcome = audit.check_reservation_assignment(view, view.get(root.id), profile=WITH_BIOLOGY)
    assert outcome.contradiction is None and outcome.checked

    successor = _successor(root, groups=(_group("reserved", new),), assigned_by="someone-else")
    successor_node = _with_supersedes(_node(successor), root.id)
    _import(destination, [successor_node])
    view = destination.read_view
    outcome = audit.check_reservation_assignment(view, view.get(successor.id), profile=WITH_BIOLOGY)
    assert outcome.contradiction is None and outcome.checked


def _with_supersedes(node: Node, target: str) -> Node:
    from nodes.core.relations import Relation

    edge = Relation(source=node.id, predicate=stored.SUPERSEDES, target=target)
    return node.model_copy(update={"relations": [*node.relations, edge]})


# --- publication closure ---------------------------------------------------------


class _View:
    def __init__(self, nodes: list[Node]) -> None:
        self._nodes = {n.id: n for n in nodes}
        self._aliases = {alias: n.id for n in nodes for alias in n.deprecated_ids}

    def get(self, ref: str) -> Node:
        return self._nodes[self._aliases.get(ref, ref)]

    def resolve(self, ref: str) -> str | None:
        ref = self._aliases.get(ref, ref)
        return ref if ref in self._nodes else None


def test_publishing_an_assignment_without_the_records_its_units_name_is_incomplete(writer):
    a = _source(writer, _doi(1))
    root = _assignment(_group("reserved", a))
    writer.add(_node(root))
    nodes = [writer.read_view.get(a), writer.read_view.get(root.id)]
    assert closure_missing(_View(nodes), (root.id,)) == (a,)
    assert closure_missing(_View(nodes), (root.id, a)) == ()
    new = _corrected(writer, a, _doi(2))
    nodes = [writer.read_view.get(new), writer.read_view.get(root.id)]
    assert closure_missing(_View(nodes), (root.id,)) == (new,)
    assert closure_missing(_View(nodes), (root.id, new)) == ()


def test_interval_assignments_keep_their_changes():
    first = Group((IntervalUnit("open", _OPEN),), "reserved", None, None)
    root = _root((), groups=(first,))
    successor = _successor(root, groups=(replace(first, role="open"),))
    assert [(c.kind, c.suspended) for c in assignment_changes(root, successor, canonical=lambda ref: None)] == [
        ("changed", True)
    ]
