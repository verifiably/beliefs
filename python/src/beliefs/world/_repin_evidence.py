"""Exact reversible manifest images and canonical offline operator artifacts."""

import re
from dataclasses import dataclass, replace
from hashlib import sha256
from pathlib import Path
from typing import TypedDict

from beliefs.contract import supports_base_repin
from beliefs.contract.base import BASE_REPIN
from beliefs.errors import IdentityError, RepinRefused
from beliefs.identity import v1
from beliefs.world.registry import CorpusManifest, _decode_manifest, manifest_bytes


@dataclass(frozen=True)
class Images:
    current: CorpusManifest
    before: bytes
    after: bytes


def images(raw: bytes, path: Path) -> Images:
    current = _decode_manifest(raw, source=path)
    if manifest_bytes(current) != raw:
        raise RepinRefused(f"{path}: noncanonical manifest cannot be reconstructed on retry")
    if current.profile.science_contract not in BASE_REPIN or not supports_base_repin(*BASE_REPIN):
        raise RepinRefused(f"{path}: unsupported base transition")

    def image(pin: str) -> bytes:
        return manifest_bytes(replace(current, profile=replace(current.profile, science_contract=pin)))

    return Images(current, image(BASE_REPIN[0]), image(BASE_REPIN[1]))


class Row(TypedDict):
    corpus_id: str
    source_tip: str
    before_sha256: str
    after_sha256: str
    before_state: str
    after_state: str
    profile: str
    records: int
    files_sha256: str
    missing_registers: list[str]


def request_bytes(actor: str, world_id: str, world_tip: str, write_id: str, rows: list[Row]) -> bytes:
    return v1.encode(
        {
            "version": 1,
            "actor": actor,
            "world_id": world_id,
            "world_tip": world_tip,
            "from_pin": BASE_REPIN[0],
            "to_pin": BASE_REPIN[1],
            "write_corpus_id": write_id,
            "corpora": sorted(rows, key=lambda row: row["corpus_id"]),
        }
    )


def _hex(value: object, size: int = 64) -> bool:
    return type(value) is str and len(value) == size and re.fullmatch("[0-9a-f]+", value) is not None


def _check_row(row: Row) -> None:
    if type(row) is not dict or row.keys() != Row.__required_keys__ or not _hex(row["corpus_id"], 32):
        raise RepinRefused("invalid corpus row or id")
    for field in (
        "source_tip",
        "before_sha256",
        "after_sha256",
        "before_state",
        "after_state",
        "profile",
        "files_sha256",
    ):
        if not _hex(row[field]):
            raise RepinRefused(f"invalid request {field}")
    names = row["missing_registers"]
    if (
        type(row["records"]) is not int
        or row["records"] < 0
        or type(names) is not list
        or any(type(n) is not str or not n for n in names)
        or names != sorted(set(names))
    ):
        raise RepinRefused("invalid record count or register list")


def parse_request(data: bytes, expected: str, actor: str, world_id: str) -> list[Row]:
    if type(data) is not bytes or sha256(data).hexdigest() != expected:
        raise RepinRefused("request SHA-256 mismatch")
    try:
        doc = v1.decode(data)
    except IdentityError as exc:
        raise RepinRefused("noncanonical request") from exc
    if (
        type(doc) is not dict
        or not _hex(world_id, 32)
        or not _hex(doc.get("world_tip"))
        or type(doc.get("corpora")) is not list
        or not doc["corpora"]
        or not supports_base_repin(*BASE_REPIN)
    ):
        raise RepinRefused("invalid request header or coverage")
    rows = doc["corpora"]
    for row in rows:
        _check_row(row)
    ids = [r["corpus_id"] for r in rows]
    write_id = doc.get("write_corpus_id")
    if type(write_id) is not str or ids != sorted(set(ids)) or write_id not in ids:
        raise RepinRefused("invalid request membership or order")
    if request_bytes(actor, world_id, doc["world_tip"], write_id, rows) != data:
        raise RepinRefused("request fields, actor, world or transition disagree")
    return rows


class Result(TypedDict):
    corpus_id: str
    registration: str
    tip: str
    state: str
    manifest_sha256: str


def receipt_bytes(actor: str, world_id: str, digest: str, rows: list[Result]) -> bytes:
    return v1.encode(
        {
            "version": 1,
            "actor": actor,
            "world_id": world_id,
            "request_sha256": digest,
            "corpora": sorted(rows, key=lambda r: r["corpus_id"]),
        }
    )
