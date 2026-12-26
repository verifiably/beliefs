"""The log seam and presented-identity / preimage evidence types.

`LogSeam` is the whole of what a verification act may do with the engine —
inspect a chain in either mode, state a set of paths, read a validated head,
and take the two locks that make those answers true. Every act core takes one
as a parameter, and `beliefs.root` is the only constructor of a production
seam: a test builds a stand-in, an act never reaches for one.

**What crosses and what does not.** Every callable is typed in Science's own
vocabulary (`beliefs.world.logmodel`), so nothing here names an engine class.
The one exception is deliberate and typed as `object`: a path-state
fingerprint is the engine's own value, carried opaquely and compared only by
equality. `absent_state` is the engine's absent singleton, which replay needs
as the default of its union comparison and which Science must not mint for
itself.

**The adapters' one translation.** Three engine states escape the inspecting
commands' never-raises envelope, and the seam's adapters translate exactly
those three into `LogEvidenceRefused` — a refusal to judge, not
a judgment. Everything else, `ProtocolError` and setup errors included, keeps
its own contract.
"""

from __future__ import annotations

from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import TypeAlias

from beliefs.corpus import OperationLock
from beliefs.world.logmodel import ChainHead, ChainView

__all__ = [
    "LogSeam",
    "PreimageEvidence",
    "PreimageRead",
    "PreimageUnavailable",
    "PresentedIdentity",
    "PresentedManifest",
    "PresentedWorldIds",
]


def _unwired_lifecycle_state(root: Path) -> str:
    raise AssertionError(
        f"{root}: this seam wires no lifecycle reading; the arrival boundary "
        "is the one consumer and its seams wire one explicitly"
    )


def _unwired_state_facts(state: object) -> tuple[tuple[str, str], ...]:
    raise AssertionError(
        f"{state!r}: this seam wires no path-state fact encoder; the composition root wires one explicitly"
    )


def _unwired_read_preimage(root: Path, txid: str, path: str, max_bytes: int) -> PreimageEvidence:
    raise AssertionError(
        f"{root}: this seam wires no preimage reader; the audit is the one consumer and the "
        "composition root wires one explicitly"
    )


@dataclass(frozen=True)
class LogSeam:
    """One root's worth of engine capability, as callables over `Path`.

    `inspect_registered` serves a live root: it takes the project lock, runs
    recovery and answers about chain state. `inspect_detached` serves an
    arriving root: a read-only scan, no metadata root, no recovery, pending
    honestly unresolved. `capture` states exactly the named paths, in the
    caller's order, under one coherent observation. `read_head` is the
    validated head read. `world_lock` yields holding a world root's lock —
    resolved through a lock-only lookup, so an audit locks a world it never
    opened and an opened `World` shares the identical lock object — and
    `corpus_lock` returns a corpus root's operation lock, the very one its
    writers take.
    """

    inspect_registered: Callable[[Path], ChainView]
    inspect_detached: Callable[[Path], ChainView]
    capture: Callable[[Path, tuple[str, ...]], tuple[tuple[str, object], ...]]
    read_head: Callable[[Path], ChainHead]
    absent_state: object
    world_lock: Callable[[Path], AbstractContextManager[None]]
    corpus_lock: Callable[[Path], OperationLock]
    lifecycle_state: Callable[[Path], str] = _unwired_lifecycle_state
    """The root's closed five-value lifecycle reading, as its string value.

    Wired by the composition root; the arrival boundary branches its
    inspection mode on it. The default refuses loudly so a stand-in seam
    that never expects an arrival cannot answer one by accident."""
    state_facts: Callable[[object], tuple[tuple[str, str], ...]] = _unwired_state_facts
    """The engine's canonical facts for one opaque path state.

    Replay keeps the state opaque. Mechanical projection and removal
    resolution ask the composition root to re-encode it through the
    engine-owned codec; removal resolution does so through `_file_facts`."""
    read_preimage: Callable[[Path, str, str, int], PreimageEvidence] = _unwired_read_preimage
    """One settled transaction's file preimage on this root, `(root, txid,
    path, max_bytes)` → the engine's owned bytes or its availability refusal
    as evidence; its integrity refusals arrive as `LogEvidenceRefused`.
    The audit is the one caller."""


@dataclass(frozen=True)
class PresentedManifest:
    """What a corpus root's manifest claims its identity is."""

    corpus_id: str


@dataclass(frozen=True)
class PresentedWorldIds:
    """What a world root claims its identity is, from both places it is written.

    `mirrored` is `None` where the root carries no `world.yaml` at all, which
    is a different fact from a mirror that disagrees with the configuration.
    """

    configured: str
    mirrored: str | None


PresentedIdentity: TypeAlias = PresentedManifest | PresentedWorldIds
"""The typed identity input the evaluator's subject-mismatch findings compare
against.

State fingerprints alone cannot say what a root *claims* to be: a chain proves
what happened to a surface, not which corpus or world the operator believes
they are holding. The claim is therefore an explicit input rather than
something the evaluator goes looking for.
"""


@dataclass(frozen=True, slots=True)
class PreimageRead:
    """The engine's owned, verified bytes for one `(txid, path)`."""

    payload: bytes


@dataclass(frozen=True, slots=True)
class PreimageUnavailable:
    """The engine declined to produce the bytes, for a reason that is evidence
    about availability rather than integrity — its `PreconditionRefused` text."""

    reason: str


PreimageEvidence: TypeAlias = PreimageRead | PreimageUnavailable
