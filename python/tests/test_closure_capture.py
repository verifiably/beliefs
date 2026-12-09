"""The runtime artifact closure: discovered from the executing
interpreter, one row per file, host paths ephemeral; three refusals."""

import os
import struct
import subprocess
import sys
from pathlib import Path

import pytest

import beliefs.adapter as adapter_module
from beliefs.adapter import (
    SANDBOX_ENV,
    SANDBOX_LIB,
    SANDBOX_PATH,
    SANDBOX_PYTHON,
    SANDBOX_SITE,
    SANDBOX_VENV,
    CapturedEnvironment,
    _Closure,
    _elf_architecture,
    _elf_library_path,
    _parse_listing,
    build_argv,
    capture_closure,
    capture_environment,
    elf_interpreter,
    loader_listing,
    require_executing_environment,
)
from beliefs.errors import ClosureUnsupported, MalformedClosure, UnsafeInvocation
from beliefs.identity import v1
from beliefs.recipe import ENVIRONMENT_DOMAIN, EnvironmentManifest

# The fixtures below build synthetic .so files that must be treated as
# loadable ELVES of *this* host's own architecture — derived from
# the interpreter actually running the suite, never a hardcoded literal, so
# the same fixtures hold on whatever host runs these tests.
_NATIVE_CLASS, _NATIVE_DATA, _NATIVE_MACHINE = _elf_architecture(Path(os.path.realpath(sys.executable)))
_NATIVE_ENDIAN = "<" if _NATIVE_DATA == 1 else ">"
_FOREIGN_CLASS = 1 if _NATIVE_CLASS == 2 else 2
_FOREIGN_MACHINE = 183 if _NATIVE_MACHINE != 183 else 62  # EM_AARCH64 vs EM_X86_64


def _synthetic_elf(*, e_class: int = _NATIVE_CLASS, e_machine: int = _NATIVE_MACHINE) -> bytes:
    """A minimal, structurally-valid (never-executed) ET_DYN header: magic,
    class/data/version, padding to e_ident[16], then e_type and e_machine —
    exactly the 20 bytes `_is_loadable_elf`/`_elf_architecture` read."""
    return (
        b"\x7fELF"
        + bytes([e_class, _NATIVE_DATA, 1])
        + bytes(9)
        + struct.pack(f"{_NATIVE_ENDIAN}H", 3)  # ET_DYN
        + struct.pack(f"{_NATIVE_ENDIAN}H", e_machine)
    )


LOADABLE_ELF = _synthetic_elf()  # this host's own architecture — always loadable and listable


def _terminal(rows: dict[str, tuple[str, str]], path: str) -> str:
    while rows[path][0] == "symlink":
        target = rows[path][1]
        path = target if target.startswith("/") else os.path.normpath(os.path.join(os.path.dirname(path), target))
    return path


# --- science.environment.v2 (moved here with the capture that produces it) ----
def test_the_manifest_is_per_file_under_the_v2_domain():
    manifest = EnvironmentManifest(
        artifacts=(
            ("/science/env/python/bin/python3.13", "file", "sha256:" + "dd" * 32),
            ("/science/env/python/lib/libpython3.13.so", "symlink", "libpython3.13.so.1.0"),
        )
    )
    assert ENVIRONMENT_DOMAIN == "science.environment.v2"
    assert manifest.identity() == v1.digest(
        ENVIRONMENT_DOMAIN,
        {
            "artifacts": [
                ["/science/env/python/bin/python3.13", "file", "sha256:" + "dd" * 32],
                ["/science/env/python/lib/libpython3.13.so", "symlink", "libpython3.13.so.1.0"],
            ]
        },
    )


@pytest.mark.parametrize(
    "rows",
    [
        (("python", "sha256:" + "dd" * 32),),  # the v1 pair shape
        (("science/env/x", "file", "sha256:" + "dd" * 32),),  # not absolute
        (("/science/env/../../outside", "file", "sha256:" + "dd" * 32),),  # not normalized: escapes a snapshot join
        (("/science/env//x", "file", "sha256:" + "dd" * 32),),  # empty component
        (("/science/env/./x", "file", "sha256:" + "dd" * 32),),  # dot component
        (("/science/env/x/", "file", "sha256:" + "dd" * 32),),  # trailing slash
        (("//science/env/x", "file", "sha256:" + "dd" * 32),),  # POSIX double root
        (("/science/env/x", "directory", "sha256:" + "dd" * 32),),  # kind outside the closed set
        (("/science/env/x", "file", "sha256:" + "dd" * 32), ("/science/env/x", "file", "sha256:" + "ee" * 32)),
        (("/science/env/x", "file", ""),),
    ],
)
def test_a_malformed_manifest_row_is_unspellable(rows):
    with pytest.raises(MalformedClosure):
        EnvironmentManifest(artifacts=rows)


@pytest.fixture(scope="module")
def captured() -> CapturedEnvironment:
    return capture_closure()


def test_every_row_is_a_sandbox_path_and_the_plan_covers_exactly_the_rows(captured):
    paths = {path for path, _, _ in captured.manifest.artifacts}
    assert paths == set(captured.plan)
    assert all(path.startswith("/science/env/") or path == captured.loader for path in paths)
    assert not any(str(Path.home()) in path for path in paths)


def test_the_interpreter_its_libraries_and_the_loader_are_rows(captured):
    rows = {path: (kind, content) for path, kind, content in captured.manifest.artifacts}
    assert captured.interpreter.startswith(f"{SANDBOX_PYTHON}/bin/")
    assert rows[captured.interpreter][0] == "file"
    assert rows[captured.loader][0] == "file"
    assert captured.loader.startswith("/")
    assert any(path.startswith(f"{SANDBOX_LIB}/libc.so") for path in rows)
    assert any(path.startswith(f"{SANDBOX_SITE}/snakemake/") for path in rows)
    assert any(path.startswith(f"{SANDBOX_PATH}/") and path.endswith("/beliefs/adapter.py") for path in rows)


def test_the_loader_map_covers_every_loadable_elf_and_names_rows_only(captured):
    rows = {path: (kind, content) for path, kind, content in captured.manifest.artifacts}
    listed = {elf for elf, _, _ in captured.loader_map}
    assert captured.interpreter in listed
    assert all(elf.startswith(f"{SANDBOX_ENV}/") and rows[elf][0] == "file" for elf in listed)
    assert all(resolved in rows for _, _, resolved in captured.loader_map)
    assert all(rows[_terminal(rows, resolved)][0] == "file" for _, _, resolved in captured.loader_map)
    assert any(soname.startswith("libc.so") for _, soname, _ in captured.loader_map)
    # Every mapped ELF is a loader elf too, but a loader elf need
    # not be mapped — a zero-dependency ELF stays a key with an empty map,
    # never silently omitted from loader_elves.
    assert listed <= set(captured.loader_elves)
    assert all(elf.startswith(f"{SANDBOX_ENV}/") and rows[elf][0] == "file" for elf in captured.loader_elves)


def test_the_interpreter_symlink_chain_is_captured_link_by_link(captured):
    rows = {path: (kind, content) for path, kind, content in captured.manifest.artifacts}
    rendered = {path for path, _, _ in captured.rendered}
    venv_python = f"{SANDBOX_VENV}/bin/python"
    if Path(sys.executable).is_symlink() and sys.prefix != sys.base_prefix:
        assert rows[venv_python][0] == "symlink" and venv_python not in rendered
        assert _terminal(rows, venv_python) == captured.interpreter
    else:
        assert venv_python in rendered and venv_python not in rows
    assert rows[captured.interpreter][0] == "file"


def test_every_symlink_row_resolves_to_a_closure_row(captured):
    rows = {path: (kind, content) for path, kind, content in captured.manifest.artifacts}
    for path, (kind, content) in rows.items():
        if kind != "symlink":
            continue
        resolved = (
            content if content.startswith("/") else os.path.normpath(os.path.join(os.path.dirname(path), content))
        )
        assert resolved in rows or any(row.startswith(resolved + "/") for row in rows), (path, content)


def test_the_rendered_venv_and_pth_files_are_functions_of_the_layout(captured):
    rendered = {path: (kind, content) for path, kind, content in captured.rendered}
    assert rendered[f"{SANDBOX_VENV}/pyvenv.cfg"] == (
        "file",
        f"home = {SANDBOX_PYTHON}/bin\ninclude-system-site-packages = false\n",
    )
    version_dir = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    assert rendered[f"{SANDBOX_VENV}/lib/{version_dir}/site-packages"] == ("symlink", SANDBOX_SITE)
    editable_pths = [
        path
        for path, (kind, content) in rendered.items()
        if path.endswith(".pth")
        and kind == "file"
        and all(line.startswith(f"{SANDBOX_PATH}/") for line in content.splitlines() if line)
    ]
    assert editable_pths
    assert not set(rendered) & {path for path, _, _ in captured.manifest.artifacts}


def test_the_manifest_is_the_executing_environment_under_v2(captured):
    assert ENVIRONMENT_DOMAIN == "science.environment.v2"
    assert capture_environment() == captured.manifest
    require_executing_environment(captured.manifest)


def test_elf_interpreter_reads_the_program_interpreter_from_the_header():
    loader = elf_interpreter(Path(os.path.realpath(sys.executable)))
    assert loader.startswith("/") and Path(loader).exists()
    with pytest.raises(ClosureUnsupported):
        elf_interpreter(Path(__file__))


def test_parse_listing_keeps_sonames_and_drops_the_vdso_and_the_loader():
    text = (
        "\tlinux-vdso.so.1 (0x00007f00)\n"
        "\tlibm.so.6 => /usr/lib/libm.so.6 (0x00007f01)\n"
        "\t/lib64/ld-linux-x86-64.so.2 => /usr/lib64/ld-linux-x86-64.so.2 (0x00007f02)\n"
    )
    assert _parse_listing(text) == {"libm.so.6": Path("/usr/lib/libm.so.6")}
    with pytest.raises(ClosureUnsupported):
        _parse_listing("\tlibmissing.so.1 => not found\n")


def test_loader_listing_runs_the_loader_under_an_empty_environment(monkeypatch):
    seen: dict = {}

    def fake_run(argv, **kwargs):
        seen["argv"] = argv
        seen.update(kwargs)
        return subprocess.CompletedProcess(argv, 0, stdout="\tlibm.so.6 => /usr/lib/libm.so.6 (0x1)\n", stderr="")

    monkeypatch.setattr(adapter_module.subprocess, "run", fake_run)
    monkeypatch.setenv("LD_LIBRARY_PATH", "/ambient")
    monkeypatch.setenv("LD_PRELOAD", "/ambient/libx.so")
    assert loader_listing("/lib64/ld.so", Path("/x")) == {"libm.so.6": Path("/usr/lib/libm.so.6")}
    assert seen["env"] == {}
    assert "--library-path" not in seen["argv"]
    assert loader_listing("/lib64/ld.so", Path("/x"), library_path=("/a", "/b")) == {
        "libm.so.6": Path("/usr/lib/libm.so.6")
    }
    assert seen["env"] == {}  # the explicit --library-path never widens into an ambient env
    assert seen["argv"] == ["/lib64/ld.so", "--library-path", "/a:/b", "--list", "/x"]


def test_elf_library_path_expands_origin_against_the_binarys_own_directory(tmp_path):
    """A synthetic ELF64 whose DT_RPATH names `$ORIGIN/../lib`: the walker
    reads it from the dynamic section directly, no loader invocation
    involved, and expands `$ORIGIN` against the file's real location."""
    elf = tmp_path / "synthetic.so"
    phoff, phentsize, phnum = 64, 56, 2
    dyn_offset = phoff + phentsize * phnum
    dyn_size = 16 * 3
    strtab_offset = dyn_offset + dyn_size
    strtab = b"\x00$ORIGIN/../lib\x00"

    header = bytearray(64)
    header[0:4] = b"\x7fELF"
    header[4], header[5], header[6] = 2, 1, 1  # ELFCLASS64, little-endian, EV_CURRENT
    struct.pack_into("<Q", header, 0x20, phoff)
    struct.pack_into("<HH", header, 0x36, phentsize, phnum)

    load_phdr = bytearray(phentsize)
    struct.pack_into("<I", load_phdr, 0, 1)  # PT_LOAD
    struct.pack_into("<Q", load_phdr, 8, 0)  # p_offset
    struct.pack_into("<Q", load_phdr, 16, 0)  # p_vaddr — identity-mapped to file offset
    struct.pack_into("<Q", load_phdr, 32, strtab_offset + len(strtab))  # p_filesz — the whole file

    dynamic_phdr = bytearray(phentsize)
    struct.pack_into("<I", dynamic_phdr, 0, 2)  # PT_DYNAMIC
    struct.pack_into("<Q", dynamic_phdr, 8, dyn_offset)
    struct.pack_into("<Q", dynamic_phdr, 16, dyn_offset)  # vaddr == offset under the identity mapping above
    struct.pack_into("<Q", dynamic_phdr, 32, dyn_size)

    dynamic = bytearray(dyn_size)
    struct.pack_into("<qQ", dynamic, 0, 5, strtab_offset)  # DT_STRTAB
    struct.pack_into("<qQ", dynamic, 16, 15, 1)  # DT_RPATH -> "$ORIGIN/../lib" (past the leading NUL)
    struct.pack_into("<qQ", dynamic, 32, 0, 0)  # DT_NULL

    elf.write_bytes(bytes(header) + bytes(load_phdr) + bytes(dynamic_phdr) + bytes(dynamic) + strtab)
    origin = str(Path(os.path.realpath(elf)).parent)
    assert _elf_library_path(elf) == (f"{origin}/../lib",)


def test_a_nonzero_loader_exit_is_closure_unsupported(monkeypatch):
    def failing_run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 127, stdout="", stderr="cannot list")

    monkeypatch.setattr(adapter_module.subprocess, "run", failing_run)
    with pytest.raises(ClosureUnsupported, match="cannot list"):
        loader_listing("/lib64/ld.so", Path("/x"))


def test_a_loader_that_cannot_be_invoked_is_closure_unsupported_not_oserror(tmp_path):
    with pytest.raises(ClosureUnsupported, match="could not be invoked"):
        loader_listing(str(tmp_path / "no-such-loader"), Path("/x"))


def test_a_failing_host_read_during_the_walk_is_closure_unsupported(monkeypatch):
    def unreadable() -> CapturedEnvironment:
        raise PermissionError("synthetic: a closure file is unreadable")

    monkeypatch.setattr(adapter_module, "_walk_closure", unreadable)
    with pytest.raises(ClosureUnsupported, match="unreadable"):
        capture_closure()


# --- the three refusals, over synthetic closures --------------------------
def _site(tmp_path: Path) -> tuple[_Closure, Path]:
    purelib = tmp_path / "site"
    purelib.mkdir()
    walker = _Closure()
    walker.register(purelib, SANDBOX_SITE)
    return walker, purelib


def test_a_mixed_pth_is_refused(tmp_path):
    walker, purelib = _site(tmp_path)
    tree = tmp_path / "tree"
    tree.mkdir()
    (purelib / "mixed.pth").write_text(f"import os\n{tree}\n")
    with pytest.raises(ClosureUnsupported, match="mixes"):
        walker.add_pth(purelib)


def test_a_pth_path_line_is_followed_under_a_canonical_ordinal_key(tmp_path):
    walker, purelib = _site(tmp_path)
    first, second = tmp_path / "first", tmp_path / "second"
    first.mkdir()
    second.mkdir()
    (first / "mod.py").write_text("X = 1\n")
    (second / "other.py").write_text("Y = 2\n")
    (purelib / "_editable.pth").write_text(f"{first}\n{second}\n")
    walker.add_pth(purelib)
    assert f"{SANDBOX_PATH}/_editable.pth/0/mod.py" in walker.rows
    assert f"{SANDBOX_PATH}/_editable.pth/1/other.py" in walker.rows
    assert walker.rendered[f"{SANDBOX_SITE}/_editable.pth"] == (
        "file",
        f"{SANDBOX_PATH}/_editable.pth/0\n{SANDBOX_PATH}/_editable.pth/1\n",
    )


def test_a_pth_path_line_that_is_not_a_directory_is_refused(tmp_path):
    walker, purelib = _site(tmp_path)
    (purelib / "bad.pth").write_text("relative/dir\n")
    with pytest.raises(ClosureUnsupported):
        walker.add_pth(purelib)


def test_an_import_only_pth_names_a_module_that_must_be_a_closure_member(tmp_path):
    walker, purelib = _site(tmp_path)
    (purelib / "_shim.pth").write_text("import _shim; _shim.install()\n")
    with pytest.raises(ClosureUnsupported, match="not a closure member"):
        walker.add_pth(purelib)
    (purelib / "_shim.py").write_text("def install(): pass\n")
    walker.add_pth(purelib)
    assert walker.rows[f"{SANDBOX_SITE}/_shim.pth"][0] == "file"
    assert walker.rows[f"{SANDBOX_SITE}/_shim.py"][0] == "file"


def test_an_import_pth_may_name_a_module_compiled_into_the_interpreter(tmp_path):
    """coverage >= 7.10's a1_coverage.pth is `import sys; exec(...)`: `sys`
    has no file to carry, so it is no refusal (beliefs-76fe0e)."""
    import sys

    assert "sys" in sys.builtin_module_names
    walker, purelib = _site(tmp_path)
    (purelib / "a1_coverage.pth").write_text("import sys; exec('import os')\n")
    walker.add_pth(purelib)
    assert walker.rows[f"{SANDBOX_SITE}/a1_coverage.pth"][0] == "file"


def test_an_import_pth_may_name_a_stdlib_module_only_when_the_closure_carries_it(tmp_path):
    """A standard-library module is a closure member when the stdlib walk laid
    its file out; one the walk did not carry is still refused."""
    import textwrap

    walker, purelib = _site(tmp_path)
    (purelib / "_wrap.pth").write_text("import textwrap\n")
    with pytest.raises(ClosureUnsupported, match="not a closure member"):
        walker.add_pth(purelib)
    stdlib = Path(textwrap.__file__).resolve().parent
    walker.register(stdlib, "/science/python/lib")
    walker.add(Path(textwrap.__file__).resolve())
    walker.add_pth(purelib)
    assert walker.rows[f"{SANDBOX_SITE}/_wrap.pth"][0] == "file"


def test_a_symlink_escaping_the_closure_is_refused(tmp_path):
    walker, purelib = _site(tmp_path)
    (purelib / "escape").symlink_to("../../outside")
    with pytest.raises(ClosureUnsupported, match="escapes"):
        walker.add(purelib / "escape")
    (purelib / "absolute").symlink_to("/etc/hostname")
    with pytest.raises(ClosureUnsupported, match="escapes"):
        walker.add(purelib / "absolute")


def test_a_symlink_row_captures_its_target_and_a_dangling_link_is_refused(tmp_path):
    walker, purelib = _site(tmp_path)
    (purelib / "real.so.1").write_bytes(b"x")
    (purelib / "real.so").symlink_to("real.so.1")
    walker.add(purelib / "real.so")
    assert walker.rows[f"{SANDBOX_SITE}/real.so"] == ("symlink", "real.so.1")
    assert walker.rows[f"{SANDBOX_SITE}/real.so.1"][0] == "file"
    walker.check_links()
    (purelib / "dangling").symlink_to("missing")
    with pytest.raises(ClosureUnsupported, match="names nothing"):
        walker.add(purelib / "dangling")


def test_tree_exclusions_use_components_relative_to_the_tree_root(tmp_path):
    walker, purelib = _site(tmp_path)
    (purelib / "pkg" / ".git").mkdir(parents=True)
    (purelib / "pkg" / "module.py").write_text("pass\n")
    (purelib / "pkg" / ".git" / "config").write_text("excluded\n")

    walker.add_tree(purelib, excluded=lambda parts: ".git" in parts)

    assert set(walker.rows) == {f"{SANDBOX_SITE}/pkg/module.py"}


def test_a_new_walk_resolves_a_changed_parent_symlink_again(tmp_path):
    root = tmp_path / "root"
    for name in ("first", "second"):
        (root / name).mkdir(parents=True)
        (root / name / "module.py").write_text(name)
    alias = root / "alias"
    alias.symlink_to("first")

    first = _Closure()
    first.register(root, SANDBOX_SITE)
    assert first.add(alias / "module.py") == f"{SANDBOX_SITE}/first/module.py"

    alias.unlink()
    alias.symlink_to("second")
    second = _Closure()
    second.register(root, SANDBOX_SITE)
    assert second.add(alias / "module.py") == f"{SANDBOX_SITE}/second/module.py"


def test_check_links_refuses_a_symlink_row_whose_target_is_no_row(tmp_path):
    walker, _ = _site(tmp_path)
    walker.rows[f"{SANDBOX_SITE}/orphan"] = ("symlink", "../elsewhere")
    with pytest.raises(ClosureUnsupported, match="not a closure row"):
        walker.check_links()


def test_a_relative_link_into_another_root_is_rewritten_to_its_sandbox_path(tmp_path):
    walker, purelib = _site(tmp_path)
    base = tmp_path / "base"
    (base / "lib").mkdir(parents=True)
    (base / "lib" / "libq.so.1").write_bytes(b"q")
    walker.register(base, SANDBOX_PYTHON)
    (purelib / "libq.so").symlink_to("../base/lib/libq.so.1")
    walker.add(purelib / "libq.so")
    assert walker.rows[f"{SANDBOX_SITE}/libq.so"] == ("symlink", f"{SANDBOX_PYTHON}/lib/libq.so.1")
    assert walker.rows[f"{SANDBOX_PYTHON}/lib/libq.so.1"][0] == "file"
    walker.check_links()


def test_a_link_to_a_directory_inside_the_closure_is_a_symlink_row(tmp_path):
    walker, purelib = _site(tmp_path)
    (purelib / "pkg").mkdir()
    (purelib / "pkg" / "__init__.py").write_text("")
    (purelib / "alias").symlink_to("pkg")
    walker.add(purelib / "pkg" / "__init__.py")
    walker.add(purelib / "alias")
    assert walker.rows[f"{SANDBOX_SITE}/alias"] == ("symlink", "pkg")
    walker.check_links()


def test_add_chain_captures_every_link_and_returns_the_terminal(tmp_path):
    walker, purelib = _site(tmp_path)
    (purelib / "python3.13").write_bytes(b"bin")
    (purelib / "python3").symlink_to("python3.13")
    (purelib / "python").symlink_to("python3")
    assert walker.add_chain(purelib / "python") == f"{SANDBOX_SITE}/python3.13"
    assert walker.rows[f"{SANDBOX_SITE}/python"] == ("symlink", "python3")
    assert walker.rows[f"{SANDBOX_SITE}/python3"] == ("symlink", "python3.13")
    assert walker.rows[f"{SANDBOX_SITE}/python3.13"][0] == "file"


def test_a_soname_collision_is_refused(tmp_path):
    walker, purelib = _site(tmp_path)
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    (a / "libz.so.1").write_bytes(b"a")
    (b / "libz.so.1").write_bytes(b"b")
    (purelib / "one.so").write_bytes(LOADABLE_ELF)
    (purelib / "two.so").write_bytes(LOADABLE_ELF)
    listings = {"one.so": {"libz.so.1": a / "libz.so.1"}, "two.so": {"libz.so.1": b / "libz.so.1"}}
    walker.add(purelib / "one.so")
    walker.add(purelib / "two.so")
    with pytest.raises(ClosureUnsupported, match="SONAME"):
        walker.add_native(listing=lambda elf: listings[elf.name])
    single = _Closure()
    single.register(purelib, SANDBOX_SITE)
    single.add(purelib / "one.so")
    single.add_native(listing=lambda elf: listings[elf.name])
    assert single.rows[f"{SANDBOX_LIB}/libz.so.1"][0] == "file"
    assert single.loader_map == [(f"{SANDBOX_SITE}/one.so", "libz.so.1", f"{SANDBOX_LIB}/libz.so.1")]


def test_a_soname_collision_between_two_registered_roots_is_refused(tmp_path):
    walker, purelib = _site(tmp_path)
    base = tmp_path / "base"
    (base / "lib").mkdir(parents=True)
    walker.register(base, SANDBOX_PYTHON)
    (base / "lib" / "libz.so.1").write_bytes(b"base")
    (purelib / "libz.so.1").write_bytes(b"site")
    (purelib / "one.so").write_bytes(LOADABLE_ELF)
    (purelib / "two.so").write_bytes(LOADABLE_ELF)
    listings = {"one.so": {"libz.so.1": base / "lib" / "libz.so.1"}, "two.so": {"libz.so.1": purelib / "libz.so.1"}}
    walker.add(purelib / "one.so")
    walker.add(purelib / "two.so")
    with pytest.raises(ClosureUnsupported, match="SONAME"):
        walker.add_native(listing=lambda elf: listings[elf.name])


def test_two_names_for_one_artifact_are_not_a_soname_collision(tmp_path):
    walker, purelib = _site(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "libz.so.1.3").write_bytes(b"z")
    (outside / "libz.so.1").symlink_to("libz.so.1.3")
    (purelib / "one.so").write_bytes(LOADABLE_ELF)
    (purelib / "two.so").write_bytes(LOADABLE_ELF)
    listings = {"one.so": {"libz.so.1": outside / "libz.so.1"}, "two.so": {"libz.so.1": outside / "libz.so.1.3"}}
    walker.add(purelib / "one.so")
    walker.add(purelib / "two.so")
    walker.add_native(listing=lambda elf: listings[elf.name])
    assert walker.rows[f"{SANDBOX_LIB}/libz.so.1"][0] == "file"


def test_add_native_closes_over_the_libraries_it_adds_and_maps_in_root_targets_to_their_rows(tmp_path):
    walker, purelib = _site(tmp_path)
    (purelib / "ext.so").write_bytes(LOADABLE_ELF)
    (purelib / "libinner.so.1").write_bytes(LOADABLE_ELF)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "libouter.so.1").write_bytes(LOADABLE_ELF)
    listings = {
        "ext.so": {"libinner.so.1": purelib / "libinner.so.1"},
        "libinner.so.1": {"libouter.so.1": outside / "libouter.so.1"},
        "libouter.so.1": {},
    }
    walker.add(purelib / "ext.so")
    walker.add_native(listing=lambda elf: listings[elf.name])
    assert sorted(walker.loader_map) == [
        (f"{SANDBOX_SITE}/ext.so", "libinner.so.1", f"{SANDBOX_SITE}/libinner.so.1"),
        (f"{SANDBOX_SITE}/libinner.so.1", "libouter.so.1", f"{SANDBOX_LIB}/libouter.so.1"),
    ]
    assert walker.rows[f"{SANDBOX_LIB}/libouter.so.1"][0] == "file"
    # libouter.so.1 resolves zero dependencies of its own but is
    # still a loadable ELF under the environment root — a key in
    # loader_elves, even though it never gains a loader_map row.
    assert walker.loader_elves == sorted(
        [f"{SANDBOX_SITE}/ext.so", f"{SANDBOX_SITE}/libinner.so.1", f"{SANDBOX_LIB}/libouter.so.1"]
    )


def test_a_foreign_class_or_machine_elf_is_a_row_but_never_listed_or_mapped(tmp_path):
    """An ELF joins the loader listing and map only when its
    class, data encoding and machine equal the capturing interpreter's own —
    a foreign-architecture file stays an ordinary digest-verified row."""
    walker, purelib = _site(tmp_path)
    (purelib / "wrong-class.so").write_bytes(_synthetic_elf(e_class=_FOREIGN_CLASS))
    (purelib / "wrong-machine.so").write_bytes(_synthetic_elf(e_machine=_FOREIGN_MACHINE))
    walker.add(purelib / "wrong-class.so")
    walker.add(purelib / "wrong-machine.so")

    def never(elf: Path) -> dict[str, Path]:
        raise AssertionError(f"{elf} is off-architecture and must never be listed")

    walker.add_native(listing=never)
    assert walker.rows[f"{SANDBOX_SITE}/wrong-class.so"][0] == "file"
    assert walker.rows[f"{SANDBOX_SITE}/wrong-machine.so"][0] == "file"
    assert walker.loader_map == []
    assert walker.loader_elves == []


# --- the policy-neutral argv --------------------------------------------------
def test_build_argv_preserves_the_historical_spelling_and_confines_snakemake_9_paths():
    minimal = build_argv(
        interpreter="/host/python",
        snakefile="/host/scratch/bundle/code/workflow/Snakefile",
        directory="/host/scratch",
        targets=("outputs/result.txt",),
        config={"alpha": "0.05"},
        log_handler="/host/trace/handler.py",
        cores=1,
        in_process_jobs=False,
        snakemake_version="8.11.4",
    )
    assert minimal == (
        "/host/python",
        "-m",
        "snakemake",
        "--snakefile",
        "/host/scratch/bundle/code/workflow/Snakefile",
        "--cores",
        "1",
        "--directory",
        "/host/scratch",
        "--nolock",
        "--log-handler-script",
        "/host/trace/handler.py",
        "--config",
        "alpha=0.05",
        "--",
        "outputs/result.txt",
    )
    confined = build_argv(
        interpreter="/science/env/venv/bin/python",
        snakefile="/science/bundle/code/workflow/Snakefile",
        directory="/science/out",
        targets=("outputs/result.txt",),
        config={},
        log_handler="/science/out/.trace/handler.py",
        cores=2,
        in_process_jobs=True,
    )
    assert confined[:2] == ("/science/env/venv/bin/python", "-c")
    assert "--force-use-threads" in confined and confined.index("--force-use-threads") == confined.index("--nolock") + 1
    assert not any(part.startswith("/host") for part in confined)
    with pytest.raises(UnsafeInvocation):
        build_argv(
            interpreter="/p",
            snakefile="/s",
            directory="/d",
            targets=("--all",),
            config={},
            log_handler="/h",
            cores=1,
            in_process_jobs=False,
        )


# --- single-walk churn: hashed headers, pruned trees, RECORD rows, root matching ----
class _FakeDistribution:
    """A distribution double: a name, a RECORD, and `locate_file` joining onto
    its base as `importlib.metadata.PathDistribution` does."""

    def __init__(self, base: Path, record: str, name: str = "fake") -> None:
        self._base = base
        self._record = record
        self.metadata = {"Name": name}

    def read_text(self, filename: str) -> str | None:
        return self._record if filename == "RECORD" else None

    def locate_file(self, path) -> Path:
        return self._base / path


def _record(*entries: str) -> str:
    return "".join(f"{entry},sha256:{'0' * 43},1\n" for entry in entries)


def test_elves_reuses_hashed_headers_across_add_records_and_native_libs_without_reopening(tmp_path, monkeypatch):
    import importlib.metadata

    site = tmp_path / "site"
    site.mkdir()
    walker = _Closure()
    walker.register(site, SANDBOX_SITE)
    walker.native_arch = (_NATIVE_CLASS, _NATIVE_DATA, _NATIVE_MACHINE)
    (site / "mod.py").write_bytes(b"X = 1\n")
    (site / "direct.so").write_bytes(LOADABLE_ELF)
    walker.add(site / "mod.py")
    walker.add(site / "direct.so")

    flipped = 2 if _NATIVE_DATA == 1 else 1
    flipped_endian = ">" if flipped == 2 else "<"
    foreign_endian = (
        b"\x7fELF"
        + bytes([_NATIVE_CLASS, flipped, 1])
        + bytes(9)
        + struct.pack("<H", 3)
        + struct.pack(f"{flipped_endian}H", _NATIVE_MACHINE + 1)
    )
    (site / "rec_native.so").write_bytes(LOADABLE_ELF)
    (site / "rec_foreign_endian.so").write_bytes(foreign_endian)
    (site / "short17.bin").write_bytes(LOADABLE_ELF[:17])
    dist = _FakeDistribution(site, _record("rec_native.so", "rec_foreign_endian.so", "short17.bin"))
    monkeypatch.setattr(importlib.metadata, "distributions", lambda: (dist,))
    walker.add_records()

    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "libext.so.1").write_bytes(LOADABLE_ELF)
    walker.add_native(listing=lambda elf: {"libext.so.1": outside / "libext.so.1"} if elf.name == "direct.so" else {})

    def reopened(*_args, **_kwargs):
        raise AssertionError("reopened already-hashed file")

    monkeypatch.setattr(adapter_module, "_is_loadable_elf", reopened)
    monkeypatch.setattr(adapter_module, "_elf_architecture", reopened)
    assert [sandbox for sandbox, _ in walker.elves()] == [
        f"{SANDBOX_LIB}/libext.so.1",
        f"{SANDBOX_SITE}/direct.so",
        f"{SANDBOX_SITE}/rec_native.so",
    ]
    monkeypatch.undo()

    # A file row set directly, never hashed by the walker, is still classified from disk.
    manual_path = site / "manual.so"
    manual_path.write_bytes(LOADABLE_ELF)
    walker.rows[f"{SANDBOX_SITE}/manual.so"] = ("file", "sha256:" + "00" * 32)
    walker.plan[f"{SANDBOX_SITE}/manual.so"] = manual_path
    assert f"{SANDBOX_SITE}/manual.so" in [sandbox for sandbox, _ in walker.elves()]

    # A 19-byte loadable prefix passes the 18-byte predicate and fails the
    # architecture read exactly as the disk read and the probe do.
    short_site = tmp_path / "short19_site"
    short_site.mkdir()
    walker19 = _Closure()
    walker19.register(short_site, SANDBOX_SITE)
    walker19.native_arch = (_NATIVE_CLASS, _NATIVE_DATA, _NATIVE_MACHINE)
    (short_site / "short19.bin").write_bytes(LOADABLE_ELF[:19])
    walker19.add(short_site / "short19.bin")
    with pytest.raises(struct.error):
        walker19.elves()


def test_add_tree_keeps_symlinked_dirs_as_links_prunes_known_exclusions_and_preserves_custom_predicates(
    tmp_path, monkeypatch
):
    walker, site = _site(tmp_path)
    (site / "real_dir").mkdir()
    (site / "real_dir" / "inside.py").write_bytes(b"X = 1\n")
    (site / "dir_link").symlink_to("real_dir")
    (site / "top.pyc").write_bytes(b"compiled")
    (site / "dir.pyc").mkdir()
    (site / "dir.pyc" / "inner.py").write_bytes(b"X = 1\n")
    (site / "site-packages" / "pkg").mkdir(parents=True)
    (site / "site-packages" / "pkg" / "skip.py").write_bytes(b"X = 1\n")
    (site / "__pycache__").mkdir()
    (site / "__pycache__" / "skip.cpython-313.pyc").write_bytes(b"compiled")

    real_scandir = os.scandir
    scanned: set[str] = set()

    def recording(path=".", *args, **kwargs):
        scanned.add(os.path.realpath(path))
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", recording)
    walker.add_tree(site, excluded=adapter_module._stdlib_excluded)
    monkeypatch.undo()
    assert {
        os.path.realpath(site),
        os.path.realpath(site / "real_dir"),
        os.path.realpath(site / "dir.pyc"),
    } <= scanned
    assert os.path.realpath(site / "site-packages") not in scanned
    assert os.path.realpath(site / "__pycache__") not in scanned
    assert f"{SANDBOX_SITE}/top.pyc" not in walker.rows
    assert f"{SANDBOX_SITE}/dir.pyc/inner.py" in walker.rows
    assert walker.rows[f"{SANDBOX_SITE}/dir_link"] == ("symlink", "real_dir")
    assert f"{SANDBOX_SITE}/dir_link/inside.py" not in walker.rows
    assert f"{SANDBOX_SITE}/real_dir/inside.py" in walker.rows
    assert not any("site-packages" in row or "__pycache__" in row for row in walker.rows)

    # A caller's own predicate is not monotone over prefixes: excluding the
    # directory `pkg` itself must not prune what lies beneath it.
    site2 = tmp_path / "site2"
    (site2 / "pkg" / "sub").mkdir(parents=True)
    (site2 / "pkg" / "sub" / "keep.py").write_bytes(b"X = 1\n")
    walker2 = _Closure()
    walker2.register(site2, SANDBOX_SITE)
    walker2.add_tree(site2, excluded=lambda parts: parts == ("pkg",))
    assert f"{SANDBOX_SITE}/pkg/sub/keep.py" in walker2.rows

    # An unreadable subdirectory fails the walk closed rather than vanishing from it.
    locked = os.path.realpath(site2 / "pkg")

    def refusing(path=".", *args, **kwargs):
        if os.path.realpath(path) == locked:
            raise PermissionError("locked subdir")
        return real_scandir(path, *args, **kwargs)

    monkeypatch.setattr(os, "scandir", refusing)
    walker3 = _Closure()
    walker3.register(site2, SANDBOX_SITE)
    with pytest.raises(PermissionError, match="locked subdir"):
        walker3.add_tree(site2, excluded=adapter_module._stdlib_excluded)


def test_add_records_resolves_symlinked_parents_relative_entries_pth_edges_and_refusals(tmp_path, monkeypatch):
    import importlib.metadata

    real_venv = tmp_path / "real_venv"
    (real_venv / "bin").mkdir(parents=True)
    (real_venv / "bin" / "tool").write_bytes(b"#!/bin/sh\n")
    real_site = real_venv / "lib" / "site-packages"
    (real_site / "pkg").mkdir(parents=True)
    (real_site / "pkg" / "mod.py").write_bytes(b"X = 1\n")
    (real_site / "pkg" / "link.py").symlink_to("mod.py")
    (real_site / ".pth").write_bytes(b"")
    alias_site = tmp_path / "alias_site"
    alias_site.symlink_to(real_site)
    alias_venv = tmp_path / "alias_venv"
    alias_venv.symlink_to(real_venv)

    walker = _Closure()
    walker.register(real_venv, SANDBOX_VENV)
    walker.register(real_site, SANDBOX_SITE)
    dist_leaf = _FakeDistribution(
        alias_site,
        _record("pkg/mod.py", "pkg/link.py", ".pth", "ignored.pth") + "pkg/__pycache__/mod.cpython-313.pyc,,\n",
        name="leaf",
    )
    dist_rel = _FakeDistribution(alias_venv / "lib" / "site-packages", _record("../../bin/tool"), name="rel")
    monkeypatch.setattr(importlib.metadata, "distributions", lambda: (dist_leaf, dist_rel))
    walker.add_records()
    assert walker.rows[f"{SANDBOX_SITE}/pkg/mod.py"][0] == "file"
    assert walker.rows[f"{SANDBOX_SITE}/pkg/link.py"] == ("symlink", "mod.py")
    assert walker.rows[f"{SANDBOX_SITE}/.pth"][0] == "file"
    assert walker.rows[f"{SANDBOX_VENV}/bin/tool"][0] == "file"
    assert walker.plan[f"{SANDBOX_VENV}/bin/tool"] == Path(os.path.realpath(real_venv)) / "bin" / "tool"
    assert f"{SANDBOX_SITE}/ignored.pth" not in walker.rows
    assert not any(row.endswith(".pyc") for row in walker.rows)

    # `..` is resolved lexically before any parent symlink, as `locate_file`
    # then `normpath` does: through the leaf link it leaves the venv entirely.
    crossing = _FakeDistribution(alias_site, _record("../../bin/tool"), name="crossing")
    monkeypatch.setattr(importlib.metadata, "distributions", lambda: (crossing,))
    with pytest.raises(MalformedClosure, match=r"RECORD lists \.\./\.\./bin/tool and no such file exists"):
        _registered(real_venv, real_site).add_records()

    for case in ("absent", "directory", "loop"):
        site = tmp_path / f"refusal_{case}"
        site.mkdir()
        if case == "directory":
            (site / "a" / "missing.py").mkdir(parents=True)
        elif case == "loop":
            (site / "a").symlink_to("a")
        refusing = _Closure()
        refusing.register(site, SANDBOX_SITE)
        missing = _FakeDistribution(site, _record("a/missing.py"), name=case)
        monkeypatch.setattr(importlib.metadata, "distributions", lambda missing=missing: (missing,))
        with pytest.raises(MalformedClosure, match=r"RECORD lists a/missing\.py and no such file exists"):
            refusing.add_records()


def _registered(real_venv: Path, real_site: Path) -> _Closure:
    walker = _Closure()
    walker.register(real_venv, SANDBOX_VENV)
    walker.register(real_site, SANDBOX_SITE)
    return walker


def test_root_matching_handles_double_slashes_and_walks_observe_live_mutations(tmp_path):
    walker, purelib = _site(tmp_path)
    doubled = Path(f"//{purelib.as_posix().lstrip('/')}/mod.py")
    assert walker.root_of(doubled) == (Path(os.path.realpath(purelib)), SANDBOX_SITE)
    assert walker.sandbox_of(doubled) == f"{SANDBOX_SITE}/mod.py"
    assert walker.root_of(Path(os.path.realpath(purelib))) == (Path(os.path.realpath(purelib)), SANDBOX_SITE)
    assert walker.sandbox_of(Path(os.path.realpath(purelib))) == f"{SANDBOX_SITE}/."
    assert walker.root_of(tmp_path / "sitex" / "mod.py") is None

    (purelib / "mod.py").write_bytes(b"X = 1\n")
    first, _ = _site_walker(purelib)
    first.add(purelib / "mod.py")
    (purelib / "mod.py").write_bytes(b"X = 2\n")
    second, _ = _site_walker(purelib)
    second.add(purelib / "mod.py")
    one, two = first.rows[f"{SANDBOX_SITE}/mod.py"], second.rows[f"{SANDBOX_SITE}/mod.py"]
    assert one[0] == two[0] == "file" and one[1].startswith("sha256:") and one != two


def _site_walker(purelib: Path) -> tuple[_Closure, Path]:
    walker = _Closure()
    walker.register(purelib, SANDBOX_SITE)
    return walker, purelib


def test_a_record_entry_with_a_nul_byte_is_a_malformed_closure_not_a_raw_value_error(tmp_path, monkeypatch):
    """`Path.is_file()` read an unencodable entry as absent, so the walk refused it
    as `MalformedClosure`; the walk's own path reads must refuse it the same way."""
    import importlib.metadata

    walker, site = _site(tmp_path)
    dist = _FakeDistribution(site, _record("a/bad\x00name.py"), name="nul")
    monkeypatch.setattr(importlib.metadata, "distributions", lambda: (dist,))
    with pytest.raises(MalformedClosure, match="no such file exists"):
        walker.add_records()


# --- selected workflow venv capture ------------------------------------------
def _write_dist(
    site: Path,
    *,
    name: str,
    version: str,
    files: dict[str, bytes],
    extra_record_entries: tuple[str, ...] = (),
) -> Path:
    dist_slug = name.replace("-", "_")
    info = site / f"{dist_slug}-{version}.dist-info"
    info.mkdir(parents=True, exist_ok=True)
    record_entries: list[str] = []
    for rel, content in files.items():
        target = Path(os.path.normpath(os.path.join(site, rel)))
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
        record_entries.append(rel)
    metadata_rel = f"{info.name}/METADATA"
    (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
    record_entries.append(metadata_rel)
    record_entries.extend(extra_record_entries)
    record_entries.append(f"{info.name}/RECORD")
    (info / "RECORD").write_text("".join(f"{entry},,\n" for entry in record_entries), encoding="utf-8")
    return info


def _make_selected_venv(
    root: Path,
    *,
    snakemake_version: str | None = "9.27.2",
    include_system_site: str | None = "false",
    home: Path | None = None,
    python_target: Path | None = None,
    extra_dists: dict[str, tuple[str, dict[str, bytes]]] | None = None,
) -> tuple[Path, Path]:
    real_exe = Path(os.path.realpath(sys.executable))
    real_home = real_exe.parent if home is None else home
    version_dir = f"python{sys.version_info[0]}.{sys.version_info[1]}"
    (root / "bin").mkdir(parents=True, exist_ok=True)
    site = root / "lib" / version_dir / "site-packages"
    site.mkdir(parents=True, exist_ok=True)
    cfg_lines = [
        f"home = {real_home}",
        "implementation = CPython",
        f"version_info = {sys.version_info[0]}.{sys.version_info[1]}",
    ]
    if include_system_site is not None:
        cfg_lines.append(f"include-system-site-packages = {include_system_site}")
    (root / "pyvenv.cfg").write_text("\n".join(cfg_lines) + "\n", encoding="utf-8")
    (root / "bin" / "python").symlink_to(real_exe if python_target is None else python_target)
    if snakemake_version is not None:
        _write_dist(
            site,
            name="snakemake",
            version=snakemake_version,
            files={
                "snakemake/__init__.py": f"__version__ = {snakemake_version!r}\n".encode(),
                "../../../bin/snakemake": f"#!{root}/bin/python\nimport sys\n".encode(),
            },
        )
    for dist_name, (dist_ver, dist_files) in (extra_dists or {}).items():
        _write_dist(site, name=dist_name, version=dist_ver, files=dist_files)
    return root, site


def test_selected_snakemake_9_venv_can_be_captured(tmp_path):
    venv, _ = _make_selected_venv(tmp_path / "wf-venv", snakemake_version="9.27.2")

    captured = capture_closure(workflow_venv=venv)

    assert any(path.endswith("/snakemake-9.27.2.dist-info/METADATA") for path, _, _ in captured.manifest.artifacts)


def test_selected_snakemake_8_venv_is_admitted_only_for_replay(tmp_path):
    venv, _ = _make_selected_venv(tmp_path / "wf-venv", snakemake_version="8.11.4")

    with pytest.raises(ClosureUnsupported, match="8.11.4"):
        capture_closure(workflow_venv=venv)
    captured = capture_closure(workflow_venv=venv, replay=True)

    assert any(path.endswith("/snakemake-8.11.4.dist-info/METADATA") for path, _, _ in captured.manifest.artifacts)


def test_selected_snakemake_metadata_must_be_in_the_capture_inventory(tmp_path):
    venv, site = _make_selected_venv(tmp_path / "wf-venv")
    record = site / "snakemake-9.27.2.dist-info/RECORD"
    rows = record.read_text().splitlines(keepends=True)
    record.write_text("".join(row for row in rows if not row.startswith("snakemake-9.27.2.dist-info/METADATA,")))

    with pytest.raises(ClosureUnsupported, match="Snakemake METADATA is not covered by the closure"):
        capture_closure(workflow_venv=venv)


def test_selected_snakemake_metadata_must_match_its_measured_bytes(tmp_path, monkeypatch):
    venv, site = _make_selected_venv(tmp_path / "wf-venv")
    metadata = site / "snakemake-9.27.2.dist-info/METADATA"
    read_bytes = Path.read_bytes
    observed = False

    def read(path: Path) -> bytes:
        nonlocal observed
        raw = read_bytes(path)
        if path != metadata:
            return raw
        if observed:
            return raw + b"\nchanged during capture\n"
        observed = True
        return raw

    monkeypatch.setattr(Path, "read_bytes", read)
    with pytest.raises(ClosureUnsupported, match="Snakemake METADATA changed during closure capture"):
        capture_closure(workflow_venv=venv)


def test_selected_snakemake_version_can_be_read_through_captured_links(tmp_path):
    venv, site = _make_selected_venv(tmp_path / "wf-venv")
    metadata = site / "snakemake-9.27.2.dist-info/METADATA"
    source = metadata.with_name("engine-metadata")
    metadata.rename(source)
    metadata.symlink_to(source.name)

    captured = capture_closure(workflow_venv=venv)

    assert captured.snakemake_version == "9.27.2"


def test_snakemake_requires_filesystem_metadata(tmp_path, monkeypatch):
    import importlib.metadata

    walker, site = _site_walker(tmp_path)
    (site / "engine.py").write_text("PASS = True\n")
    dist = _FakeDistribution(site, _record("engine.py"), name="snakemake")
    monkeypatch.setattr(importlib.metadata, "distributions", lambda: (dist,))

    with pytest.raises(ClosureUnsupported, match="Snakemake has no filesystem metadata path"):
        walker.add_records()


def test_selected_snakemake_requires_a_measured_version_header(tmp_path):
    venv, site = _make_selected_venv(tmp_path / "wf-venv")
    metadata = site / "snakemake-9.27.2.dist-info/METADATA"
    metadata.write_text("Metadata-Version: 2.1\nName: snakemake\n")

    with pytest.raises(ClosureUnsupported, match="captured Snakemake METADATA is missing its name or version"):
        capture_closure(workflow_venv=venv)


def test_selected_venv_captures_only_selected_distributions_and_sensitive_to_console_script(tmp_path, captured):
    venv, _site_dir = _make_selected_venv(
        tmp_path / "wf-venv",
        extra_dists={"workflow-only-pkg": ("1.2.3", {"workflow_only_pkg/__init__.py": b"ANSWER = 42\n"})},
    )
    selected = capture_closure(workflow_venv=venv)
    rows = {path: (kind, content) for path, kind, content in selected.manifest.artifacts}

    # Selected-only membership: workflow package + snakemake are present, client sentinel (beliefs) is absent.
    assert f"{SANDBOX_SITE}/workflow_only_pkg/__init__.py" in rows
    assert f"{SANDBOX_SITE}/snakemake/__init__.py" in rows
    assert f"{SANDBOX_VENV}/bin/snakemake" in rows
    assert not any("beliefs" in path for path in rows)
    assert not any(path.startswith(f"{SANDBOX_PATH}/") for path in rows)
    assert not any(path.startswith(f"{SANDBOX_PATH}/") for path, _, _ in selected.rendered)

    # Default self-capture keeps its existing manifest (with beliefs present).
    assert capture_closure().manifest == captured.manifest
    assert any(path.endswith("/beliefs/adapter.py") for path, _, _ in captured.manifest.artifacts)

    # Loader map and sandbox interpreter layout match the shared base contract.
    assert selected.interpreter == captured.interpreter
    assert selected.loader == captured.loader
    assert selected.interpreter in {elf for elf, _, _ in selected.loader_map}
    assert rows[f"{SANDBOX_VENV}/bin/python"][0] == "symlink"
    assert _terminal(rows, f"{SANDBOX_VENV}/bin/python") == selected.interpreter

    # Modifying a RECORD-listed console script changes the selected manifest identity.
    before_id = selected.manifest.identity()
    script = venv / "bin" / "snakemake"
    script.write_bytes(script.read_bytes() + b"# mutated\n")
    after = capture_closure(workflow_venv=venv)
    assert after.manifest.identity() != before_id


def test_selected_venv_admits_uv_virtualenv_bootstrap_pair_without_executing_it(tmp_path):
    venv, site = _make_selected_venv(tmp_path / "wf-venv")
    marker = tmp_path / "executed.marker"
    (site / "_virtualenv.pth").write_text("# uv bootstrap\n\nimport _virtualenv\n", encoding="utf-8")
    (site / "_virtualenv.py").write_text(
        f"import pathlib\npathlib.Path({str(marker)!r}).write_text('RAN')\nraise SystemExit(99)\n",
        encoding="utf-8",
    )
    selected = capture_closure(workflow_venv=venv)
    rows = {path: (kind, content) for path, kind, content in selected.manifest.artifacts}
    assert not marker.exists()
    assert rows[f"{SANDBOX_SITE}/_virtualenv.pth"][0] == "file"
    assert rows[f"{SANDBOX_SITE}/_virtualenv.py"][0] == "file"

    before_id = selected.manifest.identity()
    (site / "_virtualenv.py").write_text("# changed\n", encoding="utf-8")
    assert capture_closure(workflow_venv=venv).manifest.identity() != before_id


def test_selected_venv_admits_inert_comment_only_pth(tmp_path):
    venv, site = _make_selected_venv(tmp_path / "wf-venv")
    (site / "inert.pth").write_text("# comment only\n\n   \n", encoding="utf-8")
    selected = capture_closure(workflow_venv=venv)
    rows = {path: (kind, content) for path, kind, content in selected.manifest.artifacts}
    assert rows[f"{SANDBOX_SITE}/inert.pth"][0] == "file"


@pytest.mark.parametrize(
    "case",
    [
        "missing_bootstrap_module",
        "symlink_bootstrap_module",
        "editable_path_line",
        "extra_import_in_virtualenv_pth",
        "other_import_pth",
        "system_site_packages",
        "omitted_system_site_packages",
        "wrong_base_home",
        "wrong_python_target",
        "missing_pyvenv_cfg",
        "missing_snakemake",
        "wrong_snakemake_version",
        "duplicate_snakemake",
        "sitecustomize",
        "symlinked_venv_root",
    ],
)
def test_selected_venv_refuses_unsupported_layouts_and_startup_files(tmp_path, case):
    venv_dir = tmp_path / "wf-venv"
    if case == "system_site_packages":
        _make_selected_venv(venv_dir, include_system_site="true")
    elif case == "omitted_system_site_packages":
        _make_selected_venv(venv_dir, include_system_site=None)
    elif case == "wrong_base_home":
        other_bin = tmp_path / "other-base" / "bin"
        other_bin.mkdir(parents=True)
        _make_selected_venv(venv_dir, home=other_bin)
    elif case == "wrong_python_target":
        fake_py = tmp_path / "other-python"
        fake_py.write_bytes(b"not-the-base")
        _make_selected_venv(venv_dir, python_target=fake_py)
    elif case == "missing_snakemake":
        _make_selected_venv(venv_dir, snakemake_version=None)
    elif case == "wrong_snakemake_version":
        _make_selected_venv(venv_dir, snakemake_version="8.12.0")
    else:
        _, site = _make_selected_venv(venv_dir)
        if case == "missing_bootstrap_module":
            (site / "_virtualenv.pth").write_text("import _virtualenv\n", encoding="utf-8")
        elif case == "symlink_bootstrap_module":
            (site / "_virtualenv.pth").write_text("import _virtualenv\n", encoding="utf-8")
            (site / "real_v.py").write_text("# target\n", encoding="utf-8")
            (site / "_virtualenv.py").symlink_to("real_v.py")
        elif case == "editable_path_line":
            editable = tmp_path / "editable-src"
            editable.mkdir()
            (site / "_editable.pth").write_text(f"{editable}\n", encoding="utf-8")
        elif case == "extra_import_in_virtualenv_pth":
            (site / "_virtualenv.pth").write_text("import _virtualenv; import os\n", encoding="utf-8")
            (site / "_virtualenv.py").write_text("# ok\n", encoding="utf-8")
        elif case == "other_import_pth":
            (site / "other.pth").write_text("import sys\n", encoding="utf-8")
        elif case == "missing_pyvenv_cfg":
            (venv_dir / "pyvenv.cfg").unlink()
        elif case == "duplicate_snakemake":
            _write_dist(
                site,
                name="Snakemake",
                version="8.11.4",
                files={"snakemake_dup.py": b"X = 1\n"},
            )
        elif case == "sitecustomize":
            (site / "sitecustomize.py").write_text("raise SystemExit(1)\n", encoding="utf-8")
        elif case == "symlinked_venv_root":
            link = tmp_path / "venv-link"
            link.symlink_to(venv_dir, target_is_directory=True)
            venv_dir = link

    match = "selected venv does not install snakemake" if case == "missing_snakemake" else None
    with pytest.raises(ClosureUnsupported, match=match):
        capture_closure(workflow_venv=venv_dir)


def test_selected_venv_refuses_out_of_root_and_similarly_named_sibling_record_entries(tmp_path):
    sibling = tmp_path / "wf-venv-sibling"
    sibling.mkdir()
    (sibling / "secret.py").write_text("SECRET = 1\n", encoding="utf-8")

    venv_escape, site_escape = _make_selected_venv(tmp_path / "wf-venv")
    _write_dist(
        site_escape,
        name="escape-pkg",
        version="1.0",
        files={},
        extra_record_entries=("../../../../wf-venv-sibling/secret.py",),
    )
    with pytest.raises(ClosureUnsupported):
        capture_closure(workflow_venv=venv_escape)

    venv_link, site_link = _make_selected_venv(tmp_path / "wf-venv-link")
    (site_link / "linked.py").symlink_to(sibling / "secret.py")
    _write_dist(
        site_link,
        name="link-pkg",
        version="1.0",
        files={},
        extra_record_entries=("linked.py",),
    )
    with pytest.raises(ClosureUnsupported):
        capture_closure(workflow_venv=venv_link)


def test_selected_venv_native_allowlist_admits_bundled_origin_and_refuses_out_of_root_and_sibling(
    tmp_path, monkeypatch
):
    venv, site = _make_selected_venv(tmp_path / "wf-venv")
    (site / "pkg.libs").mkdir()
    bundled = site / "pkg.libs" / "libbundled.so.1"
    bundled.write_bytes(LOADABLE_ELF)
    _write_dist(
        site,
        name="native-pkg",
        version="1.0",
        files={
            "native_pkg/ext.so": LOADABLE_ELF,
            "pkg.libs/libbundled.so.1": LOADABLE_ELF,
        },
    )
    real_listing = adapter_module.loader_listing

    # 1. Bundled $ORIGIN library inside venv is admitted and mapped under SANDBOX_SITE.
    def listing_bundled(loader: str, path: Path, library_path: tuple[str, ...] = ()) -> dict[str, Path]:
        if path.name == "ext.so":
            return {"libbundled.so.1": bundled}
        if path.name == "libbundled.so.1":
            return {}
        return real_listing(loader, path, library_path=library_path)

    monkeypatch.setattr(adapter_module, "loader_listing", listing_bundled)
    selected = capture_closure(workflow_venv=venv)
    assert (f"{SANDBOX_SITE}/native_pkg/ext.so", "libbundled.so.1", f"{SANDBOX_SITE}/pkg.libs/libbundled.so.1") in (
        selected.loader_map
    )

    # 2. Out-of-root RUNPATH target is refused with ClosureUnsupported.
    outside = tmp_path / "runpath-evil"
    outside.mkdir()
    evil_so = outside / "libevil.so.1"
    evil_so.write_bytes(LOADABLE_ELF)

    def listing_out_of_root(loader: str, path: Path, library_path: tuple[str, ...] = ()) -> dict[str, Path]:
        if path.name == "ext.so":
            return {"libevil.so.1": evil_so}
        return real_listing(loader, path, library_path=library_path)

    monkeypatch.setattr(adapter_module, "loader_listing", listing_out_of_root)
    with pytest.raises(ClosureUnsupported, match="outside allowed"):
        capture_closure(workflow_venv=venv)

    # 3. Transitive dependency resolving into a similarly named sibling directory is refused.
    sibling = tmp_path / "wf-venv-sibling"
    sibling.mkdir()
    sibling_so = sibling / "libsib.so.1"
    sibling_so.write_bytes(LOADABLE_ELF)

    def listing_sibling_transitive(loader: str, path: Path, library_path: tuple[str, ...] = ()) -> dict[str, Path]:
        if path.name == "ext.so":
            return {"libbundled.so.1": bundled}
        if path.name == "libbundled.so.1":
            return {"libsib.so.1": sibling_so}
        return real_listing(loader, path, library_path=library_path)

    monkeypatch.setattr(adapter_module, "loader_listing", listing_sibling_transitive)
    with pytest.raises(ClosureUnsupported, match="outside allowed"):
        capture_closure(workflow_venv=venv)

    # 4. Symlink inside venv pointing to sibling native library is refused.
    link_so = site / "pkg.libs" / "liblink.so.1"
    link_so.symlink_to(sibling_so)

    def listing_symlink_to_sibling(loader: str, path: Path, library_path: tuple[str, ...] = ()) -> dict[str, Path]:
        if path.name == "ext.so":
            return {"liblink.so.1": link_so}
        return real_listing(loader, path, library_path=library_path)

    monkeypatch.setattr(adapter_module, "loader_listing", listing_symlink_to_sibling)
    with pytest.raises(ClosureUnsupported, match="outside allowed"):
        capture_closure(workflow_venv=venv)

    # 5. SONAME collision and unresolved dependency in selected venv are refused.
    (site / "pkg.libs" / "libdup.so.1").write_bytes(LOADABLE_ELF)
    (site / "other.libs").mkdir()
    (site / "other.libs" / "libdup.so.1").write_bytes(LOADABLE_ELF)

    def listing_collision(loader: str, path: Path, library_path: tuple[str, ...] = ()) -> dict[str, Path]:
        if path.name == "ext.so":
            return {"libbundled.so.1": bundled, "libdup.so.1": site / "pkg.libs" / "libdup.so.1"}
        if path.name == "libbundled.so.1":
            return {"libdup.so.1": site / "other.libs" / "libdup.so.1"}
        return real_listing(loader, path, library_path=library_path)

    monkeypatch.setattr(adapter_module, "loader_listing", listing_collision)
    with pytest.raises(ClosureUnsupported, match="SONAME"):
        capture_closure(workflow_venv=venv)

    def listing_unresolved(loader: str, path: Path, library_path: tuple[str, ...] = ()) -> dict[str, Path]:
        if path.name == "ext.so":
            raise ClosureUnsupported("libmissing.so.1 does not resolve on this host")
        return real_listing(loader, path, library_path=library_path)

    monkeypatch.setattr(adapter_module, "loader_listing", listing_unresolved)
    with pytest.raises(ClosureUnsupported, match="does not resolve"):
        capture_closure(workflow_venv=venv)


def test_parse_listing_accepts_sole_statically_linked_and_rejects_mixed():
    from beliefs.adapter import _parse_listing

    assert _parse_listing("\tstatically linked\n") == {}
    with pytest.raises(ClosureUnsupported, match="unparseable loader line"):
        _parse_listing("\tstatically linked\n\tgarbage line\n")


@pytest.mark.parametrize("meta_name", ["METADATA", "RECORD", "direct_url.json"])
def test_selected_venv_refuses_out_of_root_dist_info_metadata_symlinks(tmp_path, meta_name):
    venv, site = _make_selected_venv(
        tmp_path / "venv", extra_dists={"demo_pkg": ("1.0.0", {"demo_pkg/__init__.py": b"X = 1\n"})}
    )
    dist_info = site / "demo_pkg-1.0.0.dist-info"
    outside = tmp_path / "outside-meta"
    outside.mkdir()
    outside_file = outside / meta_name
    target = dist_info / meta_name
    if target.exists():
        outside_file.write_bytes(target.read_bytes())
        target.unlink()
    else:
        outside_file.write_text('{"url": "https://example.invalid/demo.whl"}\n')
    target.symlink_to(outside_file)
    with pytest.raises(ClosureUnsupported, match="escapes|outside|symlink"):
        capture_closure(workflow_venv=venv)


@pytest.mark.parametrize(
    "case",
    [
        "invalid_utf8_record",
        "invalid_utf8_metadata",
        "invalid_utf8_direct_url",
        "oversized_csv_record",
        "unterminated_quote_record",
    ],
)
def test_selected_venv_refuses_malformed_utf8_and_csv_metadata(tmp_path, case):
    import csv

    venv, site = _make_selected_venv(
        tmp_path / "venv", extra_dists={"demo_pkg": ("1.0.0", {"demo_pkg/__init__.py": b"X = 1\n"})}
    )
    dist_info = site / "demo_pkg-1.0.0.dist-info"
    if case == "invalid_utf8_record":
        (dist_info / "RECORD").write_bytes(b"\xff\xfe\xfd")
    elif case == "invalid_utf8_metadata":
        (dist_info / "METADATA").write_bytes(b"\xff\xfe\xfd")
    elif case == "invalid_utf8_direct_url":
        (dist_info / "direct_url.json").write_bytes(b"\xff\xfe\xfd")
    elif case == "oversized_csv_record":
        (dist_info / "RECORD").write_bytes((b"a" * (csv.field_size_limit() + 1)) + b",,\n")
    elif case == "unterminated_quote_record":
        (dist_info / "RECORD").write_text(
            f'{dist_info.name}/METADATA,"sha256=abc,10\ndemo_pkg/__init__.py,,\n{dist_info.name}/RECORD,,\n',
            encoding="utf-8",
        )

    with pytest.raises(ClosureUnsupported):
        capture_closure(workflow_venv=venv)


def test_selected_venv_preserves_valid_quoted_csv_record_entries(tmp_path):
    venv, site = _make_selected_venv(
        tmp_path / "venv",
        extra_dists={"quoted_pkg": ("1.0.0", {"quoted_pkg/__init__.py": b"OK = True\n"})},
    )
    quoted_file = site / "quoted_pkg" / "a,b.py"
    quoted_file.write_text("VAL = 1\n", encoding="utf-8")
    dist_info = site / "quoted_pkg-1.0.0.dist-info"
    (dist_info / "RECORD").write_text(
        f'quoted_pkg/__init__.py,,\n"quoted_pkg/a,b.py",,\n{dist_info.name}/METADATA,,\n{dist_info.name}/RECORD,,\n',
        encoding="utf-8",
    )
    selected = capture_closure(workflow_venv=venv)
    rows = {path for path, _, _ in selected.manifest.artifacts}
    assert f"{SANDBOX_SITE}/quoted_pkg/__init__.py" in rows
    assert f"{SANDBOX_SITE}/quoted_pkg/a,b.py" in rows


def test_parse_listing_preserves_paths_containing_spaces():
    text = (
        "\tlinux-vdso.so.1 (0x00007f00)\n"
        "\tlibm.so.6 => /tmp/dir with space/libm.so.6 (0x00007f01)\n"
        "\tlibz.so.1 => /tmp/a  b/libz.so.1 (0x1)\n"
    )
    assert _parse_listing(text) == {
        "libm.so.6": Path("/tmp/dir with space/libm.so.6"),
        "libz.so.1": Path("/tmp/a  b/libz.so.1"),
    }
    with pytest.raises(ClosureUnsupported, match="unparseable loader line"):
        _parse_listing("\tlibm.so.6 => /tmp/no-load-addr/libm.so.6\n")
    with pytest.raises(ClosureUnsupported, match="unparseable loader line"):
        _parse_listing("\tlibm.so.6 => relative/libm.so.6 (0x1)\n")


def test_loader_listing_preserves_spaced_library_path_with_real_loader(tmp_path):
    import shutil

    real_exe = Path(os.path.realpath(sys.executable))
    loader = elf_interpreter(real_exe)
    baseline = loader_listing(loader, real_exe)
    soname = "libm.so.6" if "libm.so.6" in baseline else next(iter(baseline))
    source_lib = Path(os.path.realpath(baseline[soname]))

    spaced_dir = tmp_path / "dir with space"
    spaced_dir.mkdir()
    copied = spaced_dir / soname
    shutil.copy2(source_lib, copied)

    listed = loader_listing(loader, real_exe, library_path=(str(spaced_dir),))
    assert listed[soname] == copied
