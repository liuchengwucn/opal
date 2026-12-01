"""Locate bundled Lean scripts in a source checkout or an installed wheel."""
from importlib.resources import files
from pathlib import Path


def lean_script(name: str) -> Path:
    """Return the path of a bundled Lean script (e.g. 'opal_metrics.lean')."""
    repo = Path(__file__).resolve().parents[2] / "lean" / name
    if repo.exists():
        return repo
    return Path(str(files("opal") / "_lean" / name))
