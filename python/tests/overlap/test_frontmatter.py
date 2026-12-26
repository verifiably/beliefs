"""A duplicate cannot hide behind a valid final value and stamp."""

import re

import pytest
from dataset_fixtures import dataset
from fixtures.world_build import ALPHA
from fixtures.world_receipts import corpora, hold_shipped, publish, world_over
from fixtures_cut4 import path_for, reopen
from nodes.core.errors import ValidationError
from nodes.core.frontmatter import node_from_markdown
from test_relation_boundary import _import, _open_writer

from beliefs import stored
from beliefs.errors import CorpusStateMalformed
from beliefs.world.view import open_world_view

from .records import comparison


@pytest.mark.parametrize("key", ["relation", "sha256"])
def test_duplicate_before_correct_value(tmp_path, key):
    value = comparison()
    node = stored.dataset_overlap_node(value, title="Comparison")
    roots = corpora(tmp_path, {ALPHA: (dataset("a"), dataset("b"), node)})
    world = world_over(tmp_path, roots)
    epoch = publish(world, (ALPHA,), hold_shipped(world))
    root = roots[ALPHA]
    path = path_for(root, node.id)
    clean = path.read_text()
    assert stored.dataset_overlap_value(node_from_markdown(clean)) == value
    assert stored.dataset_overlap_value(reopen(root).get(node.id)) == value
    assert stored.dataset_overlap_value(open_world_view(world, epoch).get(node.id)) == value
    bad, count = re.subn(rf"^( +){key}:", rf"\g<1>{key}: incorrect\n\g<0>", clean, flags=re.MULTILINE)
    assert count == 1
    path.write_text(bad)
    with pytest.raises(ValidationError):
        reopen(root)
    with pytest.raises(CorpusStateMalformed):
        open_world_view(world, epoch)
    dest = _open_writer(tmp_path / "dest")
    with pytest.raises(ValidationError):
        _import(dest, [dataset("a"), dataset("b"), node_from_markdown(bad)])
    assert not tuple(dest.read_view.iter_stored())
