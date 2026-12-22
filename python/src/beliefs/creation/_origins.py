"""Classify local creations without crediting an ambiguous transfer or staging prefix."""

from nodes.core.node import Node

from beliefs import root
from beliefs.intents.shapes import DecodedIntent, Unrecognized, decode_intent
from beliefs.publication import MARKER_KIND
from beliefs.report import OperationIntent

from ._commands import matches_command
from ._model import Origin, RecordCreation
from ._replay import Timeline
from ._staging import staging
from ._transfers import Window, match


def _evidence(corpus_id: str, timeline: Timeline, nodes: dict[str, Node]) -> dict[int, Origin]:
    """Only unlinked writes inside a transfer window can be its payload."""
    evidence: dict[int, Origin] = {}
    commands: dict[str, DecodedIntent] = {}
    windows: dict[str, Window] = {}
    intents = iter(timeline.intents.values())
    pending = next(intents, None)
    for event in timeline.transitions:
        while pending and pending[0] < event.index:
            _, entry = pending
            pending = next(intents, None)
            try:
                decoded = decode_intent(entry.digest, entry.payload)
            except RecursionError:
                # Opaque payloads can exceed the JSON or canonical decoder's nesting limit.
                decoded = None
            if decoded is None or isinstance(decoded, Unrecognized):
                intent = None
            elif isinstance(decoded.value, OperationIntent) and decoded.value.kind in {"import", "move", "consolidate"}:
                intent = decoded.value
            else:
                commands[entry.digest] = decoded
                continue
            if len(windows) == 1:
                next(iter(windows.values())).ambiguous = True
            windows[entry.digest] = Window(intent, ambiguous=bool(windows))

        reg = event.registration
        linked = reg.fulfills
        origin: Origin = "unestablished"
        if linked is not None:
            window = windows.pop(linked, None)
            if window is not None:
                origin = match(window, event, timeline, nodes, corpus_id)
                for payload in window.members:
                    evidence[payload.index] = origin
            elif (
                linked in commands
                and reg.consumer_tag == root.CONSUMER_TAG
                and matches_command(commands[linked], event, timeline, nodes)
            ):
                origin = "ordinary"
        elif windows:
            if len(windows) == 1:
                next(iter(windows.values())).members.append(event)
        elif reg.consumer_tag == root.CONSUMER_TAG and len(event.creations) == len(reg.final) == 1:
            origin = "ordinary"
        elif reg.consumer_tag == root.CONSUMER_TAG and event.replacements and not event.creations:
            # A simple edit leaves the lifetime's earlier origin alone.
            origin = "ordinary"
        evidence[event.index] = origin
    return evidence


def classify_records(
    corpus_id: str, timeline: Timeline, nodes: dict[str, Node], lifecycle: str, fork: bool
) -> tuple[RecordCreation, ...]:
    if lifecycle in {"read-only-serviceable", "read-only-unserviceable"}:
        return tuple(
            RecordCreation(n.id, n.uid, None, None, "replica-baseline")
            for n in sorted(nodes.values(), key=lambda n: n.id)
        )

    evidence = _evidence(corpus_id, timeline, nodes)
    if not fork:
        evidence.update(staging(timeline, nodes))

    replacements: dict[str, Origin] = {}
    for event in timeline.transitions:
        effect = evidence[event.index]
        if effect == "ordinary":
            continue
        for path in event.replacements:
            birth = timeline.current.get(path)
            if birth is None or birth.index < event.index:
                replacements[path] = effect

    rows = []
    for path, node in sorted(nodes.items(), key=lambda pair: pair[1].id):
        birth = timeline.current[path]
        origin: Origin = "unestablished"
        if birth is None:
            if fork:
                origin = "fork-baseline"
        elif not birth.deletions:
            origin = evidence[birth.index]
        if node.kind == MARKER_KIND and origin == "ordinary":
            origin = "unestablished"
        if path in replacements:
            origin = replacements[path]
            if origin == "consolidation":
                birth = None
        rows.append(
            RecordCreation(
                node.id, node.uid, birth.registration.digest if birth else None, birth.index if birth else None, origin
            )
        )
    return tuple(rows)
