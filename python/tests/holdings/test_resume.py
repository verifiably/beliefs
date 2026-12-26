"""A call sends one GET plus redirects, keeping each retry visible to its caller."""

from dataclasses import replace
from typing import Any

import pytest
from fixtures.resume import BOUNDS, NAME, RESOURCE, TAG, URL, Exchange, Response, decoded, digest, prefix

from beliefs.errors import MalformedRecord
from beliefs.holdings import transport as t
from beliefs.holdings.records import url_locator

LOCATOR = url_locator(URL)
MODIFIED = "Sun, 06 Nov 1994 08:49:37 GMT"
DATE = "Sun, 06 Nov 1994 08:50:37 GMT"
PLAIN = {"Host": "example.org", "Accept-Encoding": "identity"}


def attempt(scratch, exchange, partial=None, bounds=BOUNDS):
    return t.retrieve_resumable(LOCATOR, bounds, exchange.seam(), scratch, partial=partial)


def assert_failure(result, category, status):
    assert isinstance(result.outcome, t.Failed)
    assert (result.outcome.category, result.outcome.status) == (category, status)


@pytest.mark.parametrize("date_form", [False, True])
def test_resume_across_drops(tmp_path, date_form):
    validator = MODIFIED if date_form else TAG
    echo = {"Last-Modified": MODIFIED} if date_form else {"ETag": TAG}
    start = Exchange(Response(200, {"Transfer-Encoding": "chunked", "Date": DATE, **echo}, b"abc", TimeoutError()))
    first = attempt(tmp_path, start)
    assert_failure(first, "timeout", 200)
    assert not first.ranged and start.requests == [("GET", "/data", PLAIN)]
    assert first.partial is not None
    assert (first.partial.resource, first.partial.total, first.partial.size) == (RESOURCE, None, 3)
    mid = Exchange(Response(206, {"Content-Range": "bytes 3-5/6", **echo}, b"d", ConnectionResetError()))
    second = attempt(tmp_path, mid, first.partial)
    assert_failure(second, "connection", 206)
    assert second.ranged
    assert mid.requests == [("GET", "/data", {**PLAIN, "Range": "bytes=3-", "If-Range": validator})]
    assert second.partial is not None
    assert second.partial == replace(first.partial, name=second.partial.name, total=6, size=4, digest=digest(b"abcd"))
    end = Exchange(Response(206, {"Content-Range": "bytes 4-5/6", "Content-Length": "2", **echo}, b"ef"))
    last = attempt(tmp_path, end, second.partial)
    assert last.ranged and last.partial is None and isinstance(last.outcome, t.Retrieved)
    assert last.outcome.path.read_bytes() == b"abcdef"
    assert (last.outcome.digest, last.outcome.status, last.outcome.size) == (digest(b"abcdef"), 206, 6)
    assert end.requests == [("GET", "/data", {**PLAIN, "Range": "bytes=4-", "If-Range": validator})]
    assert (tmp_path / first.partial.name).read_bytes() == b"abc"
    assert (tmp_path / second.partial.name).read_bytes() == b"abcd"
    assert [x.closed for x in (start, mid, end)] == [1, 1, 1]


def test_missing_final_chunk_next_request_reuses_original_offset(tmp_path, monkeypatch):
    monkeypatch.setattr(t, "CHUNK", 3)
    original = prefix(tmp_path)
    headers = f"Transfer-Encoding: chunked\r\nETag: {TAG}\r\nContent-Range: bytes 3-5/6"
    failed = attempt(tmp_path, Exchange(decoded(206, headers, b"3\r\ndef\r\n")), original)
    assert_failure(failed, "protocol", 206)
    assert failed.ranged and failed.partial == original
    assert list(tmp_path.iterdir()) == [tmp_path / NAME]
    retry = Exchange(decoded(206, headers, b"3\r\ndef\r\n0\r\n\r\n"))
    result = attempt(tmp_path, retry, failed.partial)
    assert isinstance(result.outcome, t.Retrieved)
    assert result.outcome.path.read_bytes() == b"abcdef"
    assert retry.requests[0][2]["Range"] == "bytes=3-"


def test_invalid_input_never_connects(tmp_path):
    exchange = Exchange(Response(404, {}))
    with pytest.raises(MalformedRecord):
        attempt(tmp_path, exchange, object())
    bad_locator: Any = None
    with pytest.raises(MalformedRecord):
        t.retrieve_resumable(bad_locator, BOUNDS, exchange.seam(), tmp_path)
    assert not exchange.connections


HOP = "https://other.example.net/file?private=abc"
REDIRECT = Response(302, {"Location": HOP})
FULL = {"Content-Length": "6", "ETag": TAG}


def test_range_is_hop_local(tmp_path):
    initial = Exchange(REDIRECT, Response(200, FULL, b"abc"))
    first = attempt(tmp_path, initial)
    assert first.partial is not None
    assert first.partial.resource == digest((URL + "\0" + HOP).encode())
    assert "private" not in repr(first)
    exchange = Exchange(REDIRECT, Response(302, {"Location": URL}), Response(200, FULL, b"123456"))
    result = attempt(tmp_path, exchange, first.partial)
    assert exchange.requests == [
        ("GET", "/data", PLAIN),
        (
            "GET",
            "/file?private=abc",
            {"Host": "other.example.net", "Accept-Encoding": "identity", "Range": "bytes=3-", "If-Range": TAG},
        ),
        ("GET", "/data", PLAIN),
    ]
    assert exchange.connections == [("93.184.216.34", 5)] * 3 and exchange.closed == 3
    assert isinstance(result.outcome, t.Retrieved) and result.outcome.path.read_bytes() == b"123456"
    assert not result.ranged and "private" not in repr(result)
    assert len(list(tmp_path.iterdir())) == 2


def test_stale_prefix_cannot_return(tmp_path):
    original = prefix(tmp_path)
    (tmp_path / NAME).write_bytes(b"xyz")
    exchange = Exchange(Response(503, {}))
    result = attempt(tmp_path, exchange, original)
    assert exchange.requests == [("GET", "/data", PLAIN)]
    assert not result.ranged and result.partial is None
    assert (tmp_path / NAME).read_bytes() == b"xyz"


def test_copy_precedes_connect_and_follows_preflight(tmp_path):
    original = prefix(tmp_path)
    exchange = Exchange(Response(408, {}))

    def resolve(host, port):
        assert list(tmp_path.iterdir()) == [tmp_path / NAME]
        return ["93.184.216.34"]

    def connect(approved, timeout):
        assert len(list(tmp_path.iterdir())) == 2
        return exchange.connect(approved, timeout)

    result = t.retrieve_resumable(LOCATOR, BOUNDS, t.UrlSeam(resolve, connect), tmp_path, partial=original)
    assert result.ranged and result.partial == original
    assert list(tmp_path.iterdir()) == [tmp_path / NAME]


@pytest.mark.parametrize("redirect", [True, False])
def test_resolution_refusal(tmp_path, redirect):
    original = prefix(tmp_path)
    exchange = Exchange(REDIRECT)

    def resolve(host, port):
        return ["93.184.216.34"] if redirect and host == "example.org" else []

    result = t.retrieve_resumable(LOCATOR, BOUNDS, t.UrlSeam(resolve, exchange.connect), tmp_path, partial=original)
    assert result.partial == original and result.ranged == redirect
    if redirect:
        assert_failure(result, "redirect-refused", None)
        assert isinstance(result.outcome, t.Failed)
        assert result.outcome.refusal == "unresolvable" and result.outcome.hop == 1
    else:
        assert result.outcome == t.NotAttempted("unresolvable")
    assert "private" not in repr(result) and len(exchange.requests) == int(redirect)


def test_rejected_redirect_and_limit(tmp_path):
    original = prefix(tmp_path)
    for location, category in [
        ("https://bad port/secret", "redirect-refused"),
        ("http://other/secret", "redirect-refused"),
        (None, "redirect-without-location"),
    ]:
        exchange = Exchange(Response(302, {"Location": location}))
        result = attempt(tmp_path, exchange, original)
        assert isinstance(result.outcome, t.Failed)
        assert result.ranged and result.partial is None and result.outcome.category == category
        assert "secret" not in repr(result) and exchange.closed == 1
    result = attempt(tmp_path, Exchange(REDIRECT), original, t.RetrievalBounds(5, 6, 0))
    assert isinstance(result.outcome, t.Failed)
    assert result.ranged and result.outcome.category == "redirect-limit" and result.partial is None


@pytest.mark.parametrize(
    ("response", "category"),
    [
        (Response(416, {"Content-Range": "bytes */3"}), "status"),
        (Response(206, {"ETag": '"new"', "Content-Range": "bytes 3-5/6"}), "protocol"),
        (Response(206, {"Content-Range": "bytes 3-5/6"}), "protocol"),
        (Response(206, {"ETag": TAG, "Content-Range": "bytes 2-5/6"}), "protocol"),
        (Response(206, {"ETag": TAG, "Content-Range": "bytes 3-5/6", "Content-Length": "6"}), "length-mismatch"),
        (Response(200, {"Content-Range": "bytes 0-5/6", **FULL}), "protocol"),
        (Response(200, {}, b"unframed"), "protocol"),
    ],
)
def test_restart_is_a_separate_attempt(tmp_path, response, category):
    original = prefix(tmp_path)
    exchange = Exchange(response)
    result = attempt(tmp_path, exchange, original)
    assert_failure(result, category, response.status)
    assert result.ranged and result.partial is None and len(exchange.requests) == 1
    assert list(tmp_path.iterdir()) == [tmp_path / NAME]
    retry = Exchange(Response(200, FULL, b"abcdef"))
    complete = attempt(tmp_path, retry, result.partial)
    assert retry.requests == [("GET", "/data", PLAIN)]
    assert isinstance(complete.outcome, t.Retrieved)
    assert not complete.ranged and complete.outcome.path.read_bytes() == b"abcdef"


@pytest.mark.parametrize("complete", [True, False])
def test_ignored_range_restarts_from_zero(tmp_path, complete):
    original = prefix(tmp_path)
    body = b"12345" if complete else b"12"
    result = attempt(tmp_path, Exchange(Response(200, {"ETag": '"new"', "Content-Length": "5"}, body)), original)
    assert result.ranged and (tmp_path / NAME).read_bytes() == b"abc"
    if complete:
        assert isinstance(result.outcome, t.Retrieved)
        assert result.outcome.digest == digest(body) and result.outcome.size == 5
    else:
        assert_failure(result, "length-mismatch", 200)
        assert result.partial is not None
        assert result.partial == replace(
            original, name=result.partial.name, validator='"new"', total=5, size=2, digest=digest(body)
        )
    assert len(list(tmp_path.iterdir())) == 2


@pytest.mark.parametrize("status", [206, 416])
def test_unsolicited_is_plain_status(tmp_path, status):
    result = attempt(tmp_path, Exchange(Response(status, {}, b"abc")))
    assert_failure(result, "status", status)
    assert not result.ranged and result.partial is None and not list(tmp_path.iterdir())


@pytest.mark.parametrize("status", [408, 429, 500, 503, 599, 400, 404])
def test_status_retention(tmp_path, status):
    original = prefix(tmp_path)
    result = attempt(tmp_path, Exchange(Response(status, {"Retry-After": "17"})), original)
    assert_failure(result, "status", status)
    assert result.ranged and result.partial == (None if status in (400, 404) else original)
    assert isinstance(result.outcome, t.Failed)
    assert result.outcome.retry_after == (17 if status in (429, 503) else None)
    assert list(tmp_path.iterdir()) == [tmp_path / NAME]


@pytest.mark.parametrize("stage", ["connect", "request", "getresponse", "close", "write", "read"])
def test_unexpected_exception_removes_work(tmp_path, stage, monkeypatch):
    original = prefix(tmp_path)

    def fail(*args, **kwargs):
        raise RuntimeError("unexpected")

    response = Response(206, {"Content-Range": "bytes 3-5/6", "ETag": TAG}, b"def")
    exchange = Exchange(response)
    if stage == "read":
        monkeypatch.setattr(response, "read", fail)
    elif stage == "write":
        append = t._Work.append

        def write(work, data):
            if data == b"def":
                fail()
            append(work, data)

        monkeypatch.setattr(t._Work, "append", write)
    else:
        monkeypatch.setattr(exchange, stage, fail)
    with pytest.raises(RuntimeError, match="unexpected"):
        attempt(tmp_path, exchange, original)
    assert list(tmp_path.iterdir()) == [tmp_path / NAME]
    assert (tmp_path / NAME).read_bytes() == b"abc"
    assert exchange.closed == int(stage not in ("connect", "close"))


@pytest.mark.parametrize("stage", ["connect", "request", "getresponse"])
@pytest.mark.parametrize(("error", "category"), [(TimeoutError(), "timeout"), (ConnectionResetError(), "connection")])
def test_exception_before_body(tmp_path, stage, error, category, monkeypatch):
    original = prefix(tmp_path)
    exchange = Exchange()

    def fail(*args, **kwargs):
        raise error

    monkeypatch.setattr(exchange, stage, fail)
    result = attempt(tmp_path, exchange, original)
    assert_failure(result, category, None)
    assert result.ranged == (stage == "getresponse") and result.partial == original
    assert list(tmp_path.iterdir()) == [tmp_path / NAME]


def test_no_range_to_other_target_even_with_same_validator(tmp_path):
    original = prefix(tmp_path)
    exchange = Exchange(REDIRECT, Response(200, FULL, b"abc"))
    result = attempt(tmp_path, exchange, original)
    assert exchange.requests[-1][2] == {"Host": "other.example.net", "Accept-Encoding": "identity"}
    assert not result.ranged and result.partial is not None
    assert result.partial.resource != original.resource and result.partial.validator == original.validator
    assert "private" not in repr(result)


@pytest.mark.parametrize(
    ("status", "hidden"),
    [
        (200, "Content-Length: 6"),
        (200, "Content-Range: bytes 0-2/6"),
        (206, 'ETag: "different"'),
    ],
)
def test_header_defect_invalidates_body_proof(tmp_path, status, hidden):
    original = prefix(tmp_path)
    headers = f"Content-Length: 3\r\nETag: {TAG}\r\n"
    if status == 206:
        headers += "Content-Range: bytes 3-5/6\r\n"
    response = decoded(status, headers + "Bad field: value\r\n" + hidden, b"xyz123")
    assert response.headers.defects
    result = attempt(tmp_path, Exchange(response), original)
    assert_failure(result, "protocol", status)
    assert result.ranged and result.partial is None
    assert list(tmp_path.iterdir()) == [tmp_path / NAME]
    assert (tmp_path / NAME).read_bytes() == b"abc"


@pytest.mark.parametrize("status", [429, 503])
@pytest.mark.parametrize(
    "value", ["Sun, 06 Nov 9999999999999999 08:50:37 GMT", "Sun, 06 Nov 1994 08:50:37 +9999999999999999"]
)
def test_overflowing_delay_preserves_retryable_status(tmp_path, status, value):
    original = prefix(tmp_path)
    response = decoded(status, "Retry-After: " + value, b"")
    result = attempt(tmp_path, Exchange(response), original)
    assert_failure(result, "status", status)
    assert isinstance(result.outcome, t.Failed) and result.outcome.retry_after is None
    assert result.ranged and result.partial == original and list(tmp_path.iterdir()) == [tmp_path / NAME]


@pytest.mark.parametrize("length", ["", "\r\nContent-Length: 3"])
def test_short_suffix_reports_the_promised_range(tmp_path, length):
    original = prefix(tmp_path)
    response = decoded(206, f"Content-Range: bytes 3-5/6\r\nETag: {TAG}" + length, b"d")
    result = attempt(tmp_path, Exchange(response), original)
    assert_failure(result, "length-mismatch", 206)
    assert isinstance(result.outcome, t.Failed) and result.outcome.reason == "body shorter than 3-byte range"
    assert result.partial is not None and result.partial.size == 4
