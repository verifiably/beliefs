"""The pair rule: overlap evidence adds edges to ancestry and never removes one."""

from itertools import chain, combinations, permutations
from typing import Any

import pytest
from test_lineage import route

from beliefs.dataset_overlap import UNIT_BASES, UNRESOLVED_BASIS, DatasetOverlap, dataset_overlap
from beliefs.errors import MalformedRecord
from beliefs.lineage import Basis, LineageSnapshot, certify, retire, walk_pair
from beliefs.overlap import (
    AssessmentPair,
    CheckedRow,
    OverlapDecision,
    OverlapInputs,
    OverlapRow,
    assessment_pairs,
    check_overlap_inputs,
    decide,
    overlap_search,
)


def addr(n: int) -> str:
    return "dataset:sha256:" + format(n, "064x")


A, B, C, D, E = (addr(n) for n in range(1, 6))
D1, D2 = addr(11), addr(12)
EVIDENCE = {"locator": "report:array-comparison", "sha256": "a" * 64, "span": "rows", "method": "identity-group/v1"}


def assertion(
    left: str, right: str, relation: str = "shared", unit: str = "measurement", **extra: Any
) -> DatasetOverlap:
    basis = UNRESOLVED_BASIS if relation == "unknown" else UNIT_BASES[unit]
    evidence = {**EVIDENCE, **extra}
    return dataset_overlap(
        left=left,
        right=right,
        unit=unit,
        relation=relation,
        basis=basis,
        evidence=evidence,
        recorded_by="curator:mm",
    )


def checked(value: DatasetOverlap, status: str = "active") -> CheckedRow:
    return CheckedRow(assertion=value, accepted_holders=("corpus:one",), retractions=(), status=status)


def single(dataset: str, ancestor: str, identity: str | None = None) -> Basis:
    return Basis(tag="single", routes=(route(dataset, ancestor, identity=identity),))


def snapshot(roots: tuple[str, ...], bases: dict[str, Basis] | None = None) -> LineageSnapshot:
    return LineageSnapshot(roots=roots, bases=bases or {}, producers={})


def decision(
    snap: LineageSnapshot, roots: dict[str, tuple[str, ...]], rows: list[CheckedRow], standing: str = "empirical"
) -> OverlapDecision:
    return decide(assessment_pairs(snap, roots), rows, standing=standing)


INDEPENDENT = (snapshot((A, B)), {"a1": (A,), "a2": (B,)})
SHARED = (snapshot((D1, D2), {D1: single(D1, A), D2: single(D2, A)}), {"a1": (D1,), "a2": (D2,)})
NOT_CERTIFIED = (
    snapshot((D1, B), {D1: Basis(tag="single", routes=(route(D1, "gone", resolved=False),))}),
    {"a1": (D1,), "a2": (B,)},
)


class TestThePairWalk:
    @pytest.mark.parametrize("case", [INDEPENDENT, SHARED, NOT_CERTIFIED])
    def test_the_walk_returns_certify_unchanged_and_both_inspected_sets(self, case):
        snap, roots = case
        walk = walk_pair(snap, roots["a1"], roots["a2"])
        assert walk.certification == certify(snap, roots["a1"], roots["a2"])
        assert roots["a1"][0] in walk.inspected_a and roots["a2"][0] in walk.inspected_b

    def test_inspected_sets_hold_the_root_and_its_reached_ancestors(self):
        snap, roots = SHARED
        walk = walk_pair(snap, roots["a1"], roots["a2"])
        assert walk.inspected_a == frozenset({D1, A})
        assert walk.inspected_b == frozenset({D2, A})

    def test_the_walk_stops_at_a_conflict_tag(self):
        conflict = Basis(
            tag="conflict", routes=tuple(sorted((route(D1, A), route(D1, C)), key=lambda r: r.stored_ancestor))
        )
        walk = walk_pair(snapshot((D1, B), {D1: conflict}), (D1,), (B,))
        assert walk.inspected_a == frozenset({D1})
        assert walk.certification.findings == ("lineage-divergent",)


class TestTheSearch:
    def test_the_cross_product_excludes_equal_endpoints_and_is_sorted_and_distinct(self):
        snap = snapshot((A, B, C))
        pairs = assessment_pairs(snap, {"a1": (A, B), "a2": (B, C), "a3": (C,)})
        assert overlap_search(pairs, standing="empirical") == ((A, B), (A, C), (B, C))

    def test_ancestors_are_searched(self):
        snap, roots = SHARED
        search = overlap_search(assessment_pairs(snap, roots), standing="empirical")
        assert search == ((A, D1), (A, D2), (D1, D2))  # the shared ancestor A pairs with neither itself
        assert all(left < right for left, right in search)

    def test_a_model_key_searches_nothing_even_when_a_file_digest_shares_a_dataset_hex(self):
        hex_a = A.removeprefix("dataset:sha256:")
        snap = snapshot(())
        roots = {"a1": ("procedure:m1", "sha256:" + hex_a), "a2": ("procedure:m2", B)}
        assert overlap_search(assessment_pairs(snap, roots), standing="model") == ()
        assert overlap_search(assessment_pairs(snap, roots), standing="empirical") == ()  # not even for its prefix

    def test_a_model_key_searches_nothing_even_through_dataset_roots(self):
        # Standing is part of the key: the rule is the key's, not a property of
        # which strings happen to reach the walk.
        pairs = assessment_pairs(snapshot((A, B)), {"a1": (A,), "a2": (B,)})
        assert overlap_search(pairs, standing="model") == ()
        result = decide(pairs, [checked(assertion(A, B))], standing="model")
        assert (result.edges, result.pairs) == ((), ())
        assert overlap_search(pairs, standing="empirical") == ((A, B),)

    def test_a_calibrated_key_matches_only_through_its_calibration_datasets(self):
        hex_a = A.removeprefix("dataset:sha256:")
        roots = {"a1": ("procedure:m1", "sha256:" + hex_a, C), "a2": ("procedure:m2", D)}
        pairs = assessment_pairs(snapshot((C, D)), roots)
        assert overlap_search(pairs, standing="calibrated-model") == ((C, D),)
        result = decide(pairs, [checked(assertion(A, D)), checked(assertion(C, D))], standing="calibrated-model")
        assert [v.row.id for v in result.pairs[0].rows] == [assertion(C, D).id]

    def test_the_search_ignores_vertex_order(self):
        snap = snapshot((A, B, C))
        roots = [("a1", (A,)), ("a2", (B,)), ("a3", (C,))]
        searches = {
            overlap_search(assessment_pairs(snap, dict(order)), standing="empirical") for order in permutations(roots)
        }
        assert searches == {((A, B), (A, C), (B, C))}

    def test_an_unknown_standing_is_refused(self):
        with pytest.raises(MalformedRecord, match="standing"):
            overlap_search(assessment_pairs(*INDEPENDENT), standing="empirical-ish")


class TestTheTable:
    def test_without_rows_the_lineage_answer_stands(self):
        result = decision(*INDEPENDENT, [])
        assert result.edges == ()
        assert result.pairs == ()

    @pytest.mark.parametrize("relation", ["shared", "left-in-right", "right-in-left"])
    def test_an_active_positive_adds_the_edge_and_cites_its_witness(self, relation):
        row = checked(assertion(A, B, relation))
        result = decision(*INDEPENDENT, [row])
        assert result.edges == (("a1", "a2"),)
        (pair,) = result.pairs
        assert (pair.certification.state, pair.state, pair.conflict) == ("independent", "shared-source", False)
        assert pair.witnesses == (row.id,)

    def test_both_inclusions_are_compatible_equality(self):
        rows = [checked(assertion(A, B, "left-in-right")), checked(assertion(A, B, "right-in-left"))]
        (pair,) = decision(*INDEPENDENT, rows).pairs
        assert (pair.state, pair.conflict) == ("shared-source", False)
        assert pair.witnesses == tuple(sorted(r.id for r in rows))

    @pytest.mark.parametrize("relation", ["unknown", "disjoint"])
    def test_unknown_and_disjoint_alone_add_nothing_but_are_explained(self, relation):
        row = checked(assertion(A, B, relation))
        result = decision(*INDEPENDENT, [row])
        assert result.edges == ()
        (pair,) = result.pairs
        assert (pair.state, pair.conflict, pair.witnesses) == ("independent", False, ())
        assert [(v.row.id, v.conflict) for v in pair.rows] == [(row.id, False)]

    def test_a_withdrawn_positive_adds_nothing_but_is_explained(self):
        row = checked(assertion(A, B), status="withdrawn")
        result = decision(*INDEPENDENT, [row])
        assert result.edges == ()
        assert [v.row.status for v in result.pairs[0].rows] == ["withdrawn"]

    def test_a_conflict_withholds_independence_and_flags_exactly_its_active_rows(self):
        shared, disjoint = checked(assertion(A, B)), checked(assertion(A, B, "disjoint"))
        unknown = checked(assertion(A, B, "unknown"))
        withdrawn = checked(assertion(A, B, span="other rows"), status="withdrawn")
        result = decision(*INDEPENDENT, [shared, disjoint, unknown, withdrawn])
        assert result.edges == (("a1", "a2"),)
        (pair,) = result.pairs
        assert (pair.state, pair.conflict, pair.witnesses) == ("not-certified", True, ())
        assert pair.certification.findings == ()  # the conflict is the overlap's, not a lineage finding
        flags = {v.row.id: v.conflict for v in pair.rows}
        assert flags == {shared.id: True, disjoint.id: True, unknown.id: False, withdrawn.id: False}
        assert [v.row.id for v in pair.rows] == sorted(flags)

    def test_a_disjoint_file_and_a_shared_participant_are_compatible(self):
        rows = [checked(assertion(A, B, "disjoint", unit="file")), checked(assertion(A, B, unit="participant"))]
        (pair,) = decision(*INDEPENDENT, rows).pairs
        assert (pair.state, pair.conflict) == ("shared-source", False)

    def test_a_conflict_beside_a_clean_positive_reports_both(self):
        conflict = [checked(assertion(A, B)), checked(assertion(A, B, "disjoint"))]
        clean = checked(assertion(A, B, unit="file"))
        (pair,) = decision(*INDEPENDENT, [*conflict, clean]).pairs
        assert (pair.state, pair.conflict, pair.witnesses) == ("shared-source", True, (clean.id,))
        assert {v.row.id for v in pair.rows if v.conflict} == {r.id for r in conflict}

    def test_a_withdrawn_disjoint_leaves_no_conflict(self):
        rows = [checked(assertion(A, B)), checked(assertion(A, B, "disjoint"), status="withdrawn")]
        (pair,) = decision(*INDEPENDENT, rows).pairs
        assert (pair.state, pair.conflict) == ("shared-source", False)

    @pytest.mark.parametrize("relation", ["disjoint", "shared", "unknown"])
    def test_common_ancestry_decides_first_and_rows_are_still_reported(self, relation):
        snap, roots = SHARED
        row = checked(assertion(D1, D2, relation))
        result = decision(snap, roots, [row])
        assert result.edges == (("a1", "a2"),)
        (pair,) = result.pairs
        assert (pair.certification.state, pair.state) == ("shared-source", "shared-source")

    def test_a_lineage_finding_decides_first_and_keeps_every_finding(self):
        snap, roots = NOT_CERTIFIED
        row = checked(assertion(D1, B))
        (pair,) = decision(snap, roots, [row]).pairs
        assert (pair.state, pair.certification.findings) == ("not-certified", ("lineage-incomplete",))
        assert pair.witnesses == (row.id,)

    def test_no_roots_is_not_certified_with_or_without_evidence(self):
        result = decision(snapshot((B,)), {"a1": (), "a2": (B,)}, [checked(assertion(A, B))])
        assert result.edges == (("a1", "a2"),)
        assert result.pairs == ()  # nothing on the empty side can match

    def test_a_cycle_keeps_its_finding(self):
        cycle = snapshot((D1, B), {D1: single(D1, D2), D2: single(D2, D1)})
        (pair,) = decision(cycle, {"a1": (D1,), "a2": (B,)}, [checked(assertion(D2, B))]).pairs
        assert pair.state == "not-certified"
        assert "lineage-incomplete" in pair.certification.findings


class TestNoTraversal:
    def test_two_hops_imply_nothing(self):
        rows = [checked(assertion(A, B)), checked(assertion(B, C))]
        result = decision(snapshot((A, C)), {"a1": (A,), "a2": (C,)}, rows)
        assert (result.edges, result.pairs) == ((), ())

    def test_descendants_inherit_an_edge_through_their_ancestors(self):
        snap = snapshot((D1, D2), {D1: single(D1, A), D2: single(D2, B)})
        result = decision(snap, {"a1": (D1,), "a2": (D2,)}, [checked(assertion(A, B))])
        assert result.edges == (("a1", "a2"),)
        assert result.pairs[0].certification.state == "independent"

    def test_no_match_through_a_retired_only_path(self):
        routes = tuple(
            sorted((route(D1, A, identity="r-a"), route(D1, C, identity="r-c")), key=lambda r: r.stored_ancestor)
        )
        snap = retire(snapshot((D1, B), {D1: Basis(tag="conflict", routes=routes)}), {D1: ("r-a",)})
        result = decision(snap, {"a1": (D1,), "a2": (B,)}, [checked(assertion(A, B))])
        assert (result.edges, result.pairs) == ((), ())
        live = snapshot((D1, B), {D1: single(D1, A)})
        assert decision(live, {"a1": (D1,), "a2": (B,)}, [checked(assertion(A, B))]).edges == (("a1", "a2"),)


POOL = (
    checked(assertion(A, B)),
    checked(assertion(A, B, "disjoint")),
    checked(assertion(A, C, "unknown")),
    checked(assertion(B, C, "left-in-right")),
    checked(assertion(A, C), status="withdrawn"),
    checked(assertion(B, C, "disjoint", unit="file")),
)
THREE = [
    (snapshot((A, B, C)), {"a1": (A,), "a2": (B,), "a3": (C,)}),
    (snapshot((D1, B, C), {D1: single(D1, B)}), {"a1": (D1,), "a2": (B,), "a3": (C,)}),
]


def subsets(pool: tuple[CheckedRow, ...]) -> list[tuple[CheckedRow, ...]]:
    return list(chain.from_iterable(combinations(pool, n) for n in range(len(pool) + 1)))


def crosses(r: CheckedRow, p: AssessmentPair) -> bool:
    left, right, a, b = r.assertion.left, r.assertion.right, p.walk.inspected_a, p.walk.inspected_b
    return (left in a and right in b) or (left in b and right in a)


class TestEdgeUnion:
    @pytest.mark.parametrize("case", THREE)
    def test_new_edges_are_old_edges_and_pairs_with_an_active_positive(self, case):
        snap, roots = case
        pairs = assessment_pairs(snap, roots)
        old = {(p.a, p.b) for p in pairs if p.walk.certification.state != "independent"}
        for rows in subsets(POOL):
            positive = {
                (p.a, p.b)
                for p in pairs
                for r in rows
                if r.status == "active" and r.assertion.positive and crosses(r, p)
            }
            assert set(decide(pairs, rows, standing="empirical").edges) == old | positive

    @pytest.mark.parametrize("case", THREE)
    def test_adding_an_assertion_never_removes_an_edge(self, case):
        snap, roots = case
        pairs = assessment_pairs(snap, roots)
        edges = {rows: set(decide(pairs, rows, standing="empirical").edges) for rows in subsets(POOL)}
        for smaller, larger in combinations(edges, 2):
            if set(smaller) <= set(larger):
                assert edges[smaller] <= edges[larger]

    def test_input_order_never_changes_the_decision(self):
        snap, roots = THREE[0]
        rows = list(POOL)
        expected = decide(assessment_pairs(snap, roots), rows, standing="empirical")
        for order in permutations(roots.items()):
            for shuffled in (rows[::-1], rows[2:] + rows[:2]):
                assert decide(assessment_pairs(snap, dict(order)), shuffled, standing="empirical") == expected


def row(
    value: DatasetOverlap, *, holders: tuple[str, ...] = ("corpus:one",), retractions: tuple[str, ...] = ()
) -> OverlapRow:
    return OverlapRow(id=value.id, facet=value.facet(), accepted_holders=holders, retractions=retractions)


SEARCH = ((A, B), (A, C), (B, C))
SHARED_AB = assertion(A, B)
UNKNOWN_AC = assertion(A, C, "unknown")


def inputs(**changes: Any) -> OverlapInputs:
    base: dict[str, Any] = {
        "searched": SEARCH,
        "rows": tuple(sorted((row(SHARED_AB), row(UNKNOWN_AC)), key=lambda r: r.id)),
        "endpoint_holders": {A: ("corpus:one",), B: ("corpus:one", "corpus:two"), C: ("corpus:two",)},
    }
    base.update(changes)
    return OverlapInputs(**base)


class TestStep7aChecks:
    @pytest.mark.parametrize("upheld", [False, True])
    def test_direct_retraction_has_a_single_target(self, upheld):
        first = row(SHARED_AB, retractions=("r1",))
        second = assertion(A, B, span="other")
        resolutions = {"r1": upheld, "r2": True}

        def check(ref):
            rows = sorted((first, row(second, retractions=(ref,))), key=lambda r: r.id)
            supplied = inputs(rows=tuple(rows), endpoint_holders={A: ("c1",), B: ("c1",)})
            return {r.id: r.status for r in check_overlap_inputs(supplied, searched=SEARCH, upheld=resolutions)}

        assert check("r2") == {first.id: "withdrawn" if upheld else "active", second.id: "withdrawn"}
        with pytest.raises(MalformedRecord, match="^malformed-overlap-input: .*direct retraction r1"):
            check("r1")

    def test_surrogate_in_a_comparison_is_a_malformed_input(self):
        facet = {**SHARED_AB.facet(), "evidence": {**EVIDENCE, "span": "\ud800"}}
        broken = OverlapRow(SHARED_AB.id, facet, ("c1",), ())
        with pytest.raises(MalformedRecord, match="^malformed-overlap-input: .*evidence.span"):
            check_overlap_inputs(inputs(rows=(broken,)), searched=SEARCH, upheld={})

    def test_well_formed_evidence_checks_and_derives_status(self):
        rows = check_overlap_inputs(inputs(), searched=SEARCH, upheld={})
        assert [(r.id, r.status) for r in rows] == sorted([(SHARED_AB.id, "active"), (UNKNOWN_AC.id, "active")])

    def test_any_upheld_direct_retraction_withdraws_and_an_overturned_one_does_not(self):
        supplied = inputs(
            rows=(row(SHARED_AB, retractions=("retraction:1", "retraction:2")),),
            endpoint_holders={A: ("corpus:one",), B: ("corpus:one",)},
        )
        upheld = {"retraction:1": False, "retraction:2": True}
        assert check_overlap_inputs(supplied, searched=SEARCH, upheld=upheld)[0].status == "withdrawn"
        overturned = {"retraction:1": False, "retraction:2": False}
        assert check_overlap_inputs(supplied, searched=SEARCH, upheld=overturned)[0].status == "active"

    def test_an_empty_capture_is_explicit_and_checks(self):
        empty = OverlapInputs(searched=(), rows=(), endpoint_holders={})
        assert check_overlap_inputs(empty, searched=(), upheld={}) == ()
        with pytest.raises(MalformedRecord, match="missing pair"):
            check_overlap_inputs(empty, searched=((A, B),), upheld={})

    @pytest.mark.parametrize(
        "searched,message",
        [
            (((A, B), (A, C)), "missing pair"),
            ((*SEARCH, (C, D)), "outside the search"),
            (((A, C), (A, B), (B, C)), "ascending order"),
            (((A, B), (A, B), (A, C), (B, C)), "ascending order"),
            ("not a search", "dataset pairs"),
        ],
    )
    def test_the_supplied_search_must_equal_the_derived_one(self, searched, message):
        with pytest.raises(MalformedRecord, match=f"^malformed-overlap-input: searched: .*{message}"):
            check_overlap_inputs(inputs(searched=searched), searched=SEARCH, upheld={})

    def test_duplicate_or_unsorted_rows_are_refused(self):
        twice = (row(SHARED_AB), row(SHARED_AB))
        with pytest.raises(MalformedRecord, match="sorted by id without repeats"):
            check_overlap_inputs(inputs(rows=twice), searched=SEARCH, upheld={})
        backwards = tuple(sorted((row(SHARED_AB), row(UNKNOWN_AC)), key=lambda r: r.id, reverse=True))
        with pytest.raises(MalformedRecord, match="sorted by id without repeats"):
            check_overlap_inputs(inputs(rows=backwards), searched=SEARCH, upheld={})

    def test_a_row_outside_the_search_is_refused(self):
        stray = assertion(C, D)
        supplied = inputs(rows=(row(stray),), endpoint_holders={C: ("corpus:one",), D: ("corpus:one",)})
        with pytest.raises(MalformedRecord, match="matches no searched dataset pair"):
            check_overlap_inputs(supplied, searched=SEARCH, upheld={})

    def test_an_invalid_facet_or_a_wrong_id_is_refused_naming_the_row(self):
        broken = OverlapRow(
            id=SHARED_AB.id,
            facet={**SHARED_AB.facet(), "basis": "byte-identity"},
            accepted_holders=("corpus:one",),
            retractions=(),
        )
        supplied = inputs(rows=(broken,), endpoint_holders={A: ("corpus:one",), B: ("corpus:one",)})
        with pytest.raises(MalformedRecord, match=f"^malformed-overlap-input: {SHARED_AB.id}: dataset-overlap: basis"):
            check_overlap_inputs(supplied, searched=SEARCH, upheld={})
        renamed = OverlapRow(
            id=UNKNOWN_AC.id, facet=SHARED_AB.facet(), accepted_holders=("corpus:one",), retractions=()
        )
        supplied = inputs(rows=(renamed,), endpoint_holders={A: ("corpus:one",), B: ("corpus:one",)})
        with pytest.raises(MalformedRecord, match="the facet's id is"):
            check_overlap_inputs(supplied, searched=SEARCH, upheld={})

    def test_a_reversed_stored_facet_is_refused(self):
        reversed_facet = {**SHARED_AB.facet(), "left": B, "right": A}
        bad = OverlapRow(id=SHARED_AB.id, facet=reversed_facet, accepted_holders=("corpus:one",), retractions=())
        supplied = inputs(rows=(bad,), endpoint_holders={A: ("corpus:one",), B: ("corpus:one",)})
        with pytest.raises(MalformedRecord, match="ascending byte order"):
            check_overlap_inputs(supplied, searched=SEARCH, upheld={})

    def test_a_missing_retraction_resolution_is_refused(self):
        supplied = inputs(
            rows=(row(SHARED_AB, retractions=("retraction:1",)),),
            endpoint_holders={A: ("corpus:one",), B: ("corpus:one",)},
        )
        with pytest.raises(MalformedRecord, match="no resolution"):
            check_overlap_inputs(supplied, searched=SEARCH, upheld={})

    @pytest.mark.parametrize(
        "holders,message",
        [((), "is empty"), (("corpus:two", "corpus:one"), "sorted and distinct"), (("",), "non-empty")],
    )
    def test_accepted_holders_are_non_empty_sorted_and_distinct(self, holders, message):
        supplied = inputs(
            rows=(row(SHARED_AB, holders=holders),), endpoint_holders={A: ("corpus:one",), B: ("corpus:one",)}
        )
        with pytest.raises(MalformedRecord, match=message):
            check_overlap_inputs(supplied, searched=SEARCH, upheld={})

    def test_endpoint_holders_name_exactly_the_selected_endpoints(self):
        only_ab = (row(SHARED_AB),)
        with pytest.raises(MalformedRecord, match=f"{B}: a selected row's endpoint has no holders"):
            check_overlap_inputs(
                inputs(rows=only_ab, endpoint_holders={A: ("corpus:one",)}), searched=SEARCH, upheld={}
            )
        extra = {A: ("corpus:one",), B: ("corpus:one",), C: ("corpus:one",)}
        with pytest.raises(MalformedRecord, match="no selected row's endpoint"):
            check_overlap_inputs(inputs(rows=only_ab, endpoint_holders=extra), searched=SEARCH, upheld={})
        empty = {A: ("corpus:one",), B: ()}
        with pytest.raises(MalformedRecord, match="is empty"):
            check_overlap_inputs(inputs(rows=only_ab, endpoint_holders=empty), searched=SEARCH, upheld={})

    def test_carriers_freeze_without_judging(self):
        value = OverlapInputs(
            searched=[[A, B]],  # type: ignore[arg-type]
            rows=[OverlapRow(id="x", facet={"evidence": {"span": "s"}}, accepted_holders=["c"], retractions=[])],  # type: ignore[arg-type]
            endpoint_holders={A: ["c"]},  # type: ignore[dict-item]
        )
        assert value.searched == ((A, B),)
        assert value.rows[0].accepted_holders == ("c",)
        with pytest.raises(TypeError):
            value.rows[0].facet["evidence"]["span"] = "t"  # type: ignore[index]
        with pytest.raises(TypeError):
            value.endpoint_holders[A] = ("d",)  # type: ignore[index]
        garbage = OverlapInputs(searched="x", rows=5, endpoint_holders=None)  # type: ignore[arg-type]
        with pytest.raises(MalformedRecord, match="malformed-overlap-input"):
            check_overlap_inputs(garbage, searched=(), upheld={})

    def test_an_unordered_assessment_pair_is_refused(self):
        walk = walk_pair(*INDEPENDENT[:1], (A,), (B,))
        with pytest.raises(MalformedRecord, match="not ordered"):
            AssessmentPair(a="a2", b="a1", walk=walk)
