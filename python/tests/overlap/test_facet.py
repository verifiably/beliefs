"""The dataset-overlap facet: one canonical spelling, one id, nothing coerced."""

import json
from hashlib import sha256
from itertools import product
from typing import Any

import pytest

from beliefs.dataset_overlap import (
    DATASET_OVERLAP_DOMAIN,
    RELATIONS,
    UNIT_BASES,
    UNITS,
    UNRESOLVED_BASIS,
    ComparisonEvidence,
    DatasetOverlap,
    dataset_overlap,
    dataset_overlap_from_facet,
    dataset_overlap_from_json,
    is_dataset_address,
)
from beliefs.errors import MalformedRecord
from beliefs.identity import v1

LOW = "dataset:sha256:" + "1" * 64
HIGH = "dataset:sha256:" + "f" * 64
EVIDENCE = {
    "locator": "report:array-comparison",
    "sha256": "a" * 64,
    "span": "rows 1-541",
    "method": "identity-group/v1",
}


def facet(**changes: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "left": LOW,
        "right": HIGH,
        "unit": "measurement",
        "relation": "shared",
        "basis": "measurement-match",
        "evidence": dict(EVIDENCE),
        "recorded_by": "curator:mm",
    }
    base.update(changes)
    return base


def built(**changes: Any) -> DatasetOverlap:
    return dataset_overlap(**facet(**changes))


class TestOrientation:
    @pytest.mark.parametrize(
        "given,stored",
        [
            ("left-in-right", "right-in-left"),
            ("right-in-left", "left-in-right"),
            ("shared", "shared"),
            ("disjoint", "disjoint"),
        ],
    )
    def test_the_builder_swaps_reversed_sides_and_the_nesting_direction_with_them(self, given, stored):
        reversed_input = built(left=HIGH, right=LOW, relation=given)
        assert (reversed_input.left, reversed_input.right, reversed_input.relation) == (LOW, HIGH, stored)
        assert reversed_input == built(relation=stored)
        assert reversed_input.id == built(relation=stored).id

    def test_unknown_keeps_its_relation_when_reversed(self):
        reversed_input = built(left=HIGH, right=LOW, relation="unknown", basis=UNRESOLVED_BASIS)
        assert (reversed_input.left, reversed_input.relation) == (LOW, "unknown")

    def test_a_stored_reversal_is_refused_not_reoriented(self):
        with pytest.raises(MalformedRecord, match="ascending byte order"):
            dataset_overlap_from_facet(facet(left=HIGH, right=LOW, relation="left-in-right"))

    def test_equal_sides_are_refused_by_builder_and_reader(self):
        with pytest.raises(MalformedRecord, match="one dataset"):
            built(right=LOW)
        with pytest.raises(MalformedRecord, match="one dataset"):
            dataset_overlap_from_facet(facet(right=LOW))


class TestUnitsAndBases:
    @pytest.mark.parametrize(
        "unit,relation,basis",
        list(product(UNITS, RELATIONS, (*UNIT_BASES.values(), UNRESOLVED_BASIS))),
    )
    def test_only_the_units_own_basis_or_unresolved_for_unknown_is_accepted(self, unit, relation, basis):
        allowed = basis == (UNRESOLVED_BASIS if relation == "unknown" else UNIT_BASES[unit])
        if allowed:
            assert built(unit=unit, relation=relation, basis=basis).basis == basis
        else:
            with pytest.raises(MalformedRecord, match="basis"):
                built(unit=unit, relation=relation, basis=basis)

    @pytest.mark.parametrize("field,value", [("unit", "patient"), ("relation", "nested"), ("basis", "publication")])
    def test_values_outside_the_closed_sets_are_refused(self, field, value):
        with pytest.raises(MalformedRecord):
            dataset_overlap_from_facet(facet(**{field: value}))

    def test_positive_is_shared_or_either_nesting(self):
        assert [built(relation=r, basis="measurement-match").positive for r in RELATIONS if r != "unknown"] == [
            False,
            True,
            True,
            True,
        ]
        assert not built(relation="unknown", basis=UNRESOLVED_BASIS).positive


class TestExactFields:
    @pytest.mark.parametrize("field", sorted(facet()))
    def test_a_missing_field_is_refused(self, field):
        value = facet()
        del value[field]
        with pytest.raises(MalformedRecord, match="missing fields"):
            dataset_overlap_from_facet(value)

    @pytest.mark.parametrize("field", sorted(EVIDENCE))
    def test_a_missing_evidence_field_is_refused(self, field):
        evidence = dict(EVIDENCE)
        del evidence[field]
        with pytest.raises(MalformedRecord, match="missing fields"):
            dataset_overlap_from_facet(facet(evidence=evidence))

    def test_an_extra_field_is_refused_at_both_levels(self):
        with pytest.raises(MalformedRecord, match="unexpected fields"):
            dataset_overlap_from_facet(facet(count=541))
        with pytest.raises(MalformedRecord, match="unexpected fields"):
            dataset_overlap_from_facet(facet(evidence={**EVIDENCE, "count": "541"}))

    @pytest.mark.parametrize("field", sorted(facet()))
    def test_a_null_is_refused(self, field):
        with pytest.raises(MalformedRecord):
            dataset_overlap_from_facet(facet(**{field: None}))

    @pytest.mark.parametrize("field", sorted(EVIDENCE))
    def test_a_null_evidence_field_is_refused(self, field):
        with pytest.raises(MalformedRecord):
            dataset_overlap_from_facet(facet(evidence={**EVIDENCE, field: None}))

    class Text(str):
        """A str subclass: an exact-type check must refuse it."""

    @pytest.mark.parametrize(
        "field,value",
        [
            ("unit", 1),
            ("relation", True),
            ("left", b"dataset:sha256:" + b"1" * 64),
            ("recorded_by", ["curator:mm"]),
            ("evidence", [("locator", "x")]),
            ("relation", Text("shared")),
        ],
    )
    def test_no_value_is_coerced(self, field, value):
        with pytest.raises(MalformedRecord):
            dataset_overlap_from_facet(facet(**{field: value}))

    @pytest.mark.parametrize("value", [541, 5.41, True, Text("a" * 64)])
    def test_the_evidence_digest_is_not_coerced(self, value):
        with pytest.raises(MalformedRecord):
            dataset_overlap_from_facet(facet(evidence={**EVIDENCE, "sha256": value}))


class TestText:
    DECOMPOSED = "cafe\u0301"

    @pytest.mark.parametrize("field", ["locator", "span", "method"])
    def test_evidence_text_must_be_non_empty_nfc(self, field):
        with pytest.raises(MalformedRecord, match="NFC"):
            dataset_overlap_from_facet(facet(evidence={**EVIDENCE, field: self.DECOMPOSED}))
        with pytest.raises(MalformedRecord, match="empty"):
            dataset_overlap_from_facet(facet(evidence={**EVIDENCE, field: ""}))

    def test_recorded_by_must_be_a_non_empty_nfc_actor(self):
        with pytest.raises(MalformedRecord, match="NFC"):
            built(recorded_by=self.DECOMPOSED)
        with pytest.raises(MalformedRecord, match="empty"):
            built(recorded_by="")

    @pytest.mark.parametrize("field", ["left", "right"])
    def test_an_empty_address_is_refused(self, field):
        with pytest.raises(MalformedRecord, match="address"):
            dataset_overlap_from_facet(facet(**{field: ""}))


class TestDigests:
    @pytest.mark.parametrize(
        "address",
        [
            "dataset:sha256:" + "F" * 64,
            "dataset:sha256:" + "1" * 63,
            "dataset:sha256:" + "1" * 65,
            "sha256:" + "1" * 64,
            "dataset:" + "1" * 64,
            "source:sha256:" + "1" * 64,
        ],
    )
    def test_only_a_canonical_dataset_address_is_an_endpoint(self, address):
        assert not is_dataset_address(address)
        with pytest.raises(MalformedRecord, match="address"):
            built(left=address)

    @pytest.mark.parametrize("value", ["A" * 64, "a" * 63, "a" * 65, "sha256:" + "a" * 64, "g" * 64])
    def test_the_evidence_pin_is_64_lowercase_hex(self, value):
        with pytest.raises(MalformedRecord, match="64 lowercase hex"):
            dataset_overlap_from_facet(facet(evidence={**EVIDENCE, "sha256": value}))


class TestIdentity:
    def test_the_canonical_bytes_and_id_match_a_hand_built_facet(self):
        hand_built = (
            '{"basis":"measurement-match",'
            '"evidence":{"locator":"report:array-comparison","method":"identity-group/v1",'
            '"sha256":"' + "a" * 64 + '","span":"rows 1-541"},'
            '"left":"' + LOW + '","recorded_by":"curator:mm","relation":"shared",'
            '"right":"' + HIGH + '","unit":"measurement"}'
        ).encode("utf-8")
        value = built()
        assert v1.encode(value.facet()) == hand_built
        expected = sha256(DATASET_OVERLAP_DOMAIN.encode("utf-8") + b"\n" + hand_built).hexdigest()
        assert value.identity() == expected
        assert value.id == f"dataset-overlap:{expected}"

    def test_the_facet_round_trips(self):
        value = built(relation="left-in-right")
        assert dataset_overlap_from_facet(value.facet()) == value

    @pytest.mark.parametrize(
        "change",
        [
            {"unit": "file", "basis": "byte-identity"},
            {"relation": "disjoint"},
            {"recorded_by": "curator:other"},
            {"evidence": {**EVIDENCE, "sha256": "b" * 64}},
            {"evidence": {**EVIDENCE, "span": "rows 1-540"}},
        ],
    )
    def test_every_field_moves_the_id(self, change):
        assert built(**change).id != built().id

    def test_evidence_is_frozen(self):
        value = built()
        assert isinstance(value.evidence, ComparisonEvidence)
        with pytest.raises(AttributeError):
            value.evidence.sha256 = "b" * 64  # type: ignore[misc]
        value.facet()["evidence"]["sha256"] = "b" * 64  # type: ignore[index]
        assert value.evidence.sha256 == "a" * 64


class TestJson:
    def test_unpaired_surrogate_is_refused_before_identity(self):
        data = json.dumps(facet(evidence={**EVIDENCE, "span": "\ud800"})).encode()
        with pytest.raises(MalformedRecord, match="evidence.span"):
            dataset_overlap_from_json(data)

    def test_a_well_formed_object_reads(self):
        assert dataset_overlap_from_json(json.dumps(facet()).encode("utf-8")) == built()

    def test_a_repeated_top_level_key_is_refused_even_with_the_right_value_last(self):
        text = json.dumps(facet(relation="disjoint"))[:-1] + ', "relation": "shared"}'
        assert json.loads(text)["relation"] == "shared"  # what a plain reader would silently keep
        with pytest.raises(MalformedRecord, match="duplicate key 'relation'"):
            dataset_overlap_from_json(text.encode("utf-8"))

    def test_a_repeated_nested_key_is_refused(self):
        text = json.dumps(facet()).replace('"span"', '"sha256": "' + "b" * 64 + '", "span"')
        with pytest.raises(MalformedRecord, match="duplicate key 'sha256'"):
            dataset_overlap_from_json(text.encode("utf-8"))

    @pytest.mark.parametrize("raw", ["541", "5.41", "NaN"])
    def test_a_number_is_refused(self, raw):
        text = json.dumps(facet(recorded_by="X")).replace('"X"', raw)
        with pytest.raises(MalformedRecord, match="number"):
            dataset_overlap_from_json(text.encode("utf-8"))

    @pytest.mark.parametrize("data", [b"\xff", b"[1", b"[]", b"null"])
    def test_malformed_text_is_refused(self, data):
        with pytest.raises(MalformedRecord):
            dataset_overlap_from_json(data)
