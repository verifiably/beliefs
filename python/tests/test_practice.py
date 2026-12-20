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


def _shipped_practice_errors(practices: Path) -> list[str]:
    """Each entry is a real pack directory whose guidance a consumer can read with `git show`.

    A guidance path is canonical (no empty, `.` or `..` component, not absolute) and
    reaches a regular file through no symlink, so `<commit>:practices/<name>/<guide>`
    names it.
    """
    if practices.is_symlink() or not practices.is_dir():
        return [f"{practices.name}: not a directory"]
    errors = []
    for entry in sorted(practices.iterdir()):
        if entry.is_symlink() or not entry.is_dir():
            errors.append(f"{entry.name}: not a practice directory")
            continue
        manifest = entry / "PRACTICE.yaml"
        if manifest.is_symlink() or not manifest.is_file():
            errors.append(f"{entry.name}: no PRACTICE.yaml")
            continue
        practice = load_practice(manifest)
        if practice.name != entry.name:
            errors.append(f"{entry.name}: practice is named {practice.name}")
        if not practice.guidance:
            errors.append(f"{entry.name}: no guidance")
        for guide in practice.guidance:
            parts = guide.split("/")
            if any(part in ("", ".", "..") for part in parts):
                errors.append(f"{entry.name}: {guide} is not a canonical relative path")
                continue
            path = entry
            for part in parts:
                path = path / part
                if path.is_symlink():
                    errors.append(f"{entry.name}: {guide} passes through a symlink")
                    break
            else:
                if not path.is_file():
                    errors.append(f"{entry.name}: {guide} is missing")
    return errors


@pytest.mark.parametrize("name", ["label-free-exploration", "microarray-qa"])
def test_each_named_practice_ships(name):
    assert (PRACTICES / name / "PRACTICE.yaml").is_file()


def test_the_shipped_practices_are_well_formed():
    assert _shipped_practice_errors(PRACTICES) == []


def _pack(practices: Path, name: str = "pack", guidance: str = "guide.md") -> Path:
    directory = practices / name
    directory.mkdir(parents=True)
    (directory / "PRACTICE.yaml").write_text(f"practice: {name}\nversion: 1\ndescription: d\nguidance: [{guidance}]\n")
    return directory


def _outside(tmp_path: Path) -> Path:
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "guide.md").write_text("elsewhere\n")
    return outside


def test_a_canonical_nested_guidance_path_is_accepted(tmp_path):
    pack = _pack(tmp_path / "practices", guidance="sub/guide.md")
    (pack / "sub").mkdir()
    (pack / "sub" / "guide.md").write_text("guide\n")
    assert _shipped_practice_errors(tmp_path / "practices") == []


def _escaping_parent(tmp_path, practices):
    _pack(practices, guidance="../../outside/guide.md")


def _dot_prefixed(tmp_path, practices):
    (_pack(practices, guidance="./guide.md") / "guide.md").write_text("guide\n")


def _dot_dot_inside(tmp_path, practices):
    pack = _pack(practices, guidance="sub/../guide.md")
    (pack / "sub").mkdir()
    (pack / "guide.md").write_text("guide\n")


def _absolute(tmp_path, practices):
    _pack(practices, guidance=str(_outside(tmp_path) / "guide.md"))


def _symlinked_guide_inside(tmp_path, practices):
    pack = _pack(practices)
    (pack / "real.md").write_text("guide\n")
    (pack / "guide.md").symlink_to(pack / "real.md")


def _symlinked_directory_inside(tmp_path, practices):
    pack = _pack(practices, guidance="linkdir/guide.md")
    (pack / "realdir").mkdir()
    (pack / "realdir" / "guide.md").write_text("guide\n")
    (pack / "linkdir").symlink_to(pack / "realdir")


def _symlinked_pack(tmp_path, practices):
    practices.mkdir()
    real = _pack(tmp_path / "elsewhere")
    (real / "guide.md").write_text("guide\n")
    (practices / "pack").symlink_to(real)


def _stray_file(tmp_path, practices):
    (_pack(practices) / "guide.md").write_text("guide\n")
    (practices / "README.md").write_text("stray\n")


def _stray_directory(tmp_path, practices):
    (_pack(practices) / "guide.md").write_text("guide\n")
    (practices / "stray").mkdir()


def _misnamed(tmp_path, practices):
    pack = _pack(practices)
    (pack / "guide.md").write_text("guide\n")
    pack.rename(practices / "other")


def _missing_guide(tmp_path, practices):
    _pack(practices)


def _empty_guidance(tmp_path, practices):
    pack = _pack(practices)
    (pack / "PRACTICE.yaml").write_text("practice: pack\nversion: 1\ndescription: d\nguidance: []\n")


def _symlinked_practices(tmp_path, practices):
    real = tmp_path / "real-practices"
    (_pack(real) / "guide.md").write_text("guide\n")
    practices.symlink_to(real)


@pytest.mark.parametrize(
    "build",
    [
        _escaping_parent,
        _dot_prefixed,
        _dot_dot_inside,
        _absolute,
        _symlinked_guide_inside,
        _symlinked_directory_inside,
        _symlinked_pack,
        _stray_file,
        _stray_directory,
        _misnamed,
        _missing_guide,
        _empty_guidance,
        _symlinked_practices,
    ],
)
def test_a_malformed_practices_tree_is_refused(tmp_path, build):
    practices = tmp_path / "practices"
    build(tmp_path, practices)
    assert _shipped_practice_errors(practices)
