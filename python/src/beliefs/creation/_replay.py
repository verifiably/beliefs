"""Apply committed transitions once, retaining the current lifetime of each file."""

from dataclasses import dataclass

from beliefs.coordination import MomentSeam
from beliefs.world.logmodel import IntentEntryView, RegisteredEntryView, SettledEntryView, WellFormedView

from ._model import OrderUnavailable


@dataclass(frozen=True)
class Transition:
    index: int
    registration: RegisteredEntryView
    creations: frozenset[str]
    deletions: frozenset[str]
    replacements: frozenset[str]


@dataclass(frozen=True)
class Timeline:
    intents: dict[str, tuple[int, IntentEntryView]]
    transitions: list[Transition]
    # None denotes a surviving genesis file. Deleted paths have no entry.
    current: dict[str, Transition | None]


def replay(
    corpus_id: str, chain: WellFormedView, files: dict[str, object], seam: MomentSeam
) -> Timeline | OrderUnavailable:
    """Like coordination's settlement fold, but keep indices and allow mutable paths."""
    absent = seam.absent_state
    state = dict(chain.genesis.baseline)
    current: dict[str, Transition | None] = {p: None for p, s in state.items() if seam.is_file(s)}
    transitions: list[Transition] = []
    intents: dict[str, tuple[int, IntentEntryView]] = {}
    registrations: dict[str, RegisteredEntryView] = {}
    for index, entry in enumerate(chain.entries):
        if isinstance(entry, IntentEntryView):
            intents[entry.digest] = (index, entry)
        elif isinstance(entry, RegisteredEntryView):
            registrations[entry.digest] = entry
        elif isinstance(entry, SettledEntryView) and entry.committed:
            reg = registrations[entry.registration]
            initial = dict(reg.initial)
            for path, previous in initial.items():
                if state.get(path, absent) != previous:
                    return OrderUnavailable(
                        "history-violated", corpus_id, f"{path}: initial differs at settlement {index}"
                    )
            # Same predicate as coordination._creates, indexing each bundle only once.
            written = frozenset(p for p, s in reg.final if seam.is_file(s))
            created = frozenset(p for p in written if initial.get(p, absent) == absent)
            deleted = frozenset(p for p, s in reg.final if s == absent and seam.is_file(initial.get(p, absent)))
            event = Transition(index, reg, created, deleted, written - created)
            transitions.append(event)
            for path in deleted:
                current.pop(path, None)
            for path in created:
                current[path] = event
            state.update(reg.final)
    for path in files.keys() | state.keys():
        if state.get(path, absent) != files.get(path, absent):
            return OrderUnavailable("history-violated", corpus_id, f"{path}: surface differs at {chain.tip}")
    if current.keys() != files.keys():
        return OrderUnavailable("history-violated", corpus_id, "surface includes a path without a file lifetime")
    return Timeline(intents, transitions, current)
