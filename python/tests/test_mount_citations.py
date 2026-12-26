"""Mount citations: the mount view, the writer's
refusal chain over read mounts, and the session's wiring. Roots W, M and M3 pin
`TYPED` (the testing contract and the fixture `biology`, so `typed_estimand()`'s
`testing/affects` decodes); M2 pins `TYPED_OTHER`, another `biology` identity
(the identity mismatch); M4 pins `TESTING_ONLY`, a namespace set without `biology`."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest
from authority import ACTOR, FULL
from dataset_fixtures import dataset_ref, pinned
from domain_facet_fixtures import CLAIM_FACET, profile_with
from domain_facet_fixtures import testing_contract as _testing_contract
from fixtures.corpus_write import OperationRecorder
from fixtures_cut3 import MEASUREMENT_RECORDS, freeze_context, frozen_fixture_spec, only_assessed_key
from fixtures_cut3 import report as acquisition_report
from nodes.core.errors import RefError
from nodes.core.write_plan import DefaultExecutor
from profiles import pins_for
from test_procedure import OBS, procedure
from verification_fixtures import publish_corpus

from beliefs import stored
from beliefs.classification_rule import ClassificationRule
from beliefs.corpus import CorpusWriter, MountCitations, ReadView, _operation_lock_for, _root_state_for
from beliefs.errors import (
    AcquisitionBoundaryRefused,
    AddressMapConflict,
    BuildContended,
    BuildHold,
    CitationContractMismatch,
    EligibilityUnmet,
    FacetPayloadRefused,
    ImportRefused,
    MeasurementRecordRefused,
    SemanticHashStale,
    SignatureRefused,
)
from beliefs.profile import compile_profile, shipped_base_contract
from beliefs.restriction import RuleRestriction
from beliefs.spec import SpecInput
from beliefs.verify import decode_verification, publication_node

TYPED = profile_with()
TYPED_OTHER = profile_with("other")
TESTING_ONLY = compile_profile(shipped_base_contract(), [_testing_contract(None)])


def adopted(root: Path, profile=TYPED) -> CorpusWriter:
    writer = CorpusWriter(root, DefaultExecutor, authority=FULL, profile=profile)
    if not (root / "corpus.yaml").exists():
        writer.adopt_manifest(profile=pins_for(profile))
    return writer


def observed(seed: str, *, actor: str = ACTOR, retrieval: str | None = None):
    payload = {"locator": "instrument:fixture", "attested_by": actor}
    if retrieval is not None:
        payload["retrieval"] = retrieval
    return stored.dataset_node(title=seed, resources=pinned(seed), empirical_observation=payload)


def frozen_over(*datasets):
    return frozen_fixture_spec(
        "proposition:p",
        tuple(SpecInput("observes", d if isinstance(d, str) else d.id, "observation") for d in datasets),
        profile=TYPED,
    )


def run_over(slug: str, *datasets, produces=()):
    return stored.run_node(
        slug,
        title=slug,
        spec=frozen_over(*datasets).identity,
        observes=[d if isinstance(d, str) else d.id for d in datasets],
        produces=list(produces),
    )


def proposition(slug: str):
    return stored.proposition_node(slug, title=slug, claim=CLAIM_FACET)


def assessment(slug: str, run, prop, *, writer=None):
    frozen = frozen_over(*stored.inputs_of(run, stored.OBSERVES))
    if writer is not None:
        for dependency in frozen.assessed_target.dependencies:
            if not writer.read_view.holds(dependency.id):
                writer.add(MEASUREMENT_RECORDS.read(dependency.id))
        node = stored.analysis_spec_node(frozen)
        if not writer.read_view.holds(node.id):
            writer.add(node)
    return stored.assessment_node(
        slug,
        title=slug,
        spec=frozen.identity,
        run=run.id,
        proposition=prop.id if not isinstance(prop, str) else prop,
        outcome="supported",
        interpretation_rule=frozen.interpretation_rule,
        target=frozen.assessed_target,
    )


@pytest.fixture()
def roots(tmp_path):
    made = {name: tmp_path / name for name in ("w", "m", "m2", "m3", "m4")}
    for name, root in made.items():
        adopted(root, {"m2": TYPED_OTHER, "m4": TESTING_ONLY}.get(name, TYPED))
    return {name: root.resolve() for name, root in made.items()}


def citations(roots, *names):
    own = ReadView.opened_at(roots["w"])
    return MountCitations(own, TYPED, [roots[name] for name in names])


def test_holder_is_the_one_corpus_holding_a_ref(roots):
    d = adopted(roots["m"]).add(observed("d"))
    view = citations(roots, "m", "m3")
    try:
        holder = view.holder(d.id)
        assert holder is not None and holder.corpus_id == ReadView.opened_at(roots["m"]).corpus_id
        assert view.holds(d.id) and view.get(d.id).id == d.id
        assert view.holder("proposition:nowhere") is None
        with pytest.raises(RefError):
            view.get("proposition:nowhere")
    finally:
        view.close()


def test_a_ref_held_twice_refuses_duplicate_location_naming_both(roots):
    d = adopted(roots["m"]).add(observed("d"))
    adopted(roots["m3"]).add(observed("d"))
    view = citations(roots, "m", "m3")
    try:
        with pytest.raises(AddressMapConflict) as refused:
            view.holder(d.id)
    finally:
        view.close()
    ids = sorted(ReadView.opened_at(roots[name]).corpus_id for name in ("m", "m3"))
    assert refused.value.finding.code == "duplicate-location"
    assert refused.value.finding.detail == ", ".join(ids)


def test_a_citation_held_by_the_write_root_and_a_mount_refuses_naming_both(roots):
    """W and M both hold the observed dataset's
    address with differing content (a raw write into M), so the citing assessment refuses
    `duplicate-location` naming W and M, and W is unchanged."""
    from fixtures_cut4 import raw_write

    w = mounted_writer(roots, "m")
    d = w.add(observed("d"))
    run, p = w.add(run_over("r", d)), w.add(proposition("p"))
    raw_write(roots["m"], d.model_copy(update={"title": "d, revised"}))
    before = {path: path.read_bytes() for path in roots["w"].rglob("*") if path.is_file()}
    with pytest.raises(AddressMapConflict) as refused:
        w.add(assessment("a", run, p))
    ids = sorted(ReadView.opened_at(roots[name]).corpus_id for name in ("w", "m"))
    assert refused.value.finding.code == "duplicate-location" and refused.value.finding.ref == d.id
    assert refused.value.finding.detail == ", ".join(ids)
    assert {path: path.read_bytes() for path in roots["w"].rglob("*") if path.is_file()} == before


def test_a_citation_of_equal_content_resolves_once_with_every_contract_checked(roots):
    """Two session corpora holding equal content resolve once — through the
    write root when it holds the record, else the least corpus id's mount — with every
    mount holder's contract checked; differing content refuses naming every holder."""
    from fixtures_cut4 import raw_write

    from beliefs.world.registry import content_identity

    d = adopted(roots["m"]).add(observed("d"))
    raw_write(roots["m3"], d)
    assert content_identity(ReadView.opened_at(roots["m3"]).get(d.id)) == content_identity(d)
    least = min(ReadView.opened_at(roots[name]).corpus_id for name in ("m", "m3"))
    view = citations(roots, "m3", "m")
    try:
        holder = view.holder(d.id)
        assert holder is not None and holder.corpus_id == least
        assert view.get(d.id).uid == d.uid and view.resolve(d.id) == d.id
    finally:
        view.close()
    raw_write(roots["w"], d)
    view = citations(roots, "m", "m3")
    try:
        assert view.holder(d.id) is view._own
    finally:
        view.close()
    raw_write(roots["m2"], d)  # an equal copy under another biology identity: every mount's contract is checked
    view = citations(roots, "m", "m2")
    try:
        with pytest.raises(CitationContractMismatch):
            view.holder(d.id)
    finally:
        view.close()
    w = mounted_writer(roots, "m", "m3")
    run, p = w.add(run_over("r", d)), w.add(proposition("p"))
    held = w.add(assessment("a", run, p, writer=w))  # the citation of d resolves through W's own copy
    assert ReadView.opened_at(roots["w"]).holds(held.id)
    raw_write(roots["m3"], d.model_copy(update={"title": "d, revised"}))
    view = citations(roots, "m", "m3")
    try:
        with pytest.raises(AddressMapConflict) as refused:
            view.holder(d.id)
    finally:
        view.close()
    ids = sorted(ReadView.opened_at(roots[name]).corpus_id for name in ("w", "m", "m3"))
    assert refused.value.finding.code == "duplicate-location" and refused.value.finding.detail == ", ".join(ids)


def test_a_held_read_mount_lock_refuses_build_contended(roots):
    """Another holder owns M's operation lock."""
    d = adopted(roots["m"]).add(observed("d"))
    view = citations(roots, "m")
    try:
        with _root_state_for(roots["m"], DefaultExecutor).lock, pytest.raises(BuildContended) as refused:
            view.holder(d.id)
    finally:
        view.close()
    assert f"read mount {roots['m']}" in str(refused.value) and "citing session write" in str(refused.value)


def test_read_mounts_open_lazily_and_close_releases_their_holds(roots):
    view = citations(roots, "m")
    with _operation_lock_for(roots["m"]):  # nothing opened yet, so nothing contends
        pass
    view.holder("proposition:anything")
    with pytest.raises(BuildContended), _operation_lock_for(roots["m"]).capture():  # held until close
        pass
    view.close()
    with _operation_lock_for(roots["m"]).capture():
        pass


def test_a_citation_into_a_differing_namespace_identity_refuses(roots):
    """M2 pins another `biology` identity than W's."""
    p = adopted(roots["m2"], TYPED_OTHER).add(proposition("p2"))
    view = citations(roots, "m2")
    try:
        with pytest.raises(CitationContractMismatch) as refused:
            view.holder(p.id)
    finally:
        view.close()
    assert refused.value.namespace == "biology" and refused.value.root == roots["m2"]


def test_a_namespace_only_the_writer_pins_does_not_refuse(roots):
    p = adopted(roots["m4"], TESTING_ONLY).add(proposition("p4"))
    view = citations(roots, "m4")
    try:
        assert view.holder(p.id) is not None
    finally:
        view.close()


def test_producers_are_the_union_over_the_session_dangling_edges_included(roots):
    target = dataset_ref("future")
    adopted(roots["w"]).add(run_over("rw", produces=[target]))
    adopted(roots["m"]).add(run_over("rm", produces=[target]))
    view = citations(roots, "m")
    try:
        assert view.producers(target) == ("run:rm", "run:rw")
    finally:
        view.close()


def test_the_session_overlay_resolves_into_mounts_and_unions_producers(roots):
    d = adopted(roots["m"]).add(observed("d"))
    adopted(roots["m3"]).add(run_over("r3", produces=[d.id]))
    view = citations(roots, "m", "m3")
    try:
        overlay = view.overlay(ReadView.opened_at(roots["w"]))
        assert overlay.resolve(d.id) == d.id and overlay.get(d.id).id == d.id
        assert overlay.producers(d.id) == ("run:r3",)
    finally:
        view.close()


IMPORT: dict[str, Any] = {
    "observer": "o",
    "instrument": "i",
    "opened_at": "2026-10-01T00:00:00Z",
    "closed_at": "2026-10-01T00:00:01Z",
}


def mounted_writer(roots, *names, profile=TYPED, port=False):
    root = roots["w"]
    operation_port = OperationRecorder(root, authority=FULL, profile=profile) if port else None
    return CorpusWriter(
        root,
        DefaultExecutor,
        authority=FULL,
        profile=profile,
        operation_port=operation_port,
        read_mounts=[roots[name] for name in names],
    )


def test_an_assessment_over_a_mount_dataset_and_proposition_is_written(roots):
    m = adopted(roots["m"])
    d, p = m.add(observed("d")), m.add(proposition("p"))
    w = mounted_writer(roots, "m")
    run = w.add(run_over("r", d))
    held = w.add(assessment("a", run, p, writer=w))
    assert ReadView.opened_at(roots["w"]).holds(held.id)
    assert not ReadView.opened_at(roots["m"]).holds(held.id)


def test_a_verification_of_a_mount_assessment_is_written(roots):
    """A published, report-carrying verification reads its `verifies`
    target through the citation view (a report-less one never reads the view)."""
    published = publish_corpus(adopted(roots["m"]))
    w = mounted_writer(roots, "m")
    node = publication_node(published.derived, assessment_ref=published.assessment.id)
    decoded = decode_verification(node)
    assert decoded is not None and decoded.assessment is not None  # it carries a `verifies` edge the view resolves
    held = w.add(node)
    assert ReadView.opened_at(roots["w"]).holds(held.id)
    assert not ReadView.opened_at(roots["m"]).holds(held.id)


def test_a_citation_across_differing_identities_refuses(roots):
    m2 = adopted(roots["m2"], TYPED_OTHER)
    p2 = m2.add(proposition("p2"))
    d = adopted(roots["m"]).add(observed("d"))
    w = mounted_writer(roots, "m", "m2")
    run = w.add(run_over("r", d))
    with pytest.raises(CitationContractMismatch):
        w.add(assessment("a", run, p2))


def test_an_assessment_over_a_dataset_a_third_mount_produces_refuses(roots):
    """Producers are the session's."""
    d = adopted(roots["m"]).add(observed("d"))
    p = adopted(roots["m"]).add(proposition("p"))
    adopted(roots["m3"]).add(run_over("r3", produces=[d.id]))
    w = mounted_writer(roots, "m", "m3")
    run = w.add(run_over("r", d))
    with pytest.raises(EligibilityUnmet, match="run:r3"):
        w.add(assessment("a", run, p))


def test_a_candidate_named_by_a_mount_runs_dangling_edge_refuses(roots):
    adopted(roots["m"]).add(run_over("rm", produces=[dataset_ref("future")]))
    w = mounted_writer(roots, "m")
    with pytest.raises(AcquisitionBoundaryRefused, match="run:rm"):
        w.add(observed("future"))


def test_revise_adding_the_facet_to_a_dataset_a_mount_run_produces_refuses(roots):
    w = mounted_writer(roots, "m")
    plain = w.add(stored.dataset_node(title="plain", resources=pinned("plain")))
    adopted(roots["m"]).add(run_over("rm", produces=[plain.id]))
    candidate = plain.model_copy(deep=True)
    candidate.facets["empirical-observation"] = {"locator": "instrument:fixture", "attested_by": ACTOR}
    with pytest.raises(AcquisitionBoundaryRefused, match="run:rm"):
        w.revise(candidate)


def test_an_acquired_dataset_a_mount_run_produces_refuses(roots):
    """At the seam `holdings/acquire.py` calls."""
    report = stored.act_report_node(acquisition_report(operation="acquisition"))
    dataset = observed("got", retrieval=report.id)
    adopted(roots["m"]).add(run_over("rm", produces=[dataset.id]))
    w = mounted_writer(roots, "m")
    with w._citing(), pytest.raises(AcquisitionBoundaryRefused, match="run:rm"):
        w._refuse_acquired_dataset(dataset, report)


def test_an_imported_run_producing_a_mount_observation_refuses(roots):
    """The reverse direction."""
    d = adopted(roots["m"]).add(observed("d"))
    w = mounted_writer(roots, "m", port=True)
    with pytest.raises(ImportRefused) as refused:
        w.import_bundle([run_over("ri", produces=[d.id])], **IMPORT)
    assert refused.value.member == "run:ri"
    assert isinstance(refused.value.__cause__, AcquisitionBoundaryRefused)
    with pytest.raises(AcquisitionBoundaryRefused):
        w.add(run_over("rw", produces=[d.id]))


def test_a_dataset_whose_retrieval_report_is_in_a_mount_refuses(roots):
    """Retrieval reports stay with their dataset."""
    m = adopted(roots["m"], TYPED)
    report = stored.act_report_node(acquisition_report(operation="acquisition"))
    m_port = CorpusWriter(
        roots["m"],
        DefaultExecutor,
        authority=FULL,
        profile=TYPED,
        operation_port=OperationRecorder(roots["m"], authority=FULL, profile=TYPED),
    )
    m_port.import_bundle([report], **IMPORT)
    w = mounted_writer(roots, "m")
    with pytest.raises(FacetPayloadRefused, match="facet-retrieval-unresolved"):
        w.add(observed("split", retrieval=report.id))
    assert m.read_view.holds(report.id)


def test_an_assessment_over_a_raw_split_dataset_refuses(roots):
    """Eligibility reads a dataset's report in its own corpus."""
    from fixtures_cut4 import raw_write

    report = stored.act_report_node(acquisition_report(operation="acquisition"))
    CorpusWriter(
        roots["m"],
        DefaultExecutor,
        authority=FULL,
        profile=TYPED,
        operation_port=OperationRecorder(roots["m"], authority=FULL, profile=TYPED),
    ).import_bundle([report], **IMPORT)
    split = observed("split", retrieval=report.id)
    raw_write(roots["w"], split)
    p = adopted(roots["m"]).add(proposition("p"))
    w = mounted_writer(roots, "m")
    w._reconstruct()
    run = w.add(run_over("r", split))
    with pytest.raises(EligibilityUnmet, match="facet-retrieval-unresolved"):
        w.add(assessment("a", run, p))


def test_an_imported_assessment_over_a_dataset_a_mount_produces_refuses(roots):
    """Imports resolve locally and judge producers over the session."""
    w = mounted_writer(roots, "m", port=True)
    d = w.add(observed("d"))
    run = w.add(run_over("r", d))
    p = w.add(proposition("p"))
    adopted(roots["m"]).add(run_over("rm", produces=[d.id]))
    with pytest.raises(ImportRefused) as refused:
        w.import_bundle([assessment("a", run, p)], **IMPORT)
    assert refused.value.member == "assessment:a"
    assert isinstance(refused.value.__cause__, EligibilityUnmet) and "run:rm" in str(refused.value.__cause__)


def test_a_corpus_local_read_of_an_assessment_over_a_mount_run_refuses(roots):
    """The same applies to the run: the assessment is written
    in W over M's run, so a corpus-local read of W refuses `input-outside-corpus` naming
    the run, where it once raised `KeyError` indexing the run it skipped."""
    from test_evaluation import CLAIM_FACET, EX, GENE, OTHER_GENE, PHENO

    from beliefs.belief import Availability, Refused, SuppliedContext
    from beliefs.corpus import lineage_snapshot
    from beliefs.errors import InputOutsideCorpus
    from beliefs.evaluation import evaluate_over, gather
    from beliefs.policy import BELIEF_V1, BELIEF_V1_FIXTURES, BELIEF_V1_RULE, PolicyBinding
    from beliefs.resolution import build_snapshot

    m = adopted(roots["m"])
    d = m.add(observed("d"))
    run = m.add(run_over("r", d))
    w = mounted_writer(roots, "m")
    p = w.add(stored.proposition_node("p", title="p", claim=CLAIM_FACET))
    w.add(assessment("a", run, p, writer=w))
    view = ReadView.opened_at(roots["w"])
    assert not view.holds(run.id)
    read: dict[str, Any] = {
        "context": SuppliedContext(
            snapshot=lineage_snapshot(view, ()),
            producer_snapshot_identity="producer-snapshot-1",
            node_corpus={},
            pins={view.corpus_id: pins_for(TYPED)},
        ),
        "profile": TYPED,
        "resolution": build_snapshot(readable={EX: [GENE, PHENO, OTHER_GENE]}),
        "binding": PolicyBinding(rule=BELIEF_V1_RULE, implementation=BELIEF_V1.identity),
    }
    with pytest.raises(InputOutsideCorpus) as refused:
        gather(view, p.id, key=only_assessed_key(view, p.id, profile=(read)["profile"]), observations={}, **read)
    assert refused.value.run == run.id and refused.value.inputs == (run.id,)
    availability = Availability(
        observations={}, implementations={BELIEF_V1.identity: BELIEF_V1}, fixtures={BELIEF_V1_RULE: BELIEF_V1_FIXTURES}
    )
    answer = evaluate_over(view, p.id, availability=availability, **read)
    assert isinstance(answer, Refused) and answer.reason.startswith("input-outside-corpus:")


def test_a_run_no_session_corpus_holds_is_named_as_searched_across_the_session(roots):
    """The refusal says where a mounted writer looked: the write root and its read mounts."""
    p = adopted(roots["m"]).add(proposition("p"))
    w = mounted_writer(roots, "m")
    with pytest.raises(EligibilityUnmet, match="resolves to no node in the write root or any read mount"):
        w.add(assessment("a", run_over("nowhere"), p))


def test_eligibility_outside_a_citation_scope_raises_with_read_mounts(roots):
    """`_refuse_ineligible`'s `None` view is the citation view, which exists only in a scope."""
    w = mounted_writer(roots, "m")
    with pytest.raises(RuntimeError, match="citation scope"):
        w._refuse_ineligible(assessment("a", run_over("r"), "proposition:p"))


def test_without_read_mounts_the_writes_refuse_as_today(roots):
    m = adopted(roots["m"])
    d, p = m.add(observed("d")), m.add(proposition("p"))
    w = adopted(roots["w"])
    run = w.add(run_over("r", d))
    with pytest.raises(SignatureRefused, match="assesses-target-unresolvable"):
        w.add(assessment("a", run, p))


def test_a_write_citing_nothing_opens_no_mount_while_a_mount_is_held(roots):
    w = mounted_writer(roots, "m")
    with _root_state_for(roots["m"], DefaultExecutor).lock:
        w.add(proposition("q"))


def test_a_citing_write_while_a_mount_is_held_refuses_build_contended(roots):
    """A run's `observes` is not read at write time; the assessment through it cites."""
    m = adopted(roots["m"])
    d, p = m.add(observed("d")), m.add(proposition("p"))
    w = mounted_writer(roots, "m")
    run = w.add(run_over("r", d))
    with _root_state_for(roots["m"], DefaultExecutor).lock, pytest.raises(BuildContended, match="citing session write"):
        w.add(assessment("a", run, p))
    assert not ReadView.opened_at(roots["w"]).holds("assessment:a")


@pytest.fixture()
def rule_citation():
    rule = stored.classification_rule_node(ClassificationRule("testing/level", (OBS,), "Classify.", None, None, None))
    scope = {"testing/case-status": RuleRestriction(rule.id, ("EX:a",))}
    return rule, stored.procedure_node(procedure(validated_in=scope))


def test_a_mounted_rule_citation_preserves_the_contention_retry(roots, rule_citation):
    rule, node = rule_citation
    adopted(roots["m"]).add(rule)
    w = mounted_writer(roots, "m")
    with _root_state_for(roots["m"], DefaultExecutor).lock, pytest.raises(BuildContended, match="citing session write"):
        w.add(node)
    assert not w.read_view.holds(node.id)
    assert w.add(node).id == node.id


def test_a_mounted_rule_citation_preserves_the_conflicting_holders(roots, rule_citation):
    from fixtures_cut4 import raw_write

    rule, node = rule_citation
    adopted(roots["m"]).add(rule)
    raw_write(roots["m3"], rule.model_copy(update={"title": "Another title for this rule"}))
    w = mounted_writer(roots, "m", "m3")
    with pytest.raises(AddressMapConflict) as refused:
        w.add(node)
    finding = refused.value.finding
    ids = sorted(ReadView.opened_at(roots[name]).corpus_id for name in ("m", "m3"))
    assert (finding.code, finding.ref, finding.detail) == ("duplicate-location", rule.id, ", ".join(ids))
    assert not w.read_view.holds(node.id)


def test_a_mounted_rule_citation_preserves_the_contract_mismatch(roots, rule_citation):
    rule, node = rule_citation
    adopted(roots["m2"], TYPED_OTHER).add(rule)
    w = mounted_writer(roots, "m2")
    with pytest.raises(CitationContractMismatch) as refused:
        w.add(node)
    mismatch = refused.value
    assert (mismatch.root, mismatch.namespace) == (roots["m2"], "biology")
    assert mismatch.held == f"biology:{TYPED_OTHER.activated_contracts['biology']}"
    assert mismatch.writer == f"biology:{TYPED.activated_contracts['biology']}"
    assert not w.read_view.holds(node.id)


@pytest.mark.parametrize("restamp", [False, True])
def test_a_mounted_rule_citation_distinguishes_read_errors_from_decode_errors(roots, rule_citation, restamp):
    from fixtures_cut4 import raw_write

    rule, node = rule_citation
    rule.facets["classification-rule"]["extra"] = "Malformed rule field"
    if restamp:
        stored.stamp_semantic_identity(rule)
    raw_write(roots["m"], rule)
    w = mounted_writer(roots, "m")
    if restamp:
        with pytest.raises(MeasurementRecordRefused, match=f"{node.id}: validated_in: .*unexpected fields"):
            w.add(node)
    else:
        with pytest.raises(SemanticHashStale, match=rule.id):
            w.add(node)
    assert not w.read_view.holds(node.id)


def test_a_writer_on_a_mount_a_citing_write_holds_refuses_build_hold(roots):
    """The converse: a same-process writer on a
    read mount, arriving while a citing chain holds that mount's capture, refuses
    `BuildHold`, worded for an epoch build, and never waits."""
    m = adopted(roots["m"])
    view = citations(roots, "m")
    try:
        view.holder("proposition:anything")  # the chain's capture of M is now held
        with pytest.raises(BuildHold):
            m.add(proposition("q"))
    finally:
        view.close()
    assert m.add(proposition("q")).id == "proposition:q"


def test_an_assessment_citing_only_write_root_records_still_contends(roots):
    """Opening every read mount rules out a second holder."""
    w = mounted_writer(roots, "m")
    d, p = w.add(observed("d")), w.add(proposition("p"))
    run = w.add(run_over("r", d))
    with _root_state_for(roots["m"], DefaultExecutor).lock, pytest.raises(BuildContended):
        w.add(assessment("a", run, p))


def test_a_refused_citing_write_releases_every_mount_hold(roots):
    """Review Focus 2."""
    adopted(roots["m2"], TYPED_OTHER).add(proposition("p2"))
    d = adopted(roots["m"]).add(observed("d"))
    w = mounted_writer(roots, "m", "m2")
    run = w.add(run_over("r", d))
    with pytest.raises(CitationContractMismatch):
        w.add(assessment("a", run, "proposition:p2"))
    for name in ("m", "m2"):
        with _operation_lock_for(roots[name]).capture():
            pass


def test_a_library_writer_beside_a_mounted_writer_reads_its_own_root_only(roots):
    """Review Focus 3: writer state is shared per root; the read mounts are not."""
    m = adopted(roots["m"])
    d, p = m.add(observed("d")), m.add(proposition("p"))
    mounted = mounted_writer(roots, "m")
    run = mounted.add(run_over("r", d))
    with pytest.raises(SignatureRefused, match="assesses-target-unresolvable"):
        adopted(roots["w"]).add(assessment("a", run, p))


def test_read_mounts_refuse_the_writers_own_root_and_repeats(roots, tmp_path):
    link = tmp_path / "alias"
    link.symlink_to(roots["w"])
    with pytest.raises(ValueError):
        CorpusWriter(roots["w"], DefaultExecutor, authority=FULL, profile=TYPED, read_mounts=[link])
    with pytest.raises(ValueError):
        CorpusWriter(roots["w"], DefaultExecutor, authority=FULL, profile=TYPED, read_mounts=[roots["m"], roots["m"]])
    with pytest.raises(TypeError):
        CorpusWriter(roots["w"], DefaultExecutor, authority=FULL, profile=TYPED, read_mounts=[str(roots["m"])])  # pyright: ignore[reportArgumentType]


def test_a_spec_targeting_a_mount_proposition_is_written(tmp_path):
    """The analysis-spec case: `test_corpus_write.py`'s spec-target admission, the target held in M.
    Every root pins `TESTING_PROFILE`, as `typed_writer` does, so the identity mismatch does not fire."""
    from fixtures_cut3 import TESTING_CLAIM, TESTING_PROFILE, spec_draft, spec_rules

    from beliefs.projection import project_claim
    from beliefs.spec import freeze

    w_root, m_root = (tmp_path / "w").resolve(), (tmp_path / "m").resolve()
    adopted(w_root, TESTING_PROFILE)
    target = adopted(m_root, TESTING_PROFILE).add(
        stored.proposition_node("p", title="p", claim=project_claim(TESTING_CLAIM))
    )
    spec = freeze(spec_draft(target=target.id), held_rules=spec_rules(), **freeze_context())
    w = CorpusWriter(w_root, DefaultExecutor, authority=FULL, profile=TESTING_PROFILE, read_mounts=[m_root])
    held = w.add(stored.analysis_spec_node(spec))
    assert held.id == f"analysis-spec:{spec.identity}"
    assert ReadView.opened_at(w_root).holds(held.id) and not ReadView.opened_at(m_root).holds(held.id)


def test_a_composite_over_mount_propositions_is_written(tmp_path):
    """The composite case: `test_composite_boundary.py`'s first add, the members held in M.
    Every root pins `WITH_BIOLOGY`, as that module does, so the identity mismatch does not fire."""
    from profiles import WITH_BIOLOGY
    from test_composite_boundary import SNAPSHOT, A, B, C, _claim, _proposition

    from beliefs.composite import build_composite

    w_root, m_root = (tmp_path / "w").resolve(), (tmp_path / "m").resolve()
    adopted(w_root, WITH_BIOLOGY)
    m = adopted(m_root, WITH_BIOLOGY)
    _proposition(m, "ab", _claim("EX:a", "EX:b"))
    _proposition(m, "bc", _claim("EX:b", "EX:c", polarity="negative"))
    value, _ = build_composite(
        WITH_BIOLOGY,
        m.read_view,
        shape="dag",
        nodes=[A, B, C],
        members=["proposition:ab", "proposition:bc"],
        snapshot=SNAPSHOT,
        slug="g",
    )
    w = CorpusWriter(w_root, DefaultExecutor, authority=FULL, profile=WITH_BIOLOGY, read_mounts=[m_root])
    minted = w.add(stored.composite_node(value, title="a→b⊣c"))
    node = ReadView.opened_at(w_root).get(minted.id)
    assert {r.target for r in node.relations} == {"proposition:ab", "proposition:bc"}
    assert not ReadView.opened_at(m_root).holds(minted.id)


# --- empirical standing inherited through lineage (beliefs-8ecbb5) ------------


def _acquisition_report_in(root):
    report = stored.act_report_node(acquisition_report(operation="acquisition"))
    CorpusWriter(
        root,
        DefaultExecutor,
        authority=FULL,
        profile=TYPED,
        operation_port=OperationRecorder(root, authority=FULL, profile=TYPED),
    ).import_bundle([report], **IMPORT)
    return report


def test_session_mount_admits_assessment_over_derived_dataset_with_mount_ancestor_and_retrieval_report(roots):
    import lineage_fixtures as lineage

    report = _acquisition_report_in(roots["m"])
    m = adopted(roots["m"])
    d0 = m.add(observed("d0", retrieval=report.id))
    p = m.add(proposition("p"))
    w = mounted_writer(roots, "m")
    d1 = w.add(lineage.derived("d1", lineage.route("run:p1", d0.id)))
    w.add(lineage.production("p1", d0.id, d1.id))
    run = w.add(run_over("r", d1))
    held = w.add(assessment("a", run, p, writer=w))
    assert ReadView.opened_at(roots["w"]).holds(held.id)


def test_session_mount_reads_the_terminal_ancestors_retrieval_report_in_the_ancestors_corpus(roots):
    import lineage_fixtures as lineage
    from fixtures_cut4 import raw_write

    report = _acquisition_report_in(roots["w"])  # in the write root, not beside the ancestor
    d0 = observed("d0", retrieval=report.id)
    raw_write(roots["m"], d0)
    m = adopted(roots["m"])
    m._reconstruct()
    p = m.add(proposition("p"))
    w = mounted_writer(roots, "m")
    d1 = w.add(lineage.derived("d1", lineage.route("run:p1", d0.id)))
    w.add(lineage.production("p1", d0.id, d1.id))
    run = w.add(run_over("r", d1))
    with pytest.raises(EligibilityUnmet, match="facet-retrieval-unresolved"):
        w.add(assessment("a", run, p))


def test_session_mount_refuses_a_derived_dataset_whose_mount_ancestor_names_a_missing_report(roots):
    import lineage_fixtures as lineage
    from fixtures_cut4 import raw_write

    d0 = observed("d0", retrieval="act-report:" + "0" * 64)
    raw_write(roots["m"], d0)
    p = adopted(roots["m"]).add(proposition("p"))
    w = mounted_writer(roots, "m")
    d1 = w.add(lineage.derived("d1", lineage.route("run:p1", d0.id)))
    w.add(lineage.production("p1", d0.id, d1.id))
    run = w.add(run_over("r", d1))
    with pytest.raises(EligibilityUnmet, match=f"{d1.id}: {d0.id}: facet-retrieval-unresolved"):
        w.add(assessment("a", run, p))


def test_import_bundle_and_replace_enforce_lineage_standing(roots):
    """The import overlay and the replacement preflight judge inherited standing too."""
    import lineage_fixtures as lineage
    from fixtures_cut4 import raw_write

    w = mounted_writer(roots, "m", port=True)
    d0 = w.add(observed("d0"))
    d1 = w.add(lineage.derived("d1", lineage.route("run:p1", d0.id)))
    w.add(lineage.production("p1", d0.id, d1.id))
    run = w.add(run_over("r", d1))
    p = w.add(proposition("p"))
    w.import_bundle([assessment("a", run, p, writer=w)], **IMPORT)
    assert ReadView.opened_at(roots["w"]).holds("assessment:a")

    plain = lineage.plain("d0")
    raw_write(roots["w"], plain)  # the ancestor loses its facet behind the boundary
    w._reconstruct()
    with pytest.raises(ImportRefused) as refused:
        w.import_bundle([assessment("b", run, p)], **IMPORT)
    assert isinstance(refused.value.__cause__, EligibilityUnmet)
    assert f"{d1.id}: {d0.id}: no-empirical-observation-facet" in str(refused.value.__cause__)
    stored_assessment = w.read_view.get("assessment:a")
    with w._operation, pytest.raises(EligibilityUnmet, match="no-empirical-observation-facet"):
        w._preflight_replace_locked(stored_assessment)
