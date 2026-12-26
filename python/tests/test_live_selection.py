"""Live view-query evaluation."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

import pytest
from coordination_fixtures import raw_coordination_node
from dataset_fixtures import dataset_ref, pinned
from fixtures.world_build import ALPHA, BETA
from fixtures.world_receipts import corpora, hold_shipped, publish, world_over
from fixtures_cut4 import raw_write
from test_world_registry import write_manifest
from test_world_selection import PROJECT, query

from beliefs import stored
from beliefs.errors import ResolutionRefused
from beliefs.identity import v1
from beliefs.world import registry
from beliefs.world.live import LIVE_SELECTION_VERSION, CaptureStamp, LiveSelection, evaluate_live_query
from beliefs.world.read import BoundStamp
from beliefs.world.selection import Selection, Unresolved
from beliefs.world.view import open_world_view

WORLD = "f" * 32
STATE = "a" * 64
DATASETS = query([{"kinds": ["dataset"]}])


def sample(**overrides) -> LiveSelection:
    fields: dict[str, object] = {
        "stamp": CaptureStamp(WORLD, ((ALPHA, STATE),)),
        "query": DATASETS,
        "selected": (dataset_ref("d-a"),),
        "contributing": (ALPHA,),
        "absent": (),
        "unresolved": (),
    }
    fields.update(overrides)
    return LiveSelection(**fields)  # type: ignore[arg-type]


class TestTypes:
    def test_a_capture_stamp_is_one_world_and_sorted_distinct_states(self):
        assert CaptureStamp(WORLD, ()).coverage == ()
        with pytest.raises(ValueError):
            CaptureStamp("not-a-world", ())
        with pytest.raises(ValueError):
            CaptureStamp(WORLD, (("b" * 32, STATE), ("a" * 32, STATE)))
        with pytest.raises(ValueError):
            CaptureStamp(WORLD, (("a" * 32, STATE), ("a" * 32, STATE)))
        with pytest.raises(ValueError):
            CaptureStamp(WORLD, (("a" * 32, "not-a-state"),))
        with pytest.raises(TypeError):
            CaptureStamp(WORLD, [("a" * 32, STATE)])  # type: ignore[arg-type]

    def test_a_live_selection_is_neither_a_selection_nor_bound(self):
        live = sample()
        assert not isinstance(live, Selection) and not isinstance(live.stamp, BoundStamp)
        projection = live.projection()
        assert set(projection) == {"version", "capture", "query", "selected", "contributing", "absent", "unresolved"}
        assert projection["version"] == LIVE_SELECTION_VERSION == "science.live-selection.v1"
        assert projection["capture"] == {"world": WORLD, "coverage": [[ALPHA, STATE]]}
        assert live.identity() == v1.digest(LIVE_SELECTION_VERSION, projection)
        assert sample(stamp=CaptureStamp(WORLD, ((ALPHA, "b" * 64),))).identity() != live.identity()

    def test_complete_follows_the_selection_rule(self):
        assert sample().complete
        assert not sample(absent=(BETA,)).complete
        assert not sample(unresolved=(Unresolved("run:r", "produces", "dataset:x", "not-present", BETA),)).complete
        assert sample(unresolved=(Unresolved("run:r", "produces", "dataset:x", "unknown", None),)).complete


def datasets(*slugs):
    return tuple(stored.dataset_node(title=slug, resources=pinned(slug)) for slug in slugs)


def two_corpora(tmp_path, alpha=(), beta=()):
    roots = corpora(tmp_path, {ALPHA: (*datasets("d-a"), *alpha), BETA: (*datasets("d-b"), *beta)})
    return world_over(tmp_path, roots), roots


class TestEvaluation:
    def test_types_refuse(self, tmp_path):
        world, _roots = two_corpora(tmp_path)
        with pytest.raises(TypeError):
            evaluate_live_query(object(), DATASETS)  # type: ignore[arg-type]
        with pytest.raises(TypeError):
            evaluate_live_query(world, {"version": "science.view-query.v1", "clauses": []})  # type: ignore[arg-type]

    def test_a_never_published_world_selects_from_every_admitted_corpus(self, tmp_path):
        world, roots = two_corpora(tmp_path)
        live = evaluate_live_query(world, DATASETS)
        assert live.selected == tuple(sorted((dataset_ref("d-a"), dataset_ref("d-b"))))
        assert live.contributing == tuple(sorted((ALPHA, BETA))) and live.complete
        assert live.stamp.world_id == WORLD
        assert dict(live.stamp.coverage) == {c: registry.corpus_state_identity(r) for c, r in roots.items()}

    def test_a_retired_address_resolves_to_its_live_record(self, tmp_path):
        retired = datasets("d-old")[0].id
        (renamed,) = datasets("d-new")
        renamed.deprecated_ids = [retired]
        world, _roots = two_corpora(tmp_path, alpha=(renamed,))
        assert evaluate_live_query(world, query([{"addresses": [retired]}])).selected == (renamed.id,)

    def test_a_world_with_nothing_admitted_selects_nothing_and_is_complete(self, tmp_path):
        live = evaluate_live_query(world_over(tmp_path, {}), DATASETS)
        assert (live.selected, live.stamp.coverage, live.absent, live.complete) == ((), (), (), True)

    def test_a_corpus_holding_only_coordination_records_is_captured_and_contributes_nothing(self, tmp_path):
        roots = corpora(
            tmp_path, {ALPHA: (raw_coordination_node("project", PROJECT, "4" * 32),), BETA: datasets("d-b")}
        )
        live = evaluate_live_query(world_over(tmp_path, roots), DATASETS)
        assert live.selected == (dataset_ref("d-b"),) and live.contributing == (BETA,)
        assert set(dict(live.stamp.coverage)) == {ALPHA, BETA}

    def test_a_configured_root_with_an_unreadable_manifest_refuses(self, tmp_path):
        roots = corpora(tmp_path, {ALPHA: datasets("d-a")})
        broken = tmp_path / "broken"
        broken.mkdir()
        (broken / "corpus.yaml").write_text("not: [a manifest\n", encoding="utf-8")
        world = world_over(tmp_path, roots, also_configured=(broken,))
        with pytest.raises(ResolutionRefused, match="cannot read"):
            evaluate_live_query(world, DATASETS)

    def test_an_unchanged_world_answers_identically_and_a_write_moves_only_its_corpus(self, tmp_path):
        world, roots = two_corpora(tmp_path)
        first = evaluate_live_query(world, DATASETS)
        assert evaluate_live_query(world, DATASETS).identity() == first.identity()
        (late,) = datasets("d-late")
        raw_write(roots[ALPHA], late)
        moved = evaluate_live_query(world, DATASETS)
        assert late.id in moved.selected
        assert dict(moved.stamp.coverage)[ALPHA] != dict(first.stamp.coverage)[ALPHA]
        assert dict(moved.stamp.coverage)[BETA] == dict(first.stamp.coverage)[BETA]

    def test_an_unreadable_manifest_refuses_with_open_world_views_message(self, tmp_path):
        """`_coverage` copies `open_world_view`'s manifest-refusal text
        verbatim rather than sharing it; this
        pins the two message sets equal so a later edit to one side cannot
        drift from the other unnoticed."""
        world, _roots = two_corpora(tmp_path)
        published = publish(world, (ALPHA, BETA), hold_shipped(world))
        broken = tmp_path / "broken"
        broken.mkdir()
        (broken / "corpus.yaml").write_text("not: [a manifest\n", encoding="utf-8")
        world.config = replace(world.config, corpus_roots=(*world.config.corpus_roots, broken))

        with pytest.raises(ResolutionRefused) as live_refusal:
            evaluate_live_query(world, DATASETS)
        with pytest.raises(ResolutionRefused) as view_refusal:
            open_world_view(world, published)
        assert str(live_refusal.value) == str(view_refusal.value)

    def test_a_duplicate_configured_carrier_refuses_with_open_world_views_message(self, tmp_path):
        """Same pin as above, for `_coverage`'s duplicate-carrier refusal."""
        world, _roots = two_corpora(tmp_path)
        published = publish(world, (ALPHA, BETA), hold_shipped(world))
        duplicate = tmp_path / "dup-alpha"
        write_manifest(duplicate, ALPHA)
        world.config = replace(world.config, corpus_roots=(*world.config.corpus_roots, duplicate))

        with pytest.raises(ResolutionRefused) as live_refusal:
            evaluate_live_query(world, DATASETS)
        with pytest.raises(ResolutionRefused) as view_refusal:
            open_world_view(world, published)
        assert str(live_refusal.value) == str(view_refusal.value)


class TestLiveMapHolders:
    def test_live_map_holders(self, tmp_path):
        from beliefs.errors import AddressMapConflict

        (shared,) = datasets("d-shared")
        world, roots = two_corpora(tmp_path, alpha=(shared,), beta=(shared,))
        live = evaluate_live_query(world, DATASETS)
        assert live.selected.count(shared.id) == 1 and live.contributing == (ALPHA, BETA)
        revised = shared.model_copy(deep=True)
        revised.title = "revised"
        raw_write(roots[BETA], revised)
        with pytest.raises(AddressMapConflict) as caught:
            evaluate_live_query(world, DATASETS)
        assert caught.value.finding.code == "duplicate-location"


# --- one bound read: mounted coordination history and live evidence (beliefs-2cb65d) ---


GAMMA = "c" * 32
V, W_, X = "5" * 32, "6" * 32, "7" * 32
R1, R2, R3, R4 = "8" * 32, "9" * 32, "a1" * 16, "b1" * 16
KINDS = ("project", "question", "inclusion")


def _v4():
    from coordination_fixtures import coordination_profile

    return coordination_profile(None, version=4)


def _root(tmp_path, name, corpus_id, nodes=()):
    from nodes.core.corpus import Corpus
    from profiles import pins_for

    root = tmp_path / name
    root.mkdir(parents=True, exist_ok=True)
    (root / "corpus.yaml").write_bytes(registry.manifest_bytes(registry.CorpusManifest(2, corpus_id, pins_for(_v4()))))
    handle = Corpus(root)
    for node in nodes:
        handle.add(node)
    return root


def _view(uid, address, *, kind="question", supersedes=(), clauses=None, project=False, **extra):
    q = {"version": "science.view-query.v1", "clauses": [] if clauses is None else [{"all": c} for c in clauses]}
    return raw_coordination_node(
        kind, address, uid, supersedes=supersedes, shared=not project and kind != "project", query=q, **extra
    )


def _setup(tmp_path, *, gamma=()):
    """ALPHA holds d-a and project P selecting datasets; BETA holds d-b and question V
    selecting d-a; GAMMA, mounted but never admitted, holds whatever `gamma` says."""
    alpha = _root(
        tmp_path,
        "alpha",
        ALPHA,
        (*datasets("d-a"), _view(R1, PROJECT, kind="project", clauses=[[{"kinds": ["dataset"]}]])),
    )
    beta = _root(
        tmp_path, "beta", BETA, (*datasets("d-b"), _view(R2, V, clauses=[[{"addresses": [dataset_ref("d-a")]}]]))
    )
    gamma_root = _root(tmp_path, "gamma", GAMMA, gamma)
    world = world_over(tmp_path, {ALPHA: alpha, BETA: beta})
    mounts = {alpha: _v4(), beta: _v4(), gamma_root: _v4()}
    return world, mounts, {ALPHA: alpha, BETA: beta, GAMMA: gamma_root}


class TestCoordinationCapture:
    def test_one_capture_holds_every_standing_tip_and_evaluates_each_query(self, tmp_path):
        from beliefs.coordination import CoordinationAddress
        from beliefs.world.live import TipSelection, capture_coordination

        world, mounts, roots = _setup(tmp_path)
        capture = capture_coordination(world, mounts, KINDS)
        assert capture.addresses("question") == (CoordinationAddress(V),)
        assert capture.addresses("project") == (CoordinationAddress(PROJECT),)
        (tip,) = capture.tips(CoordinationAddress(V))
        assert tip.node.uid == R2
        assert capture.evaluate(R2) == TipSelection(R2, (dataset_ref("d-a"),))
        assert capture.evaluate(R1) == TipSelection(R1, tuple(sorted((dataset_ref("d-a"), dataset_ref("d-b")))))
        states = {corpus_id: registry.corpus_state_identity(root) for corpus_id, root in roots.items()}
        assert capture.stamp.world_id == WORLD
        assert capture.stamp.mounted == tuple(sorted(states.items()))
        assert capture.stamp.live == tuple(sorted((c, s) for c, s in states.items() if c != GAMMA))
        assert capture.stamp.absent == () and capture.complete

    def test_each_physical_root_is_visited_once_and_queries_add_no_visit(self, tmp_path, monkeypatch):
        """A visit is one operation-lock hold; evaluating tips opens nothing."""
        from beliefs.corpus import ReadView
        from beliefs.world import live

        world, mounts, roots = _setup(tmp_path)
        holds: list = []
        lock_for = live._operation_lock_for

        def counted(root):
            holds.append(Path(root).resolve())
            return lock_for(root)

        monkeypatch.setattr(live, "_operation_lock_for", counted)
        capture = live.capture_coordination(world, mounts, KINDS)
        assert sorted(holds) == sorted(root.resolve() for root in roots.values())
        opened: list = []
        original = ReadView.opened_at.__func__
        monkeypatch.setattr(
            ReadView,
            "opened_at",
            classmethod(lambda cls, root, *a, **k: opened.append(root) or original(cls, root, *a, **k)),
        )
        holds.clear()
        for _ in range(3):
            capture.evaluate(R1)
            capture.evaluate(R2)
        assert holds == [] and opened == []

    def test_a_later_write_and_a_caller_mutation_leave_the_capture_unchanged(self, tmp_path):
        from beliefs.coordination import CoordinationAddress
        from beliefs.world.live import capture_coordination

        world, mounts, roots = _setup(tmp_path)
        capture = capture_coordination(world, mounts, KINDS)
        first = (capture.stamp, capture.tips(CoordinationAddress(V)), capture.evaluate(R2))
        raw_write(roots[BETA], _view(R3, V, supersedes=(f"question:{V}.{R2}",), clauses=[[{"kinds": ["dataset"]}]]))
        raw_write(roots[ALPHA], *datasets("d-late"))
        capture.tips(CoordinationAddress(V))[0].node.title = "mutated"
        assert (capture.stamp, capture.tips(CoordinationAddress(V)), capture.evaluate(R2)) == first
        later = capture_coordination(world, mounts, KINDS)
        assert later.stamp != capture.stamp and [t.node.uid for t in later.tips(CoordinationAddress(V))] == [R3]

    def test_a_change_inside_a_hold_refuses_the_whole_read(self, tmp_path, monkeypatch):
        from beliefs.errors import CaptureDrift
        from beliefs.world import live

        world, mounts, _roots = _setup(tmp_path)
        counter = iter(range(10_000))
        monkeypatch.setattr(live.registry, "corpus_state_identity", lambda _root: f"{next(counter):064x}")
        with pytest.raises(CaptureDrift):
            live.capture_coordination(world, mounts, KINDS)

    def test_an_ambiguous_carrier_refuses_the_whole_read(self, tmp_path):
        from beliefs.world.live import capture_coordination

        world, mounts, _roots = _setup(tmp_path)
        duplicate = tmp_path / "dup-alpha"
        write_manifest(duplicate, ALPHA)
        world.config = replace(world.config, corpus_roots=(*world.config.corpus_roots, duplicate))
        with pytest.raises(ResolutionRefused, match="more than one configured carrier"):
            capture_coordination(world, mounts, KINDS)

    @pytest.mark.parametrize("damage", ["identity", "predecessor", "pair", "kind"])
    def test_a_damaged_history_refuses_the_whole_read_naming_holder_and_record(self, tmp_path, monkeypatch, damage):
        from beliefs import coordination
        from beliefs.errors import CoordinationHistoryMalformed
        from beliefs.world.live import capture_coordination

        if damage == "identity":
            bad = _view(R3, V, supersedes=(f"question:{V}.{R2}",))
            bad.facets[stored.COORDINATION_FACET]["project"] = PROJECT
            gamma = (bad,)
        elif damage == "predecessor":
            bad = _view(R3, V)
            bad.relations = [replace_relation(bad, f"question:{X}.{R2}")]
            gamma = (bad,)
        elif damage == "pair":
            monkeypatch.setattr(coordination, "_pair_local", lambda project, target: X)
            first = raw_coordination_node("inclusion", PROJECT, R3, local=X, target=f"coord:{V}", status="included")
            bad = raw_coordination_node("inclusion", PROJECT, R4, local=X, target=f"coord:{W_}", status="included")
            gamma = (first, bad)
        else:
            bad = _view(R3, PROJECT)
            gamma = (bad,)
        world, mounts, roots = _setup(tmp_path, gamma=gamma)
        with pytest.raises(CoordinationHistoryMalformed) as caught:
            capture_coordination(world, mounts, KINDS)
        assert caught.value.holder in {roots[GAMMA].resolve(), roots[ALPHA].resolve()}
        assert caught.value.record in {node.id for node in gamma}

    def test_a_refused_tip_leaves_its_siblings_answering(self, tmp_path):
        from beliefs.world.live import TipRefused, TipSelection, capture_coordination

        malformed = _view(R3, W_)
        malformed.facets[stored.COORDINATION_FACET]["query"] = {"version": "science.view-query.v1", "clauses": "x"}
        unknown = _view(R4, X, clauses=[[{"addresses": ["dataset:not-held"]}]])
        world, mounts, _roots = _setup(tmp_path, gamma=(malformed, unknown))
        capture = capture_coordination(world, mounts, KINDS)
        assert capture.evaluate(R3) == TipRefused(R3, "query-malformed", ())
        refused = capture.evaluate(R4)
        assert type(refused) is TipRefused and refused.reason == "address-unknown"
        assert refused.refs == ("dataset:not-held",)
        assert type(capture.evaluate(R2)) is TipSelection

    def test_an_absent_live_corpus_is_named_and_makes_the_capture_incomplete(self, tmp_path):
        from beliefs.world.live import capture_coordination

        world, mounts, roots = _setup(tmp_path)
        world.config = replace(world.config, corpus_roots=(roots[ALPHA],))
        del mounts[roots[BETA]]
        capture = capture_coordination(world, mounts, KINDS)
        assert capture.stamp.absent == (BETA,) and not capture.complete
        assert [corpus_id for corpus_id, _ in capture.stamp.live] == [ALPHA]
        assert _selected(capture.evaluate(R1)) == (dataset_ref("d-a"),)

    def test_a_tip_change_on_a_coordination_only_root_moves_only_the_mounted_vector(self, tmp_path):
        from beliefs.world.live import capture_coordination

        world, mounts, roots = _setup(tmp_path, gamma=(_view(R3, W_),))
        before = capture_coordination(world, mounts, KINDS).stamp
        raw_write(roots[GAMMA], _view(R4, W_, supersedes=(f"question:{W_}.{R3}",)))
        after = capture_coordination(world, mounts, KINDS).stamp
        assert before.live == after.live and dict(before.mounted)[GAMMA] != dict(after.mounted)[GAMMA]

    def test_retirement_keeps_history_and_drops_evidence_until_the_root_is_unmounted(self, tmp_path):
        from beliefs.coordination import CoordinationAddress
        from beliefs.world.live import capture_coordination

        world, mounts, roots = _setup(tmp_path)
        before = capture_coordination(world, mounts, KINDS)
        world.retire(BETA)
        retired = capture_coordination(world, mounts, KINDS)
        assert [t.node.uid for t in retired.tips(CoordinationAddress(V))] == [R2]
        assert BETA in dict(retired.stamp.mounted) and BETA not in dict(retired.stamp.live)
        assert retired.stamp != before.stamp and retired.complete
        assert _selected(retired.evaluate(R1)) == (dataset_ref("d-a"),)  # d-b held only by the retired root
        del mounts[roots[BETA]]
        unmounted = capture_coordination(world, mounts, KINDS)
        assert unmounted.tips(CoordinationAddress(V)) == () and unmounted.addresses("question") == ()

    def test_equal_copies_deduplicate_across_mounts_and_unequal_ones_refuse(self, tmp_path):
        from beliefs.coordination import CoordinationAddress
        from beliefs.errors import CoordinationHistoryMalformed
        from beliefs.world.live import capture_coordination

        copy = _view(R2, V, clauses=[[{"addresses": [dataset_ref("d-a")]}]])
        world, mounts, _roots = _setup(tmp_path, gamma=(copy,))
        assert [t.node.uid for t in capture_coordination(world, mounts, KINDS).tips(CoordinationAddress(V))] == [R2]
        changed = copy.model_copy(deep=True)
        changed.title = "changed"
        world, mounts, _roots = _setup(tmp_path / "unequal", gamma=(changed,))
        with pytest.raises(CoordinationHistoryMalformed, match="unequal"):
            capture_coordination(world, mounts, KINDS)

    def test_an_equal_coordination_copy_on_two_live_carriers_still_refuses(self, tmp_path):
        from beliefs.world.live import capture_coordination

        world, mounts, roots = _setup(tmp_path)
        raw_write(roots[ALPHA], _view(R2, V, clauses=[[{"addresses": [dataset_ref("d-a")]}]]))
        with pytest.raises(ResolutionRefused, match="uid") as caught:
            capture_coordination(world, mounts, KINDS)
        message = str(caught.value)
        assert (
            "world uid uniqueness is enforced and its violation is corruption, not a record with two homes" in message
        )
        assert "rebuild" not in message

    def test_an_unadmitted_mount_supplies_history_but_never_world_records(self, tmp_path):
        """A known kind's only record held by a never-admitted mount: the view is in the
        history, the kind query excludes the record, and the stamp lists the corpus only
        as mounted. The empty query selects nothing over complete and incomplete coverage."""
        from beliefs.coordination import CoordinationAddress
        from beliefs.world.live import TipSelection, capture_coordination

        (only,) = (
            stored.governed_node("source", "g-only", "g-only", {"source": {"identifiers": {"doi": "10.1/x"}}}, ()),
        )
        world, mounts, roots = _setup(
            tmp_path, gamma=(only, _view(R3, W_, clauses=[[{"kinds": ["source"]}]]), _view(R4, X))
        )
        capture = capture_coordination(world, mounts, KINDS)
        assert CoordinationAddress(W_) in capture.addresses("question")
        assert capture.evaluate(R3) == TipSelection(R3, ())
        assert GAMMA in dict(capture.stamp.mounted) and GAMMA not in dict(capture.stamp.live)
        assert capture.evaluate(R4) == TipSelection(R4, ()) and capture.complete
        world.config = replace(world.config, corpus_roots=(roots[ALPHA],))
        del mounts[roots[BETA]]
        partial = capture_coordination(world, mounts, KINDS)
        assert partial.evaluate(R4) == TipSelection(R4, ()) and not partial.complete
        assert partial.stamp.absent == (BETA,)


def replace_relation(node, target):
    from nodes.core.relations import Relation

    return Relation(source=node.id, predicate=stored.SUPERSEDES, target=target)


class TestCapturedTipFailures:
    """Final review I2: a tip's own damage stays with the tip."""

    @pytest.mark.parametrize("legacy_first", [True, False])
    def test_equal_copies_respect_both_holders_pins_in_either_path_order(self, tmp_path, legacy_first):
        from coordination_fixtures import coordination_profile, mounted_root, raw_add

        from beliefs.coordination import CoordinationAddress
        from beliefs.world.live import TipRefused, capture_coordination

        world, mounts, _roots = _setup(tmp_path)
        legacy, current = coordination_profile(None), _v4()
        legacy_name, current_name = ("a-copy", "z-copy") if legacy_first else ("z-copy", "a-copy")
        project = _view(R3, W_, kind="project", clauses=[[{"kinds": ["composite"]}]])
        for name, profile in ((legacy_name, legacy), (current_name, current)):
            root = mounted_root(tmp_path / name, profile)
            raw_add(root, project)
            mounts[root] = profile

        capture = capture_coordination(world, mounts, KINDS)

        assert [tip.node.uid for tip in capture.tips(CoordinationAddress(W_))] == [R3]
        assert capture.evaluate(R3) == TipRefused(R3, "query-malformed", ())
        assert _selected(capture.evaluate(R2)) == (dataset_ref("d-a"),)

    def test_a_tip_without_a_query_is_refused_and_its_siblings_answer(self, tmp_path):
        from beliefs.world.live import TipRefused, TipSelection, capture_coordination

        queryless = _view(R3, W_)
        del queryless.facets[stored.COORDINATION_FACET]["query"]
        world, mounts, _roots = _setup(tmp_path, gamma=(queryless,))
        capture = capture_coordination(world, mounts, KINDS)
        assert capture.evaluate(R3) == TipRefused(R3, "query-malformed", ())
        assert type(capture.evaluate(R2)) is TipSelection

    def test_a_selected_record_with_a_damaged_stamp_refuses_only_the_tips_that_reach_it(self, tmp_path):
        from beliefs.world.live import TipRefused, TipSelection, capture_coordination

        (stale,) = datasets("d-stale")
        del stale.facets[stored.SEMANTIC_IDENTITY_FACET]  # stored without its stamp
        world, mounts, roots = _setup(tmp_path, gamma=(_view(R3, W_, clauses=[[{"kinds": ["dataset"]}]]),))
        raw_write(roots[ALPHA], stale)
        capture = capture_coordination(world, mounts, KINDS)
        refused = capture.evaluate(R3)
        assert type(refused) is TipRefused and refused.reason == "record-malformed"
        assert type(capture.evaluate(R2)) is TipSelection


def _selected(answer):
    """A captured tip's selection, asserting it evaluated."""
    from beliefs.world.live import TipSelection

    assert type(answer) is TipSelection, answer
    return answer.selected
