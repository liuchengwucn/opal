"""Frontend registry wiring into the metrics CLI: fast-tier census of the verso provider +
suppress_blueprint short-circuit + leanarchitect's env-tier re-extraction after build / cache restore.
The fast tier runs no Lean, so the tests are fast (same mini_blueprint convention as test_metrics_cli.py,
checkout layout copied from mini_blueprint_harness); the env-tier tests copy the cache seeding +
monkeypatch technique of test_measure_env_tier_cache_hit and run no real
lake/script.
"""
import json
import shutil
from pathlib import Path

from opal.metrics.cli import main

FIXTURES = Path(__file__).parent / "fixtures"
HARNESS = FIXTURES / "mini_blueprint_harness"
VERSO = FIXTURES / "verso_blueprint"
LEANARCHITECT_GEN = FIXTURES / "leanarchitect_gen"


def _verso_checkout(tmp_path, extra=""):
    """Build the checkout following the mini_blueprint_harness layout (root_modules = MiniBlueprint,
    see configs/mini-blueprint-harness.toml), with the blueprint replaced by a verso package."""
    ckt = tmp_path / "ckt"
    shutil.copytree(HARNESS, ckt)
    shutil.copytree(VERSO, ckt / "verso_bp")
    cfg = tmp_path / "cfg.toml"
    cfg.write_text(
        'name = "t"\n'
        'root_modules = ["MiniBlueprint"]\n'
        'blueprint_src = "verso_bp"\n'
        'frontend = "verso-blueprint"\n'
        f"{extra}",
        encoding="utf-8")
    return ckt, cfg


def test_verso_fast_measure_blueprint_breakdown(tmp_path):
    ckt, cfg = _verso_checkout(tmp_path)
    out = tmp_path / "m.json"
    rc = main(["measure", "--config", str(cfg), "--checkout", str(ckt),
               "--tier", "fast", "--out", str(out)])
    assert rc == 0
    m = json.loads(out.read_text())
    bd = m["breakdown"]["blueprint_deviation"]
    assert bd["node_count"] == 4               # the verso fixture has 4 statement nodes
    assert "unlinked_thm" in bd["uncovered_nodes"]


def test_suppress_blueprint_nulls_breakdown(tmp_path):
    ckt, cfg = _verso_checkout(tmp_path, extra="suppress_blueprint = true\n")
    out = tmp_path / "m.json"
    rc = main(["measure", "--config", str(cfg), "--checkout", str(ckt),
               "--tier", "fast", "--out", str(out)])
    assert rc == 0
    m = json.loads(out.read_text())
    assert m["breakdown"]["blueprint_deviation"] is None
    assert m["R"]["blueprint_deviation"] is None


def _leanarchitect_checkout(tmp_path, with_tex=False, extra=""):
    """Build the checkout following the mini_blueprint_harness layout, with the frontend switched to leanarchitect;
    with_tex=True also copies the .lake reverse-generated TeX tree of the leanarchitect_gen fixture
    (3 nodes: one lemma lem:a + two definitions def:b/def:informal,
    see the fixture assertions in tests/test_frontend_leanarchitect.py)."""
    ckt = tmp_path / "ckt"
    shutil.copytree(HARNESS, ckt)
    if with_tex:
        shutil.copytree(LEANARCHITECT_GEN / ".lake", ckt / ".lake")
    cfg = tmp_path / "cfg.toml"
    cfg.write_text(
        'name = "t"\n'
        'root_modules = ["MiniBlueprint"]\n'
        'blueprint_src = "blueprint/src"\n'
        'frontend = "leanarchitect"\n'
        f"{extra}",
        encoding="utf-8")
    return ckt, cfg


def _seed_envdata_cache(tmp_path, envdata, rev="deadbeef", roots=("MiniBlueprint",)):
    """Follows the technique of test_measure_env_tier_cache_hit: pre-seed envdata and an empty heartbeats
    cache so the env tier hits the cache and runs no real build/script."""
    from opal.metrics import elabside, runner

    cache_path = runner.cached_envdata_path(
        tmp_path / "cache", "t", rev, list(roots))
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(json.dumps(envdata), encoding="utf-8")
    hb_path = elabside.cached_heartbeats_path(
        tmp_path / "cache", "t", rev, list(roots))
    hb_path.write_text(json.dumps(
        {"total": 0, "modules": {}, "decls": {}, "misc": {}}), encoding="utf-8")


def test_suppress_blueprint_not_revived_from_stale_cache(tmp_path, monkeypatch):
    """I1 regression: with suppress_blueprint=true, even if the envdata cache carries an old
    _blueprint_census (e.g. a non-suppressed run at the same rev earlier, the standard shape of
    ablation experiments sharing --cache-dir), R/breakdown must stay None: the suppress semantics
    must not be revived by the cache."""
    from opal.metrics import runner

    ckt, cfg = _verso_checkout(tmp_path, extra="suppress_blueprint = true\n")
    envdata = {
        "importGraph": {"MiniBlueprint": []}, "localModules": ["MiniBlueprint"],
        "dupMatches": {}, "deprecatedRefs": [], "anchorStatus": {},
        "census": {"MiniBlueprint.myAdd": "h1"},
        "_blueprint_census": {"uncovered": ["a", "b"], "nodes": ["a", "b", "c"]},
    }
    _seed_envdata_cache(tmp_path, envdata)

    def _boom(*a, **k):
        raise AssertionError("suppress short-circuits, build/script must not be triggered")
    monkeypatch.setattr(runner, "lake_build", _boom)
    monkeypatch.setattr(runner, "run_metrics_script", _boom)

    out = tmp_path / "m.json"
    rc = main(["measure", "--config", str(cfg), "--checkout", str(ckt),
               "--tier", "env", "--rev", "deadbeef", "--out", str(out)])
    assert rc == 0
    m = json.loads(out.read_text())
    assert m["breakdown"]["blueprint_deviation"] is None
    assert m["R"]["blueprint_deviation"] is None


def test_leanarchitect_env_cache_hit_revives_census_from_envdata(tmp_path, monkeypatch):
    """When leanarchitect hits the envdata cache (no live .lake artifacts needed), R/breakdown
    must be restored correctly from the _blueprint_census in the cache, the whole motivation for introducing that key."""
    from opal.metrics import runner

    ckt, cfg = _leanarchitect_checkout(tmp_path, with_tex=False)
    envdata = {
        "importGraph": {"MiniBlueprint": []}, "localModules": ["MiniBlueprint"],
        "dupMatches": {}, "deprecatedRefs": [],
        "anchorStatus": {"Proj.first_fourier": "local"},
        "census": {"MiniBlueprint.myAdd": "h1"},
        "_blueprint_census": {"uncovered": ["def:informal"],
                              "nodes": ["lem:a", "def:b", "def:informal"]},
    }
    _seed_envdata_cache(tmp_path, envdata)

    def _boom(*a, **k):
        raise AssertionError("a cache hit must not trigger build/script")
    monkeypatch.setattr(runner, "lake_build", _boom)
    monkeypatch.setattr(runner, "run_metrics_script", _boom)

    out = tmp_path / "m.json"
    rc = main(["measure", "--config", str(cfg), "--checkout", str(ckt),
               "--tier", "env", "--rev", "deadbeef", "--out", str(out)])
    assert rc == 0
    m = json.loads(out.read_text())
    bd = m["breakdown"]["blueprint_deviation"]
    assert bd["node_count"] == 3
    assert bd["uncovered_nodes"] == ["def:informal"]
    assert m["R"]["blueprint_deviation"] == 1     # 1 uncovered + 0 missing anchors


def test_leanarchitect_no_build_reextracts_from_prebuilt_tex(tmp_path, monkeypatch):
    """cache-miss + --no-build + the checkout already carries leanarchitect reverse-generated TeX (e.g.
    the upstream validation stage already ran `lake build :blueprint`): re-extraction succeeds and the
    breakdown is overwritten with the re-extracted result (not the fast tier's pre-build None)."""
    from opal.metrics import elabside, runner

    ckt, cfg = _leanarchitect_checkout(tmp_path, with_tex=True)

    def fake_run_metrics_script(checkout, anchors_json, out_json, cfg):
        return {"importGraph": {"MiniBlueprint": []}, "localModules": ["MiniBlueprint"],
                "dupMatches": {}, "deprecatedRefs": [],
                "anchorStatus": {"Proj.first_fourier": "local", "Proj.myDef": "local"},
                "census": {}}
    monkeypatch.setattr(runner, "run_metrics_script", fake_run_metrics_script)
    monkeypatch.setattr(elabside, "measure_heartbeats",
                        lambda *a, **k: {"total": 0, "decls": {},
                                        "modules": {}, "misc": {}})

    out = tmp_path / "m.json"
    rc = main(["measure", "--config", str(cfg), "--checkout", str(ckt),
               "--tier", "env", "--no-build", "--out", str(out)])
    assert rc == 0
    m = json.loads(out.read_text())
    bd = m["breakdown"]["blueprint_deviation"]
    assert bd["node_count"] == 3
    assert bd["uncovered_nodes"] == ["def:informal"]


def test_leanarchitect_no_build_without_tex_is_step_error(tmp_path, capsys):
    """I2 regression: cache-miss + --no-build but the checkout has no reverse-generated TeX (not
    built, or upstream used --no-build without first running the `lake build :blueprint` facet): it must
    never silently degrade to None and be written into the cache (poisoning later cache hits); it must fail loudly."""
    ckt, cfg = _leanarchitect_checkout(tmp_path, with_tex=False)
    out = tmp_path / "m.json"
    rc = main(["measure", "--config", str(cfg), "--checkout", str(ckt),
               "--tier", "env", "--no-build", "--out", str(out)])
    assert rc == 2
    assert not out.exists()
    assert not (tmp_path / "cache").exists()      # no cache written at all: no poisoning
    assert "reverse-generated TeX missing" in capsys.readouterr().err

def test_heartbeats_cache_miss_with_envdata_hit_rebuilds(tmp_path, monkeypatch):
    """Cache-asymmetry regression: an envdata hit skips lake_build, while the heartbeats cache
    key contains the script hash and can miss independently; then the temporary worktree was never
    built, and the concurrent `lake env` workers of measure_heartbeats would each materialize the
    dependencies and race on clones (checkdecls already exists / mathlib packfile size changed).
    lake_build must be run before the heartbeats top-up measurement."""
    from opal.metrics import elabside, runner

    ckt, cfg = _verso_checkout(tmp_path)
    envdata = {
        "importGraph": {"MiniBlueprint": []}, "localModules": ["MiniBlueprint"],
        "dupMatches": {}, "deprecatedRefs": [], "anchorStatus": {},
        "census": {"MiniBlueprint.myAdd": "h1"},
    }
    # seed only envdata, not heartbeats: simulates a rerun after the heartbeats script was updated
    cache_path = runner.cached_envdata_path(
        tmp_path / "cache", "t", "deadbeef", ["MiniBlueprint"])
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(json.dumps(envdata), encoding="utf-8")

    calls = []
    monkeypatch.setattr(runner, "lake_build",
                        lambda *a, **k: calls.append("build"))

    def _boom(*a, **k):
        raise AssertionError("an envdata hit must not rerun the metrics script")
    monkeypatch.setattr(runner, "run_metrics_script", _boom)

    def fake_hb(*a, **k):
        calls.append("hb")
        return {"total": 0, "modules": {}, "decls": {}, "misc": {}}
    monkeypatch.setattr(elabside, "measure_heartbeats", fake_hb)

    out = tmp_path / "m.json"
    rc = main(["measure", "--config", str(cfg), "--checkout", str(ckt),
               "--tier", "env", "--rev", "deadbeef", "--out", str(out)])
    assert rc == 0
    assert calls == ["build", "hb"]   # build first, then measure heartbeats
