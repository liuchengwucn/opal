"""CLI termination paths and cache semantics (no Lean toolchain needed).

Error path: on exit 2 the artifacts must contain an error verdict, and stale artifacts must be removed.
base/patch contain only a blueprint directory and are not lake projects: lake build either does not exist as a
command (StepError) or exits non-zero (base-build-fail), and both paths should exit 2.

Cache path: the only monkeypatched external boundary is runner.lake_build,
used to assert that "a cache hit never rebuilds base".
"""
import json

import pytest

from opal.contract import runner
from opal.contract.cli import main as cli_main

#: Minimal valid shape of a fingerprint JSON (empty repository)
EMPTY_FP = {"anchors": [], "defHashes": {}, "declHashes": {}, "localDeclCount": 0,
            "sorryDepCount": 0, "anchorStatus": {}}


def _make_checkout(root):
    tex = root / "blueprint" / "src" / "content.tex"
    tex.parent.mkdir(parents=True)
    tex.write_text(r"\lean{Foo.bar}", encoding="utf-8")


def _write_cfg(tmp_path, name):
    cfg = tmp_path / "cfg.toml"
    cfg.write_text(
        f'name = "{name}"\n'
        'root_modules = ["Foo"]\n'
        'blueprint_src = "blueprint/src"\n'
        "build_timeout_sec = 60\n"
        "fingerprint_timeout_sec = 60\n"
        "mathlib_cache = false\n",
        encoding="utf-8",
    )
    return cfg


def test_error_path_writes_error_verdict_and_clears_stale(tmp_path):
    base, patch, out = tmp_path / "base", tmp_path / "patch", tmp_path / "out"
    _make_checkout(base)
    _make_checkout(patch)
    out.mkdir()
    cfg = _write_cfg(tmp_path, "cli-error-test")

    # Plant stale pass artifacts from a previous run: they must not survive an error exit
    (out / "verdict.json").write_text(json.dumps({"status": "pass"}))
    (out / "report.md").write_text("# stale PASS report\n")

    rc = cli_main(["check", "--config", str(cfg),
                   "--base", str(base), "--patch", str(patch),
                   "--out-dir", str(out)])

    assert rc == 2
    verdict = json.loads((out / "verdict.json").read_text())
    assert verdict["status"] == "error"
    assert verdict["reason"]
    report = (out / "report.md").read_text()
    assert "ERROR" in report
    assert "stale PASS report" not in report


def test_bad_config_is_error_not_fail(tmp_path):
    """A bad --config is an infrastructure problem: exit 2 + error verdict, it must never become a fail."""
    base, patch, out = tmp_path / "base", tmp_path / "patch", tmp_path / "out"
    _make_checkout(base)
    _make_checkout(patch)
    bad_cfg = tmp_path / "bad.toml"
    bad_cfg.write_text("this is not toml [[[", encoding="utf-8")

    rc = cli_main(["check", "--config", str(bad_cfg),
                   "--base", str(base), "--patch", str(patch),
                   "--out-dir", str(out)])

    assert rc == 2
    assert json.loads((out / "verdict.json").read_text())["status"] == "error"


def test_cache_hit_skips_base_build(tmp_path, monkeypatch):
    """On a cache hit (new shape: fingerprint+modules) base must not be built again."""
    base, patch, out = tmp_path / "base", tmp_path / "patch", tmp_path / "out"
    _make_checkout(base)
    _make_checkout(patch)
    cfg = _write_cfg(tmp_path, "cli-cache-test")

    cache = runner.cached_fingerprint_path(out, "cli-cache-test", "rev1", ["Foo"])
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"fingerprint": EMPTY_FP, "modules": ["Foo"]}))

    calls = []

    def fake_lake_build(checkout, _cfg, **_kw):
        calls.append(checkout)
        assert checkout != base.resolve(), "base must not be built again after a cache hit"
        return runner.CmdResult(False, "patch build boom")

    monkeypatch.setattr(runner, "lake_build", fake_lake_build)

    rc = cli_main(["check", "--config", str(cfg),
                   "--base", str(base), "--patch", str(patch),
                   "--out-dir", str(out), "--base-rev", "rev1"])

    assert calls == [patch.resolve()]          # only patch was built
    assert rc == 1                             # patch build failure = fail (rule 8)
    verdict = json.loads((out / "verdict.json").read_text())
    assert verdict["status"] == "fail"
    assert 8 in {v["rule"] for v in verdict["violations"]}


def test_old_cache_shape_is_miss(tmp_path, monkeypatch):
    """An old-shape cache (bare fingerprint, no modules) counts as a miss: base is built again."""
    base, patch, out = tmp_path / "base", tmp_path / "patch", tmp_path / "out"
    _make_checkout(base)
    _make_checkout(patch)
    cfg = _write_cfg(tmp_path, "cli-cache-test")

    cache = runner.cached_fingerprint_path(out, "cli-cache-test", "rev1", ["Foo"])
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps(EMPTY_FP))     # old shape: bare fingerprint

    calls = []

    def fake_lake_build(checkout, _cfg, **_kw):
        calls.append(checkout)
        return runner.CmdResult(False, "base build boom")

    monkeypatch.setattr(runner, "lake_build", fake_lake_build)

    rc = cli_main(["check", "--config", str(cfg),
                   "--base", str(base), "--patch", str(patch),
                   "--out-dir", str(out), "--base-rev", "rev1"])

    assert calls == [base.resolve()]           # miss -> build base first (and fail there)
    assert rc == 2
    assert json.loads((out / "verdict.json").read_text())["status"] == "error"


def test_cache_miss_writes_new_shape(tmp_path, monkeypatch):
    """The cache written back after a miss must have the new shape (fingerprint+modules together)."""
    base, patch, out = tmp_path / "base", tmp_path / "patch", tmp_path / "out"
    _make_checkout(base)
    _make_checkout(patch)
    cfg = _write_cfg(tmp_path, "cli-cache-test")

    monkeypatch.setattr(runner, "lake_build",
                        lambda checkout, _cfg, **_kw: runner.CmdResult(True, ""))
    monkeypatch.setattr(runner, "leanchecker",
                        lambda checkout, _cfg: runner.CmdResult(True, ""))
    monkeypatch.setattr(runner, "fingerprint",
                        lambda checkout, aj, oj, _cfg: dict(EMPTY_FP))
    monkeypatch.setattr(runner, "build_module_set", lambda checkout: {"Foo"})

    rc = cli_main(["check", "--config", str(cfg),
                   "--base", str(base), "--patch", str(patch),
                   "--out-dir", str(out), "--base-rev", "rev1"])

    assert rc == 0
    cache = runner.cached_fingerprint_path(out, "cli-cache-test", "rev1", ["Foo"])
    cached = json.loads(cache.read_text())
    assert cached == {"fingerprint": EMPTY_FP, "modules": ["Foo"]}


def test_fp_base_only_prepares_cache_without_patch(tmp_path, monkeypatch):
    """--fp-base-only: only build/fingerprint base and write the cache, without touching patch or writing a verdict
    (the trusted producer side of a cross-episode shared cache warm-up)."""
    base, patch, out = tmp_path / "base", tmp_path / "patch", tmp_path / "out"
    _make_checkout(base)
    _make_checkout(patch)
    cfg = _write_cfg(tmp_path, "cli-fpbase-test")

    calls = []

    def fake_lake_build(checkout, _cfg, **_kw):
        calls.append(checkout)
        return runner.CmdResult(True, "")

    def no_patch_touch(checkout, _cfg):
        raise AssertionError("fp-base-only must not touch the patch side")

    monkeypatch.setattr(runner, "lake_build", fake_lake_build)
    monkeypatch.setattr(runner, "fingerprint",
                        lambda checkout, aj, oj, _cfg: dict(EMPTY_FP))
    monkeypatch.setattr(runner, "build_module_set", lambda checkout: {"Foo"})
    monkeypatch.setattr(runner, "leanchecker", no_patch_touch)

    rc = cli_main(["check", "--config", str(cfg),
                   "--base", str(base), "--patch", str(patch),
                   "--out-dir", str(out), "--base-rev", "rev1",
                   "--fp-base-only"])

    assert rc == 0
    assert calls == [base.resolve()]              # only base was built
    cache = runner.cached_fingerprint_path(out, "cli-fpbase-test", "rev1",
                                           ["Foo"])
    assert json.loads(cache.read_text()) == {"fingerprint": EMPTY_FP,
                                             "modules": ["Foo"]}
    assert not (out / "verdict.json").exists()    # the authoritative verdict is left to the full check


def test_fp_base_only_cache_hit_is_noop(tmp_path, monkeypatch):
    """--fp-base-only hitting the cache: no build, no overwrite, exits immediately."""
    base, patch, out = tmp_path / "base", tmp_path / "patch", tmp_path / "out"
    _make_checkout(base)
    _make_checkout(patch)
    cfg = _write_cfg(tmp_path, "cli-fpbase-test")
    cache = runner.cached_fingerprint_path(out, "cli-fpbase-test", "rev1",
                                           ["Foo"])
    cache.parent.mkdir(parents=True)
    cache.write_text(json.dumps({"fingerprint": EMPTY_FP, "modules": ["Foo"]}))

    def no_build(checkout, _cfg, **_kw):
        raise AssertionError("a cache hit must not build")

    monkeypatch.setattr(runner, "lake_build", no_build)

    rc = cli_main(["check", "--config", str(cfg),
                   "--base", str(base), "--patch", str(patch),
                   "--out-dir", str(out), "--base-rev", "rev1",
                   "--fp-base-only"])
    assert rc == 0


def test_leanarchitect_base_without_build_tex_is_step_error(tmp_path, monkeypatch):
    """leanarchitect anchor extraction needs a base that has built the reverse-generated TeX; when the base build
    "succeeds" (mocked here) but the .lake artifacts are actually missing, an empty anchor set must never be
    produced silently: it has to fail loudly as an error verdict."""
    base, patch, out = tmp_path / "base", tmp_path / "patch", tmp_path / "out"
    _make_checkout(base)
    _make_checkout(patch)
    cfg = tmp_path / "cfg.toml"
    cfg.write_text(
        'name = "cli-la-test"\n'
        'root_modules = ["Foo"]\n'
        'blueprint_src = "blueprint/src"\n'
        'frontend = "leanarchitect"\n'
        "build_timeout_sec = 60\n"
        "fingerprint_timeout_sec = 60\n"
        "mathlib_cache = false\n",
        encoding="utf-8",
    )

    monkeypatch.setattr(runner, "lake_build",
                        lambda checkout, _cfg, **_kw: runner.CmdResult(True, ""))

    rc = cli_main(["check", "--config", str(cfg),
                   "--base", str(base), "--patch", str(patch),
                   "--out-dir", str(out)])

    assert rc == 2
    verdict = json.loads((out / "verdict.json").read_text())
    assert verdict["status"] == "error"
    assert "leanarchitect" in verdict["reason"]


def test_scope_mode_passed_to_guards(tmp_path, monkeypatch):
    """--scope-mode is passed through to guards.run_guards (the only entry point of the scope check switch)."""
    from opal.contract import guards

    base, patch, out = tmp_path / "base", tmp_path / "patch", tmp_path / "out"
    _make_checkout(base)
    _make_checkout(patch)
    cfg = _write_cfg(tmp_path, "cli-scope-test")

    monkeypatch.setattr(runner, "lake_build",
                        lambda checkout, _cfg, **_kw: runner.CmdResult(True, ""))
    monkeypatch.setattr(runner, "leanchecker",
                        lambda checkout, _cfg: runner.CmdResult(True, ""))
    monkeypatch.setattr(runner, "fingerprint",
                        lambda checkout, aj, oj, _cfg: dict(EMPTY_FP))
    monkeypatch.setattr(runner, "build_module_set", lambda checkout: {"Foo"})

    calls = []

    def fake_run_guards(base, patch, *, scope_mode="off"):
        calls.append(scope_mode)
        return []

    monkeypatch.setattr(guards, "run_guards", fake_run_guards)

    rc = cli_main(["check", "--config", str(cfg),
                   "--base", str(base), "--patch", str(patch),
                   "--out-dir", str(out), "--scope-mode", "proof-body-only"])

    assert rc == 0
    assert calls == ["proof-body-only"]


def test_scope_mode_reaches_verdict_as_rule9(tmp_path, monkeypatch):
    """End-to-end coverage of the scope_mode pass-through leg of evaluate: base/patch fingerprints have different
    declHashes, and with --scope-mode proof-body-only verdict.json must contain one rule 9 violation;
    if the call site mistyped scope_mode as "off", this test would fail."""
    base, patch, out = tmp_path / "base", tmp_path / "patch", tmp_path / "out"
    _make_checkout(base)
    _make_checkout(patch)
    cfg = _write_cfg(tmp_path, "cli-scope-rule9-test")

    monkeypatch.setattr(runner, "lake_build",
                        lambda checkout, _cfg, **_kw: runner.CmdResult(True, ""))
    monkeypatch.setattr(runner, "leanchecker",
                        lambda checkout, _cfg: runner.CmdResult(True, ""))
    monkeypatch.setattr(runner, "build_module_set", lambda checkout: {"Foo"})

    def fake_fingerprint(checkout, aj, oj, _cfg):
        fp = dict(EMPTY_FP)
        fp["declHashes"] = {"A": "1"} if oj.name == "fp_base.json" else {"A": "2"}
        return fp

    monkeypatch.setattr(runner, "fingerprint", fake_fingerprint)

    rc = cli_main(["check", "--config", str(cfg),
                   "--base", str(base), "--patch", str(patch),
                   "--out-dir", str(out), "--scope-mode", "proof-body-only"])

    assert rc == 1
    verdict = json.loads((out / "verdict.json").read_text())
    assert verdict["status"] == "fail"
    assert any(v["rule"] == 9 for v in verdict["violations"])


def test_patch_with_lake_build_warns(tmp_path, capsys):
    """Warn when patch carries .lake/build (stale oleans may mask a rule 6 shrinkage);
    .lake/packages alone (dependency artifacts pre-populated on purpose by the harness) does not warn."""
    base, patch, out = tmp_path / "base", tmp_path / "patch", tmp_path / "out"
    _make_checkout(base)
    _make_checkout(patch)
    (patch / ".lake" / "packages").mkdir(parents=True)
    cfg = _write_cfg(tmp_path, "cli-warn-test")
    argv = ["check", "--config", str(cfg),
            "--base", str(base), "--patch", str(patch), "--out-dir", str(out)]

    # lake is not mocked: a missing command / failure both exit through error, and the warning must already have been printed before that
    rc = cli_main(argv)
    assert rc == 2
    assert "carries .lake/build" not in capsys.readouterr().err   # packages alone does not warn

    (patch / ".lake" / "build").mkdir()
    rc = cli_main(argv)
    assert rc == 2
    assert "warn: patch checkout carries .lake/build" in capsys.readouterr().err
