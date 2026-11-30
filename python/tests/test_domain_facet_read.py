"""Absent-dataset reads and the read-ledger behavior."""

from __future__ import annotations

from dataclasses import replace
from unittest.mock import Mock

import pytest
from domain_facet_fixtures import BIOLOGY_CLAIM, PROPOSITION_REF, kwargs_for, over_kwargs, profile_with, seed
from domain_facet_fixtures import testing_contract as _testing_contract
from fixtures_cut3 import only_assessed_key

from beliefs.belief import Belief, Records, Refused, evaluate
from beliefs.closure import RetractionEnumeration
from beliefs.consulted import CorpusPins
from beliefs.contract import domain
from beliefs.errors import MalformedRecord
from beliefs.evaluation import evaluate_over, gather
from beliefs.facet_read import FacetRead
from beliefs.profile import compile_profile, shipped_base_contract


def test_seeded_estimand_answers_the_qualified_claim():
    from domain_facet_fixtures import CLAIM_FACET, estimand_for

    qualified = {
        **CLAIM_FACET,
        "qualifiers": {
            "testing/setting": {"quantifier": "generic", "restriction": {"sort": "testing/entity", "term": "EX:here"}}
        },
    }
    assert estimand_for(qualified).claim != estimand_for(CLAIM_FACET).claim


def _gathered(kwargs):
    return {k: v for k, v in kwargs.items() if k != "availability"}


def test_gather_reads_the_declared_facet_off_the_held_observed_dataset(tmp_path):
    profile = profile_with()
    view = seed(tmp_path)
    inputs = gather(
        view,
        PROPOSITION_REF,
        key=only_assessed_key(
            view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs_for(view, profile))))["profile"]
        ),
        observations={},
        **over_kwargs(_gathered(kwargs_for(view, profile))),
    )
    assert [row.key for row in inputs.observed_facets] == ["biology/gene-axis"]
    assert ("biology", "biology:" + profile.activated_contracts["biology"]) in inputs.consulted
    assert ("dataset", inputs.observed_facets[0].address) in inputs.read_trace


def test_records_accept_reader_rows_in_order_and_reject_other_carriers(tmp_path):
    profile = profile_with()
    first_view = seed(tmp_path / "a")
    second_view = seed(tmp_path / "b", axis="columns")
    first = gather(
        first_view,
        PROPOSITION_REF,
        key=only_assessed_key(
            first_view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs_for(first_view, profile))))["profile"]
        ),
        observations={},
        **over_kwargs(_gathered(kwargs_for(first_view, profile))),
    )
    second = gather(
        second_view,
        PROPOSITION_REF,
        key=only_assessed_key(
            second_view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs_for(second_view, profile))))["profile"]
        ),
        observations={},
        **over_kwargs(_gathered(kwargs_for(second_view, profile))),
    )
    rows = tuple(sorted(first.observed_facets + second.observed_facets, key=FacetRead.projection))
    Records(**{**first.records().__dict__, "observed_facets": rows})
    with pytest.raises(MalformedRecord, match="sorted"):
        Records(**{**first.records().__dict__, "observed_facets": tuple(reversed(rows))})
    fake = Mock(spec=FacetRead)
    fake.address, fake.key, fake.payload_digest = rows[0].address, rows[0].key, rows[0].payload_digest
    with pytest.raises(MalformedRecord, match="only the reader mints"):
        Records(**{**first.records().__dict__, "observed_facets": (fake,)})


def test_records_snapshot_the_reader_rows_from_a_caller_list(tmp_path):
    profile = profile_with()
    view = seed(tmp_path)
    inputs = gather(
        view,
        PROPOSITION_REF,
        key=only_assessed_key(
            view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs_for(view, profile))))["profile"]
        ),
        observations={},
        **over_kwargs(_gathered(kwargs_for(view, profile))),
    )
    supplied = list(inputs.observed_facets)
    records = Records(**{**inputs.records().__dict__, "observed_facets": supplied})  # type: ignore[arg-type]
    supplied.append(Mock(spec=FacetRead))
    assert records.observed_facets == inputs.observed_facets


def test_gather_and_evaluate_agree_on_the_consulted_set(tmp_path):
    profile = profile_with()
    view = seed(tmp_path)
    kwargs = kwargs_for(view, profile)
    inputs = gather(
        view,
        PROPOSITION_REF,
        key=only_assessed_key(view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs)))["profile"]),
        observations={},
        **over_kwargs(_gathered(kwargs)),
    )
    belief = evaluate_over(view, PROPOSITION_REF, **over_kwargs(kwargs))
    assert isinstance(belief, Belief)
    assert inputs.closure().digest() == belief.belief_input_digest
    assert "biology" in dict(inputs.consulted)


def test_an_absent_observed_dataset_is_absent_from_gather(tmp_path):
    """An absent-dataset read: a
    corpus-local read of an input the corpus does not hold refuses, never drops it."""
    from beliefs.errors import InputOutsideCorpus

    profile = profile_with()
    view = seed(tmp_path, observes_missing=True)
    with pytest.raises(InputOutsideCorpus) as refused:
        gather(
            view,
            PROPOSITION_REF,
            key=only_assessed_key(
                view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs_for(view, profile))))["profile"]
            ),
            observations={},
            **over_kwargs(_gathered(kwargs_for(view, profile))),
        )
    assert refused.value.run == "run:run-a" and refused.value.inputs == ("dataset:d-missing",)
    answer = evaluate_over(view, PROPOSITION_REF, **over_kwargs(kwargs_for(view, profile)))
    assert isinstance(answer, Refused) and answer.reason.startswith("input-outside-corpus:")


def test_an_assessment_whose_run_the_corpus_does_not_hold_refuses(tmp_path):
    """The same applies to the run itself:
    a corpus-local read of an assessment whose run the corpus does not hold refuses
    `input-outside-corpus`, naming the run, instead of failing on the missing run."""
    from domain_facet_fixtures import LOCAL_CORPUS_ID, seed_nodes
    from fixtures_cut4 import raw_write, reopen
    from profiles import pins_for

    from beliefs import stored
    from beliefs.errors import InputOutsideCorpus
    from beliefs.world import registry

    profile = profile_with()
    root = tmp_path / "c"
    root.mkdir()
    (root / "corpus.yaml").write_bytes(
        registry.manifest_bytes(registry.CorpusManifest(2, LOCAL_CORPUS_ID, pins_for(profile)))
    )
    nodes = seed_nodes()
    for node in nodes:
        if node.id != "run:run-a":
            raw_write(root, node)
    view = reopen(root)
    assert not view.holds("run:run-a")
    with pytest.raises(InputOutsideCorpus) as refused:
        gather(
            view,
            PROPOSITION_REF,
            key=only_assessed_key(
                view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs_for(view, profile))))["profile"]
            ),
            observations={},
            **over_kwargs(_gathered(kwargs_for(view, profile))),
        )
    assert refused.value.run == "run:run-a" and refused.value.inputs == ("run:run-a",)
    over_run_a = next(n for n in nodes if n.kind == "assessment" and stored.assessment_reference(n).run == "run-a")
    assert refused.value.assessment == stored.assessment_value(over_run_a, profile=profile).identity()
    answer = evaluate_over(view, PROPOSITION_REF, **over_kwargs(kwargs_for(view, profile)))
    assert isinstance(answer, Refused) and answer.reason.startswith("input-outside-corpus:")
    assert "run:run-a" in answer.reason


def test_the_member_is_present_and_empty_when_nothing_was_read(tmp_path):
    profile = profile_with()
    view = seed(tmp_path, axis=None)
    inputs = gather(
        view,
        PROPOSITION_REF,
        key=only_assessed_key(
            view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs_for(view, profile))))["profile"]
        ),
        observations={},
        **over_kwargs(_gathered(kwargs_for(view, profile))),
    )
    assert inputs.closure().projection["observed_facets"] == []
    assert "biology" not in dict(inputs.consulted)


def test_a_payload_byte_change_moves_the_digest(tmp_path):
    profile = profile_with()
    rows_view = seed(tmp_path / "rows")
    columns_view = seed(tmp_path / "columns", axis="columns")
    rows = evaluate_over(rows_view, PROPOSITION_REF, **over_kwargs(kwargs_for(rows_view, profile)))
    columns = evaluate_over(columns_view, PROPOSITION_REF, **over_kwargs(kwargs_for(columns_view, profile)))
    assert isinstance(rows, Belief) and isinstance(columns, Belief)
    assert rows.value == columns.value
    assert rows.belief_input_digest != columns.belief_input_digest


def test_a_malformed_payload_refuses_the_derivation_through_evaluate_over(tmp_path):
    profile = profile_with()
    view = seed(tmp_path, axis="")
    result = evaluate_over(view, PROPOSITION_REF, **over_kwargs(kwargs_for(view, profile)))
    assert isinstance(result, Refused) and result.reason.startswith("facet-payload-refused:")


def test_evaluate_over_refuses_a_pin_mismatch_before_evaluate_runs(tmp_path):
    profile = profile_with()
    view = seed(tmp_path)
    kwargs = kwargs_for(view, profile)
    pin = kwargs["context"].pins["c1"]
    wrong = CorpusPins(
        science_contract=pin.science_contract,
        domains={**pin.domains, "biology": "biology:" + "9" * 64},
    )
    result = evaluate_over(
        view, PROPOSITION_REF, **over_kwargs({**kwargs, "context": replace(kwargs["context"], pins={"c1": wrong})})
    )
    assert isinstance(result, Refused) and result.reason.startswith("profile-pin-mismatch: biology")


def test_old_facet_receipts_refuse_under_a_new_profile_identity(tmp_path):
    from profiles import FIXTURE, load_document

    loose = profile_with()
    view = seed(tmp_path)
    loose_kwargs = kwargs_for(view, loose)
    inputs = gather(
        view,
        PROPOSITION_REF,
        key=only_assessed_key(view, PROPOSITION_REF, profile=(over_kwargs(_gathered(loose_kwargs)))["profile"]),
        observations={},
        **over_kwargs(_gathered(loose_kwargs)),
    )

    document = load_document(FIXTURE, source=str(FIXTURE))
    assert isinstance(document, dict)
    document["facets"]["gene-axis"]["fields"]["namespace"] = {"type": "string", "required": True}
    strict_contract = domain.parse_domain_contract(
        document, source="<strict>", base=shipped_base_contract(), predecessor=None
    )
    strict = compile_profile(shipped_base_contract(), [_testing_contract(), strict_contract])
    strict_kwargs = kwargs_for(view, strict)
    fresh = evaluate_over(view, PROPOSITION_REF, **over_kwargs(strict_kwargs))
    stale = evaluate(
        key=inputs.key,
        dependencies=inputs.dependencies,
        proposition=PROPOSITION_REF,
        records=inputs.records(),
        availability=loose_kwargs["availability"],
        context=strict_kwargs["context"],
        retractions=RetractionEnumeration(found=(), coverage=("c1",)),
        binding=strict_kwargs["binding"],
        profile=strict,
    )
    assert isinstance(fresh, Refused) and fresh.reason.startswith("facet-payload-refused:")
    assert isinstance(stale, Refused) and stale.reason == "facet-read-profile-mismatch: biology"


# --- the facet case, isolated ------------------------


def _belief(view, profile):
    result = evaluate_over(view, PROPOSITION_REF, **over_kwargs(kwargs_for(view, profile)))
    assert isinstance(result, Belief), result
    return result


def test_isolated_case_biology_enters_through_the_ledger_alone(tmp_path):
    """The claim is at `testing/affects` over `testing` sorts; nothing in its
    schema reaches `biology`. With the facet read, biology is consulted; with
    the facet absent, it is not."""
    profile = profile_with()
    with_view = seed(tmp_path / "with")
    without_view = seed(tmp_path / "without", axis=None)
    with_facet = gather(
        with_view,
        PROPOSITION_REF,
        key=only_assessed_key(
            with_view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs_for(with_view, profile))))["profile"]
        ),
        observations={},
        **over_kwargs(_gathered(kwargs_for(with_view, profile))),
    )
    without = gather(
        without_view,
        PROPOSITION_REF,
        key=only_assessed_key(
            without_view,
            PROPOSITION_REF,
            profile=(over_kwargs(_gathered(kwargs_for(without_view, profile))))["profile"],
        ),
        observations={},
        **over_kwargs(_gathered(kwargs_for(without_view, profile))),
    )
    assert with_facet.claim is not None and with_facet.claim.operator == "testing/affects"
    assert "biology" in dict(with_facet.consulted)
    assert "biology" not in dict(without.consulted)


def test_isolated_case_a_biology_bump_moves_the_digest(tmp_path):
    view = seed(tmp_path)
    before = _belief(view, profile_with("fixture"))
    after = _belief(view, profile_with("fixture, bumped"))
    assert before.value == after.value
    assert before.belief_input_digest != after.belief_input_digest


def test_isolated_case_an_unrelated_bump_leaves_it(tmp_path):
    view = seed(tmp_path)
    before = _belief(view, profile_with("fixture", unrelated="v1"))
    after = _belief(view, profile_with("fixture", unrelated="v2"))
    assert before.belief_input_digest == after.belief_input_digest


def test_isolated_case_holds_with_no_claim_record(tmp_path):
    """A proposition with no claim consults the base — plus biology through
    the facet, plus testing through the matched assessments' estimand (which
    is unconditional on the claim schema). The
    assessments name a proposition the corpus does not hold, as
    `test_evaluation.claimless_fixture` does."""
    absent = "proposition:never-stored"
    profile = profile_with()
    view = seed(tmp_path, proposition=absent)
    inputs = gather(
        view,
        absent,
        key=only_assessed_key(view, absent, profile=(over_kwargs(_gathered(kwargs_for(view, profile))))["profile"]),
        observations={},
        **over_kwargs(_gathered(kwargs_for(view, profile))),
    )
    assert inputs.claim is None
    assert set(dict(inputs.consulted)) == {"science", "biology", "testing"}


# --- the dogfood shape: biology by both routes ----------------


def test_dogfood_shape_reaches_biology_by_both_routes(tmp_path):
    """A claim at `biology/affects` (the fixture's operator) whose sorts are
    biology's, over the same facet-bearing dataset: dropping either route
    leaves biology consulted, which is why this case is the measurement and
    the isolated case is the proof."""
    profile = profile_with()
    view = seed(tmp_path, claim=BIOLOGY_CLAIM)
    inputs = gather(
        view,
        PROPOSITION_REF,
        key=only_assessed_key(
            view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs_for(view, profile))))["profile"]
        ),
        observations={},
        **over_kwargs(_gathered(kwargs_for(view, profile))),
    )
    assert inputs.claim is not None and inputs.claim.operator == "biology/affects"
    assert "biology" in dict(inputs.consulted)
    assert [row.key for row in inputs.observed_facets] == ["biology/gene-axis"]


def test_dogfood_biology_bump_moves_the_digest(tmp_path):
    view = seed(tmp_path, claim=BIOLOGY_CLAIM)
    before = _belief(view, profile_with("fixture"))
    after = _belief(view, profile_with("editorial"))
    assert before.value == after.value and before.belief_input_digest != after.belief_input_digest


def test_dogfood_unrelated_bump_leaves_the_digest(tmp_path):
    view = seed(tmp_path, claim=BIOLOGY_CLAIM)
    before = _belief(view, profile_with(unrelated="v1"))
    after = _belief(view, profile_with(unrelated="v2"))
    assert before.belief_input_digest == after.belief_input_digest


def test_dogfood_payload_change_moves_the_digest(tmp_path):
    rows = _belief(seed(tmp_path / "rows", claim=BIOLOGY_CLAIM), profile_with())
    columns = _belief(seed(tmp_path / "columns", axis="columns", claim=BIOLOGY_CLAIM), profile_with())
    assert rows.value == columns.value and rows.belief_input_digest != columns.belief_input_digest


# --- the added case --------------------------------------------


def test_an_editorial_bump_of_a_foreign_sorts_contract_leaves_claim_identity_and_moves_the_digest(tmp_path):
    """The claim is at `testing/affects`, admitted only by `crossing`'s
    instantiation `affects-local-entity`; no domain facet is in the closure
    (`axis=None`), and the bumped contract is `testing`, reached **through the
    claim** by its template and its `cause` role's sort.

    The end-to-end consulted set does not isolate that route: the fixture's
    assessments carry a typed estimand built for this claim, whose declaration
    is `crossing`'s but whose referent sorts are `testing`'s, so `testing` is
    consulted twice over and a walk that lost the claim's sort collection would
    still reach it (an earlier version scored vacuous on exactly that). The
    claim route is therefore measured on its own below, with no estimand
    supplied — which is what this test asserts.
    """
    from domain_facet_fixtures import CROSSING_CLAIM
    from profiles import pins_for

    from beliefs.consulted import consulted_contracts
    from beliefs.projection import claim_identity

    view = seed(tmp_path, axis=None, claim=CROSSING_CLAIM)
    before = profile_with(crossing=True)
    after = profile_with(crossing=True, testing_description="editorial")
    one = evaluate_over(view, PROPOSITION_REF, **over_kwargs(kwargs_for(view, before)))
    two = evaluate_over(view, PROPOSITION_REF, **over_kwargs(kwargs_for(view, after)))
    assert isinstance(one, Belief) and isinstance(two, Belief)
    inputs_one = gather(
        view,
        PROPOSITION_REF,
        key=only_assessed_key(
            view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs_for(view, before))))["profile"]
        ),
        observations={},
        **over_kwargs(_gathered(kwargs_for(view, before))),
    )
    inputs_two = gather(
        view,
        PROPOSITION_REF,
        key=only_assessed_key(
            view, PROPOSITION_REF, profile=(over_kwargs(_gathered(kwargs_for(view, after))))["profile"]
        ),
        observations={},
        **over_kwargs(_gathered(kwargs_for(view, after))),
    )
    assert inputs_one.observed_facets == () and inputs_one.claim is not None and inputs_two.claim is not None
    assert claim_identity(inputs_one.claim) == claim_identity(inputs_two.claim)
    assert "testing" in dict(inputs_one.consulted)
    claim_only = consulted_contracts(
        claims={PROPOSITION_REF: inputs_one.claim},
        profile=before,
        node_corpus={},
        pins={"c1": pins_for(before)},
        closure_nodes=(),
    )
    assert "testing" in dict(claim_only)  # the claim's own route, with no estimand to cover for it
    assert one.value == two.value and one.belief_input_digest != two.belief_input_digest
