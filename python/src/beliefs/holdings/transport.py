"""The URL dereference boundary.

The survey instrument's preflight, pinned connection and streaming fetch,
made total over an injectable seam: `retrieve` answers with the **phase** the
look classifies from and never raises for a resolution, transport, status or
bound condition. Nothing here reads the network unless the production seam is
supplied; every test injects a scripted one.
"""

from __future__ import annotations

import hashlib
import ipaddress
import math
import os
import secrets
import socket
import ssl
import stat
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from http.client import HTTPException, HTTPSConnection, IncompleteRead
from pathlib import Path
from typing import Any, BinaryIO, final
from urllib.parse import urljoin, urlsplit

from beliefs.errors import MalformedRecord
from beliefs.holdings import _resume
from beliefs.holdings._resume import PartialDownload
from beliefs.holdings.records import UrlLocator
from beliefs.sealed import sealed

__all__ = [
    "ALLOWED_HEADERS",
    "FAILURE_CATEGORIES",
    "REFUSAL_CATEGORIES",
    "TRANSPORT_CATEGORIES",
    "Approved",
    "Failed",
    "NotAttempted",
    "PartialDownload",
    "PinnedHTTPSConnection",
    "PinningUnavailable",
    "Refused",
    "ResumeResult",
    "RetrievalBounds",
    "Retrieved",
    "UrlSeam",
    "pinned_connection",
    "preflight",
    "refuse_scratch_root",
    "retrieve",
    "retrieve_resumable",
    "system_resolver",
    "url_seam",
]

CHUNK = 1024 * 1024
REDIRECTS = (301, 302, 303, 307, 308)
REFUSAL_CATEGORIES = ("scheme", "no-host", "unresolvable", "non-public-address", "unpinnable", "malformed")
"""The closed set a refused hop is named by: never a host, never bytes. `malformed`
is a server-supplied hop this transport will not split, resolve or send."""
TRANSPORT_CATEGORIES = ("timeout", "tls", "connection", "protocol")
"""The closed set a failure after the request began is named by; never the exception's text,
which for a certificate error carries the redirected host."""

FAILURE_CATEGORIES = TRANSPORT_CATEGORIES + (
    "status",
    "content-encoding",
    "length-mismatch",
    "length-malformed",
    "redirect-without-location",
    "redirect-limit",
    "byte-bound",
    "redirect-refused",
)
"""The closed set a `Failed` is named by: a transport category, or the condition that ended the retrieval."""
ALLOWED_HEADERS = ("content-type", "content-length", "last-modified", "etag")
"""The only response headers a `Retrieved` carries; any other (cookies, tokens) is dropped."""
RETRY_AFTER_STATUSES = (429, 503)

Resolver = Callable[[str, int], list[str]]
ConnectionFactory = Callable[["Approved", float], HTTPSConnection]


@sealed
@final
@dataclass(frozen=True)
class RetrievalBounds:
    timeout_seconds: float
    max_bytes: int
    max_redirects: int

    def __post_init__(self) -> None:
        if (
            not isinstance(self.timeout_seconds, (int, float))
            or isinstance(self.timeout_seconds, bool)
            or not math.isfinite(self.timeout_seconds)
            or self.timeout_seconds <= 0
        ):
            raise MalformedRecord("timeout_seconds must be a finite positive number")
        for name in ("max_bytes", "max_redirects"):
            value = getattr(self, name)
            if type(value) is not int or value < 0:
                raise MalformedRecord(f"{name} must be a non-negative integer")

    def instrument_inputs(self) -> tuple[tuple[str, str], ...]:
        return (
            ("timeout_seconds", repr(float(self.timeout_seconds))),
            ("max_bytes", str(self.max_bytes)),
            ("max_redirects", str(self.max_redirects)),
        )


@dataclass(frozen=True)
class Approved:
    """A hop that cleared preflight: the address validated, the request as it will be sent."""

    host: str
    port: int
    target: str
    authority: str
    address: str


@dataclass(frozen=True)
class Refused:
    category: str


@sealed
@final
@dataclass(frozen=True)
class Retrieved:
    digest: str
    size: int
    path: Path
    status: int
    headers: tuple[tuple[str, str], ...]


@sealed
@final
@dataclass(frozen=True)
class NotAttempted:
    reason: str

    def __post_init__(self) -> None:
        if self.reason not in REFUSAL_CATEGORIES:
            raise MalformedRecord("NotAttempted reason must be a refusal category")


@sealed
@final
@dataclass(frozen=True)
class Failed:
    reason: str
    category: str
    status: int | None = None
    hop: int | None = None
    refusal: str | None = None
    retry_after: int | None = None

    def __post_init__(self) -> None:
        if self.category not in FAILURE_CATEGORIES:
            raise MalformedRecord("Failed category must be a failure category")
        refused = self.category == "redirect-refused"
        if refused != (self.refusal is not None):
            raise MalformedRecord("Failed refusal is present exactly when the category is redirect-refused")
        if refused and self.refusal not in REFUSAL_CATEGORIES:
            raise MalformedRecord("Failed refusal must be a refusal category")
        if refused and self.hop is None:
            raise MalformedRecord("a redirect-refused Failed names its hop")
        if self.retry_after is not None and self.category != "status":
            raise MalformedRecord("Failed retry_after is set only for a status failure")


@sealed
@final
@dataclass(frozen=True)
class ResumeResult:
    outcome: Retrieved | Failed | NotAttempted
    partial: PartialDownload | None
    ranged: bool


@dataclass(frozen=True)
class UrlSeam:
    resolve: Resolver
    connect: ConnectionFactory


class PinningUnavailable(RuntimeError):
    """The validated address cannot be used with name validation intact; no request is issued."""


def _transport_category(caught: OSError | HTTPException) -> str:
    """The fixed name a failure after the request began is reported by. Order
    matters: `socket.timeout` is a `TimeoutError` is an `OSError`; `ssl.SSLError`
    is an `OSError`; `RemoteDisconnected` is both an `OSError` and an `HTTPException`."""
    if isinstance(caught, TimeoutError):
        return "timeout"
    if isinstance(caught, ssl.SSLError):
        return "tls"
    if isinstance(caught, OSError):
        return "connection"
    return "protocol"


def system_resolver(host: str, port: int) -> list[str]:
    infos = socket.getaddrinfo(host, port, proto=socket.IPPROTO_TCP)
    return [str(info[4][0]) for info in infos]


class PinnedHTTPSConnection(HTTPSConnection):
    """Dials the validated address; keeps `host` as the name so SNI and the certificate validate against it."""

    def __init__(self, host: str, address: str, port: int, timeout: float, context: ssl.SSLContext) -> None:
        super().__init__(host, port=port, timeout=timeout, context=context)
        self._address = address
        self._pinned_context = context

    def connect(self) -> None:
        sock = socket.create_connection((self._address, self.port), self.timeout)
        self.sock = self._pinned_context.wrap_socket(sock, server_hostname=self.host)


def pinned_connection(approved: Approved, timeout: float) -> HTTPSConnection:
    context = ssl.create_default_context()
    if not context.check_hostname or context.verify_mode != ssl.CERT_REQUIRED:
        raise PinningUnavailable("cannot pin the validated address with hostname validation intact")
    return PinnedHTTPSConnection(approved.host, approved.address, approved.port, timeout, context)


def url_seam() -> UrlSeam:
    """The production seam: the system resolver and the pinned TLS connection."""
    return UrlSeam(resolve=system_resolver, connect=pinned_connection)


def _join_hop(current: str, location: str) -> str | None:
    """The next hop, or `None` for server-supplied bytes this transport will not
    split, resolve or send: non-ASCII, whitespace or a control byte, an
    authority `urlsplit` refuses, a port out of range. Nothing of the bytes is
    reported — `urlsplit`'s own errors name the host."""
    if any(not (0x21 <= ord(character) <= 0x7E) for character in location):
        return None
    try:
        joined = urljoin(current, location)
        urlsplit(joined).port  # noqa: B018 -- raises ValueError for an out-of-range port; the value itself is unused
    except ValueError:
        return None
    return joined


def preflight(url: str, resolver: Resolver) -> Approved | Refused:
    """Decide whether a hop may be requested at all; every refusal is a fixed category."""
    try:
        parts = urlsplit(url)
        parts.port  # noqa: B018 -- raises ValueError for an out-of-range port; the value itself is unused
    except ValueError:
        return Refused("malformed")
    if parts.scheme != "https":
        return Refused("scheme")
    if not parts.hostname:
        return Refused("no-host")
    try:
        port = 443 if parts.port is None else parts.port  # an explicit port is sent as given, `0` included
        addresses = resolver(parts.hostname, port)
    except (OSError, ValueError):
        return Refused("unresolvable")
    if not addresses:
        return Refused("unresolvable")
    if any(not ipaddress.ip_address(address).is_global for address in addresses):
        return Refused("non-public-address")
    target = (parts.path or "/") + ("?" + parts.query if "?" in url.split("#", 1)[0] else "")
    literal = f"[{parts.hostname}]" if parts.netloc.rpartition("@")[2].startswith("[") else parts.hostname
    authority = literal if port == 443 else f"{literal}:{port}"  # `hostname` strips the brackets; the wire keeps them
    return Approved(host=parts.hostname, port=port, target=target, authority=authority, address=addresses[0])


def refuse_scratch_root(scratch: Path, roots: tuple[Path, ...]) -> None:
    resolved = Path(scratch).resolve()
    for root in roots:
        bound = Path(root).resolve()
        if resolved == bound or bound in resolved.parents:
            raise MalformedRecord(f"scratch root {str(scratch)!r} lies under a corpus or store root {str(root)!r}")


def _utc_now() -> datetime:
    return datetime.now(UTC)


def _retry_after(value: str | None, clock: Callable[[], datetime]) -> int | None:
    """Whole seconds from a `Retry-After` value (RFC 9110 section 10.2.3): delay-seconds as given, an
    HTTP-date as the rounded-up wait from `clock`, floored at 0; anything malformed is `None`."""
    if value is None:
        return None
    text = value.strip()
    if text.isascii() and text.isdigit():
        try:
            return int(text)
        except ValueError:  # more digits than the interpreter converts: malformed
            return None
    try:
        moment = parsedate_to_datetime(text)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=UTC)
    return max(0, math.ceil((moment - clock()).total_seconds()))


def _allowed_headers(response: Any) -> tuple[tuple[str, str], ...]:
    pairs = ((name, response.getheader(name)) for name in sorted(ALLOWED_HEADERS))
    return tuple((name, value) for name, value in pairs if value is not None)


def retrieve(
    locator: UrlLocator,
    bounds: RetrievalBounds,
    seam: UrlSeam,
    scratch: Path,
    *,
    clock: Callable[[], datetime] = _utc_now,
) -> Retrieved | NotAttempted | Failed:
    """One GET of the declared URL, every hop revalidated, the body streamed to scratch and hashed as it arrives."""
    return _attempt(locator, bounds, seam, scratch, clock, resumable=False, partial=None).outcome


def retrieve_resumable(
    locator: UrlLocator,
    bounds: RetrievalBounds,
    seam: UrlSeam,
    scratch: Path,
    *,
    partial: PartialDownload | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> ResumeResult:
    """One acquisition attempt in caller-owned private scratch.

    Keep the input immutable during the call. The caller owns it afterwards,
    even if the only candidate for a future attempt is a different file.
    """
    if partial is not None and type(partial) is not PartialDownload:
        raise MalformedRecord("expected a PartialDownload")
    return _attempt(locator, bounds, seam, scratch, clock, resumable=True, partial=partial)


def _refused(hop: int, category: str, partial: PartialDownload | None, ranged: bool) -> ResumeResult:
    refusal = (
        NotAttempted(category)
        if hop == 0
        else Failed(f"redirect hop {hop} refused: {category}", "redirect-refused", hop=hop, refusal=category)
    )
    return ResumeResult(refusal, partial if category == "unresolvable" else None, ranged)


def _request_failure(caught: OSError | HTTPException, partial: PartialDownload | None, ranged: bool) -> ResumeResult:
    category = _transport_category(caught)
    failed = Failed(f"transport failure: {category}", category)
    return ResumeResult(failed, partial if category in ("connection", "timeout") else None, ranged)


def _status_failure(
    response: Any, clock: Callable[[], datetime], partial: PartialDownload | None, ranged: bool
) -> ResumeResult:
    status = response.status
    delay = _retry_after(response.getheader("Retry-After"), clock) if status in RETRY_AFTER_STATUSES else None
    failed = Failed(f"status {status}", "status", status=status, retry_after=delay)
    keep = status in (408, 429) or 500 <= status < 600
    return ResumeResult(failed, partial if keep else None, ranged)


def _attempt(
    locator: UrlLocator,
    bounds: RetrievalBounds,
    seam: UrlSeam,
    scratch: Path,
    clock: Callable[[], datetime],
    *,
    resumable: bool,
    partial: PartialDownload | None,
) -> ResumeResult:
    if type(locator) is not UrlLocator:
        raise MalformedRecord("retrieve takes a UrlLocator")
    current = locator.url
    ranged = False
    for hop in range(bounds.max_redirects + 1):
        decision = preflight(current, seam.resolve)
        if isinstance(decision, Refused):
            return _refused(hop, decision.category, partial, ranged)

        with ExitStack() as files:
            resource = _resume.resource(locator.url, current) if resumable else None
            headers = {"Host": decision.authority, "Accept-Encoding": "identity"}
            work = None
            if partial is not None and partial.resource == resource:
                work = _prepare(files, scratch, partial, bounds)
                if work is None:
                    partial = None
                else:
                    headers.update({"Range": f"bytes={partial.size}-", "If-Range": partial.validator})
            try:
                connection = seam.connect(decision, bounds.timeout_seconds)
            except PinningUnavailable:
                return _refused(hop, "unpinnable", partial, ranged)
            except (OSError, HTTPException) as caught:
                if not resumable:
                    raise
                return _request_failure(caught, partial, ranged)

            with closing(connection):
                try:
                    connection.request("GET", decision.target, headers=headers)
                    ranged = work is not None
                    response = connection.getresponse()
                except (OSError, HTTPException) as caught:
                    return _request_failure(caught, partial, ranged)

                if response.status in REDIRECTS:
                    location = response.getheader("Location")
                    if not location:
                        failure = Failed(
                            "redirect without a location", "redirect-without-location", status=response.status
                        )
                        return ResumeResult(failure, None, ranged)
                    joined = _join_hop(current, location)
                    if joined is None:
                        return _refused(hop + 1, "malformed", partial, ranged)
                    current = joined
                    continue
                if response.status != 200 and not (ranged and response.status == 206):
                    return _status_failure(response, clock, partial, ranged)
                if not resumable:
                    encoding = response.getheader("Content-Encoding")
                    if encoding is not None and encoding.strip().lower() != "identity":
                        failed = Failed("content-encoding is not identity", "content-encoding", status=response.status)
                        return ResumeResult(failed, None, False)
                return _receive(files, scratch, response, bounds, resource=resource, partial=partial, work=work)
    return ResumeResult(Failed(f"redirect limit {bounds.max_redirects} exceeded", "redirect-limit"), None, ranged)


def _new_name() -> str:
    return f"retrieve-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S%f')}-{secrets.randbits(64)}"


@dataclass
class _Work:
    path: Path
    handle: BinaryIO
    hasher: Any = field(default_factory=hashlib.sha256)
    size: int = 0
    keep: bool = False

    def append(self, chunk: bytes) -> None:
        if self.handle.write(chunk) != len(chunk):
            raise OSError("short scratch write")
        self.hasher.update(chunk)
        self.size += len(chunk)

    @property
    def digest(self) -> str:
        return "sha256:" + self.hasher.hexdigest()


@contextmanager
def _working_file(scratch: Path) -> Iterator[_Work]:
    """Release a file only on a clean exit, including connection and file close."""
    scratch.mkdir(parents=True, exist_ok=True)
    path = scratch / _new_name()
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "wb") as handle:
            work = _Work(path, handle)
            yield work
    except BaseException:
        path.unlink(missing_ok=True)
        raise
    if not work.keep:
        path.unlink(missing_ok=True)


def _require_regular(info: os.stat_result) -> None:
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise MalformedRecord("partial must be a regular single-link file")


def _prepare(files: ExitStack, scratch: Path, partial: PartialDownload, bounds: RetrievalBounds) -> _Work | None:
    """Verify and copy the input before the paced connection. Only a stale prefix can fall back."""
    if partial.size >= bounds.max_bytes or (partial.total is not None and partial.total > bounds.max_bytes):
        return None
    source = scratch / partial.name
    try:
        _require_regular(source.lstat())
        fd = os.open(source, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    except FileNotFoundError:
        return None
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(fd)
        _require_regular(info)
        if info.st_size != partial.size:
            return None
        work = files.enter_context(_working_file(scratch))
        while chunk := handle.read(CHUNK):
            work.append(chunk)
    if work.size != partial.size or work.digest != partial.digest:
        files.close()
        return None
    return work


def _progress(
    work: _Work,
    resource: str | None,
    proof: _resume.Proof | None,
    original: PartialDownload | None,
) -> PartialDownload | None:
    """A failed final read cannot promote an unconfirmed complete file."""
    if resource is None or proof is None or proof.validator is None:
        return None
    if work.size == (original.size if original else 0) or work.size == proof.total:
        return original
    saved = PartialDownload(work.path.name, resource, work.size, work.digest, proof.total, *proof.validator)
    work.keep = True
    return saved


def _receive(
    files: ExitStack,
    scratch: Path,
    response: Any,
    bounds: RetrievalBounds,
    *,
    resource: str | None = None,
    partial: PartialDownload | None = None,
    work: _Work | None = None,
) -> ResumeResult:
    """One bounded stream. Only opt-in calls (with a resource binding) require proof."""
    ranged = work is not None
    status = response.status
    proof = None
    if resource is not None:
        # A malformed line can hide subsequent fields from getheaders().
        if response.headers.defects:
            return ResumeResult(Failed("malformed response headers", "protocol", status), None, ranged)
        if status == 200:
            files.close()  # A full response replaces even a verified prefix.
            work = partial = None
        proof = _resume.proof(response.getheaders(), response.chunked, partial)
        if isinstance(proof, str):
            return ResumeResult(Failed(proof, proof, status), None, ranged)
        if proof.total is not None and proof.total > bounds.max_bytes:
            return ResumeResult(Failed("declared size exceeds byte bound", "byte-bound", status), None, ranged)

    if work is None:
        work = files.enter_context(_working_file(scratch))
    while True:
        try:
            chunk = response.read(min(CHUNK, bounds.max_bytes - work.size + 1))
        except (OSError, HTTPException) as caught:
            category = _transport_category(caught)
            failure = Failed(f"transport failure: {category}", category, status)
            recoverable = category in ("timeout", "connection") or isinstance(caught, IncompleteRead)
            saved = _progress(work, resource, proof, partial) if recoverable else None
            return ResumeResult(failure, saved, ranged)
        if not chunk:
            break
        size = work.size + len(chunk)
        if size > bounds.max_bytes:
            failure = Failed(f"exceeded the {bounds.max_bytes}-byte streaming ceiling", "byte-bound", status)
            return ResumeResult(failure, None, ranged)
        if proof and proof.total is not None and size > proof.total:
            return ResumeResult(Failed("body longer than declared", "length-mismatch", status), None, ranged)
        work.append(chunk)

    expected = proof.total if proof else None
    if proof is None:
        declared = response.getheader("Content-Length")
        if declared is not None:
            try:
                expected = int(declared)
            except ValueError:
                return ResumeResult(Failed("malformed content-length", "length-malformed", status), None, ranged)
    if expected is not None and work.size != expected:
        how = "shorter" if work.size < expected else "longer"
        promise = f"{expected - partial.size}-byte range" if partial is not None else f"content-length {expected}"
        failure = Failed(f"body {how} than {promise}", "length-mismatch", status)
        return ResumeResult(failure, _progress(work, resource, proof, partial), ranged)
    result = Retrieved(work.digest, work.size, work.path, status, _allowed_headers(response))
    work.keep = True
    return ResumeResult(result, None, ranged)
