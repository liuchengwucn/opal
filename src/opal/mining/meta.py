"""jsonl artifact I/O; the first line is a metadata header recording provenance."""
import json
from datetime import datetime, timezone
from pathlib import Path

PIPELINE_VERSION = "0.1.0"


def write_jsonl(path, records, extra_meta=None):
    meta = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "pipeline_version": PIPELINE_VERSION,
    }
    if extra_meta:
        meta.update(extra_meta)
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        f.write(json.dumps({"_meta": meta}, ensure_ascii=False) + "\n")
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def append_jsonl(path, records):
    with Path(path).open("a", encoding="utf-8") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")


def read_jsonl(path):
    """Return (meta, records); meta is None when the file has no metadata header."""
    records = []
    meta = None
    with Path(path).open(encoding="utf-8") as f:
        for i, line in enumerate(f):
            if not line.strip():
                continue
            obj = json.loads(line)
            if i == 0 and isinstance(obj, dict) and "_meta" in obj:
                meta = obj["_meta"]
                continue
            records.append(obj)
    return meta, records
