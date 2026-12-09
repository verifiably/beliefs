"""Minimal Snakemake execution adapter and held-content capture."""

from __future__ import annotations

import csv
import errno
import importlib.metadata
import importlib.util
import io
import json
import os
import posixpath
import re
import shutil
import stat
import struct
import subprocess
import sys
import sysconfig
import tempfile
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from email.parser import BytesParser
from hashlib import sha256
from pathlib import Path, PurePosixPath
from types import MappingProxyType
from typing import cast, final

from beliefs._job_reports import event_lines, seed_reports
from beliefs.errors import ClosureUnsupported, MalformedClosure, PlanUnavailable, SeedClaimMalformed, UnsafeInvocation
from beliefs.recipe import WORKFLOW_DEFINITION_DOMAIN as _WORKFLOW_DEFINITION_DOMAIN
from beliefs.recipe import (
    EnvironmentManifest,
    EnvironmentReference,
    PlannedJob,
    TraceJob,
    WorkflowDefinitionSnapshot,
    job_key,
)
from beliefs.sealed import sealed
from beliefs.seeds import record_digest_of
from beliefs.spec import RealizedSeeds

_CONFIG_KEY = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
WORKFLOW_DEFINITION_DOMAIN = _WORKFLOW_DEFINITION_DOMAIN
_PEP_503_RUN = re.compile(r"[-_.]+")
_LOADER_RESOLVED_RE = re.compile(r"^(?P<path>/.+) \(0x[0-9a-fA-F]+\)$")
SANDBOX_ENV = "/science/env"
SANDBOX_PYTHON = "/science/env/python"
SANDBOX_SITE = "/science/env/site"
SANDBOX_PATH = "/science/env/path"
SANDBOX_LIB = "/science/env/lib"
SANDBOX_VENV = "/science/env/venv"
SNAKEMAKE_VERSION = "9.27.2"
REPLAY_SNAKEMAKE_VERSION = "8.11.4"
_SYSTEM_NATIVE_ROOTS = ("/lib", "/lib64", "/usr/lib", "/usr/lib64")
_ELF_MAGIC = b"\x7fELF"
_PT_INTERP = 3
_PT_LOAD = 1
_PT_DYNAMIC = 2
_DT_NULL = 0
_DT_STRTAB = 5
_DT_RPATH = 15
_DT_RUNPATH = 29

LOG_HANDLER_SCRIPT = """\
import json
import os

_EVENTS = os.environ["SCIENCE_TRACE_FILE"]


def log_handler(msg):
    if msg.get("level") == "job_info":
        with open(_EVENTS, "a", encoding="utf-8") as events:
            events.write(json.dumps(msg, default=str) + "\\n")
"""

# Register explicitly so the selected venv needs only Snakemake and the workflow's wheels.
# Wrap local.run_wrapper so SystemExit from a `run:` block becomes an ordinary RuleException:
# in Snakemake 9.27.2 local.run_wrapper re-raises SystemExit, which Executor._callback does
# not catch, leaving the scheduler deadlocked forever on self._open_jobs.acquire().
# https://github.com/snakemake/snakemake/blob/v9.27.2/src/snakemake/cli.py
_LOGGER_ENTRYPOINT = """\
import inspect
import json
import os
import sys

import snakemake.executors.local as _snakemake_local
from snakemake.cli import main
from snakemake.exceptions import RuleException, format_error, get_exception_origin, log_verbose_traceback
from snakemake_interface_logger_plugins.base import LogHandlerBase
from snakemake_interface_logger_plugins.common import LogEvent
from snakemake_interface_logger_plugins.registry import LoggerPluginRegistry


class LogHandler(LogHandlerBase):
    writes_to_stream = False
    writes_to_file = False
    has_filter = True
    has_formatter = True
    needs_rulegraph = False

    def emit(self, record):
        if getattr(record, "event", None) != LogEvent.JOB_INFO:
            return
        event = {
            "level": "job_info",
            "name": record.rule_name,
            "jobid": record.jobid,
            "input": record.input,
            "output": record.output,
            "wildcards": record.wildcards,
            "is_checkpoint": record.is_checkpoint,
        }
        with open(os.environ["SCIENCE_TRACE_FILE"], "a", encoding="utf-8") as events:
            events.write(json.dumps(event) + "\\n")


_orig_run_wrapper = _snakemake_local.run_wrapper
_run_wrapper_sig = inspect.signature(_orig_run_wrapper)


def _run_wrapper_with_system_exit(*args, **kwargs):
    try:
        return _orig_run_wrapper(*args, **kwargs)
    except SystemExit as ex:
        linemaps = _run_wrapper_sig.bind(*args, **kwargs).arguments.get("linemaps")
        origin = get_exception_origin(ex, linemaps) if linemaps is not None else None
        if origin is not None:
            log_verbose_traceback(ex)
            lineno, file = origin
            raise RuleException(
                format_error(ex, lineno, linemaps=linemaps, snakefile=file, show_traceback=True)
            ) from ex
        raise RuleException(f"SystemExit: {ex}") from ex


_snakemake_local.run_wrapper = _run_wrapper_with_system_exit
LoggerPluginRegistry().register_plugin("snakemake_logger_plugin_beliefs_trace", sys.modules[__name__])
raise SystemExit(main())
"""


@sealed
@final
@dataclass(frozen=True)
class WorkflowDefinition:
    snakefile: bytes
    family_streams: Mapping[str, tuple[str, ...]]
    checkpoint_expanded_families: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if type(self.snakefile) is not bytes:
            raise MalformedClosure("workflow definition snakefile must be bytes")
        if not isinstance(self.family_streams, Mapping) or not all(
            type(family) is str and type(streams) is tuple and all(type(stream) is str for stream in streams)
            for family, streams in self.family_streams.items()
        ):
            raise MalformedClosure("workflow family streams must map strings to tuples of strings")
        if type(self.checkpoint_expanded_families) is not tuple or any(
            type(family) is not str for family in self.checkpoint_expanded_families
        ):
            raise MalformedClosure("checkpoint-expanded families are a tuple of strings")
        object.__setattr__(self, "family_streams", MappingProxyType(dict(self.family_streams)))

    def identity(self) -> str:
        return self.snapshot().identity()

    def snapshot(self) -> WorkflowDefinitionSnapshot:
        return WorkflowDefinitionSnapshot(
            snakefile_digest="sha256:" + sha256(self.snakefile).hexdigest(),
            family_streams=self.family_streams,
            checkpoint_expanded_families=self.checkpoint_expanded_families,
        )


def _file_digest(path: Path) -> str:
    return "sha256:" + sha256(path.read_bytes()).hexdigest()


def _fold(rows: list[tuple[str, str]]) -> str:
    folded = "".join(f"{name}\n{digest}\n" for name, digest in sorted(rows)).encode()
    return "sha256:" + sha256(folded).hexdigest()


def create_scratch_root(base: Path) -> Path:
    base.mkdir(parents=True, exist_ok=True)
    return Path(tempfile.mkdtemp(dir=base))


def capture_bundle(code_roots: tuple[Path, ...], bundle_dir: Path) -> str:
    rows: list[tuple[str, str]] = []
    names: set[str] = set()
    bundle_dir.mkdir(parents=True)
    for root in code_roots:
        for source in sorted(root.rglob("*")):
            relative = source.relative_to(root)
            if ".git" in relative.parts or not source.is_file():
                continue
            name = (Path(root.name) / relative).as_posix()
            if name in names:
                raise MalformedClosure(f"code roots map more than one file to bundle path {name!r}")
            names.add(name)
            target = bundle_dir / name
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)
            rows.append((name, _file_digest(target)))
    return _fold(rows)


def _distribution_cache(parts: tuple[str, ...]) -> bool:
    return "__pycache__" in parts or bool(parts and parts[-1].endswith(".pyc"))


def _stdlib_excluded(parts: tuple[str, ...]) -> bool:
    return "site-packages" in parts or _distribution_cache(parts)


def tree_digest(root: Path, *, label: str) -> str:
    """Fold a file tree under location-independent logical names."""
    rows = []
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root)
        if _stdlib_excluded(relative.parts) or not path.is_file():
            continue
        rows.append((f"{label}/{relative.as_posix()}", _file_digest(path)))
    return _fold(rows)


def distribution_digest(dist: importlib.metadata.Distribution) -> str:
    """Fold all non-derived files enumerated by a distribution RECORD."""
    name = dist.metadata["Name"]
    record = dist.read_text("RECORD")
    if not record:
        raise MalformedClosure(f"distribution {name!r} has no readable RECORD — its inventory cannot be enumerated")
    rows = []
    for row in csv.reader(record.splitlines()):
        if not row or not row[0]:
            raise MalformedClosure(f"distribution {name!r} has a malformed RECORD entry")
        entry = importlib.metadata.PackagePath(row[0])
        if _distribution_cache(entry.parts):
            continue
        located = Path(str(dist.locate_file(entry)))
        if not located.is_file():
            raise MalformedClosure(f"distribution {name!r}: RECORD lists {entry} and no such file exists")
        rows.append((entry.as_posix(), _file_digest(located)))
    return _fold(rows)


def _stdlib_digest() -> str:
    labelled = {
        ("stdlib", Path(sysconfig.get_path("stdlib")).resolve()),
        ("platstdlib", Path(sysconfig.get_path("platstdlib")).resolve()),
    }
    return _fold([(label, tree_digest(root, label=label)) for label, root in sorted(labelled)])


def _canonical_distribution_name(name: str) -> str:
    return _PEP_503_RUN.sub("-", name).lower()


@sealed
@final
@dataclass(frozen=True)
class CapturedEnvironment:
    """The closure as captured: the manifest, the ephemeral host plan for
    materializing it, the rendered rows, the loader path, the interpreter's
    sandbox path, the loader map — (ELF, SONAME, resolved sandbox path) for
    every dependency a loadable ELF under the environment root has — and
    `loader_elves`, every architecture-matched loadable ELF under the
    environment root, whether or not it has a dependency of its own. The
    probe's in-layout listing must reproduce both exactly: a zero-dependency
    ELF is a key with an empty map, not an omission."""

    manifest: EnvironmentManifest
    plan: Mapping[str, Path]
    rendered: tuple[tuple[str, str, str], ...]
    loader: str
    interpreter: str
    loader_map: tuple[tuple[str, str, str], ...]
    loader_elves: tuple[str, ...]
    snakemake_version: str = SNAKEMAKE_VERSION

    def __post_init__(self) -> None:
        if type(self.manifest) is not EnvironmentManifest:
            raise MalformedClosure("a captured environment carries an EnvironmentManifest")
        paths = {path for path, _, _ in self.manifest.artifacts}
        if set(self.plan) != paths:
            raise MalformedClosure("the capture plan covers exactly the manifest's rows")
        if not self.loader.startswith("/") or self.loader not in paths:
            raise MalformedClosure("the loader is an absolute path and a manifest row")
        for path in paths:
            if not (path.startswith(f"{SANDBOX_ENV}/") or path == self.loader):
                raise MalformedClosure(f"manifest row {path!r} lies outside {SANDBOX_ENV} and is not the loader")
        if self.interpreter not in paths:
            raise MalformedClosure("the interpreter is a manifest row")
        if {rendered for rendered, _, _ in self.rendered} & paths:
            raise MalformedClosure("a rendered row may not shadow a manifest row")
        for elf, _, resolved in self.loader_map:
            if elf not in paths or resolved not in paths:
                raise MalformedClosure("the loader map names manifest rows only")
        if not all(elf in paths for elf in self.loader_elves):
            raise MalformedClosure("the loader elves are manifest rows")
        if not {elf for elf, _, _ in self.loader_map} <= set(self.loader_elves):
            raise MalformedClosure("every loader map ELF is a loader elf")
        object.__setattr__(self, "plan", MappingProxyType(dict(self.plan)))


def _path_tree_excluded(parts: tuple[str, ...]) -> bool:
    return ".git" in parts or _distribution_cache(parts)


_LSTAT_ABSENT = frozenset({errno.ENOENT, errno.ENOTDIR, errno.EBADF, errno.ELOOP})
"""The errors `pathlib` reads as "no such entry" (its `_IGNORED_ERRNOS`)."""


def _lstat_mode(path: str) -> int | None:
    """The entry's own mode (a symlink is not followed), or None where
    `Path.is_file()` and `Path.is_symlink()` would both answer False for a
    missing entry. A permission or I/O error propagates, for `capture_closure`
    to refuse. A path with an embedded NUL raises `ValueError` here, where
    `pathlib` answered False: callers reading untrusted text reject it first."""
    try:
        return os.lstat(path).st_mode
    except OSError as error:
        if error.errno in _LSTAT_ABSENT:
            return None
        raise


def _normalize_path_str(raw: str) -> str:
    """`os.path.normpath`, with POSIX's one permitted leading `//` collapsed to
    `/` — what `os.path.commonpath` made of it when roots were matched by it."""
    normalized = os.path.normpath(raw)
    if normalized.startswith("//") and not normalized.startswith("///"):
        normalized = normalized[1:]
    return normalized


def _import_names(line: str) -> list[str]:
    body = line[len("import") :].split(";", 1)[0]
    return [part.strip().split(" as ")[0].strip().split(".")[0] for part in body.split(",") if part.strip()]


class _Closure:
    """The walker. `rows` and `plan` are keyed by sandbox path; `rendered`
    holds the rows the boundary renders from the layout.

    Every structure below lives for one walk: a new walk builds a new
    `_Closure` and observes the filesystem afresh. Nothing is carried between
    walks, so a file or link changed between two captures is seen changed."""

    def __init__(self) -> None:
        self.rows: dict[str, tuple[str, str]] = {}
        self.plan: dict[str, Path] = {}
        self.rendered: dict[str, tuple[str, str]] = {}
        self.loader_map: list[tuple[str, str, str]] = []
        self.loader_elves: list[str] = []
        self.native_arch: tuple[int, int, int] | None = None
        self._sonames: dict[str, Path] = {}
        # (real root, its prefix with a trailing separator, the root as a Path,
        # sandbox root), longest first so a nested root wins over its parent.
        self._roots: list[tuple[str, str, Path, str]] = []
        self._parent_locations: dict[str, str] = {}
        # Rows hashed by this walk, and the first 20 bytes of each that is a
        # loadable ELF: `elves()` classifies them without reading them again.
        self._hashed_files: set[str] = set()
        self._loadable_elf_headers: dict[str, bytes] = {}

    def _located_str(self, host: str) -> str:
        """Resolve each parent once per walk, keeping the link's own name."""
        parent, tail = os.path.split(host)
        real_parent = self._parent_locations.get(parent)
        if real_parent is None:
            real_parent = os.path.realpath(parent or ".")
            self._parent_locations[parent] = real_parent
        return os.path.join(real_parent, tail) if tail else real_parent

    def _located(self, host: Path) -> Path:
        return Path(self._located_str(os.fspath(host)))

    def register(self, host_root: Path, sandbox_root: str) -> None:
        real = os.path.realpath(host_root)
        prefix = "/" if real == "/" else f"{real}{os.sep}"
        self._roots.append((real, prefix, Path(real), sandbox_root))
        self._roots.sort(key=lambda row: len(row[0]), reverse=True)

    def _root_row(self, located: str) -> tuple[str, str, Path, str] | None:
        for row in self._roots:
            if located == row[0] or located.startswith(row[1]):
                return row
        return None

    def _sandbox_of_str(self, located: str, shown: object) -> str:
        row = self._root_row(located)
        if row is None:
            raise ClosureUnsupported(f"{shown} lies outside every closure root")
        real, prefix, _, sandbox_root = row
        relative = "." if located == real else located[len(prefix) :].replace(os.sep, "/")
        return f"{sandbox_root}/{relative}"

    def root_of(self, located: Path) -> tuple[Path, str] | None:
        row = self._root_row(_normalize_path_str(os.fspath(located)))
        return None if row is None else (row[2], row[3])

    def sandbox_of(self, located: Path) -> str:
        return self._sandbox_of_str(_normalize_path_str(os.fspath(located)), located)

    def _record_regular_file(self, sandbox: str, located: Path) -> None:
        """One file row from one read: its digest, and its header when it is a
        loadable ELF (the predicate `_is_loadable_elf` and the probe apply)."""
        data = located.read_bytes()
        self.rows[sandbox] = ("file", "sha256:" + sha256(data).hexdigest())
        self.plan[sandbox] = located
        self._hashed_files.add(sandbox)
        if len(data) >= 18 and data[:4] == _ELF_MAGIC and struct.unpack_from("<H", data, 16)[0] in (2, 3):
            self._loadable_elf_headers[sandbox] = data[:20]

    def add(self, host: Path) -> str:
        """One row. A symlink's target is captured with it: a relative target
        staying under the link's own root keeps its relative text, any other
        in-closure target is rewritten to its sandbox path, a target outside
        every root escapes, and a target that names nothing is dangling."""
        located = self._located(host)
        sandbox = self._sandbox_of_str(os.fspath(located), located)
        if sandbox in self.rows:
            return sandbox
        mode = _lstat_mode(os.fspath(located))
        if mode is not None and stat.S_ISLNK(mode):
            target = os.readlink(located)
            target_host = self._located(
                Path(os.path.normpath(target if os.path.isabs(target) else located.parent / target))
            )
            root = self.root_of(located)
            target_root = self.root_of(target_host)
            if target_root is None:
                raise ClosureUnsupported(f"symlink {located} -> {target!r} escapes the closure")
            same_root = not os.path.isabs(target) and root == target_root
            self.rows[sandbox] = ("symlink", target if same_root else self.sandbox_of(target_host))
            self.plan[sandbox] = located
            if target_host.is_symlink() or target_host.is_file():
                self.add(target_host)
            elif not target_host.is_dir():
                raise ClosureUnsupported(f"symlink {located} -> {target!r} names nothing")
            return sandbox
        if mode is not None and stat.S_ISREG(mode):
            self._record_regular_file(sandbox, located)
            return sandbox
        raise ClosureUnsupported(f"{located} is neither a regular file nor a symlink")

    def add_chain(self, host: Path) -> str:
        """Every link of a symlink chain as a symlink row and its terminal file
        as a file row; returns the terminal's sandbox path."""
        located = self._located(host)
        seen: set[Path] = set()
        while located.is_symlink():
            if located in seen:
                raise ClosureUnsupported(f"{host} is a symlink cycle")
            seen.add(located)
            self.add(located)
            target = os.readlink(located)
            located = self._located(
                Path(os.path.normpath(target if os.path.isabs(target) else located.parent / target))
            )
        return self.add(located)

    def check_links(self) -> None:
        """Every symlink row resolves, within the sandbox layout, to a row or
        to a directory some row lies under — never to nothing."""
        for sandbox, (kind, content) in sorted(self.rows.items()):
            if kind != "symlink":
                continue
            resolved = (
                content
                if content.startswith("/")
                else posixpath.normpath(posixpath.join(posixpath.dirname(sandbox), content))
            )
            if resolved in self.rows or any(row.startswith(resolved + "/") for row in self.rows):
                continue
            raise ClosureUnsupported(
                f"symlink {sandbox} -> {content!r} resolves to {resolved}, which is not a closure row"
            )

    def add_tree(self, root: Path, *, excluded: Callable[[tuple[str, ...]], bool]) -> None:
        """Every file and symlink under `root` that `excluded` admits, in the
        order `sorted(root.rglob("*"))` gives. A symlinked directory is a row
        and is not entered. A directory named by one of the two known
        predicates' directory exclusions is not entered either: those are
        monotone, so nothing beneath it could be admitted. Any other predicate
        is asked about every entry. An unreadable directory fails the walk."""
        if excluded is _stdlib_excluded:
            pruned: tuple[str, ...] = ("site-packages", "__pycache__")
        elif excluded is _path_tree_excluded:
            pruned = (".git", "__pycache__")
        else:
            pruned = ()
        self._add_tree_level(os.fspath(root), (), excluded, pruned)

    def _add_tree_level(
        self,
        directory: str,
        parts: tuple[str, ...],
        excluded: Callable[[tuple[str, ...]], bool],
        pruned: tuple[str, ...],
    ) -> None:
        with os.scandir(directory) as scan:
            entries = sorted(scan, key=lambda entry: entry.name)
        for entry in entries:
            relative = (*parts, entry.name)
            if entry.is_symlink() or entry.is_file(follow_symlinks=False):
                if not excluded(relative):
                    self.add(Path(entry.path))
            elif entry.is_dir(follow_symlinks=False) and entry.name not in pruned:
                self._add_tree_level(entry.path, relative, excluded, pruned)

    def _check_symlink_chain_within(self, start: Path, root: Path) -> None:
        located = start
        seen: set[Path] = set()
        while True:
            mode = _lstat_mode(os.fspath(located))
            if mode is None or not stat.S_ISLNK(mode):
                return
            if located in seen:
                raise ClosureUnsupported(f"{start} is a symlink cycle")
            seen.add(located)
            target = os.readlink(located)
            raw_target = _normalize_path_str(
                target if os.path.isabs(target) else os.path.join(os.fspath(located.parent), target)
            )
            if not Path(raw_target).is_relative_to(root):
                raise ClosureUnsupported(f"symlink {located} -> {target!r} escapes {root}")
            located = Path(self._located_str(raw_target))
            if not Path(_normalize_path_str(os.fspath(located))).is_relative_to(root):
                raise ClosureUnsupported(f"symlink {start} resolves outside {root}")

    def add_records(
        self,
        *,
        search_paths: tuple[Path, ...] | None = None,
        contained_root: Path | None = None,
    ) -> str | None:
        dists = (
            importlib.metadata.distributions()
            if search_paths is None
            else importlib.metadata.distributions(path=[os.fspath(path) for path in search_paths])
        )
        seen_names: set[str] = set()
        snakemake_version: str | None = None
        for dist in dists:
            if contained_root is not None:
                dist_path = getattr(dist, "_path", None)
                if dist_path is None:
                    raise ClosureUnsupported("selected venv distribution has no filesystem metadata path")
                dist_dir = Path(os.fspath(dist_path))
                if not Path(_normalize_path_str(os.fspath(dist_dir))).is_relative_to(contained_root):
                    raise ClosureUnsupported(f"distribution metadata {dist_dir} lies outside {contained_root}")
                self._check_symlink_chain_within(dist_dir, contained_root)
                real_dist = Path(os.path.realpath(os.fspath(dist_dir)))
                if not real_dist.is_relative_to(contained_root):
                    raise ClosureUnsupported(f"distribution metadata {dist_dir} lies outside {contained_root}")
                for meta_name in ("direct_url.json", "METADATA", "RECORD"):
                    meta_path = dist_dir / meta_name
                    meta_mode = _lstat_mode(os.fspath(meta_path))
                    if meta_mode is None:
                        continue
                    if stat.S_ISLNK(meta_mode):
                        self._check_symlink_chain_within(meta_path, contained_root)
                    elif not stat.S_ISREG(meta_mode):
                        raise ClosureUnsupported(f"distribution metadata file {meta_path} is not a regular file")
                    if not Path(os.path.realpath(os.fspath(meta_path))).is_relative_to(contained_root):
                        raise ClosureUnsupported(
                            f"distribution metadata file {meta_path} resolves outside {contained_root}"
                        )
                raw_base = Path(os.path.realpath(str(dist.locate_file(""))))
                if not raw_base.is_relative_to(contained_root):
                    raise ClosureUnsupported(f"distribution root {raw_base} lies outside {contained_root}")
                try:
                    direct_url_text = dist.read_text("direct_url.json")
                except (OSError, UnicodeError) as error:
                    raise ClosureUnsupported(f"distribution has unreadable direct_url.json: {error}") from error
                if direct_url_text is not None:
                    try:
                        direct_url = json.loads(direct_url_text)
                    except ValueError as error:
                        raise ClosureUnsupported(f"distribution has unreadable direct_url.json: {error}") from error
                    if isinstance(direct_url, dict):
                        dir_info = direct_url.get("dir_info")
                        if isinstance(dir_info, dict) and dir_info.get("editable") is True:
                            try:
                                editable_name = dist.metadata["Name"]
                            except (OSError, UnicodeError) as error:
                                raise ClosureUnsupported(f"distribution has unreadable METADATA: {error}") from error
                            raise ClosureUnsupported(
                                f"selected venv distribution {editable_name!r} is an editable install"
                            )
            try:
                metadata = dist.metadata
                name = metadata["Name"]
            except (OSError, UnicodeError) as error:
                raise ClosureUnsupported(f"distribution has unreadable METADATA: {error}") from error
            if not name:
                raise ClosureUnsupported("distribution metadata is missing Name")
            canonical = _canonical_distribution_name(name)
            if contained_root is not None:
                if canonical in seen_names:
                    raise ClosureUnsupported(f"selected venv contains duplicate distribution {canonical!r}")
                seen_names.add(canonical)
            try:
                record = dist.read_text("RECORD")
            except (OSError, UnicodeError) as error:
                raise ClosureUnsupported(f"distribution {name!r} has unreadable RECORD: {error}") from error
            if not record:
                raise MalformedClosure(
                    f"distribution {name!r} has no readable RECORD — its inventory cannot be enumerated"
                )
            base = str(dist.locate_file(""))
            try:
                record_rows = list(csv.reader(io.StringIO(record, newline=""), strict=True))
            except csv.Error as error:
                raise ClosureUnsupported(f"distribution {name!r} has malformed CSV RECORD: {error}") from error
            for row in record_rows:
                if not row or not row[0]:
                    raise MalformedClosure(f"distribution {name!r} has a malformed RECORD entry")
                entry = row[0]
                # `_distribution_cache` and the `.pth` suffix over the entry's
                # text, as `PurePosixPath` reads it: a bare `.pth` has no suffix.
                stripped = entry.rstrip("/")
                basename = stripped.rsplit("/", 1)[-1]
                if (
                    ("__pycache__" in stripped and "__pycache__" in stripped.split("/"))
                    or basename.endswith(".pyc")
                    or (basename.endswith(".pth") and basename != ".pth")
                ):
                    continue
                # An entry no path can name (an embedded NUL) is absent, as
                # `Path.is_file()` read it, not a raw ValueError from the walk.
                if "\0" in entry:
                    located = ""
                else:
                    if contained_root is not None and os.path.isabs(entry):
                        raise ClosureUnsupported(f"distribution {name!r}: RECORD entry {entry!r} is absolute")
                    raw_path = _normalize_path_str(os.path.join(base, entry))
                    if contained_root is not None and not Path(raw_path).is_relative_to(contained_root):
                        raise ClosureUnsupported(
                            f"distribution {name!r}: RECORD entry {entry!r} escapes {contained_root}"
                        )
                    located = self._located_str(raw_path)
                    if contained_root is not None and not Path(_normalize_path_str(located)).is_relative_to(
                        contained_root
                    ):
                        raise ClosureUnsupported(
                            f"distribution {name!r}: RECORD entry {entry!r} resolves outside {contained_root}"
                        )
                mode = _lstat_mode(located) if located else None
                if mode is None or not (stat.S_ISREG(mode) or stat.S_ISLNK(mode)):
                    raise MalformedClosure(
                        f"distribution {name!r}: RECORD lists {PurePosixPath(entry)} and no such file exists"
                    )
                if stat.S_ISLNK(mode):
                    if contained_root is not None:
                        self._check_symlink_chain_within(Path(located), contained_root)
                    self.add(Path(located))
                    continue
                sandbox = self._sandbox_of_str(located, located)
                if sandbox not in self.rows:
                    self._record_regular_file(sandbox, Path(located))
            if canonical == "snakemake":
                snakemake_version = self._captured_snakemake_version(dist)
        return snakemake_version

    def _captured_snakemake_version(self, dist: importlib.metadata.Distribution) -> str:
        dist_path = getattr(dist, "_path", None)
        if dist_path is None:
            raise ClosureUnsupported("Snakemake has no filesystem metadata path")
        source = self._located(Path(os.fspath(dist_path)) / "METADATA")
        sandbox = self.sandbox_of(source)
        seen: set[str] = set()
        while sandbox in self.rows and sandbox not in seen:
            kind, content = self.rows[sandbox]
            if kind == "file":
                raw = self.plan[sandbox].read_bytes()
                if "sha256:" + sha256(raw).hexdigest() != content:
                    raise ClosureUnsupported("Snakemake METADATA changed during closure capture")
                metadata = BytesParser().parsebytes(raw, headersonly=True)
                version = metadata["Version"]
                if _canonical_distribution_name(metadata.get("Name", "")) != "snakemake" or not version:
                    raise ClosureUnsupported("captured Snakemake METADATA is missing its name or version")
                return version
            seen.add(sandbox)
            sandbox = posixpath.normpath(posixpath.join(posixpath.dirname(sandbox), content))
        raise ClosureUnsupported("Snakemake METADATA is not covered by the closure")

    def add_selected_pth(self, purelib: Path) -> None:
        """Selected-venv .pth policy: admit only inert blank/comment files and
        uv's `_virtualenv.pth` carrying the single active statement
        `import _virtualenv` beside a regular, in-root `_virtualenv.py`."""
        for pth in sorted(purelib.glob("*.pth")):
            mode = _lstat_mode(os.fspath(pth))
            if mode is None or not stat.S_ISREG(mode):
                raise ClosureUnsupported(f"selected venv {pth.name} is not a regular file")
            try:
                text = pth.read_text(encoding="utf-8")
            except UnicodeError as error:
                raise ClosureUnsupported(f"selected venv {pth.name} is not valid UTF-8") from error
            active = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
            if not active:
                self.add(pth)
                continue
            if pth.name == "_virtualenv.pth" and active == ["import _virtualenv"]:
                bootstrap = purelib / "_virtualenv.py"
                bmode = _lstat_mode(os.fspath(bootstrap))
                if bmode is None or not stat.S_ISREG(bmode) or Path(os.path.realpath(bootstrap)).parent != purelib:
                    raise ClosureUnsupported(
                        "selected venv _virtualenv.pth requires an adjacent regular in-root _virtualenv.py"
                    )
                self.add(pth)
                self.add(bootstrap)
                continue
            raise ClosureUnsupported(f"selected venv {pth.name} contains unsupported .pth content")

    def add_pth(self, purelib: Path) -> None:
        for pth in sorted(purelib.glob("*.pth")):
            try:
                text = pth.read_text(encoding="utf-8")
            except UnicodeError as error:
                raise ClosureUnsupported(f"{pth.name} is not valid UTF-8") from error
            lines = [line for line in text.splitlines() if line.strip() and not line.startswith("#")]
            imports = [line for line in lines if line.startswith(("import ", "import\t"))]
            paths = [line for line in lines if line not in imports]
            if imports and paths:
                raise ClosureUnsupported(f"{pth.name} mixes import lines and path lines")
            if paths:
                targets = []
                for ordinal, line in enumerate(paths):
                    tree = Path(line.strip())
                    if not tree.is_absolute() or not tree.is_dir():
                        raise ClosureUnsupported(f"{pth.name} line {ordinal} names {line!r}, not an absolute directory")
                    sandbox_root = f"{SANDBOX_PATH}/{pth.name}/{ordinal}"
                    self.register(tree, sandbox_root)
                    self.add_tree(tree, excluded=_path_tree_excluded)
                    targets.append(sandbox_root)
                self.rendered[f"{SANDBOX_SITE}/{pth.name}"] = ("file", "".join(f"{target}\n" for target in targets))
                continue
            self.add(pth)
            for line in imports:
                for module in _import_names(line):
                    if (
                        f"{SANDBOX_SITE}/{module}.py" in self.rows
                        or f"{SANDBOX_SITE}/{module}/__init__.py" in self.rows
                    ):
                        continue
                    candidate = purelib / f"{module}.py"
                    if candidate.is_file():
                        self.add(candidate)
                        continue
                    if self._carries_stdlib_module(module):
                        continue
                    raise ClosureUnsupported(f"{pth.name} imports {module!r}, which is not a closure member")

    def _carries_stdlib_module(self, module: str) -> bool:
        """A standard-library import is a closure member when it has no file
        (compiled into the interpreter, as coverage's `a1_coverage.pth` imports
        `sys`) or when the stdlib walk already laid its file out. Nothing is
        added here: a stdlib module the walk excluded stays a refusal."""
        if module in sys.builtin_module_names:
            return True
        if module not in sys.stdlib_module_names:
            return False
        spec = importlib.util.find_spec(module)
        if spec is None or spec.origin is None:
            return False
        if spec.origin in ("built-in", "frozen"):
            return True
        return Path(os.path.realpath(spec.origin)) in set(self.plan.values())

    def add_native(
        self,
        *,
        listing: Callable[[Path], Mapping[str, Path]],
        allowed_roots: tuple[Path, ...] | None = None,
    ) -> None:
        """The loader's own resolution for every loadable ELF under the
        environment root, closed to a fixpoint over the libraries it adds, and
        the expected map row for each — what the probe must reproduce. An ELF
        that resolves zero dependencies of its own still ends up in
        `loader_elves` — every ELF the walk ever listed — so it stays a key
        with an empty map rather than vanishing."""
        listed: set[str] = set()
        while pending := [(sandbox, host) for sandbox, host in self.elves() if sandbox not in listed]:
            for elf_sandbox, elf in pending:
                listed.add(elf_sandbox)
                for soname, host in sorted(listing(elf).items()):
                    located = self._located(host)
                    canonical = Path(os.path.realpath(located))
                    if allowed_roots is not None:
                        located_norm = Path(_normalize_path_str(os.fspath(located)))
                        if not _path_in_roots(located_norm, allowed_roots) or not _path_in_roots(
                            canonical, allowed_roots
                        ):
                            raise ClosureUnsupported(
                                f"native dependency {soname!r} ({host} -> {canonical}) resolves outside allowed runtime roots"
                            )
                        if not canonical.is_file():
                            raise ClosureUnsupported(
                                f"native dependency {soname!r} ({canonical}) is not a regular file"
                            )
                    known = self._sonames.setdefault(soname, canonical)
                    if known != canonical:
                        raise ClosureUnsupported(f"SONAME {soname!r} resolves to both {known} and {canonical}")
                    if self.root_of(located) is not None:
                        resolved = self.add(located)
                    else:
                        resolved = f"{SANDBOX_LIB}/{soname}"
                        if resolved not in self.rows:
                            self._record_regular_file(resolved, located)
                    self.loader_map.append((elf_sandbox, soname, resolved))
        self.loader_elves = sorted(listed)

    def elves(self) -> list[tuple[str, Path]]:
        """Every loadable ELF file row under the environment root, of the
        closure's own architecture, by sandbox path — the same set the probe
        enumerates in-layout. A foreign-class,
        foreign-encoding or foreign-machine file stays an ordinary row: it
        cannot execute in the sandbox regardless, its program interpreter
        being outside the closure."""
        reference = (
            self.native_arch
            if self.native_arch is not None
            else _elf_architecture(Path(os.path.realpath(sys.executable)))
        )
        found: list[tuple[str, Path]] = []
        for path, (kind, _) in sorted(self.rows.items()):
            if kind != "file" or not path.startswith(f"{SANDBOX_ENV}/"):
                continue
            if path in self._hashed_files:
                # Hashed by this walk: its header was kept if it is loadable.
                header = self._loadable_elf_headers.get(path)
                if header is None:
                    continue
                endian = "<" if header[5] == 1 else ">"
                (e_machine,) = struct.unpack_from(f"{endian}H", header, 18)
                architecture = (header[4], header[5], e_machine)
            elif _is_loadable_elf(self.plan[path]):
                architecture = _elf_architecture(self.plan[path])
            else:
                continue
            if architecture == reference:
                found.append((path, self.plan[path]))
        return found


def _is_loadable_elf(path: Path) -> bool:
    """ELF of type ET_EXEC or ET_DYN — what `ld.so --list` can list; a
    relocatable object is not."""
    with path.open("rb") as handle:
        header = handle.read(18)
    return len(header) == 18 and header[:4] == _ELF_MAGIC and struct.unpack_from("<H", header, 16)[0] in (2, 3)


def _elf_architecture(path: Path) -> tuple[int, int, int]:
    """(EI_CLASS, EI_DATA, e_machine) — the identity triple a loadable ELF
    must share with the capturing interpreter's own before the host loader
    is asked to list it: a foreign-architecture
    file is neither listable by this host's native loader nor executable in
    the sandbox, whose closure holds no matching program interpreter for it."""
    with path.open("rb") as handle:
        header = handle.read(20)
    endian = "<" if header[5] == 1 else ">"
    (e_machine,) = struct.unpack_from(f"{endian}H", header, 18)
    return (header[4], header[5], e_machine)


def elf_interpreter(path: Path) -> str:
    """PT_INTERP, read from the ELF program headers; nothing is hardcoded."""
    with path.open("rb") as handle:
        header = handle.read(64)
        if header[:4] != _ELF_MAGIC:
            raise ClosureUnsupported(f"{path} is not an ELF file")
        if header[5] != 1:
            raise ClosureUnsupported(f"{path} is not little-endian")
        if header[4] == 2:
            (phoff,) = struct.unpack_from("<Q", header, 0x20)
            phentsize, phnum = struct.unpack_from("<HH", header, 0x36)
        elif header[4] == 1:
            (phoff,) = struct.unpack_from("<I", header, 0x1C)
            phentsize, phnum = struct.unpack_from("<HH", header, 0x2A)
        else:
            raise ClosureUnsupported(f"{path} has an unknown ELF class")
        for index in range(phnum):
            handle.seek(phoff + index * phentsize)
            phdr = handle.read(phentsize)
            if struct.unpack_from("<I", phdr, 0)[0] != _PT_INTERP:
                continue
            if header[4] == 2:
                (offset,) = struct.unpack_from("<Q", phdr, 8)
                (size,) = struct.unpack_from("<Q", phdr, 32)
            else:
                (offset,) = struct.unpack_from("<I", phdr, 4)
                (size,) = struct.unpack_from("<I", phdr, 16)
            handle.seek(offset)
            return handle.read(size).rstrip(b"\0").decode("ascii")
    raise ClosureUnsupported(f"{path} names no program interpreter")


def _elf_library_path(path: Path) -> tuple[str, ...]:
    """DT_RUNPATH if present, else DT_RPATH, read from the ELF dynamic
    section and $ORIGIN-expanded against the binary's own real location,
    deduplicated in order — the one resolution context a process inherits
    process-wide from its own main executable at runtime, supplied to the
    host listing explicitly rather than left to the ambient environment."""
    with path.open("rb") as handle:
        header = handle.read(64)
        if header[:4] != _ELF_MAGIC:
            raise ClosureUnsupported(f"{path} is not an ELF file")
        if header[5] != 1:
            raise ClosureUnsupported(f"{path} is not little-endian")
        is64 = header[4] == 2
        if is64:
            (phoff,) = struct.unpack_from("<Q", header, 0x20)
            phentsize, phnum = struct.unpack_from("<HH", header, 0x36)
        elif header[4] == 1:
            (phoff,) = struct.unpack_from("<I", header, 0x1C)
            phentsize, phnum = struct.unpack_from("<HH", header, 0x2A)
        else:
            raise ClosureUnsupported(f"{path} has an unknown ELF class")
        loads: list[tuple[int, int, int]] = []
        dynamic: tuple[int, int] | None = None
        for index in range(phnum):
            handle.seek(phoff + index * phentsize)
            phdr = handle.read(phentsize)
            p_type = struct.unpack_from("<I", phdr, 0)[0]
            if is64:
                if p_type == _PT_LOAD:
                    p_offset, p_vaddr = struct.unpack_from("<QQ", phdr, 8)
                    (p_filesz,) = struct.unpack_from("<Q", phdr, 32)
                    loads.append((p_vaddr, p_offset, p_filesz))
                elif p_type == _PT_DYNAMIC:
                    (p_offset,) = struct.unpack_from("<Q", phdr, 8)
                    (p_filesz,) = struct.unpack_from("<Q", phdr, 32)
                    dynamic = (p_offset, p_filesz)
            else:
                if p_type == _PT_LOAD:
                    (p_offset,) = struct.unpack_from("<I", phdr, 4)
                    (p_vaddr,) = struct.unpack_from("<I", phdr, 8)
                    (p_filesz,) = struct.unpack_from("<I", phdr, 16)
                    loads.append((p_vaddr, p_offset, p_filesz))
                elif p_type == _PT_DYNAMIC:
                    (p_offset,) = struct.unpack_from("<I", phdr, 4)
                    (p_filesz,) = struct.unpack_from("<I", phdr, 16)
                    dynamic = (p_offset, p_filesz)
        if dynamic is None:
            return ()
        dyn_offset, dyn_size = dynamic

        def to_file_offset(vaddr: int) -> int:
            for seg_vaddr, seg_offset, seg_filesz in loads:
                if seg_vaddr <= vaddr < seg_vaddr + seg_filesz:
                    return seg_offset + (vaddr - seg_vaddr)
            raise ClosureUnsupported(f"{path} names a dynamic-section address outside its load segments")

        entry_size = 16 if is64 else 8
        strtab_vaddr: int | None = None
        rpath_val: int | None = None
        runpath_val: int | None = None
        handle.seek(dyn_offset)
        for _ in range(dyn_size // entry_size):
            entry = handle.read(entry_size)
            if is64:
                tag, val = struct.unpack_from("<qQ", entry, 0)
            else:
                tag, val = struct.unpack_from("<iI", entry, 0)
            if tag == _DT_NULL:
                break
            if tag == _DT_STRTAB:
                strtab_vaddr = val
            elif tag == _DT_RPATH:
                rpath_val = val
            elif tag == _DT_RUNPATH:
                runpath_val = val
        selected = runpath_val if runpath_val is not None else rpath_val
        if selected is None:
            return ()
        if strtab_vaddr is None:
            raise ClosureUnsupported(f"{path} has an RPATH or RUNPATH entry but no DT_STRTAB")
        strtab_offset = to_file_offset(strtab_vaddr)
        handle.seek(strtab_offset + selected)
        text = b""
        while True:
            block = handle.read(256)
            if not block:
                break
            text += block
            if b"\0" in block:
                break
        raw = text.split(b"\0", 1)[0].decode("ascii")
    origin = str(Path(os.path.realpath(path)).parent)
    directories: list[str] = []
    seen: set[str] = set()
    for part in raw.split(":"):
        if not part:
            continue
        expanded = part.replace("$ORIGIN", origin).replace("${ORIGIN}", origin)
        if expanded not in seen:
            seen.add(expanded)
            directories.append(expanded)
    return tuple(directories)


def _parse_listing(text: str) -> dict[str, Path]:
    non_empty = [line for line in text.splitlines() if line.strip()]
    if len(non_empty) == 1 and non_empty[0].strip() == "statically linked":
        return {}
    listing: dict[str, Path] = {}
    for line in non_empty:
        stripped = line.strip()
        if stripped.startswith(("linux-vdso", "linux-gate", "/")):
            continue
        soname, sep, rhs = stripped.partition(" => ")
        if not sep or not soname or any(ch.isspace() for ch in soname):
            raise ClosureUnsupported(f"unparseable loader line {line!r}")
        target = rhs.strip()
        if target == "not found" or target.startswith("not found "):
            raise ClosureUnsupported(f"{soname} does not resolve on this host")
        match = _LOADER_RESOLVED_RE.match(target)
        if match is None:
            raise ClosureUnsupported(f"unparseable loader line {line!r}")
        listing[soname] = Path(match.group("path"))
    return listing


def loader_listing(loader: str, path: Path, library_path: tuple[str, ...] = ()) -> dict[str, Path]:
    """What `execve` will map for `path`, as the loader itself reports it —
    under an empty environment, so no ambient LD_LIBRARY_PATH or LD_PRELOAD
    shapes the capture. `library_path`, when supplied, is passed as the
    loader's own `--library-path` argument — the one resolution context
    supplied explicitly rather than ambiently."""
    argv = [loader]
    if library_path:
        argv.extend(["--library-path", ":".join(library_path)])
    argv.extend(["--list", str(path)])
    try:
        completed = subprocess.run(argv, capture_output=True, text=True, check=False, env={})
    except OSError as error:
        raise ClosureUnsupported(f"the loader {loader} could not be invoked: {error}") from error
    if completed.returncode != 0:
        raise ClosureUnsupported(f"the loader cannot list {path}: {completed.stderr.strip()}")
    return _parse_listing(completed.stdout)


def _path_in_roots(path: Path, roots: tuple[Path, ...]) -> bool:
    return any(path.is_relative_to(root) for root in roots)


def _allowed_native_roots(prefix: Path, base: Path) -> tuple[Path, ...]:
    roots: list[Path] = [prefix, base]
    for candidate in _SYSTEM_NATIVE_ROOTS:
        if os.path.exists(candidate):
            real = Path(os.path.realpath(candidate))
            if real not in roots:
                roots.append(real)
    return tuple(roots)


def _parse_pyvenv_cfg(cfg_path: Path) -> dict[str, str]:
    mode = _lstat_mode(os.fspath(cfg_path))
    if mode is None or not stat.S_ISREG(mode):
        raise ClosureUnsupported(f"selected venv is missing regular pyvenv.cfg at {cfg_path}")
    try:
        text = cfg_path.read_text(encoding="utf-8")
    except UnicodeError as error:
        raise ClosureUnsupported(f"selected venv pyvenv.cfg is not valid UTF-8: {error}") from error
    parsed: dict[str, str] = {}
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith("#"):
            continue
        key, sep, value = line.partition("=")
        if not sep:
            raise ClosureUnsupported(f"selected venv pyvenv.cfg has malformed line {line!r}")
        name = key.strip().lower()
        if not name or name in parsed:
            raise ClosureUnsupported(f"selected venv pyvenv.cfg has invalid or duplicate key {name!r}")
        parsed[name] = value.strip()
    return parsed


def _require_real_dir_chain(root: Path, target: Path) -> Path:
    """Verify `target` lies lexically beneath `root` and every component from
    `root` down to `target` is a real directory (never a symlink)."""
    if not target.is_relative_to(root):
        raise ClosureUnsupported(f"{target} lies outside {root}")
    current = root
    for part in target.relative_to(root).parts:
        current = current / part
        mode = _lstat_mode(os.fspath(current))
        if mode is None or not stat.S_ISDIR(mode):
            raise ClosureUnsupported(f"selected venv directory component {current} is missing or not a real directory")
    return Path(os.path.realpath(current))


def _validate_selected_venv(workflow_venv: Path) -> tuple[Path, Path, Path, Path, Path]:
    if not isinstance(workflow_venv, Path):
        raise ClosureUnsupported("selected workflow venv must be a Path")
    mode = _lstat_mode(os.fspath(workflow_venv))
    if mode is None or not stat.S_ISDIR(mode):
        raise ClosureUnsupported(f"selected workflow venv {workflow_venv} must be an existing non-symlink directory")
    base = Path(os.path.realpath(sys.base_prefix))
    trusted_exe = Path(os.path.realpath(sys.executable))
    prefix = Path(os.path.realpath(workflow_venv))
    if prefix == base:
        raise ClosureUnsupported("selected workflow venv may not be the base Python installation")
    cfg = _parse_pyvenv_cfg(prefix / "pyvenv.cfg")
    if cfg.get("include-system-site-packages", "").lower() != "false":
        raise ClosureUnsupported("selected workflow venv must explicitly set include-system-site-packages = false")
    if "implementation" in cfg and cfg["implementation"].lower() != sys.implementation.name.lower():
        raise ClosureUnsupported(
            f"selected workflow venv implementation {cfg['implementation']!r} does not match {sys.implementation.name!r}"
        )
    expected_minor = f"{sys.version_info[0]}.{sys.version_info[1]}"
    for version_key in ("version_info", "version"):
        if version_key in cfg:
            declared = cfg[version_key]
            if declared != expected_minor and not declared.startswith(f"{expected_minor}."):
                raise ClosureUnsupported(
                    f"selected workflow venv {version_key}={declared!r} does not match Python {expected_minor}"
                )
    home_raw = cfg.get("home")
    if not home_raw or not os.path.isabs(home_raw) or not os.path.isdir(home_raw):
        raise ClosureUnsupported("selected workflow venv pyvenv.cfg names no valid absolute home directory")
    if Path(os.path.realpath(home_raw)) != trusted_exe.parent:
        raise ClosureUnsupported(
            f"selected workflow venv home {home_raw!r} does not match trusted base {trusted_exe.parent}"
        )
    for prefix_key in ("base-prefix", "base-exec-prefix"):
        if prefix_key in cfg and Path(os.path.realpath(cfg[prefix_key])) != base:
            raise ClosureUnsupported(
                f"selected workflow venv {prefix_key}={cfg[prefix_key]!r} does not match trusted base {base}"
            )
    for exe_key in ("base-executable", "executable"):
        if exe_key in cfg and Path(os.path.realpath(cfg[exe_key])) != trusted_exe:
            raise ClosureUnsupported(
                f"selected workflow venv {exe_key}={cfg[exe_key]!r} does not match trusted executable {trusted_exe}"
            )
    _require_real_dir_chain(prefix, prefix / "bin")
    python_entry = prefix / "bin" / "python"
    py_mode = _lstat_mode(os.fspath(python_entry))
    if py_mode is None or not stat.S_ISLNK(py_mode):
        raise ClosureUnsupported(
            f"selected workflow venv interpreter {python_entry} must be a symlink to the base Python"
        )
    if Path(os.path.realpath(python_entry)) != trusted_exe:
        raise ClosureUnsupported(
            f"selected workflow venv interpreter {python_entry} does not resolve to trusted base {trusted_exe}"
        )
    scheme = "posix_venv" if "posix_venv" in sysconfig.get_scheme_names() else "venv"
    raw_purelib = Path(
        sysconfig.get_path("purelib", scheme=scheme, vars={"base": str(prefix), "platbase": str(prefix)})
    )
    raw_platlib = Path(
        sysconfig.get_path("platlib", scheme=scheme, vars={"base": str(prefix), "platbase": str(prefix)})
    )
    purelib = _require_real_dir_chain(prefix, raw_purelib)
    if raw_platlib.exists() and Path(os.path.realpath(raw_platlib)) != purelib:
        raise ClosureUnsupported(f"selected workflow venv platlib {raw_platlib} differs from purelib {purelib}")
    for startup in ("sitecustomize.py", "usercustomize.py"):
        if _lstat_mode(os.fspath(purelib / startup)) is not None:
            raise ClosureUnsupported(f"selected workflow venv contains unsupported startup file {startup}")
    if any(purelib.glob("*.egg-link")):
        raise ClosureUnsupported("selected workflow venv contains unsupported .egg-link files")
    return base, prefix, purelib, python_entry, trusted_exe


def capture_closure(*, workflow_venv: Path | None = None, replay: bool = False) -> CapturedEnvironment:
    """The closure walk; a host read or decode that fails mid-walk is
    ClosureUnsupported, never a raw OSError or UnicodeError reaching the run
    boundary."""
    try:
        if workflow_venv is None:
            return _walk_closure()
        return _walk_selected_closure(workflow_venv, replay=replay)
    except (OSError, UnicodeError) as error:
        raise ClosureUnsupported(f"the runtime closure could not be read: {error}") from error


def _walk_closure() -> CapturedEnvironment:
    base = Path(os.path.realpath(sys.base_prefix))
    prefix = Path(os.path.realpath(sys.prefix))
    purelib = Path(os.path.realpath(sysconfig.get_path("purelib")))
    return _walk_environment(
        base=base,
        prefix=prefix,
        purelib=purelib,
        interpreter_entry=Path(sys.executable),
        selected=False,
        replay=False,
    )


def _walk_selected_closure(workflow_venv: Path, *, replay: bool) -> CapturedEnvironment:
    base, prefix, purelib, python_entry, trusted_exe = _validate_selected_venv(workflow_venv)
    return _walk_environment(
        base=base,
        prefix=prefix,
        purelib=purelib,
        interpreter_entry=python_entry,
        selected=True,
        replay=replay,
        expected_interpreter=trusted_exe,
    )


def _walk_environment(
    *,
    base: Path,
    prefix: Path,
    purelib: Path,
    interpreter_entry: Path,
    selected: bool,
    replay: bool,
    expected_interpreter: Path | None = None,
) -> CapturedEnvironment:
    walker = _Closure()
    walker.register(base, SANDBOX_PYTHON)
    if prefix != base:
        walker.register(prefix, SANDBOX_VENV)
    walker.register(purelib, SANDBOX_SITE)
    interpreter = walker.add_chain(interpreter_entry)
    interpreter_host = walker.plan[interpreter]
    if not interpreter_host.is_relative_to(base):
        raise ClosureUnsupported(f"the interpreter {interpreter_host} is outside its base prefix {base}")
    if expected_interpreter is not None and interpreter_host != expected_interpreter:
        raise ClosureUnsupported(
            f"selected workflow venv interpreter {interpreter_host} does not equal trusted base {expected_interpreter}"
        )
    for name in ("stdlib", "platstdlib"):
        walker.add_tree(Path(os.path.realpath(sysconfig.get_path(name))), excluded=_stdlib_excluded)
    if selected:
        snakemake_version = walker.add_records(
            search_paths=(purelib,),
            contained_root=prefix,
        )
        walker.add_selected_pth(purelib)
        allowed_native = _allowed_native_roots(prefix, base)
    else:
        snakemake_version = walker.add_records()
        walker.add_pth(purelib)
        allowed_native = None
    runtime = "selected venv" if selected else "running environment"
    if snakemake_version is None:
        raise ClosureUnsupported(f"{runtime} does not install snakemake")
    if snakemake_version != SNAKEMAKE_VERSION and not (replay and snakemake_version == REPLAY_SNAKEMAKE_VERSION):
        expected = f"{SNAKEMAKE_VERSION} or {REPLAY_SNAKEMAKE_VERSION}" if replay else SNAKEMAKE_VERSION
        raise ClosureUnsupported(f"{runtime} installs snakemake {snakemake_version!r}, expected {expected}")
    loader = elf_interpreter(interpreter_host)
    if allowed_native is not None:
        loader_path = Path(loader)
        loader_located = Path(_normalize_path_str(os.fspath(walker._located(loader_path))))
        loader_real = Path(os.path.realpath(loader_path))
        if (
            not _path_in_roots(loader_located, allowed_native)
            or not _path_in_roots(loader_real, allowed_native)
            or not loader_real.is_file()
        ):
            raise ClosureUnsupported(f"the loader {loader} ({loader_real}) lies outside allowed runtime roots")
    library_path = _elf_library_path(interpreter_host)
    walker.native_arch = _elf_architecture(interpreter_host)
    walker.add_native(
        listing=lambda elf: loader_listing(loader, elf, library_path=library_path),
        allowed_roots=allowed_native,
    )
    walker.rows[loader] = ("file", _file_digest(Path(loader)))
    walker.plan[loader] = Path(loader)
    walker.check_links()
    version_dir = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    walker.rendered[f"{SANDBOX_VENV}/pyvenv.cfg"] = (
        "file",
        f"home = {SANDBOX_PYTHON}/bin\ninclude-system-site-packages = false\n",
    )
    if f"{SANDBOX_VENV}/bin/python" not in walker.rows:
        walker.rendered[f"{SANDBOX_VENV}/bin/python"] = ("symlink", interpreter)
    walker.rendered[f"{SANDBOX_VENV}/lib/{version_dir}/site-packages"] = ("symlink", SANDBOX_SITE)
    return CapturedEnvironment(
        manifest=EnvironmentManifest(
            artifacts=tuple(sorted((path, kind, content) for path, (kind, content) in walker.rows.items()))
        ),
        plan=walker.plan,
        rendered=tuple(sorted((path, kind, content) for path, (kind, content) in walker.rendered.items())),
        loader=loader,
        interpreter=interpreter,
        loader_map=tuple(sorted(walker.loader_map)),
        loader_elves=tuple(walker.loader_elves),
        snakemake_version=snakemake_version,
    )


def capture_environment() -> EnvironmentManifest:
    return capture_closure().manifest


def require_executing_environment(manifest: EnvironmentManifest | EnvironmentReference) -> None:
    if type(manifest) is not EnvironmentManifest:
        raise MalformedClosure("execution requires the full EnvironmentManifest, not a decoded environment reference")
    if manifest != capture_environment():
        raise MalformedClosure(
            "the recorded environment is not the executing environment — a recipe claiming "
            "environment A cannot run in environment B through this boundary"
        )


def validate_entrypoint(bundle_dir: Path, entrypoint: str) -> Path:
    bundle = bundle_dir.resolve()
    candidate = (bundle / entrypoint).resolve()
    if not candidate.is_relative_to(bundle) or not candidate.is_file():
        raise UnsafeInvocation(f"entrypoint {entrypoint!r} must resolve to a regular file inside the captured bundle")
    return candidate


def build_argv(
    *,
    interpreter: str,
    snakefile: str,
    directory: str,
    targets: tuple[str, ...],
    config: Mapping[str, str],
    log_handler: str | None = None,
    cores: int,
    in_process_jobs: bool,
    dry_run: bool = False,
    snakemake_version: str = SNAKEMAKE_VERSION,
) -> tuple[str, ...]:
    """Policy-neutral: the minimal policy supplies host paths, the confined
    policy sandbox paths. `in_process_jobs` adds `--force-use-threads`, under
    which Snakemake executes `run:` rules in-process instead of re-spawning
    itself through `/bin/sh`."""
    for target in targets:
        if target.startswith("-"):
            raise UnsafeInvocation(
                f"target {target!r} is option-like; shell=False prevents shell injection, "
                "not option injection — targets are separated from options"
            )
    for key in config:
        if not _CONFIG_KEY.fullmatch(key):
            raise UnsafeInvocation(f"config key {key!r} is not an identifier and could parse as an option")
    historical = snakemake_version == REPLAY_SNAKEMAKE_VERSION
    if not historical and snakemake_version != SNAKEMAKE_VERSION:
        raise ClosureUnsupported(f"no trace adapter for snakemake {snakemake_version!r}")
    argv = [interpreter, "-m", "snakemake"] if historical else [interpreter, "-c", _LOGGER_ENTRYPOINT]
    argv.extend(
        [
            "--snakefile",
            snakefile,
            "--cores",
            str(cores),
            "--directory",
            directory,
            "--nolock",
        ]
    )
    if in_process_jobs:
        argv.append("--force-use-threads")
    if dry_run:
        argv.append("--dryrun")
    if historical:
        if log_handler is None:
            raise ClosureUnsupported("Snakemake 8.11.4 replay requires a trace script")
        argv.extend(["--log-handler-script", log_handler])
    else:
        argv.extend(["--logger", "beliefs-trace"])
    if config:
        argv.append("--config")
        argv.extend(f"{key}={value}" for key, value in sorted(config.items()))
    argv.append("--")
    argv.extend(targets)
    return tuple(argv)


def run_engine(argv: tuple[str, ...], cwd: Path, env: Mapping[str, str]) -> tuple[int, str]:
    completed = subprocess.run(
        list(argv), shell=False, capture_output=True, text=True, cwd=cwd, env=dict(env), check=False
    )
    return completed.returncode, completed.stdout + completed.stderr


def read_trace(events_file: Path, *, output_fd: int | None = None) -> tuple[TraceJob, ...]:
    try:
        lines = event_lines(events_file, output_fd=output_fd)
    except (OSError, UnicodeError) as error:
        raise MalformedClosure("the engine trace is missing or unreadable") from error
    if not lines:
        raise MalformedClosure("the engine trace is empty")

    trace = []
    jobs_by_id: dict[str, TraceJob] = {}
    for line in lines:
        try:
            record = json.loads(line)
        except (ValueError, RecursionError) as error:
            raise MalformedClosure("the engine trace contains an unparseable record") from error
        if not isinstance(record, dict) or record.get("level") != "job_info":
            raise MalformedClosure("the engine trace contains a non-job_info record")
        required = ("jobid", "name", "input", "output", "wildcards")
        if any(name not in record for name in required):
            raise MalformedClosure("the engine trace record is missing a required member")
        job_id, rule = record["jobid"], record["name"]
        inputs, outputs, wildcards = record["input"], record["output"], record["wildcards"]
        if (
            type(job_id) not in (int, str)
            or str(job_id) == ""
            or type(rule) is not str
            or not rule
            or type(inputs) is not list
            or not all(type(value) is str for value in inputs)
            or type(outputs) is not list
            or not all(type(value) is str for value in outputs)
            or not isinstance(wildcards, dict)
            or not all(type(key) is str and type(value) is str for key, value in wildcards.items())
        ):
            raise MalformedClosure("the engine trace record has a malformed required member")
        job = TraceJob(
            job_id=str(job_id),
            rule=rule,
            wildcards=tuple(sorted(cast(dict[str, str], wildcards).items())),
            inputs=tuple(inputs),
            outputs=tuple(outputs),
        )
        previous = jobs_by_id.get(job.job_id)
        if previous is not None and previous != job:
            raise MalformedClosure(f"engine job ID {job.job_id!r} has conflicting required trace fields")
        if previous is None:
            jobs_by_id[job.job_id] = job
            trace.append(job)
    return tuple(trace)


def read_plan(events_file: Path, *, output_fd: int | None = None) -> tuple[PlannedJob, ...]:
    try:
        lines = event_lines(events_file, output_fd=output_fd)
    except (OSError, UnicodeError) as error:
        raise PlanUnavailable("the engine plan is missing or unreadable") from error
    if not lines:
        raise PlanUnavailable("the engine plan contains no jobs")

    jobs: dict[str, PlannedJob] = {}
    for line in lines:
        try:
            record = json.loads(line)
        except (ValueError, RecursionError) as error:
            raise PlanUnavailable("the engine plan contains an unparseable record") from error
        required = {"level", "jobid", "name", "input", "output", "wildcards", "is_checkpoint"}
        if not isinstance(record, dict) or record.get("level") != "job_info" or not required <= set(record):
            raise PlanUnavailable("the engine plan contains an incomplete job_info record")
        family, outputs = record["name"], record["output"]
        wildcards, is_checkpoint = record["wildcards"], record["is_checkpoint"]
        if (
            type(family) is not str
            or not isinstance(outputs, list)
            or any(type(output) is not str for output in outputs)
            or not isinstance(wildcards, dict)
            or any(type(name) is not str or type(value) is not str for name, value in wildcards.items())
            or type(is_checkpoint) is not bool
        ):
            raise PlanUnavailable("the engine plan contains a malformed job_info record")
        key = job_key(family, tuple(sorted(cast(dict[str, str], wildcards).items())))
        planned = PlannedJob(key, family, tuple(outputs), is_checkpoint)
        previous = jobs.get(key)
        if previous is not None and previous != planned:
            raise PlanUnavailable(f"planned job {key!r} has conflicting observations")
        jobs[key] = planned
    if not jobs:
        raise PlanUnavailable("the engine plan contains no jobs")
    return tuple(jobs[key] for key in sorted(jobs))


def read_realized_seeds(scratch: Path | int) -> RealizedSeeds:
    try:
        return _merge_seed_reports(scratch)
    except OSError as error:
        raise MalformedClosure("the seed-report directory or a claim is unreadable") from error


def _merge_seed_reports(scratch: Path | int) -> RealizedSeeds:
    merged: dict[str, dict[str, int]] = {}
    seen: set[tuple[str, str]] = set()
    for report, data in seed_reports(scratch):
        try:
            record = json.loads(data.decode("utf-8"), object_pairs_hook=_object_without_duplicate_keys)
        except (ValueError, RecursionError) as error:
            raise MalformedClosure(f"seed report {report.name!r} is unreadable") from error
        if not isinstance(record, dict) or set(record) != {"rule", "wildcards", "job_key", "stream", "seed"}:
            raise SeedClaimMalformed(f"seed report {report.name!r} is not one exact claim")
        rule, wildcards = record["rule"], record["wildcards"]
        claimed_key, stream, seed = record["job_key"], record["stream"], record["seed"]
        if (
            type(rule) is not str
            or not isinstance(wildcards, dict)
            or any(type(name) is not str or type(value) is not str for name, value in wildcards.items())
            or type(claimed_key) is not str
            or type(stream) is not str
            or type(seed) is not int
        ):
            raise SeedClaimMalformed(f"seed report {report.name!r} has a malformed claim")
        if report.stem != record_digest_of(record):
            raise SeedClaimMalformed(f"seed report {report.name!r} disagrees with its content digest")
        expected_key = job_key(rule, tuple(sorted(cast(dict[str, str], wildcards).items())))
        if claimed_key != expected_key:
            raise SeedClaimMalformed(f"seed report {report.name!r} disagrees with its rule and wildcards")
        key = (claimed_key, stream)
        if key in seen:
            raise SeedClaimMalformed(f"seed report repeats claim {claimed_key!r}/{stream!r}")
        seen.add(key)
        merged.setdefault(claimed_key, {})[stream] = seed
    return RealizedSeeds(seeds=merged)


def _object_without_duplicate_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    value: dict[str, object] = {}
    for key, member in pairs:
        if key in value:
            raise MalformedClosure(f"seed report repeats JSON object key {key!r}")
        value[key] = member
    return value
