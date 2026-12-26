"""The static claim, and the `atoms`-import rule beside it.

**Two boundaries, two checks, neither standing in for the other.** The static claim is about
who holds a **mutable corpus handle**: the write API is its only holder, every
other module receives a `ReadView`, and constructing or receiving a `Corpus`
outside `beliefs.corpus` is a static violation. The `atoms`-import confinement
is about engine capability and is architecture, not part of the static claim — it is asserted
here because it belongs beside it, not inside it.

**Why a static check and not a scan of writers.** "Discover the writers and
check them" is a roster wearing a predicate's clothes: a new writer reaching the
filesystem through an unrecognized primitive is simply not discovered, and the
scan reports clean. What is checkable is who holds the handle. What it does
**not** cover — a module writing bytes to a corpus path with a raw filesystem
call — is pinned by the acceptance negative, not by this.
"""

from __future__ import annotations

import ast
import functools
import inspect
import sys
from pathlib import Path
from typing import get_args

import pytest

import beliefs

PACKAGE = Path(beliefs.__file__).resolve().parent
"""The package as **imported**, not as checked out.

A test may run a check against a patched copy of the package on
`PYTHONPATH`; a static check that read the working tree instead would inspect
the unpatched source and report every patch as harmless — which is vacuity
wearing the costume of a static assertion.
"""
WRITE_API = "corpus.py"
COMPOSITION_ROOT = "root.py"
WORLD_PACKAGE = "world"
"""The world layer, which now reaches the engine's chain and must not do so
directly. `World` receives one `(genesis_digest, tip)` callback and the log
seam receives Science-owned view types; `root.py` implements both with the
engine's own commands, and no engine type crosses the package boundary."""

VIEW_MODULE = "world/logmodel.py"
"""The Science-typed chain views. Stdlib imports only, by rule: it is the
vocabulary the seam speaks *instead of* the engine's, so a dependency of its
own would be a second place engine shape could enter."""

SEAM_MODULE = "world/_log/seam.py"
SEAM_MODULES = ("world/_log/seam.py", "world/verify.py")
HOLDINGS_SEAM_MODULE = "holdings/seam.py"

ENGINE_COMMANDS = (
    "inspect_chain",
    "inspect_chain_detached",
    "capture_states",
    "state_from_json",
    "read_chain",
    "read_path_state",
    "register_root",
    "run_transaction",
    "ensure_files",
    "replicate_root",
    "fork_root",
    "read_pending_fork_operation",
    "read_pending_fork_genesis_payload",
    "resume_fork_root",
    "grant_read_serviceability",
    "read_lifecycle_state",
    "migrate_root_to_lifecycle_v3",
)
"""The engine entry points Science calls by name, the log seam's four included.

`append_intent` is deliberately absent: `beliefs.corpus` declares a port method
of that name, so the bare name is not evidence of an engine call. Every name
here is one only `root.py` may write — the confinement asserted over imports
above, restated over *use* so a module reaching one through an alias or a
re-export is caught too."""


def modules() -> list[Path]:
    return sorted(path for path in PACKAGE.rglob("*.py"))


def world_modules() -> list[Path]:
    return sorted(path for path in (PACKAGE / WORLD_PACKAGE).rglob("*.py"))


def relative(path: Path) -> str:
    return path.relative_to(PACKAGE).as_posix()


@functools.lru_cache(maxsize=256)
def _parsed_bytes(raw: bytes, filename: str) -> ast.Module:
    return ast.parse(raw.decode("utf-8"), filename=filename)


def parsed(path: Path) -> ast.Module:
    """The module's tree over its **current** bytes, read fresh on every call.

    The cache is keyed by the raw bytes and the path, never the path alone, so
    a patch that edits a file on `PYTHONPATH` misses it and is parsed anew.
    Callers treat the returned tree as read-only.
    """
    return _parsed_bytes(path.read_bytes(), str(path))


def names_of(tree: ast.Module, *, exclude_stdlib_copy: bool = False) -> set[str]:
    """Every bare name, attribute tail, and imported source name.

    Import sources count deliberately, on both sides of the confinement: an
    aliased import IS a naming — `from atoms... import replicate_root as _x`
    reaches the command exactly as a bare use does — so the composition
    root's roster is satisfied by its aliased callback imports, and a module
    elsewhere cannot smuggle a command in behind an alias.
    """
    stdlib_copy = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if exclude_stdlib_copy and isinstance(node, ast.Import)
        for alias in node.names
        if alias.name == "copy"
    }
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Name) and node.id not in stdlib_copy:
            found.add(node.id)
        elif isinstance(node, ast.Attribute) and not (
            node.attr == "copy" and isinstance(node.value, ast.Name) and node.value.id in stdlib_copy
        ):
            found.add(node.attr)
        elif isinstance(node, ast.ImportFrom):
            found.update(alias.name for alias in node.names)
    return found


def test_raw_write_scan_distinguishes_stdlib_copy_from_shutil_copy():
    stdlib_only = ast.parse("import copy\ncopy.deepcopy({})\ncopy.copy({})\n")
    assert names_of(stdlib_only, exclude_stdlib_copy=True) & {"copy"} == set()
    with_filesystem_copy = ast.parse(
        "import copy\nimport shutil\ncopy.deepcopy({})\ncopy.copy({})\nshutil.copy('a', 'b')\n"
    )
    assert names_of(with_filesystem_copy, exclude_stdlib_copy=True) & {"copy"} == {"copy"}


def defined_names(tree: ast.Module) -> set[str]:
    """Every name this module *binds* as a class or a function.

    `names_of` reads uses, and a second summary model is a definition before it
    is ever used. A ban that read uses alone would pass over the class itself.
    """
    return {
        node.name for node in ast.walk(tree) if isinstance(node, ast.ClassDef | ast.FunctionDef | ast.AsyncFunctionDef)
    }


def imported_modules(tree: ast.Module) -> set[str]:
    found: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            found.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module is not None:
            found.add(node.module)
    return found


def composition_root_imports(tree: ast.Module) -> list[str]:
    """Every statement that binds `beliefs.root`, in all four spellings.

    `imported_modules` records an `ImportFrom`'s *module*, so `from beliefs
    import root` shows up there as plain `"beliefs"` — a module-name predicate
    reading that set would miss the shortest evasion there is. The submodule
    can be bound four ways and each one is checked here: `import
    beliefs.root`, `from beliefs.root import …`, `from beliefs import root`,
    and the package-relative `from .. import root` a module inside the package
    can write. The last two are recognized by the *alias* rather than the
    module, which is exactly what a set of module names cannot express.
    """
    offending: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            offending.extend(
                alias.name
                for alias in node.names
                if alias.name == "beliefs.root" or alias.name.startswith("beliefs.root.")
            )
            continue
        if not isinstance(node, ast.ImportFrom):
            continue
        module = node.module or ""
        statement = f"from {'.' * node.level}{module}"
        # Inside the package the leading dots stand in for `beliefs`, so a
        # relative import's module part is measured against `root` and an
        # absolute one's against `beliefs.root`; `package` is what each
        # spelling calls the package whose `root` submodule an alias may name.
        submodule = "root" if node.level else "beliefs.root"
        package = "" if node.level else "beliefs"
        if module == submodule or module.startswith(submodule + "."):
            offending.append(statement)
        elif module == package:
            offending.extend(f"{statement} import {alias.name}" for alias in node.names if alias.name == "root")
    return offending


class TestTheMutableCorpusHandleHasOneHolder:
    @pytest.mark.parametrize("module", [path for path in modules() if relative(path) != WRITE_API], ids=relative)
    def test_no_module_outside_the_write_api_names_the_mutable_corpus(self, module):
        tree = parsed(module)
        assert not any(imported == "nodes.core.corpus" for imported in imported_modules(tree)), (
            f"{relative(module)} imports the mutable corpus"
        )
        assert "Corpus" not in names_of(tree), f"{relative(module)} names Corpus"

    def test_the_write_api_is_the_one_module_that_does(self):
        tree = parsed(PACKAGE / WRITE_API)
        assert "nodes.core.corpus" in imported_modules(tree)
        assert "Corpus" in names_of(tree)

    def test_the_check_would_see_a_second_holder(self, tmp_path):
        # Otherwise the arm asserts that the tree happens to be quiet rather
        # than that the check can speak: a module that constructs one is what it
        # has to catch.
        offender = tmp_path / "writer.py"
        offender.write_text(
            "from nodes.core.corpus import Corpus\n\n\ndef build(root):\n    return Corpus(root)\n",
            encoding="utf-8",
        )
        tree = parsed(offender)
        assert "nodes.core.corpus" in imported_modules(tree)
        assert "Corpus" in names_of(tree)

    def test_a_read_view_is_what_every_other_module_receives(self):
        # The positive half: the facade is exported, and the handle is not.
        from beliefs.corpus import ReadView

        assert not hasattr(ReadView, "add")
        assert not any(name.startswith(("add", "delete")) for name in vars(ReadView))


class TestTheCompositionRootIsTheOneAtomsImporter:
    @pytest.mark.parametrize("module", [path for path in modules() if relative(path) != COMPOSITION_ROOT], ids=relative)
    def test_no_module_outside_the_composition_root_imports_atoms(self, module):
        offending = [
            imported
            for imported in imported_modules(parsed(module))
            if imported == "atoms" or imported.startswith("atoms.")
        ]
        assert offending == [], f"{relative(module)} imports {offending}"

    def test_the_composition_root_does_import_atoms(self):
        imported = imported_modules(parsed(PACKAGE / COMPOSITION_ROOT))
        assert any(name == "atoms" or name.startswith("atoms.") for name in imported)

    @pytest.mark.parametrize("module", [path for path in modules() if relative(path) != COMPOSITION_ROOT], ids=relative)
    def test_no_module_outside_the_composition_root_names_an_engine_command(self, module):
        named = names_of(parsed(module)) & set(ENGINE_COMMANDS)
        assert named == set(), f"{relative(module)} names {sorted(named)}"

    def test_the_composition_root_names_every_engine_command(self):
        # The roster is checked in both directions: a command that quietly left
        # `root.py` would otherwise leave a dead ban behind, and the log seam's
        # four new names are the ones this arm exists to keep honest.
        named = names_of(parsed(PACKAGE / COMPOSITION_ROOT))
        missing = [command for command in ENGINE_COMMANDS if command not in named]
        assert missing == []


class TestTheWorldPackageHoldsNoEngineCapability:
    """The same rule, stated over the package that most nearly needs to break it.

    The world layer is where recovery-completing chain reads enter Science: a
    build's anchors are chain digests, preflight completes recovery before it
    inspects a single world file, and the log seam hands verification a whole
    chain. It gets there through injected callables and never through `atoms`
    — the chain arrives already re-typed into `beliefs.world.logmodel`'s own
    unions, and the only engine-derived *values* above the composition root
    are chain digests and path-state fingerprints the layer holds opaquely and
    compares only by equality. Asserting it here, over `beliefs/world/` by
    name, means a future module in that package cannot pass by being one of
    many.
    """

    def test_the_world_package_is_not_empty(self):
        # Otherwise a rename to a package this test cannot find would score as
        # a clean sweep of nothing.
        assert len(world_modules()) >= 4

    @pytest.mark.parametrize("module", world_modules(), ids=relative)
    def test_no_world_module_imports_atoms(self, module):
        offending = [
            imported
            for imported in imported_modules(parsed(module))
            if imported == "atoms" or imported.startswith("atoms.")
        ]
        assert offending == [], f"{relative(module)} imports {offending}"

    @pytest.mark.parametrize("module", world_modules(), ids=relative)
    def test_no_world_module_imports_the_composition_root(self, module):
        """The second half of the same confinement.

        Banning `atoms` alone would leave the world layer one hop away from
        every engine type: `beliefs.root` holds them all, so importing it is
        importing the engine with extra steps. The seam types the world layer
        does hold are handed to it as values, never fetched from the module
        that builds them.

        Checked over statements rather than over module names, because `from
        beliefs import root` binds the module while naming only the package.
        """
        offending = composition_root_imports(parsed(module))
        assert offending == [], f"{relative(module)} imports {offending}"

    @pytest.mark.parametrize("module", world_modules(), ids=relative)
    def test_no_world_module_names_the_engines_chain_reader(self, module):
        assert "read_chain" not in names_of(parsed(module)), f"{relative(module)} names read_chain"

    def test_the_chain_view_the_world_package_names_is_sciences_own(self):
        """`ChainView` is now a name in both vocabularies, so the bare name is
        no longer the check — the object is.

        `beliefs.world.logmodel` mints its own closed union under that name
        because the seam speaks Science's vocabulary; the engine's `ChainView`
        is a different class, reachable only through an `atoms` import the arms
        above forbid.
        """
        from atoms.coordinator.commands import ChainView as EngineChainView

        from beliefs.world.logmodel import ChainView as ScienceChainView

        assert ScienceChainView is not EngineChainView

    def test_the_view_module_imports_only_the_standard_library(self):
        imported = imported_modules(parsed(PACKAGE / VIEW_MODULE))
        foreign = sorted(name for name in imported if name.split(".")[0] not in sys.stdlib_module_names)
        assert foreign == [], f"{VIEW_MODULE} imports {foreign}"

    def test_the_seam_module_imports_neither_the_engine_nor_the_composition_root(self):
        for module in SEAM_MODULES:
            tree = parsed(PACKAGE / module)
            imported = imported_modules(tree)
            assert not any(name == "atoms" or name.startswith("atoms.") for name in imported), module
            assert composition_root_imports(tree) == [], module

    def test_the_holdings_seam_module_imports_only_the_standard_library(self):
        imported = imported_modules(parsed(PACKAGE / HOLDINGS_SEAM_MODULE))
        foreign = sorted(name for name in imported if name.split(".")[0] not in sys.stdlib_module_names)
        assert foreign == [], f"{HOLDINGS_SEAM_MODULE} imports {foreign}"

    def test_the_check_would_see_a_world_module_reading_the_chain(self, tmp_path):
        offender = tmp_path / "epoch.py"
        offender.write_text(
            "from atoms.coordinator.commands import read_chain\n"
            "from beliefs.root import _log_seam\n\n\n"
            "def head(root, backend, storage):\n"
            "    return read_chain(backend, str(root), str(root), storage)\n",
            encoding="utf-8",
        )
        tree = parsed(offender)
        assert any(name.startswith("atoms") for name in imported_modules(tree))
        assert composition_root_imports(tree) == ["from beliefs.root"]
        assert "read_chain" in names_of(tree)

    @pytest.mark.parametrize(
        "statement",
        [
            "import beliefs.root",
            "import beliefs.root as beliefs_root",
            "from beliefs.root import _log_seam",
            # The evasion the module-name predicate this replaced could not
            # see: `imported_modules` records only `beliefs` for this form.
            "from beliefs import root",
            "from beliefs import root as beliefs_root",
            "from .. import root",
            "from ..root import _log_seam",
        ],
    )
    def test_the_check_would_see_every_spelling_of_the_composition_root_import(self, tmp_path, statement):
        offender = tmp_path / "epoch.py"
        offender.write_text(f"{statement}\n", encoding="utf-8")

        assert composition_root_imports(parsed(offender)) != []

    @pytest.mark.parametrize(
        "statement",
        [
            "import beliefs",
            "from beliefs import stored",
            "from beliefs.world.anchors import LogHeadRecord",
            "from beliefs.corpus import ReadView",
            "from .anchors import LogHeadRecord",
            "from .. import corpus",
            "from ..corpus import ReadView",
        ],
    )
    def test_the_check_does_not_see_the_imports_the_world_layer_may_write(self, tmp_path, statement):
        # The other half: a ban that also caught `from beliefs import stored`
        # would be an assertion nobody could satisfy, and would be deleted
        # rather than obeyed.
        offender = tmp_path / "epoch.py"
        offender.write_text(f"{statement}\n", encoding="utf-8")

        assert composition_root_imports(parsed(offender)) == []

    def test_the_check_would_see_a_view_module_reaching_past_the_standard_library(self, tmp_path):
        offender = tmp_path / "logmodel.py"
        offender.write_text("from atoms.core.fingerprint import PathState\n", encoding="utf-8")
        imported = imported_modules(parsed(offender))
        assert [name for name in imported if name.split(".")[0] not in sys.stdlib_module_names] == [
            "atoms.core.fingerprint"
        ]


# --- declarations over the composition surface ----------------------

MUTATING_ENGINE_COMMANDS = ("register_root", "append_intent", "run_transaction", "ensure_files")
"""The engine entry points that change a root. Everything else in
`ENGINE_COMMANDS` reads."""

ENGINE_CALL_SITES = {
    "run_transaction": ["_mapped_submit.submit"],
    "ensure_files": ["_store_ensure_objects"],  # Verified immutable object placement adds no registration.
    "register_root": [
        "init_corpus_root",
        "init_world_root",
        "init_store_root",
        "init_store_root",
    ],
    "append_intent": ["DurableOperationPort.append_intent", "_store_append_intent"],
}
"""Where each mutating command is called, by enclosing definition.

One `run_transaction` site, the shared mapped submission used by the durable
executor and store commands — so **every registered-surface mutation flows
through it**. `register_root` runs
only in the two initializers and `append_intent` only in the operation port
and the holdings adapter implementation:
genesis registration and intent append are protocol entries, not application
mutations, which is why they are named separately rather than counted as a
second mutation path. `init_store_root` carries two register sites by
design: the interrupted-initialization retry and the fresh mint are the
same recorded operation approached from its two durable states.
"""

PORT_METHOD_NAMES = frozenset({"append_intent"})
"""`beliefs.runrecord` declares an `OperationPort` method of this name, so the bare
name is not evidence of an engine call and the name ban above cannot cover it —
exactly the carve-out `ENGINE_COMMANDS` already records. The *call sites* are
still counted: a port method is an `Attribute`, and the composition root's own
call is the only bare `Name`.
"""

BYTE_MUTATION_PRIMITIVES = (
    "write_bytes",
    "write_text",
    "unlink",
    "rmdir",
    "rmtree",
    "rename",
    "symlink_to",
    "chmod",
    "touch",
    "makedirs",
    "remove",
    "copy",
    "copy2",
    "copyfile",
    "copytree",
    "move",
)
"""Every way a Python module reaches a byte of a file without the engine.

`mkdir` is deliberately absent: creating the directory a root will occupy is
what `init_corpus_root` and `init_world_root` do *before* registering it, and
banning it would ban initialization rather than unregistered mutation.
`replace` is absent because the name is `str.replace` and
`dataclasses.replace` far more often than it is `Path.replace`, and a ban
nobody can satisfy is a ban that gets deleted.
"""

RAW_WRITE_ALLOWLIST = {
    # Canonical images and portable record paths only, beneath a private temporary
    # directory whose parent excludes managed roots and metadata by identity.
    "world/_repin_qualification.py": {"write_bytes"},
    # The export bundle: a directory this module mints for a consumer, outside
    # every corpus and world root and registered by nothing.
    "adapter.py": {"copy2"},
    # The execution sandbox: an inputs tree and the log-handler script, minted
    # per run under a scratch directory the substrate owns; a held tree's
    # members copied out of its store (read only) into that inputs tree, and the
    # staged tree removed when the run ends; planning scratch is
    # discarded after the snapshot is captured; verified output export copies
    # declared outputs to a caller-supplied export directory and unlinks/rmdirs
    # attempt-created files and directories on refusal.
    "boundary.py": {"copy2", "copyfile", "write_text", "rmtree", "unlink", "rmdir"},
    # The environment snapshot and staged boundary probe: manifested files
    # copied, manifested and rendered symlinks created, rendered files written,
    # the probe staged exclusively at mode 0600 via `stage_probe`'s `os.open`,
    # the build published by rename, a losing build discarded — under a
    # boundary-owned directory registered by nothing.
    "confinement.py": {"copy2", "write_text", "symlink_to", "rename", "rmtree"},
    # The held probe's one write check: a file touched and removed under the
    # output root, with inventoried operations so this table weighs it.
    "probe.py": {"touch", "unlink"},
    # A URL look's or an acquisition's retrieved file, under a scratch root
    # `refuse_scratch_root` proves is neither a corpus nor a store root:
    # deleted when ownership never reached the caller.
    "holdings/boundary.py": {"unlink"},
    "holdings/acquire.py": {"unlink"},
    # The streamed body's own scratch file: removed on a failed or incomplete
    # retrieval, before `Retrieved` ever hands it past this module.
    "holdings/transport.py": {"unlink"},
    # The durable create-only write's own temporary name: a leftover from a
    # prior attempt and this attempt's own scratch file, both removed under
    # the operations root or the head-artifact sibling's directory — outside
    # every corpus and world root and registered by nothing.
    "durable.py": {"unlink"},
    # Step 9's discard: a done attempt's staging corpus, its staging world and
    # their metadata siblings, private throwaway roots under the operations
    # root, removed outside any `atoms` operation.
    # The request and the snapshot stay.
    "publish.py": {"rmtree"},
}
"""The nine surfaces Science writes with its own hands, all stated. None is
a registered surface; a tenth entry appearing here would be a claim to weigh,
which is why the allowlist is compared for equality and never for containment.
"""

STATE_VOCABULARY = (
    "PathState",
    "PathStateJSON",
    "FileState",
    "AbsentState",
    "DirectoryState",
    "SymlinkState",
    "state_from_json",
    "state_to_json",
    "capture_states",
    "read_path_state",
)
"""The one state vocabulary. Every member is the engine's; Science names them
in the composition root and nowhere else, and mints none of its own."""


def call_sites(tree: ast.Module, command: str) -> list[str]:
    """Every call to `command`, named by the definition that encloses it."""
    found: list[str] = []

    def walk(node: ast.AST, scope: tuple[str, ...]) -> None:
        for child in ast.iter_child_nodes(node):
            if isinstance(child, ast.FunctionDef | ast.AsyncFunctionDef | ast.ClassDef):
                walk(child, (*scope, child.name))
                continue
            if isinstance(child, ast.Call) and isinstance(child.func, ast.Name) and child.func.id == command:
                found.append(".".join(scope))
            walk(child, scope)

    walk(tree, ())
    return found


def test_no_cooperative_mutation_path_skips_registration():
    """The unspellability check, over the composition surface.

    Three facts, and no cooperative mutation path survives all three. First,
    `beliefs.root` is the only `atoms` importer, so no other module holds
    engine capability at all. Second, the mutating engine commands are
    named only there, and each is called from exactly the definitions the
    composition allows: **one** `run_transaction` site, the shared mapped
    submission, so every registered-surface mutation flows through it; the two
    initializers' `register_root`, the operation port's `append_intent`, and
    the holdings adapter's intent append are protocol entries rather than
    application mutations. Third, no module in
    Science reaches a byte of a file itself outside the two stated non-registered
    surfaces — so there is no path that mutates a registered root *without* the
    engine, and create-only object placement is the sole exception to registration.

    What this does not cover is stated rather than implied: a *new* module
    reaching the filesystem through a primitive absent from
    `BYTE_MUTATION_PRIMITIVES`. The kill-at-stage checks are deferred to
    atoms's own certification.
    """
    for module in modules():
        offending = [
            imported
            for imported in imported_modules(parsed(module))
            if (imported == "atoms" or imported.startswith("atoms.")) and relative(module) != COMPOSITION_ROOT
        ]
        assert offending == [], f"{relative(module)} imports {offending}"

    composition_root = parsed(PACKAGE / COMPOSITION_ROOT)
    non_root_names = [
        (relative(module), names_of(parsed(module))) for module in modules() if relative(module) != COMPOSITION_ROOT
    ]
    for command in MUTATING_ENGINE_COMMANDS:
        if command not in PORT_METHOD_NAMES:
            elsewhere = [rel for rel, used in non_root_names if command in used]
            assert elsewhere == [], f"{command} is named outside the composition root by {elsewhere}"
        assert sorted(call_sites(composition_root, command)) == sorted(ENGINE_CALL_SITES[command]), command

    for module in modules():
        named = names_of(parsed(module), exclude_stdlib_copy=True) & set(BYTE_MUTATION_PRIMITIVES)
        assert named == RAW_WRITE_ALLOWLIST.get(relative(module), set()), (
            f"{relative(module)} writes bytes itself: {sorted(named)}"
        )
    assert set(RAW_WRITE_ALLOWLIST) == {
        "world/_repin_qualification.py",
        "adapter.py",
        "boundary.py",
        "confinement.py",
        "probe.py",
        "holdings/boundary.py",
        "holdings/acquire.py",
        "holdings/transport.py",
        "durable.py",
        "publish.py",
    }


def test_science_fingerprints_only_through_the_engine_read_commands():
    """No second summary model: Science fingerprints exclusively through
    the engine's capture and single-path read commands, asserted over the package surface.

    The state vocabulary is the engine's own union, named in the composition
    root and nowhere else; the two commands that read disk state each have
    exactly one call site; and the one place Science *constructs* a
    state builds the engine's `FileState` over **caller-supplied bytes**, never
    over a path, so it is a projection of a planned write and not a second way
    to observe a root.
    """
    composition_root = parsed(PACKAGE / COMPOSITION_ROOT)
    non_root_vocab = [
        (relative(module), names_of(tree) | defined_names(tree))
        for module in modules()
        if relative(module) != COMPOSITION_ROOT
        for tree in (parsed(module),)
    ]
    for name in STATE_VOCABULARY:
        elsewhere = [rel for rel, vocab in non_root_vocab if name in vocab]
        assert elsewhere == [], f"{name} is named or defined outside the composition root by {elsewhere}"
    # The composition root does name the members it uses — the ban above would
    # otherwise pass over a vocabulary nobody speaks. The one encoder call
    # mechanically carries validated chain facts for the holdings projection.
    named = set(STATE_VOCABULARY) & names_of(composition_root)
    assert named == {
        "AbsentState",
        "DirectoryState",
        "FileState",
        "PathState",
        "PathStateJSON",
        "SymlinkState",
        "capture_states",
        "read_path_state",
        "state_from_json",
        "state_to_json",
    }
    assert call_sites(composition_root, "capture_states") == ["_capture"]
    assert call_sites(composition_root, "read_path_state") == ["_store_read_path"]
    assert call_sites(composition_root, "state_to_json") == ["_state_facts"]

    # Science mints no state class of its own: the vocabulary is exactly the
    # engine's union, and every member Science names is that class.
    from atoms.core.fingerprint import AbsentState, DirectoryState, FileState, PathState, SymlinkState

    import beliefs.root as composition

    assert set(get_args(PathState)) == {AbsentState, DirectoryState, FileState, SymlinkState}
    assert composition.FileState is FileState

    # ...and the one construction is over bytes, never over a path.
    signature = inspect.signature(composition._file_state)
    assert [(name, parameter.annotation) for name, parameter in signature.parameters.items()] == [("content", "bytes")]
    assert signature.return_annotation == "FileState"


def test_parsed_recomputes_when_file_bytes_change_and_bounds_cache(tmp_path: Path):
    _parsed_bytes.cache_clear()
    try:
        first = tmp_path / "first.py"
        second = tmp_path / "second.py"
        first.write_text("VALUE = 1\n", encoding="utf-8")
        second.write_text("VALUE = 1\n", encoding="utf-8")

        tree_a = parsed(first)
        info_after_first = _parsed_bytes.cache_info()
        assert parsed(first) is tree_a
        assert _parsed_bytes.cache_info().hits == info_after_first.hits + 1

        tree_b = parsed(second)
        assert tree_b is not tree_a
        assert _parsed_bytes.cache_info().misses == info_after_first.misses + 1

        first.write_text("VALUE = 2\n", encoding="utf-8")
        updated = parsed(first)
        assert updated is not tree_a
        assign = updated.body[0]
        assert isinstance(assign, ast.Assign) and isinstance(assign.value, ast.Constant)
        assert assign.value.value == 2

        for index in range(260):
            extra = tmp_path / f"m_{index}.py"
            extra.write_text(f"X = {index}\n", encoding="utf-8")
            parsed(extra)
        bounded = _parsed_bytes.cache_info()
        assert (bounded.currsize, bounded.maxsize) == (256, 256)
        parsed(second)
        assert _parsed_bytes.cache_info().misses == bounded.misses + 1
    finally:
        _parsed_bytes.cache_clear()
