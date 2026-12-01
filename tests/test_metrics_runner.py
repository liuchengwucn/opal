"""Pure-function parts of runner."""
import json

from opal.contract.config import ProjectConfig
from opal.metrics import runner
from opal.metrics.config import MetricsConfig
from opal.metrics.runner import cached_envdata_path, lake_build, mathlib_rev, script_hash


def test_mathlib_rev(tmp_path):
    (tmp_path / "lake-manifest.json").write_text(json.dumps(
        {"packages": [{"name": "batteries", "rev": "x"},
                      {"name": "mathlib", "rev": "abc123"}]}))
    assert mathlib_rev(tmp_path) == "abc123"


def test_mathlib_rev_absent(tmp_path):
    assert mathlib_rev(tmp_path) is None
    (tmp_path / "lake-manifest.json").write_text("{not json")
    assert mathlib_rev(tmp_path) is None


def test_cache_path_sanitizes_rev(tmp_path):
    p = cached_envdata_path(tmp_path, "p", "feat/branch", ["P"])
    assert p.parent == tmp_path
    assert "feat_branch" in p.name
    assert script_hash() in p.name


def test_cache_path_distinct_revs_never_collide(tmp_path):
    # Different revs that look the same after sanitizing (feat/x vs feat_x) must not share a cache file:
    # a collision would silently hit another rev's envdata (wrong-cache regression)
    a = cached_envdata_path(tmp_path, "p", "feat/x", ["P"])
    b = cached_envdata_path(tmp_path, "p", "feat_x", ["P"])
    assert a != b
    assert cached_envdata_path(tmp_path, "p", "feat/x", ["P"]) == a  # determinism


def _cfg():
    project = ProjectConfig(name="p", root_modules=["P"], blueprint_src="bp",
                            mathlib_cache=False)
    return MetricsConfig(project=project)


def test_lake_build_blueprint_facet_runs_second_command(tmp_path, monkeypatch):
    """blueprint_facet=True: after the main build succeeds, `lake build :blueprint` must run too:
    a package facet registered by LeanArchitect that a bare `lake build` does not trigger
    (see the leanarchitect provider docstring)."""
    calls = []

    def fake_run(cmd, cwd, timeout):
        calls.append(cmd)
        return runner.CmdResult(True, "")

    monkeypatch.setattr(runner, "_run", fake_run)
    lake_build(tmp_path, _cfg(), blueprint_facet=True)
    assert calls == [["lake", "build"], ["lake", "build", ":blueprint"]]


def test_lake_build_no_facet_runs_only_base_build(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, cwd, timeout):
        calls.append(cmd)
        return runner.CmdResult(True, "")

    monkeypatch.setattr(runner, "_run", fake_run)
    lake_build(tmp_path, _cfg(), blueprint_facet=False)
    assert calls == [["lake", "build"]]


def test_lake_build_facet_failure_is_step_error(tmp_path, monkeypatch):
    """A facet build failure is an infrastructure problem (not a compile failure of the patch under check), loud-fail."""
    import pytest

    def fake_run(cmd, cwd, timeout):
        ok = cmd != ["lake", "build", ":blueprint"]
        return runner.CmdResult(ok, "" if ok else "facet boom")

    monkeypatch.setattr(runner, "_run", fake_run)
    with pytest.raises(runner.StepError, match="blueprint facet"):
        lake_build(tmp_path, _cfg(), blueprint_facet=True)
