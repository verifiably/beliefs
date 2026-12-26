"""Distinguish a live publication prefix from direct writes when the log permits."""

from nodes.core.node import Node

from beliefs import root, stored
from beliefs.publication import MARKER_KIND, marker_consistent
from beliefs.world._log.replay import CORPUS_MANIFEST

from ._model import Origin
from ._replay import Timeline
from ._transfers import original_node


def staging(timeline: Timeline, nodes: dict[str, Node]) -> dict[int, Origin]:
    events = timeline.transitions
    if not events or CORPUS_MANIFEST not in events[0].creations:
        return {}
    possible: dict[int, Origin] = {}
    ids: list[str] = []
    first_intent = next(iter(timeline.intents.values()), None)
    for event in events[1:]:
        reg = event.registration
        if (
            (first_intent and first_intent[0] < event.index)
            or reg.fulfills is not None
            or reg.consumer_tag != root.CONSUMER_TAG
            or len(event.creations) != 1
            or len(reg.final) != 1
        ):
            break
        path = next(iter(event.creations))
        node = nodes.get(path) if timeline.current.get(path) is event else None
        if node is not None and node.kind == MARKER_KIND:
            if (
                len(ids) == len(possible)
                and original_node(event, timeline, nodes) is not None
                and marker_consistent(node)
                and node.facets[stored.COORDINATION_FACET]["selection"] == ids
            ):
                return dict.fromkeys([*possible, event.index], "publication")
            possible[event.index] = "unestablished"
            break
        if node is not None:
            if node.kind not in stored.WORLD_KINDS or (ids and node.id <= ids[-1]):
                break
            ids.append(node.id)
        possible[event.index] = "unestablished"
    return possible
