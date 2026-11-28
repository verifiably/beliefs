"""The write permit at value level."""

from __future__ import annotations

import pytest

from beliefs import stored
from beliefs.coordination import COORDINATION_KINDS, ORDINARY_COORDINATION_KINDS, PUBLICATION_KINDS
from beliefs.errors import ActorMismatch, PermitExceeded, PermitFact, PermitSummary, WriteRefused
from beliefs.permit import (
    ACT_FAMILIES,
    COMMAND_REACHABLE_FAMILIES,
    KERNEL_REQUIREMENTS,
    KIND_ACTS,
    READ_ONLY,
    Authority,
    RequiredCapabilities,
    WritePermit,
    permit_covers,
    require_actor,
    scoped_authority,
)
from beliefs.stored import WORLD_KINDS


class TestKindActsIsClosedAndComplete:
    def test_the_key_set_is_exactly_the_world_and_coordination_kinds(self):
        assert set(KIND_ACTS) == set(WORLD_KINDS) | set(COORDINATION_KINDS)

    def test_every_route_is_an_act_family(self):
        for kind, routes in KIND_ACTS.items():
            assert routes and routes <= ACT_FAMILIES, kind

    def test_the_routes_are_the_banked_ones(self):
        assert KIND_ACTS["run"] == {"run", "corpus-write"}
        assert KIND_ACTS["dataset"] == {"corpus-write"}
        assert KIND_ACTS["act-report"] == {"corpus-write", "run"}
        assert KIND_ACTS["holdings-observation"] == {"holdings"}
        # P1 and ruling F1: the three base-v2 world kinds are minted by `add` alone.
        for kind in ("assumptions-register", "procedure", "referent-mapping", "proxy-model", "classification-rule"):
            assert KIND_ACTS[kind] == {"corpus-write"}
        for kind in ORDINARY_COORDINATION_KINDS:
            assert KIND_ACTS[kind] == {"corpus-write"}
        for kind in PUBLICATION_KINDS:
            assert KIND_ACTS[kind] == {"publish"}

    def test_the_mapping_is_read_only(self):
        with pytest.raises(TypeError):
            KIND_ACTS["proposition"] = frozenset()  # type: ignore[index]

    def test_the_families_are_the_seven_and_three_are_command_reachable(self):
        assert ACT_FAMILIES == {"corpus-write", "run", "holdings", "registry", "epoch", "lifecycle", "publish"}
        assert COMMAND_REACHABLE_FAMILIES == {"corpus-write", "run", "holdings"}


def test_a_composite_is_minted_by_corpus_write_alone():
    assert KIND_ACTS["composite"] == frozenset({"corpus-write"})


class TestWritePermitConstruction:
    def test_full_holds_every_kind_and_family_and_the_ungoverned_kinds(self):
        full = WritePermit.full()
        assert full.kinds == frozenset(KIND_ACTS)
        assert full.act_families == ACT_FAMILIES
        assert full.ungoverned is True
        assert WritePermit(frozenset(), frozenset()).ungoverned is False

    def test_an_unknown_kind_or_family_is_refused(self):
        with pytest.raises(ValueError, match="kind"):
            WritePermit(frozenset({"unicorn"}), frozenset())
        with pytest.raises(ValueError, match="family"):
            WritePermit(frozenset(), frozenset({"unicorn-family"}))

    def test_only_exact_frozensets_of_strings_construct(self):
        with pytest.raises(TypeError):
            WritePermit({"proposition"}, frozenset())  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            WritePermit(frozenset({1}), frozenset())  # type: ignore[arg-type]

    def test_summary_is_sorted_plain_data(self):
        permit = WritePermit(frozenset({"source", "proposition"}), frozenset({"run", "corpus-write"}))
        assert permit.summary() == PermitSummary(("proposition", "source"), ("corpus-write", "run"), False)


class TestRequireActor:
    def test_an_exact_encodable_string_passes(self):
        assert require_actor("alice") == "alice"

    def test_non_strings_and_empty_strings_refuse(self):
        with pytest.raises(TypeError):
            require_actor(b"alice")
        with pytest.raises(ValueError):
            require_actor("")


class TestAuthorityRequire:
    def test_a_missing_family_is_refused_on_the_family_before_any_kind(self):
        authority = Authority(WritePermit(frozenset({"proposition"}), frozenset({"corpus-write"})), "a")
        with pytest.raises(PermitExceeded) as caught:
            authority.require("run", ("proposition",))
        assert caught.value.requirement == PermitFact("family", "run")
        assert caught.value.capability == PermitSummary(("proposition",), ("corpus-write",), False)
        assert str(caught.value).startswith("permit exceeded: family run is not permitted")

    def test_the_first_missing_kind_in_the_callers_order_is_named(self):
        authority = Authority(WritePermit(frozenset({"proposition"}), frozenset({"corpus-write"})), "a")
        with pytest.raises(PermitExceeded) as caught:
            authority.require("corpus-write", ("proposition", "source", "dataset"))
        assert caught.value.requirement == PermitFact("kind", "source")

    def test_an_exact_requirement_passes_and_returns_nothing(self):
        authority = Authority(WritePermit(frozenset({"proposition"}), frozenset({"corpus-write"})), "a")
        assert authority.require("corpus-write", ("proposition",)) is None
        assert authority.require("corpus-write") is None

    def test_an_unknown_family_is_a_caller_error_not_a_refusal(self):
        with pytest.raises(ValueError):
            Authority(WritePermit.full(), "a").require("unicorn-family")

    def test_an_ungoverned_kind_needs_the_flag_and_the_corpus_write_family(self):
        governed_only = Authority(WritePermit(frozenset(), frozenset({"corpus-write", "run"})), "a")
        with pytest.raises(PermitExceeded) as caught:
            governed_only.require("corpus-write", ("memo",))
        assert caught.value.requirement == PermitFact("kind", "memo")
        full = Authority(WritePermit.full(), "a")
        assert full.require("corpus-write", ("memo",)) is None
        with pytest.raises(PermitExceeded) as caught:
            full.require("run", ("memo",))
        assert caught.value.requirement == PermitFact("kind", "memo")

    def test_permit_exceeded_is_a_write_refusal_and_actor_mismatch_too(self):
        assert issubclass(PermitExceeded, WriteRefused)
        assert issubclass(ActorMismatch, WriteRefused)

    def test_authority_fixes_the_actor_by_the_one_rule(self):
        with pytest.raises(TypeError):
            Authority(WritePermit.full(), 7)  # type: ignore[arg-type]
        with pytest.raises(ValueError):
            Authority(WritePermit.full(), "")
        with pytest.raises(TypeError):
            Authority("full", "a")  # type: ignore[arg-type]


class TestRequirementConstruction:
    def test_none_requires_nothing(self):
        assert RequiredCapabilities.none().permit == WritePermit(frozenset(), frozenset())

    def test_coordination_requires_the_coordination_kinds_over_corpus_write(self):
        required = RequiredCapabilities.coordination().permit
        assert required.kinds == frozenset(ORDINARY_COORDINATION_KINDS)
        assert required.act_families == {"corpus-write"}

    def test_a_single_route_kind_derives_its_route(self):
        required = RequiredCapabilities.for_kinds(["proposition"], {}).permit
        assert required == WritePermit(frozenset({"proposition"}), frozenset({"corpus-write"}))

    def test_an_ambiguous_kind_must_select_a_route(self):
        with pytest.raises(ValueError, match="route"):
            RequiredCapabilities.for_kinds(["run"], {})

    def test_a_selected_route_must_be_admissible(self):
        with pytest.raises(ValueError, match="admit"):
            RequiredCapabilities.for_kinds(["run"], {"run": "holdings"})

    def test_a_selected_route_is_the_requirement(self):
        required = RequiredCapabilities.for_kinds(["run", "proposition"], {"run": "run"}).permit
        assert required == WritePermit(frozenset({"run", "proposition"}), frozenset({"run", "corpus-write"}))

    def test_an_unknown_kind_is_refused(self):
        with pytest.raises(ValueError, match="unknown"):
            RequiredCapabilities.for_kinds(["unicorn"], {})

    def test_a_route_key_outside_the_kinds_is_refused_even_when_admissible(self):
        with pytest.raises(ValueError, match="declared"):
            RequiredCapabilities.for_kinds(["proposition"], {"run": "run"})

    def test_publishes_is_refused_while_publish_is_not_a_family(self):
        # `publish` is a family and publishes() is the kernel requirement;
        # the check is re-targeted there.
        assert RequiredCapabilities.publishes().permit == WritePermit(
            frozenset({"publication-binding", "publication", "act-report", *stored.WORLD_KINDS}),
            frozenset({"publish", "corpus-write", "lifecycle", "registry"}),
        )

    def test_a_requirement_never_names_a_non_command_family(self):
        for required in (
            RequiredCapabilities.none(),
            RequiredCapabilities.coordination(),
            RequiredCapabilities.for_kinds(["run"], {"run": "run"}),
        ):
            assert required.permit.act_families <= COMMAND_REACHABLE_FAMILIES


class TestCoverage:
    def test_full_covers_every_constructible_requirement(self):
        full = WritePermit.full()
        for required in (
            RequiredCapabilities.none(),
            RequiredCapabilities.coordination(),
            RequiredCapabilities.for_kinds(
                [kind for kind in KIND_ACTS if kind not in PUBLICATION_KINDS], {"run": "run", "act-report": "run"}
            ),
            RequiredCapabilities.publishes(),
        ):
            assert permit_covers(full, required)

    def test_an_empty_requirement_is_covered_by_the_empty_permit(self):
        assert permit_covers(WritePermit(frozenset(), frozenset()), RequiredCapabilities.none())

    def test_coverage_is_subset_inclusion_on_both_dimensions(self):
        required = RequiredCapabilities.for_kinds(["proposition"], {})
        assert not permit_covers(WritePermit(frozenset(), frozenset({"corpus-write"})), required)
        assert not permit_covers(WritePermit(frozenset({"proposition"}), frozenset()), required)
        assert permit_covers(WritePermit(frozenset({"proposition"}), frozenset({"corpus-write"})), required)

    def test_an_ungoverned_requirement_is_never_constructible_and_full_covers_the_flag(self):
        with pytest.raises(ValueError, match="ungoverned"):
            RequiredCapabilities(WritePermit(frozenset(), frozenset(), True))
        assert permit_covers(WritePermit.full(), RequiredCapabilities.none())

    def test_coverage_judges_the_selected_route_not_the_union(self):
        required = RequiredCapabilities.for_kinds(["run"], {"run": "corpus-write"})
        assert permit_covers(WritePermit(frozenset({"run"}), frozenset({"corpus-write"})), required)
        assert not permit_covers(WritePermit(frozenset({"run"}), frozenset({"run"})), required)


class TestReadOnly:
    """The read door's authority: the empty permit, so every act
    refuses before any effect, under an actor no record can carry."""

    def test_read_only_permits_no_kind_no_family_and_no_ungoverned_kind(self):
        assert READ_ONLY.permit == WritePermit(frozenset(), frozenset())
        assert READ_ONLY.permit.ungoverned is False
        assert READ_ONLY.permit.summary() == PermitSummary((), (), False)

    def test_read_only_refuses_every_family_on_the_family(self):
        for family in sorted(ACT_FAMILIES):
            with pytest.raises(PermitExceeded) as caught:
                READ_ONLY.require(family)
            assert caught.value.requirement == PermitFact("family", family)

    def test_read_only_is_covered_only_by_the_empty_requirement(self):
        assert permit_covers(READ_ONLY.permit, RequiredCapabilities.none())
        assert not permit_covers(READ_ONLY.permit, RequiredCapabilities.coordination())


def test_publishes_constructs_exactly_the_kernel_requirement():
    required = RequiredCapabilities.publishes()
    assert required.permit == WritePermit(
        frozenset({"publication-binding", "publication", "act-report", *stored.WORLD_KINDS}),
        frozenset({"publish", "corpus-write", "lifecycle", "registry"}),
    )
    assert KERNEL_REQUIREMENTS == frozenset({required.permit, RequiredCapabilities.sharing().permit})
    assert scoped_authority(required, "publisher").permit == required.permit


def test_sharing_constructs_exactly_the_second_kernel_requirement():
    required = RequiredCapabilities.sharing()
    assert required.permit == WritePermit(frozenset(), frozenset({"lifecycle", "registry"}))
    assert KERNEL_REQUIREMENTS == frozenset({RequiredCapabilities.publishes().permit, required.permit})
    authority = scoped_authority(required, "sharer")
    authority.require("lifecycle")
    authority.require("registry")
    with pytest.raises(PermitExceeded):
        authority.require("corpus-write")


@pytest.mark.parametrize(
    "build",
    [
        lambda: RequiredCapabilities(WritePermit(frozenset(), frozenset({"lifecycle", "registry"}))),
        lambda: RequiredCapabilities(WritePermit(frozenset(), frozenset({"lifecycle"}))),
        lambda: RequiredCapabilities(
            WritePermit(frozenset({"task"}), frozenset({"lifecycle", "registry", "corpus-write"}))
        ),
    ],
    ids=["exact", "lifecycle-alone", "widened"],
)
def test_every_ordinary_route_naming_lifecycle_or_registry_still_refuses(build):
    with pytest.raises(ValueError, match="a requirement names only command-reachable families"):
        build()


def test_no_for_kinds_route_can_compile_to_the_sharing_permit():
    """`for_kinds` takes its families from `KIND_ACTS` routes alone, and no kind
    admits `lifecycle` or `registry`, so no declaration can name them; the
    closest reachable route, the empty declaration, compiles to the empty permit."""
    assert not any({"lifecycle", "registry"} & routes for routes in KIND_ACTS.values())
    assert RequiredCapabilities.for_kinds([], {}).permit != RequiredCapabilities.sharing().permit
    for kind in KIND_ACTS:
        for family in ("lifecycle", "registry"):
            with pytest.raises(ValueError, match="does not admit route"):
                RequiredCapabilities.for_kinds([kind], {kind: family})


def test_the_publication_permit_covers_every_call_the_act_makes():
    """The act's registry call (`World.admit`) and lifecycle calls
    run under exactly this permit (user review finding 1)."""
    authority = scoped_authority(RequiredCapabilities.publishes(), "actor")
    authority.require("registry")
    authority.require("lifecycle")
    authority.require("publish", ("publication-binding", "publication"))
    authority.require("corpus-write", ("act-report", *stored.WORLD_KINDS))


@pytest.mark.parametrize(
    "build",
    [
        lambda: RequiredCapabilities.for_kinds(["publication-binding"], {}),
        lambda: RequiredCapabilities(WritePermit(frozenset({"publication-binding"}), frozenset({"publish"}))),
        lambda: RequiredCapabilities(
            WritePermit(
                frozenset({"publication-binding", "act-report", "task"}), frozenset({"publish", "corpus-write"})
            )
        ),
        # the kernel requirement's exact permit, reached through an ordinary route
        # (science's `mints:` write class compiles through `for_kinds`):
        # admits it only from `publishes()`, never by permit equality
        lambda: RequiredCapabilities.for_kinds(["publication-binding", "act-report"], {"act-report": "corpus-write"}),
        lambda: RequiredCapabilities(
            WritePermit(frozenset({"publication-binding", "act-report"}), frozenset({"publish", "corpus-write"}))
        ),
    ],
    ids=["for_kinds", "direct", "widened", "for_kinds-exact", "direct-exact"],
)
def test_every_ordinary_route_naming_publish_still_refuses(build):
    with pytest.raises(ValueError, match="a requirement names only command-reachable families"):
        build()


def test_the_coordination_requirement_excludes_the_publication_kinds():
    kinds = RequiredCapabilities.coordination().permit.kinds
    assert not kinds & {"publication", "publication-binding"}
    assert len(kinds) == 9 and "inclusion" in kinds


@pytest.mark.parametrize(
    "permit",
    [
        WritePermit(frozenset(), frozenset()),
        WritePermit(frozenset({"proposition", "run"}), frozenset({"corpus-write", "run"})),
        WritePermit(frozenset({"holdings-observation"}), frozenset({"holdings"})),
        WritePermit.full(),
    ],
)
def test_from_json_round_trips_the_session_open_permit(permit):
    summary = permit.summary()
    shape = {
        "kinds": list(summary.kinds),
        "act_families": list(summary.act_families),
        "ungoverned": permit.ungoverned,
    }
    assert WritePermit.from_json(shape) == permit


@pytest.mark.parametrize(
    "value",
    [
        {"kinds": [], "act_families": [], "ungoverned": False, "extra": 1},
        {"kinds": [], "act_families": []},
        {"kinds": (), "act_families": [], "ungoverned": False},
        {"kinds": [], "act_families": [], "ungoverned": 0},
        {"kinds": ["no-such-kind"], "act_families": [], "ungoverned": False},
        {"kinds": [], "act_families": ["no-such-family"], "ungoverned": False},
        {"kinds": [1], "act_families": [], "ungoverned": False},
        {"kinds": [], "act_families": [1], "ungoverned": False},
        {"kinds": ["proposition", "proposition"], "act_families": [], "ungoverned": False},
        {"kinds": [], "act_families": ["corpus-write", "corpus-write"], "ungoverned": False},
        [],
    ],
)
def test_from_json_refuses_other_shapes(value):
    with pytest.raises(ValueError):
        WritePermit.from_json(value)
