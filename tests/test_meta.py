import json
from opal.mining.meta import write_jsonl, append_jsonl, read_jsonl, PIPELINE_VERSION


def test_write_and_read_roundtrip(tmp_path):
    path = tmp_path / "out.jsonl"
    records = [{"a": 1}, {"a": 2}]
    write_jsonl(path, records, extra_meta={"mathlib_head": "abc123"})
    meta, got = read_jsonl(path)
    assert got == records
    assert meta["mathlib_head"] == "abc123"
    assert meta["pipeline_version"] == PIPELINE_VERSION
    assert "generated_at" in meta


def test_meta_is_first_line(tmp_path):
    path = tmp_path / "out.jsonl"
    write_jsonl(path, [{"x": 1}])
    first = json.loads(path.read_text().splitlines()[0])
    assert "_meta" in first


def test_append(tmp_path):
    path = tmp_path / "out.jsonl"
    write_jsonl(path, [{"a": 1}])
    append_jsonl(path, [{"a": 2}])
    _, got = read_jsonl(path)
    assert got == [{"a": 1}, {"a": 2}]


def test_read_headerless_file(tmp_path):
    path = tmp_path / "plain.jsonl"
    path.write_text('{"a": 1}\n{"a": 2}\n')
    meta, got = read_jsonl(path)
    assert meta is None
    assert got == [{"a": 1}, {"a": 2}]
