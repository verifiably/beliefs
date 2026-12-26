"""Streaming never destroys the input and never hands off an unconfirmed whole file."""

import os
from contextlib import ExitStack
from http.client import IncompleteRead

import pytest
from fixtures.resume import BOUNDS, NAME, RESOURCE, TAG, Response, decoded, digest, prefix

from beliefs.errors import MalformedRecord
from beliefs.holdings import transport as t


def test_input_and_collision_survive(tmp_path, monkeypatch):
    original = prefix(tmp_path)
    source = tmp_path / NAME
    with ExitStack() as files:
        work = t._prepare(files, tmp_path, original, BOUNDS)
        assert work is not None
        assert work.path != source and work.path.stat().st_mode & 0o777 == 0o600
        assert work.size == 3 and "sha256:" + work.hasher.hexdigest() == original.digest
    monkeypatch.setattr(t, "_new_name", lambda: NAME)
    with pytest.raises(FileExistsError), ExitStack() as files:
        t._prepare(files, tmp_path, original, BOUNDS)
    assert list(tmp_path.iterdir()) == [source]
    assert source.read_bytes() == b"abc"


@pytest.mark.parametrize("kind", ["symlink", "directory", "fifo", "hardlink"])
def test_reject_unsafe_input(tmp_path, kind):
    original = prefix(tmp_path)
    path = tmp_path / NAME
    target = path.rename(tmp_path / "other")
    if kind == "symlink":
        path.symlink_to(target)
    elif kind == "hardlink":
        path.hardlink_to(target)
    elif kind == "directory":
        path.mkdir()
    else:
        os.mkfifo(path)
    with pytest.raises(MalformedRecord), ExitStack() as files:
        t._prepare(files, tmp_path, original, BOUNDS)
    assert target.read_bytes() == b"abc"


@pytest.mark.parametrize("data", [None, b"abc!", b"xyz"])
def test_changed_input_is_ineligible(tmp_path, data):
    original = prefix(tmp_path)
    path = tmp_path / NAME
    path.unlink()
    if data is not None:
        path.write_bytes(data)
    with ExitStack() as files:
        assert t._prepare(files, tmp_path, original, BOUNDS) is None
        assert list(tmp_path.iterdir()) == ([] if data is None else [path])


@pytest.mark.parametrize(("total", "limit"), [(None, 3), (6, 5)])
def test_tight_bounds_skip_copy(tmp_path, total, limit, monkeypatch):
    original = prefix(tmp_path, total)
    monkeypatch.setattr(t, "_new_name", lambda: pytest.fail("unnecessary copy"))
    with ExitStack() as files:
        assert t._prepare(files, tmp_path, original, t.RetrievalBounds(5, limit, 3)) is None


def receive(scratch, response, partial=None, limit=6):
    bounds = t.RetrievalBounds(5, limit, 3)
    with ExitStack() as files:
        work = t._prepare(files, scratch, partial, bounds) if partial else None
        return t._receive(files, scratch, response, bounds, resource=RESOURCE, partial=partial, work=work)


def suffix(*events):
    return Response(206, {"ETag": TAG, "Content-Range": "bytes 3-5/6"}, *events)


@pytest.mark.parametrize("limit", [5, 6, 7])
@pytest.mark.parametrize("resume", [False, True])
def test_whole_file_ceiling(tmp_path, limit, resume):
    original = prefix(tmp_path, None) if resume else None
    response = suffix(b"def") if resume else Response(200, {"Content-Length": "6"}, b"abcdef")
    result = receive(tmp_path, response, original, limit)
    assert result.partial is None
    if limit < 6:
        assert isinstance(result.outcome, t.Failed) and result.outcome.category == "byte-bound"
        assert response.reads == []
        assert sorted(p.name for p in tmp_path.iterdir()) == ([NAME] if resume else [])
    else:
        assert isinstance(result.outcome, t.Retrieved)
        assert (result.outcome.digest, result.outcome.size) == (digest(b"abcdef"), 6)
        assert result.outcome.status == response.status
        assert result.outcome.path.read_bytes() == b"abcdef"
        assert response.reads == [limit + 1 - (3 if resume else 0), limit - 5]


@pytest.mark.parametrize(("limit", "category"), [(6, "byte-bound"), (10, "length-mismatch")])
def test_excess_never_retained(tmp_path, limit, category):
    original = prefix(tmp_path)
    response = suffix(b"de", b"fg", b"never read")
    result = receive(tmp_path, response, original, limit)
    assert isinstance(result.outcome, t.Failed) and result.outcome.category == category
    assert result.partial is None
    assert list(tmp_path.iterdir()) == [tmp_path / NAME]
    assert response.reads == [limit - 2, limit - 4]


def test_short_local_write_propagates(tmp_path, monkeypatch):
    original = prefix(tmp_path)
    with pytest.raises(OSError, match="short"), ExitStack() as files:
        work = t._prepare(files, tmp_path, original, BOUNDS)
        assert work is not None
        monkeypatch.setattr(work.handle, "write", lambda data: len(data) - 1)
        t._receive(files, tmp_path, suffix(b"def"), BOUNDS, resource=RESOURCE, partial=original, work=work)
    assert list(tmp_path.iterdir()) == [tmp_path / NAME]


@pytest.mark.parametrize(
    ("error", "category"),
    [
        (TimeoutError(), "timeout"),
        (ConnectionResetError(), "connection"),
        (IncompleteRead(b"not returned"), "protocol"),
        (b"", "length-mismatch"),
    ],
)
@pytest.mark.parametrize("resume", [True, False])
@pytest.mark.parametrize("progress", [True, False])
def test_interrupted_body(tmp_path, error, category, resume, progress):
    original = prefix(tmp_path, None) if resume else None
    events = [b"d", error] if progress else [error]
    response = suffix(*events) if resume else Response(200, {"Content-Length": "6", "ETag": TAG}, *events)
    result = receive(tmp_path, response, original)
    assert isinstance(result.outcome, t.Failed)
    assert (result.outcome.category, result.outcome.status) == (category, response.status)
    if progress:
        data = b"abcd" if resume else b"d"
        assert result.partial is not None
        path = tmp_path / result.partial.name
        assert result.partial == t.PartialDownload(path.name, RESOURCE, len(data), digest(data), 6, TAG, None)
        assert path.read_bytes() == data
    else:
        assert result.partial == original
    assert len(list(tmp_path.iterdir())) == int(resume) + int(progress)


def test_unknown_total_requires_usable_validator(tmp_path):
    for tag in [None, 'W/"v"', TAG]:
        headers = {"Transfer-Encoding": "chunked"}
        if tag:
            headers["ETag"] = tag
        result = receive(tmp_path, Response(200, headers, b"ab", TimeoutError()))
        if tag == TAG:
            assert result.partial is not None
            assert result.partial.total is None and result.partial.digest == digest(b"ab")
        else:
            assert result.partial is None and not list(tmp_path.iterdir())


@pytest.mark.parametrize("error", [TimeoutError(), ConnectionResetError(), IncompleteRead(b"")])
def test_error_after_expected_bytes(tmp_path, error):
    fresh = receive(tmp_path, Response(200, {"Content-Length": "6", "ETag": TAG}, b"abcdef", error))
    assert isinstance(fresh.outcome, t.Failed) and fresh.partial is None
    original = prefix(tmp_path)
    response = suffix(b"def", error)
    response.headers["Transfer-Encoding"] = "chunked"
    response.chunked = True
    result = receive(tmp_path, response, original)
    assert isinstance(result.outcome, t.Failed) and result.partial == original and result.ranged
    assert result.outcome.status == 206
    assert list(tmp_path.iterdir()) == [tmp_path / NAME]


@pytest.mark.parametrize(
    ("length", "end", "size"),
    [
        (t.CHUNK, b"0\r\n\r\n", None),
        (t.CHUNK, b"", 3),
        (3, b"", 3),
        (t.CHUNK + 3, b"", 3 + t.CHUNK),
    ],
)
def test_final_chunk_decides_completion(tmp_path, length, end, size):
    total = length + 3
    original = prefix(tmp_path, total)
    headers = f"Transfer-Encoding: chunked\r\nETag: {TAG}\r\nContent-Range: bytes 3-{total - 1}/{total}"
    response = decoded(206, headers, f"{length:x}\r\n".encode() + b"d" * length + b"\r\n" + end)
    reads = []
    read = response.read

    def trace(amt=None):
        reads.append(amt)
        return read(amt)

    response.read = trace
    result = receive(tmp_path, response, original, total)
    if length == t.CHUNK:
        assert reads == [t.CHUNK, 1]
    assert result.ranged
    if size is None:
        assert isinstance(result.outcome, t.Retrieved) and result.outcome.digest == digest(b"abc" + b"d" * length)
        assert result.partial is None
    else:
        assert isinstance(result.outcome, t.Failed)
        assert (result.outcome.status, result.outcome.category) == (206, "protocol")
        if size == 3:
            assert result.partial == original and list(tmp_path.iterdir()) == [tmp_path / NAME]
        else:
            assert result.partial is not None and result.partial.size == size
            assert result.partial.digest == digest(b"abc" + b"d" * t.CHUNK)
    assert (tmp_path / NAME).read_bytes() == b"abc"


@pytest.mark.parametrize(
    ("headers", "wire", "expected"),
    [
        ("Content-Length: 3", b"abcdef", b"abc"),
        ("Transfer-Encoding: chunked", b"3\r\nabc\r\n0\r\n", b"abc"),
        ("Transfer-Encoding: chunked ", b"3\r\nabc\r\n0\r\n\r\n", None),
    ],
)
def test_decoder_boundary(tmp_path, headers, wire, expected):
    response = decoded(200, headers, wire)
    result = receive(tmp_path, response)
    if expected is None:
        assert isinstance(result.outcome, t.Failed) and result.outcome.category == "protocol"
        assert not list(tmp_path.iterdir())
    else:
        assert isinstance(result.outcome, t.Retrieved) and result.outcome.path.read_bytes() == expected
