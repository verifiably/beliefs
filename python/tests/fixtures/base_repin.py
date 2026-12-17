"""Offline transition fixtures with genuine contract identities."""

from dataclasses import replace

from profiles import BASE, pins_for

from beliefs.contract.base import BASE_REPIN
from beliefs.world.registry import CorpusManifest, manifest_bytes


def old_manifest(cid, profile=BASE):
    return manifest_bytes(CorpusManifest(2, cid, replace(pins_for(profile), science_contract=BASE_REPIN[0])))
