"""A seal's `standing` and `unsettled`, read from one holdings reduction.

`seal_acquisition` takes both as a caller precondition it does not establish
(`docs/writes.md`, "Sealing an acquisition"). Reading them here, from the same
`(active, blocked)` pair, keeps a caller from omitting a head (left contested
beside the seal's `found`) or an unsettled location (left blocked)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import cast

from beliefs import stored
from beliefs.corpus import ReadView
from beliefs.errors import AcquisitionRefused
from beliefs.holdings.records import HoldingsObservation

__all__ = ["seal_heads"]

_UNSETTLED = "unsettled"


def _resolved(row: Mapping[str, object], views: Sequence[ReadView]) -> HoldingsObservation:
    location = cast(str, row["location"])
    ref = "holdings-observation:" + cast(str, row["head"])
    found = [stored.holdings_observation_value(view.get(ref)) for view in views if view.holds(ref)]
    if not found:
        raise AcquisitionRefused(f"no read view holds the reduced head {ref} at {location}")
    if any(value != found[0] for value in found[1:]):
        raise AcquisitionRefused(f"read views disagree on the reduced head {ref} at {location}")
    if found[0].location.canonical() != location:
        raise AcquisitionRefused(f"the reduced head {ref} observes another location than {location}")
    return found[0]


def seal_heads(
    active: Sequence[Mapping[str, object]],
    blocked: Sequence[Mapping[str, object]],
    views: Iterable[ReadView],
    *,
    locations: Iterable[str] | None = None,
) -> tuple[dict[str, tuple[HoldingsObservation, ...]], frozenset[str]]:
    """`(standing, unsettled)` for a seal, from one reduction's `active` and
    `blocked` outputs and read views covering every corpus it reduced.

    `standing` maps each location to its current head observations, active or
    blocked, each resolved in whichever view holds it; `unsettled` is the
    locations the reduction blocks as unsettled, headless or not. `locations`
    (canonical) narrows both, and each named location appears in `standing`,
    with `()` when it has no head; without it every location with a head
    appears, and a headless unsettled location appears only in `unsettled`.
    A head no view holds, that the views disagree on, or that observes another
    location raises `AcquisitionRefused`: the views do not cover the reduction.
    Reads only; detached inspection keeps the reduction itself write-free."""
    views = tuple(views)
    wanted = None if locations is None else frozenset(locations)
    standing: dict[str, tuple[HoldingsObservation, ...]] = {location: () for location in wanted or ()}
    unsettled: frozenset[str] = frozenset()
    rows = list(active)
    for entry in blocked:
        location = cast(str, entry["location"])
        if wanted is not None and location not in wanted:
            continue
        if _UNSETTLED in cast(Sequence[str], entry["reasons"]):
            unsettled = unsettled | {location}
        rows.extend(cast(Sequence[Mapping[str, object]], entry["heads"]))
    for row in rows:
        location = cast(str, row["location"])
        if wanted is not None and location not in wanted:
            continue
        standing[location] = (*standing.get(location, ()), _resolved(row, views))
    return standing, unsettled
