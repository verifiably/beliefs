"""Pure, view-free relation signature checks and assessment edge mirroring.

Implements the static relation signature rules (relation endpoint enforcement
design, sections 4.1, 4.2 and 4.5): one shared check consumed by the write
boundary, the audit, publication preview and the run-record builder.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass

from nodes.core.node import Node

from beliefs import stored
from beliefs.errors import RelationSignatureRefused, SignatureRefused
from beliefs.profile import ProfileSpec

__all__ = [
    "ASSESSMENT_EDGE_MISMATCH",
    "RelationFault",
    "assessment_edges_mismatch",
    "refuse_relations",
    "relation_faults",
    "spelled_kind",
]

ASSESSMENT_EDGE_MISMATCH = "assessment-edge-mismatch"

_UNDECLARED_PREDICATE, _UNOWNED_EDGE, _SOURCE_KIND, _TARGET_KIND = RelationSignatureRefused.REASONS
_CHECKED_ROLES = ("world", "prose")


@dataclass(frozen=True)
class RelationFault:
    """One relation on a record that violates its compiled profile's signature."""

    reason: str
    predicate: str
    source: str
    target: str


def spelled_kind(ref: str) -> str | None:
    """Return the kind prefix before the first colon when both parts of `<kind>:<local>` are non-empty."""
    kind, sep, local = ref.partition(":")
    if sep and kind and local:
        return kind
    return None


def relation_faults(node: Node, profile: ProfileSpec) -> tuple[RelationFault, ...]:
    """Return relation signature faults on `node` in stored order, at most one per relation."""
    compiled_kind = profile.kinds.get(node.kind)
    if compiled_kind is None or compiled_kind.role not in _CHECKED_ROLES:
        return ()

    is_prose = compiled_kind.role == "prose"
    own_ids = frozenset((node.id, *node.deprecated_ids))
    faults: list[RelationFault] = []

    for rel in node.relations:
        decl = profile.relations.get(rel.predicate)
        if decl is None:
            if is_prose:
                continue
            faults.append(RelationFault(_UNDECLARED_PREDICATE, rel.predicate, rel.source, rel.target))
            continue

        if rel.source not in own_ids:
            faults.append(RelationFault(_UNOWNED_EDGE, rel.predicate, rel.source, rel.target))
            continue

        source_kind = node.kind
        if source_kind not in decl.sources:
            faults.append(RelationFault(_SOURCE_KIND, rel.predicate, rel.source, rel.target))
            continue

        target_kind = node.kind if rel.target in own_ids else spelled_kind(rel.target)
        if target_kind is None or target_kind not in decl.targets or (decl.same_kind and target_kind != source_kind):
            faults.append(RelationFault(_TARGET_KIND, rel.predicate, rel.source, rel.target))

    return tuple(faults)


def assessment_edges_mismatch(node: Node) -> bool:
    """Return True when an assessment's relations differ as a multiset from its facet's proposition and run."""
    if node.kind != "assessment":
        return False
    facet = node.facets.get(stored.ASSESSMENT_FACET)
    if not isinstance(facet, Mapping):
        return False
    proposition = facet.get("proposition")
    run = facet.get("run")
    if not isinstance(proposition, str) or not isinstance(run, str):
        return False
    actual = sorted((rel.source, rel.predicate, rel.target) for rel in node.relations)
    expected = sorted(
        (
            (node.id, stored.ASSESSES, proposition),
            (node.id, stored.PRODUCED_BY, run),
        )
    )
    return actual != expected


def refuse_relations(node: Node, profile: ProfileSpec) -> None:
    """Raise on the first signature fault, else on an assessment edge mismatch."""
    faults = relation_faults(node, profile)
    if faults:
        fault = faults[0]
        raise RelationSignatureRefused(
            f"{node.id}: {fault.reason}: {fault.source} {fault.predicate} {fault.target}",
            reason=fault.reason,
            predicate=fault.predicate,
            source=fault.source,
            target=fault.target,
        )
    if assessment_edges_mismatch(node):
        raise SignatureRefused(f"{node.id}: {ASSESSMENT_EDGE_MISMATCH}: relations do not match assessment facet")
