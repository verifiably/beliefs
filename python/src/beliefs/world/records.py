"""The shared ceiling and fd-anchored, classified, bounded record capture."""

from __future__ import annotations

import errno
import os
import stat
from contextlib import ExitStack, suppress
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Literal

from beliefs.tree import TREE_RECORD_PREFIX, tree_record_hex

if TYPE_CHECKING:
    from beliefs.world.verify import RootKind

RECORD_CEILING = 8 * 1024 * 1024
"""Maximum bytes in a qualifying published record."""

RECORD_NAMESPACES = ("run", "act-report", "holdings-observation")


def _leaf_seam(path: str) -> None:
    """Interpose after enumeration and before the no-follow leaf open."""


def _close(fd: int) -> None:
    """Close once; cleanup failures are outside the capture surface."""
    with suppress(OSError):
        os.close(fd)


@dataclass(frozen=True)
class CapturedSurface:
    """One descent's records and its three named failures.
    `records` is exactly what `capture_records` returns over the same
    namespaces; the path lists are what it used to swallow."""

    records: tuple[tuple[str, bytes], ...]
    withheld: tuple[str, ...]
    """Regular files withheld for size."""
    unreadable: tuple[str, ...]
    """Leaves the descent could not characterise: directory-entry
    classification, `O_PATH` open, readable open, `fstat` re-check or read
    failed."""
    uninspectable: tuple[str, ...]
    """Directories that exist but could not be opened or enumerated — every
    failure but `ENOENT`, which is an absent namespace and is silent."""


@dataclass
class _Descent:
    records: list[tuple[str, bytes]] = field(default_factory=list)
    withheld: list[str] = field(default_factory=list)
    unreadable: list[str] = field(default_factory=list)
    uninspectable: list[str] = field(default_factory=list)


_LeafFailure = Literal["withheld", "unreadable", "silent"]


def capture_records(
    root: Path,
    kind: RootKind,
) -> tuple[tuple[str, bytes], ...]:
    """Capture corpus records or tree bytes named by a store's record files."""
    if kind == "corpus":
        return capture_surface(root, RECORD_NAMESPACES).records
    if kind == "store":
        return _capture_store_trees(root)
    return ()


def _open_directory(stack: ExitStack, name: Path | str, parent_fd: int | None = None) -> int:
    fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    stack.callback(_close, fd)
    return fd


def _capture_store_trees(root: Path) -> tuple[tuple[str, bytes], ...]:
    records: list[tuple[str, bytes]] = []
    with ExitStack() as stack:
        try:
            root_fd = _open_directory(stack, root)
            objects = _open_directory(stack, "objects", root_fd)
            tree_records = _open_directory(stack, "trees", objects)
            record_index = _open_directory(stack, "sha256", tree_records)
            object_index = _open_directory(stack, "sha256", objects)
            with os.scandir(record_index) as scan:
                buckets = [child.name for child in scan if child.is_dir(follow_symlinks=False)]
        except OSError:
            return ()
        for bucket in buckets:
            with ExitStack() as bucket_stack:
                try:
                    record_bucket = _open_directory(bucket_stack, bucket, record_index)
                    object_bucket = _open_directory(bucket_stack, bucket, object_index)
                    with os.scandir(record_bucket) as scan:
                        names = [child.name for child in scan if child.is_file(follow_symlinks=False)]
                except OSError:
                    continue
                for name in names:
                    path = f"{TREE_RECORD_PREFIX}/{bucket}/{name}"
                    if tree_record_hex(path) is None:
                        continue
                    payload = _read_leaf(object_bucket, name, ceiling=None)
                    if isinstance(payload, bytes):
                        records.append((path, payload))
    return tuple(sorted(records))


def capture_surface(root: Path, namespaces: tuple[str, ...]) -> CapturedSurface:
    into = _Descent()
    try:
        root_fd = os.open(root, os.O_DIRECTORY | os.O_NOFOLLOW)
    except OSError:
        into.uninspectable.append(".")
        return _finish(into)
    try:
        for namespace in namespaces:
            _capture_directory(root_fd, namespace, namespace, into)
    finally:
        _close(root_fd)
    return _finish(into)


def _finish(into: _Descent) -> CapturedSurface:
    return CapturedSurface(
        tuple(sorted(into.records)),
        tuple(sorted(into.withheld)),
        tuple(sorted(into.unreadable)),
        tuple(sorted(into.uninspectable)),
    )


def _capture_directory(
    parent_fd: int,
    name: str,
    prefix: str,
    into: _Descent,
) -> None:
    try:
        dir_fd = os.open(name, os.O_DIRECTORY | os.O_NOFOLLOW, dir_fd=parent_fd)
    except OSError as failure:
        if failure.errno != errno.ENOENT:
            into.uninspectable.append(prefix)
        return
    try:
        try:
            with os.scandir(dir_fd) as scan:
                children = sorted(scan, key=lambda child: child.name)
        except OSError as failure:
            if failure.errno != errno.ENOENT:
                into.uninspectable.append(prefix)
            return
        for child in children:
            if child.name.startswith("."):
                continue
            path = f"{prefix}/{child.name}"
            try:
                is_directory = child.is_dir(follow_symlinks=False)
            except OSError:
                into.unreadable.append(path)
                continue
            if is_directory:
                _capture_directory(dir_fd, child.name, path, into)
                continue
            _leaf_seam(path)
            payload = _read_leaf(dir_fd, child.name)
            if isinstance(payload, bytes):
                into.records.append((path, payload))
            elif payload == "withheld":
                into.withheld.append(path)
            elif payload == "unreadable":
                into.unreadable.append(path)
    finally:
        _close(dir_fd)


def _read_leaf(dir_fd: int, name: str, *, ceiling: int | None = RECORD_CEILING) -> bytes | _LeafFailure:
    """Classify before a readable open; name every failure or oversize.

    A leaf that classifies as something other than a regular file is
    `silent` — not a record, never was. One the descent cannot classify or
    cannot read is `unreadable`; one over the ceiling is `withheld`."""
    try:
        path_fd = os.open(name, os.O_PATH | os.O_NOFOLLOW, dir_fd=dir_fd)
    except OSError:
        return "unreadable"
    try:
        try:
            if not stat.S_ISREG(os.fstat(path_fd).st_mode):
                return "silent"
        except OSError:
            return "unreadable"
        try:
            read_fd = os.open(f"/proc/self/fd/{path_fd}", os.O_RDONLY)
        except OSError:
            return "unreadable"
        try:
            chunks: list[bytes] = []
            remaining = None if ceiling is None else ceiling + 1
            while remaining is None or remaining > 0:
                chunk = os.read(read_fd, 1 << 20 if remaining is None else min(remaining, 1 << 20))
                if not chunk:
                    break
                chunks.append(chunk)
                if remaining is not None:
                    remaining -= len(chunk)
            return "withheld" if remaining == 0 else b"".join(chunks)
        except OSError:
            return "unreadable"
        finally:
            _close(read_fd)
    finally:
        _close(path_fd)
