"""The session ledger: canonical JSON lines,
appended and fsynced before the index learns them; a reader that refuses a
malformed line and reports a torn tail; and the evidence union reconciliation
takes when a ledger is missing, empty, or unreadable."""

from __future__ import annotations

import json
import os
import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TypeAlias, cast, final

from beliefs.coordination import CoordinationAddress
from beliefs.errors import LedgerMalformed, MalformedRecord, SessionLedgerFailed
from beliefs.intents.publish import Destination
from beliefs.sealed import sealed

__all__ = [
    "ARTIFACT_KINDS",
    "ARTIFACT_TRANSITIONS",
    "LINE_KINDS",
    "TRANSITIONS",
    "ActLine",
    "ArtifactEvidence",
    "ArtifactLine",
    "ConfirmationLine",
    "InvocationRecord",
    "LedgerEmpty",
    "LedgerEvidence",
    "LedgerMissing",
    "LedgerReader",
    "LedgerUnreadable",
    "LedgerWriter",
    "SelectLine",
    "SharingEvent",
    "SharingEvidence",
    "SharingLine",
    "encode_line",
    "ledger_path",
    "open_ledger_reader",
    "read_ledger_evidence",
    "require_hex",
    "require_invocation_id",
    "require_remote_location",
    "require_selection",
    "require_sharing_view",
    "require_utf8",
    "utc_now",
    "validated_outcome",
]

_VERSIONED_SHARING_KINDS = ("artifact", "confirmation")
_SHARING_EVENT_KINDS = ("sharing", *_VERSIONED_SHARING_KINDS)
LINE_KINDS = (
    "session-open",
    "invocation-open",
    "act",
    "invocation-close",
    "session-close",
    "select",
    *_SHARING_EVENT_KINDS,
)
TRANSITIONS = ("bound", "fetched", "admitted", "mounted", "retired")
ARTIFACT_KINDS = ("catalog", "providers")
ARTIFACT_TRANSITIONS = ("followed", "prepared", "completed", "imported")
LEDGER_FILE = "ledger.v1"
_INVOCATION = re.compile(r"[A-Za-z0-9_-]{1,64}")
_UTC_SECOND = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}Z")
_HEX = "0123456789abcdef"


def utc_now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def encode_line(line: Mapping[str, object]) -> bytes:
    return (json.dumps(line, sort_keys=True, separators=(",", ":"), ensure_ascii=False) + "\n").encode("utf-8")


def ledger_path(operations_root: Path, session_id: str) -> Path:
    return Path(operations_root) / "sessions" / session_id / LEDGER_FILE


def require_invocation_id(value: object) -> str:
    if type(value) is not str or _INVOCATION.fullmatch(value) is None:
        raise ValueError(f"invocation id must match [A-Za-z0-9_-]{{1,64}}: {value!r}")
    return value


def require_hex(value: object, width: int, what: str) -> str:
    if type(value) is not str or len(value) != width or any(c not in _HEX for c in value):
        raise ValueError(f"{what} must be {width} lowercase hexadecimal characters")
    return value


def require_selection(value: object, what: str) -> CoordinationAddress | None:
    """A recorded selection: `null`, or a project address pinned to the revision it
    resolved to."""
    if value is None:
        return None
    if type(value) is not str:
        raise ValueError(f"{what} must be null or a pinned project address")
    address = CoordinationAddress.parse(value)
    if address.local is not None or address.revision is None:
        raise ValueError(f"{what} must be a project address pinned to a revision: {value!r}")
    return address


def require_sharing_view(value: object, what: str) -> CoordinationAddress:
    """A sharing line's view: a view address pinned to its revision, `local` set or
    not."""
    if type(value) is not str:
        raise ValueError(f"{what} must be a view address pinned to a revision")
    try:
        address = CoordinationAddress.parse(value)
    except ValueError as caught:
        raise ValueError(f"{what} is not a view address: {caught}") from caught
    if address.revision is None:
        raise ValueError(f"{what} must be a view address pinned to a revision")
    return address


def _require_str(value: object, what: str) -> str:
    if type(value) is not str or not value:
        raise ValueError(f"{what} must be a non-empty string")
    return value


def _require_utc_second(value: object) -> None:
    at = _require_str(value, "at")
    if _UTC_SECOND.fullmatch(at) is None:
        raise ValueError("at must use YYYY-MM-DDTHH:MM:SSZ")
    try:
        datetime.fromisoformat(at)
    except ValueError as caught:
        raise ValueError("at must name a valid UTC calendar date and time") from caught


def require_remote_location(value: object) -> None:
    """Refuse a location outside the canonical HTTPS destination profile."""
    location = _require_str(value, "location")
    if not location.startswith("https://"):
        raise ValueError("location must be HTTPS")
    try:
        canonical = Destination.remote(location).locator
    except MalformedRecord as caught:
        raise ValueError("location must be a valid HTTPS remote destination") from caught
    if location != canonical:
        raise ValueError("location must be canonical")


def _validate_artifact_evidence(
    kind: object, sha256: object, size: object, location: object, predecessor: object, prepared: object
) -> None:
    if type(kind) is not str or kind not in ARTIFACT_KINDS:
        raise ValueError(f"artifact kind must be one of {ARTIFACT_KINDS}")
    digest = require_hex(sha256, 64, "sha256")
    if type(size) is not int or size < 1:
        raise ValueError("size must be a positive integer")
    require_remote_location(location)
    if predecessor is not None and require_hex(predecessor, 64, "predecessor") == digest:
        raise ValueError("predecessor must differ from sha256")
    if prepared is not None:
        token = _require_str(prepared, "prepared")
        session_id, _, invocation = token.partition(":")
        require_hex(session_id, 32, "prepared session id")
        try:
            require_invocation_id(invocation)
        except ValueError as caught:
            raise ValueError("prepared must name a session id and an invocation id separated by a colon") from caught


def require_utf8(value: str, what: str) -> str:
    """A `str` can hold an isolated surrogate the ledger's UTF-8 line cannot
    encode; such text is refused where it enters, never at the append."""
    try:
        value.encode("utf-8")
    except UnicodeEncodeError as caught:
        raise ValueError(f"{what} must encode as UTF-8: {value!r}") from caught
    return value


def _pairs(value: object, what: str) -> tuple[tuple[str, str], ...]:
    if type(value) is not list or any(
        type(pair) is not list or len(pair) != 2 or any(type(m) is not str or not m for m in pair) for pair in value
    ):
        raise ValueError(f"{what} must be a list of [uid, id] string pairs")
    return tuple((pair[0], pair[1]) for pair in value)


def validated_outcome(outcome: object) -> dict[str, object]:
    """Exactly `{"done": pairs}` or `{"refusal": {code, message, data}}`."""
    if not isinstance(outcome, Mapping) or len(outcome) != 1:
        raise ValueError("an outcome carries exactly one key, done or refusal")
    if "done" in outcome:
        return {"done": [list(pair) for pair in _pairs(outcome["done"], "a done outcome")]}
    if "refusal" in outcome:
        refusal = outcome["refusal"]
        if not isinstance(refusal, Mapping) or set(refusal) != {"code", "message", "data"}:
            raise ValueError("a refusal outcome carries exactly code, message and data")
        _require_str(refusal["code"], "refusal code")
        if type(refusal["message"]) is not str:
            raise ValueError("refusal message must be a string")
        if not isinstance(refusal["data"], Mapping):
            raise ValueError("refusal data must be a JSON object")
        return {
            "refusal": {"code": refusal["code"], "message": refusal["message"], "data": deepcopy(dict(refusal["data"]))}
        }
    raise ValueError("an outcome is done or refusal")


@sealed
@final
@dataclass(frozen=True)
class ActLine:
    invocation: str
    corpus: str
    entry: str
    intent: str
    record_ids: tuple[tuple[str, str], ...]


@sealed
@final
@dataclass(frozen=True)
class SelectLine:
    """One `select` line: the invocation that changed the selection, and the new
    value — pinned, or None for a clear."""

    invocation: str
    project: CoordinationAddress | None


@sealed
@final
@dataclass(frozen=True)
class SharingEvidence:
    """What a sharing step records about the artifact it handled; the form of each
    field is the `sharing` line's."""

    corpus: str
    marker: str
    artifact: str
    world: str
    view: str
    source: str
    location: str

    def __post_init__(self) -> None:
        require_hex(self.corpus, 32, "corpus id")
        require_hex(self.marker, 32, "marker")
        require_hex(self.artifact, 64, "artifact")
        require_hex(self.world, 32, "world id")
        require_sharing_view(self.view, "view")
        if type(self.source) is not str:
            raise TypeError("source must be a string")
        require_utf8(self.source, "source")
        require_utf8(_require_str(self.location, "location"), "location")


@sealed
@final
@dataclass(frozen=True)
class SharingLine:
    """One `sharing` line, in the field order science's protocol fixes."""

    invocation: str
    corpus: str
    marker: str
    artifact: str
    world: str
    view: str
    source: str
    location: str
    verdict: str
    transition: str
    at: str


@sealed
@final
@dataclass(frozen=True)
class ArtifactEvidence:
    """Identity and location of side-artifact bytes the caller already holds."""

    kind: str
    sha256: str
    size: int
    location: str
    predecessor: str | None
    prepared: str | None

    def __post_init__(self) -> None:
        _validate_artifact_evidence(self.kind, self.sha256, self.size, self.location, self.predecessor, self.prepared)


@sealed
@final
@dataclass(frozen=True)
class ArtifactLine:
    """One side-artifact transition recorded by an invocation."""

    invocation: str
    transition: str
    kind: str
    sha256: str
    size: int
    location: str
    predecessor: str | None
    prepared: str | None
    at: str


@sealed
@final
@dataclass(frozen=True)
class ConfirmationLine:
    """One successful origin confirmation recorded by an invocation."""

    invocation: str
    corpus: str
    marker: str
    artifact: str
    world: str
    view: str
    location: str
    verdict: str
    at: str


SharingEvent: TypeAlias = SharingLine | ArtifactLine | ConfirmationLine


@sealed
@final
@dataclass(frozen=True)
class InvocationRecord:
    invocation: str
    command: str
    input_digest: str
    acts: tuple[ActLine, ...]
    outcome: Mapping[str, object] | None
    selection: SelectLine | None
    sharing: tuple[SharingLine, ...]
    sharing_events: tuple[SharingEvent, ...]


class LedgerWriter:
    """Append-only; every line is written, flushed and fsynced before the call
    returns, and a failure anywhere in that sequence is terminal, as is `fail`."""

    def __init__(self, path: Path) -> None:
        self._path = Path(path)
        self._file = open(self._path, "ab", buffering=0)  # noqa: SIM115 - held for the session's lifetime
        self._failed = False
        self._reason = ""

    @property
    def failed(self) -> bool:
        return self._failed

    def fail(self, reason: str) -> None:
        """Mark the ledger failed without writing anything: every later `append`
        raises `SessionLedgerFailed`. Idempotent; the first reason stands."""
        if self._failed:
            return
        self._failed = True
        self._reason = f"the session ledger failed: {reason}"
        try:
            self._file.close()
        except OSError:
            pass  # deliberate best-effort cleanup; must not mask the failure the caller is propagating

    def _write(self, data: bytes) -> None:
        written = self._file.write(data)
        if written != len(data):
            raise OSError(f"short write: {written} of {len(data)} bytes reached the ledger")

    def append(self, line: Mapping[str, object]) -> None:
        if self._failed:
            raise SessionLedgerFailed(f"{self._reason}; nothing further is appended")
        data = encode_line(_validated_line(line, line_number=None))
        try:
            self._write(data)
            self._file.flush()
            os.fsync(self._file.fileno())
        except OSError as caught:
            self._failed = True
            self._reason = f"ledger append failed: {caught}"
            try:
                self._file.close()
            except OSError:
                pass  # deliberate best-effort cleanup; must not mask the primary SessionLedgerFailed
            raise SessionLedgerFailed(self._reason) from caught

    def close(self) -> None:
        if not self._file.closed:
            self._file.close()


def _validated_line(line: object, *, line_number: int | None) -> dict[str, object]:
    where = f"line {line_number}" if line_number is not None else "an appended line"
    try:
        if not isinstance(line, Mapping):
            raise TypeError("a ledger line is a JSON object")
        kind = line.get("line")
        if kind not in LINE_KINDS:
            raise ValueError(f"unknown line kind {kind!r}")
        expected = {
            "session-open": {"line", "session", "actor", "world", "permit", "at"},
            "invocation-open": {"line", "invocation", "command", "input_digest", "at"},
            "act": {"line", "invocation", "corpus", "entry", "intent", "records"},
            "invocation-close": {"line", "invocation", "outcome"},
            "session-close": {"line", "at"},
            "select": {"line", "invocation", "project"},
            "sharing": {
                "line",
                "invocation",
                "corpus",
                "marker",
                "artifact",
                "world",
                "view",
                "source",
                "location",
                "verdict",
                "transition",
                "at",
            },
            "artifact": {
                "line",
                "version",
                "invocation",
                "transition",
                "kind",
                "sha256",
                "size",
                "location",
                "predecessor",
                "prepared",
                "at",
            },
            "confirmation": {
                "line",
                "version",
                "invocation",
                "corpus",
                "marker",
                "artifact",
                "world",
                "view",
                "location",
                "verdict",
                "at",
            },
        }[kind]
        if kind == "session-open" and "project" in line:
            expected = expected | {"project"}  # an earlier session-open omits it
        if set(line) != expected:
            raise ValueError(f"{kind} carries exactly {sorted(expected)}")
        if kind == "session-open":
            require_hex(line["session"], 32, "session id")
            _require_str(line["actor"], "actor")
            require_hex(line["world"], 32, "world id")
            permit = line["permit"]
            if not isinstance(permit, Mapping) or set(permit) != {"kinds", "act_families", "ungoverned"}:
                raise ValueError("permit summary carries kinds, act_families and ungoverned")
            _require_str(line["at"], "at")
            if "project" in line:
                require_selection(line["project"], "session-open project")
        elif kind == "invocation-open":
            require_invocation_id(line["invocation"])
            _require_str(line["command"], "command")
            require_hex(line["input_digest"], 64, "input digest")
            _require_str(line["at"], "at")
        elif kind == "act":
            require_invocation_id(line["invocation"])
            require_hex(line["corpus"], 32, "corpus id")
            require_hex(line["entry"], 64, "entry digest")
            require_hex(line["intent"], 64, "intent digest")
            _pairs(line["records"], "act records")
        elif kind == "invocation-close":
            require_invocation_id(line["invocation"])
            validated_outcome(line["outcome"])
        elif kind == "select":
            require_invocation_id(line["invocation"])
            require_selection(line["project"], "select project")
        elif kind in ("sharing", "confirmation"):
            require_invocation_id(line["invocation"])
            require_hex(line["corpus"], 32, "corpus id")
            require_hex(line["marker"], 32, "marker")
            require_hex(line["artifact"], 64, "artifact")
            require_hex(line["world"], 32, "world id")
            require_sharing_view(line["view"], "view")
            if kind == "sharing":
                if type(line["source"]) is not str:
                    raise ValueError("source must be a string")
                require_utf8(line["source"], "source")
                require_utf8(_require_str(line["location"], "location"), "location")
                require_utf8(_require_str(line["verdict"], "verdict"), "verdict")
                if line["transition"] not in TRANSITIONS:
                    raise ValueError(f"transition must be one of {list(TRANSITIONS)}: {line['transition']!r}")
                _require_str(line["at"], "at")
            else:
                require_remote_location(line["location"])
                if type(line["verdict"]) is not str or line["verdict"] != "validated":
                    raise ValueError("confirmation verdict must be validated")
        elif kind == "artifact":
            require_invocation_id(line["invocation"])
            transition = line["transition"]
            if type(transition) is not str or transition not in ARTIFACT_TRANSITIONS:
                raise ValueError(f"artifact transition must be one of {ARTIFACT_TRANSITIONS}")
            _validate_artifact_evidence(
                line["kind"], line["sha256"], line["size"], line["location"], line["predecessor"], line["prepared"]
            )
            if transition == "imported" and line["kind"] != "providers":
                raise ValueError("an imported artifact must be providers")
            if (transition == "completed") != (line["prepared"] is not None):
                raise ValueError("prepared is required for a completed artifact and must be null otherwise")
        else:
            _require_str(line["at"], "at")
        if kind in _VERSIONED_SHARING_KINDS:
            if type(line["version"]) is not int or line["version"] != 1:
                raise ValueError(f"{kind} version must be 1")
            _require_utc_second(line["at"])
    except (ValueError, TypeError) as caught:
        raise LedgerMalformed(f"{where}: {caught}") from caught
    return dict(line)


class LedgerReader:
    """One ledger, parsed in full.

    By the time a line reaches this constructor, `_parse` has already refused
    any line the writer's protocol cannot produce (an `act` or
    `invocation-close` naming an invocation never opened, already closed, or
    not the current invocation, a repeated `invocation-open`, a `select`
    naming anything but the current invocation, a second `select` in one
    invocation, a sharing event naming anything but the current invocation, or
    any line after `session-close`) — so every `act`/`invocation-close` here
    targets an invocation this loop has already recorded, and no salvaging is
    needed."""

    def __init__(self, session_id: str, lines: list[dict[str, object]], torn_tail: bool) -> None:
        self.session_id = session_id
        self.torn_tail = torn_tail
        head = lines[0]
        self.actor = str(head["actor"])
        self.world_id = str(head["world"])
        self.initial_project = require_selection(head.get("project"), "session-open project")
        self.closed = any(line["line"] == "session-close" for line in lines)
        self._records: dict[str, InvocationRecord] = {}
        self._order: list[str] = []
        acts: dict[str, list[ActLine]] = {}
        selections: dict[str, SelectLine] = {}
        shared: dict[str, list[SharingEvent]] = {}
        sharing_order: list[SharingEvent] = []
        attributed: list[tuple[ActLine, CoordinationAddress | None]] = []
        standing = self.initial_project
        for line in lines[1:]:
            kind = line["line"]
            if kind == "invocation-open":
                invocation = str(line["invocation"])
                self._order.append(invocation)
                self._records[invocation] = InvocationRecord(
                    invocation, str(line["command"]), str(line["input_digest"]), (), None, None, (), ()
                )
                acts[invocation] = []
                shared[invocation] = []
            elif kind == "act":
                invocation = str(line["invocation"])
                act = ActLine(
                    invocation,
                    str(line["corpus"]),
                    str(line["entry"]),
                    str(line["intent"]),
                    _pairs(line["records"], "act records"),
                )
                acts[invocation].append(act)
                attributed.append((act, standing))
            elif kind == "select":
                invocation = str(line["invocation"])
                standing = require_selection(line["project"], "select project")
                selections[invocation] = SelectLine(invocation, standing)
            elif kind in _SHARING_EVENT_KINDS:
                invocation = str(line["invocation"])
                if kind == "sharing":
                    event = SharingLine(
                        invocation,
                        str(line["corpus"]),
                        str(line["marker"]),
                        str(line["artifact"]),
                        str(line["world"]),
                        str(line["view"]),
                        str(line["source"]),
                        str(line["location"]),
                        str(line["verdict"]),
                        str(line["transition"]),
                        str(line["at"]),
                    )
                elif kind == "artifact":
                    event = ArtifactLine(
                        invocation,
                        str(line["transition"]),
                        str(line["kind"]),
                        str(line["sha256"]),
                        cast(int, line["size"]),
                        str(line["location"]),
                        cast(str | None, line["predecessor"]),
                        cast(str | None, line["prepared"]),
                        str(line["at"]),
                    )
                else:
                    event = ConfirmationLine(
                        invocation,
                        str(line["corpus"]),
                        str(line["marker"]),
                        str(line["artifact"]),
                        str(line["world"]),
                        str(line["view"]),
                        str(line["location"]),
                        str(line["verdict"]),
                        str(line["at"]),
                    )
                shared[invocation].append(event)
                sharing_order.append(event)
            elif kind == "invocation-close":
                invocation = str(line["invocation"])
                current = self._records[invocation]
                self._records[invocation] = InvocationRecord(
                    invocation,
                    current.command,
                    current.input_digest,
                    (),
                    validated_outcome(line["outcome"]),
                    None,
                    (),
                    (),
                )
        for invocation, record in list(self._records.items()):
            self._records[invocation] = InvocationRecord(
                invocation,
                record.command,
                record.input_digest,
                tuple(acts.get(invocation, ())),
                record.outcome,
                selections.get(invocation),
                tuple(event for event in shared[invocation] if isinstance(event, SharingLine)),
                tuple(shared[invocation]),
            )
        self._attributed = tuple(attributed)
        self._sharing_events = tuple(sharing_order)

    @property
    def open_invocations(self) -> tuple[str, ...]:
        return tuple(i for i in self._order if self._records[i].outcome is None)

    def acts(self) -> tuple[ActLine, ...]:
        return tuple(act for i in self._order for act in self._records[i].acts)

    def attributed_acts(self) -> tuple[tuple[ActLine, CoordinationAddress | None], ...]:
        """Every act in ledger order, with the selection standing at its line: the
        latest `select` before it, else session-open's value."""
        return self._attributed

    def sharing(self) -> tuple[SharingLine, ...]:
        """Every sharing line in ledger order, across invocations."""
        return tuple(event for event in self._sharing_events if isinstance(event, SharingLine))

    def sharing_events(self) -> tuple[SharingEvent, ...]:
        """Every sharing, artifact and confirmation line, in ledger order."""
        return self._sharing_events

    def invocations(self) -> tuple[InvocationRecord, ...]:
        return tuple(self._records[i] for i in self._order)

    def invocation(self, invocation_id: str) -> InvocationRecord | None:
        return self._records.get(invocation_id)


def _decode_json_line(chunk: bytes, number: int) -> object:
    fields: list[tuple[str, object]] = []

    def remember_fields(pairs: list[tuple[str, object]]) -> dict[str, object]:
        nonlocal fields
        fields = pairs
        return dict(pairs)

    try:
        parsed = json.loads(chunk.decode("utf-8"), object_pairs_hook=remember_fields)
    except (UnicodeDecodeError, ValueError) as caught:
        raise LedgerMalformed(f"line {number}: not a JSON object: {caught}") from caught

    # For an object, the last hook call gives its top-level fields. Keep every
    # discriminator occurrence so a second `line` cannot hide a versioned kind.
    if (
        isinstance(parsed, dict)
        and len(fields) != len(parsed)
        and any(key == "line" and value in _VERSIONED_SHARING_KINDS for key, value in fields)
    ):
        seen: set[str] = set()
        for key, _ in fields:
            if key in seen:
                raise LedgerMalformed(f"line {number}: duplicate field {key!r}")
            seen.add(key)
    return parsed


def _parse(session_id: str, raw: bytes) -> LedgerReader:
    """Parse every complete line, refusing both a malformed line's own shape
    (`_validated_line`) and a line the writer's protocol can never produce:
    an `act` or `invocation-close` naming an invocation never opened,
    already closed, or not the current invocation (the writer's currency,
    replayed), a repeated `invocation-open`, a `select` naming an
    invocation never opened or not the current invocation, a second `select`
    in one invocation, a sharing event naming anything but the current
    invocation, or any line after `session-close` (fail-early forbids
    salvaging any of these rather than tolerating and reporting around
    them)."""
    if not raw:
        raise LedgerMalformed("line 1: the ledger is empty; no session-open")
    torn_tail = not raw.endswith(b"\n")
    chunks = raw.split(b"\n")[:-1]  # the last chunk is empty after a newline, or the torn tail
    lines: list[dict[str, object]] = []
    opened: set[str] = set()
    closed: set[str] = set()
    session_closed_at: int | None = None
    current: str | None = None  # the writer's currency, replayed
    selected: set[str] = set()
    for number, chunk in enumerate(chunks, start=1):
        validated = _validated_line(_decode_json_line(chunk, number), line_number=number)
        if number == 1:
            if validated["line"] != "session-open":
                raise LedgerMalformed("line 1: the first line is not session-open")
        elif session_closed_at is not None:
            raise LedgerMalformed(f"line {number}: no line follows session-close (line {session_closed_at})")
        else:
            kind = validated["line"]
            if kind == "invocation-open":
                invocation = str(validated["invocation"])
                if invocation in opened:
                    raise LedgerMalformed(f"line {number}: invocation {invocation!r} is already open")
                opened.add(invocation)
                current = invocation
            elif kind == "act":
                invocation = str(validated["invocation"])
                if invocation not in opened:
                    raise LedgerMalformed(f"line {number}: act names invocation {invocation!r}, never opened")
                if invocation in closed:
                    raise LedgerMalformed(f"line {number}: act names invocation {invocation!r}, already closed")
                if invocation != current:
                    raise LedgerMalformed(
                        f"line {number}: act names invocation {invocation!r}, not the current invocation ({current!r})"
                    )
            elif kind == "invocation-close":
                invocation = str(validated["invocation"])
                if invocation not in opened:
                    raise LedgerMalformed(
                        f"line {number}: invocation-close names invocation {invocation!r}, never opened"
                    )
                if invocation in closed:
                    raise LedgerMalformed(f"line {number}: invocation {invocation!r} is already closed")
                if invocation != current:
                    raise LedgerMalformed(
                        f"line {number}: invocation-close names invocation {invocation!r}, not the current invocation ({current!r})"
                    )
                closed.add(invocation)
                current = None
            elif kind == "select":
                invocation = str(validated["invocation"])
                if invocation not in opened:
                    raise LedgerMalformed(f"line {number}: select names invocation {invocation!r}, never opened")
                if invocation != current:
                    raise LedgerMalformed(
                        f"line {number}: select names invocation {invocation!r}, not the current invocation ({current!r})"
                    )
                if invocation in selected:
                    raise LedgerMalformed(f"line {number}: invocation {invocation!r} already holds a select")
                selected.add(invocation)
            elif kind in _SHARING_EVENT_KINDS:
                invocation = str(validated["invocation"])
                if invocation not in opened:
                    raise LedgerMalformed(f"line {number}: {kind} names invocation {invocation!r}, never opened")
                if invocation != current:
                    raise LedgerMalformed(
                        f"line {number}: {kind} names invocation {invocation!r}, not the current invocation ({current!r})"
                    )
            elif kind == "session-close":
                session_closed_at = number
            elif kind == "session-open":
                raise LedgerMalformed(f"line {number}: a second session-open")
        lines.append(validated)
    if not lines:
        raise LedgerMalformed("line 1: the ledger is empty; no session-open")
    return LedgerReader(session_id, lines, torn_tail)


def open_ledger_reader(operations_root: Path, session_id: str) -> LedgerReader:
    return _parse(session_id, ledger_path(operations_root, session_id).read_bytes())


@sealed
@final
@dataclass(frozen=True)
class LedgerMissing:
    session_id: str


@sealed
@final
@dataclass(frozen=True)
class LedgerEmpty:
    session_id: str


@sealed
@final
@dataclass(frozen=True)
class LedgerUnreadable:
    session_id: str
    error: str


LedgerEvidence: TypeAlias = LedgerReader | LedgerMissing | LedgerEmpty | LedgerUnreadable


def read_ledger_evidence(operations_root: Path, session_id: str) -> LedgerEvidence:
    """Reconciliation's input: never raises on ledger state."""
    path = ledger_path(operations_root, session_id)
    try:
        raw = path.read_bytes()
    except FileNotFoundError:
        return LedgerMissing(session_id)
    except (
        OSError
    ) as caught:  # a directory in the file's place, a permission or device error: evidence, not an exception
        return LedgerUnreadable(session_id, f"{type(caught).__name__}: {caught}")
    if not raw:
        return LedgerEmpty(session_id)
    try:
        return _parse(session_id, raw)
    except LedgerMalformed as caught:
        return LedgerUnreadable(session_id, str(caught))
