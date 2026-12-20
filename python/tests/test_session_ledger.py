"""The ledger: canonical lines, fsync before index, the
reader's refusals, the torn tail, and the terminal LedgerFailed state."""

from __future__ import annotations

import json
import os
from collections.abc import Mapping

import pytest

from beliefs.coordination import CoordinationAddress
from beliefs.errors import LedgerMalformed, SessionLedgerFailed
from beliefs.session.ledger import (
    LINE_KINDS,
    TRANSITIONS,
    ActLine,
    LedgerEmpty,
    LedgerMissing,
    LedgerUnreadable,
    LedgerWriter,
    SelectLine,
    SharingEvidence,
    SharingLine,
    encode_line,
    ledger_path,
    open_ledger_reader,
    read_ledger_evidence,
    validated_outcome,
)
from beliefs.session.reconcile import reconcile

SESSION = "a" * 32
ACTOR = f"session:{SESSION}"
WORLD = "b" * 32
DIGEST = "c" * 64
ENTRY = "d" * 64
INTENT = "e" * 64
AT = "2026-09-05T12:00:00Z"
P, Q, L, R1, R2 = ("1" * 32, "2" * 32, "3" * 32, "4" * 32, "5" * 32)
P_AT_R1 = f"coord:{P}@{R1}"
Q_AT_R2 = f"coord:{Q}@{R2}"


def open_line(**project):
    """The session-open line; `open_line(project=...)` adds the post-amendment key."""
    return {
        "line": "session-open",
        "session": SESSION,
        "actor": ACTOR,
        "world": WORLD,
        "permit": {"kinds": ["proposition"], "act_families": ["corpus-write"], "ungoverned": False},
        "at": AT,
        **project,
    }


def invocation_open(name):
    return {"line": "invocation-open", "invocation": name, "command": "mint", "input_digest": DIGEST, "at": AT}


def invocation_close(name):
    return {"line": "invocation-close", "invocation": name, "outcome": {"done": []}}


def act(name, entry=ENTRY):
    return {"line": "act", "invocation": name, "corpus": WORLD, "entry": entry, "intent": INTENT, "records": []}


def select(name, project):
    return {"line": "select", "invocation": name, "project": project}


def ledger_bytes(*lines):
    return b"".join(encode_line(line) for line in lines)


def selection_of(reader, invocation):
    record = reader.invocation(invocation)
    assert record is not None
    return record.selection


def lines():
    return [
        open_line(),
        {"line": "invocation-open", "invocation": "A", "command": "mint", "input_digest": DIGEST, "at": AT},
        {
            "line": "act",
            "invocation": "A",
            "corpus": WORLD,
            "entry": ENTRY,
            "intent": INTENT,
            "records": [["u1", "proposition:p1"]],
        },
        {"line": "invocation-close", "invocation": "A", "outcome": {"done": [["u1", "proposition:p1"]]}},
        {"line": "session-close", "at": AT},
    ]


@pytest.fixture()
def fsyncs(monkeypatch):
    calls = []
    real = os.fsync

    def counting(fd):
        calls.append(fd)
        return real(fd)

    monkeypatch.setattr(os, "fsync", counting)
    return calls


def test_lines_are_canonical_json_one_per_line():
    encoded = encode_line({"z": 1, "a": [1, 2], "line": "act"})
    assert encoded == b'{"a":[1,2],"line":"act","z":1}\n'
    assert set(LINE_KINDS) == {
        "session-open",
        "invocation-open",
        "act",
        "invocation-close",
        "session-close",
        "select",
        "sharing",
        "artifact",
        "confirmation",
    }


def test_each_append_is_fsynced_once_and_lands_before_return(tmp_path, fsyncs):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    writer = LedgerWriter(path)
    for index, line in enumerate(lines(), start=1):
        writer.append(line)
        assert len(fsyncs) == index
        assert path.read_bytes().endswith(encode_line(line))
    writer.close()


def test_the_reader_round_trips_every_line(tmp_path):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    writer = LedgerWriter(path)
    for line in lines():
        writer.append(line)
    writer.close()
    reader = open_ledger_reader(tmp_path, SESSION)
    assert (reader.session_id, reader.actor, reader.world_id, reader.closed, reader.torn_tail) == (
        SESSION,
        ACTOR,
        WORLD,
        True,
        False,
    )
    assert reader.open_invocations == ()
    (record,) = reader.invocations()
    assert record.command == "mint" and record.input_digest == DIGEST
    assert record.acts == (ActLine("A", WORLD, ENTRY, INTENT, (("u1", "proposition:p1"),)),)
    assert record.outcome == {"done": [["u1", "proposition:p1"]]}
    assert record.sharing == record.sharing_events == ()
    assert reader.sharing_events() == ()
    assert reader.invocation("A") is record and reader.invocation("Z") is None


def test_open_invocations_lists_every_unclosed_one_in_order(tmp_path):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    writer = LedgerWriter(path)
    writer.append(open_line())
    writer.append(invocation_open("A"))
    writer.append(invocation_open("B"))
    writer.append(
        {
            "line": "invocation-close",
            "invocation": "B",
            "outcome": {"refusal": {"code": "x", "message": "m", "data": {}}},
        }
    )
    writer.append(invocation_open("C"))
    writer.close()
    reader = open_ledger_reader(tmp_path, SESSION)
    assert reader.open_invocations == ("A", "C") and reader.closed is False


def test_a_torn_tail_is_reported_and_every_complete_line_is_read(tmp_path):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    writer = LedgerWriter(path)
    for line in lines()[:3]:
        writer.append(line)
    writer.close()
    with path.open("ab") as handle:
        handle.write(b'{"line":"invocation-close","invoc')
    reader = open_ledger_reader(tmp_path, SESSION)
    assert reader.torn_tail is True and len(reader.acts()) == 1 and reader.open_invocations == ("A",)


@pytest.mark.parametrize(
    "bad, message",
    [
        (b"not json\n", "line 2"),
        (b'{"line":"unknown-kind"}\n', "line 2"),
        (
            b'{"line":"act","invocation":"A","corpus":"x","entry":"short","intent":"'
            + b"e" * 64
            + b'","records":[]}\n',
            "line 2",
        ),
    ],
)
def test_a_malformed_interior_line_is_refused_naming_its_number(tmp_path, bad, message):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    path.write_bytes(encode_line(open_line()) + bad + encode_line({"line": "session-close", "at": AT}))
    with pytest.raises(LedgerMalformed, match=message):
        open_ledger_reader(tmp_path, SESSION)


def test_a_first_line_that_is_not_session_open_is_malformed(tmp_path):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    path.write_bytes(encode_line({"line": "session-close", "at": AT}))
    with pytest.raises(LedgerMalformed, match="line 1"):
        open_ledger_reader(tmp_path, SESSION)


@pytest.mark.parametrize(
    "raw, message",
    [
        pytest.param(
            encode_line(open_line())
            + encode_line({"line": "invocation-close", "invocation": "A", "outcome": {"done": []}}),
            "line 2",
            id="invocation-close-never-opened",
        ),
        pytest.param(
            encode_line(open_line())
            + encode_line(
                {"line": "act", "invocation": "A", "corpus": WORLD, "entry": ENTRY, "intent": INTENT, "records": []}
            ),
            "line 2",
            id="act-never-opened",
        ),
        pytest.param(
            encode_line(open_line())
            + encode_line(
                {"line": "invocation-open", "invocation": "A", "command": "mint", "input_digest": DIGEST, "at": AT}
            )
            + encode_line({"line": "invocation-close", "invocation": "A", "outcome": {"done": []}})
            + encode_line(
                {"line": "act", "invocation": "A", "corpus": WORLD, "entry": ENTRY, "intent": INTENT, "records": []}
            ),
            "line 4",
            id="act-after-its-invocation-closed",
        ),
        pytest.param(
            encode_line(open_line())
            + encode_line(
                {"line": "invocation-open", "invocation": "A", "command": "mint", "input_digest": DIGEST, "at": AT}
            )
            + encode_line(
                {"line": "invocation-open", "invocation": "A", "command": "mint", "input_digest": DIGEST, "at": AT}
            ),
            "line 3",
            id="invocation-open-reopened",
        ),
        pytest.param(
            encode_line(open_line())
            + encode_line({"line": "session-close", "at": AT})
            + encode_line({"line": "session-close", "at": AT}),
            "line 3",
            id="line-after-session-close",
        ),
        pytest.param(
            encode_line(open_line()) + encode_line(open_line()),
            "line 2",
            id="a-second-session-open",
        ),
        pytest.param(
            encode_line(open_line())
            + encode_line(
                {"line": "invocation-open", "invocation": "A", "command": "mint", "input_digest": DIGEST, "at": AT}
            )
            + encode_line({"line": "invocation-close", "invocation": "A", "outcome": {"done": []}})
            + encode_line({"line": "invocation-close", "invocation": "A", "outcome": {"done": []}}),
            "line 4",
            id="invocation-close-of-an-already-closed-invocation",
        ),
    ],
)
def test_a_line_the_writer_protocol_cannot_produce_is_refused_naming_its_number(tmp_path, raw, message):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    with pytest.raises(LedgerMalformed, match=message):
        open_ledger_reader(tmp_path, SESSION)


def test_an_empty_or_missing_ledger_is_not_malformed_to_the_reader_but_is_evidence(tmp_path):
    with pytest.raises(FileNotFoundError):
        open_ledger_reader(tmp_path, SESSION)
    assert read_ledger_evidence(tmp_path, SESSION) == LedgerMissing(SESSION)
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    path.write_bytes(b"")
    with pytest.raises(LedgerMalformed):
        open_ledger_reader(tmp_path, SESSION)
    assert read_ledger_evidence(tmp_path, SESSION) == LedgerEmpty(SESSION)
    path.write_bytes(b"garbage\n")
    evidence = read_ledger_evidence(tmp_path, SESSION)
    assert type(evidence) is LedgerUnreadable and evidence.session_id == SESSION and "line 1" in evidence.error
    path.unlink()
    path.mkdir()  # a directory where the file should be: IsADirectoryError on read
    evidence = read_ledger_evidence(tmp_path, SESSION)
    assert type(evidence) is LedgerUnreadable and "IsADirectoryError" in evidence.error


def test_a_partial_write_ends_the_writer_and_preserves_the_bytes(tmp_path, monkeypatch):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    writer = LedgerWriter(path)
    writer.append(open_line())
    before = path.read_bytes()
    partial = encode_line(lines()[1])[:17]

    def failing_write(data):
        writer._file.write(partial)
        raise OSError("disk gone")

    monkeypatch.setattr(writer, "_write", failing_write)
    with pytest.raises(SessionLedgerFailed):
        writer.append(lines()[1])
    assert writer.failed is True
    with pytest.raises(SessionLedgerFailed):
        writer.append(lines()[2])
    assert path.read_bytes() == before + partial
    reader = open_ledger_reader(tmp_path, SESSION)
    assert reader.torn_tail is True and reader.open_invocations == ()


def test_a_short_write_without_an_exception_ends_the_writer(tmp_path, monkeypatch):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    writer = LedgerWriter(path)
    writer.append(open_line())
    before = path.read_bytes()
    real_write = writer._file.write

    def short(data):
        return real_write(data[:17])  # the OS accepted part of the line and returned normally

    monkeypatch.setattr(writer._file, "write", short)
    with pytest.raises(SessionLedgerFailed, match="short write"):
        writer.append(lines()[1])
    assert writer.failed is True
    assert path.read_bytes() == before + encode_line(lines()[1])[:17]
    assert open_ledger_reader(tmp_path, SESSION).torn_tail is True


def test_a_failed_fsync_ends_the_writer(tmp_path, monkeypatch):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    writer = LedgerWriter(path)
    writer.append(open_line())

    def failing(fd):
        raise OSError("fsync failed")

    monkeypatch.setattr(os, "fsync", failing)
    with pytest.raises(SessionLedgerFailed):
        writer.append(lines()[1])
    assert writer.failed is True


def test_ledger_fail_is_terminal_and_idempotent(tmp_path):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    writer = LedgerWriter(path)
    writer.append(open_line())
    before = path.read_bytes()
    writer.fail("a store call may have registered")
    assert writer.failed is True
    writer.fail("a second reason")  # idempotent: no raise, still failed
    assert writer.failed is True
    with pytest.raises(SessionLedgerFailed, match="a store call may have registered"):
        writer.append(lines()[1])
    assert path.read_bytes() == before  # nothing further reached the file
    writer.close()


def test_validated_outcome_accepts_the_two_shapes_and_nothing_else():
    assert validated_outcome({"done": [["u", "proposition:p"]]}) == {"done": [["u", "proposition:p"]]}
    refusal = validated_outcome({"refusal": {"code": "c", "message": "m", "data": {"k": 1}}})["refusal"]
    assert isinstance(refusal, Mapping) and refusal["code"] == "c"
    for bad in (
        {},
        {"done": [], "refusal": {}},
        {"done": [["u"]]},
        {"refusal": {"code": 1, "message": "m", "data": {}}},
        {"refusal": {"code": "c", "message": "m", "data": []}},
        {"other": 1},
    ):
        with pytest.raises(ValueError):
            validated_outcome(bad)


# --- selection lines -------------------------------------
def test_the_reader_reads_the_initial_project_each_selection_and_the_attribution(tmp_path):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    writer = LedgerWriter(path)
    a1, a2, b1 = "1" * 64, "2" * 64, "3" * 64
    for line in (
        open_line(project=P_AT_R1),
        invocation_open("A"),
        act("A", a1),
        select("A", Q_AT_R2),  # one invocation may act, select, then act again
        act("A", a2),
        invocation_close("A"),
        invocation_open("B"),
        select("B", None),
        act("B", b1),
        invocation_close("B"),
        invocation_open("C"),
        invocation_close("C"),
    ):
        writer.append(line)
    writer.close()
    reader = open_ledger_reader(tmp_path, SESSION)
    assert reader.initial_project == CoordinationAddress(P, revision=R1)
    record_a, record_b, record_c = reader.invocations()
    assert record_a.selection == SelectLine("A", CoordinationAddress(Q, revision=R2))
    assert record_b.selection == SelectLine("B", None)
    assert record_c.selection is None
    assert [(act_line.entry, project) for act_line, project in reader.attributed_acts()] == [
        (a1, CoordinationAddress(P, revision=R1)),
        (a2, CoordinationAddress(Q, revision=R2)),
        (b1, None),
    ]


def test_a_historical_session_open_without_project_reads_as_no_selection(tmp_path):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    path.write_bytes(ledger_bytes(*lines()))  # open_line() is the pre-amendment six-key shape
    reader = open_ledger_reader(tmp_path, SESSION)
    assert reader.initial_project is None
    assert [project for _, project in reader.attributed_acts()] == [None]
    evidence = read_ledger_evidence(tmp_path, SESSION)
    assert type(evidence) is not LedgerUnreadable
    assert "session-ledger-malformed" not in {finding.code for finding in reconcile((evidence,), {})}


def test_a_torn_select_leaves_the_previous_selection_standing(tmp_path):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    path.write_bytes(
        ledger_bytes(open_line(project=P_AT_R1), invocation_open("A")) + encode_line(select("A", Q_AT_R2))[:25]
    )
    reader = open_ledger_reader(tmp_path, SESSION)
    assert reader.torn_tail is True
    assert reader.initial_project == CoordinationAddress(P, revision=R1)
    assert selection_of(reader, "A") is None


@pytest.mark.parametrize(
    "line",
    [
        pytest.param(select("A", f"coord:{P}"), id="unpinned"),
        pytest.param(select("A", f"coord:{P}/{L}@{R1}"), id="subordinate"),
        pytest.param(select("A", "project-health"), id="not-an-address"),
        pytest.param(
            select("A", f"coord:{'A' * 32}@{R1}"), id="uppercase-hex"
        ),  # alphabetic hex: P's digits have no case
        pytest.param(select("A", f"coord:{P}@{R1}@{R2}"), id="extra-segment"),
        pytest.param(select("A", 5), id="not-a-string"),
        pytest.param({**select("A", P_AT_R1), "at": AT}, id="extra-key"),
        pytest.param({"line": "select", "invocation": "A"}, id="missing-project"),
        pytest.param({"line": "select", "invocation": "bad id!", "project": None}, id="bad-invocation-id"),
    ],
)
def test_a_malformed_select_line_is_refused_naming_its_number(tmp_path, line):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    path.write_bytes(ledger_bytes(open_line(project=None), invocation_open("A"), line))
    with pytest.raises(LedgerMalformed, match="line 3"):
        open_ledger_reader(tmp_path, SESSION)


@pytest.mark.parametrize("project", [f"coord:{P}", f"coord:{P}/{L}@{R1}", 7])
def test_a_malformed_session_open_project_is_refused(tmp_path, project):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    path.write_bytes(ledger_bytes(open_line(project=project)))
    with pytest.raises(LedgerMalformed, match="line 1"):
        open_ledger_reader(tmp_path, SESSION)


@pytest.mark.parametrize(
    "raw, message",
    [
        pytest.param(
            ledger_bytes(open_line(project=None), invocation_open("A"), invocation_open("B"), select("A", P_AT_R1)),
            "line 4",
            id="select-names-an-abandoned-invocation",
        ),
        pytest.param(
            ledger_bytes(
                open_line(project=None),
                invocation_open("A"),
                invocation_open("B"),
                invocation_close("B"),
                select("A", P_AT_R1),
            ),
            "line 5",
            id="select-while-no-invocation-is-current",
        ),
        pytest.param(
            ledger_bytes(open_line(project=None), invocation_open("A"), invocation_close("A"), select("A", P_AT_R1)),
            "line 4",
            id="select-after-its-invocation-closed",
        ),
        pytest.param(
            ledger_bytes(open_line(project=None), select("A", P_AT_R1)),
            "line 2",
            id="select-names-an-unopened-invocation",
        ),
        pytest.param(
            ledger_bytes(open_line(project=None), invocation_open("A"), select("A", P_AT_R1), select("A", None)),
            "line 4",
            id="a-second-select-in-one-invocation",
        ),
        pytest.param(
            ledger_bytes(
                open_line(project=None),
                invocation_open("A"),
                act("A"),
                invocation_open("B"),
                select("A", P_AT_R1),
                act("B"),
            ),
            "line 5",
            id="an-invalid-select-cannot-reattribute-a-later-act",
        ),
    ],
)
def test_a_select_the_writer_could_not_have_written_is_refused(tmp_path, raw, message):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    with pytest.raises(LedgerMalformed, match=message):
        open_ledger_reader(tmp_path, SESSION)
    evidence = read_ledger_evidence(tmp_path, SESSION)
    assert type(evidence) is LedgerUnreadable and message in evidence.error


def test_the_session_package_exports_the_selection_record_beside_the_other_ledger_records():
    """`WriterSession.invocation_selection` returns it and `InvocationRecord.selection`
    holds it, so it is public where `ActLine` and `InvocationRecord` are."""
    import beliefs.session as session_package

    assert "SelectLine" in session_package.__all__
    assert session_package.SelectLine is SelectLine


CORPUS = "4" * 32
VIEW = f"coord:{'1' * 32}@{'2' * 32}"
SUBORDINATE = f"coord:{'1' * 32}/{'3' * 32}@{'2' * 32}"


def sharing(name, **changes):
    line = {
        "line": "sharing",
        "invocation": name,
        "corpus": CORPUS,
        "marker": "5" * 32,
        "artifact": "6" * 64,
        "world": WORLD,
        "view": VIEW,
        "source": "provider:https://remote.test/a",
        "location": "https://remote.test/a",
        "verdict": "validated",
        "transition": "fetched",
        "at": AT,
    }
    line.update(changes)
    return line


def write_ledger(tmp_path, *raw):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    path.write_bytes(ledger_bytes(*raw))


def test_sharing_lines_round_trip_in_ledger_order_per_invocation_and_overall(tmp_path):
    write_ledger(
        tmp_path,
        open_line(),
        invocation_open("A"),
        sharing("A", transition="bound"),
        sharing("A", transition="fetched", view=SUBORDINATE),
        sharing("A", transition="admitted"),
        invocation_close("A"),
        invocation_open("B"),
        sharing("B", transition="mounted"),
    )
    reader = open_ledger_reader(tmp_path, SESSION)
    record_a = reader.invocation("A")
    assert record_a is not None
    assert [line.transition for line in record_a.sharing] == ["bound", "fetched", "admitted"]
    assert record_a.sharing[1].view == SUBORDINATE
    assert [line.transition for line in reader.sharing()] == ["bound", "fetched", "admitted", "mounted"]
    record_b = reader.invocation("B")
    assert record_b is not None
    assert record_b.sharing[0] == SharingLine(
        "B",
        CORPUS,
        "5" * 32,
        "6" * 64,
        WORLD,
        VIEW,
        "provider:https://remote.test/a",
        "https://remote.test/a",
        "validated",
        "mounted",
        AT,
    )


@pytest.mark.parametrize(
    ("bad", "message"),
    [
        (sharing("A", extra=1), "carries exactly"),
        ({k: v for k, v in sharing("A").items() if k != "verdict"}, "carries exactly"),
        (sharing("A", corpus="5" * 31), "corpus id"),
        (sharing("A", artifact="6" * 63), "artifact"),
        (sharing("A", marker="x" * 32), "marker"),
        (sharing("A", world="7" * 33), "world id"),
        (sharing("A", view=f"coord:{'1' * 32}"), "pinned"),
        (sharing("A", view="not-an-address"), "view"),
        (sharing("A", location=""), "location"),
        (sharing("A", verdict=""), "verdict"),
        (sharing("A", transition="inspected"), "transition"),
        (sharing("A", source=3), "source"),
        (sharing("A", at=""), "at"),
    ],
)
def test_a_malformed_sharing_line_is_refused_naming_its_number(tmp_path, bad, message):
    write_ledger(tmp_path, open_line(), invocation_open("A"), bad)
    with pytest.raises(LedgerMalformed, match=f"line 3.*{message}"):
        open_ledger_reader(tmp_path, SESSION)


def test_a_sharing_source_may_be_empty(tmp_path):
    write_ledger(tmp_path, open_line(), invocation_open("A"), sharing("A", source=""))
    assert open_ledger_reader(tmp_path, SESSION).sharing()[0].source == ""


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        ([open_line(), sharing("A")], "never opened"),
        ([open_line(), invocation_open("A"), invocation_close("A"), sharing("A")], "not the current invocation"),
        ([open_line(), invocation_open("A"), invocation_open("B"), sharing("A")], "not the current invocation"),
        (
            [
                open_line(),
                invocation_open("A"),
                invocation_close("A"),
                {"line": "session-close", "at": AT},
                sharing("A"),
            ],
            "no line follows session-close",
        ),
    ],
)
def test_a_sharing_line_the_writer_cannot_produce_is_refused(tmp_path, raw, message):
    write_ledger(tmp_path, *raw)
    with pytest.raises(LedgerMalformed, match=message):
        open_ledger_reader(tmp_path, SESSION)
    evidence = read_ledger_evidence(tmp_path, SESSION)
    assert type(evidence) is LedgerUnreadable and message in evidence.error


def test_a_pre_amendment_session_open_still_parses_with_sharing_lines(tmp_path):
    write_ledger(tmp_path, open_line(), invocation_open("A"), sharing("A"), sharing("A", transition="admitted"))
    reader = open_ledger_reader(tmp_path, SESSION)
    assert reader.initial_project is None
    assert len(reader.sharing()) == 2


def test_sharing_evidence_validates_each_field():
    good = {
        "corpus": CORPUS,
        "marker": "5" * 32,
        "artifact": "6" * 64,
        "world": WORLD,
        "view": VIEW,
        "source": "",
        "location": "https://remote.test/a",
    }
    assert SharingEvidence(**good).view == VIEW
    assert SharingEvidence(**{**good, "view": SUBORDINATE}).view == SUBORDINATE
    for field, value in [
        ("corpus", "5" * 31),
        ("marker", "X" * 32),
        ("artifact", "6" * 32),
        ("world", "7" * 31),
        ("view", f"coord:{'1' * 32}"),
        ("view", "nope"),
        ("location", ""),
    ]:
        with pytest.raises(ValueError, match=field):
            SharingEvidence(**{**good, field: value})
    with pytest.raises(TypeError, match="source"):
        SharingEvidence(**{**good, "source": 3})


@pytest.mark.parametrize("field", ["source", "location"])
def test_sharing_evidence_refuses_text_that_cannot_encode_as_utf8(field):
    """An isolated surrogate is a `str` the ledger cannot encode; the evidence
    refuses it at construction, before any door can act on it."""
    good = {
        "corpus": CORPUS,
        "marker": "5" * 32,
        "artifact": "6" * 64,
        "world": WORLD,
        "view": VIEW,
        "source": "provider:https://remote.test/a",
        "location": "https://remote.test/a",
    }
    with pytest.raises(ValueError, match=f"{field} must encode as UTF-8"):
        SharingEvidence(**{**good, field: "copy-\udcff"})


@pytest.mark.parametrize("field", ["source", "location", "verdict"])
def test_a_sharing_line_holding_an_escaped_surrogate_is_refused(tmp_path, field):
    """A hand-written ledger can escape a surrogate the writer never emits;
    the reader holds the line to the same encodability rule."""
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    escaped = json.dumps(sharing("A", **{field: "copy-\udcff"}), sort_keys=True, separators=(",", ":"))
    path.write_bytes(ledger_bytes(open_line(), invocation_open("A")) + escaped.encode("ascii") + b"\n")
    with pytest.raises(LedgerMalformed, match=f"line 3.*{field} must encode as UTF-8"):
        open_ledger_reader(tmp_path, SESSION)


def test_the_session_package_exports_the_sharing_records():
    import beliefs.session as session_package

    for name in ("SharingEvidence", "SharingLine", "TRANSITIONS"):
        assert name in session_package.__all__
    assert session_package.TRANSITIONS == TRANSITIONS == ("bound", "fetched", "admitted", "mounted", "retired")


LOCATION = "https://remote.test/a"
PREPARED = f"{SESSION}:A"


def artifact(name="A", **changes):
    return {
        "line": "artifact",
        "version": 1,
        "invocation": name,
        "transition": "prepared",
        "kind": "catalog",
        "sha256": DIGEST,
        "size": 12,
        "location": LOCATION,
        "predecessor": None,
        "prepared": None,
        "at": AT,
        **changes,
    }


def confirmation(name="A", **changes):
    return {
        "line": "confirmation",
        "version": 1,
        "invocation": name,
        "corpus": CORPUS,
        "marker": "5" * 32,
        "artifact": "6" * 64,
        "world": WORLD,
        "view": SUBORDINATE,
        "location": LOCATION,
        "verdict": "validated",
        "at": AT,
        **changes,
    }


def test_sharing_events_round_trip_in_ledger_order(tmp_path):
    from beliefs import session as session_package

    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    writer = LedgerWriter(path)
    try:
        for line in (
            open_line(),
            invocation_open("A"),
            artifact(predecessor=ENTRY),
            sharing("A", transition="bound"),
            confirmation(),
            invocation_close("A"),
            invocation_open("B"),
            sharing("B", transition="mounted"),
            artifact("B", transition="completed", predecessor=ENTRY, prepared=PREPARED),
            artifact("B", transition="imported", kind="providers"),
            artifact("B", transition="followed"),
        ):
            writer.append(line)
    finally:
        writer.close()

    reader = open_ledger_reader(tmp_path, SESSION)
    bound, mounted = reader.sharing()
    assert (bound.transition, mounted.transition) == ("bound", "mounted")
    artifact_type = session_package.ArtifactLine
    confirmation_type = session_package.ConfirmationLine
    assert reader.sharing_events() == (
        artifact_type("A", "prepared", "catalog", DIGEST, 12, LOCATION, ENTRY, None, AT),
        bound,
        confirmation_type("A", CORPUS, "5" * 32, "6" * 64, WORLD, SUBORDINATE, LOCATION, "validated", AT),
        mounted,
        artifact_type("B", "completed", "catalog", DIGEST, 12, LOCATION, ENTRY, PREPARED, AT),
        artifact_type("B", "imported", "providers", DIGEST, 12, LOCATION, None, None, AT),
        artifact_type("B", "followed", "catalog", DIGEST, 12, LOCATION, None, None, AT),
    )
    record_a, record_b = reader.invocations()
    assert record_a.sharing_events == reader.sharing_events()[:3] and record_a.sharing == (bound,)
    assert record_b.sharing_events == reader.sharing_events()[3:] and record_b.sharing == (mounted,)


@pytest.mark.parametrize(
    ("line", "field", "value", "message"),
    [
        (artifact, "version", 2, "version"),
        (artifact, "version", True, "version"),
        (artifact, "version", 1.0, "version"),
        (artifact, "invocation", "A:bad", "invocation"),
        (artifact, "transition", "published", "transition"),
        (artifact, "transition", "imported", "providers"),
        (artifact, "transition", "completed", "prepared"),
        (artifact, "kind", "publication", "artifact kind must"),
        (artifact, "sha256", "A" * 64, "sha256"),
        (artifact, "size", True, "size"),
        (artifact, "size", 1.0, "size"),
        (artifact, "size", 0, "size"),
        (artifact, "location", "http://remote.test/a", "location"),
        (artifact, "location", "https://REMOTE.test:443/a", "location"),
        (artifact, "location", "https://", "location"),
        (artifact, "predecessor", "a" * 63, "predecessor"),
        (artifact, "predecessor", DIGEST, "predecessor"),
        (artifact, "prepared", PREPARED, "prepared"),
        (artifact, "at", "", "at must"),
        (artifact, "at", "tomorrow", "at must"),
        (artifact, "at", "2026-9-05T12:00:00Z", "at must"),
        (artifact, "at", "2026-09-05T12:00:00.000Z", "at must"),
        (artifact, "extra", 1, "carries exactly"),
        (confirmation, "version", "1", "version"),
        (confirmation, "invocation", "", "invocation"),
        (confirmation, "corpus", "A" * 32, "corpus"),
        (confirmation, "marker", "5" * 31, "marker"),
        (confirmation, "artifact", "6" * 63, "artifact"),
        (confirmation, "world", "g" * 32, "world"),
        (confirmation, "view", f"coord:{P}", "pinned"),
        (confirmation, "location", "http://remote.test/a", "location"),
        (confirmation, "location", "https://remote.test", "location"),
        (confirmation, "verdict", "refuted", "verdict"),
        (confirmation, "at", None, "at must"),
        (confirmation, "at", "2026-02-30T12:00:00Z", "at must"),
        (confirmation, "at", "2026-09-05T12:00:00+00:00", "at must"),
        (confirmation, "source", "provider", "carries exactly"),
    ],
)
def test_malformed_sharing_event_is_refused_on_append_and_read(tmp_path, line, field, value, message):
    invalid = line(**{field: value})
    write_ledger(tmp_path, open_line(), invocation_open("A"))
    path = ledger_path(tmp_path, SESSION)
    before = path.read_bytes()
    writer = LedgerWriter(path)
    try:
        with pytest.raises(LedgerMalformed, match=f"an appended line.*{message}"):
            writer.append(invalid)
        assert path.read_bytes() == before
    finally:
        writer.close()
    path.write_bytes(before + encode_line(invalid))
    with pytest.raises(LedgerMalformed, match=f"line 3.*{message}"):
        open_ledger_reader(tmp_path, SESSION)
    evidence = read_ledger_evidence(tmp_path, SESSION)
    assert isinstance(evidence, LedgerUnreadable) and message in evidence.error


@pytest.mark.parametrize(
    ("line", "extra_field", "field"),
    [
        (artifact("A"), b'"version":2', "version"),
        (confirmation("A"), b'"verdict":"refuted"', "verdict"),
        (artifact("A"), rb'"s\u0069ze":12', "size"),
        (sharing("A"), b'"line":"artifact"', "line"),
    ],
)
def test_sharing_event_refuses_duplicate_wire_fields(tmp_path, line, extra_field, field):
    path = ledger_path(tmp_path, SESSION)
    write_ledger(tmp_path, open_line(), invocation_open("A"))
    path.write_bytes(path.read_bytes() + b"{" + extra_field + b"," + encode_line(line)[1:])
    with pytest.raises(LedgerMalformed, match=rf"line 3.*duplicate.*{field}"):
        open_ledger_reader(tmp_path, SESSION)
    evidence = read_ledger_evidence(tmp_path, SESSION)
    assert isinstance(evidence, LedgerUnreadable) and "duplicate" in evidence.error


def test_historical_sharing_accepts_its_original_timestamp_form(tmp_path):
    write_ledger(tmp_path, open_line(), invocation_open("A"), sharing("A", at="tomorrow"))
    (line,) = open_ledger_reader(tmp_path, SESSION).sharing()
    assert line.at == "tomorrow"


@pytest.mark.parametrize("prepared", ["not-a-token", f"{'g' * 32}:A", f"{SESSION}:a:b", f"{SESSION}:", True])
def test_malformed_preparation_reference_is_refused(tmp_path, prepared):
    write_ledger(tmp_path, open_line(), invocation_open("A"), artifact(transition="completed", prepared=prepared))
    with pytest.raises(LedgerMalformed, match="line 3.*prepared"):
        open_ledger_reader(tmp_path, SESSION)


@pytest.mark.parametrize("line", [artifact, confirmation])
def test_sharing_event_must_name_the_current_invocation(tmp_path, line):
    write_ledger(tmp_path, open_line(), invocation_open("A"), invocation_open("B"), line())
    with pytest.raises(LedgerMalformed, match="line 4.*not the current invocation"):
        open_ledger_reader(tmp_path, SESSION)


@pytest.mark.parametrize(
    ("raw", "message"),
    [
        pytest.param(
            ledger_bytes(open_line(), invocation_open("A"), invocation_open("B"), act("A")),
            "line 4",
            id="act-for-abandoned-invocation-while-another-is-current",
        ),
        pytest.param(
            ledger_bytes(open_line(), invocation_open("A"), invocation_open("B"), invocation_close("A")),
            "line 4",
            id="invocation-close-for-abandoned-invocation-while-another-is-current",
        ),
        pytest.param(
            ledger_bytes(open_line(), invocation_open("A"), invocation_open("B"), invocation_close("B"), act("A")),
            "line 5",
            id="act-for-abandoned-invocation-after-current-closed",
        ),
        pytest.param(
            ledger_bytes(
                open_line(), invocation_open("A"), invocation_open("B"), invocation_close("B"), invocation_close("A")
            ),
            "line 5",
            id="invocation-close-for-abandoned-invocation-after-current-closed",
        ),
    ],
)
def test_act_and_invocation_close_must_name_the_current_invocation(tmp_path, raw, message):
    path = ledger_path(tmp_path, SESSION)
    path.parent.mkdir(parents=True)
    path.write_bytes(raw)
    with pytest.raises(LedgerMalformed, match=f"{message}.*not the current invocation"):
        open_ledger_reader(tmp_path, SESSION)
    evidence = read_ledger_evidence(tmp_path, SESSION)
    assert type(evidence) is LedgerUnreadable and message in evidence.error


@pytest.mark.parametrize("line", [artifact, confirmation])
def test_sharing_event_refuses_missing_field(tmp_path, line):
    incomplete = line()
    del incomplete["version"]
    write_ledger(tmp_path, open_line(), invocation_open("A"), incomplete)
    with pytest.raises(LedgerMalformed, match="line 3.*carries exactly"):
        open_ledger_reader(tmp_path, SESSION)
