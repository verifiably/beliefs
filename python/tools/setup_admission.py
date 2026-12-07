"""Check the linked editable refs sibling before uv needs it; never edit its registry."""

from __future__ import annotations

import sys
from pathlib import Path


def setup(root: Path) -> None:
    root = root.resolve()
    sibling = root / ".siblings" / "refs"
    if not (sibling / "python/pyproject.toml").is_file():
        raise ValueError("missing refs sibling link; run `python3 tools/tt link-siblings atoms nodes refs` first")
    registry = sibling / "registry"
    data = sibling / "python/src/refs/data"
    expected = {p.name: p.read_bytes() for p in registry.iterdir() if p.is_file()} if registry.is_dir() else {}
    actual = {p.name: p.read_bytes() for p in data.iterdir() if p.is_file()} if data.is_dir() else {}
    if not expected or actual != expected:
        raise ValueError("refs registry is missing or stale; run just registry-sync in the selected refs sibling")


if __name__ == "__main__":
    try:
        setup(Path(sys.argv[1]))
    except (OSError, ValueError) as exc:
        print(f"setup: {exc}", file=sys.stderr)
        sys.exit(1)
