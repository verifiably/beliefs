"""The original bytes must be recoverable without a second journal."""

import json
from hashlib import sha256
from pathlib import Path

import pytest

from beliefs.consulted import CorpusPins
from beliefs.errors import RepinRefused
from beliefs.world.registry import CorpusManifest, ForkedFrom, _decode_manifest, manifest_bytes

OLD = "science:5423b2ed43eb2abaae7a15c6cfb84c9d15af3380e041bc8a00f780d3f270a945"
NEW = "science:ec32efdd38f5f4774c1ebc1ea4a9518e567c7d3ebfd6db3c774a5a9c8dcb5322"
ID = "a" * 32
H = "1" * 64
W = "2" * 32


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":")).encode()


def test_noncanonical_manifest():
    from beliefs.world import _repin_evidence as e

    m = CorpusManifest(2, ID, CorpusPins(OLD, {"coordination": "coordination:" + H}), ForkedFrom(W, H))
    raw = manifest_bytes(m)
    target = raw.replace(OLD.encode(), NEW.encode())
    for b in (raw, target):
        pair = e.images(b, Path("corpus.yaml"))
        assert (pair.before, pair.after) == (raw, target)
        comment = b"# comment\n" + b
        assert _decode_manifest(comment, source=Path("x")) == pair.current
        with pytest.raises(RepinRefused, match="canonical"):
            e.images(comment, Path("corpus.yaml"))
    with pytest.raises(RepinRefused):
        e.images(raw.replace(OLD.encode(), b"science:" + b"3" * 64), Path("x"))


def document():
    return {
        "version": 1,
        "actor": "Ada",
        "world_id": W,
        "world_tip": H,
        "from_pin": OLD,
        "to_pin": NEW,
        "write_corpus_id": ID,
        "corpora": [
            {
                "corpus_id": ID,
                "source_tip": H,
                "before_sha256": H,
                "after_sha256": "3" * 64,
                "before_state": H,
                "after_state": "4" * 64,
                "profile": H,
                "records": 0,
                "files_sha256": sha256(b"[]").hexdigest(),
                "missing_registers": [],
            }
        ],
    }


def test_exact_evidence():
    from beliefs.world import _repin_evidence as e

    data = canonical(document())
    digest = sha256(data).hexdigest()
    req = e.parse_request(data, digest, "Ada", W)
    assert e.request_bytes("Ada", W, H, ID, req) == data
    row: e.Result = {"corpus_id": ID, "registration": H, "tip": H, "state": H, "manifest_sha256": H}
    assert e.receipt_bytes("Ada", W, digest, [row]) == canonical(
        {"version": 1, "actor": "Ada", "world_id": W, "request_sha256": digest, "corpora": [row]}
    )
    for bad in (data + b"\n", b'{"version":1,' + data[1:]):
        with pytest.raises(RepinRefused):
            e.parse_request(bad, sha256(bad).hexdigest(), "Ada", W)
    with pytest.raises(RepinRefused):
        e.parse_request(data, H, "Ada", W)


@pytest.mark.parametrize(
    "key,value",
    [
        ("version", True),
        ("actor", "B"),
        ("world_id", ID),
        ("write_corpus_id", W),
        ("world_tip", "q" * 64),
        ("from_pin", NEW),
        ("to_pin", OLD),
        ("extra", 1),
        ("records", False),
        ("records", -1),
        ("missing_registers", ["z", "a"]),
        ("profile", "bad"),
        ("corpus_id", "abcd"),
        ("after_state", None),
        ("corpora", []),
        ("duplicate", 0),
        ("unsorted", 0),
    ],
)
def test_request_grammar(key, value):
    from beliefs.world import _repin_evidence as e

    doc = document()
    rows = doc["corpora"]
    if key in ("duplicate", "unsorted"):
        rows.append(dict(rows[0], corpus_id=ID if key == "duplicate" else W))
    elif value is None:
        del rows[0][key]
    elif key in rows[0]:
        rows[0][key] = value
    else:
        doc[key] = value
    data = canonical(doc)
    with pytest.raises(RepinRefused):
        e.parse_request(data, sha256(data).hexdigest(), "Ada", W)
