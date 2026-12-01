"""CLI fast tier (pure Python, no Lean environment needed)."""
import json

from opal.metrics.cli import main as cli_main

FIXTURE = "tests/fixtures/mini_blueprint"


def test_measure_fast_tier(tmp_path):
    out = tmp_path / "m.json"
    code = cli_main(["measure", "--config", "configs/mini-blueprint.toml",
                     "--checkout", FIXTURE, "--tier", "fast", "--out", str(out)])
    assert code == 0
    m = json.loads(out.read_text())
    assert m["meta"]["schema_version"] == 4
    assert m["R"]["code_tokens"] > 0
    assert m["R"]["import_closure"] is None          # env tier not run
    assert m["R"]["blueprint_deviation"] is None     # the drift sub-term needs the env tier
    assert m["breakdown"]["blueprint_deviation"]["uncovered_nodes"] == []
    assert m["breakdown"]["blueprint_deviation"]["node_count"] == 3
    assert len(m["breakdown"]["blueprint_deviation"]["nodes"]) == 3
    assert m["breakdown"]["code_tokens_suspects"]["adjacency"] == {}
    assert m["breakdown"]["unreached_files"] == {}
    assert m["census"] == {}
    # the fast tier does not consume the Lean script, so meta must not impose a script-file existence dependency
    assert m["meta"]["script_hash"] is None


def test_measure_env_tier_cache_hit(tmp_path, monkeypatch):
    """On a --rev cache hit there is no build and no script run; the envside metrics come from cached data."""
    from opal.metrics import elabside, runner

    envdata = {
        "importGraph": {"MiniBlueprint": ["MiniBlueprint.Basic"],
                        "MiniBlueprint.Basic": []},
        "localModules": ["MiniBlueprint", "MiniBlueprint.Basic"],
        "dupMatches": {"MiniBlueprint.myAdd_comm": ["Mathlib.Foo.add_comm"]},
        "deprecatedRefs": [],
        "anchorStatus": {"myAdd": "local", "myAdd_comm": "local",
                         "wrapped_eq": "missing"},
        "census": {"MiniBlueprint.myAdd": "h1"},
    }
    out = tmp_path / "m.json"
    cache_path = runner.cached_envdata_path(     # default cache-dir = <out directory>/cache
        tmp_path / "cache", "mini-blueprint", "deadbeef", ["MiniBlueprint"])
    cache_path.parent.mkdir(parents=True)
    cache_path.write_text(json.dumps(envdata), encoding="utf-8")
    # Seed the heartbeats cache the same way: the heartbeats block also goes through the --rev cache, and without seeding it would
    # run real Lean. The stub decls share keys with the stub census, avoiding the stray-misalignment guardrail.
    hb_path = elabside.cached_heartbeats_path(
        tmp_path / "cache", "mini-blueprint", "deadbeef", ["MiniBlueprint"])
    hb_path.write_text(json.dumps(
        {"total": 42, "modules": {"MiniBlueprint": 42},
         "decls": {"MiniBlueprint.myAdd": 42}, "misc": {"MiniBlueprint": 0}}),
        encoding="utf-8")

    def _boom(*a, **k):
        raise AssertionError("a cache hit must not trigger build/script")
    monkeypatch.setattr(runner, "lake_build", _boom)
    monkeypatch.setattr(runner, "run_metrics_script", _boom)

    code = cli_main(["measure", "--config", "configs/mini-blueprint.toml",
                     "--checkout", FIXTURE, "--tier", "env",
                     "--rev", "deadbeef", "--out", str(out)])
    assert code == 0
    m = json.loads(out.read_text())
    assert m["R"]["import_closure"] == 1     # MiniBlueprint -> {Basic}
    assert m["R"]["mathlib_dup"] == 1
    assert m["R"]["blueprint_deviation"] == 1    # 0 uncovered + 1 missing anchor
    assert m["breakdown"]["blueprint_deviation"]["missing_anchors"] == ["wrapped_eq"]
    assert m["census"] == {"MiniBlueprint.myAdd": "h1"}
    assert m["R"]["elab_heartbeats"] == 42        # from the seeded heartbeats cache


def test_measure_bad_config_is_error(tmp_path):
    out = tmp_path / "m.json"
    out.write_text("{}")     # stale artifact from the previous round
    code = cli_main(["measure", "--config", str(tmp_path / "nope.toml"),
                     "--checkout", FIXTURE, "--tier", "fast",
                     "--out", str(out)])
    assert code == 2
    assert not out.exists()  # an error path must not leave a stale metrics.json


def test_measure_bad_checkout_is_error(tmp_path, capsys):
    # A mistyped checkout path must never exit 0 and produce an all-zero metrics.json:
    # diffing it against a real base would become a huge bogus negative delta (a silent zero regression on the fast tier)
    out = tmp_path / "m.json"
    code = cli_main(["measure", "--config", "configs/mini-blueprint.toml",
                     "--checkout", str(tmp_path / "no-such-dir"),
                     "--tier", "fast", "--out", str(out)])
    assert code == 2
    assert not out.exists()
    assert "checkout directory does not exist" in capsys.readouterr().err


def test_measure_no_sources_is_error(tmp_path):
    # a checkout that exists but where root_modules resolve to no source file (layout/config misalignment) also fails loudly
    (tmp_path / "blueprint" / "src").mkdir(parents=True)
    (tmp_path / "blueprint" / "src" / "a.tex").write_text("")
    cfgf = tmp_path / "p.toml"
    cfgf.write_text('name = "p"\nroot_modules = ["P"]\n'
                    'blueprint_src = "blueprint/src"\n')
    out = tmp_path / "m.json"
    code = cli_main(["measure", "--config", str(cfgf),
                     "--checkout", str(tmp_path), "--tier", "fast",
                     "--out", str(out)])
    assert code == 2
    assert not out.exists()


def test_measure_fast_tier_dead_file_not_counted(tmp_path):
    import shutil
    proj = tmp_path / "proj"
    shutil.copytree(FIXTURE, proj)
    (proj / "MiniBlueprint" / "Dead.lean").write_text(
        "def dead := 1\n", encoding="utf-8")
    out = tmp_path / "m.json"
    code = cli_main(["measure", "--config", "configs/mini-blueprint.toml",
                     "--checkout", str(proj), "--tier", "fast",
                     "--out", str(out)])
    assert code == 0
    m = json.loads(out.read_text())
    assert "MiniBlueprint/Dead.lean" not in m["breakdown"]["code_tokens"]
    # def(1) dead(1) :=(2) 1(1) = 5 tokens, goes only into the observation field
    assert m["breakdown"]["unreached_files"] == {"MiniBlueprint/Dead.lean": 5}
