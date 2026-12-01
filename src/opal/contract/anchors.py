r"""Re-export shim for anchor extraction; the parsing implementation lives in opal.frontend.leanblueprint.

The module name is kept so existing import sites keep working (contract/cli,
the metrics-side shim, bench/readiness). write_anchors_json is a
frontend-independent persistence helper and stays here.
"""
import json
from pathlib import Path

from opal.frontend.leanblueprint import (  # noqa: F401  re-export
    LEAN_MACRO, TEX_COMMENT, extract_anchor_names)


def write_anchors_json(anchors: dict[str, list[str]] | list[str],
                       out_path: Path) -> None:
    """Input format for downstream scripts: a plain array of names (the scripts do not care about provenance).

    A dict argument contributes its keys (the frontend parse result, whose values
    are provenance); a list argument is the names themselves."""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(
        json.dumps(sorted(anchors), ensure_ascii=False, indent=1),
        encoding="utf-8",
    )
