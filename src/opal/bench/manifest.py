"""Reader for versioned OPAL-Bench manifests.

A manifest lists instance ids with the sha256 of each instance file; the file
for an id lives at `<data_root>/instances/<instance_id>.json`.
"""
import hashlib
import json
from pathlib import Path

from opal.bench.schema import TaskInstance, load_instance

MANIFEST_VERSION = "1.0"
_REQUIRED_KEYS = ("name", "version", "criteria", "instances")


def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def load_manifest(path: Path) -> dict:
    m = json.loads(Path(path).read_text(encoding="utf-8"))
    missing = [k for k in _REQUIRED_KEYS if k not in m]
    if missing:
        raise ValueError(f"{path}: manifest is missing keys {missing}")
    if m["version"] != MANIFEST_VERSION:
        raise ValueError(f"{path}: unsupported manifest version {m['version']!r}")
    for e in m["instances"]:
        if not {"instance_id", "sha256"} <= e.keys():
            raise ValueError(f"{path}: malformed manifest entry {e!r}")
    return m


def instance_path(data_root: Path, instance_id: str) -> Path:
    return Path(data_root) / "instances" / f"{instance_id}.json"


def load_included(data_root: Path, manifest: dict,
                  skip_mismatch: bool = False
                  ) -> tuple[list[tuple[TaskInstance, Path]], list[str]]:
    """Manifest entries -> [(TaskInstance, file path)], verifying each file's
    sha256. By default a missing or mismatching file raises (refuse to run
    loudly); with skip_mismatch=True it is skipped and its id returned in the
    second list."""
    out, mismatched = [], []
    for e in manifest["instances"]:
        iid = e["instance_id"]
        p = instance_path(data_root, iid)
        if not p.is_file() or file_sha256(p) != e["sha256"]:
            if skip_mismatch:
                mismatched.append(iid)
                continue
            raise ValueError(f"instance file missing or sha256 mismatch: {iid}")
        inst = load_instance(p)
        if inst.instance_id != iid:
            raise ValueError(
                f"instance id mismatch: manifest {iid}, file {inst.instance_id}")
        out.append((inst, p))
    return out, mismatched
