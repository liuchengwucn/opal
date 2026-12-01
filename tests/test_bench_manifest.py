"""Manifest reader: format validation and per-instance sha256 verification."""
import json
from pathlib import Path

import pytest

from opal.bench.manifest import file_sha256, load_included, load_manifest
from opal.bench.schema import TaskInstance, save_instance

CRITERIA = {"min_delta": {"code_tokens": 20}, "rel_min_delta": {}}


def _inst(project="pfr", source="mined", obj="code_tokens", sha="a" * 40,
          delta=25.0):
    kw = {}
    if source == "mined":
        kw["human_ref"] = {"commit": "b" * 40, "subject": "golf",
                           "date": "2026-01-01", "delta_R": {obj: delta}}
    return TaskInstance(project=project, base_commit=sha, toolchain="v4.32",
                        source=source, objectives=[obj],
                        scope_hint="Improve foo in Foo/Bar.lean",
                        scope_strength="module" if source == "mined" else "open",
                        config=f"configs/bench/{project}.toml", **kw)


def make_data_root(root: Path, insts: list[TaskInstance],
                   name: str = "test") -> Path:
    """Lay out a public-format data root (instances/ + manifests/<name>.json)
    and return the manifest path."""
    entries = []
    for i in insts:
        p = save_instance(i, root / "instances")
        entries.append({"instance_id": i.instance_id, "sha256": file_sha256(p)})
    mp = root / "manifests" / f"{name}.json"
    mp.parent.mkdir(parents=True, exist_ok=True)
    mp.write_text(json.dumps({"name": name, "version": "1.0",
                              "description": "test", "criteria": CRITERIA,
                              "instances": entries}), encoding="utf-8")
    return mp


def test_load_included_ok(tmp_path):
    a = _inst()
    w = _inst(source="wild", obj="mathlib_dup", sha="c" * 40)
    mp = make_data_root(tmp_path, [a, w])
    m = load_manifest(mp)
    pairs, mismatched = load_included(tmp_path, m)
    assert mismatched == []
    assert [i for i, _ in pairs] == [a, w]
    assert pairs[0][1] == tmp_path / "instances" / f"{a.instance_id}.json"


def test_load_included_sha_mismatch(tmp_path):
    a = _inst()
    mp = make_data_root(tmp_path, [a])
    m = load_manifest(mp)
    p = tmp_path / "instances" / f"{a.instance_id}.json"
    p.write_text(p.read_text().replace("golf", "GOLF"), encoding="utf-8")
    with pytest.raises(ValueError, match="sha256 mismatch"):
        load_included(tmp_path, m)
    pairs, mismatched = load_included(tmp_path, m, skip_mismatch=True)
    assert pairs == [] and mismatched == [a.instance_id]


def test_load_included_missing_file(tmp_path):
    a = _inst()
    mp = make_data_root(tmp_path, [a])
    (tmp_path / "instances" / f"{a.instance_id}.json").unlink()
    with pytest.raises(ValueError, match="missing"):
        load_included(tmp_path, load_manifest(mp))
    _, mismatched = load_included(tmp_path, load_manifest(mp), skip_mismatch=True)
    assert mismatched == [a.instance_id]


@pytest.mark.parametrize("patch, match", [
    ({"version": "2.0"}, "unsupported manifest version"),
    ({"version": None}, "missing keys"),
    ({"instances": [{"instance_id": "x"}]}, "malformed manifest entry"),
])
def test_load_manifest_rejects(tmp_path, patch, match):
    mp = make_data_root(tmp_path, [_inst()])
    m = json.loads(mp.read_text())
    for k, v in patch.items():
        if v is None:
            del m[k]
        else:
            m[k] = v
    mp.write_text(json.dumps(m))
    with pytest.raises(ValueError, match=match):
        load_manifest(mp)
