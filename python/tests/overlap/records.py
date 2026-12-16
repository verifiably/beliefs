"""Governed comparison examples for the storage and evaluation tests."""

from dataclasses import replace

from authority import ACTOR
from dataset_fixtures import dataset_ref
from fixtures_cut4 import raw_write, reopen
from test_belief import ADDRESS_A, ADDRESS_B
from test_evaluation import PROPOSITION_REF, _fixture

from beliefs import evaluation, stored
from beliefs.dataset_overlap import dataset_overlap

__all__ = ["captured", "comparison", "gathered", "witness"]


def comparison(a="a", b="b", *, actor=ACTOR, relation="shared", pin="a" * 64):
    return dataset_overlap(
        left=dataset_ref(a),
        right=dataset_ref(b),
        recorded_by=actor,
        unit="measurement",
        relation=relation,
        basis="unresolved" if relation == "unknown" else "measurement-match",
        evidence={"locator": "report:arrays", "sha256": pin, "method": "comparison-v1", "span": "table 1"},
    )


def witness(left=ADDRESS_A, right=ADDRESS_B, **kwargs):
    return dataset_overlap(**{**comparison().facet(), "left": left, "right": right, **kwargs})


def captured(tmp_path, *, bad=False, disagree=False):
    f = _fixture(tmp_path, PROPOSITION_REF)
    node = stored.dataset_overlap_node(witness(), title="Overlap")
    if bad:
        node.relations.pop()
    raw_write(tmp_path, node)
    pin = f.context.pins["c1"]
    if disagree:
        pin = replace(pin, science_contract="different")
    context = replace(f.context, pins={**f.context.pins, f.view.corpus_id: pin})
    return replace(f, view=reopen(tmp_path), context=context)


def gathered(f):
    return evaluation.gather(
        f.view, f.proposition, key=f.assessments[0].key(), observations=f.availability.observations, **f.gather_kwargs
    )
