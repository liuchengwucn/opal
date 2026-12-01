from pathlib import Path

from opal.contract.config import STANDARD_AXIOMS, load_config

REPO_ROOT = Path(__file__).resolve().parent.parent


def test_load_sphere_eversion_config():
    cfg = load_config(REPO_ROOT / "configs" / "sphere-eversion.toml")
    assert cfg.name == "sphere-eversion"
    assert cfg.root_modules == ["SphereEversion"]
    assert cfg.blueprint_src == "blueprint/src"
    assert cfg.axiom_whitelist == set()
    assert cfg.mathlib_cache is True


def test_standard_axioms_frozen():
    assert "propext" in STANDARD_AXIOMS
    assert "sorryAx" not in STANDARD_AXIOMS
