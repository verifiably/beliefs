"""Origins, release authorization and frozen publication selection."""

from __future__ import annotations

from pathlib import Path
from typing import Any, cast

import pytest
from authority import FULL
from coordination_fixtures import coordination_profile, raw_add
from nodes.core.frontmatter import node_to_markdown
from nodes.core.node import Node
from nodes.core.write_plan import DefaultExecutor
from profiles import pins_for
from test_publish_intent import intent

from beliefs import publication_arrival, stored
from beliefs.coordination import coordination_revision
from beliefs.corpus import CorpusWriter, corpus_check
from beliefs.errors import (
    MalformedRecord,
    ManifestAlreadyPresent,
    PublicationArrivalRefused,
    PublicationReadingRefused,
    ValidationRefused,
)
from beliefs.profile import shipped_coordination
from beliefs.publication import (
    _marker_release_malformed,
    marker_consistent,
    marker_record,
    marker_uid,
    publication_content_malformed,
)
from beliefs.publication_arrival import admit_publication, publication_tip

FIXTURES = Path(__file__).parent / "fixtures"
ORIGIN = ("run:a", "c" * 32, "d" * 32)


def marker(entries=None, selection=("run:a",)):
    return marker_record(intent(), world_id="a" * 32, epoch="b" * 64, selection=selection, attributions=entries)


def test_closed_shapes():
    old = marker_record(intent(), world_id="a" * 32, epoch="b" * 64, selection=("run:a",))
    assert node_to_markdown(old).encode() == (FIXTURES / "publication-v2-marker.md").read_bytes()
    for entries in (None, (), (ORIGIN,)):
        node = marker(entries)
        assert not publication_content_malformed(node)
        node.facets["coordination"]["published_from"]["extra"] = "bad"
        assert publication_content_malformed(node)


@pytest.mark.parametrize(
    "entries", [[], [ORIGIN], (list(ORIGIN),), (("run:a", "c" * 32),), (("run:a", "c" * 32, 1),), "bad"]
)
def test_member_types(entries):
    with pytest.raises(MalformedRecord):
        marker(entries)
    node = marker(())
    node.facets["coordination"]["published_from"]["attributions"] = entries
    assert publication_content_malformed(node) == (entries != [])


@pytest.mark.parametrize("entries", [(ORIGIN, ORIGIN), (("run:b", "c" * 32, "d" * 32), ORIGIN)])
def test_strict_order(entries):
    assert not publication_content_malformed(marker(()))
    with pytest.raises(MalformedRecord):
        marker(entries, ("run:a", "run:b"))
    node = marker(())
    node.facets["coordination"]["published_from"]["attributions"] = [list(row) for row in entries]
    assert publication_content_malformed(node)


@pytest.mark.parametrize("ref", ["run:b", "bad", "project:a", ""])
def test_selected_addresses(ref):
    with pytest.raises(MalformedRecord):
        marker(((ref, "c" * 32, "d" * 32),))
    node = marker(())
    node.facets["coordination"]["published_from"]["attributions"] = [[ref, "c" * 32, "d" * 32]]
    assert publication_content_malformed(node)


def test_identity_split():
    old, carried = marker(), marker((ORIGIN,))
    other = marker((("run:a", "e" * 32, "f" * 32),))
    assert old.id == carried.id == other.id and old.uid == carried.uid == other.uid
    assert all(marker_consistent(node) for node in (old, carried, other))
    assert len({node_to_markdown(node) for node in (old, carried, other)}) == 3


def test_v3_succession():
    v2, v3 = shipped_coordination(2), shipped_coordination(3)
    assert v3.predecessor == v2.content_identity
    assert v3.schema_projection() == v2.schema_projection()
    assert v3.content_identity != v2.content_identity


def writer_at(tmp_path, version):
    profile = coordination_profile(None, version=version)
    writer = CorpusWriter(tmp_path, DefaultExecutor, authority=FULL, profile=profile)
    writer.adopt_manifest(profile=pins_for(profile))
    return writer


def test_explicit_activation(tmp_path):
    assert shipped_coordination() is shipped_coordination(2)
    writer = writer_at(tmp_path / "new", 3)
    writer._stage_marker(marker(()))
    assert writer.read_view.get(marker(()).id).id == marker(()).id
    old = writer_at(tmp_path / "old", 2)
    with pytest.raises(ManifestAlreadyPresent):
        old.adopt_manifest(profile=pins_for(coordination_profile(None, version=3)))


@pytest.mark.parametrize("version,entries", [(2, (ORIGIN,)), (3, None), (4, None)])
def test_staged_release(tmp_path, version, entries):
    node = marker(entries)
    assert all(
        _marker_release_malformed(node, pin)
        for pin in (None, "unsupported", "coordination:" + shipped_coordination(1).content_identity)
    )
    correct = (3, 4) if entries is not None else (2,)
    for version_pin in correct:
        assert not _marker_release_malformed(node, "coordination:" + shipped_coordination(version_pin).content_identity)
    for version_pin in sorted({2, 3, 4} - set(correct)):
        assert _marker_release_malformed(node, "coordination:" + shipped_coordination(version_pin).content_identity)
    writer = writer_at(tmp_path, version)
    with pytest.raises(ValidationRefused, match="staged marker"):
        writer._stage_marker(marker(entries))
    assert list(writer.read_view.iter_stored()) == []


@pytest.mark.parametrize("version,entries", [(2, (ORIGIN,)), (3, None), (4, None)])
def test_audit_release(tmp_path, version, entries):
    writer = writer_at(tmp_path, version)
    raw_add(writer.root, marker(entries))
    findings = corpus_check(writer.read_view, coordination_profile(None, version=version))
    assert any(f.code == "coordination-facet-malformed" for f in findings)
    assert not any(f.code == "profile-mismatch" for f in findings)


@pytest.mark.parametrize("version,entries", [(2, (ORIGIN,)), (3, None), (4, None)])
def test_arrival_release(tmp_path, monkeypatch, version, entries):
    writer = writer_at(tmp_path, version)
    raw_add(writer.root, stored.run_node("a", title="a", spec="s", produces=[]), marker(entries))
    calls = []
    monkeypatch.setattr(publication_arrival, "admit_arrival", lambda *args: calls.append(args))
    with pytest.raises(PublicationArrivalRefused) as caught:
        admit_publication("world", writer.root, "observers")
    assert caught.value.reason == "marker-malformed" and not calls


@pytest.mark.parametrize("version,entries", [(2, (ORIGIN,)), (3, None), (4, None)])
def test_tip_release(tmp_path, version, entries):
    writer = writer_at(tmp_path, version)
    raw_add(writer.root, stored.run_node("a", title="a", spec="s", produces=[]), marker(entries))
    with pytest.raises(PublicationReadingRefused) as caught:
        publication_tip((writer.root,), intent().view, intent().destination)
    assert caught.value.reason == "marker-malformed" and caught.value.corpus_id == writer.corpus_id


from beliefs.consulted import CorpusPins
from beliefs.errors import PublicationRefused
from beliefs.identity import v1


def records():
    row = cast(dict[str, Any], v1.decode((FIXTURES / "publication-v2-selection.v1").read_bytes()))["records"][0]
    return ((row["id"], row["text"]),)


def test_snapshot_formats():
    from beliefs.publish_request import Snapshot, decode_snapshot, encode_snapshot

    old = Snapshot("e" * 32, records())
    assert encode_snapshot(old) == (FIXTURES / "publication-v2-selection.v1").read_bytes()
    for entries in (None, (), (ORIGIN,)):
        value = Snapshot("e" * 32, records(), entries)
        wire = encode_snapshot(value)
        assert decode_snapshot(wire) == value
        assert encode_snapshot(decode_snapshot(wire)) == wire
        projection = value.projection()
        assert ("attributions" in projection) == (entries is not None)
        for bad in (
            "bad",
            [[1, "c" * 32, "d" * 32]],
            [list(ORIGIN), list(ORIGIN)],
            [["run:extra", "c" * 32, "d" * 32]],
        ):
            projection["attributions"] = bad
            with pytest.raises(MalformedRecord):
                decode_snapshot(v1.encode(projection))
        projection = value.projection()
        projection["extra"] = "bad"
        with pytest.raises(MalformedRecord):
            decode_snapshot(v1.encode(projection))
    for bad in ([], [ORIGIN], (list(ORIGIN),), (("run:a", "c" * 32),)):
        with pytest.raises(MalformedRecord):
            Snapshot("e" * 32, records(), cast(Any, bad))


def test_snapshot_commitment():
    from beliefs.publish_request import Snapshot

    old, empty = Snapshot("e" * 32, records()), Snapshot("e" * 32, records(), ())
    a = Snapshot("e" * 32, records(), (ORIGIN,))
    b = Snapshot("e" * 32, records(), (("run:a", "f" * 32, "d" * 32),))
    assert len({value.identity() for value in (old, empty, a, b)}) == 4
    assert "attributions" not in old.projection() and empty.projection()["attributions"] == []


def pin(version):
    return "coordination:" + shipped_coordination(version).content_identity


def test_v3_destination_pins():
    from beliefs.publish_request import derive_pins

    base = "science:" + "b" * 64
    sources = {
        "b": CorpusPins(base, {"coordination": pin(3), "physics": "physics:" + "a" * 64}),
        "a": CorpusPins(base, {"coordination": pin(2), "biology": "biology:" + "c" * 64}),
    }
    value = derive_pins(sources, CorpusPins(base, {"coordination": pin(3), "unused": "unused:" + "e" * 64}))
    assert dict(value.domains) == {
        "coordination": pin(3),
        "physics": "physics:" + "a" * 64,
        "biology": "biology:" + "c" * 64,
    }
    assert value.science_contract == base


@pytest.mark.parametrize("domain", ["science_contract", "biology", "physics"])
def test_v3_disagreement(domain):
    from beliefs.publish_request import derive_pins

    base = "science:" + "b" * 64
    namespace = "biology" if domain == "science_contract" else domain
    a = CorpusPins(base, {"coordination": pin(2), namespace: namespace + ":" + "a" * 64})
    b = CorpusPins(
        "science:" + "c" * 64 if domain == "science_contract" else base,
        {"coordination": pin(3), namespace: namespace + ":" + ("a" if domain == "science_contract" else "d") * 64},
    )
    with pytest.raises(PublicationRefused) as caught:
        derive_pins({"z": b, "a": a}, CorpusPins(base, {"coordination": pin(3)}))
    assert (
        caught.value.reason == "pins-disagree"
        and caught.value.field == domain
        and caught.value.corpus_ids == ("a", "z")
    )


from types import SimpleNamespace

from beliefs.world import AdmissionRecord, CorpusManifest, ForkOf, Fresh, RegistryView, ReplicaOf


def capture_fixture(holdings, *, source_version=2, carried=None, supersedes=None, unregistered=()):
    """A captured world over `holdings` (corpus id → (provenance, refs)); a ref named by
    several corpora is one record held by each. `carried` gives each v3
    marker's attribution entries, `supersedes` each marker's `supersedes_markers`
    pairs, and `unregistered` the captured corpora with no admission."""
    profile = coordination_profile(None, version=source_version)
    manifests, captures, holders, admissions = {}, {}, {}, []
    for cid, (provenance, refs) in holdings.items():
        manifests[cid] = CorpusManifest(2, cid, pins_for(profile))
        nodes = tuple(
            stored.run_node(ref.split(":", 1)[1], title=ref, spec="s", produces=[])
            if ref.startswith("run:")
            else Node(id=ref, uid="9" * 32, kind=ref.split(":", 1)[0], title=ref, body="", facets={}, relations=[])
            for ref in refs
        )
        value = marker_record(
            intent(event_token=cid, marker_tips=(supersedes or {}).get(cid, (("e" * 32, "f" * 32),))),
            world_id="d" * 32,
            epoch="f" * 64,
            selection=tuple(sorted(refs)),
            attributions=None if source_version == 2 else (carried or {}).get(cid, ()),
        )
        captures[cid] = (*nodes, value)
        for ref in refs:
            holders[ref] = tuple(sorted({*holders.get(ref, ()), cid}))
        if cid not in unregistered:
            admissions.append(AdmissionRecord(manifests[cid], provenance, "actor"))
    read = SimpleNamespace(
        corpus_of=lambda ref: holders[ref][0] if ref in holders else None,
        holders_of=lambda ref: holders.get(ref, ()),
        captured=lambda: tuple(sorted(captures)),
        captured_manifest=manifests.__getitem__,
        captured_records=captures.__getitem__,
        get=lambda ref: next(n for n in captures[holders[ref][0]] if n.id == ref),
    )
    return cast(Any, read), RegistryView(tuple(admissions), ()), captures


@pytest.mark.parametrize("version", [2, 3])
def test_local_holdings(version):
    import beliefs.publish as act

    read, registry, _ = capture_fixture(
        {"a" * 32: (Fresh(), ("run:a",)), "b" * 32: (ForkOf("a" * 32, "c" * 64), ("run:b",))}
    )
    assert act._selected_attributions(read, registry, ("run:a", "run:b"), pin(version)) == (
        None if version == 2 else ()
    )


@pytest.mark.parametrize("kind", sorted(stored.WORLD_KINDS))
def test_first_carry(kind):
    import beliefs.publish as act

    cid = "a" * 32
    read, registry, _ = capture_fixture({cid: (ReplicaOf(cid), (kind + ":a",))})
    assert act._selected_attributions(read, registry, (kind + ":a",), pin(3)) == ((kind + ":a", cid, marker_uid(cid)),)


def test_forwarded_origin():
    import beliefs.publish as act

    cid = "a" * 32
    read, registry, _ = capture_fixture({cid: (ReplicaOf(cid), ("run:a",))}, source_version=3, carried={cid: (ORIGIN,)})
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == (ORIGIN,)


def test_selection_scope():
    import beliefs.publish as act

    cid = "a" * 32
    extra = ("run:b", "e" * 32, "f" * 32)
    read, registry, _ = capture_fixture(
        {cid: (ReplicaOf(cid), ("run:a", "run:b"))}, source_version=3, carried={cid: (ORIGIN, extra)}
    )
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == (ORIGIN,)


def test_distinct_holders():
    import beliefs.publish as act

    a, b = "a" * 32, "b" * 32
    read, registry, _ = capture_fixture({b: (ReplicaOf(b), ("run:b",)), a: (ReplicaOf(a), ("run:a",))})
    assert act._selected_attributions(read, registry, ("run:a", "run:b"), pin(3)) == (
        ("run:a", a, marker_uid(a)),
        ("run:b", b, marker_uid(b)),
    )


def test_v2_refusal():
    import beliefs.publish as act

    a, b = "a" * 32, "b" * 32
    read, registry, _ = capture_fixture({b: (ReplicaOf(b), ("run:b",)), a: (ReplicaOf(a), ("run:a",))})
    with pytest.raises(PublicationRefused) as caught:
        act._selected_attributions(read, registry, ("run:a", "run:b"), pin(2))
    assert caught.value.reason == "attribution-contract-unpinned" and caught.value.corpus_ids == (a, b)


def test_markerless_replica():
    import beliefs.publish as act

    a = "a" * 32
    read, registry, captures = capture_fixture({a: (ReplicaOf(a), ("run:a",))})
    captures[a] = captures[a][:-1]
    with pytest.raises(PublicationRefused) as caught:
        act._selected_attributions(read, registry, ("run:a",), pin(3))
    assert (caught.value.reason, caught.value.corpus_ids, caught.value.refs, caught.value.field) == (
        "attribution-source-invalid",
        (a,),
        ("run:a",),
        "marker-absent",
    )


@pytest.mark.parametrize("version", [2, 3])
@pytest.mark.parametrize("provenance", [Fresh(), ReplicaOf("a" * 32)])
def test_missing_holder(version, provenance):
    import beliefs.publish as act

    a = "a" * 32
    read, _, _ = capture_fixture({a: (provenance, ("run:a", "run:b"))})
    with pytest.raises(PublicationRefused) as caught:
        act._selected_attributions(read, RegistryView((), ()), ("run:b", "run:a"), pin(version))
    assert (caught.value.reason, caught.value.corpus_ids, caught.value.refs) == (
        "attribution-holder-unregistered",
        (a,),
        ("run:a", "run:b"),
    )


def test_invalid_source_order():
    import beliefs.publish as act

    a, b = "a" * 32, "b" * 32
    read, registry, captures = capture_fixture({b: (ReplicaOf(b), ("run:b",)), a: (ReplicaOf(a), ("run:a",))})
    captures[a] = captures[a][:-1]
    captures[b] = (
        *captures[b],
        marker_record(intent(event_token="c" * 32), world_id="d" * 32, epoch="f" * 64, selection=("run:b",)),
    )
    with pytest.raises(PublicationRefused) as caught:
        act._selected_attributions(read, registry, ("run:b", "run:a"), pin(3))
    assert (caught.value.corpus_ids, caught.value.field) == ((a,), "marker-absent")


def test_admission_before_layout():
    import beliefs.publish as act

    a, b = "a" * 32, "b" * 32
    read, registry, captures = capture_fixture({a: (ReplicaOf(a), ("run:a",)), b: (ReplicaOf(b), ("run:b",))})
    captures[a] = captures[a][:-1]
    registry = RegistryView((registry.admissions[0],), ())
    with pytest.raises(PublicationRefused) as caught:
        act._selected_attributions(read, registry, ("run:a", "run:b"), pin(3))
    assert caught.value.reason == "attribution-holder-unregistered" and caught.value.corpus_ids == (b,)


def test_held_capture(monkeypatch):
    import beliefs.publish as act

    a = "a" * 32
    read, registry, _ = capture_fixture({a: (ReplicaOf(a), ("run:a",))})
    calls = []
    records_at = read.captured_records
    manifest_at = read.captured_manifest
    read.captured_records = lambda cid: calls.append(("records", cid)) or records_at(cid)
    read.captured_manifest = lambda cid: calls.append(("manifest", cid)) or manifest_at(cid)
    monkeypatch.setattr(act.ReadView, "opened_at", lambda *args: pytest.fail("live root reopened"))
    value = act._selected_attributions(read, registry, ("run:a",), pin(3))
    assert value is not None and value[0][1] == a
    assert calls == [("records", a), ("manifest", a)]


def test_legacy_source():
    import beliefs.publish as act

    a = "a" * 32
    read, registry, _ = capture_fixture({a: (ReplicaOf(a), ("run:a",))})
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == (("run:a", a, marker_uid(a)),)
    read, registry, _ = capture_fixture({a: (ReplicaOf(a), ("run:a",))}, source_version=3, carried={a: (ORIGIN,)})
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == (ORIGIN,)


# --- attribution over holders -----------------------------------------------------

A, B, C, D, E = ("a" * 32, "b" * 32, "c" * 32, "d" * 32, "e" * 32)
"""Publication corpus ids: a replica of a publication carries that publication's corpus id."""


def _origin(cid):
    return (cid, marker_uid(cid))


def _claim(ref, cid):
    return (ref, cid, marker_uid(cid))


def _ambiguous(read, registry, selected):
    import beliefs.publish as act

    with pytest.raises(PublicationRefused) as caught:
        act._selected_attributions(read, registry, selected, pin(3))
    return caught.value


def test_own_holder_wins_over_a_carried_copy():
    """An own holder beside a carried copy yields no entry (own holder wins), under v2 and v3."""
    import beliefs.publish as act

    for provenance in (Fresh(), ForkOf(C, "c" * 64)):
        read, registry, _ = capture_fixture({A: (provenance, ("run:a",)), B: (ReplicaOf(B), ("run:a",))})
        assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == ()
        assert act._selected_attributions(read, registry, ("run:a",), pin(2)) is None
    read, registry, captures = capture_fixture({A: (ReplicaOf(A), ("run:a",)), B: (ReplicaOf(B), ("run:a",))})
    captures[A] = captures[A][:-1]  # a declared markerless holder is own
    assert act._selected_attributions(read, registry, ("run:a",), pin(3), own_corpora=frozenset({A})) == ()
    assert act._selected_attributions(read, registry, ("run:a",), pin(2), own_corpora=frozenset({A})) is None


def test_carriers_agree():
    """Two carriers yielding one triple forward it (carriers agree); the forwarded entry and a
    first carry of the same origin agree."""
    import beliefs.publish as act

    read, registry, _ = capture_fixture(
        {B: (ReplicaOf(B), ("run:a",)), C: (ReplicaOf(C), ("run:a",))},
        source_version=3,
        carried={B: (ORIGIN,), C: (ORIGIN,)},
    )
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == (ORIGIN,)
    read, registry, _ = capture_fixture(
        {A: (ReplicaOf(A), ("run:a",)), C: (ReplicaOf(C), ("run:a",))},
        source_version=3,
        carried={A: (), C: (_claim("run:a", A),)},
    )
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == (_claim("run:a", A),)


def test_earliest_origin(monkeypatch):
    """Earliest origin: the claim whose marker every other claimed marker supersedes."""
    import beliefs.publish as act

    chain = {C: (_origin(A),), D: (_origin(C),), E: (_origin(A),)}  # P3 ⊐ P1, P7 ⊐ P3, P3' ⊐ P1
    # P1 / P3: B re-adopts A's update beside P1.
    read, registry, _ = capture_fixture(
        {A: (ReplicaOf(A), ("run:a",)), C: (ReplicaOf(C), ("run:a",))}, source_version=3, supersedes=chain
    )
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == (_claim("run:a", A),)
    # B's re-adopted own P2 (carrying run:a attributed to P1) beside P1 and P3.
    read, registry, _ = capture_fixture(
        {A: (ReplicaOf(A), ("run:a",)), B: (ReplicaOf(B), ("run:a",)), C: (ReplicaOf(C), ("run:a",))},
        source_version=3,
        carried={B: (_claim("run:a", A),)},
        supersedes={**chain, B: (_origin(A),)},
    )
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == (_claim("run:a", A),)
    # A third party holding P2 and P3 but not P1.
    read, registry, _ = capture_fixture(
        {B: (ReplicaOf(B), ("run:a",)), C: (ReplicaOf(C), ("run:a",))},
        source_version=3,
        carried={B: (_claim("run:a", A),)},
        supersedes={**chain, B: (_origin(A),)},
    )
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == (_claim("run:a", A),)
    # Sibling tips P3 and P3' over P1.
    read, registry, _ = capture_fixture(
        {A: (ReplicaOf(A), ("run:a",)), C: (ReplicaOf(C), ("run:a",)), E: (ReplicaOf(E), ("run:a",))},
        source_version=3,
        supersedes=chain,
    )
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == (_claim("run:a", A),)
    # P7 → P3 → P1, P3 an idle replica holding no selected record: read only when the earliest origin is selected.
    read, registry, _ = capture_fixture(
        {A: (ReplicaOf(A), ("run:a",)), C: (ReplicaOf(C), ("run:c",)), D: (ReplicaOf(D), ("run:a",))},
        source_version=3,
        supersedes=chain,
    )
    calls = []
    records_at = read.captured_records
    read.captured_records = lambda cid: calls.append(cid) or records_at(cid)
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == (_claim("run:a", A),)
    assert C in calls
    # The idle replica's invalid marker refuses, naming it with empty refs, only when the earliest-origin step is reached.
    read, registry, captures = capture_fixture(
        {A: (ReplicaOf(A), ("run:a",)), C: (ReplicaOf(C), ("run:c",)), D: (ReplicaOf(D), ("run:a",))},
        source_version=3,
        supersedes=chain,
    )
    captures[C] = captures[C][:-1]
    refused = _ambiguous(read, registry, ("run:a",))
    assert (refused.reason, refused.corpus_ids, refused.refs, refused.field) == (
        "attribution-source-invalid",
        (C,),
        (),
        "marker-absent",
    )
    read, registry, captures = capture_fixture(
        {A: (ReplicaOf(A), ("run:a",)), B: (Fresh(), ("run:a",)), C: (ReplicaOf(C), ("run:c",))},
        source_version=3,
        supersedes=chain,
    )
    captures[C] = captures[C][:-1]
    assert act._selected_attributions(read, registry, ("run:a",), pin(3)) == ()  # the own-holder rule settled it


def test_ambiguous_refuses():
    """Ambiguity: unrelated origins, and a chain whose intermediate is unheld, refuse
    `attribution-ambiguous` carrying the claims."""
    read, registry, _ = capture_fixture(
        {B: (ReplicaOf(B), ("run:a",)), C: (ReplicaOf(C), ("run:a",))}, source_version=3
    )
    refused = _ambiguous(read, registry, ("run:a",))
    assert (refused.reason, refused.refs, refused.corpus_ids) == ("attribution-ambiguous", ("run:a",), (B, C))
    assert refused.field == ",".join(f"{cid}:{marker_uid(cid)}" for cid in (B, C))
    read, registry, _ = capture_fixture(
        {A: (ReplicaOf(A), ("run:a",)), D: (ReplicaOf(D), ("run:a",))},
        source_version=3,
        supersedes={D: (_origin(C),)},  # P7 ⊐ P3, and P3 is not held
    )
    refused = _ambiguous(read, registry, ("run:a",))
    assert (refused.reason, refused.refs, refused.corpus_ids) == ("attribution-ambiguous", ("run:a",), (A, D))


def test_order_independent():
    """Captures and admissions supplied in both orders, each putting a different replica
    holder first, yield equal tuples."""
    import beliefs.publish as act

    chain = {C: (_origin(A),)}
    results = []
    for order in ((A, C), (C, A)):
        read, registry, _ = capture_fixture(
            {cid: (ReplicaOf(cid), ("run:a",)) for cid in order}, source_version=3, supersedes=chain
        )
        assert [record.corpus_id for record in registry.admissions] == list(order)
        results.append(act._selected_attributions(read, registry, ("run:a",), pin(3)))
    assert results[0] == results[1] == (_claim("run:a", A),)


def test_v2_narrowing():
    """Under v2 the refusal names only replica holders of a carried selected record."""
    import beliefs.publish as act

    read, registry, _ = capture_fixture({A: (Fresh(), ("run:a",)), B: (ReplicaOf(B), ("run:a", "run:b"))})
    with pytest.raises(PublicationRefused) as caught:
        act._selected_attributions(read, registry, ("run:a", "run:b"), pin(2))
    assert caught.value.reason == "attribution-contract-unpinned" and caught.value.corpus_ids == (B,)
    read, registry, _ = capture_fixture({A: (Fresh(), ("run:a",)), B: (ReplicaOf(B), ("run:a",))})
    assert act._selected_attributions(read, registry, ("run:a",), pin(2)) is None
    read, registry, _ = capture_fixture(
        {A: (Fresh(), ("run:a",)), B: (ReplicaOf(B), ("run:a",)), C: (ReplicaOf(C), ("run:c",))}
    )
    with pytest.raises(PublicationRefused) as caught:
        act._selected_attributions(read, registry, ("run:a", "run:c"), pin(2))
    assert caught.value.corpus_ids == (C,)


@pytest.mark.parametrize("source_version,entries", [(2, (ORIGIN,)), (3, None)])
def test_source_release(source_version, entries):
    import beliefs.publish as act

    a = "a" * 32
    read, registry, captures = capture_fixture({a: (ReplicaOf(a), ("run:a",))}, source_version=source_version)
    captures[a] = (*captures[a][:-1], marker(entries))
    with pytest.raises(PublicationRefused) as caught:
        act._selected_attributions(read, registry, ("run:a",), pin(3))
    assert (caught.value.reason, caught.value.field, caught.value.corpus_ids) == (
        "attribution-source-invalid",
        "marker-malformed",
        (a,),
    )


from dataclasses import replace

from coordination_fixtures import raw_coordination_node

from beliefs.errors import RegistryMalformed
from beliefs.intents.publish import Destination
from beliefs.report import RequestCorrupt
from beliefs.world import StatusRecord, WorldConfig


class Prepared(Exception):
    pass


def wrapper_fixture(tmp_path, monkeypatch, *, writer_version=3, source_version=2):
    import beliefs.publish as act

    a, b = "a" * 32, "b" * 32
    read, registry, captures = capture_fixture(
        {b: (ReplicaOf(b), ("run:b",)), a: (ReplicaOf(a), ("run:a",))}, source_version=source_version
    )
    writer = writer_at(tmp_path / "written", writer_version)
    calls = []
    world = SimpleNamespace(
        config=WorldConfig(tmp_path / "world", "e" * 32, ()), registry=lambda: calls.append("scan") or registry
    )
    project = raw_coordination_node("project", "f" * 32, "d" * 32)
    resolver = SimpleNamespace(mounted=lambda: (writer.root,), resolve=lambda address: project)
    view = coordination_revision(project, shared_view_kinds=()).address
    selection = SimpleNamespace(
        complete=True, selected=("run:a", "run:b"), contributing=(a, b), absent=(), unresolved=()
    )
    read.resolve = lambda ref: ref if ref in selection.selected else None
    monkeypatch.setattr(act, "current_epoch", lambda world: SimpleNamespace(packaging_identity="c" * 64))
    monkeypatch.setattr(act, "open_world_view", lambda world, epoch: read)
    monkeypatch.setattr(act, "evaluate_query", lambda read, query: selection)

    def opening(*args, **kwargs):
        calls.append("intent")
        raise Prepared

    monkeypatch.setattr(act, "_open_publication", opening)
    ops, dest = tmp_path / "ops", tmp_path / "dest"
    ops.mkdir()
    dest.mkdir()

    def run(*, own_corpora=frozenset()):
        return act.publish(
            writer,
            cast(Any, resolver),
            cast(Any, world),
            view=view,
            destination=Destination.local(str(dest)),
            operations_root=ops,
            staging_profile=coordination_profile(None, version=writer_version),
            clock=lambda: "2026-10-02T00:00:00Z",
            seam=cast(Any, None),
            own_corpora=own_corpora,
        )

    return SimpleNamespace(
        run=run,
        resolver=resolver,
        view=view,
        read=read,
        registry=registry,
        captures=captures,
        calls=calls,
        world=world,
        ops=ops,
        writer=writer,
        a=a,
        b=b,
    )


def test_v2_pin_precedence(tmp_path, monkeypatch):
    s = wrapper_fixture(tmp_path, monkeypatch, writer_version=2, source_version=3)
    before = tuple(s.writer.read_view.iter_stored())
    with pytest.raises(PublicationRefused) as caught:
        s.run()
    assert caught.value.reason == "pins-disagree" and caught.value.field == "coordination"
    assert s.calls == [] and list(s.ops.iterdir()) == [] and tuple(s.writer.read_view.iter_stored()) == before


def test_before_intent(tmp_path, monkeypatch):
    s = wrapper_fixture(tmp_path, monkeypatch, writer_version=2)
    before = tuple(s.writer.read_view.iter_stored())
    with pytest.raises(PublicationRefused) as caught:
        s.run()
    assert caught.value.reason == "attribution-contract-unpinned" and caught.value.corpus_ids == (s.a, s.b)
    assert s.calls == ["scan"] and list(s.ops.iterdir()) == [] and tuple(s.writer.read_view.iter_stored()) == before


@pytest.mark.parametrize(
    "scenario", ["retired", "scan-error", "missing-replica", "missing-fresh-v2", "missing-fresh-v3"]
)
def test_registry_boundary(tmp_path, monkeypatch, scenario):
    import beliefs.publish as act

    version = 2 if scenario == "missing-fresh-v2" else 3
    s = wrapper_fixture(tmp_path, monkeypatch, writer_version=version)
    registry = s.registry
    if scenario == "retired":
        registry = RegistryView(registry.admissions, (StatusRecord(s.a, "retired", "actor"),))
    elif scenario.startswith("missing"):
        if "fresh" in scenario:
            registry = RegistryView(tuple(replace(row, provenance=Fresh()) for row in registry.admissions[1:]), ())
        else:
            registry = RegistryView(registry.admissions[1:], ())
    error = RegistryMalformed("preparation scan")

    def scan():
        s.calls.append("scan")
        if scenario == "scan-error":
            raise error
        return registry

    s.world.registry = scan
    if scenario == "retired":
        seen = []
        original = act._selected_attributions

        def selected(read, scanned, refs, coordination_pin, *, own_corpora=frozenset()):
            assert scanned.statuses == (StatusRecord(s.a, "retired", "actor"),)
            result = original(read, scanned, refs, coordination_pin, own_corpora=own_corpora)
            assert result is not None
            seen.extend(result)
            return result

        monkeypatch.setattr(act, "_selected_attributions", selected)
        with pytest.raises(Prepared):
            s.run()
        assert len(seen) == 2 and seen[0][1] == s.a
        assert s.calls == ["scan", "intent"]
    elif scenario == "scan-error":
        with pytest.raises(RegistryMalformed) as caught:
            s.run()
        assert caught.value is error and s.calls == ["scan"]
    else:
        with pytest.raises(PublicationRefused) as caught:
            s.run()
        assert caught.value.reason == "attribution-holder-unregistered" and caught.value.corpus_ids == (s.b,)
        assert s.calls == ["scan"]
    assert list(s.ops.iterdir()) == []


def frozen_attempt(tmp_path, *, destination=None, entries=(ORIGIN,), coordination_pin=None):
    from beliefs.publish_request import PublishRequest, Snapshot, staging_world_id_for

    value = intent(destination=destination or intent().destination)
    snapshot = Snapshot(value.event_token, records(), entries)
    request = PublishRequest(
        value.event_token,
        value.view,
        value.destination,
        "b" * 64,
        "a" * 32,
        CorpusPins("science:" + "b" * 64, {"coordination": coordination_pin or pin(3)}),
        snapshot.identity(),
        staging_world_id_for(value.event_token),
    )
    return cast(
        Any, SimpleNamespace(opened=SimpleNamespace(intent=value), request=request, snapshot=snapshot, op=tmp_path)
    )


def test_local_frozen_marker(tmp_path, monkeypatch):
    import beliefs.publish as act

    a = frozen_attempt(tmp_path)
    monkeypatch.setattr(act, "_selected_attributions", lambda *args: pytest.fail("origin lookup on reconstruction"))
    for name in ("open_world_view", "current_epoch", "load_manifest"):
        monkeypatch.setattr(act, name, lambda *args: pytest.fail("source read on reconstruction"))
    node = act._expected_marker(a)
    assert node.facets["coordination"]["published_from"]["attributions"] == [list(ORIGIN)]


def test_remote_frozen_marker(tmp_path, monkeypatch):
    import beliefs.publish as act

    a = frozen_attempt(tmp_path, destination=Destination.remote("https://remote.test/pub"))
    monkeypatch.setattr(
        act, "_selected_attributions", lambda *args: pytest.fail("origin lookup on remote reconstruction")
    )
    for name in ("open_world_view", "current_epoch", "load_manifest"):
        monkeypatch.setattr(act, name, lambda *args: pytest.fail("source read on remote reconstruction"))
    node = act._expected_marker(a)
    assert node.facets["coordination"]["published_from"]["attributions"] == [list(ORIGIN)]


@pytest.mark.parametrize("change", ["origin", "malformed"])
def test_snapshot_tamper(tmp_path, change):
    import beliefs.publish as act
    from beliefs.publish_request import encode_request

    a = frozen_attempt(tmp_path)
    (tmp_path / "request.v1").write_bytes(encode_request(a.request))
    value = a.snapshot.projection()
    value["attributions"] = [["run:a", "e" * 32, "d" * 32]] if change == "origin" else [["run:a", "bad", "d" * 32]]
    (tmp_path / "selection.v1").write_bytes(v1.encode(value))
    assert act._load(tmp_path, a.opened) == RequestCorrupt(
        "snapshot-mismatch" if change == "origin" else "snapshot-undecodable"
    )


@pytest.mark.parametrize(
    "entries,version", [(None, 3), ((), 2), ((), 1), (None, 1), ((), None), (None, None), ((), "unsupported")]
)
def test_snapshot_pin(tmp_path, entries, version):
    import beliefs.publish as act
    from beliefs.publish_request import encode_request, encode_snapshot

    a = frozen_attempt(tmp_path, entries=entries)
    domains = {} if version is None else {"coordination": "unsupported" if version == "unsupported" else pin(version)}
    request = replace(a.request, pins=CorpusPins(a.request.pins.science_contract, domains))
    (tmp_path / "request.v1").write_bytes(encode_request(request))
    (tmp_path / "selection.v1").write_bytes(encode_snapshot(a.snapshot))
    assert act._load(tmp_path, a.opened) == RequestCorrupt("snapshot-pin-disagrees")
    good = replace(
        request, pins=CorpusPins(request.pins.science_contract, {"coordination": pin(2 if entries is None else 3)})
    )
    (tmp_path / "request.v1").write_bytes(encode_request(good))
    assert act._load(tmp_path, a.opened) == (good, a.snapshot)


@pytest.mark.parametrize("version,entries", [(2, (ORIGIN,)), (3, None), (2, None), (3, ())])
def test_remote_release(tmp_path, monkeypatch, version, entries):
    import beliefs.publish as act
    from beliefs.publish_request import TransportMark

    node = marker(entries)
    path = tmp_path / "marker.md"
    path.write_text(node_to_markdown(node))
    manifest = CorpusManifest(2, "a" * 32, pins_for(coordination_profile(None, version=version)))
    mark = TransportMark(
        intent().event_token, Destination.remote("https://remote.test/pub"), "a" * 32, node.uid, "b" * 64, 1
    )
    monkeypatch.setattr(act, "_marker_path", lambda *args: path)
    monkeypatch.setattr(act, "load_manifest", lambda *args: manifest)
    remote = SimpleNamespace(op=tmp_path)
    assert act._marker_agrees(cast(Any, remote), mark) == ((version == 3) == (entries is not None))


def test_a_v4_writer_stages_an_attributed_marker_under_the_v3_rule(tmp_path):
    writer = writer_at(tmp_path, 4)
    writer._stage_marker(marker((ORIGIN,)))
    assert writer.read_view.get(marker((ORIGIN,)).id).id == marker((ORIGIN,)).id


def test_v4_destination_pins_use_the_written_root_and_the_v3_attribution_rule():
    from beliefs.publish_request import ATTRIBUTING_COORDINATION, PUBLISHING_COORDINATION, derive_pins

    assert pin(4) in PUBLISHING_COORDINATION and {pin(3), pin(4)} == ATTRIBUTING_COORDINATION
    base = "science:" + "b" * 64
    sources = {
        "b": CorpusPins(base, {"coordination": pin(3), "physics": "physics:" + "a" * 64}),
        "a": CorpusPins(base, {"coordination": pin(2), "biology": "biology:" + "c" * 64}),
    }
    value = derive_pins(sources, CorpusPins(base, {"coordination": pin(4)}))
    assert dict(value.domains) == {
        "coordination": pin(4),
        "physics": "physics:" + "a" * 64,
        "biology": "biology:" + "c" * 64,
    }


def _mismatched_assessment(assessment_id: str = "assessment:a") -> Node:
    """A current assessment whose `produced_by` edge disagrees with its facet."""
    from fixtures_cut3 import typed_target
    from nodes.core.relations import Relation

    slug = assessment_id.split(":", 1)[1]
    node = stored.assessment_node(
        slug,
        title="mismatched",
        spec="analysis-spec:s1",
        run="run:a",
        proposition="proposition:p1",
        outcome="supported",
        interpretation_rule="median-difference/v1",
        target=typed_target(),
    )
    node.relations = [
        Relation(source=node.id, predicate=stored.PRODUCED_BY, target="run:other")
        if r.predicate == stored.PRODUCED_BY
        else r
        for r in node.relations
    ]
    return node


def test_signature_refused_on_faulty_selected_run_before_intent(tmp_path, monkeypatch):
    from nodes.core.relations import Relation

    import beliefs.publish as act
    from beliefs.world import load_manifest

    s = wrapper_fixture(tmp_path, monkeypatch, writer_version=3)
    s.read.get("run:b").relations.append(Relation(source="run:b", predicate="frobs", target="run:b"))

    with pytest.raises(PublicationRefused) as preview_caught:
        act.publication_preview(
            cast(Any, s.world),
            cast(Any, s.resolver),
            s.view,
            own_pins=load_manifest(s.writer.root).profile,
        )
    assert preview_caught.value.reason == "signature-refused"
    assert preview_caught.value.refs == ("run:b",)

    before = tuple(s.writer.read_view.iter_stored())
    with pytest.raises(PublicationRefused) as caught:
        s.run()
    assert caught.value.reason == "signature-refused"
    assert caught.value.refs == ("run:b",)
    assert s.calls == []
    assert not (s.ops / "publish").exists() and list(s.ops.iterdir()) == []
    assert tuple(s.writer.read_view.iter_stored()) == before


def test_signature_refused_on_assessment_edge_mismatch_and_sorted_refs(tmp_path, monkeypatch):
    from nodes.core.relations import Relation

    import beliefs.publish as act
    from beliefs.world import load_manifest

    s = wrapper_fixture(tmp_path, monkeypatch, writer_version=3)
    bad_assessment = _mismatched_assessment("assessment:a")
    s.captures[s.a] = (bad_assessment, *s.captures[s.a])
    orig_get = s.read.get
    s.read.get = lambda ref: bad_assessment if ref == bad_assessment.id else orig_get(ref)
    orig_holders = s.read.holders_of
    s.read.holders_of = lambda ref: (s.a,) if ref == bad_assessment.id else orig_holders(ref)
    orig_resolve = s.read.resolve
    s.read.resolve = lambda ref: (
        ref if ref in {bad_assessment.id, "proposition:p1", "run:a", "run:other"} else orig_resolve(ref)
    )
    orig_eval = act.evaluate_query
    sel_only_assessment = SimpleNamespace(
        complete=True, selected=(bad_assessment.id, "run:a", "run:b"), contributing=(s.a, s.b), absent=(), unresolved=()
    )
    monkeypatch.setattr(act, "evaluate_query", lambda read, query: sel_only_assessment)
    monkeypatch.setattr(act, "closure_missing", lambda read, selected: ())

    # Assessment mismatch alone triggers signature-refused naming the assessment.
    with pytest.raises(PublicationRefused) as single:
        act.publication_preview(
            cast(Any, s.world),
            cast(Any, s.resolver),
            s.view,
            own_pins=load_manifest(s.writer.root).profile,
        )
    assert single.value.reason == "signature-refused"
    assert single.value.refs == (bad_assessment.id,)

    # Multiple faulty records are returned sorted in refs.
    s.read.get("run:b").relations.append(Relation(source="run:b", predicate="frobs", target="run:b"))
    with pytest.raises(PublicationRefused) as both:
        act.publication_preview(
            cast(Any, s.world),
            cast(Any, s.resolver),
            s.view,
            own_pins=load_manifest(s.writer.root).profile,
        )
    assert both.value.reason == "signature-refused"
    assert both.value.refs == (bad_assessment.id, "run:b")
    _ = orig_eval


def test_conforming_selection_previews_cleanly(tmp_path, monkeypatch):
    import beliefs.publish as act
    from beliefs.world import load_manifest

    s = wrapper_fixture(tmp_path, monkeypatch, writer_version=3)
    preview = act.publication_preview(
        cast(Any, s.world),
        cast(Any, s.resolver),
        s.view,
        own_pins=load_manifest(s.writer.root).profile,
    )
    assert preview.selected == ("run:a", "run:b")


@pytest.mark.parametrize("shape", ["valid", "succeeded-by", "reordered-edges"])
def test_publication_preview_enforces_controlled_retraction_shape(tmp_path, monkeypatch, shape):
    from authority import ACTOR
    from nodes.core.relations import Relation

    import beliefs.publish as act
    from beliefs.world import load_manifest

    s = wrapper_fixture(tmp_path, monkeypatch, writer_version=3)
    route = stored.RouteTarget("dataset:d", "dataset:d", "1" * 64, "route:1")
    successor = stored.retraction_node(
        title="successor",
        target=route,
        reason="authored-error",
        rationale="corrected",
        grounds=("source:g1", "source:g2"),
        actor=ACTOR,
        event_token="ret-succ",
    )
    retraction = stored.retraction_node(
        title="retraction",
        target=route,
        reason="authored-error",
        rationale="superseded",
        grounds=("source:g2", "source:g1"),
        actor=ACTOR,
        event_token="ret-prev",
        successor=successor.id,
    )
    if shape == "succeeded-by":
        retraction.relations.append(Relation(source=retraction.id, predicate=stored.SUCCEEDED_BY, target=successor.id))
    elif shape == "reordered-edges":
        retraction.relations.reverse()

    extra = {successor.id: successor, retraction.id: retraction}
    s.captures[s.b] = (successor, retraction, *s.captures[s.b])
    orig_get = s.read.get
    s.read.get = lambda ref: extra[ref] if ref in extra else orig_get(ref)
    orig_holders = s.read.holders_of
    s.read.holders_of = lambda ref: (s.b,) if ref in extra else orig_holders(ref)
    orig_resolve = s.read.resolve
    s.read.resolve = lambda ref: ref if ref in extra else orig_resolve(ref)
    sel = SimpleNamespace(
        complete=True,
        selected=tuple(sorted(("run:a", "run:b", successor.id, retraction.id))),
        contributing=(s.a, s.b),
        absent=(),
        unresolved=(),
    )
    monkeypatch.setattr(act, "evaluate_query", lambda read, query: sel)
    monkeypatch.setattr(act, "closure_missing", lambda read, selected: ())
    monkeypatch.setattr(act, "_selected_attributions", lambda *args, **kwargs: ())

    if shape == "valid":
        preview = act.publication_preview(
            cast(Any, s.world),
            cast(Any, s.resolver),
            s.view,
            own_pins=load_manifest(s.writer.root).profile,
        )
        assert retraction.id in preview.selected
    else:
        with pytest.raises(PublicationRefused) as caught:
            act.publication_preview(
                cast(Any, s.world),
                cast(Any, s.resolver),
                s.view,
                own_pins=load_manifest(s.writer.root).profile,
            )
        assert caught.value.reason == "retraction-shape-refused"
        assert caught.value.refs == (retraction.id,)
