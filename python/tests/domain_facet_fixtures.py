"""Shared corpus shape for domain-facet reader tests."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path
from typing import Any

from authority import ACTOR
from dataset_fixtures import dataset_ref, pinned
from fixtures_cut3 import (
    MEASUREMENT_RECORDS,
    UNCONSULTED,
    frozen_fixture_spec,
    typed_applicability,
    typed_estimand,
)
from fixtures_cut4 import raw_write, reopen
from nodes.core.node import Node
from profiles import biology, pins_for

from beliefs import stored
from beliefs.belief import Availability, SuppliedContext
from beliefs.claim import Claim, Qualifier, Referent, build_claim
from beliefs.closure import RetractionEnumeration
from beliefs.contract import domain
from beliefs.contract.domain import ReleaseBinding
from beliefs.corpus import CorpusWriter, ReadView, lineage_snapshot
from beliefs.dataset import ByteObservation
from beliefs.estimand import (
    Control,
    Estimand,
    MeasuredBinding,
    NullReference,
    OutputSpec,
    RoleTermLevels,
    ValueReference,
    build_estimand,
)
from beliefs.measurement import Measure, Observable
from beliefs.policy import BELIEF_V1, BELIEF_V1_FIXTURES, BELIEF_V1_RULE, PolicyBinding
from beliefs.procedure import Procedure
from beliefs.profile import ProfileSpec, compile_profile, shipped_base_contract
from beliefs.resolution import build_snapshot
from beliefs.spec import SpecInput
from beliefs.world import registry
from beliefs.world.view import WorldReadView

LOCAL_CORPUS_ID = "c1" + "0" * 30

EX = ReleaseBinding(namespace="EX", release="2026-01-01")
"""The binding `testing`'s `entity` and `outcome` sorts share."""
GENE = "EX:gene-x"
PHENO = "EX:pheno-y"
OTHER_GENE = "EX:gene-z"

CLAIM_FACET: dict[str, Any] = {
    "operator": "testing/affects",
    "roles": {
        "cause": {"sort": "testing/entity", "term": GENE},
        "effect": {"sort": "testing/outcome", "term": PHENO},
    },
    "qualifiers": {},
    "form": "polar",
    "polarity": "positive",
    "layer": "causal",
}
"""`fixtures_cut3.TESTING_CLAIM`'s projection: a stored proposition facet is its
claim's projection."""

PROPOSITION_REF = "proposition:p"
REPO_ROOT = Path(__file__).resolve().parents[2]


def _fixture_document(name: str) -> dict:
    import yaml

    return yaml.safe_load((REPO_ROOT / "fixtures" / "contracts" / f"{name}.yaml").read_text(encoding="utf-8"))


def testing_contract(description: str | None = None):
    document = _fixture_document("testing")
    if description is not None:
        document["description"] = description
    return domain.parse_domain_contract(document, source="<test>", base=shipped_base_contract(), predecessor=None)


def crossing_contract():
    return domain.parse_domain_contract(
        _fixture_document("crossing"), source="<crossing>", base=shipped_base_contract(), predecessor=None
    )


def unrelated_contract(description: str):
    document = _fixture_document("testing")
    document["contract"] = "unrelated"
    document["description"] = description
    return domain.parse_domain_contract(document, source="<unrelated>", base=shipped_base_contract(), predecessor=None)


def profile_with(
    biology_description: str = "fixture",
    *,
    unrelated: str | None = None,
    testing_description: str | None = None,
    crossing: bool = False,
) -> ProfileSpec:
    contracts = [testing_contract(testing_description), biology(biology_description)]
    if unrelated is not None:
        contracts.append(unrelated_contract(unrelated))
    if crossing:
        contracts.append(crossing_contract())
    return compile_profile(shipped_base_contract(), contracts)


CROSSING_CLAIM: dict[str, Any] = {
    "operator": "testing/affects",
    "roles": {
        "cause": {"sort": "testing/entity", "term": OTHER_GENE},
        "effect": {"sort": "crossing/local-entity", "term": GENE},
    },
    "qualifiers": {},
    "form": "polar",
    "polarity": "positive",
    "layer": "causal",
}
"""A claim over `testing`'s template that only `crossing`'s instantiation
`affects-local-entity` admits (its effect is `crossing/local-entity`)."""


BIOLOGY_CLAIM: dict[str, Any] = {
    "operator": "biology/affects",
    "roles": {
        "cause": {"sort": "biology/gene", "term": GENE},
        "effect": {"sort": "biology/gene", "term": OTHER_GENE},
    },
    "qualifiers": {},
    "form": "polar",
    "polarity": "positive",
    "layer": "causal",
}
"""A claim at the biology fixture's `affects` template over its own `gene` sort,
which its instantiation `affects-gene-gene` admits."""


def _claim_of(facet: dict[str, Any]) -> Claim:
    """The typed claim a seeded proposition facet projects, under a profile
    holding every fixture contract a facet here names."""
    roles = {name: Referent(value["sort"], value["term"]) for name, value in facet["roles"].items()}
    return build_claim(
        profile_with(crossing=True),
        operator=facet["operator"],
        roles=roles,
        qualifiers={
            name: Qualifier(value["quantifier"], Referent(**value["restriction"]))
            for name, value in facet["qualifiers"].items()
        },
        form=facet["form"],
        polarity=facet["polarity"],
        layer=facet["layer"],
    )


def estimand_for(facet: dict[str, Any]) -> Estimand:
    """`typed_estimand`'s fields, built for the claim `facet` projects (P5: an
    assessment's estimand answers its own proposition's claim). The level,
    measure and identification sorts are the namespace's whose instantiation
    admits the claim: `biology`'s for a biology claim, `testing`'s otherwise
    (`crossing` declares its estimand over `testing`'s sorts)."""
    if facet == CLAIM_FACET:
        return typed_estimand()
    namespace = "biology" if facet["operator"].startswith("biology/") else "testing"
    claim = _claim_of(facet)
    bearer = claim.roles["cause"]
    assert isinstance(bearer, Referent)
    observable = Observable(f"{namespace}/abundance", bearer.sort)
    procedure = MEASUREMENT_RECORDS.put_procedure(
        Procedure(
            f"{namespace}/assay",
            "Fixture assay",
            "Measure this fixture's cause.",
            (observable,),
            None,
            {},
            (),
            (),
            None,
            None,
            {},
            None,
        )
    )
    estimand, _receipt = build_estimand(
        profile_with(crossing=True),
        claim,
        form="contrast",
        functional=f"{namespace}/difference-of-means",
        bindings={
            "response": MeasuredBinding(
                "cause",
                None,
                Measure(observable, f"{namespace}/tpm", None, "ratio", "level", f"{namespace}/identity", procedure),
                None,
                None,
            ),
            "grouping": RoleTermLevels(
                "cause", None, (Referent(bearer.sort, "EX:ndmm"), Referent(bearer.sort, "EX:pd"))
            ),
        },
        outputs={"estimate": OutputSpec("response-difference", "real")},
        reference=NullReference(Decimal(-1), Decimal(1)) if claim.form == "null" else ValueReference(Decimal(0)),
        control=Control(
            f"{namespace}/randomized", (), f"{namespace}/independent-groups", f"{namespace}/cohort-enrolment"
        ),
        uncertainty="interval",
        assumptions=(),
        calibration=None,
        applicability=typed_applicability(),
        snapshot=UNCONSULTED,
        records=MEASUREMENT_RECORDS,
    )
    return estimand


def seed_nodes(
    *,
    axis: str | None = "rows",
    observes_missing: bool = False,
    claim: dict[str, Any] | None = None,
    proposition: str = PROPOSITION_REF,
    outcomes: tuple[str, str] = ("supported", "supported"),
) -> list[Node]:
    domain_facets: dict[str, Any] = {"biology/gene-axis": {"axis": axis}} if axis is not None else {}
    facet = claim or CLAIM_FACET
    estimand = estimand_for(facet)
    nodes: list[Node] = [stored.proposition_node("p", title="p", claim=facet)]
    nodes.append(
        stored.dataset_node(
            title="d-a",
            resources=pinned("d-a"),
            empirical_observation={"locator": "instrument:fixture", "attested_by": ACTOR},
            domain_facets=domain_facets,
        )
    )
    nodes.append(
        stored.dataset_node(
            title="d-b",
            resources=pinned("d-b"),
            empirical_observation={"locator": "instrument:fixture", "attested_by": ACTOR},
        )
    )
    specs = []
    for letter in ("a", "b"):
        inputs = (
            SpecInput(
                "observes",
                "dataset:missing" if observes_missing and letter == "a" else dataset_ref("d-" + letter),
                "observation",
            ),
        )
        specs.append(
            frozen_fixture_spec(
                proposition, inputs, estimand=estimand, claim=_claim_of(facet), profile=profile_with(crossing=True)
            )
        )
    dependencies = {d.id for spec in specs for d in spec.assessed_target.dependencies}
    nodes.extend(MEASUREMENT_RECORDS.read(id) for id in sorted(dependencies))
    nodes.extend(stored.analysis_spec_node(spec) for spec in specs)
    nodes.append(
        stored.run_node(
            "run-a",
            title="run-a",
            spec=specs[0].identity,
            observes=["dataset:d-missing" if observes_missing else dataset_ref("d-a")],
        )
    )
    nodes.append(stored.run_node("run-b", title="run-b", spec=specs[1].identity, observes=[dataset_ref("d-b")]))
    assessments = [
        stored.assessment_node(
            "a-1",
            title="a-1",
            spec=specs[0].identity,
            run="run:run-a",
            proposition=proposition,
            outcome=outcomes[0],
            interpretation_rule=specs[0].interpretation_rule,
            target=specs[0].assessed_target,
        ),
        stored.assessment_node(
            "a-2",
            title="a-2",
            spec=specs[1].identity,
            run="run:run-b",
            proposition=proposition,
            outcome=outcomes[1],
            interpretation_rule=specs[1].interpretation_rule,
            target=specs[1].assessed_target,
        ),
    ]
    nodes.extend(assessments)
    for index, node in enumerate(assessments, start=1):
        value = stored.assessment_reference(node)
        nodes.append(
            stored.verification_node(
                f"v-{index}",
                title=f"v-{index}",
                assessment=value.identity(),
                assessment_ref=node.id,
                scope="clean-environment",
                verdict="passed",
            )
        )
    return nodes


def seed(
    corpus: Path | CorpusWriter,
    *,
    axis: str | None = "rows",
    observes_missing: bool = False,
    claim: dict[str, Any] | None = None,
    proposition: str = PROPOSITION_REF,
    outcomes: tuple[str, str] = ("supported", "supported"),
) -> ReadView:
    nodes = seed_nodes(
        axis=axis, observes_missing=observes_missing, claim=claim, proposition=proposition, outcomes=outcomes
    )
    if isinstance(corpus, CorpusWriter):
        for node in nodes:
            corpus.add(node)
        return corpus.read_view
    corpus.mkdir(parents=True, exist_ok=True)
    (corpus / "corpus.yaml").write_bytes(
        registry.manifest_bytes(registry.CorpusManifest(2, LOCAL_CORPUS_ID, pins_for(profile_with())))
    )
    for node in nodes:
        raw_write(corpus, node)
    return reopen(corpus)


def kwargs_for(view: ReadView | WorldReadView, profile: ProfileSpec) -> dict[str, Any]:
    identities = {stored.assessment_reference(n).identity() for n in view.iter_stored() if n.kind == "assessment"}
    return {
        "retractions": RetractionEnumeration(found=(), coverage=("c1",)),
        "availability": Availability(
            observations={
                dataset_ref(seed): (ByteObservation(digest=pinned(seed)[0]["digest"], location="repo://data"),)
                for seed in ("d-a", "d-b")
            },
            implementations={BELIEF_V1.identity: BELIEF_V1},
            fixtures={BELIEF_V1_RULE: BELIEF_V1_FIXTURES},
        ),
        "context": SuppliedContext(
            snapshot=lineage_snapshot(view, (dataset_ref("d-a"), dataset_ref("d-b"))),
            producer_snapshot_identity="producer-snapshot-1",
            node_corpus={identity: ("c1",) for identity in identities},
            pins={"c1": pins_for(profile)},
        ),
        "profile": profile,
        "resolution": build_snapshot(readable={EX: [GENE, PHENO, OTHER_GENE]}),
        "binding": PolicyBinding(rule=BELIEF_V1_RULE, implementation=BELIEF_V1.identity),
    }


def over_kwargs(kwargs: dict[str, Any]) -> dict[str, Any]:
    return {key: value for key, value in kwargs.items() if key != "retractions"}
