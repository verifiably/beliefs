"""Write permits.

The closed act families, the kind-to-route map, the permit value, and the
authority every write entry point requires of before its first effect. This
module imports nothing that writes: `errors` and the identity encoding only,
so every seam can import it without a cycle.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from functools import wraps
from types import MappingProxyType
from typing import Literal

from beliefs.errors import PermitExceeded, PermitFact, PermitSummary
from beliefs.identity import v1
from beliefs.profile import shipped_base

__all__ = [
    "ACT_FAMILIES",
    "COMMAND_REACHABLE_FAMILIES",
    "KERNEL_REQUIREMENTS",
    "KIND_ACTS",
    "ActFamily",
    "Authority",
    "RequiredCapabilities",
    "WritePermit",
    "permit_covers",
    "require_actor",
    "scoped_authority",
]

ActFamily = Literal["corpus-write", "run", "holdings", "registry", "epoch", "lifecycle", "publish"]

ACT_FAMILIES: frozenset[str] = frozenset(
    {"corpus-write", "run", "holdings", "registry", "epoch", "lifecycle", "publish"}
)
"""The closed enumeration. `publish` is not command-reachable."""

COMMAND_REACHABLE_FAMILIES: frozenset[str] = frozenset({"corpus-write", "run", "holdings"})
"""The families a write class may map to, as data."""

_CORPUS_WRITE = frozenset({"corpus-write"})
_ORDINARY_COORDINATION_KINDS = (
    "project",
    "question",
    "hypothesis",
    "topic",
    "theme",
    "task",
    "decision",
    "note",
    "inclusion",
)
_COORDINATION_KINDS = (*_ORDINARY_COORDINATION_KINDS, "publication", "publication-binding")

KIND_ACTS: Mapping[str, frozenset[str]] = MappingProxyType(
    {
        "proposition": _CORPUS_WRITE,
        "source-assertion": _CORPUS_WRITE,
        "assessment": _CORPUS_WRITE,
        "analysis-spec": _CORPUS_WRITE,
        "run": frozenset({"run", "corpus-write"}),
        "verification": _CORPUS_WRITE,
        "dataset": _CORPUS_WRITE,
        "dataset-overlap": _CORPUS_WRITE,
        "source": _CORPUS_WRITE,
        "holdings-observation": frozenset({"holdings"}),
        "retraction": _CORPUS_WRITE,
        "instrument-certification": _CORPUS_WRITE,
        "coreference-attestation": _CORPUS_WRITE,
        "act-report": frozenset({"corpus-write", "run"}),
        "composite": _CORPUS_WRITE,
        "exposure-event": _CORPUS_WRITE,
        "reservation-assignment": _CORPUS_WRITE,
        "assumptions-register": _CORPUS_WRITE,
        "procedure": _CORPUS_WRITE,
        "referent-mapping": _CORPUS_WRITE,
        "proxy-model": _CORPUS_WRITE,
        "classification-rule": _CORPUS_WRITE,
        **{kind: _CORPUS_WRITE for kind in _ORDINARY_COORDINATION_KINDS},
        "publication": frozenset({"publish"}),
        "publication-binding": frozenset({"publish"}),
    }
)
"""Every mintable kind to the families admissible as its minting route —
validation data, never a requirement derivation. `test_permit.py`
holds the key set equal to `stored.WORLD_KINDS ∪ coordination.COORDINATION_KINDS`."""


def require_actor(actor: object) -> str:
    """The one actor rule: an exact, non-empty, `v1`-encodable string."""
    if type(actor) is not str:
        raise TypeError("actor must be an exact string")
    if not actor:
        raise ValueError("actor must be a non-empty string")
    try:
        v1.encode(actor)
    except Exception as caught:
        raise ValueError(f"actor is not encodable: {caught}") from caught
    return actor


def _require_closed(values: object, universe: frozenset[str], dimension: str) -> frozenset[str]:
    if type(values) is not frozenset or any(type(value) is not str for value in values):
        raise TypeError(f"{dimension}s must be an exact frozenset of strings")
    unknown = sorted(values - universe)
    if unknown:
        raise ValueError(f"unknown {dimension}{'s' if len(unknown) > 1 else ''}: {unknown}")
    return values


@dataclass(frozen=True)
class WritePermit:
    """Two closed dimensions and the ungoverned flag. `full()`
    is the only convenience."""

    kinds: frozenset[str]
    act_families: frozenset[str]
    ungoverned: bool = False

    def __post_init__(self) -> None:
        _require_closed(self.kinds, frozenset(KIND_ACTS), "kind")
        _require_closed(self.act_families, ACT_FAMILIES, "act family")
        if type(self.ungoverned) is not bool:
            raise TypeError("ungoverned must be an exact bool")

    @classmethod
    def full(cls) -> WritePermit:
        return cls(frozenset(KIND_ACTS), ACT_FAMILIES, True)

    @classmethod
    def from_json(cls, value: object) -> WritePermit:
        """The exact inverse of the `permit` object a `session-open` line carries."""
        if type(value) is not dict or set(value) != {"kinds", "act_families", "ungoverned"}:
            raise ValueError("a permit is an object with exactly kinds, act_families and ungoverned")
        kinds = value["kinds"]
        families = value["act_families"]
        ungoverned = value["ungoverned"]
        for name, items in (("kinds", kinds), ("act_families", families)):
            if type(items) is not list or any(type(item) is not str for item in items):
                raise ValueError(f"permit {name} is a list of strings")
            if len(set(items)) != len(items):
                raise ValueError(f"permit {name} contains duplicate entries")
        if type(ungoverned) is not bool:
            raise ValueError("permit ungoverned is a bool")
        return cls(frozenset(kinds), frozenset(families), ungoverned)

    def summary(self) -> PermitSummary:
        return PermitSummary(tuple(sorted(self.kinds)), tuple(sorted(self.act_families)), self.ungoverned)


_WORLD_KINDS = tuple(name for name, kind in shipped_base().kinds.items() if kind.role == "world")
"""Duplicates `stored.WORLD_KINDS`: `stored.py` imports `beliefs.permit`, so this
module computes the same world-kind tuple from `shipped_base()` rather than
import `stored` and cycle."""

_PUBLICATION_PERMIT = WritePermit(
    frozenset({"publication-binding", "publication", "act-report", *_WORLD_KINDS}),
    frozenset({"publish", "corpus-write", "lifecycle", "registry"}),
)
_SHARING_PERMIT = WritePermit(frozenset(), frozenset({"lifecycle", "registry"}))
KERNEL_REQUIREMENTS: frozenset[WritePermit] = frozenset({_PUBLICATION_PERMIT, _SHARING_PERMIT})
"""The two closed exceptions to command reachability: the publication
requirement the publish doors cite and the sharing requirement over
the lifecycle and registry families. Every
other permit naming a non-command-reachable family is refused, exactly as before."""

_MINTING_KERNEL_REQUIREMENT: ContextVar[bool] = ContextVar("_MINTING_KERNEL_REQUIREMENT", default=False)
"""Set only while `RequiredCapabilities.publishes()` or `.sharing()` runs: the kernel exception
is admitted by the route that constructs it, never by permit equality alone
— an ordinary declaration that happens to compile to the same
permit still refuses."""


def _mints_the_kernel_requirement(
    build: Callable[[type[RequiredCapabilities]], RequiredCapabilities],
) -> Callable[[type[RequiredCapabilities]], RequiredCapabilities]:
    @wraps(build)
    def minting(cls: type[RequiredCapabilities]) -> RequiredCapabilities:
        token = _MINTING_KERNEL_REQUIREMENT.set(True)
        try:
            return build(cls)
        finally:
            _MINTING_KERNEL_REQUIREMENT.reset(token)

    return minting


@dataclass(frozen=True)
class Authority:
    """A permit and an actor, bound once at a construction seam."""

    permit: WritePermit
    actor: str

    def __post_init__(self) -> None:
        if type(self.permit) is not WritePermit:
            raise TypeError("permit must be a WritePermit")
        require_actor(self.actor)

    def require(self, family: str, kinds: Iterable[str] = ()) -> None:
        """Refuse before any effect, naming the family or the first missing
        kind in the caller's order. No other outcome."""
        if family not in ACT_FAMILIES:
            raise ValueError(f"{family!r} is not an act family")
        if family not in self.permit.act_families:
            raise PermitExceeded(PermitFact("family", family), self.permit.summary())
        for kind in kinds:
            if kind in KIND_ACTS:
                permitted = kind in self.permit.kinds
            else:
                permitted = self.permit.ungoverned and family == "corpus-write"
            if not permitted:
                raise PermitExceeded(PermitFact("kind", kind), self.permit.summary())


# The read door's authority: the empty permit, so every act on a `World`
# opened through `root.open_world_read` refuses on its family before any effect,
# and an actor no record can ever carry, because no act under it runs.
READ_ONLY = Authority(WritePermit(frozenset(), frozenset()), "read-only")


@dataclass(frozen=True)
class RequiredCapabilities:
    """What a declaration needs. Compiled to a permit whose families
    are exactly the selected routes; never a union over `KIND_ACTS`."""

    permit: WritePermit

    def __post_init__(self) -> None:
        if type(self.permit) is not WritePermit:
            raise TypeError("a requirement carries a WritePermit")
        kernel = _MINTING_KERNEL_REQUIREMENT.get() and self.permit in KERNEL_REQUIREMENTS
        if not self.permit.act_families <= COMMAND_REACHABLE_FAMILIES and not kernel:
            raise ValueError("a requirement names only command-reachable families")
        if self.permit.ungoverned:
            raise ValueError("a requirement never claims ungoverned kinds; a declaration names governed ones")

    @classmethod
    def none(cls) -> RequiredCapabilities:
        return cls(WritePermit(frozenset(), frozenset()))

    @classmethod
    def coordination(cls) -> RequiredCapabilities:
        return cls(WritePermit(frozenset(_ORDINARY_COORDINATION_KINDS), _CORPUS_WRITE))

    @classmethod
    def for_kinds(cls, kinds: Iterable[str], routes: Mapping[str, str]) -> RequiredCapabilities:
        declared = frozenset(kinds)
        unknown = sorted(declared - frozenset(KIND_ACTS))
        if unknown:
            raise ValueError(f"unknown kinds: {unknown}")
        stray = sorted(frozenset(routes) - declared)
        if stray:
            raise ValueError(f"routes name undeclared kinds: {stray}")
        families: set[str] = set()
        for kind in sorted(declared):
            admissible = KIND_ACTS[kind]
            if kind in routes:
                route = routes[kind]
                if route not in admissible:
                    raise ValueError(f"KIND_ACTS does not admit route {route!r} for {kind!r}")
            elif len(admissible) == 1:
                (route,) = admissible
            else:
                raise ValueError(f"{kind!r} admits more than one route; the declaration must select one")
            families.add(route)
        if not families <= COMMAND_REACHABLE_FAMILIES:
            # an ordinary declaration naming `publish` refuses, even
            # one that compiles to the kernel requirement's exact permit
            raise ValueError("a requirement names only command-reachable families")
        return cls(WritePermit(declared, frozenset(families)))

    @classmethod
    @_mints_the_kernel_requirement
    def publishes(cls) -> RequiredCapabilities:
        return cls(_PUBLICATION_PERMIT)

    @classmethod
    @_mints_the_kernel_requirement
    def sharing(cls) -> RequiredCapabilities:
        return cls(_SHARING_PERMIT)


def scoped_authority(required: RequiredCapabilities, actor: str) -> Authority:
    """A requirement's exact permit, bound to an actor its caller derived.

    A static test admits an `Authority(...)` construction in this module and
    nowhere else, and the writer session narrows an authority per
    invocation from a `RequiredCapabilities` it holds no `Authority` for. The
    permit is exactly `required.permit` — never widened, never defaulted — so
    this is the one construction seam, reached by the caller with no authority
    of its own to pass on.
    """
    if type(required) is not RequiredCapabilities:
        raise TypeError("scoped_authority binds a RequiredCapabilities")
    return Authority(required.permit, actor)


def permit_covers(ceiling: WritePermit, required: RequiredCapabilities) -> bool:
    """Subset inclusion on both dimensions and nothing else."""
    if type(ceiling) is not WritePermit or type(required) is not RequiredCapabilities:
        raise TypeError("permit_covers judges a WritePermit against a RequiredCapabilities")
    return (
        required.permit.kinds <= ceiling.kinds
        and required.permit.act_families <= ceiling.act_families
        and (not required.permit.ungoverned or ceiling.ungoverned)
    )
