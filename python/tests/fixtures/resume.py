"""Local HTTP responses and saved bytes for resume tests."""

from hashlib import sha256
from http.client import HTTPResponse
from io import BytesIO
from typing import Any

from beliefs.holdings.transport import PartialDownload, RetrievalBounds

URL = "https://example.org/data"
NAME = "retrieve-20260101T012345678901-42"
TAG = '"v1"'
BOUNDS = RetrievalBounds(5, 6, 3)


def digest(data):
    return "sha256:" + sha256(data).hexdigest()


RESOURCE = digest((URL + "\0" + URL).encode())


def prefix(scratch, total: int | None = 6):
    (scratch / NAME).write_bytes(b"abc")
    return PartialDownload(NAME, RESOURCE, 3, digest(b"abc"), total, TAG, None)


class Response:
    """The stream may fail between any two successful bounded reads."""

    def __init__(self, status, headers, *events):
        self.status = status
        self.headers = headers
        self.chunked = headers.get("Transfer-Encoding") == "chunked"
        self.events = list(events)
        self.reads = []

    def getheaders(self):
        return list(self.headers.items())

    def getheader(self, name):
        return self.headers.get(name)

    def read(self, size):
        self.reads.append(size)
        assert size > 0
        if not self.events:
            return b""
        event = self.events.pop(0)
        if isinstance(event, BaseException):
            raise event
        if len(event) > size:
            self.events.insert(0, event[size:])
        return event[:size]


def decoded(status, headers, body):
    class Socket:
        def makefile(self, mode):
            return BytesIO(f"HTTP/1.1 {status} OK\r\n{headers}\r\n\r\n".encode() + body)

    sock: Any = Socket()
    response = HTTPResponse(sock)
    response.begin()
    return response
