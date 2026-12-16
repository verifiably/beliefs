"""A queue can use the keyed admission map without repeating a failed gather."""

from dataclasses import replace

import pytest
from test_claim_view import two_keys
from test_evaluation import OTHER_PROPOSITION_REF, _observations

from beliefs.belief import Belief, Reached, Refused
from beliefs.errors import MalformedRecord
from beliefs.evaluation import claim_view

from .records import captured


def test_late_failure_and_neighbor_keep_their_own_admissions(tmp_path):
    f = captured(tmp_path, bad=True)
    f = replace(f, availability=replace(f.availability, observations=_observations("a", "b", "c")))
    failed = claim_view(f.view, f.proposition, **f.kwargs)
    (key,) = failed.beliefs
    assert isinstance(failed.beliefs[key], Refused)
    assert failed.admissions[key] == Reached(frozenset(a.identity() for a in f.assessments))
    with pytest.raises(MalformedRecord, match="cover exactly"):
        replace(failed, admissions={})
    with pytest.raises(TypeError):
        failed.admissions[key] = Reached(frozenset())  # pyright: ignore[reportIndexIssue]

    neighbor = claim_view(f.view, OTHER_PROPOSITION_REF, **f.kwargs)
    ((other, answer),) = neighbor.beliefs.items()
    assert isinstance(answer, Belief) and answer.value == -1
    admission = neighbor.admissions[other]
    assert isinstance(admission, Reached) and len(admission.admitted) == 1


def test_multiple_admissions_are_never_pooled(tmp_path):
    f = two_keys(tmp_path)
    result = claim_view(f.view, f.proposition, **f.kwargs)
    assert len(result.admissions) == len(result.beliefs) == 2
    admitted = []
    for key in result.beliefs:
        admission = result.admissions[key]
        assert isinstance(admission, Reached) and len(admission.admitted) == 1
        admitted.append(admission.admitted)
    assert admitted[0].isdisjoint(admitted[1])
