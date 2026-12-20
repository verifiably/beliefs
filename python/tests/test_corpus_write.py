"""The add path's refusals, the plans it emits, and the operation lock.

Portable: the write API takes its executor factory as an argument, so these run
against `DefaultExecutor` behind a recorder. What they cannot claim is durable
discharge — a record minted through `DefaultExecutor` is minted through the
substrate's best-effort path, not through the certified engine.
"""

from __future__ import annotations

import re
import threading
import time
from typing import Any, ClassVar, cast

import pytest
from authority import ACTOR, FULL, lacking, narrowed
from coordination_fixtures import coordination_profile, raw_coordination_node
from dataset_fixtures import dataset_ref, pinned
from fixtures_cut3 import freeze_context, typed_applicability, typed_estimand, typed_target
from fixtures_cut3 import report as mint_report
from fixtures_cut6 import PINS
from nodes.core.errors import CollisionError, ExecutionError, RefError, ValidationError
from nodes.core.frontmatter import node_from_markdown, node_to_markdown
from nodes.core.node import Node, NodeMetadata
from nodes.core.write_plan import CreateOp, DefaultExecutor, DeleteOp, ReplaceOp
from profiles import BASE, WITH_BIOLOGY, pins_for
from test_source_address import entry, raw_source

from beliefs import boundary, stored
from beliefs.corpus import CorpusWriter, OperationLock, ReadView, _operation_lock_for, require_pins_agree
from beliefs.errors import (
    ActorMismatch,
    BasisMissing,
    BuildHold,
    CollisionRefused,
    DatasetAddressDisagreement,
    EligibilityUnmet,
    IdentifierMalformed,
    ImportRefused,
    MalformedRecord,
    ManifestAlreadyPresent,
    ManifestMalformed,
    PermitExceeded,
    PermitFact,
    RecordAlreadyMinted,
    RegisterNotCurrent,
    RevisionTargetMissing,
    ScienceError,
    ValidationRefused,
    WriteRefused,
)
from beliefs.identity import v1
from beliefs.publication import marker_record
from beliefs.report import Moved, OperationIntent
from beliefs.root import open_corpus
from beliefs.runrecord import GuardedCommit, publication_plan
from beliefs.spec import freeze
from beliefs.world import load_manifest, manifest_bytes

PINNED = [{"name": "matrix", "digest": "sha256:" + "ab" * 32}]


class Recorder:
    """Every plan that reaches an executor, applied through the substrate's own
    best-effort executor so later reads see the result."""

    plans: ClassVar[list[list]] = []

    def __init__(self, root):
        self._inner = DefaultExecutor(root)

    def execute(self, plan) -> None:
        Recorder.plans.append(list(plan))
        self._inner.execute(plan)


class OperationRecorder:
    def __init__(self, root, *, authority=FULL, profile=BASE, intent_digest="ab" * 32):
        self.root = root
        self.profile = profile
        self._inner = DefaultExecutor(root)
        self.authority = authority
        self.intent_digest = intent_digest
        self.intents = []
        self.executed = []
        self.fulfilling = []

    def append_intent(self, payload: bytes) -> str:
        require_pins_agree(self.root, self.profile)
        self.intents.append(payload)
        return self.intent_digest

    def preflight(self, plan) -> None:
        pass

    def execute(self, plan) -> None:
        require_pins_agree(self.root, self.profile)
        self.executed.append(list(plan))
        self._inner.execute(plan)

    def execute_fulfilling(self, plan, fulfills: str) -> str:
        require_pins_agree(self.root, self.profile)
        self.fulfilling.append((list(plan), fulfills))
        self._inner.execute(plan)
        return "r" * 64

    def execute_fulfilling_guarded(self, plan, fulfills: str, *, guard, fallback):
        require_pins_agree(self.root, self.profile)
        reason = guard(ReadView.opened_at(self.root))
        self.fulfilling.append((list(plan if reason is None else fallback(reason)), fulfills))
        return GuardedCommit("r" * 64, reason)


@pytest.fixture()
def writer(tmp_path) -> CorpusWriter:
    Recorder.plans = []
    return CorpusWriter(tmp_path, Recorder, authority=FULL, profile=WITH_BIOLOGY)


@pytest.fixture()
def second_writer(tmp_path) -> CorpusWriter:
    return CorpusWriter(tmp_path / "second", Recorder, authority=FULL, profile=BASE)


@pytest.fixture()
def typed_writer(tmp_path) -> CorpusWriter:
    # `TESTING_PROFILE`, not `WITH_BIOLOGY`: `spec_draft`'s typed estimand is
    # built against `testing/affects`, which only the testing domain declares
    # (mirroring `test_stored._testing_writer`).
    from fixtures_cut3 import TESTING_PROFILE

    Recorder.plans = []
    return CorpusWriter(tmp_path, Recorder, authority=FULL, profile=TESTING_PROFILE)


class TestAuthorityBindsOnceAtConstruction:
    def test_a_writer_requires_an_authority_keyword(self, tmp_path):
        with pytest.raises(TypeError):
            CorpusWriter(tmp_path, Recorder, profile=BASE)  # type: ignore[call-arg]

    def test_the_bound_authority_is_readable_and_not_settable(self, tmp_path):
        writer = CorpusWriter(tmp_path, Recorder, authority=FULL, profile=BASE)
        assert writer.authority is FULL
        with pytest.raises(AttributeError):
            writer.authority = FULL  # type: ignore[misc]

    def test_a_port_bound_to_another_authority_refuses_construction(self, tmp_path):
        class Port:
            profile = BASE
            authority = narrowed(kinds=("proposition",), families=("corpus-write",))
            root = tmp_path

            def append_intent(self, payload):
                raise AssertionError("never reached")

            def preflight(self, plan):
                raise AssertionError("never reached")

            def execute(self, plan):
                raise AssertionError("never reached")

            def execute_fulfilling(self, plan, fulfills) -> str:
                raise AssertionError("never reached")

            def execute_fulfilling_guarded(self, plan, fulfills, *, guard, fallback):
                raise AssertionError("never reached")

        with pytest.raises(ValueError, match="another authority"):
            CorpusWriter(tmp_path, Recorder, authority=FULL, operation_port=Port(), profile=BASE)

    def test_two_writers_over_one_port_with_its_own_authority_both_construct(self, tmp_path):
        class Port:
            profile = BASE
            authority = FULL
            root = tmp_path

            def append_intent(self, payload):
                raise AssertionError("never reached")

            def preflight(self, plan):
                raise AssertionError("never reached")

            def execute(self, plan):
                raise AssertionError("never reached")

            def execute_fulfilling(self, plan, fulfills) -> str:
                raise AssertionError("never reached")

            def execute_fulfilling_guarded(self, plan, fulfills, *, guard, fallback):
                raise AssertionError("never reached")

        port = Port()
        assert CorpusWriter(tmp_path, Recorder, authority=FULL, operation_port=port, profile=BASE).authority is FULL
        assert CorpusWriter(tmp_path, Recorder, authority=FULL, operation_port=port, profile=BASE).authority is FULL

    def test_an_authority_must_be_an_authority(self, tmp_path):
        with pytest.raises(TypeError):
            CorpusWriter(tmp_path, Recorder, authority="full", profile=BASE)  # type: ignore[arg-type]


class TestCorpusWriteRequiresBeforeAnyEffect:
    def test_add_under_a_permit_lacking_the_family_refuses_and_writes_nothing(self, tmp_path):
        Recorder.plans = []
        writer = CorpusWriter(
            tmp_path, Recorder, authority=narrowed(kinds=("proposition",), families=("run",)), profile=BASE
        )
        with pytest.raises(PermitExceeded) as caught:
            writer.add(observed_dataset())
        assert caught.value.requirement == PermitFact("family", "corpus-write")
        assert Recorder.plans == []

    def test_add_under_a_permit_lacking_the_kind_names_the_kind(self, tmp_path):
        Recorder.plans = []
        writer = CorpusWriter(
            tmp_path,
            Recorder,
            authority=narrowed(kinds=("proposition",), families=("corpus-write",)),
            profile=BASE,
        )
        with pytest.raises(PermitExceeded) as caught:
            writer.add(observed_dataset())
        assert caught.value.requirement == PermitFact("kind", "dataset")
        assert Recorder.plans == []

    def test_add_under_the_exact_requirement_mints(self, tmp_path):
        writer = CorpusWriter(
            tmp_path, Recorder, authority=narrowed(kinds=("dataset",), families=("corpus-write",)), profile=BASE
        )
        assert writer.add(observed_dataset()).kind == "dataset"

    def test_adopt_manifest_is_a_lifecycle_act(self, tmp_path):
        from beliefs.consulted import CorpusPins

        writer = CorpusWriter(tmp_path, Recorder, authority=narrowed(families=("corpus-write",)), profile=BASE)
        with pytest.raises(PermitExceeded) as caught:
            writer.adopt_manifest(profile=CorpusPins(science_contract="sha256:" + "0" * 64, domains={}))
        assert caught.value.requirement == PermitFact("family", "lifecycle")
        assert not (tmp_path / "corpus.yaml").exists()


class TestTheActorIsBound:
    def test_a_run_closure_naming_another_actor_is_refused_through_add(self, tmp_path):
        from fixtures_cut3 import closure as minted_closure

        _, _, (operation,) = publication_plan(minted_closure())
        node = node_from_markdown(operation.content.decode("utf-8"))
        Recorder.plans = []
        writer = CorpusWriter(
            tmp_path,
            Recorder,
            authority=narrowed(kinds=("run",), families=("corpus-write",), actor="someone-else"),
            profile=BASE,
        )
        with pytest.raises(ActorMismatch):
            writer.add(node)
        assert Recorder.plans == []

    def test_the_same_closure_under_its_own_actor_mints(self, tmp_path):
        from fixtures_cut3 import closure as minted_closure

        _, _, (operation,) = publication_plan(minted_closure())
        node = node_from_markdown(operation.content.decode("utf-8"))
        writer = CorpusWriter(
            tmp_path,
            Recorder,
            authority=narrowed(kinds=("run",), families=("corpus-write",), actor="tester"),
            profile=BASE,
        )
        assert writer.add(node).kind == "run"

    def test_a_run_record_without_a_closure_carries_no_actor_and_mints(self, tmp_path):
        writer = CorpusWriter(
            tmp_path,
            Recorder,
            authority=narrowed(kinds=("run",), families=("corpus-write",), actor="someone-else"),
            profile=BASE,
        )
        node = stored.run_node("r1", title="run", spec="analysis-spec:s1")
        assert writer.add(node).kind == "run"


def test_append_operation_intent_returns_the_validated_digest(tmp_path):
    port = OperationRecorder(tmp_path, profile=BASE)
    writer = CorpusWriter(tmp_path, Recorder, authority=FULL, operation_port=port, profile=BASE)

    digest = writer._append_operation_intent("move", "t" * 32, ACTOR)

    assert digest == "ab" * 32
    assert port.intents == [v1.encode({"kind": "move", "event_token": "t" * 32, "actor": ACTOR})]


@pytest.mark.parametrize("digest", ["bad", "AB" * 32, None])
def test_append_operation_intent_refuses_a_malformed_digest(tmp_path, digest):
    port = OperationRecorder(tmp_path, intent_digest=digest, profile=BASE)
    writer = CorpusWriter(tmp_path, Recorder, authority=FULL, operation_port=port, profile=BASE)

    with pytest.raises(ExecutionError, match="intent digest"):
        writer._append_operation_intent("move", "t" * 32, ACTOR)


def test_publish_operation_report_fulfills_once_stores_and_reconstructs(tmp_path):
    port = OperationRecorder(tmp_path, profile=BASE)
    writer = CorpusWriter(tmp_path, Recorder, authority=FULL, operation_port=port, profile=BASE)
    intent = OperationIntent("move", "t" * 32, "actor")
    report = boundary._mint_relocation_report(
        intent,
        subject="dataset:d1",
        corpus="corpus-a",
        observer="o",
        instrument="i",
        opened_at="2026-09-03T10:00:00Z",
        closed_at="2026-09-03T10:00:01Z",
        outcome=Moved("corpus-a", "corpus-b", "dataset:d1"),
    )
    original_view = writer.read_view

    published = writer._publish_operation_report(report, "ab" * 32)

    assert published is report
    assert len(port.fulfilling) == 1
    plan, fulfills = port.fulfilling[0]
    assert len(plan) == 1 and isinstance(plan[0], CreateOp)
    assert fulfills == "ab" * 32
    assert port.executed == []
    assert writer.read_view is not original_view
    held = writer.read_view.get(f"act-report:{report.identity()}")
    assert held.id == f"act-report:{report.identity()}"
    assert stored.act_report_facet(held)["event_token"] == intent.event_token


def observed_dataset(seed="raw"):
    return stored.dataset_node(
        title=seed,
        resources=pinned(seed),
        empirical_observation={"locator": "instrument:fixture", "attested_by": ACTOR},
    )


def admissible(writer: CorpusWriter, *, observes=True):
    from domain_facet_fixtures import BIOLOGY_CLAIM, _claim_of, estimand_for
    from fixtures_cut3 import MEASUREMENT_RECORDS, spec_draft, spec_rules

    from beliefs.applicability import Applicability
    from beliefs.spec import SpecInput, freeze

    dataset_node = observed_dataset()
    dataset_node.facets[stored.EMPIRICAL_OBSERVATION_FACET]["attested_by"] = writer.authority.actor
    stored.stamp_semantic_identity(dataset_node)
    dataset = writer.add(dataset_node)
    proposition = writer.add(stored.proposition_node("p1", title="p1", claim=BIOLOGY_CLAIM))
    e = estimand_for(BIOLOGY_CLAIM)
    draft = spec_draft(
        target=proposition.id,
        estimand=e,
        applicability=Applicability({}),
        input_roles=(SpecInput("observes", dataset.id, "observation"),),
    )
    for dependency in e.dependencies:
        writer.add(MEASUREMENT_RECORDS.read(dependency.id))
    from beliefs.estimand import MeasuredBinding

    response = e.bindings["response"]
    assert isinstance(response, MeasuredBinding)
    spec = freeze(
        draft,
        held_rules=spec_rules(),
        profile=writer.profile,
        claim=_claim_of(BIOLOGY_CLAIM),
        records=MEASUREMENT_RECORDS,
        rule_procedures={draft.interpretation_rule: response.measure.procedure},
    )
    writer.add(stored.analysis_spec_node(spec))
    run = writer.add(stored.run_node("r1", title="r1", spec=spec.identity, observes=[dataset.id] if observes else []))
    return stored.assessment_node(
        "a1",
        title="a1",
        spec=spec.identity,
        run=run.id,
        proposition=proposition.id,
        outcome="supported",
        interpretation_rule=spec.interpretation_rule,
        target=spec.assessed_target,
    )


def test_add_locked_applies_every_ordinary_create_check(writer):
    node = writer.add(stored.source_node(title="A paper", identifiers={"doi": "10.1234/abc"}))

    with writer._operation, pytest.raises(RecordAlreadyMinted):
        writer._add_locked(node)


def test_replace_locked_rewrites_at_the_same_uid_and_id(writer):
    node = writer.add(stored.source_node(title="A paper", identifiers={"doi": "10.1234/abc"}))
    revised = node.model_copy(update={"title": "A paper, consolidated"})

    with writer._operation:
        result = writer._replace_locked(revised)

    assert (result.uid, result.id) == (node.uid, node.id)
    assert writer.read_view.get(node.id).title == "A paper, consolidated"


def test_replace_locked_refuses_a_node_that_is_not_already_minted(writer):
    absent = stored.source_node(title="Another", identifiers={"doi": "10.1234/xyz"})

    with writer._operation, pytest.raises(RevisionTargetMissing):
        writer._replace_locked(absent)


def test_replace_preflight_refuses_a_dataset_whose_address_disagrees(writer):
    node = writer.add(stored.dataset_node(title="dataset", resources=pinned("dataset")))
    mismatched = node.model_copy(
        update={"facets": {**node.facets, stored.DATASET_FACET: {"resources": pinned("other")}}}
    )

    with writer._operation, pytest.raises(DatasetAddressDisagreement):
        writer._preflight_replace_locked(mismatched)


def test_replace_locked_wraps_a_new_deprecated_id_collision(writer):
    target_identifiers = {"doi": "10.1234/one"}
    owned_identifiers = {"doi": "10.1234/two"}
    target = writer.add(stored.source_node(title="One", identifiers=target_identifiers))
    owned = writer.add(stored.source_node(title="Two", identifiers=owned_identifiers))
    replacement = raw_source(
        target_identifiers,
        history=[entry(owned_identifiers, target_identifiers)],
        deprecated=[owned.id],
    ).model_copy(update={"uid": target.uid})

    with writer._operation, pytest.raises(CollisionRefused) as refused:
        writer._replace_locked(replacement)

    assert isinstance(refused.value.__cause__, CollisionError)


def test_the_locked_seams_carry_a_retraction(writer, second_writer):
    target = writer.add(admissible(writer))
    target_identity = stored.stored_semantic_hash(target)
    assert target_identity is not None
    record = writer.retract(
        stored.retraction_node(
            title="retraction",
            target=stored.NodeTarget(target.id, target.id, target_identity),
            reason="defective-code",
            rationale="the recorded result is invalid",
            grounds=("verification:v1",),
            actor=ACTOR,
            event_token="event-1",
        )
    )

    with second_writer._operation:
        carried = second_writer._add_locked(record)
        replaced = second_writer._replace_locked(carried)

    assert carried.kind == replaced.kind == "retraction"


def test_the_locked_seams_still_refuse_an_act_report(writer):
    report = stored.act_report_node(mint_report())

    with (
        writer._operation,
        pytest.raises(
            WriteRefused,
            match="an act-report is minted by the boundary and stored by import",
        ),
    ):
        writer._add_locked(report)


def test_replace_locked_runs_the_eligibility_check(writer):
    node = writer.add(stored.source_node(title="A paper", identifiers={"doi": "10.1234/abc"}))
    ineligible = node.model_copy(
        update={"relations": [stored.Relation(source=node.id, predicate=stored.ASSESSES, target="proposition:p1")]}
    )

    with writer._operation, pytest.raises(EligibilityUnmet):
        writer._replace_locked(ineligible)


def test_delete_locked_removes_the_record_and_checks_no_references(writer):
    assessment = admissible(writer)
    target = writer.read_view.get("proposition:p1")
    writer.add(assessment)
    assert writer.read_view.inbound(target.id)

    with writer._operation:
        writer._delete_locked(target.id)

    assert [type(op) for op in Recorder.plans[-1]] == [DeleteOp]
    with pytest.raises(RefError):
        writer.read_view.get(target.id)


class TestTheAddPathIsAddOnly:
    def test_adopt_manifest_mints_and_executes_one_create(self, writer):
        manifest = writer.adopt_manifest(profile=PINS)

        assert re.fullmatch(r"[0-9a-f]{32}", manifest.corpus_id)
        assert manifest.forked_from is None
        assert Recorder.plans[-1] == [CreateOp("corpus.yaml", manifest_bytes(manifest))]
        assert load_manifest(writer.read_view._corpus.store.root) == manifest

    def test_adopt_manifest_never_remints(self, writer):
        first = writer.adopt_manifest(profile=PINS)

        with pytest.raises(ManifestAlreadyPresent):
            writer.adopt_manifest(profile=PINS)

        assert load_manifest(writer.read_view._corpus.store.root) == first

    def test_adopt_manifest_refuses_malformed_profile_before_execution(self, writer):
        malformed = type(PINS)(
            science_contract=PINS.science_contract,
            domains=cast(Any, {**PINS.domains, 1: "biology:" + "b" * 64}),
        )

        with pytest.raises(ManifestMalformed):
            writer.adopt_manifest(profile=malformed)

        assert Recorder.plans == []

    def test_a_mint_emits_exactly_one_create(self, writer):
        writer.add(observed_dataset())
        (plan,) = Recorder.plans
        assert [type(op) for op in plan] == [CreateOp]

    def test_no_plan_this_surface_emits_carries_a_replace_or_a_delete(self, writer):
        writer.add(observed_dataset())
        with pytest.raises(RecordAlreadyMinted):
            writer.add(writer.read_view.get(dataset_ref("raw")))
        assert not any(isinstance(op, (ReplaceOp, DeleteOp)) for plan in Recorder.plans for op in plan)

    def test_an_existing_uid_and_id_pair_refuses_before_plan_construction(self, writer):
        minted = observed_dataset()
        writer.add(minted)
        with pytest.raises(RecordAlreadyMinted):
            writer.add(minted)
        assert len(Recorder.plans) == 1

    def test_the_minted_node_is_returned_as_nodes_mints_it(self, writer):
        minted = observed_dataset()
        assert writer.add(minted).uid == minted.uid

    def test_a_stale_governed_stamp_refuses_before_execution(self, writer):
        stale = observed_dataset()
        stale.facets[stored.EMPIRICAL_OBSERVATION_FACET]["locator"] = "instrument:changed"

        with pytest.raises(ValidationRefused, match="semantic-identity stamp"):
            writer.add(stale)

        assert Recorder.plans == []

    def test_a_missing_governed_stamp_refuses_before_execution(self, writer):
        unstamped = observed_dataset()
        del unstamped.facets[stored.SEMANTIC_IDENTITY_FACET]

        with pytest.raises(ValidationRefused, match="semantic-identity stamp"):
            writer.add(unstamped)

        assert Recorder.plans == []

    def test_an_unrenderable_node_refuses_before_execution(self, writer):
        node = Node(id="discussion:surrogate", kind="discussion", title="surrogate", body="\ud800")

        with pytest.raises(ValidationRefused, match="losslessly renderable"):
            writer.add(node)

        assert Recorder.plans == []


class TestTheBasisRefusal:
    def test_a_source_with_no_accepted_external_identifier_refuses(self, writer):
        with pytest.raises(BasisMissing):
            stored.source_node(title="A paper", identifiers={})

    def test_a_hand_built_source_with_no_basis_refuses_at_the_boundary(self, writer):
        node = stored.governed_node(
            "source",
            "handle",
            "A paper",
            {stored.SOURCE_FACET: {"identifiers": {}}},
            (),
        )
        with pytest.raises(BasisMissing):
            writer.add(node)

    def test_a_source_with_a_doi_is_minted(self, writer):
        assert writer.add(stored.source_node(title="A paper", identifiers={"doi": "10.1234/abc"})).id

    def test_an_unaccepted_identifier_is_not_a_basis(self, writer):
        # The set is closed: a url or a title-and-year is not an external
        # identifier, and there is no derived-identity escape to reach.
        with pytest.raises(IdentifierMalformed) as caught:
            stored.source_node(title="A paper", identifiers={"url": "https://example.org"})
        assert caught.value.reason == "unknown-scheme"

    def test_a_dataset_with_no_content_identity_refuses(self, writer):
        unpinned = stored.governed_node("dataset", "d1", "DepMap", {stored.DATASET_FACET: {"resources": []}}, ())
        with pytest.raises(BasisMissing):
            writer.add(unpinned)

    def test_a_dataset_with_one_unpinned_resource_refuses(self, writer):
        half = stored.governed_node(
            "dataset", "d1", "DepMap", {stored.DATASET_FACET: {"resources": [*pinned("d1"), {"name": "unpinned"}]}}, ()
        )
        with pytest.raises(BasisMissing):
            writer.add(half)

    def test_a_dataset_whose_bytes_are_held_nowhere_is_minted(self, writer):
        # The admission ramp's narrowing: identity is not holding. The
        # add path performs no holding check — `declared` / `held` is derived on
        # read and never stored.
        minted = writer.add(stored.dataset_node(title="DepMap 24Q2", resources=PINNED))
        assert writer.read_view.holds(minted.id)

    def test_a_note_is_not_what_a_missing_basis_coerces_to(self, writer):
        with pytest.raises(BasisMissing):
            stored.source_node(title="A paper", identifiers={})
        assert not any(n.kind == "source" for n in writer.read_view.iter_stored())


class TestTheWriteBoundary:
    def test_an_assesses_edge_whose_run_has_no_observes_input_refuses(self, writer):
        with pytest.raises(EligibilityUnmet):
            writer.add(admissible(writer, observes=False))

    def test_an_admissible_assesses_edge_is_minted(self, writer):
        assert writer.add(admissible(writer)).id == "assessment:a1"

    def test_an_assessment_naming_a_run_this_corpus_does_not_hold_refuses(self, writer):
        writer.add(stored.proposition_node("p1", title="p1", claim={"operator": "affects"}))
        with pytest.raises(EligibilityUnmet):
            writer.add(
                stored.assessment_node(
                    "a1",
                    title="a1",
                    spec="analysis-spec:s1",
                    run="run:elsewhere",
                    proposition="proposition:p1",
                    outcome="supported",
                    interpretation_rule="rule:threshold",
                    target=typed_target(estimand=typed_estimand(), applicability=typed_applicability()),
                )
            )


class TestTheRefusalsWrapAndOrder:
    def test_add_reserves_family_owned_kinds_before_document_validation(self, writer):
        retraction = stored.retraction_node(
            title="r",
            target=stored.NodeTarget("assessment:a1", "assessment:a1", "sha256:" + "cd" * 32),
            reason="defective-code",
            rationale="invalid",
            grounds=("verification:v1",),
            actor=ACTOR,
            event_token="event-1",
        )
        retraction.metadata = NodeMetadata.model_construct(version="bad")
        with pytest.raises(WriteRefused, match="a retraction enters through retract"):
            writer.add(retraction)

        report = Node.model_construct(id="act-report:r1", kind="act-report")
        with pytest.raises(
            WriteRefused,
            match="an act-report is minted by the boundary and stored by import",
        ):
            writer.add(report)

    def test_a_document_validation_failure_is_wrapped(self, writer):
        malformed = Node.model_construct(
            id="dataset:d1", uid="a" * 32, kind="run", title="wrong kind", facets={}, relations=[]
        )
        with pytest.raises(ValidationRefused) as refused:
            writer.add(malformed)
        assert refused.value.__cause__ is not None

    def test_a_forged_nested_model_is_revalidated_before_add(self, writer):
        malformed = observed_dataset()
        malformed.metadata = NodeMetadata.model_construct(version="bad")

        with pytest.raises(ValidationRefused):
            writer.add(malformed)

        assert not writer.read_view.holds(malformed.id)
        assert Recorder.plans == []

    def test_a_collision_is_wrapped_and_no_nodes_error_escapes_raw(self, writer):
        first = observed_dataset()
        writer.add(first)
        second = observed_dataset("other")
        second.uid = first.uid
        with pytest.raises(CollisionRefused) as refused:
            writer.add(second)
        assert isinstance(refused.value.__cause__, CollisionError)

    def test_an_identity_claim_held_by_another_uid_is_a_collision(self, writer):
        writer.add(observed_dataset())
        twin = observed_dataset()  # same id, fresh uid
        with pytest.raises(CollisionRefused):
            writer.add(twin)

    def test_every_refusal_is_a_science_error(self, writer):
        assert issubclass(WriteRefused, ScienceError)
        for refusal in (RecordAlreadyMinted, BasisMissing, EligibilityUnmet, ValidationRefused, CollisionRefused):
            assert issubclass(refusal, WriteRefused)

    def test_the_add_only_guard_refuses_before_the_basis_check(self, writer):
        minted = writer.add(observed_dataset())
        minted.facets[stored.DATASET_FACET]["resources"] = []  # no content identity any more
        with pytest.raises(RecordAlreadyMinted):
            writer.add(minted)

    def test_the_basis_check_refuses_before_eligibility(self, writer):
        # A dataset with no content identity and an assesses edge it could not
        # support either: the earlier refusal is the one raised.
        node = stored.governed_node("dataset", "d1", "d1", {stored.DATASET_FACET: {"resources": []}}, ())
        node.relations.append(stored.Relation(source=node.id, predicate=stored.ASSESSES, target="proposition:p1"))
        with pytest.raises(BasisMissing):
            writer.add(node)

    def test_eligibility_refuses_before_document_validation(self, writer):
        malformed = stored.assessment_node(
            "a1",
            title="a1",
            spec="analysis-spec:s1",
            run="run:elsewhere",
            proposition="proposition:p1",
            outcome="supported",
            interpretation_rule="rule:threshold",
            target=typed_target(estimand=typed_estimand(), applicability=typed_applicability()),
        )
        malformed.kind = "run"  # a document-validation failure, behind an eligibility one
        with pytest.raises(EligibilityUnmet):
            writer.add(malformed)

    def test_document_validation_refuses_before_the_collision_check(self, writer):
        writer.add(observed_dataset())
        malformed = Node.model_construct(
            id="dataset:raw", uid="b" * 32, kind="run", title="colliding and malformed", facets={}, relations=[]
        )
        with pytest.raises(ValidationRefused):
            writer.add(malformed)


class TestTheExecutionLayerCrossesUnwrapped:
    def test_an_executor_failure_is_not_translated_into_a_write_refusal(self, tmp_path):
        class Failing:
            def __init__(self, root):
                self.root = root

            def execute(self, plan):
                raise ExecutionError("engine said no", index=None, applied=None)

        writer = CorpusWriter(tmp_path, Failing, authority=FULL, profile=BASE)
        with pytest.raises(ExecutionError) as raised:
            writer.add(observed_dataset())
        assert not isinstance(raised.value, ScienceError)


class TestTheOperationLock:
    """A deterministic barrier check, for the failure it exists to catch: a
    lock covering only `execute` lets the second add complete its reads and its
    planning while the first is still inside the engine, and two plans reach the
    executor with no collision refused anywhere."""

    def test_two_writers_one_root_share_lock_and_state(self, tmp_path):
        Recorder.plans = []
        a = CorpusWriter(tmp_path, Recorder, authority=FULL, profile=BASE)
        b = CorpusWriter(tmp_path, Recorder, authority=FULL, profile=BASE)

        assert a._operation._lock is b._operation._lock
        minted = a.add(stored.proposition_node("p", title="p", claim={"operator": "affects"}))
        assert b.read_view.holds(minted.id)

        other = CorpusWriter(tmp_path / "other", Recorder, authority=FULL, profile=BASE)
        assert other._operation._lock is not a._operation._lock

    def test_second_writer_with_different_factory_refuses(self, tmp_path):
        CorpusWriter(tmp_path, Recorder, authority=FULL, profile=BASE)
        with pytest.raises(ScienceError):
            CorpusWriter(tmp_path, DefaultExecutor, authority=FULL, profile=BASE)

    def test_open_corpus_twice_shares_state(self, tmp_path):
        a = open_corpus(tmp_path, authority=FULL, profile=BASE)
        b = open_corpus(tmp_path, authority=FULL, profile=BASE)
        assert a._operation._lock is b._operation._lock

    def test_two_same_uid_adds_are_serialized_end_to_end(self, tmp_path):
        entered = threading.Event()
        release = threading.Event()
        plans: list[list] = []
        lock = threading.Lock()

        class Barrier:
            def __init__(self, root):
                self._inner = DefaultExecutor(root)

            def execute(self, plan):
                with lock:
                    plans.append(list(plan))
                entered.set()
                assert release.wait(timeout=10)
                self._inner.execute(plan)

        first_writer = CorpusWriter(tmp_path, Barrier, authority=FULL, profile=BASE)
        second_writer = CorpusWriter(tmp_path, Barrier, authority=FULL, profile=BASE)
        first = observed_dataset("first")
        second = observed_dataset("second")
        second.uid = first.uid  # same uid, different id

        outcome: list[BaseException | None] = [None]

        def add_first():
            first_writer.add(first)

        def add_second():
            try:
                second_writer.add(second)
                outcome[0] = None
            except BaseException as caught:  # noqa: BLE001 - the outcome is the assertion
                outcome[0] = caught

        one = threading.Thread(target=add_first)
        one.start()
        assert entered.wait(timeout=10)  # the first add is inside the executor

        two = threading.Thread(target=add_second)
        two.start()
        # Long enough for the second add to reach whatever it blocks on: under
        # the operation lock that is the lock itself, and under an execute-only
        # lock it is the barrier, with its plan already built.
        time.sleep(0.25)
        try:
            with lock:
                planned = len(plans)
        finally:
            # Released whatever the count turned out to be: a failing assertion
            # must not leave two threads parked on a barrier.
            release.set()
            one.join(timeout=10)
            two.join(timeout=10)

        assert planned == 1  # exactly one plan reached the executor
        assert isinstance(outcome[0], CollisionRefused)
        assert len(plans) == 1
        assert not one.is_alive() and not two.is_alive()

    def test_a_write_during_a_capture_refuses_and_commits_nothing(self, tmp_path):
        """The build's capture excludes writers without queueing them: the add
        refuses where it stands, and nothing of it reaches the executor."""
        Recorder.plans = []
        writer = CorpusWriter(tmp_path, Recorder, authority=FULL, profile=BASE)
        node = observed_dataset("captured")
        outcome: list[BaseException | None] = [None]

        def add_under_capture():
            try:
                writer.add(node)
            except BaseException as caught:  # noqa: BLE001 - the outcome is the assertion
                outcome[0] = caught

        with writer._state.lock.capture():
            attempt = threading.Thread(target=add_under_capture)
            attempt.start()
            # Bounded: a writer that queued behind the capture would still be
            # alive here, and this join would be the thing that reports it.
            attempt.join(timeout=10)
            assert not attempt.is_alive()

        assert isinstance(outcome[0], BuildHold)
        assert Recorder.plans == []
        assert not writer.read_view.holds(node.id)

    def test_cooperating_writers_still_serialize_and_succeed(self, tmp_path):
        """No capture, no refusal: four writers released together all land."""
        Recorder.plans = []
        writers = [CorpusWriter(tmp_path, Recorder, authority=FULL, profile=BASE) for _ in range(4)]
        nodes = [observed_dataset(f"co{index}") for index in range(4)]
        together = threading.Barrier(len(writers))
        failures: list[BaseException] = []

        def add(writer, node):
            try:
                together.wait(timeout=10)  # every writer arrives at once
                writer.add(node)
            except BaseException as caught:  # noqa: BLE001 - the outcome is the assertion
                failures.append(caught)

        threads = [threading.Thread(target=add, args=(writer, node)) for writer, node in zip(writers, nodes)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=10)
            assert not thread.is_alive()

        assert failures == []
        assert len(Recorder.plans) == len(nodes)
        assert all(writers[0].read_view.holds(node.id) for node in nodes)


class TestTheLockOnlyLookup:
    """`_operation_lock_for`: the same per-root lock, without a `Corpus`.

    Audit locks a root it never opens, and the root it audits may be exactly
    the one whose bytes are damaged — so the lookup that hands out the lock
    cannot be the one that also builds a corpus and reads every node. Two
    entry points, one registry, one lock object: a lock that merely behaved
    like the writer's would serialize nothing.
    """

    def test_the_lookup_yields_the_lock_the_write_api_later_holds(self, tmp_path):
        looked_up = _operation_lock_for(tmp_path)
        writer = CorpusWriter(tmp_path, Recorder, authority=FULL, profile=BASE)

        assert writer._operation._lock is looked_up

    def test_the_write_apis_lock_is_what_a_later_lookup_yields(self, tmp_path):
        # The other order, because a lookup that constructed a second lock
        # after the writer had one would still pass the arm above.
        writer = CorpusWriter(tmp_path, Recorder, authority=FULL, profile=BASE)

        assert _operation_lock_for(tmp_path) is writer._operation._lock

    def test_the_lookup_resolves_the_root_the_way_the_write_api_does(self, tmp_path):
        (tmp_path / "sub").mkdir()
        writer = CorpusWriter(tmp_path, Recorder, authority=FULL, profile=BASE)

        assert _operation_lock_for(tmp_path / "sub" / "..") is writer._operation._lock

    def test_the_lookup_works_over_damaged_node_bytes(self, tmp_path):
        (tmp_path / "dataset").mkdir()
        (tmp_path / "dataset" / "broken.md").write_text("---\nnot: a node\n---\n", encoding="utf-8")

        looked_up = _operation_lock_for(tmp_path)

        assert isinstance(looked_up, OperationLock)
        assert _operation_lock_for(tmp_path) is looked_up
        # The corpus-constructing entry point cannot serve here, which is why
        # the lock-only one exists.
        with pytest.raises(ValidationError):
            CorpusWriter(tmp_path, Recorder, authority=FULL, profile=BASE)

    def test_two_roots_do_not_share_a_lock(self, tmp_path):
        assert _operation_lock_for(tmp_path / "one") is not _operation_lock_for(tmp_path / "two")


class TestTheUnresolvedRoot:
    """The settling hold and the routed executor."""

    def test_a_fresh_root_state_is_unresolved_and_the_first_write_settles_it(self, tmp_path):
        from beliefs.corpus import _root_state_for

        writer = CorpusWriter(tmp_path, DefaultExecutor, authority=FULL, profile=BASE)
        state = _root_state_for(tmp_path, DefaultExecutor)
        assert state.unresolved is True and state.recover is None
        writer.add(stored.proposition_node("p1", title="p1", claim={"operator": "affects"}))
        assert state.unresolved is False

    def test_the_root_state_binds_the_factory_recover_and_wraps_its_executors(self, tmp_path):
        from beliefs.corpus import _root_state_for, _RoutedExecutor

        calls = []

        class Factory:
            def __call__(self, root):
                return DefaultExecutor(root)

            def recover(self, root):
                calls.append(root)

        factory = Factory()
        writer = CorpusWriter(tmp_path, factory, authority=FULL, profile=BASE)
        state = _root_state_for(tmp_path, factory)
        assert state.recover == factory.recover  # bound methods compare by receiver and function
        assert type(state.corpus.executor) is _RoutedExecutor  # the corpus submits through the wrapper
        assert state.corpus.executor._state is state  # resolved lazily; construction never read the holder
        writer.add(stored.proposition_node("p1", title="p1", claim={"operator": "affects"}))
        assert calls == [tmp_path.resolve()]  # settled once, before the first prepare
        writer._reconstruct()
        assert type(state.corpus.executor) is _RoutedExecutor  # the wrapper survives a rebuild

    def test_a_failed_submission_leaves_the_root_unresolved_and_the_next_write_recovers_first(self, tmp_path):
        from beliefs.corpus import _root_state_for

        events = []

        class Halting(DefaultExecutor):
            fail = False

            def execute(self, plan):
                if Halting.fail:
                    Halting.fail = False
                    raise ExecutionError("halted", index=0, applied=0)
                events.append("execute")
                return super().execute(plan)

        class Factory:
            def __call__(self, root):
                return Halting(root)

            def recover(self, root):
                events.append("recover")

        factory = Factory()
        writer = CorpusWriter(tmp_path, factory, authority=FULL, profile=BASE)
        writer.add(stored.proposition_node("p0", title="p0", claim={"operator": "affects"}))
        events.clear()
        Halting.fail = True
        with pytest.raises(ExecutionError):
            writer.add(stored.proposition_node("p1", title="p1", claim={"operator": "affects"}))
        assert _root_state_for(tmp_path, factory).unresolved is True
        writer.add(stored.proposition_node("p2", title="p2", claim={"operator": "affects"}))
        assert events == ["recover", "execute"]
        assert _root_state_for(tmp_path, factory).unresolved is False

    def test_a_failed_index_update_after_a_successful_submission_leaves_the_root_unresolved(
        self, tmp_path, monkeypatch
    ):
        from beliefs.corpus import _root_state_for

        writer = CorpusWriter(tmp_path, DefaultExecutor, authority=FULL, profile=BASE)
        writer.add(stored.proposition_node("p0", title="p0", claim={"operator": "affects"}))
        state = _root_state_for(tmp_path, DefaultExecutor)
        index_type = type(state.corpus.index)
        original = index_type.upsert
        monkeypatch.setattr(index_type, "upsert", lambda self, node: (_ for _ in ()).throw(RuntimeError("index down")))
        with pytest.raises(RuntimeError, match="index down"):
            writer.add(stored.proposition_node("p1", title="p1", claim={"operator": "affects"}))
        assert state.unresolved is True  # the executor returned; the state update did not complete
        monkeypatch.setattr(index_type, "upsert", original)
        writer.add(stored.proposition_node("p2", title="p2", claim={"operator": "affects"}))
        assert state.unresolved is False

    def test_a_failed_recovery_keeps_the_root_unresolved_and_blocks_the_prepare(self, tmp_path):
        from beliefs.corpus import _root_state_for

        class Factory:
            def __call__(self, root):
                return DefaultExecutor(root)

            def recover(self, root):
                raise ExecutionError("engine down", index=None, applied=None)

        factory = Factory()
        writer = CorpusWriter(tmp_path, factory, authority=FULL, profile=BASE)
        with pytest.raises(ExecutionError, match="engine down"):
            writer.add(stored.proposition_node("p1", title="p1", claim={"operator": "affects"}))
        assert _root_state_for(tmp_path, factory).unresolved is True
        assert not (tmp_path / "proposition").exists()
        assert _operation_lock_for(tmp_path)._holder is None  # the hold released on the settlement failure

    def test_the_raw_lock_does_not_settle(self, tmp_path):
        from beliefs.corpus import _root_state_for

        calls = []

        class Factory:
            def __call__(self, root):
                return DefaultExecutor(root)

            def recover(self, root):
                calls.append(root)

        factory = Factory()
        CorpusWriter(tmp_path, factory, authority=FULL, profile=BASE)
        with _operation_lock_for(tmp_path):
            pass
        assert calls == [] and _root_state_for(tmp_path, factory).unresolved is True

    def test_the_settling_hold_is_the_only_raw_lock_entry_in_the_writer(self):
        import ast
        import inspect

        from beliefs import corpus as module

        tree = ast.parse(inspect.getsource(module))
        entries = [
            (node.lineno, ast.unparse(node.func))
            for node in ast.walk(tree)
            if isinstance(node, ast.Call)
            and isinstance(node.func, ast.Attribute)
            and node.func.attr == "__enter__"
            and ast.unparse(node.func.value) == "self._lock"
        ]
        # `_SettlingHold.__enter__` is the one place the bare OperationLock is entered from the
        # write API; every `with self._operation:` in the bodies goes through it.
        assert len(entries) == 1, entries
        withs = [
            ast.unparse(item.context_expr)
            for node in ast.walk(tree)
            if isinstance(node, ast.With)
            for item in node.items
        ]
        assert "self._state.lock" not in withs and "self._lock" not in withs


class TestTheRegistryUnderARecreatedRoot:
    """beliefs-efa63f: the per-root registry is in-process and authoritative. A root
    deleted and recreated at one path under a live process is outside the single-writer
    obligation, so the registry cannot tell — and pytest under
    `tmp_path_retention_policy=failed` does exactly that between tests. The eviction seam
    is what the conftest fixture calls at teardown; the hazard test is why."""

    @staticmethod
    def _open_and_write(root):
        writer = CorpusWriter(root, DefaultExecutor, authority=FULL, profile=BASE)
        writer.add(stored.proposition_node("p1", title="p1", claim={"operator": "affects"}))
        return writer

    def test_without_eviction_a_recreated_root_is_served_the_previous_corpus(self, tmp_path):
        import shutil

        root = tmp_path / "corpus"
        self._open_and_write(root)
        shutil.rmtree(root)
        root.mkdir()
        # The path holds nothing; a writer opened there is served the registry's state,
        # whose index still resolves `p1`. This is the hazard.
        assert not any(root.iterdir())
        reopened = CorpusWriter(root, DefaultExecutor, authority=FULL, profile=BASE)
        assert reopened.read_view.holds("proposition:p1")

    def test_eviction_makes_a_recreated_root_open_fresh(self, tmp_path):
        import shutil

        from beliefs.corpus import _forget_roots_under, _root_state_for

        root = tmp_path / "corpus"
        self._open_and_write(root)
        before = _root_state_for(root, DefaultExecutor)
        shutil.rmtree(root)
        root.mkdir()
        _forget_roots_under(tmp_path)
        reopened = CorpusWriter(root, DefaultExecutor, authority=FULL, profile=BASE)
        assert not reopened.read_view.holds("proposition:p1")
        assert _root_state_for(root, DefaultExecutor) is not before
        assert _operation_lock_for(root) is _root_state_for(root, DefaultExecutor).lock

    def test_eviction_is_by_prefix_and_leaves_every_other_root_alone(self, tmp_path):
        from beliefs.corpus import _ROOT_STATES, _forget_roots_under, _root_state_for

        inside = tmp_path / "a" / "corpus"
        sibling = tmp_path / "ab"  # shares the string prefix `a`, not the directory
        outside = tmp_path / "b"
        for root in (inside, sibling, outside):
            root.mkdir(parents=True)
            _root_state_for(root, DefaultExecutor)
        _forget_roots_under(tmp_path / "a")
        assert str(inside.resolve()) not in _ROOT_STATES
        assert str(sibling.resolve()) in _ROOT_STATES and str(outside.resolve()) in _ROOT_STATES


def test_a_spec_record_whose_identity_is_false_is_refused_at_add(tmp_path):
    from fixtures_cut3 import spec_draft, spec_rules
    from test_audit import _false_spec_record
    from test_relocation import _writer

    from beliefs.errors import MalformedRecord
    from beliefs.spec import freeze

    writer = _writer(tmp_path / "corpus")
    with pytest.raises(MalformedRecord):
        writer.add(_false_spec_record(freeze(spec_draft(), held_rules=spec_rules(), **freeze_context())))
    assert writer.read_view.resolve("analysis-spec:forged") is None


def test_validated_node_is_the_facade_rule_factored_out():
    from nodes.core.node import Node

    from beliefs import stored
    from beliefs.corpus import ReadView, validated_node
    from beliefs.errors import SemanticHashMissing

    node = Node(id="proposition:p", kind="proposition", title="p", facets={"proposition": {"operator": "affects"}})
    with pytest.raises(SemanticHashMissing):
        validated_node(node)
    stamped = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    assert validated_node(stamped) is stamped
    assert ReadView._validated(stamped) is stamped


def test_record_not_present_exposes_its_refusal_context():
    from beliefs.errors import RecordNotPresent, ResolutionRefused, ScienceError
    from beliefs.world.read import BoundStamp

    stamp = BoundStamp("a" * 64, (("corpus", "state"),))
    refusal = RecordNotPresent("proposition:p", "corpus", stamp)
    assert issubclass(RecordNotPresent, ScienceError)
    assert not issubclass(RecordNotPresent, ResolutionRefused)
    assert refusal.ref == "proposition:p"
    assert refusal.corpus_id == "corpus"
    assert refusal.stamp is stamp
    assert str(refusal) == (
        "proposition:p: recorded in corpus, a covered corpus with no carrier here "
        "(publication aaaaaaaaaaaa…); the record is elsewhere, not gone"
    )


class TestDatasetAddress:
    """A dataset's stored id is its derived address, on every write path."""

    @staticmethod
    def handle(seed: str, node_id: str = "dataset:handle") -> Node:
        node = stored.governed_node(
            "dataset",
            node_id.partition(":")[2],
            seed,
            {stored.DATASET_FACET: {"resources": pinned(seed)}},
            (),
        )
        return node

    def test_a_handle_addressed_dataset_refuses_on_add(self, writer):
        with pytest.raises(DatasetAddressDisagreement) as caught:
            writer.add(self.handle("h"))
        assert dataset_ref("h") in str(caught.value)
        assert not writer.read_view.holds("dataset:handle")

    def test_the_same_bytes_at_the_derived_address_are_admitted(self, writer):
        minted = writer.add(stored.dataset_node(title="h", resources=pinned("h")))
        assert minted.id == dataset_ref("h")

    def test_a_second_add_of_one_byte_set_collides(self, writer):
        writer.add(stored.dataset_node(title="first", resources=pinned("h")))
        with pytest.raises(CollisionRefused):
            writer.add(stored.dataset_node(title="second", resources=pinned("h")))

    def test_a_bundle_with_a_handle_addressed_dataset_refuses_naming_the_member(self, tmp_path):
        from test_relocation import _writer

        importer = _writer(tmp_path / "importer")
        bad = self.handle("h")
        with pytest.raises(ImportRefused) as caught:
            importer.import_bundle(
                [bad],
                observer="o",
                instrument="i",
                opened_at="2026-09-14T00:00:00Z",
                closed_at="2026-09-14T00:00:01Z",
            )
        assert caught.value.member == bad.id
        assert not importer.read_view.holds(bad.id)

    def test_the_basis_refusal_still_precedes_the_address_check(self, writer):
        # An unpinned hand-built record is BasisMissing, never a disagreement over an address it lacks.
        unpinned = stored.governed_node(
            "dataset",
            "handle",
            "u",
            {stored.DATASET_FACET: {"resources": []}},
            (),
        )
        with pytest.raises(BasisMissing):
            writer.add(unpinned)


class TestEstimandTargetMatch:
    """The boundary refuses a spec whose estimand does
    not answer the claim its target proposition carries."""

    def _proposition(self, writer, claim):
        from beliefs.projection import project_claim

        return writer.add(stored.proposition_node("p", title="p", claim=project_claim(claim)))

    def test_a_spec_answering_its_target_is_admitted(self, typed_writer):
        from fixtures_cut3 import TESTING_CLAIM, spec_draft, spec_rules

        target = self._proposition(typed_writer, TESTING_CLAIM)
        spec = freeze(spec_draft(target=target.id), held_rules=spec_rules(), **freeze_context())
        assert typed_writer.add(stored.analysis_spec_node(spec)).id == f"analysis-spec:{spec.identity}"

    def test_a_spec_built_against_another_claim_at_the_same_operator_is_refused(self, typed_writer):
        from fixtures_cut3 import TESTING_PROFILE, spec_draft, spec_rules

        from beliefs.claim import Referent, build_claim

        other = build_claim(
            TESTING_PROFILE,
            operator="testing/affects",
            roles={
                "cause": Referent("testing/entity", "EX:gene-z"),
                "effect": Referent("testing/outcome", "EX:pheno-y"),
            },
            layer="causal",
            polarity="positive",
        )
        target = self._proposition(typed_writer, other)
        spec = freeze(
            spec_draft(target=target.id), held_rules=spec_rules(), **freeze_context()
        )  # estimand built against TESTING_CLAIM
        with pytest.raises(ValidationRefused, match="estimand-target-mismatch"):
            typed_writer.add(stored.analysis_spec_node(spec))

    def test_an_unresolvable_target_is_refused(self, typed_writer):
        from fixtures_cut3 import spec_draft, spec_rules

        spec = freeze(spec_draft(target="proposition:elsewhere"), held_rules=spec_rules(), **freeze_context())
        with pytest.raises(ValidationRefused, match="estimand-target-unresolvable"):
            typed_writer.add(stored.analysis_spec_node(spec))

    def test_the_inconsistent_stored_pair_is_caught_by_operator_equality(self, typed_writer):
        """The stored-pair case: the target's true claim hash beside another operator."""

        from fixtures_cut3 import TESTING_CLAIM, TESTING_PROFILE, spec_draft, spec_rules

        from beliefs.claim import Member, Referent, build_claim
        from beliefs.identity import v1
        from beliefs.projection import claim_identity
        from beliefs.spec import SPEC_DOMAIN, frozen_projection

        target = self._proposition(typed_writer, TESTING_CLAIM)
        event = Referent("testing/event", "EX:e-1")
        correlates = build_claim(
            TESTING_PROFILE,
            operator="testing/correlates-with",
            roles={"parties": [Member(event), Member(Referent("testing/product", "EX:p-1"))]},
            layer="statistical",
            polarity="positive",
        )
        from fixtures_cut3 import event_estimand

        foreign = event_estimand(correlates)
        spec = freeze(
            spec_draft(target=target.id, estimand=foreign),
            held_rules=spec_rules(),
            **{**freeze_context(), "claim": correlates},
        )
        projection = frozen_projection(spec)
        projection["estimand"]["claim"] = claim_identity(TESTING_CLAIM)  # type: ignore[index]  # the target's true hash, another operator
        text = v1.encode(projection)
        identity = v1.digest(SPEC_DOMAIN, projection)
        node = stored._node(
            "analysis-spec",
            identity,
            "forged",
            {stored.ANALYSIS_SPEC_FACET: {"identity": identity, "projection": text.decode()}},
            (),
        )
        with pytest.raises(ValidationRefused, match="estimand-target-mismatch.*operator"):
            typed_writer.add(node)

    def test_spec_estimand_not_admitted_for_target_refuses(self, typed_writer):
        """R12 at the door: the stored reader restores shape only, so admission
        is checked against the target's claim. Only `affects-entity-entity`
        admits `cause: entity, effect: entity`; the estimand carries that claim's
        identity and operator but `affects-entity-outcome`'s level sort and measure."""
        from fixtures_cut3 import TESTING_CLAIM, TESTING_PROFILE, spec_draft, spec_rules

        from beliefs.claim import Referent, build_claim
        from beliefs.decode import estimand_from_stored
        from beliefs.estimand import estimand_projection
        from beliefs.projection import claim_identity, project_claim

        entity_entity = build_claim(
            TESTING_PROFILE,
            operator="testing/affects",
            roles={"cause": Referent("testing/entity", "EX:gene-x"), "effect": Referent("testing/entity", "EX:gene-y")},
            layer="causal",
            polarity="positive",
        )
        projection = estimand_projection(spec_draft().estimand)  # affects-entity-outcome's fields
        projection["claim"] = claim_identity(entity_entity)
        shape_only = estimand_from_stored(projection, profile=TESTING_PROFILE)
        target = typed_writer.add(stored.proposition_node("ee", title="ee", claim=project_claim(entity_entity)))
        from beliefs.identity import v1
        from beliefs.spec import SPEC_DOMAIN, frozen_projection, restore

        projection = frozen_projection(
            freeze(spec_draft(target=target.id), held_rules=spec_rules(), **freeze_context())
        )
        projection["estimand"] = estimand_projection(shape_only)
        spec = restore(v1.digest(SPEC_DOMAIN, projection), v1.encode(projection), profile=TESTING_PROFILE)
        with pytest.raises(ValidationRefused, match="estimand-not-admitted"):
            typed_writer.add(stored.analysis_spec_node(spec))

        # The same fields over the `entity`→`outcome` claim, which both instantiations admit, write.
        admitted_target = self._proposition(typed_writer, TESTING_CLAIM)
        admitted = freeze(spec_draft(target=admitted_target.id), held_rules=spec_rules(), **freeze_context())
        assert admitted.estimand.claim == claim_identity(TESTING_CLAIM)
        assert typed_writer.add(stored.analysis_spec_node(admitted)).id == f"analysis-spec:{admitted.identity}"


class TestTheAssumptionsRegister:
    """The register mints through `add` (design §9.1) and the analysis-spec
    door refuses a cited register that is not current (§9.3, case 11)."""

    PROSE: ClassVar[dict[str, Any]] = {
        "collapses": "c",
        "licenses": "l",
        "not_established": "n",
        "status": "provisional",
    }

    def _register(self, describes=None, *, entries=None):
        from fixtures_cut3 import TESTING_PROFILE

        from beliefs.register import AssumptionsRegister, RegisterEntry

        return AssumptionsRegister(
            describes=describes or "testing:" + TESTING_PROFILE.activated_contracts["testing"],
            previous=None,
            entries=entries or {"sort:testing/entity": RegisterEntry(**self.PROSE)},
        )

    def _spec(self, writer, registers):
        from fixtures_cut3 import TESTING_CLAIM, spec_draft, spec_rules

        from beliefs.projection import project_claim

        target = writer.add(stored.proposition_node("p", title="p", claim=project_claim(TESTING_CLAIM)))
        from fixtures_cut3 import MEASUREMENT_RECORDS, FixtureRecords

        records = FixtureRecords()
        records.nodes.update(MEASUREMENT_RECORDS.nodes)
        for id in registers:
            records.nodes[id] = writer.read_view.get(id)
        return freeze(
            spec_draft(target=target.id, registers=tuple(registers)),
            held_rules=spec_rules(),
            **{**freeze_context(), "records": records},
        )

    def test_register_mints_through_add(self, typed_writer):
        from beliefs.register import register_from_stored, register_identity

        value = self._register()
        minted = typed_writer.add(stored.assumptions_register_node(value, body="why these collapses"))
        assert minted.id == register_identity(value)
        assert register_from_stored(typed_writer.read_view.get(minted.id)) == value

    def test_a_malformed_register_refuses_at_add(self, typed_writer):
        """Task 3 review M2: `add` reads the register facet through its reader."""
        node = stored.assumptions_register_node(self._register())
        bad = stored._node(  # a stamped record whose facet its reader refuses
            "assumptions-register",
            node.id.partition(":")[2],
            "bad",
            {
                "assumptions-register": node.facets["assumptions-register"]
                | {"entries": {"operator:testing/x": self.PROSE}}
            },
            (),
        )
        with pytest.raises(MalformedRecord, match="typed declaration address"):
            typed_writer.add(bad)
        assert typed_writer.read_view.resolve(node.id) is None

    def test_spec_citing_stale_register_refuses(self, typed_writer):
        """Case 11: a register describing the testing contract at another
        identity is held, `freeze` accepts the spec citing it, the door refuses."""
        from beliefs.register import register_identity

        stale = self._register("testing:" + "0" * 64)
        typed_writer.add(stored.assumptions_register_node(stale))
        spec = self._spec(typed_writer, [register_identity(stale)])  # freeze accepts
        with pytest.raises(RegisterNotCurrent, match="not the pinned"):
            typed_writer.add(stored.analysis_spec_node(spec))
        assert typed_writer.read_view.resolve(f"analysis-spec:{spec.identity}") is None

    def test_spec_citing_an_unheld_or_foreign_register_refuses(self, typed_writer):
        from fixtures_cut3 import spec_draft, spec_rules

        from beliefs.register import register_identity

        foreign = self._register("biology:" + "1" * 64, entries={})
        typed_writer.add(stored.assumptions_register_node(foreign))
        target = self._spec(typed_writer, []).target
        for cited, reason in (
            (register_identity(self._register()), "not held"),
            (register_identity(foreign), "does not activate"),
        ):
            from fixtures_cut3 import MEASUREMENT_RECORDS, FixtureRecords

            records = FixtureRecords()
            records.nodes.update(MEASUREMENT_RECORDS.nodes)
            # Authorship holds this register even when the receiving corpus does not.
            external = stored.assumptions_register_node(self._register())
            records.nodes[external.id] = external
            records.nodes[register_identity(foreign)] = typed_writer.read_view.get(register_identity(foreign))
            spec = freeze(
                spec_draft(target=target, registers=(cited,)),
                held_rules=spec_rules(),
                **{**freeze_context(), "records": records},
            )
            with pytest.raises(RegisterNotCurrent, match=reason):
                typed_writer.add(stored.analysis_spec_node(spec))

    @pytest.mark.parametrize("malformed", [True, False], ids=["malformed", "wrong-kind-alias"])
    def test_cited_register_must_restore_as_a_register(self, typed_writer, malformed):
        from fixtures_cut4 import raw_write

        register = typed_writer.add(stored.assumptions_register_node(self._register()))
        spec = self._spec(typed_writer, [register.id])
        receiver = CorpusWriter(typed_writer.root / "receiver", Recorder, authority=FULL, profile=typed_writer.profile)
        receiver.add(typed_writer.read_view.get(spec.target))
        if malformed:
            receiver.add(register)
            del register.facets["assumptions-register"]["entries"]
            stored.stamp_semantic_identity(register)
            raw_write(receiver.root, register)
            reason = "is malformed"
        else:
            dataset = stored.dataset_node(title="aliased", resources=pinned("aliased"))
            dataset.deprecated_ids.append(register.id)
            with pytest.raises(ValidationRefused, match=register.id):
                receiver.add(dataset)
            # Raw-written wrong-kind aliases on disk still refuse at spec add.
            raw_write(receiver.root, dataset)
            receiver._reconstruct()
            reason = "not a register"
        with pytest.raises(RegisterNotCurrent, match=reason):
            receiver.add(stored.analysis_spec_node(spec))

    def test_import_refuses_a_spec_citing_a_stale_register(self, tmp_path):
        from test_stored import _testing_writer

        writer = _testing_writer(tmp_path / "corpus")
        stale = writer.add(stored.assumptions_register_node(self._register("testing:" + "0" * 64)))
        spec = stored.analysis_spec_node(self._spec(writer, [stale.id]))
        with pytest.raises(ImportRefused, match="not the pinned") as refused:
            writer.import_bundle(
                [spec],
                observer="o",
                instrument="i",
                opened_at="2026-09-14T00:00:00Z",
                closed_at="2026-09-14T00:00:01Z",
            )
        assert refused.value.member == spec.id
        assert not writer.read_view.holds(spec.id)

    def test_spec_citing_current_register_writes(self, typed_writer):
        from beliefs.register import register_identity

        current = self._register()
        typed_writer.add(stored.assumptions_register_node(current))
        spec = self._spec(typed_writer, [register_identity(current)])
        assert typed_writer.add(stored.analysis_spec_node(spec)).id == f"analysis-spec:{spec.identity}"


# --- the staging doors -----------------------------------


def _staging_writer(tmp_path):
    # `DefaultExecutor` itself is the factory: a root's writers share one executor factory
    profile = coordination_profile(None, version=2)
    writer = CorpusWriter(tmp_path / "staging", DefaultExecutor, authority=FULL, profile=profile)
    writer.adopt_manifest(profile=pins_for(profile))
    return writer


def test_stage_record_writes_the_snapshot_text_byte_for_byte(tmp_path):
    writer = _staging_writer(tmp_path)
    node = stored.run_node(
        "r", title="r", spec="s", produces=["dataset:elsewhere"]
    )  # its target is not staged: no view check
    text = node_to_markdown(node)
    writer._stage_record(text)
    assert (writer.root / writer._relative_path(node)).read_text() == text


def test_stage_record_refuses_a_repeat_and_a_non_world_record(tmp_path):
    writer = _staging_writer(tmp_path)
    node = stored.run_node("r", title="r", spec="s", produces=[])
    writer._stage_record(node_to_markdown(node))
    with pytest.raises(RecordAlreadyMinted):
        writer._stage_record(node_to_markdown(node))
    project = raw_coordination_node("project", "1" * 32, "2" * 32)
    with pytest.raises(ValidationRefused):
        writer._stage_record(node_to_markdown(project))


def test_stage_record_refuses_non_canonical_text(tmp_path):
    writer = _staging_writer(tmp_path)
    node = stored.run_node("r", title="r", spec="s", produces=[])
    # the same record under a quoted title: frontmatter the canonical rendering does not
    # produce (a trailing newline would not do — it is body prose and round-trips)
    with pytest.raises(ValidationRefused, match="renders as its snapshot text"):
        writer._stage_record(node_to_markdown(node).replace("title: r\n", "title: 'r'\n", 1))
    assert not (writer.root / writer._relative_path(node)).exists()


def test_stage_marker_writes_only_a_consistent_marker(tmp_path):
    from test_publish_intent import intent

    writer = _staging_writer(tmp_path)
    marker = marker_record(intent(), world_id="d" * 32, epoch="f" * 64, selection=("run:r",))
    writer._stage_marker(marker)
    assert (writer.root / writer._relative_path(marker)).read_text() == node_to_markdown(marker)
    forged = marker.model_copy(update={"uid": "0" * 32})
    with pytest.raises(ValidationRefused):
        writer._stage_marker(forged)


@pytest.mark.parametrize(
    ("extra", "reason"),
    [
        ({stored.DISPLAY_FACET: {"statement": "s"}}, "malformed display facet"),
        ({stored.SEMANTIC_IDENTITY_FACET: {"hash": "0" * 64}}, "has no semantic-identity domain"),
    ],
    ids=["display-facet", "governed-stamp"],
)
def test_stage_marker_runs_the_display_facet_and_governed_stamp_guards(tmp_path, monkeypatch, extra, reason):
    """Both staging doors run the display-facet and governed-stamp guards.
    A marker carrying either facet is refused; the closed content rule and the
    facet-payload check refuse it first, so with those disarmed the guard itself
    is what refuses, under `_stage_record`'s message shape."""
    from test_publish_intent import intent

    from beliefs import publication

    marker = marker_record(intent(), world_id="d" * 32, epoch="f" * 64, selection=("run:r",))
    carrying = marker.model_copy(update={"facets": {**marker.facets, **extra}})
    with pytest.raises(ValidationRefused):
        _staging_writer(tmp_path / "armed")._stage_marker(carrying)
    monkeypatch.setattr(publication, "publication_content_malformed", lambda node: False)
    monkeypatch.setattr(publication, "marker_consistent", lambda node: True)
    monkeypatch.setattr(CorpusWriter, "_refuse_facet_shapes", lambda self, node: None)
    writer = _staging_writer(tmp_path / "disarmed")
    with pytest.raises(ValidationRefused, match=reason):
        writer._stage_marker(carrying)
    assert not (writer.root / "publication").exists()


def test_stage_record_refuses_a_facet_the_staging_profile_does_not_declare(tmp_path):
    """Finding 3: an unactivated domain's facet is refused, as `add` refuses it."""
    writer = _staging_writer(tmp_path)
    node = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    node.facets["biology/gene-axis"] = {"axis": "rows"}
    with pytest.raises(ValidationRefused, match="facet-unexpected"):
        writer._stage_record(node_to_markdown(stored.stamp_semantic_identity(node)))


def test_stage_marker_refuses_under_a_profile_without_coordination_v2(tmp_path):
    """Finding 3: a marker under BASE, which pins no coordination contract, is refused."""
    from test_publish_intent import intent

    writer = CorpusWriter(tmp_path / "base", DefaultExecutor, authority=FULL, profile=BASE)
    writer.adopt_manifest(profile=pins_for(BASE))
    marker = marker_record(intent(), world_id="d" * 32, epoch="f" * 64, selection=("run:r",))
    with pytest.raises(ValidationRefused, match="staged marker"):
        writer._stage_marker(marker)


def test_the_staging_doors_require_their_permits_first(tmp_path):
    from test_publish_intent import intent

    writer = _staging_writer(tmp_path)
    node = stored.run_node("r", title="r", spec="s", produces=[])
    narrow = CorpusWriter(writer.root, DefaultExecutor, authority=lacking(kinds=("run",)), profile=writer.profile)
    with pytest.raises(PermitExceeded):
        narrow._stage_record(node_to_markdown(node))
    unpublishing = CorpusWriter(
        writer.root, DefaultExecutor, authority=lacking(families=("publish",)), profile=writer.profile
    )
    with pytest.raises(PermitExceeded):
        unpublishing._stage_marker(marker_record(intent(), world_id="d" * 32, epoch="f" * 64, selection=("run:r",)))
    assert not (writer.root / "run").exists() and not (writer.root / "publication").exists()


@pytest.mark.parametrize("kind,index", [("procedure", 0), ("classification-rule", 3)])
def test_measurement_kind_mints_through_add(tmp_path, kind, index):
    from test_measurement_records import build, values
    from test_stored import _testing_writer

    writer = _testing_writer(tmp_path)
    node = build(kind, values()[index])
    assert writer.add(node).id == node.id


@pytest.mark.parametrize(
    "bad_alias",
    ["proposition:other", "untyped", "dataset:", "", ":no-kind", "dataset: bad slug"],
    ids=["wrong-kind", "untyped", "empty-slug", "empty", "missing-kind", "bad-slug"],
)
def test_add_refuses_deprecated_id_whose_kind_disagrees_or_lacks_prefix(writer, bad_alias):
    dataset = stored.dataset_node(title="d", resources=pinned("d")).model_copy(update={"deprecated_ids": [bad_alias]})
    with pytest.raises(ValidationRefused) as caught:
        writer.add(dataset)
    assert dataset.id in str(caught.value)
    assert repr(bad_alias) in str(caught.value)
    assert not writer.read_view.holds(dataset.id)


@pytest.mark.parametrize("bad_alias", ["dataset:other", "untyped"], ids=["wrong-kind", "untyped"])
def test_supersede_and_revise_refuse_cross_kind_or_untyped_deprecated_ids(writer, bad_alias):
    from fixtures_cut4 import raw_write

    first = writer.add(stored.proposition_node("p1", title="p1", claim={"operator": "affects"}))
    successor = stored.proposition_node("p2", title="p2", claim={"operator": "affects"}).model_copy(
        update={"deprecated_ids": [bad_alias]}
    )
    with pytest.raises(ValidationRefused) as caught:
        writer.supersede(successor, of=first.id)
    assert successor.id in str(caught.value) and repr(bad_alias) in str(caught.value)
    assert not writer.read_view.holds(successor.id)

    bad_candidate = first.model_copy(update={"title": "updated", "deprecated_ids": [bad_alias]})
    with pytest.raises(ValidationRefused) as caught:
        writer.revise(bad_candidate)
    assert first.id in str(caught.value) and repr(bad_alias) in str(caught.value)

    raw_dataset = stored.dataset_node(title="raw", resources=pinned("raw")).model_copy(
        update={"deprecated_ids": [bad_alias if bad_alias == "untyped" else "proposition:other"]}
    )
    raw_write(writer.root, stored.stamp_semantic_identity(raw_dataset))
    writer._reconstruct()
    revised_dataset = writer.read_view.get(raw_dataset.id).model_copy(update={"title": "revised"})
    with pytest.raises(ValidationRefused) as caught:
        writer.revise(revised_dataset)
    assert raw_dataset.id in str(caught.value)
