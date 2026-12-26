"""The world audit over a capture."""

from __future__ import annotations

from pathlib import Path

import pytest
from coordination_fixtures import raw_add
from dataset_fixtures import pinned
from fixtures.world_build import ALPHA, BETA
from fixtures.world_receipts import corpora, hold_shipped, publish, world_over
from fixtures_cut3 import freeze_context, typed_applicability, typed_estimand, typed_target
from fixtures_cut3 import report as acquisition_report
from fixtures_cut4 import raw_write
from nodes.core.relations import Relation
from profiles import BASE, WITH_BIOLOGY
from test_profile_agreement import foreign_profile  # noqa: F401
from test_world_view import damage, make_absent, split_verification_world, two_corpus_world

from beliefs import stored
from beliefs.audit import NO_EVIDENCE, WORLD_AUDIT_CODES, WorldAudit, audit_corpus, audit_world
from beliefs.corpus import ReadView
from beliefs.errors import CorpusDamaged, ResolutionRefused


def codes(findings) -> list[tuple[str, str]]:
    return sorted((finding.code, finding.detail) for finding in findings)


def subject(findings) -> tuple:
    """`findings` without `register-missing`. The fixture worlds' corpora carry
    no assumptions register, so each owes one for every activated domain
    contract (design §9.2); `test_each_corpus_owes_its_own_register` asserts that
    warning, and a test whose subject is another finding sets it aside here."""
    return tuple(finding for finding in findings if finding.code != "register-missing")


def attestation(left: str, right: str):
    return stored.coreference_attestation_node(
        title="coreference attestation",
        endpoints=(left, right),
        stance=1,
        actor="alice",
        grounds="same work",
        event_token="event-1",
    )


def stale(slug: str):
    node = stored.dataset_node(title=f"dataset {slug}", resources=pinned(slug))
    node.facets["semantic-identity"]["digest"] = "0" * 64
    return node


def inventory(*roots: Path) -> dict[str, bytes]:
    return {str(path): path.read_bytes() for root in roots for path in root.rglob("*") if path.is_file()}


def test_each_corpus_owes_its_own_register(tmp_path):
    world, _roots, published = two_corpus_world(tmp_path)

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert isinstance(audit, WorldAudit) and audit.stamp.packaging_identity == published.packaging_identity
    owed = [("register-missing", "biology")]
    assert {corpus_id: codes(findings) for corpus_id, findings in audit.corpora.items()} == {ALPHA: owed, BETA: owed}
    assert audit.world == ()


def test_world_audit_reports_the_corpus_register_findings(tmp_path):
    from test_audit import _mint_register, _promotes_spec
    from test_stored import _testing_writer

    writer = _testing_writer(tmp_path / "corpus")
    stale = _mint_register(writer, [], describes="testing:" + "0" * 64)
    unknown = _mint_register(writer, ["template:testing/missing"])
    uncited = _promotes_spec(writer)
    corpus_id = writer.read_view.corpus_id
    world = world_over(tmp_path, {corpus_id: writer.root})
    published = publish(world, (corpus_id,), hold_shipped(world))
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=writer.profile)
    assert {
        (f.code, f.ref, f.detail)
        for f in audit.corpora[corpus_id]
        if f.code.startswith("register-") or f.code == "bridging-register-uncited"
    } == {
        ("register-stale", stale, "testing"),
        ("register-entry-unknown", unknown, "template:testing/missing"),
        ("bridging-register-uncited", "proposition:promotes", uncited),
    }


def test_a_raw_written_record_is_drift_and_judged_and_skipped_by_recomputation(tmp_path):
    world, roots, published = two_corpus_world(tmp_path)
    late = stale("late")
    raw_write(roots[ALPHA], late)

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert codes(subject(audit.corpora[ALPHA])) == [
        ("drift", "state"),
        ("drift", f"unmapped:{late.uid}"),
        ("semantic-hash-stale", "mismatch"),
    ]
    local = audit_corpus(ReadView.opened_at(roots[ALPHA]), evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    assert [finding for finding in local if finding.code == "semantic-hash-stale"] == [
        finding for finding in audit.corpora[ALPHA] if finding.code == "semantic-hash-stale"
    ]
    assert not any(
        finding.code.endswith("-contradicted") or finding.code == "derivation-malformed"
        for finding in audit.corpora[ALPHA]
    )


def test_a_new_record_after_publication_is_state_and_unmapped_drift(tmp_path):
    world, roots, published = two_corpus_world(tmp_path)
    moved = stale("moved")
    raw_write(roots[BETA], moved)

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert codes(subject(audit.corpora[BETA])) == [
        ("drift", "state"),
        ("drift", f"unmapped:{moved.uid}"),
        ("semantic-hash-stale", "mismatch"),
    ]


def test_an_absent_corpus_is_reported(tmp_path):
    world, roots, published = two_corpus_world(tmp_path)
    make_absent(roots, BETA)

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert codes(audit.corpora[BETA]) == [("corpus-absent", "")]


@pytest.mark.parametrize("kind", ["parse-error", "path-mismatch", "uid-collision", "id-collision"])
def test_a_damaged_corpus_is_judged_on_its_remainder_and_never_compared(tmp_path, kind):
    world, roots, published = two_corpus_world(tmp_path)
    damage(roots[BETA], kind)
    raw_write(roots[BETA], stale("remainder"))

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    found = codes(audit.corpora[BETA])
    assert any(code == kind for code, _detail in found)
    assert ("semantic-hash-stale", "mismatch") in found
    assert any(code == "corpus-damaged" and detail.startswith("construction:") for code, detail in found)
    assert not any(code == "drift" for code, _detail in found)
    assert subject(audit.corpora[ALPHA]) == ()


def test_a_foreign_base_pin_is_reported_from_the_manifest_alone(tmp_path):
    from dataclasses import replace

    from fixtures_cut6 import PINS

    from beliefs.world import registry

    world, roots, published = two_corpus_world(tmp_path)
    pins = replace(PINS, science_contract="science:" + "0" * 64)
    (roots[BETA] / "corpus.yaml").write_bytes(registry.manifest_bytes(registry.CorpusManifest(2, BETA, pins)))

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert codes(audit.corpora[BETA]) == [("corpus-damaged", "base-pin"), ("profile-mismatch", "base")]


def test_a_recomputation_reaching_a_damaged_corpus_is_unreachable(tmp_path):
    published, _forged, roots, _view, world, epoch = split_verification_world(tmp_path)
    assert published.node is not None
    damage(roots[BETA], "parse-error")

    audit = audit_world(world, epoch, evidence=NO_EVIDENCE, profile=BASE)

    assert ("derivation-unreachable", BETA) in codes(audit.corpora[ALPHA])
    assert any(
        finding.code == "derivation-unreachable" and finding.ref == published.node.id and finding.detail == BETA
        for finding in audit.corpora[ALPHA]
    )


def test_the_audit_writes_nothing_and_every_code_is_declared(tmp_path):
    world, roots, published = two_corpus_world(tmp_path)
    damage(roots[BETA], "parse-error")
    before = inventory(world.config.world_root, *roots.values())

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert inventory(world.config.world_root, *roots.values()) == before
    for finding in [*audit.world, *(finding for findings in audit.corpora.values() for finding in findings)]:
        assert finding.code in WORLD_AUDIT_CODES or finding.code in {"semantic-hash-stale", "profile-mismatch"}


def test_a_foreign_profile_stops_every_recomputation(tmp_path, monkeypatch, request):
    from beliefs import audit as audit_module

    world, _roots, published = two_corpus_world(tmp_path)
    profile = request.getfixturevalue("foreign_profile")
    assert profile.base_contract_identity != BASE.base_contract_identity

    def never(*_args, **_kwargs):
        raise AssertionError("a recomputation ran under a base mismatch")

    monkeypatch.setattr(audit_module, "_recompute", never)
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=profile)

    assert codes(audit.corpora[ALPHA]) == [("profile-mismatch", "base")] == codes(audit.corpora[BETA])


def test_corpus_damaged_never_escapes(tmp_path):
    world, roots, published = two_corpus_world(tmp_path)
    damage(roots[BETA], "id-collision")
    try:
        audit_world(world, published, evidence=NO_EVIDENCE, profile=BASE)
    except CorpusDamaged:  # pragma: no cover - the assertion
        pytest.fail("CorpusDamaged escaped audit_world")


def test_an_attestation_over_a_deleted_endpoint_is_unknown_and_one_over_an_absent_endpoint_is_not(tmp_path):
    from authority import FULL
    from fixtures.world_build import sample_nodes, slug_for
    from fixtures.world_receipts import corpora, hold_shipped, publish, world_over
    from nodes.core.write_plan import DefaultExecutor

    from beliefs.corpus import CorpusWriter

    coverage = (ALPHA, BETA)
    alpha_nodes = sample_nodes(slug_for(ALPHA, coverage))
    beta_nodes = sample_nodes(slug_for(BETA, coverage))
    gone = stored.proposition_node("gone", title="gone", claim={"operator": "affects"})
    kept = beta_nodes[0]
    over_gone = attestation(*sorted((gone.id, alpha_nodes[0].id)))
    over_beta = attestation(*sorted((alpha_nodes[1].id, kept.id)))
    roots = corpora(tmp_path, {ALPHA: (*alpha_nodes, gone, over_gone, over_beta), BETA: beta_nodes})
    world = world_over(tmp_path, roots)
    bindings = hold_shipped(world)
    publish(world, coverage, bindings)

    CorpusWriter(roots[ALPHA], DefaultExecutor, authority=FULL, profile=WITH_BIOLOGY).delete(gone.id)
    rebuilt = publish(world, coverage, bindings)

    audit = audit_world(world, rebuilt, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    assert codes(audit.world) == [("attestation-endpoint-unknown", gone.id)]

    make_absent(roots, BETA)
    absent = audit_world(world, rebuilt, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    assert codes(f for f in absent.world if f.code.startswith("attestation-endpoint")) == [
        ("attestation-endpoint-unknown", gone.id)
    ]
    assert not any(f.ref == over_beta.id for f in absent.world)
    receipt_findings = [f for f in absent.world if f.code == "receipt-unresolvable"]
    assert len(receipt_findings) == 4
    assert {f.detail.partition(":")[0] for f in receipt_findings} == {
        "producer",
        "retraction-enumeration",
        "certification-enumeration",
        "coreference-reduction",
    }


def test_a_healthy_attestation_naming_a_damaged_endpoint_reports_and_the_audit_completes(tmp_path):
    from fixtures.world_build import sample_nodes, slug_for
    from fixtures.world_receipts import corpora, hold_shipped, publish, world_over

    coverage = (ALPHA, BETA)
    alpha_nodes = sample_nodes(slug_for(ALPHA, coverage))
    beta_nodes = sample_nodes(slug_for(BETA, coverage))
    pair = sorted((alpha_nodes[0].id, beta_nodes[0].id))
    roots = corpora(tmp_path, {ALPHA: (*alpha_nodes, attestation(*pair)), BETA: beta_nodes})
    world = world_over(tmp_path, roots)
    published = publish(world, coverage, hold_shipped(world))
    damage(roots[BETA], "parse-error")

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert ("attestation-endpoint-unreachable", beta_nodes[0].id) in codes(audit.world)
    (roots[BETA] / "verification" / "bad.md").unlink()
    repaired = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    assert not any(f.code.startswith("attestation-endpoint") for f in repaired.world)
    assert subject(repaired.corpora[BETA]) == ()


def test_two_sources_sharing_a_secondary_identifier_are_reported(tmp_path):
    from fixtures.world_receipts import corpora, hold_shipped, publish, world_over

    doi_first = stored.source_node(title="paper", identifiers={"doi": "10.1234/abc", "pmid": "42"})
    pmid_only = stored.source_node(title="paper again", identifiers={"pmid": "42"})
    unrelated = stored.source_node(title="other", identifiers={"pmid": "43"})
    assert doi_first.id != pmid_only.id
    roots = corpora(tmp_path, {ALPHA: (doi_first, unrelated), BETA: (pmid_only,)})
    world = world_over(tmp_path, roots)
    published = publish(world, (ALPHA, BETA), hold_shipped(world))

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert codes(audit.world) == [("source-identifier-shared", "pmid:42")]
    (finding,) = audit.world
    assert finding.ref == min(doi_first.id, pmid_only.id) and finding.severity == "warning"


def test_the_audited_epochs_receipts_are_reported_on_the_world(tmp_path):
    from fixtures.world_receipts import document, repackage

    world, _roots, published = two_corpus_world(tmp_path)
    receipt = document(published, "producer-receipt.yaml")
    receipt["rule_identity"] = "v1"
    forged = repackage(world, published, {"producer-receipt.yaml": receipt})

    audit = audit_world(world, forged, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert ("receipt-malformed", "producer: ") in [(f.code, f.detail[: len("producer: ")]) for f in audit.world]
    assert audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY).world == ()


def test_a_malformed_attestation_is_a_per_record_finding_and_the_audit_completes(tmp_path):
    from fixtures.world_receipts import hold_shipped, publish
    from test_world_view import address_in

    from beliefs.world.view import open_world_view

    world, roots, published = two_corpus_world(tmp_path)
    broken = attestation(address_in(published, ALPHA), address_in(published, BETA))
    raw_write(roots[ALPHA], broken)
    published = publish(world, (ALPHA, BETA), hold_shipped(world))

    broken.facets[stored.COREFERENCE_ATTESTATION_FACET]["endpoints"] = [address_in(published, ALPHA)]
    raw_write(roots[ALPHA], broken)
    assert broken.id in {node.id for node in open_world_view(world, published).iter_stored()}

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert any(f.ref == broken.id and f.code == "semantic-hash-stale" for f in audit.corpora[ALPHA])
    assert not any(f.ref == broken.id for f in audit.world)


def test_a_pre_grammar_spec_and_assessment_audit_under_their_own_codes_and_the_audit_continues(tmp_path):
    """`audit_world`'s own seam: a
    pre-grammar spec or assessment is named by its own code, never folded
    into `derivation-malformed`, and the exception that names it does not
    stop the loop from reaching a genuine finding for the record after it —
    `self_consistent_forgery`'s verdict-only forgery, part of the same
    published capture. Built inline rather than through
    `split_verification_world`: the pre-grammar records must be present
    **before** `publish`, the same way `split_verification_world`'s own
    forgery is, or `audit_world`'s per-node recomputation loop (over
    `view.iter_stored()`, which only sees what the epoch mapped) never
    reaches them at all — a raw write after `publish` only ever surfaces as
    drift, never as a recomputation finding."""
    from authority import FULL
    from fixtures.world_receipts import corpora, hold_shipped, publish, world_over
    from fixtures_cut4 import reopen
    from nodes.core.write_plan import DefaultExecutor
    from profiles import pins_for
    from verification_fixtures import publish_corpus, self_consistent_forgery

    from beliefs.corpus import CorpusWriter
    from beliefs.identity import v1

    scratch = tmp_path / "scratch"
    from fixtures_cut3 import TESTING_PROFILE

    writer = CorpusWriter(scratch, DefaultExecutor, authority=FULL, profile=TESTING_PROFILE)
    writer.adopt_manifest(profile=pins_for(TESTING_PROFILE))
    published = publish_corpus(writer, publish=True)
    assert published.node is not None
    forged = self_consistent_forgery(
        writer, published.node, mutate=lambda facet: facet.__setitem__("verdict", "failed")
    )

    spec_node = stored.stamp_semantic_identity(
        stored._node(
            "analysis-spec",
            "old",
            "old",
            {
                stored.ANALYSIS_SPEC_FACET: {
                    "identity": "old",
                    "projection": v1.encode(
                        {
                            "target": "proposition:p",
                            "estimand": "prose",
                            "method": "m",
                            "assumptions": "a",
                            "falsification": "f",
                            "input_roles": [],
                            "applicability": "prose",
                            "interpretation_rule": "r",
                            "equivalence_rule": "e",
                            "parameters": {},
                            "nondeterminism": {"variant": "deterministic"},
                            "rule_bindings": [],
                        }
                    ).decode(),
                }
            },
            (),
        )
    )
    assessment_node = stored.stamp_semantic_identity(
        stored._node(
            "assessment",
            "old",
            "old",
            {
                stored.ASSESSMENT_FACET: {
                    "spec": "old",
                    "run": "run:x",
                    "proposition": "proposition:p",
                    "outcome": "supported",
                    "interpretation_rule": "r",
                    "estimand": "prose",
                }
            },
            (),
        )
    )
    raw_write(scratch, spec_node)
    raw_write(scratch, assessment_node)

    nodes = tuple(reopen(scratch).iter_stored())
    runs = tuple(node for node in nodes if node.kind == "run")
    roots = corpora(tmp_path, {ALPHA: tuple(node for node in nodes if node.kind != "run"), BETA: runs})
    world = world_over(tmp_path, roots)
    epoch = publish(world, (ALPHA, BETA), hold_shipped(world))

    audit = audit_world(world, epoch, evidence=published.evidence, profile=BASE)

    spec_codes = {f.code for f in audit.corpora[ALPHA] if f.ref == spec_node.id}
    assessment_codes = {f.code for f in audit.corpora[ALPHA] if f.ref == assessment_node.id}
    assert spec_codes == {"spec-pre-grammar"}
    assert assessment_codes == {"assessment-edge-mismatch", "assessment-pre-grammar"}
    # Keyed to the two pre-grammar records: `found` keeps one code per ref, and the
    # publish_corpus assessment's own `derivation-malformed` (its `testing/affects`
    # estimand under BASE) stood masked behind an eligibility finding until the cross-corpus citation was supported
    # judged its cross-corpus run supported.
    assert not any(
        f.code == "derivation-malformed" and f.ref in (spec_node.id, assessment_node.id) for f in audit.corpora[ALPHA]
    )
    assert any(f.ref == forged.id and f.code == "verification-derivation-contradicted" for f in audit.corpora[ALPHA])


# --- composites and cross-kind succession reached through the world audit ----
# Both loops read a `supersedes` target and a composite's members through the
# world view, where a ref recorded in an absent corpus is `RecordNotPresent`
# rather than `RefError`. The audit reports and never raises (module docstring),
# so each of these arms asserts the whole world audit still completes.


def _composite_across(tmp_path, *, member_slugs=("ab", "bc")):
    """A composite and its two member propositions, built in a scratch corpus so
    the caller can place them in whichever world corpus the arm needs."""
    from test_composite_boundary import _build, _claim, _proposition
    from test_composite_boundary import _writer as _composite_writer

    scratch = _composite_writer(tmp_path / "scratch" / "corpus")
    ab = _proposition(scratch, "ab", _claim("EX:a", "EX:b"))
    bc = _proposition(scratch, "bc", _claim("EX:b", "EX:c", polarity="negative"))
    minted = scratch.add(stored.composite_node(_build(scratch, [ab.id, bc.id]), title="g"))
    view = scratch.read_view
    return view.get(minted.id), {"ab": view.get(ab.id), "bc": view.get(bc.id)}


def _world_of(tmp_path, placement):
    from fixtures.world_receipts import corpora, hold_shipped, publish, world_over

    roots = corpora(tmp_path, placement)
    world = world_over(tmp_path, roots)
    return world, roots, publish(world, tuple(placement), hold_shipped(world))


def test_a_supersedes_edge_into_an_absent_corpus_does_not_discard_the_world_audit(tmp_path):
    """`check_supersedes_kinds` reads its target through the world view. A
    predecessor recorded in a corpus with no carrier answers `RecordNotPresent`,
    which is a `ScienceError` and not a `RecordError`: unguarded, it escapes the
    per-record loop and takes every finding already collected with it."""
    from nodes.core.relations import Relation

    predecessor = stored.proposition_node("beta-ab", title="beta ab", claim={"operator": "affects"})
    successor = stored.proposition_node("alpha-ab", title="alpha ab", claim={"operator": "affects"})
    successor.relations.append(Relation(source=successor.id, predicate=stored.SUPERSEDES, target=predecessor.id))
    world, roots, published = _world_of(tmp_path, {ALPHA: (successor,), BETA: (predecessor,)})
    make_absent(roots, BETA)

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert ("corpus-absent", "") in codes(audit.corpora[BETA])
    assert ("supersession-target-missing", predecessor.id) in codes(audit.corpora[ALPHA])
    assert not any(f.code == "supersedes-cross-kind" for f in audit.corpora[ALPHA])


def test_a_composite_member_in_an_absent_corpus_is_unchecked_not_a_raise(tmp_path):
    """A member recorded elsewhere is not a member that is gone: the audit
    reports neither `composite-member-unresolvable` nor a raise, and the record's
    derivation is simply unchecked (module docstring, third case)."""
    from beliefs.audit import check_composite
    from beliefs.world.view import open_world_view

    composite, members = _composite_across(tmp_path)
    world, roots, published = _world_of(tmp_path, {ALPHA: (composite, members["ab"]), BETA: (members["bc"],)})
    make_absent(roots, BETA)

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert not any(f.code.startswith("composite-") for f in audit.corpora[ALPHA])
    view = open_world_view(world, published, on_damage="report")
    outcome = check_composite(view, view.get(composite.id), profile=WITH_BIOLOGY)
    assert outcome.checked is False and outcome.contradiction is None
    assert members["bc"].id in outcome.reason and BETA in outcome.reason


def test_an_absent_composite_member_does_not_hide_a_dangling_sibling(tmp_path):
    composite, members = _composite_across(tmp_path)
    first, second = (relation.target for relation in composite.relations if relation.predicate == stored.COMPOSES)
    by_id = {member.id: member for member in members.values()}
    world, roots, published = _world_of(tmp_path, {ALPHA: (composite,), BETA: (by_id[first],)})
    make_absent(roots, BETA)

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert second != first
    assert [(finding.code, finding.ref) for finding in subject(audit.corpora[ALPHA])] == [
        ("composite-member-unresolvable", composite.id)
    ]


def test_a_dangling_composite_is_reported_through_the_world_audits_recompute(tmp_path):
    """The composite case: `check_composite` reached through
    `audit_world`'s `_recompute` dispatch rather than through `audit_corpus`."""
    composite, members = _composite_across(tmp_path)
    world, _roots, published = _world_of(
        tmp_path,
        {ALPHA: (composite, members["ab"]), BETA: (stored.dataset_node(title="beta", resources=pinned("beta")),)},
    )

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert [(f.code, f.ref) for f in subject(audit.corpora[ALPHA])] == [("composite-member-unresolvable", composite.id)]
    assert subject(audit.corpora[BETA]) == ()


def test_a_mismatching_spec_target_is_reported_through_the_world_audits_recompute(tmp_path):
    from fixtures.world_receipts import hold_shipped, publish, world_over
    from fixtures_cut3 import TESTING_PROFILE, spec_draft, spec_rules
    from profiles import pins_for
    from test_audit import OTHER_CLAIM

    from beliefs.projection import project_claim
    from beliefs.spec import freeze
    from beliefs.world import registry

    root = tmp_path / "corpus"
    root.mkdir()
    (root / "corpus.yaml").write_bytes(
        registry.manifest_bytes(registry.CorpusManifest(2, ALPHA, pins_for(TESTING_PROFILE)))
    )
    target = stored.proposition_node("p-other", title="other", claim=project_claim(OTHER_CLAIM))
    spec = stored.analysis_spec_node(freeze(spec_draft(target=target.id), held_rules=spec_rules(), **freeze_context()))
    raw_write(root, target)
    raw_write(root, spec)
    world = world_over(tmp_path, {ALPHA: root})
    published = publish(world, (ALPHA,), hold_shipped(world))

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=TESTING_PROFILE)

    assert [(finding.code, finding.ref) for finding in subject(audit.corpora[ALPHA])] == [
        ("spec-target-contradicted", spec.id)
    ]


def test_a_raw_written_snapshot_retraction_naming_nothing_retained_is_reported_from_captured_records(tmp_path):
    """The epoch predates the raw write, so the record is unmapped; iter_stored would miss it."""
    from fixtures.world_receipts import published_world
    from fixtures_cut4 import raw_write
    from test_snapshot_retraction import S, snapshot_retraction

    from beliefs.audit import NO_EVIDENCE, audit_world
    from beliefs.corpus import ReadView, corpus_check

    world, _b, roots, published = published_world(tmp_path, (ALPHA,))
    node = snapshot_retraction(S)  # S is retained nowhere
    raw_write(roots[ALPHA], node)
    report = audit_world(world, published, evidence=NO_EVIDENCE, profile=BASE)
    assert ("retraction-target-invalid", node.id) in [(f.code, f.ref) for f in report.world]
    assert not [f for f in corpus_check(ReadView.opened_at(roots[ALPHA]), BASE) if f.ref == node.id]


def test_an_unreadable_retained_inventory_is_a_finding_and_the_audit_returns(tmp_path):
    from fixtures.world_receipts import published_world
    from fixtures_cut4 import raw_write
    from test_snapshot_retraction import S, snapshot_retraction

    from beliefs.audit import NO_EVIDENCE, audit_world

    world, _b, roots, published = published_world(tmp_path, (ALPHA,))
    (world.config.world_root / "epochs" / "stray").write_text("not a carrier", encoding="utf-8")
    clean = audit_world(world, published, evidence=NO_EVIDENCE, profile=BASE)  # no snapshot arm: no new finding
    assert "retained-epochs-unreadable" not in [f.code for f in clean.world]
    node = snapshot_retraction(S)
    raw_write(roots[ALPHA], node)
    report = audit_world(world, published, evidence=NO_EVIDENCE, profile=BASE)
    codes_ = [f.code for f in report.world]
    assert "retained-epochs-unreadable" in codes_ and ("retraction-target-invalid", node.id) not in [
        (f.code, f.ref) for f in report.world
    ]


def test_a_raw_written_snapshot_retraction_outside_the_targets_coverage_is_reported(tmp_path):
    """The target is retained, but only under the narrow epoch's coverage
    (ALPHA alone); raw-writing the retraction into BETA, then auditing an
    epoch covering both, reaches `_world_findings`' `elif corpus_id not in
    retained[target["subject_identity"]]` branch."""
    from fixtures.world_receipts import publish, published_world
    from fixtures_cut4 import raw_write
    from test_snapshot_retraction import snapshot_retraction

    from beliefs.audit import NO_EVIDENCE, audit_world

    world, bindings, roots, wide = published_world(tmp_path, (ALPHA, BETA))
    narrow = publish(world, (ALPHA,), bindings)
    narrow_id = narrow.receipts["producer-receipt.yaml"].subject_identity
    assert narrow_id is not None

    node = snapshot_retraction(narrow_id)
    raw_write(roots[BETA], node)  # narrow's coverage is ALPHA alone

    report = audit_world(world, wide, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    invalid = [f for f in report.world if f.code == "retraction-target-invalid"]
    assert len(invalid) == 1
    assert invalid[0].ref == node.id
    assert "outside the coverage" in invalid[0].message


def test_a_raw_written_snapshot_retraction_naming_an_unretained_successor_is_reported(tmp_path):
    """The target itself resolves clean (retained, corpus within coverage);
    only the named `successor` is not among the retained identities, which is
    the audit's second, independent fault."""
    from fixtures.world_receipts import published_world
    from fixtures_cut4 import raw_write
    from test_snapshot_retraction import snapshot_retraction

    from beliefs.audit import NO_EVIDENCE, audit_world

    world, _bindings, roots, wide = published_world(tmp_path, (ALPHA, BETA))
    wide_id = wide.receipts["producer-receipt.yaml"].subject_identity
    assert wide_id is not None
    successor = "c" * 64

    node = snapshot_retraction(wide_id, successor=successor)
    raw_write(roots[ALPHA], node)  # the target's own coverage includes ALPHA

    report = audit_world(world, wide, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    invalid = [f for f in report.world if f.code == "retraction-target-invalid"]
    assert len(invalid) == 1
    assert invalid[0].ref == node.id
    assert "is not a retained producer snapshot" in invalid[0].message


def test_a_well_formed_admitted_snapshot_retraction_reports_no_invalid_target(tmp_path):
    """The write boundary (`CorpusWriter.retract` with the resolver port)
    mints only a retraction it has itself resolved eligible; the audit must
    not re-flag what it admitted."""
    from test_snapshot_retraction import retracted_world

    from beliefs.audit import NO_EVIDENCE, audit_world

    world, _roots, _bindings, published, _identity, _writer, r, _c = retracted_world(tmp_path)

    report = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    assert ("retraction-target-invalid", r.id) not in [(f.code, f.ref) for f in report.world]


# --- eligibility over the capture -----------

REPORT = stored.act_report_node(acquisition_report(operation="acquisition"))


def _observed(seed, *, retrieval: str | None = REPORT.id, facet=True):
    payload = {"locator": "instrument:fixture", "attested_by": "test-actor"}
    if retrieval is not None:
        payload["retrieval"] = retrieval
    return stored.dataset_node(title=seed, resources=pinned(seed), empirical_observation=payload if facet else None)


def _cross_world(tmp_path, *, dataset=None, beta_extra=(), alpha_extra=(), cover=(ALPHA, BETA)):
    """ALPHA (W) holds the run and the assessment; BETA (M) holds the dataset, its report and the proposition."""
    d = dataset or _observed("d")
    p = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    run = stored.run_node("r", title="r", spec="analysis-spec:s1", observes=[d.id])
    a = stored.assessment_node(
        "a",
        title="a",
        spec="analysis-spec:s1",
        run=run.id,
        proposition=p.id,
        outcome="supported",
        interpretation_rule="rule:threshold",
        target=typed_target(estimand=typed_estimand(), applicability=typed_applicability()),
    )
    roots = corpora(tmp_path, {ALPHA: (run, a, *alpha_extra), BETA: (d, REPORT, p, *beta_extra)})
    world = world_over(tmp_path, roots)
    return world, roots, publish(world, cover, hold_shipped(world)), d


def _eligibility(audit, corpus_id=ALPHA):
    return [(f.severity, f.code, f.ref) for f in audit.corpora[corpus_id] if f.code.startswith("eligibility")]


def test_supported_cross_corpus_citation_has_no_finding(tmp_path):
    world, _roots, published, _d = _cross_world(tmp_path)
    assert _eligibility(audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)) == []


def test_an_absent_holder_is_unresolved(tmp_path):
    world, roots, published, _d = _cross_world(tmp_path)
    make_absent(roots, BETA)
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    (finding,) = [f for f in audit.corpora[ALPHA] if f.code.startswith("eligibility")]
    assert (
        (finding.severity, finding.code) == ("warning", "eligibility-unresolved")
        and BETA in finding.detail
        and "absent" in finding.detail
    )


def test_the_judgment_reads_the_capture_not_the_live_carrier(tmp_path, monkeypatch):
    import beliefs.world.view as view_module

    world, roots, published, _d = _cross_world(tmp_path)
    opened = view_module.open_world_view

    def then_mutate(*args, **kwargs):
        view = opened(*args, **kwargs)
        for path in (roots[BETA] / "act-report").glob("*.md"):
            path.unlink()  # after the capture: a live read would lose the retrieval report
        return view

    monkeypatch.setattr(view_module, "open_world_view", then_mutate)
    assert _eligibility(audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)) == []


def test_a_damaged_holder_is_unresolved_and_the_audit_continues(tmp_path):
    world, roots, published, _d = _cross_world(tmp_path)
    damage(roots[BETA], "parse-error")
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    (finding,) = [f for f in audit.corpora[ALPHA] if f.code.startswith("eligibility")]
    assert finding.code == "eligibility-unresolved" and "damaged:construction" in finding.detail
    assert "corpus-damaged" in {f.code for f in audit.corpora[BETA]}


def test_the_audit_still_judges_w_and_ms_readable_remainder(tmp_path):
    """Beside BETA's damage and the unresolved citation into it,
    ALPHA's other records are still audited, and so is BETA's readable remainder."""
    world, roots, published, _d = _cross_world(tmp_path)
    damage(roots[BETA], "parse-error")
    own, remainder = stale("w-late"), stale("m-late")
    raw_write(roots[ALPHA], own)
    raw_write(roots[BETA], remainder)
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    alpha = [(f.code, f.ref) for f in audit.corpora[ALPHA]]
    assert ("eligibility-unresolved", "assessment:a") in alpha
    assert ("semantic-hash-stale", own.id) in alpha
    beta = [(f.code, f.ref) for f in audit.corpora[BETA]]
    assert "corpus-damaged" in {code for code, _ref in beta}
    assert ("semantic-hash-stale", remainder.id) in beta


def test_an_excluded_holder_is_unresolved(tmp_path):
    """The excluded cause: BETA fails construction and pins a non-shipped base. The world
    view classifies the damage as `construction` (construction never reads the base pin),
    so the audit excludes BETA at scope `base`, and the citation into it is unresolved."""
    from dataclasses import replace

    from beliefs.world import registry

    world, roots, published, _d = _cross_world(tmp_path)
    damage(roots[BETA], "parse-error")
    manifest = registry.load_manifest(roots[BETA])
    pins = replace(manifest.profile, science_contract="science:" + "0" * 64)
    (roots[BETA] / "corpus.yaml").write_bytes(registry.manifest_bytes(replace(manifest, profile=pins)))
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    (finding,) = [f for f in audit.corpora[ALPHA] if f.code.startswith("eligibility")]
    assert (finding.severity, finding.code, finding.ref) == ("warning", "eligibility-unresolved", "assessment:a")
    assert f"({BETA} excluded:base)" in finding.detail


def test_construction_damaged_corpus_excluded_at_base_scope_reports_both(tmp_path):
    """A corpus failing construction that also pins a non-shipped base reports its
    construction findings, `corpus-damaged`, and `profile-mismatch` (`base`), while
    remaining excluded at scope `base` (remainder unaudited, `excluded:base` cause)."""
    from dataclasses import replace

    from beliefs.world import registry

    world, roots, published, _d = _cross_world(tmp_path)
    damage(roots[BETA], "parse-error")
    raw_write(roots[BETA], stale("m-late"))
    manifest = registry.load_manifest(roots[BETA])
    pins = replace(manifest.profile, science_contract="science:" + "0" * 64)
    (roots[BETA] / "corpus.yaml").write_bytes(registry.manifest_bytes(replace(manifest, profile=pins)))

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)

    beta_findings = audit.corpora[BETA]
    beta_codes = codes(beta_findings)
    assert ("profile-mismatch", "base") in beta_codes
    assert any(code == "parse-error" for code, _detail in beta_codes)
    (damaged_finding,) = [f for f in beta_findings if f.code == "corpus-damaged"]
    assert damaged_finding.severity == "error"
    assert damaged_finding.ref == BETA
    assert damaged_finding.detail == "construction:1"
    assert "remainder was not audited" in damaged_finding.message
    assert not any(code in ("semantic-hash-stale", "drift") for code, _detail in beta_codes)
    (alpha_finding,) = [f for f in audit.corpora[ALPHA] if f.code.startswith("eligibility")]
    assert (alpha_finding.severity, alpha_finding.code, alpha_finding.ref) == (
        "warning",
        "eligibility-unresolved",
        "assessment:a",
    )
    assert f"({BETA} excluded:base)" in alpha_finding.detail


def test_undamaged_corpus_excluded_at_base_scope_emits_no_corpus_damaged(tmp_path):
    """When the supplied profile disagrees on base for an undamaged corpus, scope is
    `base` with `report is None`: `profile-mismatch` is reported without `corpus-damaged`."""
    from pathlib import Path

    from beliefs.contract import load_base_contract
    from beliefs.profile import compile_profile

    world, _roots, published, _d = _cross_world(tmp_path)
    old_base = load_base_contract(Path(__file__).resolve().parent / "fixtures/science-v6.yaml")
    other_base_profile = compile_profile(old_base, ())

    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=other_base_profile)

    assert codes(audit.corpora[BETA]) == [("profile-mismatch", "base")]


def test_an_absent_producer_keeps_the_dataset_produced(tmp_path):
    d = _observed("own")
    p = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    run = stored.run_node("r", title="r", spec="analysis-spec:s1", observes=[d.id])
    a = stored.assessment_node(
        "a",
        title="a",
        spec="analysis-spec:s1",
        run=run.id,
        proposition=p.id,
        outcome="supported",
        interpretation_rule="rule:threshold",
        target=typed_target(estimand=typed_estimand(), applicability=typed_applicability()),
    )
    producer = stored.run_node("rm", title="rm", spec="analysis-spec:s1", produces=[d.id])
    roots = corpora(tmp_path, {ALPHA: (d, REPORT, p, run, a), BETA: (producer,)})
    world = world_over(tmp_path, roots)
    published = publish(world, (ALPHA, BETA), hold_shipped(world))
    present = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    assert ("error", "eligibility-unmet", "assessment:a") in _eligibility(present)
    make_absent(roots, BETA)
    absent = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    assert ("error", "eligibility-unmet", "assessment:a") in _eligibility(absent)


def test_malformed_held_record_is_unresolved(tmp_path):
    world, roots, published, d = _cross_world(tmp_path)
    path = next((roots[BETA] / "dataset").glob("*.md"))
    path.write_text(path.read_text().replace("instrument:fixture", "instrument:edited"))  # stale stamp
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    (finding,) = [f for f in audit.corpora[ALPHA] if f.code.startswith("eligibility")]
    assert finding.code == "eligibility-unresolved" and "malformed:semantic-hash-stale" in finding.detail
    assert ("semantic-hash-stale", d.id) in [
        (f.code, f.ref) for f in audit.corpora[BETA]
    ]  # BETA's own finding beside it


def test_malformed_record_cited_by_an_alias_is_unresolved(tmp_path):
    """Malformedness is keyed by the canonical id."""
    aliased = _observed("d").model_copy(update={"deprecated_ids": ["dataset:old-alias"]})
    aliased = stored.stamp_semantic_identity(aliased)
    p = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    run = stored.run_node("r", title="r", spec="analysis-spec:s1", observes=["dataset:old-alias"])
    a = stored.assessment_node(
        "a",
        title="a",
        spec="analysis-spec:s1",
        run=run.id,
        proposition=p.id,
        outcome="supported",
        interpretation_rule="rule:threshold",
        target=typed_target(estimand=typed_estimand(), applicability=typed_applicability()),
    )
    roots = corpora(tmp_path, {ALPHA: (run, a), BETA: (aliased, REPORT, p)})
    world = world_over(tmp_path, roots)
    published = publish(world, (ALPHA, BETA), hold_shipped(world))
    path = next((roots[BETA] / "dataset").glob("*.md"))
    path.write_text(path.read_text().replace("instrument:fixture", "instrument:edited"))  # stale stamp
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    (finding,) = [f for f in audit.corpora[ALPHA] if f.code.startswith("eligibility")]
    assert finding.code == "eligibility-unresolved" and "malformed:semantic-hash-stale" in finding.detail


def test_known_producer_decides_an_unmapped_dataset_while_a_corpus_is_absent(tmp_path):
    """A definite producer stays definite; only an unknown one is incomplete."""
    world, roots, published, _d = _cross_world(tmp_path)
    late = _observed("late", retrieval=None)  # no report: only the producer can decide it
    raw_add(roots[ALPHA], late, stored.run_node("rl", title="rl", spec="analysis-spec:s1", produces=[late.id]))
    make_absent(roots, BETA)
    run = stored.run_node("r2", title="r2", spec="analysis-spec:s1", observes=[late.id])
    raw_add(
        roots[ALPHA],
        run,
        stored.assessment_node(
            "a2",
            title="a2",
            spec="analysis-spec:s1",
            run=run.id,
            proposition="proposition:p",
            outcome="supported",
            interpretation_rule="rule:threshold",
            target=typed_target(estimand=typed_estimand(), applicability=typed_applicability()),
        ),
    )
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    assert ("error", "eligibility-unmet", "assessment:a2") in _eligibility(audit)


def test_an_unknown_producer_is_unresolved_per_dataset_and_the_scan_continues(tmp_path):
    """An incomplete dataset does not hide a later valid one."""
    good = _observed("good", retrieval=REPORT.id)
    p = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    roots = corpora(
        tmp_path,
        {ALPHA: (good, REPORT, p), BETA: (stored.proposition_node("q", title="q", claim={"operator": "affects"}),)},
    )
    world = world_over(tmp_path, roots)
    published = publish(world, (ALPHA, BETA), hold_shipped(world))
    drift = _observed("drift", retrieval=REPORT.id)
    run = stored.run_node("r", title="r", spec="analysis-spec:s1", observes=[drift.id, good.id])
    raw_add(
        roots[ALPHA],
        drift,
        run,
        stored.assessment_node(
            "a",
            title="a",
            spec="analysis-spec:s1",
            run=run.id,
            proposition=p.id,
            outcome="supported",
            interpretation_rule="rule:threshold",
            target=typed_target(estimand=typed_estimand(), applicability=typed_applicability()),
        ),
    )
    make_absent(roots, BETA)
    assert _eligibility(audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)) == []
    lonely = stored.run_node("r3", title="r3", spec="analysis-spec:s1", observes=[drift.id])
    raw_add(
        roots[ALPHA],
        lonely,
        stored.assessment_node(
            "a3",
            title="a3",
            spec="analysis-spec:s1",
            run=lonely.id,
            proposition=p.id,
            outcome="supported",
            interpretation_rule="rule:threshold",
            target=typed_target(estimand=typed_estimand(), applicability=typed_applicability()),
        ),
    )
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    (finding,) = [f for f in audit.corpora[ALPHA] if f.ref == "assessment:a3" and f.code.startswith("eligibility")]
    assert finding.code == "eligibility-unresolved" and "producers-incomplete" in finding.detail


def test_an_unmapped_dataset_that_fails_on_its_own_is_unmet_while_a_corpus_is_absent(tmp_path):
    """Incompleteness applies only to a dataset that would otherwise pass."""
    good_report = REPORT
    p = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    roots = corpora(
        tmp_path,
        {ALPHA: (good_report, p), BETA: (stored.proposition_node("q", title="q", claim={"operator": "affects"}),)},
    )
    world = world_over(tmp_path, roots)
    published = publish(world, (ALPHA, BETA), hold_shipped(world))
    plain = _observed("plain-drift", facet=False)
    run = stored.run_node("r", title="r", spec="analysis-spec:s1", observes=[plain.id])
    raw_add(
        roots[ALPHA],
        plain,
        run,
        stored.assessment_node(
            "a",
            title="a",
            spec="analysis-spec:s1",
            run=run.id,
            proposition=p.id,
            outcome="supported",
            interpretation_rule="rule:threshold",
            target=typed_target(estimand=typed_estimand(), applicability=typed_applicability()),
        ),
    )
    make_absent(roots, BETA)
    assert ("error", "eligibility-unmet", "assessment:a") in _eligibility(
        audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    )


def test_an_unobserving_dataset_elsewhere_is_unmet(tmp_path):
    world, _roots, published, _d = _cross_world(tmp_path, dataset=_observed("plain", facet=False))
    assert _eligibility(audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)) == [
        ("error", "eligibility-unmet", "assessment:a")
    ]


def test_an_uncovered_holder_is_unmet(tmp_path):
    """Review Focus 5."""
    world, _roots, published, _d = _cross_world(tmp_path, cover=(ALPHA,))
    assert _eligibility(audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)) == [
        ("error", "eligibility-unmet", "assessment:a")
    ]


def test_split_retrieval_report_is_unresolved_in_the_check_and_the_audit_alike(tmp_path):
    """The split-retrieval case, raw-written: ALPHA (W) holds a dataset whose `retrieval`
    names an acquisition report only BETA (M) holds. `corpus_check(W)` and `audit_world`
    both report `facet-retrieval-unresolved` on it, and no other finding."""
    from beliefs.corpus import corpus_check

    split = _observed("split")
    roots = corpora(tmp_path, {ALPHA: (split,), BETA: (REPORT,)})
    world = world_over(tmp_path, roots)
    published = publish(world, (ALPHA, BETA), hold_shipped(world))
    local = corpus_check(ReadView.opened_at(roots[ALPHA]), WITH_BIOLOGY)
    assert [f.code for f in local if f.ref == split.id] == ["facet-retrieval-unresolved"]
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    assert [f.code for f in audit.corpora[ALPHA] if f.ref == split.id] == ["facet-retrieval-unresolved"]


def test_audit_files_per_holder(tmp_path):
    from fixtures.world_build import GAMMA, sample_nodes
    from test_world_view import overlap_world

    from beliefs.audit import _CapturedCitations
    from beliefs.corpus import _CapturedCheckView
    from beliefs.world.view import open_world_view

    shared_stale = stale("twice")
    crossing = stored.dataset_node(title="crossing", resources=pinned("crossing"))
    crossing.relations.append(Relation(source=crossing.id, predicate=stored.SUPERSEDES, target="run:producer"))
    world, roots, published, shared = overlap_world(
        tmp_path,
        extra={ALPHA: (shared_stale, crossing), BETA: (shared_stale, crossing), GAMMA: sample_nodes("gamma")},
    )
    audit = audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)
    assert ("semantic-hash-stale", "mismatch") in codes(audit.corpora[ALPHA])
    assert ("semantic-hash-stale", "mismatch") in codes(audit.corpora[BETA])
    cross = [finding for finding in audit.corpora[ALPHA] if finding.code == "supersedes-cross-kind"]
    assert [finding.ref for finding in cross] == [crossing.id]  # recomputed once, filed under every holder
    assert cross == [finding for finding in audit.corpora[BETA] if finding.code == "supersedes-cross-kind"]

    make_absent(roots, ALPHA)
    view = open_world_view(world, published, on_damage="report")
    readable = {c: _CapturedCheckView(view.captured_records(c)) for c in (BETA, GAMMA)}
    reader = _CapturedCitations(view, GAMMA, readable, {ALPHA: "absent"}, {})
    assert reader._holder(shared.id) is readable[BETA] and reader.unreadable == {}


# --- empirical standing inherited through lineage (beliefs-8ecbb5) ------------


def _derived_world(tmp_path, *, alpha=(), beta=(), cover=(ALPHA, BETA)):
    roots = corpora(tmp_path, {ALPHA: tuple(alpha), BETA: tuple(beta)})
    world = world_over(tmp_path, roots)
    return world, roots, publish(world, cover, hold_shipped(world))


def _audited(world, published):
    return audit_world(world, published, evidence=NO_EVIDENCE, profile=WITH_BIOLOGY)


def _findings(audit, corpus_id=ALPHA):
    return [f for f in audit.corpora[corpus_id] if f.code.startswith("eligibility")]


def _over(d1):
    import lineage_fixtures as lineage

    run = lineage.analysis("r", d1.id)
    return run, lineage.assessment_over("a", run.id, "proposition:p")


def test_world_audit_admits_cross_corpus_derived_lineage_and_reports_unmapped_ancestor_unmet(tmp_path):
    """A mapped record deleted from a present carrier refuses the open as corruption,
    so a missing ancestor or producer is one the epoch never mapped."""
    import lineage_fixtures as lineage

    d0 = _observed("d0")
    d1 = lineage.derived("d1", lineage.route("run:p1", d0.id))
    p1 = lineage.production("p1", d0.id, d1.id)
    p = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    world, _roots, published = _derived_world(tmp_path / "complete", alpha=(d1, *_over(d1)), beta=(d0, REPORT, p1, p))
    assert _findings(_audited(world, published)) == []
    for label, beta in (("no-ancestor", (REPORT, p1, p)), ("no-producer", (d0, REPORT, p))):
        world, _roots, published = _derived_world(tmp_path / label, alpha=(d1, *_over(d1)), beta=beta)
        (finding,) = _findings(_audited(world, published))
        assert (finding.severity, finding.code) == ("error", "eligibility-unmet")
        assert "lineage-incomplete" in finding.message


def test_world_audit_refuses_derived_standing_when_terminal_retrieval_report_is_in_another_corpus(tmp_path):
    """Negative arm for `reports(terminal)`: the terminal ancestor `d0` lives in
    BETA while its `retrieval` `act-report` lives only in readable corpus ALPHA."""
    import lineage_fixtures as lineage

    d0 = _observed("d0")
    d1 = lineage.derived("d1", lineage.route("run:p1", d0.id))
    p1 = lineage.production("p1", d0.id, d1.id)
    p = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    world, _roots, published = _derived_world(tmp_path, alpha=(d1, REPORT, *_over(d1)), beta=(d0, p1, p))
    audit = _audited(world, published)
    (finding,) = _findings(audit)
    assert (finding.severity, finding.code, finding.ref) == ("error", "eligibility-unmet", "assessment:a")
    assert "facet-retrieval-unresolved" in finding.message
    assert [f.code for f in audit.corpora[BETA] if f.ref == d0.id] == ["facet-retrieval-unresolved"]


def test_world_audit_reports_unresolved_for_unreadable_producer_and_refuses_a_deleted_published_producer(tmp_path):
    """An unreadable holder makes the producer absent, so standing is unresolved. A
    published producer deleted from a readable holder never reaches the judgment:
    the open refuses that carrier as corruption, not absence."""
    import lineage_fixtures as lineage
    from fixtures_cut4 import path_for

    d0 = _observed("d0")
    d1 = lineage.derived("d1", lineage.route("run:p1", d0.id))
    p1 = lineage.production("p1", d0.id, d1.id)
    p = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    world, roots, published = _derived_world(tmp_path / "absent", alpha=(d0, REPORT, d1, p, *_over(d1)), beta=(p1,))
    assert _findings(_audited(world, published)) == []
    make_absent(roots, BETA)
    (finding,) = _findings(_audited(world, published))
    assert (finding.severity, finding.code) == ("warning", "eligibility-unresolved")
    assert "run:p1" in finding.detail and BETA in finding.detail

    world, roots, published = _derived_world(tmp_path / "deleted", alpha=(d0, REPORT, d1, p, *_over(d1)), beta=(p1,))
    path_for(roots[BETA], p1.id).unlink()
    with pytest.raises(ResolutionRefused, match="the present carrier does not hold"):
        _audited(world, published)


def test_unmapped_derived_dataset_while_corpus_is_absent_is_producers_incomplete_only_when_valid(tmp_path):
    import lineage_fixtures as lineage

    p = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    q = stored.proposition_node("q", title="q", claim={"operator": "affects"})
    for ancestor, expected in ((_observed("d0"), "warning"), (_observed("d0", facet=False), "error")):
        d1 = lineage.derived("d1", lineage.route("run:p1", ancestor.id))
        p1 = lineage.production("p1", ancestor.id, d1.id)
        world, roots, published = _derived_world(tmp_path / expected, alpha=(ancestor, REPORT, p1, p), beta=(q,))
        raw_add(roots[ALPHA], d1, *_over(d1))  # drift: the epoch never mapped d1
        make_absent(roots, BETA)
        (finding,) = _findings(_audited(world, published))
        if expected == "warning":
            assert (finding.severity, finding.code) == ("warning", "eligibility-unresolved")
            assert "producers-incomplete" in finding.detail and d1.id in finding.detail
        else:
            assert (finding.severity, finding.code) == ("error", "eligibility-unmet")
            assert "no-empirical-observation-facet" in finding.message


def test_route_identitied_basis_while_corpus_is_absent_reports_retractions_incomplete(tmp_path):
    import lineage_fixtures as lineage

    d0 = _observed("d0")
    d1 = lineage.derived("d1", lineage.route("run:p1", d0.id, identity="route:1"))
    p1 = lineage.production("p1", d0.id, d1.id)
    p = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    q = stored.proposition_node("q", title="q", claim={"operator": "affects"})
    world, roots, published = _derived_world(tmp_path / "absent", alpha=(d0, REPORT, d1, p1, p, *_over(d1)), beta=(q,))
    assert _findings(_audited(world, published)) == []
    make_absent(roots, BETA)
    (finding,) = _findings(_audited(world, published))
    assert (finding.severity, finding.code) == ("warning", "eligibility-unresolved")
    assert "retractions-incomplete" in finding.detail and d1.id in finding.detail

    world, roots, published = _derived_world(
        tmp_path / "malformed", alpha=(d0, REPORT, d1, p1, p, *_over(d1)), beta=(q,)
    )
    stale = lineage.node_retraction(lineage.assessment_over("other", "run:other"), "s1")
    stale.facets[stored.RETRACTION_FACET]["rationale"] = "changed after stamping"
    raw_write(roots[ALPHA], stale)
    make_absent(roots, BETA)
    (finding,) = _findings(_audited(world, published))
    assert (finding.severity, finding.code) == ("error", "eligibility-unmet")
    assert "retraction-unreadable" in finding.message


def _unmapped_while_absent(tmp_path, *drift, observed: str):
    """ALPHA holds the acquired ancestor and its report; `drift` is written after
    publication (unmapped) with a run observing `observed`; BETA then goes absent."""
    import lineage_fixtures as lineage

    d0 = _observed("d0")
    p = stored.proposition_node("p", title="p", claim={"operator": "affects"})
    q = stored.proposition_node("q", title="q", claim={"operator": "affects"})
    world, roots, published = _derived_world(tmp_path, alpha=(d0, REPORT, p), beta=(q,))
    run = lineage.analysis("r", observed)
    raw_add(roots[ALPHA], *drift, run, lineage.assessment_over("a", run.id, "proposition:p"))
    make_absent(roots, BETA)
    return d0, world, published


def test_an_unmapped_derived_dataset_reached_by_alias_while_a_corpus_is_absent_is_producers_incomplete(tmp_path):
    """The re-entrancy guard is keyed by the canonical id, so an alias neither
    escapes it nor aborts the audit (final review C1)."""
    import lineage_fixtures as lineage

    d0 = _observed("d0")
    d1 = lineage.derived("d1", lineage.route("run:p1", d0.id))
    d1.deprecated_ids = ["dataset:old-d1"]
    d1 = stored.stamp_semantic_identity(d1)
    p1 = lineage.production("p1", d0.id, d1.id)
    _d0, world, published = _unmapped_while_absent(tmp_path / "observed", d1, p1, observed="dataset:old-d1")
    (finding,) = _findings(_audited(world, published))
    assert (finding.severity, finding.code) == ("warning", "eligibility-unresolved")
    assert "producers-incomplete" in finding.detail

    d2 = lineage.derived("d2", lineage.route("run:p2", "dataset:old-d1"))
    p2 = lineage.production("p2", "dataset:old-d1", d2.id)
    _d0, world, published = _unmapped_while_absent(tmp_path / "ancestor", d1, p1, d2, p2, observed=d2.id)
    (finding,) = _findings(_audited(world, published))
    assert (finding.severity, finding.code) == ("warning", "eligibility-unresolved")
    assert "producers-incomplete" in finding.detail


def test_unmapped_identitied_derived_dataset_reached_by_alias_while_absent_is_producers_incomplete(tmp_path):
    """Pins `_CapturedCitations.note_retractions_incomplete`'s canonical check
    (`(self._own.resolve(ref) or ref) in self._judging_incomplete`): an unmapped
    route-identitied dataset observed via an alias while a corpus is absent must
    report `producers-incomplete` rather than `retractions-incomplete` (N2)."""
    import lineage_fixtures as lineage

    d0 = _observed("d0")
    d1 = lineage.derived("d1", lineage.route("run:p1", d0.id, identity="route:1"))
    d1.deprecated_ids = ["dataset:old-d1"]
    d1 = stored.stamp_semantic_identity(d1)
    p1 = lineage.production("p1", d0.id, d1.id)
    _d0, world, published = _unmapped_while_absent(tmp_path, d1, p1, observed="dataset:old-d1")
    (finding,) = _findings(_audited(world, published))
    assert (finding.severity, finding.code) == ("warning", "eligibility-unresolved")
    assert "producers-incomplete" in finding.detail
    assert "retractions-incomplete" not in finding.detail


def test_an_unmapped_chain_is_judged_once_per_dataset_while_a_corpus_is_absent(tmp_path, monkeypatch):
    """Producer completeness is memoised per canonical id, so a drift chain costs
    one standing evaluation per link, not one per touch (final review I1)."""
    import lineage_fixtures as lineage

    import beliefs.audit as audit_module

    d0 = _observed("d0")
    chain, previous = [], d0.id
    for depth in range(1, 5):
        node = lineage.derived(f"d{depth}", lineage.route(f"run:p{depth}", previous))
        chain.extend((node, lineage.production(f"p{depth}", previous, node.id)))
        previous = node.id
    _d0, world, published = _unmapped_while_absent(tmp_path, *chain, observed=previous)
    evaluations = []
    judged = audit_module._dataset_standing_outcome

    def counting(*args, **kwargs):
        evaluations.append(args[1])
        return judged(*args, **kwargs)

    monkeypatch.setattr(audit_module, "_dataset_standing_outcome", counting)
    (finding,) = _findings(_audited(world, published))
    assert (finding.severity, finding.code) == ("warning", "eligibility-unresolved")
    assert "producers-incomplete" in finding.detail
    assert len(evaluations) == 4  # one judgment per unmapped link (5759 before the memo)
