"""One epoch publication in a process of its own, dying at an armed kill point.

`test_publication_persistence_cut.py` runs this with one JSON argument. An observer beneath
the armed wrapper reports each store transaction of the publication on an inherited pipe,
twice: `entered` once the transaction is open, and `committed` only after its commit
returns. It is told nothing of the point armed.

A kill leaves no exit status. A publication that runs to its end without reaching the
point exits with `NOT_REACHED`.
"""

from __future__ import annotations

import base64
import contextlib
import json
import os
import pickle
import sys
from pathlib import Path

import atoms.persistence_cut
import pytest
from atoms.fs.platform import select_backend
from atoms.persistence_cut import arm_kill
from atoms.store.connection import Store
from authority import FULL

from beliefs import root
from beliefs.world import epoch, registry, rules

NOT_REACHED = 3


def _report_transactions(patcher: pytest.MonkeyPatch, descriptor: int) -> None:
    original = Store.transaction

    @contextlib.contextmanager
    def reported(store: Store):
        with original(store) as transaction:
            os.write(descriptor, b"entered\n")
            yield transaction
        os.write(descriptor, b"committed\n")

    patcher.setattr(Store, "transaction", reported)


def main(config: dict) -> int:
    if Path(atoms.persistence_cut.__file__).resolve() != Path(config["atoms_source"]):
        raise RuntimeError("child loaded a different Atoms source")
    world = root.open_world(
        registry.WorldConfig(Path(config["world_root"]), config["world_id"], (Path(config["corpus_root"]),)),
        authority=FULL,
    )
    bindings = epoch.DerivationBindings(
        **{kind: rules.RuleBinding(**binding) for kind, binding in config["bindings"].items()}
    )
    # The parent's own pickle, on this process's command line.
    point = pickle.loads(base64.b64decode(config["point"]))

    patcher = pytest.MonkeyPatch()  # never undone: the process exits
    _report_transactions(patcher, config["report"])
    patcher.setattr(root, "_PRODUCTION_BACKEND", arm_kill(point, backend=select_backend(), patcher=patcher))
    epoch.build_epoch(world, coverage=frozenset({config["corpus_id"]}), bindings=bindings)
    return NOT_REACHED


if __name__ == "__main__":
    raise SystemExit(main(json.loads(sys.argv[1])))
