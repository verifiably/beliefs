"""A practice carries procedure and no vocabulary."""

import inspect
from pathlib import Path

import pytest

from beliefs.contract.practice import Practice, load_practice, parse_practice
from beliefs.errors import MalformedContract
from beliefs.profile import compile_profile

PRACTICES = Path(__file__).resolve().parents[2] / "practices"

GOOD = {
    "practice": "causal-modeling",
    "version": 1,
    "description": "How we do it",
    "guidance": ["docs/practices/causal.md"],
}


def test_a_practice_parses_to_its_four_fields():
    assert parse_practice(GOOD, source="<t>") == Practice(
        "causal-modeling", 1, "How we do it", ("docs/practices/causal.md",)
    )


@pytest.mark.parametrize("section", ["vocabulary", "sorts", "dimensions", "operators", "facets", "kinds", "relations"])
def test_a_practice_declaring_vocabulary_or_schema_is_refused(section):
    with pytest.raises(MalformedContract, match=f"{section}.*practice"):
        parse_practice({**GOOD, section: {}}, source="<t>")


def test_unknown_keys_and_a_missing_field_are_refused():
    with pytest.raises(MalformedContract, match="unknown"):
        parse_practice({**GOOD, "skills": []}, source="<t>")
    with pytest.raises(MalformedContract, match="missing"):
        parse_practice({key: value for key, value in GOOD.items() if key != "guidance"}, source="<t>")


def test_a_non_string_key_is_refused_as_a_malformed_contract():
    with pytest.raises(MalformedContract, match="key.*not a string"):
        parse_practice({**GOOD, 1: "invalid"}, source="<t>")


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ([], "mapping"),
        ({**GOOD, "practice": ""}, "non-empty string"),
        ({**GOOD, "practice": 1}, "non-empty string"),
        ({**GOOD, "version": True}, "positive integer"),
        ({**GOOD, "version": 0}, "positive integer"),
        ({**GOOD, "description": None}, "description is a string"),
        ({**GOOD, "guidance": ()}, "guidance is a list"),
        ({**GOOD, "guidance": [""]}, "guidance is a list"),
    ],
)
def test_malformed_practice_field_values_are_refused(document, message):
    with pytest.raises(MalformedContract, match=message):
        parse_practice(document, source="<t>")


def test_load_practice_delegates_document_loading_and_parsing(tmp_path):
    path = tmp_path / "PRACTICE.yaml"
    path.write_text("practice: causal-modeling\nversion: 1\ndescription: How we do it\nguidance: [causal.md]\n")
    assert load_practice(path) == Practice("causal-modeling", 1, "How we do it", ("causal.md",))

    path.write_text("practice: causal-modeling\nversion: 1\ndescription: How we do it\nguidance: []\nskills: []\n")
    with pytest.raises(MalformedContract, match="unknown"):
        load_practice(path)


def test_compile_profile_accepts_no_practice():
    assert "practice" not in inspect.signature(compile_profile).parameters


def test_every_shipped_practice_loads_and_its_guidance_resolves_beside_it():
    directories = sorted(path for path in PRACTICES.iterdir() if path.is_dir())
    assert "microarray-qa" in {directory.name for directory in directories}
    for directory in directories:
        assert (directory / "PRACTICE.yaml").is_file(), f"{directory.name}: no PRACTICE.yaml"
        practice = load_practice(directory / "PRACTICE.yaml")
        assert practice.name == directory.name
        assert practice.guidance
        root = directory.resolve()
        for guide in practice.guidance:
            path = directory / guide
            assert path.resolve().is_relative_to(root), f"{directory.name}: {guide} leaves the pack"
            assert path.is_file(), f"{directory.name}: {guide} is missing"
