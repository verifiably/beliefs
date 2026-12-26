"""HTTP representation and framing checks for resumable retrieval."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from email.utils import format_datetime, parsedate_to_datetime
from typing import final

from beliefs.errors import MalformedRecord
from beliefs.sealed import sealed

_NAME = re.compile(r"retrieve-[0-9]{8}T[0-9]{12}-[0-9]+")
_DIGEST = re.compile(r"sha256:[0-9a-f]{64}")
_STRONG_TAG = re.compile(r'"[!\x23-\x7e]*"')


def resource(locator: str, hop: str) -> str:
    return "sha256:" + hashlib.sha256(f"{locator}\0{hop}".encode()).hexdigest()


def _http_date(value: str) -> datetime | None:
    if len(value) != 29:
        return None
    try:
        parsed = parsedate_to_datetime(value)
        if format_datetime(parsed, usegmt=True) == value:
            return parsed
    except (ValueError, OverflowError):
        pass
    return None


def usable(validator: str, date: str | None) -> bool:
    if type(validator) is not str:
        return False
    if date is None:
        return _STRONG_TAG.fullmatch(validator) is not None
    if type(date) is not str:
        return False
    modified, served = _http_date(validator), _http_date(date)
    return modified is not None and served is not None and served - modified >= timedelta(seconds=60)


def validator(tags: list[str], modified: list[str], dates: list[str]) -> tuple[str, str | None] | None:
    if tags:
        return (tags[0], None) if len(tags) == 1 and usable(tags[0], None) else None
    if len(modified) == len(dates) == 1 and usable(modified[0], dates[0]):
        return modified[0], dates[0]
    return None


@sealed
@final
@dataclass(frozen=True)
class PartialDownload:
    name: str
    resource: str
    size: int
    digest: str
    total: int | None
    validator: str
    date: str | None

    def __post_init__(self) -> None:
        if type(self.name) is not str or not _NAME.fullmatch(self.name):
            raise MalformedRecord("invalid partial download name")
        for value in (self.resource, self.digest):
            if type(value) is not str or not _DIGEST.fullmatch(value):
                raise MalformedRecord("invalid partial download hash")
        if type(self.size) is not int or self.size <= 0:
            raise MalformedRecord("partial size must be a positive integer")
        if self.total is not None and (type(self.total) is not int or self.total <= self.size):
            raise MalformedRecord("partial total must exceed size")
        if not usable(self.validator, self.date):
            raise MalformedRecord("invalid partial download validator")


@dataclass(frozen=True)
class Proof:
    total: int | None
    validator: tuple[str, str | None] | None


def _decimal(value: str) -> int | None:
    if value.isascii() and value.isdecimal():
        try:
            return int(value)
        except ValueError:  # interpreter limit for long integers
            pass
    return None


def _suffix_total(value: str, partial: PartialDownload) -> int | None:
    match = re.fullmatch(r"bytes ([0-9]+)-([0-9]+)/([0-9]+)", value, re.ASCII | re.IGNORECASE)
    if match is None:
        return None
    start, end, total = map(_decimal, match.groups())
    if total is None or total <= partial.size or start != partial.size or end != total - 1:
        return None
    if partial.total is not None and total != partial.total:
        return None
    return total


def proof(headers: list[tuple[str, str]], chunked: bool, partial: PartialDownload | None) -> Proof | str:
    """Check one 200 (no prefix) or requested 206. Keep field occurrences distinct."""
    fields: dict[str, list[str]] = {}
    for name, value in headers:
        fields.setdefault(name.lower(), []).append(value.strip(" \t"))
    encoding = fields.get("content-encoding", [])
    if encoding and (len(encoding) != 1 or encoding[0].lower() != "identity"):
        return "content-encoding"
    lengths = fields.get("content-length", [])
    transfer = fields.get("transfer-encoding", [])
    if transfer and (lengths or len(transfer) != 1 or transfer[0].lower() != "chunked" or not chunked):
        return "protocol"
    length = None
    if lengths:
        length = _decimal(lengths[0])
        if len(lengths) != 1 or length is None:
            return "length-malformed"

    ranges = fields.get("content-range", [])
    tags = fields.get("etag", [])
    modified = fields.get("last-modified", [])
    if partial is None:
        if ranges or (length is None and not transfer):
            return "protocol"
        return Proof(length, validator(tags, modified, fields.get("date", [])))

    if len(ranges) != 1 or any(
        value.partition(";")[0].strip().lower() == "multipart/byteranges" for value in fields.get("content-type", [])
    ):
        return "protocol"
    if partial.date is None:
        if tags != [partial.validator]:
            return "protocol"
    elif tags or modified != [partial.validator]:
        return "protocol"
    total = _suffix_total(ranges[0], partial)
    if total is None:
        return "protocol"
    if length is not None and length != total - partial.size:
        return "length-mismatch"
    return Proof(total, (partial.validator, partial.date))
