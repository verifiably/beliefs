"""Qualify the observer and publication records of a linked command."""

from nodes.core.frontmatter import node_to_markdown
from nodes.core.node import Node

from beliefs import root, stored
from beliefs.errors import MalformedRecord
from beliefs.intents.publish import PublishIntent
from beliefs.intents.shapes import DecodedIntent, ObservationEvidence, mismatch
from beliefs.publication import BINDING_KIND, binding_address, binding_record, publication_content_malformed

from ._replay import Timeline, Transition
from ._transfers import original_node


def matches_command(intent: DecodedIntent, event: Transition, timeline: Timeline, nodes: dict[str, Node]) -> bool:
    """Only holdings and publication need a specific local bundle beyond the command link."""
    try:
        if intent.shape == "holdings":
            node = original_node(event, timeline, nodes)
            if node is None or node.kind != "holdings-observation":
                return False
            observation = stored.holdings_observation_value(node)
            evidence = ObservationEvidence(observation.location.canonical(), observation.event_token)
            return node.id == f"holdings-observation:{observation.identity()}" and mismatch(intent, evidence) is None
        if isinstance(intent.value, PublishIntent):
            return _matches_publish(intent.value, event, timeline, nodes)
    except MalformedRecord:
        return False
    return True


def _matches_publish(intent: PublishIntent, event: Transition, timeline: Timeline, nodes: dict[str, Node]) -> bool:
    final = event.registration.final
    if len(final) not in (1, 2) or len(event.creations) != len(final):
        return False
    bundle: dict[str, Node] = {}
    for path, state in final:
        node = nodes.get(path)
        if node is None or timeline.current.get(path) is not event or node.kind in bundle:
            return False
        if not root.moment_seam().file_matches(state, node_to_markdown(node).encode()):
            return False
        bundle[node.kind] = node
    report = bundle.get("act-report")
    if report is None:
        return False
    facet = stored.act_report_facet(report)
    if (facet["operation"], facet["actor"], facet["event_token"]) != ("publish", intent.actor, intent.event_token):
        return False
    terminal = facet["entries"][-1]
    if terminal["subject"] != str(binding_address(intent.view, intent.destination)):
        return False
    outcome = terminal["outcome"]
    if outcome["type"] != "bound":
        return len(bundle) == 1
    binding = bundle.get(BINDING_KIND)
    if binding is None or binding.uid != outcome["binding"] or publication_content_malformed(binding):
        return False
    expected = binding_record(
        intent,
        corpus_id=outcome["corpus_id"],
        marker=outcome["marker"],
        artifact=binding.facets[stored.COORDINATION_FACET]["artifact"],
    )
    return binding == expected
