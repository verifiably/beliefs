"""The two-root world-changing operations: `move` and `consolidate`.

This module **composes** two `CorpusWriter`s and subclasses neither: an
operation over two corpus roots cannot honestly be a method on an object bound
to one. `atoms` §12.2 keys an engine root on a corpus root, so two corpora are
two chains and two operation ports — these operations are never one
transaction, and every durable prefix is enumerated instead of pretending
otherwise.
"""

from __future__ import annotations

import secrets
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from pathlib import Path
from typing import Any

from nodes.core.node import Node
from nodes.core.relations import Relation

from beliefs import stored
from beliefs.corpus import EXCLUDED_MUTATION_KINDS as EXCLUDED_KINDS
from beliefs.corpus import CorpusWriter, _order_by_operation_lock
from beliefs.errors import (
    ActorMismatch,
    AddressDisagreement,
    ContractPinDisagreement,
    DatasetAddressDisagreement,
    DuplicateLocation,
    HistoryDisagreement,
    IdentityError,
    MalformedRecord,
    RelocationKindExcluded,
    RelocationRefused,
    RelocationTargetMissing,
    SameRootRefused,
    SourceAssertionRefused,
    SourceAssertionReplicasDisagree,
)
from beliefs.identity import v1
from beliefs.report import ActReport, Consolidated, Moved, OperationIntent
from beliefs.reservation import UNREAD
from beliefs.source_assertion import SourceAssertion, source_assertion_refusal


@contextmanager
def _both_locks(first: CorpusWriter, second: CorpusWriter) -> Iterator[None]:
    """Both roots' operation locks, each distinct root once, in sorted order."""
    writers = {second.root: second, first.root: first}
    with ExitStack() as stack:
        for root in _order_by_operation_lock((first.root, second.root)):
            stack.enter_context(writers[root]._operation)
        yield


def _refuse_same_root(first: CorpusWriter, second: CorpusWriter) -> None:
    if Path(first.root).resolve() == Path(second.root).resolve():
        raise SameRootRefused(f"both positions resolve to corpus root {first.root}")


def _refuse_actor_disagreement(first: CorpusWriter, second: CorpusWriter) -> None:
    if first.authority.actor != second.authority.actor:
        raise ActorMismatch(
            f"the two writers bind different actors: {first.authority.actor!r} and {second.authority.actor!r}"
        )


def _refuse_excluded_kind(node: Node) -> None:
    if node.kind in EXCLUDED_KINDS:
        raise RelocationKindExcluded(f"{node.id}: kind {node.kind!r} is excluded from relocation")


def _refuse_contract_disagreement(node: Node, source: CorpusWriter, destination: CorpusWriter) -> None:
    source_pins = source.manifest_pins()
    destination_pins = destination.manifest_pins()
    if source_pins.science_contract != destination_pins.science_contract:
        raise ContractPinDisagreement(f"{node.id}: source and destination pin different science contracts")
    for namespace in sorted(stored.used_facet_namespaces(node)):
        if (
            namespace not in source_pins.domains
            or destination_pins.domains.get(namespace) != source_pins.domains[namespace]
        ):
            raise ContractPinDisagreement(f"{node.id}: source and destination disagree on used namespace {namespace!r}")


def move(
    source: CorpusWriter,
    destination: CorpusWriter,
    ref: str,
    *,
    observer: str,
    instrument: str,
    opened_at: str,
    closed_at: str,
) -> tuple[Node, ActReport, ActReport]:
    """Move one record destination-first and report once in each root."""
    _refuse_actor_disagreement(source, destination)
    with _both_locks(source, destination):
        source._require_pins_agree()
        destination._require_pins_agree()
        _refuse_same_root(source, destination)
        resolved = source.read_view.resolve(ref)
        if resolved is None:
            raise RelocationTargetMissing(f"{ref!r}: source holds no resolving record")
        node = source.read_view.get(resolved)
        _refuse_excluded_kind(node)
        _refuse_contract_disagreement(node, source, destination)
        if destination.read_view.resolve(node.id) == node.id:
            raise DuplicateLocation(f"{node.id}: destination already holds this canonical address")
        destination._preflight_add_locked(node, provenance=True)
        for position, writer in (("source", source), ("destination", destination)):
            if writer._operation_port is None:
                raise RelocationRefused(f"{position} corpus has no operation port; move is a boundary operation")

        token = secrets.token_hex(16)
        destination.authority.require("corpus-write", (node.kind, "act-report"))
        source.authority.require("corpus-write", (node.kind, "act-report"))
        intent = OperationIntent("move", token, source.authority.actor)
        outcome = Moved(source.corpus_id, destination.corpus_id, node.id)
        report_fields = {
            "subject": node.id,
            "observer": observer,
            "instrument": instrument,
            "opened_at": opened_at,
            "closed_at": closed_at,
            "outcome": outcome,
        }
        destination_report = destination._relocation_report(intent, **report_fields)
        source_report = source._relocation_report(intent, **report_fields)
        destination_report_op = destination._create_op(stored.act_report_node(destination_report))
        source_report_op = source._create_op(stored.act_report_node(source_report))

        destination_intent = destination._append_operation_intent(intent.kind, intent.event_token, intent.actor)
        source_intent = source._append_operation_intent(intent.kind, intent.event_token, intent.actor)
        moved = destination._add_locked(node, provenance=True)
        source._delete_locked(node.id)
        destination._publish_operation_report(
            destination_report,
            destination_intent,
            operation=destination_report_op,
        )
        source._publish_operation_report(
            source_report,
            source_intent,
            operation=source_report_op,
        )
        return moved, destination_report, source_report


def _relation_key(relation: Relation) -> tuple[str, str, str]:
    return relation.source, relation.predicate, relation.target


def _reconcile(survivor: Node, loser: Node, *, correction_entries: list[dict[str, Any]] | None = None) -> Node:
    relations: dict[tuple[str, str, str], Relation] = {}
    for relation in (*survivor.relations, *loser.relations):
        relations.setdefault(_relation_key(relation), relation)
    facets = stored.union_lineage_bases(survivor, loser)
    if correction_entries is not None:  # a source
        if correction_entries:
            facets[stored.IDENTIFIER_CORRECTION_FACET] = {"entries": correction_entries}
        else:
            facets.pop(stored.IDENTIFIER_CORRECTION_FACET, None)
    unstamped = survivor.model_copy(
        update={
            "relations": [relations[key] for key in sorted(relations)],
            "deprecated_ids": sorted({*survivor.deprecated_ids, *loser.deprecated_ids}),
            "facets": facets,
        }
    )
    return stored.stamp_semantic_identity(unstamped) if unstamped.kind in stored.SEMANTIC_DOMAINS else unstamped


def _check_source_assertion_replicas(
    keep_node: Node,
    keep_writer: CorpusWriter,
    other_node: Node,
    other_writer: CorpusWriter,
) -> None:
    """Validate both `source-assertion` replicas whole, then match judgment and live source."""
    decoded: dict[str, SourceAssertion] = {}
    for position, node, writer in (
        ("keep", keep_node, keep_writer),
        ("other", other_node, other_writer),
    ):
        try:
            value = stored.source_assertion_value(node)
        except MalformedRecord as caught:
            raise SourceAssertionRefused(
                "source-assertion-malformed",
                f"{node.id}: the {position} replica in {writer.corpus_id}: {caught}",
            ) from caught
        refusal = source_assertion_refusal(value, node.relations, kind_of=lambda _ref: UNREAD)
        if refusal is not None:
            raise SourceAssertionRefused(
                refusal.code,
                f"{node.id}: the {position} replica in {writer.corpus_id}: {refusal.detail}",
            )
        decoded[position] = value

    keep_val, other_val = decoded["keep"], decoded["other"]
    if (keep_val.read, keep_val.bears_on) != (other_val.read, other_val.bears_on):
        raise SourceAssertionReplicasDisagree(
            f"{keep_node.id}: the keep replica in {keep_writer.corpus_id} and the other replica in "
            f"{other_writer.corpus_id} disagree on reading or proposition bearing"
        )

    with keep_writer._citing():
        view = keep_writer._citation_view()
        live_sources: dict[str, str] = {}
        for position, target in (("keep", keep_val.source), ("other", other_val.source)):
            live = view.resolve(target)
            if live is None or not view.holds(live):
                raise SourceAssertionReplicasDisagree(
                    f"{keep_node.id}: the {position} replica's source {target!r} does not resolve in "
                    f"keep corpus {keep_writer.corpus_id}"
                )
            target_node = view.get(live)
            if target_node.kind != "source":
                raise SourceAssertionReplicasDisagree(
                    f"{keep_node.id}: the {position} replica's source {target!r} resolves to {live} "
                    f"(kind {target_node.kind!r}, not 'source') in keep corpus {keep_writer.corpus_id}"
                )
            live_sources[position] = live
        if live_sources["keep"] != live_sources["other"]:
            raise SourceAssertionReplicasDisagree(
                f"{keep_node.id}: the keep replica anchors in {live_sources['keep']} while the other "
                f"replica anchors in {live_sources['other']} in keep corpus {keep_writer.corpus_id}"
            )


def _merge_source_assertion(keep_node: Node, other_node: Node) -> Node:
    """Restamp `keep_node` with united `deprecated_ids`, keeping its facet and single edge."""
    unstamped = keep_node.model_copy(
        update={
            "deprecated_ids": sorted({*keep_node.deprecated_ids, *other_node.deprecated_ids}),
            "facets": dict(keep_node.facets),
        }
    )
    return stored.stamp_semantic_identity(unstamped)


def _merge_retraction(keep_node: Node, other_node: Node) -> Node:
    """Restamp `keep_node` with united `deprecated_ids`, preserving its controlled retraction shape."""
    unstamped = keep_node.model_copy(
        update={
            "deprecated_ids": sorted({*keep_node.deprecated_ids, *other_node.deprecated_ids}),
            "facets": dict(keep_node.facets),
            "relations": list(keep_node.relations),
        }
    )
    return stored.stamp_semantic_identity(unstamped)


def consolidate(
    keep: tuple[CorpusWriter, str],
    other: tuple[CorpusWriter, str],
    *,
    rationale: str,
    observer: str,
    instrument: str,
    opened_at: str,
    closed_at: str,
) -> tuple[Node, ActReport, ActReport]:
    """Consolidate one duplicate location into `keep` and report in both roots."""
    keep_writer, keep_ref = keep
    other_writer, other_ref = other
    _refuse_actor_disagreement(keep_writer, other_writer)
    with _both_locks(keep_writer, other_writer):
        keep_writer._require_pins_agree()
        other_writer._require_pins_agree()
        _refuse_same_root(keep_writer, other_writer)
        keep_id = keep_writer.read_view.resolve(keep_ref)
        if keep_id is None:
            raise RelocationTargetMissing(f"{keep_ref!r}: keep corpus holds no resolving record")
        other_id = other_writer.read_view.resolve(other_ref)
        if other_id is None:
            raise RelocationTargetMissing(f"{other_ref!r}: other corpus holds no resolving record")
        keep_node = keep_writer.read_view.get(keep_id)
        other_node = other_writer.read_view.get(other_id)
        _refuse_excluded_kind(keep_node)
        _refuse_excluded_kind(other_node)
        if keep_node.id != other_node.id:
            raise AddressDisagreement(
                f"{keep_node.id} and {other_node.id}: consolidation requires one canonical address"
            )
        if not isinstance(rationale, str) or not rationale:
            raise RelocationRefused("consolidate: rationale is a non-empty, canonically encodable string")
        try:
            v1.encode(rationale)
        except IdentityError as caught:
            raise RelocationRefused("consolidate: rationale is a non-empty, canonically encodable string") from caught
        # Constructed before the merge so a consolidation entry carries this operation's
        # token; appended to either root only after every preflight below.
        intent = OperationIntent("consolidate", secrets.token_hex(16), keep_writer.authority.actor)
        correction_entries: list[dict[str, Any]] | None = None
        if keep_node.kind == "source":
            keep_map = keep_node.facets[stored.SOURCE_FACET]["identifiers"]
            other_map = other_node.facets[stored.SOURCE_FACET]["identifiers"]
            if keep_map != other_map:
                differing = sorted({*keep_map, *other_map} - {s for s in keep_map if other_map.get(s) == keep_map[s]})
                raise HistoryDisagreement(
                    f"{keep_node.id}: the two replicas carry different identifier maps ({', '.join(differing)})"
                )
            correction_entries = stored.reconcile_correction_histories(
                keep_node.facets.get(stored.IDENTIFIER_CORRECTION_FACET, {"entries": []})["entries"],
                other_node.facets.get(stored.IDENTIFIER_CORRECTION_FACET, {"entries": []})["entries"],
                actor=keep_writer.authority.actor,
                grounds=rationale,
                event_token=intent.event_token,
            )
        if keep_node.kind == "dataset":
            for position, node, writer in (
                ("keep", keep_node, keep_writer),
                ("other", other_node, other_writer),
            ):
                address = stored.dataset_address_of(node)
                if node.id != address:
                    raise DatasetAddressDisagreement(
                        f"{node.id}: the {position} replica in {writer.corpus_id} derives {address}; "
                        "consolidate judges both declarations before it discards one"
                    )
        if keep_node.kind == "dataset-overlap":
            # Reconciliation unions edges and stamps the result. It could hide a broken replica.
            keep_writer._preflight_replace_locked(keep_node, provenance=True)
            other_writer._preflight_replace_locked(other_node, provenance=True)
        if keep_node.kind == "source-assertion":
            _check_source_assertion_replicas(keep_node, keep_writer, other_node, other_writer)
        if keep_node.kind == "retraction":
            CorpusWriter._validated_retraction(keep_node)
            CorpusWriter._validated_retraction(other_node)
        _refuse_contract_disagreement(other_node, other_writer, keep_writer)
        if keep_node.kind == "source-assertion":
            merged = _merge_source_assertion(keep_node, other_node)
        elif keep_node.kind == "retraction":
            merged = _merge_retraction(keep_node, other_node)
        else:
            merged = _reconcile(keep_node, other_node, correction_entries=correction_entries)
        keep_writer._preflight_replace_locked(merged, provenance=True)
        for position, writer in (("keep", keep_writer), ("other", other_writer)):
            if writer._operation_port is None:
                raise RelocationRefused(f"{position} corpus has no operation port; consolidate is a boundary operation")

        keep_writer.authority.require("corpus-write", (merged.kind, "act-report"))
        other_writer.authority.require("corpus-write", (other_node.kind, "act-report"))
        outcome = Consolidated(
            keep_writer.corpus_id,
            keep_node.id,
            other_writer.corpus_id,
            other_node.id,
            () if keep_node.uid == other_node.uid else (other_node.uid,),
            rationale,
        )
        report_fields = {
            "subject": keep_node.id,
            "observer": observer,
            "instrument": instrument,
            "opened_at": opened_at,
            "closed_at": closed_at,
            "outcome": outcome,
        }
        keep_report = keep_writer._relocation_report(intent, **report_fields)
        other_report = other_writer._relocation_report(intent, **report_fields)
        keep_report_op = keep_writer._create_op(stored.act_report_node(keep_report))
        other_report_op = other_writer._create_op(stored.act_report_node(other_report))

        keep_intent = keep_writer._append_operation_intent(intent.kind, intent.event_token, intent.actor)
        other_intent = other_writer._append_operation_intent(intent.kind, intent.event_token, intent.actor)
        survivor = keep_writer._replace_locked(merged, provenance=True)
        other_writer._delete_locked(other_node.id)
        keep_writer._publish_operation_report(keep_report, keep_intent, operation=keep_report_op)
        other_writer._publish_operation_report(other_report, other_intent, operation=other_report_op)
        return survivor, keep_report, other_report
