"""Target project configuration: anchor source, axiom whitelist, timeouts."""
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

#: The three standard axioms, exempt by default for every project
STANDARD_AXIOMS = frozenset({"propext", "Classical.choice", "Quot.sound"})


@dataclass
class ProjectConfig:
    name: str
    root_modules: list[str]
    blueprint_src: str
    axiom_whitelist: set[str] = field(default_factory=set)
    build_timeout_sec: int = 7200
    fingerprint_timeout_sec: int = 1800
    mathlib_cache: bool = True
    frontend: str = "leanblueprint"        # selects the provider; existing leanblueprint configs need no change
    suppress_blueprint: bool = False        # True = metrics suppresses the blueprint_deviation component


def load_config(path: Path | str) -> ProjectConfig:
    raw = tomllib.loads(Path(path).read_text(encoding="utf-8"))
    return ProjectConfig(
        name=raw["name"],
        root_modules=list(raw["root_modules"]),
        blueprint_src=raw["blueprint_src"],
        axiom_whitelist=set(raw.get("axiom_whitelist", [])),
        build_timeout_sec=int(raw.get("build_timeout_sec", 7200)),
        fingerprint_timeout_sec=int(raw.get("fingerprint_timeout_sec", 1800)),
        mathlib_cache=bool(raw.get("mathlib_cache", True)),
        frontend=str(raw.get("frontend", "leanblueprint")),
        suppress_blueprint=bool(raw.get("suppress_blueprint", False)),
    )
