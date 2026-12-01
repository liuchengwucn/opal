"""MetricsConfig loading."""
from opal.metrics.config import load_metrics_config

MINIMAL = 'name = "p"\nroot_modules = ["P"]\nblueprint_src = "blueprint/src"\n'


def test_defaults(tmp_path):
    f = tmp_path / "p.toml"
    f.write_text(MINIMAL)
    cfg = load_metrics_config(f)
    assert cfg.project.name == "p"
    assert cfg.perf_events == "instructions:u"


def test_metrics_section_override(tmp_path):
    f = tmp_path / "p.toml"
    f.write_text(MINIMAL + "\n[metrics]\nperf_events = \"instructions\"\n")
    cfg = load_metrics_config(f)
    assert cfg.perf_events == "instructions"


def test_blueprint_stmt_envs_default_and_override(tmp_path):
    f = tmp_path / "p.toml"
    f.write_text(MINIMAL)
    assert "theorem" in load_metrics_config(f).blueprint_stmt_envs
    f.write_text(MINIMAL + "\n[metrics]\n"
                 'blueprint_stmt_envs = ["theorem", "claim"]\n')
    assert load_metrics_config(f).blueprint_stmt_envs == ("theorem", "claim")
