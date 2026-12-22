"""Proof of a local payload from its intent and committed terminal report."""

from dataclasses import dataclass, field

from nodes.core.errors import IdError
from nodes.core.frontmatter import node_to_markdown
from nodes.core.node import Node
from nodes.core.paths import path_for_node_id

from beliefs import root, stored
from beliefs.errors import MalformedRecord
from beliefs.report import OperationIntent

from ._model import Origin
from ._replay import Timeline, Transition


@dataclass
class Window:
    intent: OperationIntent | None
    members: list[Transition] = field(default_factory=list)
    ambiguous: bool = False


def original_node(event: Transition, timeline: Timeline, nodes: dict[str, Node]) -> Node | None:
    """A later incarnation at the same address cannot testify about this write."""
    reg = event.registration
    if len(event.creations) != 1 or len(reg.final) != 1 or reg.consumer_tag != root.CONSUMER_TAG:
        return None
    path, state = reg.final[0]
    node = nodes.get(path)
    if node is None or timeline.current.get(path) is not event:
        return None
    if not root.moment_seam().file_matches(state, node_to_markdown(node).encode()):
        return None
    return node


def match(window: Window, event: Transition, timeline: Timeline, nodes: dict[str, Node], corpus_id: str) -> Origin:
    intent = window.intent
    if window.ambiguous or intent is None or len(window.members) > 1:
        return "unestablished"
    node = original_node(event, timeline, nodes)
    if node is None or node.kind != "act-report":
        return "unestablished"
    try:
        facet = stored.act_report_facet(node)
    except MalformedRecord:
        return "unestablished"
    if (facet["operation"], facet["actor"], facet["event_token"]) != (
        intent.kind,
        intent.actor,
        intent.event_token,
    ) or len(facet["entries"]) != 1:
        return "unestablished"
    entry = facet["entries"][0]
    outcome = entry["outcome"]
    if not window.members:
        if (
            intent.kind == "import"
            and entry["kind"] == "record-import"
            and outcome["type"] == "imported-records"
            and not outcome["refs"]
            and outcome["findings"]
        ):
            return "import"
        return "unestablished"

    payload = window.members[0]
    if payload.registration.consumer_tag != root.CONSUMER_TAG:
        return "unestablished"
    try:
        if intent.kind == "import" and entry["kind"] == "record-import" and outcome["type"] == "imported-records":
            refs = outcome["refs"]
            if (
                refs
                and len(refs) == len(payload.registration.final)
                and {path_for_node_id(ref) for ref in refs} == payload.creations
            ):
                return "import"
        elif (
            entry["kind"] == "record-mutation"
            and entry.get("corpus") == corpus_id
            and len(payload.registration.final) == 1
        ):
            if (
                intent.kind == "move"
                and outcome["type"] == "moved"
                and outcome["source_corpus"] != outcome["destination_corpus"]
            ):
                path = path_for_node_id(outcome["ref"])
                if outcome["ref"] == entry["subject"] and (
                    (corpus_id == outcome["source_corpus"] and path in payload.deletions)
                    or (corpus_id == outcome["destination_corpus"] and path in payload.creations)
                ):
                    return "move"
            if (
                intent.kind == "consolidate"
                and outcome["type"] == "consolidated"
                and outcome["kept_corpus"] != outcome["other_corpus"]
                and outcome["kept_ref"] == outcome["other_ref"] == entry["subject"]
            ):
                path = path_for_node_id(outcome["kept_ref"])
                if (corpus_id == outcome["kept_corpus"] and path in payload.replacements) or (
                    corpus_id == outcome["other_corpus"] and path in payload.deletions
                ):
                    return "consolidation"
    except IdError:
        return "unestablished"
    return "unestablished"
