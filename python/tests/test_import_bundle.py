from __future__ import annotations

from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from typing import ClassVar

import pytest
from authority import ACTOR, FULL, narrowed
from fixtures_cut3 import freeze_context, spec_draft, spec_rules
from nodes.core.errors import ExecutionError
from nodes.core.node import Node
from nodes.core.relations import Relation
from nodes.core.write_plan import CreateOp, DefaultExecutor
from profiles import BASE

from beliefs import stored
from beliefs.corpus import CorpusWriter
from beliefs.errors import BundleMemberHeld, ImportRefused, PermitExceeded, PermitFact, ValidationRefused
from beliefs.identity import v1
from beliefs.report import ImportedRecords, RecordImportEntry, _mint_report
from beliefs.spec import SPEC_DOMAIN, StochasticUnseeded, freeze, frozen_projection


class Recorder:
    plans: ClassVar[list[list]] = []

    def __init__(self, root, authority=FULL):
        self._inner = DefaultExecutor(root)
        self.authority = authority

    def execute(self, plan) -> None:
        Recorder.plans.append(list(plan))
        self._inner.execute(plan)


class FakePort:
    profile = BASE
    intents: ClassVar[list[bytes]] = []
    executed: ClassVar[list[list]] = []
    fulfilling: ClassVar[list[tuple[list, str]]] = []
    intent_digest = "ab" * 32

    def __init__(self, root, authority=FULL):
        self._inner = DefaultExecutor(root)
        self.authority = authority
        self.root = Path(root)

    def append_intent(self, payload: bytes) -> str:
        FakePort.intents.append(payload)
        return self.intent_digest

    def preflight(self, plan) -> None:
        pass

    def execute(self, plan) -> None:
        FakePort.executed.append(list(plan))
        self._inner.execute(plan)

    def execute_fulfilling(self, plan, fulfills: str) -> str:
        FakePort.fulfilling.append((list(plan), fulfills))
        self._inner.execute(plan)
        return "r" * 64

    def execute_fulfilling_guarded(self, plan, fulfills: str, *, guard, fallback):
        raise AssertionError("never reached")


@pytest.fixture()
def writer_with_port(tmp_path):
    Recorder.plans, FakePort.intents, FakePort.fulfilling = [], [], []
    return CorpusWriter(tmp_path, Recorder, authority=FULL, operation_port=FakePort(tmp_path), profile=BASE)


def test_import_refuses_a_coordination_member_by_name(writer_with_port):
    member = Node(id="note:old", kind="note", title="old")
    with pytest.raises(ImportRefused) as caught:
        writer_with_port.import_bundle(
            [member],
            observer="o",
            instrument="i",
            opened_at="T0",
            closed_at="T1",
        )
    assert caught.value.member == member.id


def prop(slug: str) -> Node:
    return stored.proposition_node(slug, title=slug, claim={"operator": "affects"})


def import_records(writer: CorpusWriter, records):
    return writer.import_bundle(
        records,
        observer="corpus",
        instrument="test",
        opened_at="T0",
        closed_at="T1",
    )


def _import(writer, members):
    return writer.import_bundle(members, observer="o", instrument="i", opened_at="T0", closed_at="T1")


def _narrowed_writer(tmp_path, authority):
    FakePort.intents, FakePort.executed, FakePort.fulfilling = [], [], []
    return CorpusWriter(
        tmp_path,
        Recorder,
        authority=authority,
        operation_port=FakePort(tmp_path, authority=authority),
        profile=BASE,
    )


def test_one_unpermitted_member_refuses_the_bundle_before_the_intent(tmp_path):
    writer = _narrowed_writer(tmp_path, narrowed(kinds=("proposition", "act-report"), families=("corpus-write",)))
    with pytest.raises(PermitExceeded) as caught:
        _import(writer, [prop("p1"), stored.source_node(title="s", identifiers={"doi": "10.1234/x"})])
    assert caught.value.requirement == PermitFact("kind", "source")
    assert FakePort.intents == [] and FakePort.executed == [] and FakePort.fulfilling == []


def test_a_permit_lacking_act_report_refuses_before_the_intent(tmp_path):
    writer = _narrowed_writer(tmp_path, narrowed(kinds=("proposition",), families=("corpus-write",)))
    with pytest.raises(PermitExceeded) as caught:
        _import(writer, [prop("p1")])
    assert caught.value.requirement == PermitFact("kind", "act-report")
    assert FakePort.intents == []


def test_every_member_kind_plus_act_report_imports_with_one_fulfilling_report(tmp_path):
    writer = _narrowed_writer(tmp_path, narrowed(kinds=("proposition", "act-report"), families=("corpus-write",)))
    report = _import(writer, [prop("p1")])
    assert report.actor == ACTOR
    assert len(FakePort.intents) == 1 and len(FakePort.fulfilling) == 1


def test_the_import_intent_carries_the_bound_actor(writer_with_port):
    FakePort.intents = []
    _import(writer_with_port, [prop("p2")])
    payload = v1.decode(FakePort.intents[0])
    assert isinstance(payload, dict) and payload["actor"] == ACTOR


def test_an_imported_member_naming_a_foreign_actor_is_stored_verbatim(tmp_path):
    from fixtures_cut3 import closure as minted_closure
    from nodes.core.frontmatter import node_from_markdown

    from beliefs.runrecord import decode_run_closure, publication_plan

    _, _, (operation,) = publication_plan(minted_closure())
    node = node_from_markdown(operation.content.decode("utf-8"))
    writer = _narrowed_writer(
        tmp_path,
        narrowed(kinds=("run", "act-report"), families=("corpus-write",), actor="importer"),
    )
    _import(writer, [node])
    assert decode_run_closure(writer.read_view.get(node.id)).occurrence.actor == "tester"


def retraction(slug: str, target: str) -> Node:
    record = Node(
        id=f"retraction:{slug}",
        kind="retraction",
        title=slug,
        facets={
            stored.RETRACTION_FACET: {
                "target": {
                    "arm": "node",
                    "ref": target,
                    "resolved": target,
                    "content_identity": "0" * 64,
                },
                "reason": "authored-error",
                "rationale": "test cycle",
                "grounds": ["source:test"],
                "actor": "k",
                "event_token": slug,
            }
        },
        relations=[],
    )
    record.relations = [
        # The stored constructor derives this same edge from the target.
        Relation(source=record.id, predicate=stored.RETRACTS, target=target)
    ]
    return stored.stamp_semantic_identity(record)


def test_import_admits_bundle_in_one_payload_plan(writer_with_port):
    report = import_records(writer_with_port, [prop("a"), prop("b")])

    assert FakePort.intents == [v1.encode({"kind": "import", "event_token": report.event_token, "actor": ACTOR})]
    (payload,) = Recorder.plans
    assert len(payload) == 2 and all(isinstance(op, CreateOp) for op in payload)
    ((report_plan, fulfills),) = FakePort.fulfilling
    assert len(report_plan) == 1 and isinstance(report_plan[0], CreateOp)
    assert fulfills == FakePort.intent_digest
    assert writer_with_port.read_view.holds("proposition:a")
    assert writer_with_port.read_view.holds(f"act-report:{report.identity()}")
    assert report.entries == (
        RecordImportEntry(
            subject=writer_with_port._corpus.store.root.name,
            outcome=ImportedRecords(refs=("proposition:a", "proposition:b"), findings=()),
        ),
    )


def test_import_publishes_the_exact_prevalidated_report_operation(writer_with_port, monkeypatch):
    validated = []
    validate = writer_with_port._validated_import_op

    def capture(record):
        operation = validate(record)
        if record.kind == "act-report":
            validated.append(operation)
        return operation

    monkeypatch.setattr(writer_with_port, "_validated_import_op", capture)

    import_records(writer_with_port, [prop("a")])

    assert len(validated) == 1
    assert FakePort.fulfilling[0][0][0] is validated[0]


def test_member_held_refuses_whole_bundle_no_payload_write(writer_with_port):
    writer_with_port.add(prop("a"))
    Recorder.plans = []

    with pytest.raises(BundleMemberHeld) as caught:
        import_records(writer_with_port, [prop("a"), prop("b")])

    assert Recorder.plans == []
    assert not writer_with_port.read_view.holds("proposition:b")
    assert caught.value.member == "proposition:a"
    assert caught.value.report_ref is not None
    assert writer_with_port.read_view.holds(caught.value.report_ref)


def test_local_destination_path_collision_is_a_held_member(writer_with_port):
    writer_with_port.add(prop("a:b"))
    Recorder.plans = []

    with pytest.raises(BundleMemberHeld):
        import_records(writer_with_port, [prop("a__b")])

    assert Recorder.plans == []
    assert not writer_with_port.read_view.holds("proposition:a__b")


def test_bundle_members_cannot_share_a_deprecated_identity_claim(writer_with_port):
    first = prop("first").model_copy(update={"deprecated_ids": ["proposition:shared"]})
    second = prop("second").model_copy(update={"deprecated_ids": ["proposition:shared"]})

    with pytest.raises(BundleMemberHeld) as caught:
        import_records(writer_with_port, [first, second])

    assert caught.value.report_ref is not None
    assert Recorder.plans == []
    assert not writer_with_port.read_view.holds(first.id)
    assert not writer_with_port.read_view.holds(second.id)


def test_bundle_deprecated_claim_cannot_collide_with_an_arriving_live_id(writer_with_port):
    live = prop("claimed")
    alias = prop("alias").model_copy(update={"deprecated_ids": [live.id]})

    with pytest.raises(BundleMemberHeld):
        import_records(writer_with_port, [alias, live])

    assert Recorder.plans == []
    assert not writer_with_port.read_view.holds(live.id)


def test_bundle_member_live_id_cannot_also_be_deprecated(writer_with_port):
    malformed = prop("self-alias").model_copy(update={"deprecated_ids": ["proposition:self-alias"]})

    with pytest.raises(ImportRefused) as caught:
        import_records(writer_with_port, [malformed])

    assert caught.value.report_ref is not None
    assert Recorder.plans == []
    assert not writer_with_port.read_view.holds(malformed.id)


def test_bundle_member_cannot_repeat_a_deprecated_id(writer_with_port):
    malformed = prop("duplicate-alias").model_copy(update={"deprecated_ids": ["proposition:old", "proposition:old"]})

    with pytest.raises(ImportRefused) as caught:
        import_records(writer_with_port, [malformed])

    assert caught.value.report_ref is not None
    assert Recorder.plans == []
    assert not writer_with_port.read_view.holds(malformed.id)


@pytest.mark.parametrize(
    "bad_alias",
    ["dataset:other", "untyped", "proposition:"],
    ids=["wrong-kind", "untyped", "empty-slug"],
)
def test_bundle_member_deprecated_id_must_carry_its_records_kind(writer_with_port, bad_alias):
    malformed = prop("wrong-alias").model_copy(update={"deprecated_ids": [bad_alias]})

    with pytest.raises(ImportRefused) as caught:
        import_records(writer_with_port, [malformed])

    assert caught.value.member == malformed.id
    assert isinstance(caught.value.__cause__, ValidationRefused)
    assert malformed.id in str(caught.value) and repr(bad_alias) in str(caught.value)
    assert caught.value.report_ref is not None
    assert Recorder.plans == []
    assert not writer_with_port.read_view.holds(malformed.id)


def test_bundle_relation_resolves_through_an_arriving_deprecated_id(writer_with_port):
    dataset = stored.dataset_node(
        title="current",
        resources=[{"name": "data", "digest": "sha256:" + "ab" * 32}],
    ).model_copy(update={"deprecated_ids": ["dataset:previous"]})
    run = stored.run_node("run", title="run", spec="analysis-spec:s", observes=["dataset:previous"])

    report = import_records(writer_with_port, [run, dataset])

    outcome = report.entries[0].outcome
    assert isinstance(outcome, ImportedRecords) and outcome.findings == ()
    assert writer_with_port.read_view.resolve("dataset:previous") == dataset.id


def test_raw_bundle_cycle_shapes_refuse_before_cycle_classification(writer_with_port):
    first = retraction("a", "retraction:b")
    second = retraction("b", "retraction:a")

    with pytest.raises(ImportRefused) as caught:
        import_records(writer_with_port, [first, second])

    assert caught.value.member == "retraction:a"
    assert caught.value.cycle_edges == ()
    assert Recorder.plans == []


def test_raw_local_cycle_shape_refuses_before_cycle_classification(writer_with_port):
    DefaultExecutor(writer_with_port._corpus.store.root).execute(
        [writer_with_port._create_op(retraction("a", "retraction:b"))]
    )
    writer_with_port._reconstruct()
    Recorder.plans = []

    with pytest.raises(ImportRefused) as caught:
        import_records(writer_with_port, [retraction("b", "retraction:a")])

    assert caught.value.member == "retraction:b"
    assert caught.value.cycle_edges == ()
    assert Recorder.plans == []


def test_unresolved_foreign_input_admits_with_finding(writer_with_port):
    foreign = stored.verification_node(
        "foreign",
        title="foreign",
        assessment="assessment-identity",
        assessment_ref="assessment:elsewhere",
        scope="clean-environment",
        verdict="passed",
    )

    report = import_records(writer_with_port, [foreign])

    outcome = report.entries[0].outcome
    assert isinstance(outcome, ImportedRecords)
    assert outcome.refs == (foreign.id,)
    assert outcome.findings == (
        # This one names no runs at all, so the boundary recomputes nothing and
        # says so. "Cannot be checked here" is a reason, never a verdict: the
        # record admits, and no validation state is written onto it.
        f"derivation-unchecked: {foreign.id}: no derivation member",
        f"unresolved: {foreign.id} -> assessment:elsewhere",
    )
    assert writer_with_port.read_view.holds(foreign.id)
    assert "validated" not in writer_with_port.read_view.get(foreign.id).facets[stored.VERIFICATION_FACET]


def test_uncanonically_encodable_success_finding_refuses_before_payload(writer_with_port):
    record = Node(
        id="discussion:surrogate-finding",
        kind="discussion",
        title="surrogate finding",
        relations=[
            Relation(
                source="discussion:surrogate-finding",
                predicate="refers-to",
                target="\ud800",
            )
        ],
    )

    with pytest.raises(ImportRefused) as caught:
        import_records(writer_with_port, [record])

    assert caught.value.report_ref is not None
    assert "\ud800" not in str(caught.value)
    assert len(FakePort.intents) == 1
    assert len(FakePort.fulfilling) == 1
    assert Recorder.plans == []
    assert not writer_with_port.read_view.holds(record.id)


def test_ordinary_eligibility_is_evaluated_over_bundle_union(tmp_path, monkeypatch):
    # `check_assessment`'s recomputation reads the stored typed estimand under
    # the writer's own profile before it ever reaches the run's closure — the
    # assessment's typed `estimand` is against `testing/affects`, which BASE
    # does not declare, so this needs `_testing_profile_writer` (the same
    # precedent `_refuse_r20_contradiction`'s tests use for a spec).
    writer_with_port = _testing_profile_writer(tmp_path, monkeypatch)
    dataset = stored.dataset_node(
        title="observed",
        resources=[{"name": "data", "digest": "sha256:" + "ab" * 32}],
        empirical_observation={"locator": "instrument:fixture", "attested_by": ACTOR},
    )
    from domain_facet_fixtures import CLAIM_FACET
    from fixtures_cut3 import MEASUREMENT_RECORDS, frozen_fixture_spec

    from beliefs.spec import SpecInput

    proposition = stored.proposition_node("claim", title="claim", claim=CLAIM_FACET)
    frozen = frozen_fixture_spec(proposition.id, (SpecInput("observes", dataset.id, "observation"),))
    run = stored.run_node("run", title="run", spec=frozen.identity, observes=[dataset.id])
    assessment = stored.assessment_node(
        "assessment",
        title="assessment",
        spec=frozen.identity,
        run=run.id,
        proposition=proposition.id,
        outcome="supported",
        interpretation_rule=frozen.interpretation_rule,
        target=frozen.assessed_target,
    )
    prerequisites = [MEASUREMENT_RECORDS.read(d.id) for d in frozen.assessed_target.dependencies]
    report = import_records(
        writer_with_port, [assessment, run, proposition, dataset, stored.analysis_spec_node(frozen), *prerequisites]
    )

    outcome = report.entries[0].outcome
    assert isinstance(outcome, ImportedRecords)
    # Exactly one finding, and it is not an unresolved-input one: the hand-built
    # run carries no closure projection, so the assessment's derivation is
    # The third case — unchecked here, never a verdict.
    assert len(outcome.findings) == 1
    assert outcome.findings[0].startswith(f"derivation-unchecked: {assessment.id}: ")
    assert all(writer_with_port.read_view.holds(record.id) for record in (assessment, run, proposition, dataset))


def test_retraction_target_can_resolve_from_the_same_bundle(writer_with_port):
    verification = stored.verification_node(
        "target",
        title="target",
        assessment="assessment-identity",
        assessment_ref="assessment:elsewhere",
        scope="clean-environment",
        verdict="passed",
    )
    content_identity = stored.stored_semantic_hash(verification)
    assert content_identity is not None
    retracted = stored.retraction_node(
        title="withdraw target",
        target=stored.NodeTarget(
            ref=verification.id,
            resolved=verification.id,
            content_identity=content_identity,
        ),
        reason="authored-error",
        rationale="the verification is wrong",
        grounds=["source:grounds"],
        actor="k",
        event_token="retract-target",
    )

    import_records(writer_with_port, [verification, retracted])

    assert writer_with_port.read_view.holds(retracted.id)


def test_import_validates_bundled_retraction_once_in_refusal_order(writer_with_port, monkeypatch):
    from beliefs.corpus import CorpusWriter

    verification = stored.verification_node(
        "target-once",
        title="target",
        assessment="assessment-identity",
        assessment_ref="assessment:elsewhere",
        scope="clean-environment",
        verdict="passed",
    )
    content_identity = stored.stored_semantic_hash(verification)
    assert content_identity is not None
    retracted = stored.retraction_node(
        title="withdraw target once",
        target=stored.NodeTarget(
            ref=verification.id,
            resolved=verification.id,
            content_identity=content_identity,
        ),
        reason="authored-error",
        rationale="the verification is wrong",
        grounds=["source:grounds"],
        actor="k",
        event_token="retract-once",
    )
    order: list[str] = []
    orig_validate = CorpusWriter._validated_retraction
    orig_resolve_target = CorpusWriter._resolve_retraction_target
    orig_cycle_edges = CorpusWriter._import_cycle_edges

    def spy_validate(record):
        order.append(f"validate:{record.id}")
        return orig_validate(record)

    def spy_resolve_target(record, view):
        order.append(f"resolve-target:{record.id}")
        return orig_resolve_target(record, view)

    def spy_cycle_edges(self, records):
        order.append("cycle-check")
        return orig_cycle_edges(self, records)

    monkeypatch.setattr(CorpusWriter, "_validated_retraction", staticmethod(spy_validate))
    monkeypatch.setattr(CorpusWriter, "_resolve_retraction_target", staticmethod(spy_resolve_target))
    monkeypatch.setattr(CorpusWriter, "_import_cycle_edges", spy_cycle_edges)

    import_records(writer_with_port, [verification, retracted])

    assert order == [
        f"validate:{retracted.id}",
        f"resolve-target:{retracted.id}",
        "cycle-check",
        f"validate:{retracted.id}",
    ]


def test_import_snapshot_retraction_validates_once_then_resolves_snapshot(tmp_path, monkeypatch):
    from nodes.core.write_plan import DefaultExecutor
    from profiles import pins_for

    from beliefs.corpus import CorpusWriter
    from beliefs.errors import RetractionTargetUnresolvable

    writer = CorpusWriter(tmp_path, DefaultExecutor, authority=FULL, operation_port=FakePort(tmp_path), profile=BASE)
    writer.adopt_manifest(profile=pins_for(BASE))

    snap = stored.retraction_node(
        title="withdraw snapshot",
        target=stored.SnapshotTarget("producer", "a" * 64),
        reason="authored-error",
        rationale="snapshot target missing",
        grounds=("source:grounds",),
        actor="k",
        event_token="retract-snapshot-once",
    )
    order: list[str] = []
    orig_validate = CorpusWriter._validated_retraction
    orig_resolve_target = CorpusWriter._resolve_retraction_target
    orig_resolve_snapshot = CorpusWriter._resolve_snapshot_target

    def spy_validate(record):
        order.append("validate")
        return orig_validate(record)

    def spy_resolve_target(record, view):
        order.append("resolve-target")
        return orig_resolve_target(record, view)

    def spy_resolve_snapshot(self, record, corpus_id):
        order.append("resolve-snapshot")
        return orig_resolve_snapshot(self, record, corpus_id)

    monkeypatch.setattr(CorpusWriter, "_validated_retraction", staticmethod(spy_validate))
    monkeypatch.setattr(CorpusWriter, "_resolve_retraction_target", staticmethod(spy_resolve_target))
    monkeypatch.setattr(CorpusWriter, "_resolve_snapshot_target", spy_resolve_snapshot)

    with pytest.raises(ImportRefused) as caught:
        import_records(writer, [snap])

    assert caught.value.member == snap.id
    assert isinstance(caught.value.__cause__, RetractionTargetUnresolvable)
    assert order == ["validate", "resolve-target", "resolve-snapshot"]


def test_stale_stamp_member_refuses(writer_with_port):
    stale = prop("stale")
    stale.facets[stored.PROPOSITION_FACET]["operator"] = "forged"

    with pytest.raises(ImportRefused) as caught:
        import_records(writer_with_port, [stale])

    assert caught.value.member == stale.id
    assert Recorder.plans == []


@pytest.mark.parametrize("grounds", [[], [""]])
def test_malformed_retraction_grounds_close_intent_without_payload(writer_with_port, grounds):
    target = stored.verification_node(
        "grounds-target",
        title="grounds target",
        assessment="assessment-identity",
        assessment_ref="assessment:elsewhere",
        scope="clean-environment",
        verdict="passed",
    )
    content_identity = stored.stored_semantic_hash(target)
    assert content_identity is not None
    valid = stored.retraction_node(
        title="withdraw target",
        target=stored.NodeTarget(target.id, target.id, content_identity),
        reason="authored-error",
        rationale="invalid grounds fixture",
        grounds=("source:ground",),
        actor="k",
        event_token="invalid-grounds",
    )
    facet = deepcopy(valid.facets)
    facet[stored.RETRACTION_FACET]["grounds"] = grounds
    malformed = stored.stamp_semantic_identity(
        valid.model_copy(update={"facets": facet, "relations": valid.relations[:1]})
    )

    with pytest.raises(ImportRefused) as caught:
        import_records(writer_with_port, [target, malformed])

    assert caught.value.report_ref is not None
    assert len(FakePort.intents) == 1
    assert len(FakePort.fulfilling) == 1
    assert Recorder.plans == []
    assert not writer_with_port.read_view.holds(target.id)


def test_post_intent_domain_validation_failure_closes_with_import_refused(writer_with_port):
    malformed = Node(
        id="discussion:semantic-domain",
        kind="discussion",
        title="semantic domain",
        facets={stored.SEMANTIC_IDENTITY_FACET: {"digest": "x"}},
    )

    with pytest.raises(ImportRefused) as caught:
        import_records(writer_with_port, [malformed])

    assert caught.value.report_ref is not None
    assert len(FakePort.intents) == 1
    assert len(FakePort.fulfilling) == 1
    assert Recorder.plans == []


def test_unencodable_post_intent_refusal_closes_with_one_canonical_report(writer_with_port):
    malformed = prop("bad-id")
    malformed.id = "proposition:\ud800"

    with pytest.raises(ImportRefused) as caught:
        import_records(writer_with_port, [malformed])

    assert caught.value.report_ref is not None
    assert len(FakePort.intents) == 1
    assert len(FakePort.fulfilling) == 1
    assert Recorder.plans == []
    report_node = writer_with_port.read_view.get(caught.value.report_ref)
    (finding,) = report_node.facets["act-report"]["entries"][0]["outcome"]["findings"]
    assert "proposition:\\ud800" in finding
    finding.encode("utf-8")


def test_malformed_intent_digest_refuses_before_payload_or_report(tmp_path):
    class MalformedDigestPort(FakePort):
        intent_digest = "bad"

    Recorder.plans, FakePort.intents, FakePort.fulfilling = [], [], []
    writer = CorpusWriter(
        tmp_path, Recorder, authority=FULL, operation_port=MalformedDigestPort(tmp_path), profile=BASE
    )

    with pytest.raises(ExecutionError, match="intent digest"):
        import_records(writer, [prop("not-written")])

    assert len(FakePort.intents) == 1
    assert FakePort.fulfilling == []
    assert Recorder.plans == []
    assert not writer.read_view.holds("proposition:not-written")


def test_unrenderable_member_closes_the_intent_without_a_payload(writer_with_port):
    unrenderable = stored.proposition_node(
        "decimal",
        title="decimal",
        claim={"estimate": Decimal("1.25")},
    )

    with pytest.raises(ImportRefused) as caught:
        import_records(writer_with_port, [unrenderable])

    assert caught.value.report_ref is not None
    assert len(FakePort.intents) == 1
    assert len(FakePort.fulfilling) == 1
    assert Recorder.plans == []
    assert not writer_with_port.read_view.holds(unrenderable.id)


def test_member_that_cannot_round_trip_refuses_before_payload(writer_with_port):
    lossy = Node(
        id="discussion:roundtrip",
        kind="discussion",
        title="roundtrip",
        facets={"display": {"display_statement": "valid prose"}},
        relations=[
            Relation(source="discussion:roundtrip", predicate="refers-to", target="discussion:old"),
            Relation(source="discussion:roundtrip", predicate="relatesTo", target="discussion:other"),
        ],
    )

    BASE.validate_document(lossy)

    with pytest.raises(ImportRefused, match="record rendering is lossy") as caught:
        import_records(writer_with_port, [lossy])

    assert isinstance(caught.value.__cause__, ValidationRefused)
    assert caught.value.report_ref is not None
    assert len(FakePort.intents) == 1
    assert len(FakePort.fulfilling) == 1
    assert Recorder.plans == []
    assert not writer_with_port.read_view.holds(lossy.id)


def test_foreign_act_report_enters_inert(writer_with_port):
    foreign_report = _mint_report(
        operation="import",
        event_token="foreign",
        actor="elsewhere",
        observer="other-corpus",
        instrument="other-tool",
        opened_at="T-2",
        closed_at="T-1",
        entries=(RecordImportEntry(subject="other", outcome=ImportedRecords(refs=("discussion:x",), findings=())),),
    )
    foreign = stored.act_report_node(foreign_report)

    import_records(writer_with_port, [foreign])

    held = writer_with_port.read_view.get(foreign.id)
    assert held == foreign
    assert held.facets["act-report"]["actor"] == "elsewhere"


def test_malformed_foreign_act_report_refuses_even_when_restamped(writer_with_port):
    foreign_report = _mint_report(
        operation="import",
        event_token="foreign",
        actor="elsewhere",
        observer="other-corpus",
        instrument="other-tool",
        opened_at="T-2",
        closed_at="T-1",
        entries=(),
    )
    original = stored.act_report_node(foreign_report)
    facets = deepcopy(original.facets)
    facets["act-report"]["entries"] = [{"kind": "made-up"}]
    malformed = stored.stamp_semantic_identity(original.model_copy(update={"facets": facets}))

    with pytest.raises(ImportRefused):
        import_records(writer_with_port, [malformed])

    assert Recorder.plans == []


def _testing_profile_writer(tmp_path, monkeypatch) -> CorpusWriter:
    """`writer_with_port`, but on `TESTING_PROFILE`: `spec_draft()`'s typed
    estimand is against `testing/affects`, which BASE does not declare, and
    `_refuse_r20_contradiction` restores a stored spec under the writer's own
    profile. `FakePort.profile` is a class attribute the port bares to the
    writer's compatibility check, so it moves with monkeypatch's own teardown
    rather than leaking to the rest of the module."""
    from fixtures_cut3 import TESTING_PROFILE

    Recorder.plans, FakePort.intents, FakePort.fulfilling = [], [], []
    monkeypatch.setattr(FakePort, "profile", TESTING_PROFILE)
    return CorpusWriter(tmp_path, Recorder, authority=FULL, operation_port=FakePort(tmp_path), profile=TESTING_PROFILE)


def test_contradictory_nondeterminism_contract_refused(tmp_path, monkeypatch):
    # The unfreezable pair, built from the raw mapping exactly as
    # `test_spec.py`'s `_identified` case does: `freeze` itself refuses this
    # combination, so the only way to a self-consistent stored record of it is
    # the mapping (the r20 refusal is `restore`'s `UnfreezableSpec`, surfaced
    # by `_refuse_r20_contradiction` as document validation).
    writer = _testing_profile_writer(tmp_path, monkeypatch)
    mapping = {
        **frozen_projection(freeze(spec_draft(), held_rules=spec_rules(), **freeze_context())),
        "nondeterminism": StochasticUnseeded(rationale="the process has no stable seed surface").projection(),
    }
    identity = v1.digest(SPEC_DOMAIN, mapping)
    text = v1.encode(mapping)
    spec = stored.stamp_semantic_identity(
        Node(
            id=f"analysis-spec:{identity}",
            kind="analysis-spec",
            title="s",
            facets={stored.ANALYSIS_SPEC_FACET: {"identity": identity, "projection": text.decode("utf-8")}},
            relations=[],
        )
    )

    with pytest.raises(ImportRefused, match="bitwise"):
        import_records(writer, [spec])

    assert Recorder.plans == []


def test_malformed_nondeterminism_contract_refuses_without_leaking_a_type_error(tmp_path, monkeypatch):
    # Self-consistent (its identity is its own digest) but its nondeterminism
    # member names no string variant — `restore`'s type check refuses it
    # cleanly rather than leaking a `TypeError` out of a `.get` on a list.
    writer_with_port = _testing_profile_writer(tmp_path, monkeypatch)
    mapping = frozen_projection(freeze(spec_draft(), held_rules=spec_rules(), **freeze_context()))
    mapping["nondeterminism"] = {"variant": []}
    identity = v1.digest(SPEC_DOMAIN, mapping)
    text = v1.encode(mapping)
    spec = stored.stamp_semantic_identity(
        Node(
            id=f"analysis-spec:{identity}",
            kind="analysis-spec",
            title="malformed",
            facets={stored.ANALYSIS_SPEC_FACET: {"identity": identity, "projection": text.decode("utf-8")}},
            relations=[],
        )
    )

    with pytest.raises(ImportRefused, match="names its variant"):
        import_records(writer_with_port, [spec])

    assert Recorder.plans == []


@pytest.mark.parametrize("records", [[], ()])
def test_refusal_before_intent_when_request_malformed(writer_with_port, records):
    with pytest.raises(ImportRefused):
        import_records(writer_with_port, records)
    assert FakePort.intents == []
    assert FakePort.fulfilling == []


@pytest.mark.parametrize("field", ["observer", "instrument", "opened_at", "closed_at"])
def test_attribution_and_times_refuse_before_intent(writer_with_port, field):
    values = {
        "observer": "corpus",
        "instrument": "test",
        "opened_at": "T0",
        "closed_at": "T1",
    }
    values[field] = ""

    with pytest.raises(ImportRefused):
        writer_with_port.import_bundle([prop("a")], **values)

    assert FakePort.intents == []


@pytest.mark.parametrize("field", ["observer", "instrument", "opened_at", "closed_at"])
def test_uncanonically_encodable_report_fields_refuse_before_intent(writer_with_port, field):
    values = {
        "observer": "corpus",
        "instrument": "test",
        "opened_at": "T0",
        "closed_at": "T1",
    }
    values[field] = "\ud800"

    with pytest.raises(ImportRefused):
        writer_with_port.import_bundle([prop("a")], **values)

    assert FakePort.intents == []
    assert FakePort.fulfilling == []
    assert Recorder.plans == []


def test_uncanonically_encodable_report_subject_refuses_before_intent(tmp_path):
    Recorder.plans, FakePort.intents, FakePort.fulfilling = [], [], []
    root = tmp_path / "\udcff"
    writer = CorpusWriter(root, Recorder, authority=FULL, operation_port=FakePort(root), profile=BASE)

    with pytest.raises(ImportRefused):
        import_records(writer, [prop("a")])

    assert FakePort.intents == []
    assert FakePort.fulfilling == []
    assert Recorder.plans == []


def test_no_operation_port_refuses_before_any_act(tmp_path):
    Recorder.plans = []
    writer = CorpusWriter(tmp_path, Recorder, authority=FULL, profile=BASE)
    with pytest.raises(ImportRefused, match="no operation port"):
        import_records(writer, [prop("a")])
    assert Recorder.plans == []


def test_refusal_report_failure_leaves_intent_open_and_engine_error_unchanged(tmp_path):
    class ReportFailure(RuntimeError):
        pass

    class FailingPort(FakePort):
        def execute_fulfilling(self, plan, fulfills: str) -> str:
            raise ReportFailure

    Recorder.plans, FakePort.intents, FakePort.fulfilling = [], [], []
    writer = CorpusWriter(tmp_path, Recorder, authority=FULL, operation_port=FailingPort(tmp_path), profile=BASE)
    writer.add(prop("held"))
    Recorder.plans = []

    with pytest.raises(ReportFailure):
        import_records(writer, [prop("held"), prop("not-written")])

    assert len(FakePort.intents) == 1
    assert Recorder.plans == []
    assert not writer.read_view.holds("proposition:not-written")


def test_success_report_failure_leaves_payload_visible_and_intent_open(tmp_path):
    class ReportFailure(RuntimeError):
        pass

    class FailingPort(FakePort):
        def execute_fulfilling(self, plan, fulfills: str) -> str:
            raise ReportFailure

    Recorder.plans, FakePort.intents, FakePort.fulfilling = [], [], []
    writer = CorpusWriter(tmp_path, Recorder, authority=FULL, operation_port=FailingPort(tmp_path), profile=BASE)

    with pytest.raises(ReportFailure) as caught:
        import_records(writer, [prop("admitted")])

    assert type(caught.value) is ReportFailure
    assert len(FakePort.intents) == 1
    assert FakePort.fulfilling == []
    assert writer.read_view.holds("proposition:admitted")
