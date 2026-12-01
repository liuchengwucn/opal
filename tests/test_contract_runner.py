import pytest

from opal.contract import runner
from opal.contract.config import ProjectConfig
from opal.contract.runner import (
    StepError,
    build_module_set,
    cached_fingerprint_path,
    lake_build,
    toolchain_version,
)


def _cfg():
    return ProjectConfig(name="p", root_modules=["P"], blueprint_src="bp",
                         mathlib_cache=False)


def test_lake_build_blueprint_facet_runs_second_command(tmp_path, monkeypatch):
    """blueprint_facet=True: after the main build succeeds, `lake build :blueprint` must run too
    (a package facet registered by LeanArchitect; a bare `lake build` does not trigger it)."""
    calls = []

    def fake_run(cmd, cwd, timeout):
        calls.append(cmd)
        return runner.CmdResult(True, "")

    monkeypatch.setattr(runner, "_run", fake_run)
    r = lake_build(tmp_path, _cfg(), blueprint_facet=True)
    assert calls == [["lake", "build"], ["lake", "build", ":blueprint"]]
    assert r.ok


def test_lake_build_no_facet_runs_only_base_build(tmp_path, monkeypatch):
    calls = []

    def fake_run(cmd, cwd, timeout):
        calls.append(cmd)
        return runner.CmdResult(True, "")

    monkeypatch.setattr(runner, "_run", fake_run)
    lake_build(tmp_path, _cfg(), blueprint_facet=False)
    assert calls == [["lake", "build"]]


def test_lake_build_facet_failure_is_step_error(tmp_path, monkeypatch):
    def fake_run(cmd, cwd, timeout):
        ok = cmd != ["lake", "build", ":blueprint"]
        return runner.CmdResult(ok, "" if ok else "facet boom")

    monkeypatch.setattr(runner, "_run", fake_run)
    with pytest.raises(StepError, match="blueprint facet"):
        lake_build(tmp_path, _cfg(), blueprint_facet=True)


def test_lake_build_main_build_failure_skips_facet(tmp_path, monkeypatch):
    """When the main build fails (a rule 8 fail), the facet build must not run."""
    calls = []

    def fake_run(cmd, cwd, timeout):
        calls.append(cmd)
        return runner.CmdResult(False, "main build boom")

    monkeypatch.setattr(runner, "_run", fake_run)
    r = lake_build(tmp_path, _cfg(), blueprint_facet=True)
    assert calls == [["lake", "build"]]
    assert not r.ok


def test_lake_build_sigkill_is_step_error(tmp_path, monkeypatch):
    """A cgroup OOM / signal kill (rc=137/negative) is a resource infrastructure problem: it must not be
    passed to the verdict layer as ok=False and recorded as a rule 8 violation (spurious fail with an empty log)."""
    monkeypatch.setattr(runner, "_run",
                        lambda cmd, cwd, timeout: runner.CmdResult(False, "", 137))
    with pytest.raises(StepError, match="was killed by a signal"):
        lake_build(tmp_path, _cfg())


def test_leanchecker_sigkill_is_step_error(tmp_path, monkeypatch):
    (tmp_path / "lean-toolchain").write_text("leanprover/lean4:v4.32.0\n")
    monkeypatch.setattr(runner, "_run",
                        lambda cmd, cwd, timeout, **kw: runner.CmdResult(False, "", -9))
    with pytest.raises(StepError, match="was killed by a signal"):
        runner.leanchecker(tmp_path, _cfg())


def test_leanchecker_ordinary_failure_stays_business(tmp_path, monkeypatch):
    """An ordinary non-zero exit (a real kernel rejection) is still a business failure, left to the verdict layer to judge as rule 7."""
    (tmp_path / "lean-toolchain").write_text("leanprover/lean4:v4.32.0\n")
    monkeypatch.setattr(runner, "_run",
                        lambda cmd, cwd, timeout, **kw: runner.CmdResult(
                            False, "kernel rejected: bad axiom", 1))
    r = runner.leanchecker(tmp_path, _cfg())
    assert not r.ok and "kernel rejected" in r.output


def test_leanchecker_caps_lean_num_threads(tmp_path, monkeypatch):
    """Rule 7 must cap LEAN_NUM_THREADS: by default it uses all cores and the peak memory of a big
    repository is inflated by an order of magnitude."""
    (tmp_path / "lean-toolchain").write_text("leanprover/lean4:v4.32.0\n")
    seen = {}

    def fake_run(cmd, cwd, timeout, env=None):
        seen["env"] = env
        return runner.CmdResult(True, "")

    monkeypatch.setattr(runner, "_run", fake_run)
    runner.leanchecker(tmp_path, _cfg())
    assert seen["env"]["LEAN_NUM_THREADS"] == runner.LEANCHECKER_NUM_THREADS
    # inherits the process environment (PATH etc.), only the thread count is overridden
    assert "PATH" in seen["env"]


def test_toolchain_version(tmp_path):
    (tmp_path / "lean-toolchain").write_text("leanprover/lean4:v4.32.0-rc1\n")
    assert toolchain_version(tmp_path) == (4, 32)


def test_toolchain_unparseable(tmp_path):
    (tmp_path / "lean-toolchain").write_text("garbage")
    with pytest.raises(StepError):
        toolchain_version(tmp_path)


def test_build_module_set_both_layouts(tmp_path):
    for rel in ["lean/Foo/Bar.olean", "Foo/Baz.olean"]:
        p = tmp_path / ".lake" / "build" / "lib" / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"")
    assert build_module_set(tmp_path) == {"Foo.Bar", "Foo.Baz"}


def test_build_module_set_missing_lib_raises(tmp_path):
    with pytest.raises(StepError):
        build_module_set(tmp_path)


def test_cached_fingerprint_path_sanitizes_rev(tmp_path):
    p = cached_fingerprint_path(tmp_path, "proj", "feature/x", ["Foo"])
    assert p.parent == tmp_path / "cache"          # the cache is anchored under <out_dir>/cache
    assert p.name.startswith("proj-feature_x.")   # the / in rev is sanitized, no nested directories


def test_cached_fingerprint_path_distinct_revs_never_collide(tmp_path):
    # Distinct revs that look the same after sanitizing (feature/x vs feature_x) must not share a cache file:
    # a collision would silently hit the fingerprint of another rev (regression test)
    a = cached_fingerprint_path(tmp_path, "proj", "feature/x", ["Foo"])
    b = cached_fingerprint_path(tmp_path, "proj", "feature_x", ["Foo"])
    assert a != b
    assert cached_fingerprint_path(tmp_path, "proj", "feature/x", ["Foo"]) == a


def test_cached_fingerprint_path_varies_with_root_modules(tmp_path):
    """Changing the root_modules config must invalidate the cache (both the fingerprint and the build module set change with it)."""
    p1 = cached_fingerprint_path(tmp_path, "proj", "rev1", ["Foo"])
    p2 = cached_fingerprint_path(tmp_path, "proj", "rev1", ["Foo", "Bar"])
    assert p1 != p2


def test_leanchecker_threads_env_override(tmp_path, monkeypatch):
    (tmp_path / "lean-toolchain").write_text("leanprover/lean4:v4.32.0\n")
    seen = {}

    def fake_run(cmd, cwd, timeout, env=None):
        seen["env"] = env
        return runner.CmdResult(True, "")

    monkeypatch.setattr(runner, "_run", fake_run)
    monkeypatch.delenv("OPAL_LEANCHECKER_THREADS", raising=False)
    runner.leanchecker(tmp_path, _cfg())
    assert seen["env"]["LEAN_NUM_THREADS"] == "16"            # default unchanged
    monkeypatch.setenv("OPAL_LEANCHECKER_THREADS", "1")
    runner.leanchecker(tmp_path, _cfg())
    assert seen["env"]["LEAN_NUM_THREADS"] == "1"
    monkeypatch.setenv("OPAL_LEANCHECKER_THREADS", "bogus")
    runner.leanchecker(tmp_path, _cfg())
    assert seen["env"]["LEAN_NUM_THREADS"] == "16"
