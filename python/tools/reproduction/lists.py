"""Hold mm30's three corpus-local sort vocabularies as datasets.

`world.adopt()` compiles the contract and the contract binds every list's
dataset address, so `prepare` writes each list and computes its address
**before** adoption. The line format is the tool's: one canonical identifier
per line, sorted, newline-terminated.
"""

from __future__ import annotations

from collections.abc import Iterable
from hashlib import sha256
from pathlib import Path

from nodes.core.node import Node

from beliefs import stored
from beliefs.identifiers import not_a_canonical_identifier
from reproduction import paths, state

# Literal resources are also used to derive the contract's immutable dataset pins.
LISTS: dict[str, tuple[str, list[str]]] = {
    "clinical-factors": ("clinical-factors.txt", ["concept:disease-stage"]),
    "levels": ("mm30-stage-levels.txt", ["level:ndmm", "level:pd"]),
    "cohorts": ("cohorts.txt", ["cohort:gse179929"]),
}
TITLES = {name: "PHF19 " + name + " vocabulary" for name in LISTS}


def list_lines(terms: Iterable[str]) -> bytes:
    """One canonical identifier per line, sorted, newline-terminated."""
    ordered = sorted(terms)
    for term in ordered:
        problem = not_a_canonical_identifier(term)
        if problem is not None:
            raise ValueError(f"{term!r} is not a canonical identifier: {problem}")
    return "".join(term + "\n" for term in ordered).encode()


def list_node(name: str, digest: str) -> Node:
    return stored.dataset_node(title=TITLES[name], resources=[{"name": LISTS[name][0], "digest": digest}])


def hold_list(name: str, terms: Iterable[str]) -> tuple[str, Path]:
    """Write one list to the work directory and return its dataset address and
    the file written. The address is what the contract's sort binds, so it is
    computed here — before adoption."""
    content = list_lines(terms)
    path = paths.WORK / LISTS[name][0]
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(content)
    return list_node(name, "sha256:" + sha256(content).hexdigest()).id, path


def prepare() -> int:
    saved: dict[str, object] = {}
    for name, (_resource, terms) in LISTS.items():
        address, path = hold_list(name, terms)
        saved[f"{name}_address"], saved[f"{name}_file"], saved[f"{name}_count"] = address, str(path), len(terms)
        print(f"{name}: {len(terms)} terms as {address}")
    state.save(**saved)
    return 0
