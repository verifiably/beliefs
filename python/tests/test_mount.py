"""A mounted corpus's profile from its own manifest,
portable: manifests written into `tmp_path` roots."""

from __future__ import annotations

import pytest
from profiles import WITH_BIOLOGY, biology, pins_for

from beliefs.consulted import CorpusPins
from beliefs.corpus import CoordinationResolver
from beliefs.errors import ManifestMalformed, MountPinUnresolved, UnparsedContract
from beliefs.mount import compile_mount_profile
from beliefs.profile import compile_profile, shipped_base_contract, shipped_coordination
from beliefs.world.registry import CorpusManifest, manifest_bytes

# What the package ships under base v2: the base and the coordination contract.
# No domain pack ships until beliefs-709bd9's genesis (design section 12).
SHIPPED = compile_profile(shipped_base_contract(), [], coordination=shipped_coordination(2))
LOCAL = compile_profile(shipped_base_contract(), [biology("fixture")], coordination=shipped_coordination(2))
COORD_ONLY = compile_profile(shipped_base_contract(), [], coordination=shipped_coordination(2))


def _root(tmp_path, name, pins: CorpusPins, corpus_id: str = "c" * 32):
    root = tmp_path / name
    root.mkdir()
    (root / "corpus.yaml").write_bytes(manifest_bytes(CorpusManifest(2, corpus_id, pins)))
    return root


@pytest.mark.parametrize("version", (1, 2, 3, 4))
def test_shipped_pins_compile_with_nothing_available(tmp_path, version):
    expected = compile_profile(shipped_base_contract(), [], coordination=shipped_coordination(version))
    root = _root(tmp_path, "a", pins_for(expected))
    assert compile_mount_profile(root).compiled_identity == expected.compiled_identity


def test_a_test_local_contract_resolves_when_available(tmp_path):
    root = _root(tmp_path, "b", pins_for(LOCAL))
    compiled = compile_mount_profile(root, available=(biology("fixture"),))
    assert compiled.compiled_identity == LOCAL.compiled_identity
    assert pins_for(compiled) == pins_for(LOCAL)


def test_the_mm30_shape_compiles_without_coordination(tmp_path):
    root = _root(tmp_path, "c", pins_for(WITH_BIOLOGY))
    compiled = compile_mount_profile(root, available=(biology("fixture"),))
    assert compiled.compiled_identity == WITH_BIOLOGY.compiled_identity and not compiled.coordination_kinds


def test_an_unresolved_pin_names_root_namespace_and_pin(tmp_path):
    root = _root(tmp_path, "b", pins_for(LOCAL))
    with pytest.raises(MountPinUnresolved) as caught:
        compile_mount_profile(root)
    pin = pins_for(LOCAL).domains["biology"]
    assert (caught.value.root, caught.value.namespace, caught.value.pin) == (root, "biology", pin)
    assert str(root) in str(caught.value) and pin in str(caught.value)


def test_a_same_namespace_document_of_another_identity_does_not_satisfy_the_pin(tmp_path):
    root = _root(tmp_path, "b", pins_for(LOCAL))
    with pytest.raises(MountPinUnresolved):
        compile_mount_profile(root, available=(biology("fixture, second variant"),))


def test_an_available_unpinned_document_is_never_activated(tmp_path):
    root = _root(tmp_path, "coord", pins_for(COORD_ONLY))
    compiled = compile_mount_profile(root, available=(biology("fixture"),))
    assert set(compiled.activated_contracts) == {"coordination"}
    assert compiled.compiled_identity == COORD_ONLY.compiled_identity


def test_duplicate_available_documents_are_harmless(tmp_path):
    """Review Focus 3. (Its shipped-pack half retired with the shipped biology
    pack: no domain document ships under base v2.)"""
    root = _root(tmp_path, "b", pins_for(LOCAL))
    twice = compile_mount_profile(root, available=(biology("fixture"), biology("fixture")))
    assert twice.compiled_identity == LOCAL.compiled_identity


@pytest.mark.parametrize(
    "pins, namespace",
    [
        (CorpusPins("science:" + "0" * 64, {}), "science"),
        (
            CorpusPins(pins_for(COORD_ONLY).science_contract, {"coordination": "coordination:" + "0" * 64}),
            "coordination",
        ),
    ],
    ids=["unshipped-base", "unshipped-coordination"],
)
def test_well_formed_pins_nothing_carries_refuse(tmp_path, pins, namespace):
    with pytest.raises(MountPinUnresolved) as caught:
        compile_mount_profile(_root(tmp_path, "x", pins), available=(biology("fixture"),))
    assert caught.value.namespace == namespace


def test_a_malformed_pin_is_the_manifests_refusal(tmp_path):
    """`load_manifest`'s refusals propagate; `MountPinUnresolved` is for well-formed pins."""
    pins = CorpusPins(pins_for(COORD_ONLY).science_contract, {"biology": "not-the-namespace:" + "0" * 64})
    with pytest.raises(ManifestMalformed):
        compile_mount_profile(_root(tmp_path, "x", pins), available=(biology("fixture"),))


def test_each_compiled_profile_is_accepted_by_the_resolver(tmp_path):
    roots = {
        _root(tmp_path, "a", pins_for(SHIPPED), "a" * 32): (),
        _root(tmp_path, "b", pins_for(LOCAL), "b" * 32): (biology("fixture"),),
        _root(tmp_path, "c", pins_for(WITH_BIOLOGY), "d" * 32): (biology("fixture"),),
    }
    resolver = CoordinationResolver({root: compile_mount_profile(root, available=docs) for root, docs in roots.items()})
    assert set(resolver.mounted()) == {root.resolve() for root in roots}


def test_arguments_are_typed(tmp_path):
    root = _root(tmp_path, "a", pins_for(SHIPPED))
    with pytest.raises(TypeError):
        compile_mount_profile(str(root))  # type: ignore[arg-type]
    with pytest.raises(UnparsedContract):
        compile_mount_profile(root, available=(object(),))  # type: ignore[arg-type]


def test_general_genesis_pin_resolves_exact_shipped_history(tmp_path):
    from conftest import REPO_ROOT

    from beliefs.contract.domain import load_domain_contract
    from beliefs.profile import shipped_domain_contract

    base = shipped_base_contract()
    archived = (
        REPO_ROOT
        / "domains/general/history/cd89bb6dbf4d28a13b04ca89ddd35d9a4da83bace06e8265ee60048fd0dec48f/DOMAIN.yaml"
    )
    genesis = load_domain_contract(archived, base=base, predecessor=None)
    expected = compile_profile(base, [genesis])
    root = _root(tmp_path, "old-general", pins_for(expected))
    assert shipped_domain_contract("general").predecessor == genesis.content_identity
    assert compile_mount_profile(root).compiled_identity == expected.compiled_identity
    assert compile_mount_profile(root, available=(genesis,)).compiled_identity == expected.compiled_identity


def test_current_source_adoption_preserves_shipped_and_mm30_mounts(tmp_path):
    from reproduction import vocabulary

    from beliefs.profile import shipped_domain_contract

    base = shipped_base_contract()
    general, biological = (shipped_domain_contract(n) for n in ("general", "biology"))
    mm30 = vocabulary.revision(
        content_identity="5d3f0b25bc6173e9321de2f3d020ff0e110fa00b1eebf2d5c5a3b2666a734c2d"
    ).contract
    for name, domains, expected, available in (
        ("general", [general], "079d647a1c35ec55807e253f81b35bf9d8b52bd7bdc679956e3f88047797b8fd", ()),
        ("biology", [general, biological], "32c64533508623adfb4019f553bd4d91565ce676dbb6fa12dba4018bf5feee4e", ()),
        (
            "mm30",
            [general, biological, mm30],
            "080fd67b17a99384bf0e0ad5638aaa09b4902d71d885e9ec22ed5e9d47c2eb8b",
            (mm30,),
        ),
    ):
        profile = compile_profile(base, domains)
        assert profile.compiled_identity == expected
        root = _root(tmp_path, name, pins_for(profile))
        assert compile_mount_profile(root, available=available).compiled_identity == expected


def test_a_v4_mount_compiles_its_shared_view_kinds_by_exact_identity(tmp_path):
    expected = compile_profile(shipped_base_contract(), [], coordination=shipped_coordination(4))
    compiled = compile_mount_profile(_root(tmp_path, "v4", pins_for(expected)))
    assert compiled.compiled_identity == expected.compiled_identity
    assert compiled.coordination_shared_view_kinds == frozenset({"question", "hypothesis", "topic", "theme"})
    assert compiled.activated_contracts["coordination"] == shipped_coordination(4).content_identity
