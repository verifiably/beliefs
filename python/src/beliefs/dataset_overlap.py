"""Dataset-overlap assertions as pure values.

One assertion compares two **whole named dataset revisions** at one unit
(`file`, `measurement`, `sample` or `participant`), states one relation and
names the evidence code it rests on and the immutable evidence document it
cites. The facet is the complete record: two canonical dataset addresses in
ascending byte order, the unit, the relation, the basis, the four-field
evidence reference and the accountable writer. Its id is `dataset-overlap:`
plus the hex of `v1.digest("science.dataset-overlap.v1", facet)`.

**Orientation lives in the facet.** Only the builder (`dataset_overlap`)
accepts reversed sides: it swaps them and reverses a nesting relation with
them, so one comparison has one spelling and one id. A stored facet
(`dataset_overlap_from_facet`) is read exactly and a reversal is refused.

**Each unit has one positive basis.** `shared`, either nesting direction and
`disjoint` take the unit's own evidence code; `unknown` takes `unresolved`.
Every other combination is refused. What the issuer must have checked for
each code is the design's (overlap design §3); the kernel checks the typed
claim and its evidence reference, and never fetches or audits the cited
document.

Nothing here writes, resolves an endpoint or reads a corpus: the stored
builder, the write boundary and the audits build on these values.
"""

from __future__ import annotations

import json
import re
import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from types import MappingProxyType
from typing import final

from beliefs.errors import MalformedRecord
from beliefs.identity import v1
from beliefs.permit import require_actor
from beliefs.sealed import sealed

__all__ = [
    "DATASET_OVERLAP_DOMAIN",
    "DATASET_OVERLAP_PREFIX",
    "EVIDENCE_FIELDS",
    "FACET_FIELDS",
    "POSITIVE_RELATIONS",
    "RELATIONS",
    "UNITS",
    "UNIT_BASES",
    "UNRESOLVED_BASIS",
    "ComparisonEvidence",
    "DatasetOverlap",
    "dataset_overlap",
    "dataset_overlap_from_facet",
    "dataset_overlap_from_json",
    "is_dataset_address",
]

DATASET_OVERLAP_DOMAIN = "science.dataset-overlap.v1"
DATASET_OVERLAP_PREFIX = "dataset-overlap:"
UNITS = ("file", "measurement", "participant", "sample")
RELATIONS = ("disjoint", "left-in-right", "right-in-left", "shared", "unknown")
POSITIVE_RELATIONS = ("left-in-right", "right-in-left", "shared")
UNIT_BASES: Mapping[str, str] = MappingProxyType(
    {
        "file": "byte-identity",
        "measurement": "measurement-match",
        "participant": "participant-map",
        "sample": "sample-map",
    }
)
UNRESOLVED_BASIS = "unresolved"
FACET_FIELDS = frozenset({"basis", "evidence", "left", "recorded_by", "relation", "right", "unit"})
EVIDENCE_FIELDS = frozenset({"locator", "method", "sha256", "span"})

_ADDRESS = re.compile(r"dataset:sha256:[0-9a-f]{64}")
_SHA256 = re.compile(r"[0-9a-f]{64}")
_REVERSED = MappingProxyType({"left-in-right": "right-in-left", "right-in-left": "left-in-right"})


def _refuse(message: str) -> MalformedRecord:
    return MalformedRecord(f"dataset-overlap: {message}")


def is_dataset_address(value: object) -> bool:
    """True exactly for a canonical `dataset:sha256:<64 lowercase hex>` address.

    A file digest (`sha256:<hex>`) is never one, even when its hex equals a
    dataset address's: the prefix is the type."""
    return type(value) is str and _ADDRESS.fullmatch(value) is not None


def _text(value: object, where: str) -> str:
    """Exact, non-empty, NFC text: no coercion of another type, no null."""
    if type(value) is not str:
        raise _refuse(f"{where}: {value!r} is not a string")
    if not value:
        raise _refuse(f"{where}: the empty string is not allowed")
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as caught:
        raise _refuse(f"{where}: text contains an unpaired surrogate") from caught
    if unicodedata.normalize("NFC", value) != value:
        raise _refuse(f"{where}: {value!r} is not NFC")
    return value


def _address(value: object, where: str) -> str:
    if not is_dataset_address(value):
        raise _refuse(f"{where}: {value!r} is not a canonical dataset:sha256:<64 lowercase hex> address")
    assert type(value) is str
    return value


def _exact(value: object, fields: frozenset[str], where: str) -> Mapping[str, object]:
    if not isinstance(value, Mapping):
        raise _refuse(f"{where}: {value!r} is not a mapping")
    keys = set(value)  # pyright: ignore[reportUnknownArgumentType]
    if not all(type(key) is str for key in keys):
        raise _refuse(f"{where}: every field name is a string")
    missing = sorted(fields - keys)
    extra = sorted(keys - fields)  # pyright: ignore[reportUnknownArgumentType]
    if missing or extra:
        raise _refuse(f"{where}: missing fields {missing}, unexpected fields {extra}")
    return value  # pyright: ignore[reportUnknownVariableType]


@sealed
@final
@dataclass(frozen=True)
class ComparisonEvidence:
    """The cited evidence: an immutable document or manifest (`locator`), its
    exact bytes (`sha256`, 64 lowercase hex), the supporting rows or passage
    (`span`) and the versioned comparison or review procedure (`method`)."""

    locator: str
    sha256: str
    span: str
    method: str

    def __post_init__(self) -> None:
        _text(self.locator, "evidence.locator")
        if type(self.sha256) is not str or _SHA256.fullmatch(self.sha256) is None:
            raise _refuse(f"evidence.sha256: {self.sha256!r} is not 64 lowercase hex digits")
        _text(self.span, "evidence.span")
        _text(self.method, "evidence.method")

    def facet(self) -> dict[str, str]:
        return {"locator": self.locator, "sha256": self.sha256, "span": self.span, "method": self.method}


def _evidence(value: object) -> ComparisonEvidence:
    if isinstance(value, ComparisonEvidence):
        return value
    fields = _exact(value, EVIDENCE_FIELDS, "evidence")
    return ComparisonEvidence(
        locator=fields["locator"],  # type: ignore[arg-type]
        sha256=fields["sha256"],  # type: ignore[arg-type]
        span=fields["span"],  # type: ignore[arg-type]
        method=fields["method"],  # type: ignore[arg-type]
    )


@sealed
@final
@dataclass(frozen=True)
class DatasetOverlap:
    """One stored comparison, canonical by construction: `left < right` by
    byte order, a closed relation, the unit's own basis (or `unresolved` for
    `unknown`), and an actor as `recorded_by`."""

    left: str
    right: str
    unit: str
    relation: str
    basis: str
    evidence: ComparisonEvidence
    recorded_by: str

    def __post_init__(self) -> None:
        _address(self.left, "left")
        _address(self.right, "right")
        if self.left == self.right:
            raise _refuse(f"left and right name one dataset, {self.left!r}")
        if self.left.encode("utf-8") > self.right.encode("utf-8"):
            raise _refuse("left and right are stored in ascending byte order; a reversed facet is not canonical")
        if type(self.unit) is not str or self.unit not in UNITS:
            raise _refuse(f"unit: {self.unit!r} is not one of {UNITS}")
        if type(self.relation) is not str or self.relation not in RELATIONS:
            raise _refuse(f"relation: {self.relation!r} is not one of {RELATIONS}")
        expected = UNRESOLVED_BASIS if self.relation == "unknown" else UNIT_BASES[self.unit]
        if self.basis != expected:
            raise _refuse(
                f"basis: {self.basis!r} cannot support a {self.relation!r} {self.unit} comparison; "
                f"it takes {expected!r}"
            )
        if not isinstance(self.evidence, ComparisonEvidence):  # pyright: ignore[reportUnnecessaryIsInstance]
            raise _refuse(f"evidence: {self.evidence!r} is not a ComparisonEvidence")
        _text(self.recorded_by, "recorded_by")
        try:
            require_actor(self.recorded_by)
        except (TypeError, ValueError) as caught:
            raise _refuse(f"recorded_by: {self.recorded_by!r} is not an actor: {caught}") from caught

    @property
    def positive(self) -> bool:
        """Shared or either nesting direction: evidence of a common unit."""
        return self.relation in POSITIVE_RELATIONS

    def facet(self) -> dict[str, object]:
        return {
            "left": self.left,
            "right": self.right,
            "unit": self.unit,
            "relation": self.relation,
            "basis": self.basis,
            "evidence": self.evidence.facet(),
            "recorded_by": self.recorded_by,
        }

    def identity(self) -> str:
        return v1.digest(DATASET_OVERLAP_DOMAIN, self.facet())

    @property
    def id(self) -> str:
        return f"{DATASET_OVERLAP_PREFIX}{self.identity()}"


def dataset_overlap(
    *,
    left: str,
    right: str,
    unit: str,
    relation: str,
    basis: str,
    evidence: Mapping[str, object] | ComparisonEvidence,
    recorded_by: str,
) -> DatasetOverlap:
    """The builder: the only route that accepts reversed sides. Swapping the
    sides reverses a nesting relation with them, so `B left-in-right A` and
    `A right-in-left B` are one assertion with one id."""
    _address(left, "left")
    _address(right, "right")
    if left.encode("utf-8") > right.encode("utf-8"):
        left, right = right, left
        relation = _REVERSED.get(relation, relation) if type(relation) is str else relation
    return DatasetOverlap(
        left=left,
        right=right,
        unit=unit,
        relation=relation,
        basis=basis,
        evidence=_evidence(evidence),
        recorded_by=recorded_by,
    )


def dataset_overlap_from_facet(facet: Mapping[str, object]) -> DatasetOverlap:
    """Read a stored facet exactly: the seven fields and the four evidence
    fields, each an exact string, nothing reoriented."""
    fields = _exact(facet, FACET_FIELDS, "facet")
    return DatasetOverlap(
        left=fields["left"],  # type: ignore[arg-type]
        right=fields["right"],  # type: ignore[arg-type]
        unit=fields["unit"],  # type: ignore[arg-type]
        relation=fields["relation"],  # type: ignore[arg-type]
        basis=fields["basis"],  # type: ignore[arg-type]
        evidence=_evidence(fields["evidence"]),
        recorded_by=fields["recorded_by"],  # type: ignore[arg-type]
    )


def _unique_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    out: dict[str, object] = {}
    for key, value in pairs:
        if key in out:
            raise _refuse(f"duplicate key {key!r}")
        out[key] = value
    return out


def _no_number(token: str) -> object:
    raise _refuse(f"{token!r} is a number; every facet field is a string")


def dataset_overlap_from_json(data: bytes) -> DatasetOverlap:
    """Read a facet from JSON text, refusing a repeated key in any object
    before a mapping is built (a plain `json.loads` keeps the last value and
    silently loses the first) and refusing every number."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError as caught:
        raise _refuse(f"malformed UTF-8: {caught}") from caught
    try:
        parsed: object = json.loads(
            text,
            object_pairs_hook=_unique_keys,
            parse_int=_no_number,
            parse_float=_no_number,
            parse_constant=_no_number,
        )
    except MalformedRecord:
        raise
    except ValueError as caught:
        raise _refuse(f"malformed JSON: {caught}") from caught
    if not isinstance(parsed, dict):
        raise _refuse("a facet is a JSON object")
    return dataset_overlap_from_facet(parsed)  # pyright: ignore[reportUnknownArgumentType]
