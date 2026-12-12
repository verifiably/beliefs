"""Only certified independence confers multiplicity.

The weak-D/strong-B regression is recorded, not run: its own
amended text makes it a named acceptance condition binding the first successor
policy that admits unequal weights, and under v1's unit weight the case cannot
be constructed. What binds v1 today is the fixture-set check, below.
"""

import pytest

from beliefs.errors import MalformedRecord
from beliefs.policy import (
    BELIEF_V1,
    BELIEF_V1_FIXTURES,
    AggregationInput,
    DirectionalInput,
    PolicyImplementation,
    aggregate_v1,
    conforms,
)


def graph(signs: dict[str, int], *edges: tuple[str, str]) -> AggregationInput:
    return AggregationInput(
        vertices=tuple(DirectionalInput(assessment=a, sign=s) for a, s in signs.items()),
        edges=edges,
    )


class TestTheDependencyGraph:
    def test_a_multiplicity_is_two_not_a_partition_and_not_components(self):
        # A={x}, B={x,y}, C={y}: A–B and B–C share, A–C disjoint.
        assert aggregate_v1(graph({"A": 1, "B": 1, "C": 1}, ("A", "B"), ("B", "C"))) == 2

    def test_b_non_selection_is_not_exclusion(self):
        # B disagrees: not selected, still contests — 2 becomes 1.
        assert aggregate_v1(graph({"A": 1, "B": -1, "C": 1}, ("A", "B"), ("B", "C"))) == 1

    def test_c_adding_a_certified_independent_of_nothing_assessment_cannot_raise(self):
        before = aggregate_v1(graph({"A": 1, "C": 1}))
        universal = graph({"A": 1, "C": 1, "U": 1}, ("U", "A"), ("U", "C"))
        assert aggregate_v1(universal) <= before  # addition only

    def test_d_the_clique_case(self):
        # Every singleton is maximum; the added vertex may be selected, and
        # displacement still cannot rise.
        clique_before = aggregate_v1(graph({"A": 1, "B": -1}, ("A", "B")))
        clique_after = aggregate_v1(graph({"A": 1, "B": -1, "U": 1}, ("A", "B"), ("A", "U"), ("B", "U")))
        assert abs(clique_after) <= abs(clique_before)

    def test_e_non_amplification_the_value_half(self):
        # Duplicate a dependent contrary assessment N times: the value is
        # identical. (The digest half — the inputs changed — is test_belief's.)
        # B depends on every support and is never selected. A dependent copy of
        # a *selected* objection does lower the value once more; that is a
        # defect of the rule (beliefs-01aff3) and is deliberately not pinned.
        base = graph({"A": 1, "C": 1, "B": -1}, ("A", "B"), ("B", "C"))
        dupes = graph(
            {"A": 1, "C": 1, "B": -1, "B2": -1, "B3": -1},
            ("A", "B"),
            ("B", "C"),
            ("B", "B2"),
            ("B", "B3"),
            ("B2", "B3"),
            ("A", "B2"),
            ("A", "B3"),
            ("B2", "C"),
            ("B3", "C"),
        )
        assert aggregate_v1(base) == aggregate_v1(dupes)

    def test_f_the_double_contest_tie_does_not_hang_on_a_uid(self):
        # A={x1,x2}, C={y1,y2} vs B={x1,y1}, D={x2,y2}: both candidates land
        # at the prior; renaming every vertex must not change that.
        signs = {"A": 1, "C": 1, "B": -1, "D": -1}
        edges = (("A", "B"), ("A", "D"), ("C", "B"), ("C", "D"))
        assert aggregate_v1(graph(signs, *edges)) == 0
        renamed = {"Z" + k: v for k, v in signs.items()}
        redges = tuple(("Z" + a, "Z" + b) for a, b in edges)
        assert aggregate_v1(graph(renamed, *redges)) == 0

    def test_g_contestation_clamps_at_the_prior(self):
        # {A,B,C} and {D,E,F}: no edge within either triple, every cross pair
        # an edge, so the only maximum selections are the two triples
        # themselves — each mixed (net +1 and -1). Each faces two independent
        # objections (the other side's two opposing vertices, mutually
        # independent), so contestation would cross the prior and is clamped
        # to land exactly at it. Without the clamp both candidates finish at
        # +/-1 and the sorted-uid tie-break would choose the SIGN of the
        # result — the exact defect the reduction exists to
        # prevent.
        crossing = graph(
            {"A": 1, "B": 1, "C": -1, "D": -1, "E": -1, "F": 1},
            ("A", "D"),
            ("A", "E"),
            ("A", "F"),
            ("B", "D"),
            ("B", "E"),
            ("B", "F"),
            ("C", "D"),
            ("C", "E"),
            ("C", "F"),
        )
        assert aggregate_v1(crossing) == 0
        balanced = graph({"A": 1, "B": -1})  # independent, displacement 0
        assert aggregate_v1(balanced) == 0

    def test_independent_objections_are_the_selection_not_only_contestation(self):
        # Two mutually-independent disputes beat one support on cardinality:
        # they ARE the maximum selection (independence is the licence to
        # multiply), and the support contests it once — the value is -1,
        # not a clamped 0 measured from the support's side.
        assert aggregate_v1(graph({"A": 1, "B": -1, "D": -1}, ("A", "B"), ("A", "D"))) == -1


CHAIN_EDGES = (("A", "B"), ("B", "C"))


def flipped(signs: dict[str, int]) -> dict[str, int]:
    return {a: -s for a, s in signs.items()}


class TestLeastDisplacementIsNotMonotone:
    """Among the maximum selections the rule takes the least displaced one, so
    the value can fall when a support is added or when a support and an
    objection are certified independent. Both follow from the choice of
    selection and neither confers multiplicity on dependent evidence; they are
    pinned so that a successor reusing the selection step knows what it
    inherits. The chain {A+, B-, C+; A–B, B–C} is the starting point of both:
    {A, C} is its only maximum selection and B contests it, giving 1."""

    def test_an_added_support_can_lower_the_value(self):
        # X+ shares a source with A and with C and is certified independent of
        # B, so {B, X} joins {A, C} as a maximum selection. {A, C} still
        # finishes at 1; {B, X} is balanced, and the least displaced wins.
        chain = {"A": 1, "B": -1, "C": 1}
        assert aggregate_v1(graph(chain, *CHAIN_EDGES)) == 1
        added = graph({**chain, "X": 1}, *CHAIN_EDGES, ("X", "A"), ("X", "C"))
        assert aggregate_v1(added) == 0

    def test_the_added_support_lowers_the_value_only_through_its_independence(self):
        # The same X, now dependent on B as well, is certified independent of
        # nothing: it forms no new selection and the value stays at 1.
        universal = graph(
            {"A": 1, "B": -1, "C": 1, "X": 1},
            *CHAIN_EDGES,
            ("X", "A"),
            ("X", "C"),
            ("X", "B"),
        )
        assert aggregate_v1(universal) == 1

    def test_certifying_a_support_and_an_objection_independent_can_lower_the_value(self):
        # Without B–C the objection B is independent of the support C, so
        # {B, C} is a maximum selection beside {A, C} and it is balanced. This
        # is the kernel design's own worked case for exact selection: two
        # supports, one dispute, one edge between a support and the dispute.
        assert aggregate_v1(graph({"A": 1, "B": -1, "C": 1}, ("A", "B"))) == 0

    def test_both_falls_are_symmetric_at_the_refuting_pole(self):
        # Displacement, not the signed value, is minimized: with every sign
        # flipped the chain reads -1 and both changes bring it to 0.
        chain = flipped({"A": 1, "B": -1, "C": 1})
        assert aggregate_v1(graph(chain, *CHAIN_EDGES)) == -1
        added = graph({**chain, "X": -1}, *CHAIN_EDGES, ("X", "A"), ("X", "C"))
        assert aggregate_v1(added) == 0
        assert aggregate_v1(graph(chain, ("A", "B"))) == 0

    def test_neither_fall_hangs_on_a_uid(self):
        # Renamed so the balanced selection sorts first instead of last: the
        # tie-break orders candidates of equal displacement and never picks
        # the one-sided selection over the balanced one.
        added = graph(
            {"Y": 1, "B": -1, "Z": 1, "X": 1},
            ("Y", "B"),
            ("B", "Z"),
            ("X", "Y"),
            ("X", "Z"),
        )
        assert aggregate_v1(added) == 0
        assert aggregate_v1(graph({"Y": 1, "B": -1, "Z": 1}, ("Y", "B"))) == 0


class TestUnequalWeightsAreUnspellable:
    def test_no_input_shape_carries_a_magnitude(self):
        # Standing identifies dependence; none of the input fields carries a weight.
        import dataclasses

        assert {f.name for f in dataclasses.fields(DirectionalInput)} == {"assessment", "standing", "sign"}

    def test_a_zero_sign_is_refused(self):
        with pytest.raises(MalformedRecord):
            DirectionalInput(assessment="A", sign=0)

    def test_the_fixtures_catch_a_weighted_implementation(self):
        # A deliberately wrong implementation, run as a live check: an implementation weighting one
        # assessment double fails the fixture set.
        def weighted(problem: AggregationInput) -> int:
            value = aggregate_v1(problem)
            first = min((v.assessment for v in problem.vertices), default=None)
            return value + (
                1 if first is not None and any(v.assessment == first and v.sign > 0 for v in problem.vertices) else 0
            )

        assert not conforms(PolicyImplementation(identity="weighted", aggregate=weighted), BELIEF_V1_FIXTURES)


class TestTheFixtureSetBindsTheReference:
    def test_the_reference_conforms(self):
        assert conforms(BELIEF_V1, BELIEF_V1_FIXTURES)

    def test_every_fixture_case_is_exercised(self):
        # A fixture set with fewer than five cases could not cover selection,
        # contestation, the clamp, the tie and the two-independent-supports
        # case the detector needs.
        assert len(BELIEF_V1_FIXTURES) >= 5
