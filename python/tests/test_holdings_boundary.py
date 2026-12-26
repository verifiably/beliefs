"""The holdings acts boundary publishes only established store evidence."""

from __future__ import annotations

import ast
import inspect
import json
import shutil
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest
from atoms.chain.errors import ChainStateInvalid, PendingUnresolved
from atoms.core.errors import (
    CapabilityUnavailable,
    PreconditionRefused,
    ProjectApprovalRefused,
    SpecValidationError,
    TransactionHalted,
)
from authority import ACTOR, FULL, narrowed
from holdings_transport_fixtures import Scripted, scripted_seam
from nodes.core.errors import ExecutionError
from profiles import BASE

from beliefs import root as science_root
from beliefs.errors import MalformedRecord, PermitExceeded, PermitFact, StoreIdMismatch, StoreWriteRefused
from beliefs.holdings.boundary import (
    ActContext,
    InconclusiveAttempt,
    InconclusiveLook,
    PublishedLook,
    PublishedObservation,
    delete,
    intent_payload,
    look,
    move,
    recheck,
    recheck_tree,
    tree_write,
    write,
)
from beliefs.holdings.records import Absent, Found, Incomplete, StoreLocator, StoreTreeLocator, url_locator
from beliefs.holdings.seam import FileStateView, ReadUnestablishedView, StoreOutcomeView
from beliefs.holdings.transport import RetrievalBounds
from beliefs.root import (
    LifecycleState,
    holdings_seam,
    init_corpus_root,
    init_store_root,
    read_lifecycle_state,
    replicate_root,
    restore_root,
)
from beliefs.tree import TreeMember, make_tree, object_path, tree_digest, tree_file_bytes
from beliefs.world import anchors, verify
from beliefs.world.logmodel import IntentEntryView, RegisteredEntryView, WellFormedView


def context(certified_work):
    observer_root = certified_work / "observer"
    store_root = certified_work / "store"
    init_corpus_root(observer_root, authority=FULL)
    store_id = init_store_root(store_root, authority=FULL)
    return ActContext(
        observer_root, store_root, "observer", "instrument", FULL, holdings_seam(), profile=BASE
    ), store_id


def _chain_len(root):
    view = science_root._log_seam().inspect_registered(root)
    assert type(view) is WellFormedView
    return len(view.entries)


def test_a_permit_lacking_holdings_refuses_recheck_before_the_intent(certified_work):
    ctx, store_id = context(certified_work)
    ctx = replace(ctx, authority=narrowed(kinds=("holdings-observation",), families=("corpus-write",)))
    before = _chain_len(ctx.observer_root)
    with pytest.raises(PermitExceeded) as caught:
        recheck(ctx, StoreLocator(store_id, "held.bin"))
    assert caught.value.requirement == PermitFact("family", "holdings")
    assert _chain_len(ctx.observer_root) == before


def test_a_permit_lacking_the_observation_kind_refuses_write_before_any_store_effect(certified_work):
    ctx, store_id = context(certified_work)
    ctx = replace(ctx, authority=narrowed(families=("holdings",)))
    with pytest.raises(PermitExceeded) as caught:
        write(ctx, StoreLocator(store_id, "held.bin"), b"bytes")
    assert caught.value.requirement == PermitFact("kind", "holdings-observation")
    assert not (ctx.store_root / "held.bin").exists()


def test_the_exact_holdings_requirement_publishes(certified_work):
    ctx, store_id = context(certified_work)
    ctx = replace(ctx, authority=narrowed(kinds=("holdings-observation",), families=("holdings",)))
    assert write(ctx, StoreLocator(store_id, "held.bin"), b"bytes").record.outcome is not None


def test_the_holdings_intent_carries_the_bound_actor(certified_work):
    ctx, store_id = context(certified_work)
    assert ctx.actor == ACTOR
    ctx = replace(
        ctx,
        authority=narrowed(kinds=("holdings-observation",), families=("holdings",), actor="store-actor"),
    )
    assert ctx.actor == "store-actor"
    write(ctx, StoreLocator(store_id, "held.bin"), b"bytes")
    view = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert type(view) is WellFormedView
    intents = [entry for entry in view.entries if type(entry) is IntentEntryView]
    assert json.loads(intents[-1].payload)["actor"] == "store-actor"


def test_act_context_takes_no_actor_field():
    with pytest.raises(TypeError):
        ActContext(Path("a"), Path("b"), "observer", "instrument", "actor", holdings_seam(), profile=BASE)  # type: ignore[arg-type]


def test_recheck_publishes_found_with_the_hash_the_engine_observed(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "held.bin", b"held bytes", "f" * 64)

    result = recheck(ctx, StoreLocator(store_id, "held.bin"))

    assert isinstance(result, PublishedObservation)
    assert result.record.outcome == Found(f"sha256:{sha256(b'held bytes').hexdigest()}")


def test_recheck_publishes_absent_for_a_missing_path(certified_work):
    ctx, store_id = context(certified_work)

    result = recheck(ctx, StoreLocator(store_id, "missing.bin"))

    assert isinstance(result, PublishedObservation)
    assert result.record.outcome == Absent()


def test_recheck_appends_its_intent_before_reading(certified_work):
    ctx, store_id = context(certified_work)
    appended = False
    original_append = ctx.seam.append_intent
    original_read = ctx.seam.read_path

    def append(root, payload):
        nonlocal appended
        appended = True
        return original_append(root, payload)

    def read(root, path):
        assert appended
        return original_read(root, path)

    ctx = replace(ctx, seam=replace(ctx.seam, append_intent=append, read_path=read))

    recheck(ctx, StoreLocator(store_id, "missing.bin"))


def test_recheck_refuses_to_mint_from_a_detached_capture(certified_work):
    ctx, store_id = context(certified_work)
    location = StoreLocator(store_id, "held.bin")
    ctx.seam.store_write(ctx.store_root, location.relative_path, b"undamaged", "f" * 64)

    def detached(root, path):
        captured = science_root._log_seam().capture(root, (path,))
        assert tuple(name for name, _state in captured) == (path,)
        raise RuntimeError("a detached capture established nothing for this act")

    ctx = replace(ctx, seam=replace(ctx.seam, read_path=detached))
    with pytest.raises(RuntimeError, match="detached capture established nothing"):
        recheck(ctx, location)

    # Raw concurrent mutation is the cooperative-boundary limit, not a
    # detection claim: this construction keeps the store undamaged throughout.
    assert (ctx.store_root / location.relative_path).read_bytes() == b"undamaged"
    assert not (ctx.observer_root / "holdings-observation").exists()


def test_intent_payload_is_the_exact_canonical_json_shape():
    payload = intent_payload(
        location=StoreLocator("a" * 32, "held.bin"), act_kind="re-check", event_token="token", actor="actor"
    )

    assert (
        payload
        == b'{"actor":"actor","domain":"science.holdings-intent.v1","event_token":"token","kind":"re-check","location":{"relative_path":"held.bin","store_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","type":"store"}}'
    )
    assert set(json.loads(payload)) == {"actor", "domain", "event_token", "kind", "location"}
    assert set(json.loads(payload)["location"]) == {"relative_path", "store_id", "type"}


def test_store_tree_intent_payload_is_exact():
    payload = intent_payload(
        location=StoreTreeLocator("a" * 32, "b" * 64), act_kind="tree-write", event_token="token", actor="actor"
    )

    assert (
        payload
        == b'{"actor":"actor","domain":"science.holdings-intent.v1","event_token":"token","kind":"tree-write","location":{"store_id":"aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa","tree":"bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb","type":"store-tree"}}'
    )


@pytest.mark.parametrize(
    ("location", "kind"),
    [
        (StoreTreeLocator("a" * 32, "b" * 64), "write"),
        (StoreTreeLocator("a" * 32, "b" * 64), "delete"),
        (StoreLocator("a" * 32, "held.bin"), "tree-write"),
        (url_locator("https://example.org/data"), "tree-write"),
    ],
)
def test_intent_payload_refuses_a_kind_that_does_not_pair_with_the_location(location, kind):
    with pytest.raises(MalformedRecord):
        intent_payload(location=location, act_kind=kind, event_token="token", actor="actor")


def test_a_store_tree_recheck_intent_payload_is_admitted():
    payload = json.loads(
        intent_payload(
            location=StoreTreeLocator("a" * 32, "b" * 64), act_kind="re-check", event_token="token", actor="actor"
        )
    )

    assert payload["location"] == {"store_id": "a" * 32, "tree": "b" * 64, "type": "store-tree"}


@pytest.mark.parametrize(
    ("actor", "token", "kind", "error"),
    [
        ("", "token", "re-check", ValueError),
        ("actor", "", "re-check", MalformedRecord),
        ("actor", "token", "bad", MalformedRecord),
    ],
)
def test_intent_payload_refuses_malformed_public_values(actor, token, kind, error):
    with pytest.raises(error):
        intent_payload(location=StoreLocator("a" * 32, "held.bin"), act_kind=kind, event_token=token, actor=actor)


def test_recheck_on_a_metadata_less_store_reports_byte_locator_untested_and_mints_nothing(certified_work):
    ctx, store_id = context(certified_work)
    cold = certified_work / "cold"
    shutil.copytree(ctx.store_root, cold, symlinks=True)
    ctx = replace(ctx, store_root=cold)
    standing = recheck(replace(ctx, store_root=certified_work / "store"), StoreLocator(store_id, "missing.bin"))
    assert isinstance(standing, PublishedObservation)
    standing_identity = standing.record.identity()
    assert read_lifecycle_state(cold) is LifecycleState.METADATA_LESS

    result = recheck(ctx, StoreLocator(store_id, "missing.bin"), standing=(standing.record,))

    assert isinstance(result, InconclusiveAttempt)
    assert result.report == "byte-locator-untested"
    assert result.reason == "lifecycle-state"
    assert result.detail == ""
    assert standing.record.identity() == standing_identity
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    assert len([entry for entry in chain.entries if isinstance(entry, IntentEntryView)]) == 2
    assert len([entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]) == 1


def test_recheck_of_an_unserviceable_restored_root_mints_nothing_never_absent(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "held.bin", b"payload", "f" * 64)
    replica = certified_work / "replica"
    replicate_root(ctx.store_root, replica, authority=FULL)
    (replica / "held.bin").unlink()
    genesis, head = science_root.chain_head_reader()(ctx.store_root)
    carrier = verify.RegistryCarrier.from_record(
        anchors.LogHeadRecord(
            anchors.StoreSubject(store_id),
            genesis,
            head,
            anchors.AnchorActOrigin("observer"),
        )
    )

    report = restore_root(replica, anchors.StoreSubject(store_id), verify.ObserverSet((carrier,)), authority=FULL)

    assert report.outcome == "refuted"
    assert read_lifecycle_state(replica) is LifecycleState.READ_ONLY_UNSERVICEABLE
    ctx = replace(ctx, store_root=replica)

    result = recheck(ctx, StoreLocator(store_id, "held.bin"))

    assert isinstance(result, InconclusiveAttempt)
    assert result.report == "byte-locator-untested"
    assert result.reason == "lifecycle-state"
    assert result.detail == ""
    assert not (ctx.observer_root / "holdings-observation").exists()
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    assert len([entry for entry in chain.entries if isinstance(entry, IntentEntryView)]) == 1
    assert not [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]


def test_read_unestablished_reports_retrieval_failed_verbatim_and_mints_nothing(certified_work):
    ctx, store_id = context(certified_work)
    ctx = replace(
        ctx,
        seam=replace(
            ctx.seam,
            read_path=lambda _root, _path: ReadUnestablishedView("io-failure", "device returned EIO"),
        ),
    )

    result = recheck(ctx, StoreLocator(store_id, "held.bin"))

    assert result == InconclusiveAttempt("retrieval-failed", "io-failure", "device returned EIO")
    assert not (ctx.observer_root / "holdings-observation").exists()
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    assert len([entry for entry in chain.entries if isinstance(entry, IntentEntryView)]) == 1
    assert not [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]


def test_a_final_directory_is_established_neither(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "directory/payload.bin", b"held bytes", "f" * 64)

    result = recheck(ctx, StoreLocator(store_id, "directory"))

    assert isinstance(result, InconclusiveAttempt)
    assert result.report == "retrieval-failed"
    assert result.reason == "established-neither"
    assert result.detail == "directory"


def test_store_id_mismatch_refuses_after_the_intent(certified_work):
    ctx, store_id = context(certified_work)
    other = certified_work / "other"
    init_store_root(other, authority=FULL)
    ctx = replace(ctx, store_root=other)

    with pytest.raises(StoreIdMismatch):
        recheck(ctx, StoreLocator(store_id, "missing.bin"))

    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    assert len([entry for entry in chain.entries if isinstance(entry, IntentEntryView)]) == 1
    assert not [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]


def test_a_seam_raise_aborts_the_act_without_a_report(certified_work):
    ctx, store_id = context(certified_work)

    def raise_read(_root, _path):
        raise RuntimeError("engine alarm")

    ctx = replace(ctx, seam=replace(ctx.seam, read_path=raise_read))
    with pytest.raises(RuntimeError, match="engine alarm"):
        recheck(ctx, StoreLocator(store_id, "missing.bin"))
    assert not (ctx.observer_root / "holdings-observation").exists()
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    assert len([entry for entry in chain.entries if isinstance(entry, IntentEntryView)]) == 1
    assert not [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]


def test_publication_failure_after_an_established_outcome_raises(certified_work):
    ctx, store_id = context(certified_work)

    def raise_publish(_root, _plan, _fulfills):
        raise ExecutionError("cannot publish", index=None, applied=0)

    ctx = replace(ctx, seam=replace(ctx.seam, publish_fulfilling=raise_publish))
    with pytest.raises(ExecutionError, match="cannot publish"):
        recheck(ctx, StoreLocator(store_id, "missing.bin"))
    assert not (ctx.observer_root / "holdings-observation").exists()
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    assert len([entry for entry in chain.entries if isinstance(entry, IntentEntryView)]) == 1
    assert not [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]


def test_the_published_transaction_registers_the_stored_path(certified_work):
    ctx, store_id = context(certified_work)

    result = recheck(ctx, StoreLocator(store_id, "missing.bin"))

    assert isinstance(result, PublishedObservation)
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    registration = next(entry for entry in chain.entries if isinstance(entry, RegisteredEntryView))
    assert f"holdings-observation/{result.record.identity()}.md" in dict(registration.final)


def test_supersedes_carries_exactly_the_supplied_standing_heads(certified_work):
    ctx, store_id = context(certified_work)
    location = StoreLocator(store_id, "missing.bin")
    first = recheck(ctx, location)
    assert isinstance(first, PublishedObservation)

    second = recheck(ctx, location, standing=(first.record,))

    assert isinstance(second, PublishedObservation)
    assert second.record.supersedes == (first.record.identity(),)


def test_no_caller_supplied_fulfills_path_exists():
    for act in (recheck, write, delete, move):
        assert "fulfills" not in inspect.signature(act).parameters


def test_write_records_the_engine_final_row_not_the_payload_digest(certified_work):
    ctx, store_id = context(certified_work)
    doctored = "sha256:" + "d" * 64
    original_write = ctx.seam.store_write

    def write_with_doctored_evidence(root, path, content, intent):
        outcome = original_write(root, path, content, intent)
        return StoreOutcomeView(outcome.txid, ((path, FileStateView(doctored, 7)),), outcome.entry)

    ctx = replace(ctx, seam=replace(ctx.seam, store_write=write_with_doctored_evidence))
    result = write(ctx, StoreLocator(store_id, "held.bin"), b"payload")

    assert result.record.outcome == Found(doctored)


@pytest.mark.parametrize(
    ("final_states", "error"),
    [
        ((("held.bin", FileStateView("sha256:" + "d" * 64, 7)),), TypeError),
        ((), RuntimeError),
    ],
)
def test_delete_refuses_a_wrong_or_missing_final_row(certified_work, final_states, error):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "held.bin", b"payload", "f" * 64)
    original_delete = ctx.seam.store_delete

    def delete_with_adversarial_evidence(root, path, intent):
        outcome = original_delete(root, path, intent)
        return StoreOutcomeView(outcome.txid, final_states, outcome.entry)

    ctx = replace(ctx, seam=replace(ctx.seam, store_delete=delete_with_adversarial_evidence))

    with pytest.raises(error):
        delete(ctx, StoreLocator(store_id, "held.bin"))

    assert not (ctx.observer_root / "holdings-observation").exists()
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    intents = [entry for entry in chain.entries if isinstance(entry, IntentEntryView)]
    registrations = [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]
    assert len(intents) == 1
    assert not registrations


def test_delete_records_absent_from_the_final_row_never_the_return(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "held.bin", b"payload", "f" * 64)

    result = delete(ctx, StoreLocator(store_id, "held.bin"))

    assert isinstance(result, PublishedObservation)
    assert result.record.outcome == Absent()


def test_write_validates_expected_before_its_intent_or_mutation(certified_work):
    ctx, store_id = context(certified_work)

    with pytest.raises(MalformedRecord, match="algorithm"):
        write(ctx, StoreLocator(store_id, "held.bin"), b"payload", expected="sha512:" + "a" * 40)

    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    assert not [entry for entry in chain.entries if isinstance(entry, IntentEntryView)]
    assert not (ctx.store_root / "held.bin").exists()


def test_move_publishes_two_observations_fulfilling_two_intents(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "source.bin", b"payload", "f" * 64)
    source_location = StoreLocator(store_id, "source.bin")
    destination_location = StoreLocator(store_id, "destination.bin")

    source, destination = move(ctx, source_location, destination_location)

    assert source.record.outcome == Absent()
    assert isinstance(destination.record.outcome, Found)
    assert source.record.location == source_location
    assert destination.record.location == destination_location
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    intents = [entry for entry in chain.entries if isinstance(entry, IntentEntryView)]
    registrations = [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]
    assert len(intents) == len(registrations) == 2
    source_payload, destination_payload = [json.loads(entry.payload) for entry in intents]
    assert source_payload["event_token"] != destination_payload["event_token"]
    assert source_payload["kind"] == "move-source"
    assert destination_payload["kind"] == "move-destination"
    assert source_payload["location"] == {
        "relative_path": "source.bin",
        "store_id": store_id,
        "type": "store",
    }
    assert destination_payload["location"] == {
        "relative_path": "destination.bin",
        "store_id": store_id,
        "type": "store",
    }
    assert source.record.event_token == source_payload["event_token"]
    assert destination.record.event_token == destination_payload["event_token"]
    assert registrations[0].fulfills == intents[0].digest
    assert registrations[1].fulfills == intents[1].digest
    assert tuple(path for path, _state in registrations[0].final) == (
        f"holdings-observation/{source.record.identity()}.md",
    )
    assert tuple(path for path, _state in registrations[1].final) == (
        f"holdings-observation/{destination.record.identity()}.md",
    )


def test_a_kill_between_intent_and_mutation_leaves_the_intent_unmatched(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "held.bin", b"original", "f" * 64)

    def kill_before_write(_root, _path, _content, _intent):
        raise RuntimeError("kill")

    ctx = replace(ctx, seam=replace(ctx.seam, store_write=kill_before_write))
    with pytest.raises(RuntimeError, match="kill"):
        write(ctx, StoreLocator(store_id, "held.bin"), b"payload")
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    assert len([entry for entry in chain.entries if isinstance(entry, IntentEntryView)]) == 1
    assert not [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]
    assert (ctx.store_root / "held.bin").read_bytes() == b"original"
    assert not (ctx.observer_root / "holdings-observation").exists()


def test_a_move_killed_between_the_two_appends(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "source.bin", b"payload", "f" * 64)
    original_append = ctx.seam.append_intent
    calls = 0

    def kill_second_append(root, payload):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("kill")
        return original_append(root, payload)

    ctx = replace(ctx, seam=replace(ctx.seam, append_intent=kill_second_append))
    with pytest.raises(RuntimeError, match="kill"):
        move(ctx, StoreLocator(store_id, "source.bin"), StoreLocator(store_id, "destination.bin"))
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    assert len([entry for entry in chain.entries if isinstance(entry, IntentEntryView)]) == 1
    assert not [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]
    assert (ctx.store_root / "source.bin").read_bytes() == b"payload"
    assert not (ctx.store_root / "destination.bin").exists()


def test_a_move_killed_after_both_appends_before_the_mutation(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "source.bin", b"payload", "f" * 64)

    def kill_before_move(_root, _source, _destination, _intent):
        raise RuntimeError("kill")

    ctx = replace(ctx, seam=replace(ctx.seam, store_move=kill_before_move))
    with pytest.raises(RuntimeError, match="kill"):
        move(ctx, StoreLocator(store_id, "source.bin"), StoreLocator(store_id, "destination.bin"))
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    assert len([entry for entry in chain.entries if isinstance(entry, IntentEntryView)]) == 2
    assert not [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]
    assert (ctx.store_root / "source.bin").read_bytes() == b"payload"
    assert not (ctx.store_root / "destination.bin").exists()


def test_a_move_never_mutates_when_its_intent_append_fails(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "source.bin", b"payload", "f" * 64)

    def append_fails(_root, _payload):
        raise RuntimeError("append failed")

    def publication_fails(_root, _plan, _fulfills):
        raise RuntimeError("publication failed")

    ctx = replace(
        ctx,
        seam=replace(
            ctx.seam,
            append_intent=append_fails,
            publish_fulfilling=publication_fails,
        ),
    )
    failure = None
    try:
        move(ctx, StoreLocator(store_id, "source.bin"), StoreLocator(store_id, "destination.bin"))
    except RuntimeError as exc:
        failure = exc

    assert (ctx.store_root / "source.bin").read_bytes() == b"payload"
    assert not (ctx.store_root / "destination.bin").exists()
    assert str(failure) == "append failed"


def test_a_move_killed_between_the_publications(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "source.bin", b"payload", "f" * 64)
    original_publish = ctx.seam.publish_fulfilling
    calls = 0

    def kill_second_publish(root, plan, fulfills):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise RuntimeError("kill")
        return original_publish(root, plan, fulfills)

    ctx = replace(ctx, seam=replace(ctx.seam, publish_fulfilling=kill_second_publish))
    with pytest.raises(RuntimeError, match="kill"):
        move(ctx, StoreLocator(store_id, "source.bin"), StoreLocator(store_id, "destination.bin"))
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    registrations = [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]
    assert len(registrations) == 1
    intents = [entry.digest for entry in chain.entries if isinstance(entry, IntentEntryView)]
    assert registrations[0].fulfills == intents[0]
    assert registrations[0].fulfills != intents[1]
    assert not (ctx.store_root / "source.bin").exists()
    assert (ctx.store_root / "destination.bin").read_bytes() == b"payload"


def test_a_mixed_store_move_refuses_before_mutating(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "source.bin", b"payload", "f" * 64)

    with pytest.raises(StoreIdMismatch):
        move(ctx, StoreLocator(store_id, "source.bin"), StoreLocator("b" * 32, "destination.bin"))

    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    assert len([entry for entry in chain.entries if isinstance(entry, IntentEntryView)]) == 2
    assert not [entry for entry in chain.entries if isinstance(entry, RegisteredEntryView)]
    assert (ctx.store_root / "source.bin").read_bytes() == b"payload"
    assert not (ctx.store_root / "destination.bin").exists()
    assert not (ctx.observer_root / "holdings-observation").exists()


HASHING_HELPERS = {"_held_tree"}


def test_boundary_never_hashes_payloads_it_did_not_observe():
    # Store acts publish the engine's final row; only the tree-file re-check hashes the bytes it reads.
    tree = ast.parse((Path(__file__).parents[1] / "src/beliefs/holdings/boundary.py").read_text())
    hashing = {
        function.name
        for function in ast.walk(tree)
        if isinstance(function, (ast.FunctionDef, ast.AsyncFunctionDef))
        and any(
            isinstance(call, ast.Call) and isinstance(call.func, ast.Name) and call.func.id == "sha256"
            for call in ast.walk(function)
        )
    }
    assert hashing == HASHING_HELPERS


BOUNDS = RetrievalBounds(timeout_seconds=5.0, max_bytes=1 << 20, max_redirects=3)
DATA = url_locator("https://example.org/data")


def _intents(root):
    view = science_root._log_seam().inspect_registered(root)
    assert isinstance(view, WellFormedView)
    return [entry for entry in view.entries if isinstance(entry, IntentEntryView)]


def test_intent_payload_spells_the_url_arm():
    payload = json.loads(intent_payload(location=DATA, act_kind="re-check", event_token="t", actor=ACTOR))
    assert payload["location"] == {"type": "url", "url": "https://example.org/data"}


def test_a_url_look_appends_a_recheck_intent_and_publishes_found_fulfilling_it(certified_work, tmp_path):
    ctx, _ = context(certified_work)
    seam, log = scripted_seam({"/data": Scripted(200, {"Content-Length": "7"}, (b"payload",))})
    result = look(ctx, DATA, bounds=BOUNDS, seam=seam, scratch=tmp_path / "scratch")
    assert isinstance(result, PublishedLook)
    assert result.record.outcome == Found("sha256:" + sha256(b"payload").hexdigest())
    assert result.ref == f"holdings-observation:{result.record.identity()}"
    assert result.retrieved.path.read_bytes() == b"payload"
    (intent,) = _intents(ctx.observer_root)
    assert json.loads(intent.payload)["kind"] == "re-check"
    assert json.loads(intent.payload)["location"] == {"type": "url", "url": "https://example.org/data"}
    assert json.loads(intent.payload)["event_token"] == result.record.event_token
    assert len(log.requests) == 1
    result.retrieved.path.unlink()


@pytest.mark.parametrize(
    ("response", "reason"),
    [
        (Scripted(404, {}, (b"",)), "status 404"),
        (Scripted(200, {"Content-Length": "6", "ETag": '"v1"'}, (b"abc",)), "body shorter than content-length 6"),
        (Scripted(206, {"Content-Range": "bytes 3-5/6", "ETag": '"v1"'}, (b"def",)), "status 206"),
    ],
)
def test_an_inconclusive_url_look_mints_nothing_and_leaves_the_standing_observation(
    certified_work, tmp_path, response, reason
):
    ctx, _ = context(certified_work)
    seam, _ = scripted_seam({"/data": Scripted(200, {"Content-Length": "7"}, (b"payload",))})
    standing = look(ctx, DATA, bounds=BOUNDS, seam=seam, scratch=tmp_path / "s")
    assert isinstance(standing, PublishedLook)
    standing.retrieved.path.unlink()
    identity = standing.record.identity()
    failing, log = scripted_seam({"/data": response})
    result = look(ctx, DATA, bounds=BOUNDS, seam=failing, scratch=tmp_path / "s", standing=(standing.record,))
    assert result == InconclusiveLook("retrieval-failed", reason)
    assert log.requests == [("GET", "/data", {"Host": "example.org", "Accept-Encoding": "identity"})]
    assert not list((tmp_path / "s").iterdir())
    assert standing.record.identity() == identity
    assert len(list((ctx.observer_root / "holdings-observation").iterdir())) == 1
    assert len(_intents(ctx.observer_root)) == 2
    untested, _ = scripted_seam({}, unpinnable=True)
    assert look(ctx, DATA, bounds=BOUNDS, seam=untested, scratch=tmp_path / "s") == InconclusiveLook(
        "byte-locator-untested", "unpinnable"
    )


def test_a_url_look_that_established_found_but_cannot_publish_raises(certified_work, tmp_path):
    ctx, _ = context(certified_work)

    def raise_publish(_root, _plan, _fulfills):
        raise ExecutionError("cannot publish", index=None, applied=0)

    ctx = replace(ctx, seam=replace(ctx.seam, publish_fulfilling=raise_publish))
    seam, _ = scripted_seam({"/data": Scripted(200, {"Content-Length": "1"}, (b"x",))})
    with pytest.raises(ExecutionError, match="cannot publish"):
        look(ctx, DATA, bounds=BOUNDS, seam=seam, scratch=tmp_path / "s")
    assert not (ctx.observer_root / "holdings-observation").exists()
    assert len(_intents(ctx.observer_root)) == 1
    assert list((tmp_path / "s").iterdir()) == []  # the retrieved file never reached a caller who could delete it


def test_a_url_look_refuses_a_scratch_root_under_either_root_before_any_intent(certified_work):
    ctx, _ = context(certified_work)
    seam, log = scripted_seam({"/data": Scripted(200, {"Content-Length": "1"}, (b"x",))})
    for scratch in (ctx.observer_root, ctx.observer_root / "scratch", ctx.store_root, ctx.store_root / "deep" / "er"):
        with pytest.raises(MalformedRecord, match="scratch root"):
            look(ctx, DATA, bounds=BOUNDS, seam=seam, scratch=scratch)
    assert _intents(ctx.observer_root) == [] and log.requests == []


def test_a_url_look_whose_record_refuses_to_construct_leaves_no_scratch(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    seam, _ = scripted_seam({"/data": Scripted(200, {"Content-Length": "1"}, (b"x",))})
    foreign = write(
        ctx, StoreLocator(store_id, "elsewhere.bin"), b"y"
    ).record  # a standing observation of another location
    with pytest.raises(MalformedRecord):
        look(ctx, DATA, bounds=BOUNDS, seam=seam, scratch=tmp_path / "s", standing=(foreign,))
    assert list((tmp_path / "s").iterdir()) == []
    assert len(_intents(ctx.observer_root)) == 2  # the write's, and the look's unmatched re-check


def test_a_url_look_with_a_non_sha256_expectation_refuses_before_the_intent(certified_work, tmp_path):
    ctx, _ = context(certified_work)
    seam, log = scripted_seam({})
    with pytest.raises(MalformedRecord):
        look(ctx, DATA, bounds=BOUNDS, seam=seam, scratch=tmp_path / "s", expected="md5:" + "ab" * 16)
    assert _intents(ctx.observer_root) == [] and log.requests == []


@pytest.mark.parametrize(
    "cause,applied,routine",
    [
        (ProjectApprovalRefused("root not writable"), 0, True),
        (PreconditionRefused("precondition"), 0, True),
        (PendingUnresolved("pending"), 0, True),
        (SpecValidationError("spec"), 0, False),
        (CapabilityUnavailable("capability"), 0, False),
        (ChainStateInvalid("chain"), None, False),
        (TransactionHalted("halted"), None, False),
        (RuntimeError("internal"), None, False),
        (ProjectApprovalRefused("wrong applied"), None, False),
        (None, 0, False),
    ],
)
def test_store_refusal_is_true_for_exactly_the_routine_causes(cause, applied, routine):
    error = ExecutionError("mapped", index=None, applied=applied)
    error.__cause__ = cause
    assert holdings_seam().store_refusal(error) is routine


def test_write_wraps_a_routine_store_refusal_and_nothing_else(certified_work):
    ctx, store_id = context(certified_work)

    def refusing(_root, _path, _content, _intent):
        raise ExecutionError("refused", index=None, applied=0) from ProjectApprovalRefused("read-only")

    with pytest.raises(StoreWriteRefused) as caught:
        write(replace(ctx, seam=replace(ctx.seam, store_write=refusing)), StoreLocator(store_id, "held.bin"), b"x")
    assert caught.value.location == f"store:{store_id}:held.bin"
    assert isinstance(caught.value.__cause__, ExecutionError)

    def internal(_root, _path, _content, _intent):
        raise ExecutionError("internal", index=None, applied=None) from RuntimeError("boom")

    with pytest.raises(ExecutionError, match="internal"):
        write(replace(ctx, seam=replace(ctx.seam, store_write=internal)), StoreLocator(store_id, "held.bin"), b"x")

    def refusing_publish(_root, _plan, _fulfills):
        raise ExecutionError("publish", index=None, applied=0) from PreconditionRefused("shape")

    with pytest.raises(ExecutionError, match="publish"):
        write(
            replace(ctx, seam=replace(ctx.seam, publish_fulfilling=refusing_publish)),
            StoreLocator(store_id, "held2.bin"),
            b"x",
        )


def test_write_against_a_read_only_replica_raises_store_write_refused_from_the_production_seam(certified_work):
    ctx, store_id = context(certified_work)
    ctx.seam.store_write(ctx.store_root, "held.bin", b"payload", "f" * 64)
    replica = certified_work / "replica"
    replicate_root(ctx.store_root, replica, authority=FULL)
    assert read_lifecycle_state(replica) in (
        LifecycleState.METADATA_LESS,
        LifecycleState.READ_ONLY_UNSERVICEABLE,
        LifecycleState.READ_ONLY_SERVICEABLE,
    )
    before = science_root._log_seam().inspect_detached(replica)
    with pytest.raises(StoreWriteRefused) as caught:
        write(replace(ctx, store_root=replica), StoreLocator(store_id, "held.bin"), b"other")
    assert caught.value.location == f"store:{store_id}:held.bin"
    assert "does not grant writability" in caught.value.detail
    assert science_root._log_seam().inspect_detached(replica) == before


# -- tree-write and the tree re-check ---------------------------------------


def _digest(data: bytes) -> str:
    return f"sha256:{sha256(data).hexdigest()}"


def _tree_of(tmp_path, contents: dict[str, bytes], *, sizes: dict[str, int] | None = None):
    """A tree over `contents`, its member sources laid under `tmp_path`, and its locator parts."""
    sources = {}
    members = []
    for name, data in contents.items():
        source = tmp_path / "src" / name
        source.parent.mkdir(parents=True, exist_ok=True)
        source.write_bytes(data)
        sources[name] = source
        size = len(data) if sizes is None or name not in sizes else sizes[name]
        members.append(TreeMember(name, _digest(data), size))
    return make_tree(members), sources


def _observation_files(ctx):
    directory = ctx.observer_root / "holdings-observation"
    return sorted(directory.glob("*.md")) if directory.exists() else []


def _unmatched_intents(ctx):
    chain = science_root._log_seam().inspect_registered(ctx.observer_root)
    assert isinstance(chain, WellFormedView)
    intents = [entry for entry in chain.entries if type(entry) is IntentEntryView]
    registered = [entry for entry in chain.entries if type(entry) is RegisteredEntryView]
    return len(intents) - len(registered)


def _locator(store_id, tree) -> StoreTreeLocator:
    return StoreTreeLocator(store_id, tree_digest(tree).split(":", 1)[1])


def _counting(ctx):
    created = []
    original = ctx.seam.store_ensure_objects

    def counting(root, objects):
        outcome = original(root, objects)
        created.extend(object_path(digest) for digest in outcome.created)
        return outcome

    return replace(ctx, seam=replace(ctx.seam, store_ensure_objects=counting)), created


def test_tree_write_creates_every_object_and_one_observation(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha", "d/b.txt": b"beta"})
    location = _locator(store_id, tree)

    result = tree_write(ctx, location, tree, sources)

    assert isinstance(result, PublishedObservation)
    assert result.record.outcome == Found(tree_digest(tree))
    assert result.record.expected == tree_digest(tree)
    for member in tree.members:
        assert (ctx.store_root / object_path(member.digest)).read_bytes() == sources[member.path].read_bytes()
    assert (ctx.store_root / object_path(tree_digest(tree))).read_bytes() == tree_file_bytes(tree)
    assert len(_observation_files(ctx)) == 1


def test_tree_write_reuses_objects_another_tree_holds(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    first, first_sources = _tree_of(tmp_path / "one", {"a.txt": b"alpha", "b.txt": b"beta"})
    tree_write(ctx, _locator(store_id, first), first, first_sources)
    second, second_sources = _tree_of(tmp_path / "two", {"a.txt": b"alpha", "b.txt": b"beta", "c.txt": b"gamma"})
    counting_ctx, created = _counting(ctx)

    tree_write(counting_ctx, _locator(store_id, second), second, second_sources)

    assert sorted(created) == sorted([object_path(_digest(b"gamma")), object_path(tree_digest(second))])


def test_tree_write_refuses_an_object_with_other_bytes(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha", "b.txt": b"beta"})
    (ctx.store_root / object_path(_digest(b"beta"))).parent.mkdir(parents=True, exist_ok=True)
    (ctx.store_root / object_path(_digest(b"beta"))).write_bytes(b"damaged")
    intents_before = _unmatched_intents(ctx)

    with pytest.raises(StoreWriteRefused) as caught:
        tree_write(ctx, _locator(store_id, tree), tree, sources)

    assert caught.value.location == object_path(_digest(b"beta"))
    assert not _observation_files(ctx)
    assert _unmatched_intents(ctx) == intents_before + 1


def test_a_directory_at_an_object_path_refuses_and_mints_nothing(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha"})
    (ctx.store_root / object_path(_digest(b"alpha"))).mkdir(parents=True)

    with pytest.raises(StoreWriteRefused):
        tree_write(ctx, _locator(store_id, tree), tree, sources)

    assert not _observation_files(ctx)


def test_tree_write_passes_an_object_placement_refusal_through(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha"})
    refusal = StoreWriteRefused(object_path(tree.members[0].digest), "existing-mismatch")

    def refusing(_root, _objects):
        raise refusal

    with pytest.raises(StoreWriteRefused) as caught:
        tree_write(
            replace(ctx, seam=replace(ctx.seam, store_ensure_objects=refusing)),
            _locator(store_id, tree),
            tree,
            sources,
        )
    assert caught.value is refusal and not _observation_files(ctx)


def test_a_reused_object_refuses_a_wrong_declared_size(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    first, first_sources = _tree_of(tmp_path / "one", {"a.txt": b"abc"})
    tree_write(ctx, _locator(store_id, first), first, first_sources)
    second, second_sources = _tree_of(tmp_path / "two", {"a.txt": b"abc"}, sizes={"a.txt": 4})
    before = len(_observation_files(ctx))

    with pytest.raises(StoreWriteRefused):
        tree_write(ctx, _locator(store_id, second), second, second_sources)

    assert len(_observation_files(ctx)) == before
    # a hand-laid tree file declaring that size reads as a mismatched member
    laid = ctx.store_root / object_path(tree_digest(second))
    laid.parent.mkdir(parents=True, exist_ok=True)
    laid.write_bytes(tree_file_bytes(second))
    result = recheck_tree(ctx, _locator(store_id, second))
    assert isinstance(result, PublishedObservation)
    assert result.record.outcome == Absent(Incomplete(0, 1))


def test_tree_write_refuses_member_bytes_that_differ_from_the_tree(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha"})
    sources["a.txt"].write_bytes(b"other")

    with pytest.raises(MalformedRecord):
        tree_write(ctx, _locator(store_id, tree), tree, sources)
    assert not _observation_files(ctx)


def test_tree_write_refuses_a_mismatched_location_or_member_set_before_the_intent(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha"})
    other, _ = _tree_of(tmp_path / "x", {"z.txt": b"zed"})
    before = _chain_len(ctx.observer_root)
    with pytest.raises(MalformedRecord):
        tree_write(ctx, _locator(store_id, other), tree, sources)
    with pytest.raises(MalformedRecord):
        tree_write(ctx, _locator(store_id, tree), tree, {})
    assert _chain_len(ctx.observer_root) == before


def test_recheck_tree_finds_a_complete_tree(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha", "b.txt": b"beta"})
    location = _locator(store_id, tree)
    tree_write(ctx, location, tree, sources)

    result = recheck_tree(ctx, location)

    assert isinstance(result, PublishedObservation)
    assert result.record.outcome == Found(tree_digest(tree))


def test_recheck_tree_counts_missing_and_mismatched(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha", "b.txt": b"beta", "c.txt": b"gamma"})
    location = _locator(store_id, tree)
    tree_write(ctx, location, tree, sources)
    (ctx.store_root / object_path(_digest(b"alpha"))).unlink()
    (ctx.store_root / object_path(_digest(b"beta"))).write_bytes(b"damaged")

    result = recheck_tree(ctx, location)

    assert isinstance(result, PublishedObservation)
    assert result.record.outcome == Absent(Incomplete(1, 1))


def test_recheck_tree_reports_a_missing_or_damaged_tree_file(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha"})
    location = _locator(store_id, tree)
    first = recheck_tree(ctx, location)
    assert isinstance(first, PublishedObservation)
    assert first.record.outcome == Absent(Incomplete(1, 0))
    tree_write(ctx, location, tree, sources)
    (ctx.store_root / object_path(tree_digest(tree))).write_bytes(b"damaged")
    second = recheck_tree(ctx, location)
    assert isinstance(second, PublishedObservation)
    assert second.record.outcome == Absent(Incomplete(0, 1))


def test_recheck_tree_supersedes_its_standing_heads(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha"})
    location = _locator(store_id, tree)
    first = tree_write(ctx, location, tree, sources)

    second = recheck_tree(ctx, location, standing=(first.record,))

    assert isinstance(second, PublishedObservation)
    assert second.record.supersedes == (first.record.identity(),)
    third = tree_write(ctx, location, tree, sources, standing=(second.record,))
    assert third.record.supersedes == (second.record.identity(),)


@pytest.mark.parametrize("cut", ["during-ensure", "before-registration"])
def test_an_interrupted_tree_write_leaves_whole_objects_and_an_unmatched_intent(certified_work, tmp_path, cut):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha", "b.txt": b"beta", "c.txt": b"gamma"})
    location = _locator(store_id, tree)

    def interrupted(root, objects):
        ctx.seam.store_ensure_objects(root, objects[:2])
        raise RuntimeError("kill")

    def before_registration(_root, _tree, _intent):
        raise RuntimeError("kill")

    if cut == "during-ensure":
        seam = replace(ctx.seam, store_ensure_objects=interrupted)
        expected = {member.digest for member in tree.members[:2]}
    else:
        seam = replace(ctx.seam, store_register_tree=before_registration)
        expected = {member.digest for member in tree.members} | {f"sha256:{location.tree}"}
    before = science_root._inspect_registered(ctx.store_root)
    with pytest.raises(RuntimeError, match="kill"):
        tree_write(replace(ctx, seam=seam), location, tree, sources)

    files = [path for path in (ctx.store_root / "objects").rglob("*") if path.is_file()]
    assert {_digest(path.read_bytes()) for path in files} == expected
    assert len(files) == len(expected)
    assert science_root._inspect_registered(ctx.store_root) == before
    assert not _observation_files(ctx)
    assert _unmatched_intents(ctx) == 1


def test_write_delete_and_move_refuse_a_non_store_locator_before_any_intent(certified_work):
    ctx, store_id = context(certified_work)
    valid = StoreLocator(store_id, "held.bin")
    for non_store in (url_locator("https://example.org/data"), StoreTreeLocator(store_id, "b" * 64)):
        for call in (
            lambda loc=non_store: write(ctx, loc, b"x"),  # type: ignore[arg-type]
            lambda loc=non_store: delete(ctx, loc),  # type: ignore[arg-type]
            lambda loc=non_store: move(ctx, loc, valid),  # type: ignore[arg-type]
            lambda loc=non_store: move(ctx, valid, loc),  # type: ignore[arg-type]
        ):
            with pytest.raises(MalformedRecord):
                call()
    assert _unmatched_intents(ctx) == 0
    assert not _observation_files(ctx)


def test_one_digest_at_two_sizes_is_refused_before_any_intent(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a": b"same", "b": b"same"}, sizes={"b": 5})
    with pytest.raises(MalformedRecord, match="two sizes"):
        tree_write(ctx, _locator(store_id, tree), tree, sources)
    assert _unmatched_intents(ctx) == 0
    assert not _observation_files(ctx)
    assert not (ctx.store_root / "objects").exists()


@pytest.mark.parametrize("contents", [{"a": b"same", "b": b"same"}, {"empty": b""}], ids=["duplicate", "empty"])
def test_tree_write_ensures_distinct_members_then_tree_registers_and_publishes(certified_work, tmp_path, contents):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, contents)
    location = _locator(store_id, tree)
    events = []
    seam = ctx.seam

    def ensure(root, objects):
        events.append(("ensure", tuple(obj.digest for obj in objects)))
        return seam.store_ensure_objects(root, objects)

    def register(root, name, intent):
        events.append(("register", name))
        return seam.store_register_tree(root, name, intent)

    def publish(root, plan, intent):
        events.append(("publish",))
        return seam.publish_fulfilling(root, plan, intent)

    traced = replace(
        ctx, seam=replace(seam, store_ensure_objects=ensure, store_register_tree=register, publish_fulfilling=publish)
    )
    result = tree_write(traced, location, tree, sources)
    assert events == [
        ("ensure", (tree.members[0].digest, f"sha256:{location.tree}")),
        ("register", location.tree),
        ("publish",),
    ]
    assert result.record.outcome == Found(location.digest())
    assert (ctx.store_root / object_path(tree.members[0].digest)).read_bytes() == next(iter(contents.values()))


def test_a_reseal_verifies_every_object_again_and_registers_nothing_new(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a": b"alpha", "b": b"beta"})
    location = _locator(store_id, tree)
    tree_write(ctx, location, tree, sources)
    before = science_root._inspect_registered(ctx.store_root)
    calls = []

    def ensure(root, objects):
        calls.append(tuple(obj.digest for obj in objects))
        view = ctx.seam.store_ensure_objects(root, objects)
        assert view.created == ()
        return view

    traced = replace(ctx, seam=replace(ctx.seam, store_ensure_objects=ensure))
    tree_write(traced, location, tree, sources)
    assert calls == [tuple(member.digest for member in tree.members) + (f"sha256:{location.tree}",)]
    assert science_root._inspect_registered(ctx.store_root) == before
    assert len(_observation_files(ctx)) == 2


def test_tree_write_refuses_on_a_read_only_store_and_recheck_still_finds(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a": b"alpha"})
    location = _locator(store_id, tree)
    tree_write(ctx, location, tree, sources)
    replica = certified_work / "replica"
    replicate_root(ctx.store_root, replica, authority=FULL)
    science_root._grant_read_serviceability_callback(
        science_root._PRODUCTION_BACKEND,
        str(replica),
        str(science_root.metadata_root_for(replica)),
        science_root.PRODUCTION_STORAGE,
    )
    assert read_lifecycle_state(replica) is LifecycleState.READ_ONLY_SERVICEABLE
    replicated = replace(ctx, store_root=replica)
    before = tuple(sorted(path.relative_to(replica) for path in replica.rglob("*")))
    with pytest.raises(StoreWriteRefused, match="does not grant writability") as caught:
        tree_write(replicated, location, tree, sources)
    assert caught.value.location == location.canonical()
    assert tuple(sorted(path.relative_to(replica) for path in replica.rglob("*"))) == before
    found = recheck_tree(replicated, location)
    assert isinstance(found, PublishedObservation) and found.record.outcome == Found(location.digest())


@pytest.mark.parametrize("phase", ["ensure-root", "register-tree"])
def test_tree_write_normalizes_root_and_registration_refusals(certified_work, tmp_path, phase):
    from beliefs.tree import OBJECT_PREFIX, tree_record_path

    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a.txt": b"alpha"})
    location = _locator(store_id, tree)
    detail = "root lifecycle state read-only-serviceable does not grant writability"

    if phase == "ensure-root":

        def refusing_ensure(_root, _objects):
            raise StoreWriteRefused(f"{OBJECT_PREFIX}/", detail)

        seam = replace(ctx.seam, store_ensure_objects=refusing_ensure)
    else:

        def refusing_register(_root, _tree, _intent):
            raise StoreWriteRefused(tree_record_path(location.tree), detail)

        seam = replace(ctx.seam, store_register_tree=refusing_register)

    with pytest.raises(StoreWriteRefused) as caught:
        tree_write(replace(ctx, seam=seam), location, tree, sources)
    assert caught.value.location == location.canonical()
    assert caught.value.detail == detail
    assert not _observation_files(ctx)


def test_a_regular_file_at_an_object_bucket_refuses(certified_work, tmp_path):
    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a": b"alpha"})
    bucket = (ctx.store_root / object_path(tree.members[0].digest)).parent
    bucket.parent.mkdir(parents=True)
    bucket.write_bytes(b"occupied")
    with pytest.raises(StoreWriteRefused):
        tree_write(ctx, _locator(store_id, tree), tree, sources)
    assert bucket.read_bytes() == b"occupied"
    assert not _observation_files(ctx)


def test_a_tree_file_already_present_as_another_trees_member_still_registers(certified_work, tmp_path):
    from beliefs.tree import tree_record_path

    ctx, store_id = context(certified_work)
    inner, inner_sources = _tree_of(tmp_path / "inner", {"a": b"content"})
    outer, outer_sources = _tree_of(tmp_path / "outer", {"tree": tree_file_bytes(inner)})
    tree_write(ctx, _locator(store_id, outer), outer, outer_sources)
    location = _locator(store_id, inner)
    record = ctx.store_root / tree_record_path(location.tree)
    assert not record.exists()
    tree_write(ctx, location, inner, inner_sources)
    assert record.read_bytes() == f"{location.digest()}\n".encode("ascii")


@pytest.mark.parametrize("disagreement", ["unclaimed", "missing"])
def test_a_reseal_refuses_when_the_record_and_chain_disagree(certified_work, tmp_path, disagreement):
    from beliefs.tree import tree_record_bytes, tree_record_path

    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a": b"alpha"})
    location = _locator(store_id, tree)
    record = ctx.store_root / tree_record_path(location.tree)
    if disagreement == "unclaimed":
        record.parent.mkdir(parents=True)
        record.write_bytes(tree_record_bytes(location.tree))
    else:
        tree_write(ctx, location, tree, sources)
        record.unlink()
    before = science_root._inspect_registered(ctx.store_root)
    observed = _observation_files(ctx)
    with pytest.raises(StoreWriteRefused) as caught:
        tree_write(ctx, location, tree, sources)
    assert caught.value.location == location.canonical()
    assert science_root._inspect_registered(ctx.store_root) == before
    assert _observation_files(ctx) == observed


def test_recheck_finds_an_intact_hand_laid_tree_without_a_record(certified_work, tmp_path):
    from beliefs.tree import tree_record_path

    ctx, store_id = context(certified_work)
    tree, sources = _tree_of(tmp_path, {"a": b"content"})
    location = _locator(store_id, tree)
    for digest, content in (
        (tree.members[0].digest, sources["a"].read_bytes()),
        (location.digest(), tree_file_bytes(tree)),
    ):
        path = ctx.store_root / object_path(digest)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
    assert not (ctx.store_root / tree_record_path(location.tree)).exists()
    result = recheck_tree(ctx, location)
    assert isinstance(result, PublishedObservation) and result.record.outcome == Found(location.digest())
