"""Governed comparison examples for the storage and evaluation tests."""

from authority import ACTOR
from dataset_fixtures import dataset_ref

from beliefs.dataset_overlap import dataset_overlap

__all__ = ["comparison"]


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
