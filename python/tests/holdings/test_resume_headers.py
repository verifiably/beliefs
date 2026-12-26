"""Deciding whether a saved prefix and HTTP response belong together."""

from dataclasses import FrozenInstanceError, replace
from hashlib import sha256

import pytest

from beliefs.errors import MalformedRecord
from beliefs.holdings import _resume, transport

NAME = "retrieve-20260101T012345678901-42"
URL = "https://example.org/data"
DIGEST = "sha256:" + sha256(b"abc").hexdigest()
TAG = '"v,1"'
MODIFIED = "Sun, 06 Nov 1994 08:49:37 GMT"
DATE = "Sun, 06 Nov 1994 08:50:37 GMT"


def saved():
    return transport.PartialDownload(NAME, DIGEST, 3, DIGEST, 6, TAG, None)


def test_resource_binds_both_urls_in_order():
    hop = "https://example.net/data?token=x"
    assert (
        _resume.resource(URL, hop)
        == "sha256:" + sha256(b"https://example.org/data\0https://example.net/data?token=x").hexdigest()
    )


def test_handoff_is_immutable():
    prefix = saved()
    result = transport.ResumeResult(transport.Failed("timeout", "timeout"), prefix, False)
    for record, field, value in [(prefix, "size", 4), (result, "ranged", True)]:
        with pytest.raises(FrozenInstanceError):
            setattr(record, field, value)


@pytest.mark.parametrize(
    "change",
    [
        {"name": "../" + NAME},
        {"name": NAME + "\n"},
        {"name": "retrieve-20260101T012345678901-٣"},
        {"resource": "sha256:" + "F" * 64},
        {"digest": DIGEST[:-1]},
        {"digest": None},
        {"size": True},
        {"size": 0},
        {"size": -1},
        {"total": 3},
        {"total": 6.0},
        {"total": False},
        {"validator": 'W/"v"'},
        {"validator": '"bad\r\nHost: x"'},
        {"validator": MODIFIED},
        {"date": DATE},
        {"validator": MODIFIED, "date": MODIFIED},
        {"validator": None},
    ],
)
def test_malformed_saved_fields_are_refused(change):
    with pytest.raises(MalformedRecord):
        replace(saved(), **change)


@pytest.mark.parametrize(
    ("tags", "modified", "dates", "expected"),
    [
        ([TAG], [MODIFIED], [DATE], (TAG, None)),
        (['""'], [], [], ('""', None)),
        (['W/"v"'], [MODIFIED], [DATE], None),
        (['"v"', '"v"'], [MODIFIED], [DATE], None),
        (['"a", "b"'], [], [], None),
        (['"x y"'], [], [], None),
        (['"é"'], [], [], None),
        (['"x"\r\n'], [], [], None),
        ([], [MODIFIED], [DATE], (MODIFIED, DATE)),
        ([], [MODIFIED], [DATE.replace("50:37", "50:36")], None),
        ([], [MODIFIED], [DATE.replace("Sun", "Mon")], None),
        ([], [MODIFIED], [DATE.replace("GMT", "UTC")], None),
        ([], [MODIFIED, MODIFIED], [DATE], None),
        ([], [MODIFIED], [DATE, DATE], None),
        ([], [MODIFIED], [], None),
        ([], [], [], None),
    ],
)
def test_validator_precedence(tags, modified, dates, expected):
    assert _resume.validator(tags, modified, dates) == expected


def proof(*pairs, partial=None, chunked=False):
    return _resume.proof(list(pairs), chunked, partial)


LENGTH = ("Content-Length", "3")
RANGE = ("Content-Range", "ByTeS 3-5/6")
ETAG = ("ETag", TAG)
CHUNKED = ("Transfer-Encoding", "chunked")


@pytest.mark.parametrize(
    ("pairs", "chunked", "category"),
    [
        ([], False, "protocol"),
        ([LENGTH, RANGE], False, "protocol"),
        ([LENGTH, LENGTH], False, "length-malformed"),
        ([(LENGTH[0], "+3")], False, "length-malformed"),
        ([(LENGTH[0], "")], False, "length-malformed"),
        ([(LENGTH[0], "٣")], False, "length-malformed"),
        ([(LENGTH[0], "9" * 5000)], False, "length-malformed"),
        ([CHUNKED, LENGTH], True, "protocol"),
        ([CHUNKED, CHUNKED], True, "protocol"),
        ([(CHUNKED[0], "chunked ")], False, "protocol"),
        ([(CHUNKED[0], "gzip, chunked")], True, "protocol"),
        ([LENGTH, ("Content-Encoding", "gzip")], False, "content-encoding"),
        ([LENGTH, ("Content-Encoding", "identity"), ("content-encoding", "identity")], False, "content-encoding"),
    ],
)
def test_ambiguous_whole_response(pairs, chunked, category):
    assert proof(*pairs, chunked=chunked) == category


def test_usable_whole_response():
    assert proof(("Content-Length", " \t003 "), ETAG) == _resume.Proof(3, (TAG, None))
    assert proof(CHUNKED, chunked=True) == _resume.Proof(None, None)
    assert proof(LENGTH, ETAG, ETAG) == _resume.Proof(3, None)


@pytest.mark.parametrize(
    "value",
    [
        "bytes 2-5/6",
        "bytes 3-4/6",
        "bytes 3-2/3",
        "bytes 3-5/*",
        "bytes 3-6/7",
        "bytes */6",
        "bytes 3-/6",
        "bytes 3-5/６",
        "items 3-5/6",
        "bytes 3-5/6, bytes 7-8/9",
        "bytes 3-5/" + "9" * 5000,
    ],
)
def test_wrong_range(value):
    assert proof(ETAG, ("Content-Range", value), partial=saved()) == "protocol"


@pytest.mark.parametrize(
    "pairs",
    [
        [RANGE],
        [ETAG],
        [RANGE, RANGE, ETAG],
        [RANGE, ETAG, ETAG],
        [RANGE, ("ETag", '"changed"')],
        [RANGE, ETAG, ("Content-Type", "Multipart/ByteRanges; boundary=part")],
    ],
)
def test_unproven_suffix(pairs):
    assert proof(*pairs, partial=saved()) == "protocol"


def test_single_suffix():
    assert proof(RANGE, ETAG, partial=replace(saved(), total=None)) == _resume.Proof(6, (TAG, None))
    assert proof(RANGE, ETAG, LENGTH, partial=saved()) == _resume.Proof(6, (TAG, None))
    assert proof(RANGE, ETAG, ("Content-Length", "6"), partial=saved()) == "length-mismatch"
    dated = replace(saved(), validator=MODIFIED, date=DATE)
    echo = ("Last-Modified", MODIFIED)
    assert proof(RANGE, echo, partial=dated) == _resume.Proof(6, (MODIFIED, DATE))
    assert proof(RANGE, echo, ETAG, partial=dated) == "protocol"
    assert proof(RANGE, echo, echo, partial=dated) == "protocol"
    assert proof(RANGE, ("Last-Modified", DATE), partial=dated) == "protocol"
