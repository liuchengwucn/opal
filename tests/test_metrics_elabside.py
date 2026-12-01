"""elabside unit tests: module-name mapping, aggregation, failure paths, guardrails, cache key. No real Lean is started."""
import json
from pathlib import Path

import pytest

from opal.contract.config import ProjectConfig
from opal.metrics import elabside
from opal.metrics.config import MetricsConfig
from opal.metrics.runner import CmdResult, StepError


def _cfg(**over):
    proj = ProjectConfig(name="t", root_modules=["M"], blueprint_src="bp")
    return MetricsConfig(project=proj, **over)


def _mod_out(cmd) -> tuple[str, Path]:
    # argv contract of elabside._measure_one: [..., mod, src, out_json, opts_json]
    return cmd[-4], Path(cmd[-2])


def test_module_source_mapping(tmp_path):
    assert (elabside.module_source(tmp_path, "M.Sub.File")
            == tmp_path / "M" / "Sub" / "File.lean")
    # root module "M" -> M.lean works as well
    assert elabside.module_source(tmp_path, "M") == tmp_path / "M.lean"


def test_resolve_jobs_default_capped():
    assert 1 <= elabside._resolve_jobs(_cfg()) <= 12


def test_resolve_jobs_explicit():
    assert elabside._resolve_jobs(_cfg(elab_jobs=3)) == 3


def test_measure_empty_module_list_fails(tmp_path):
    with pytest.raises(StepError, match="no in-repo modules resolved"):
        elabside.measure_heartbeats(tmp_path, _cfg(), tmp_path / "out", [])


def test_measure_missing_source_fails(tmp_path):
    # The in-repo module sources of the build set must exist; failing to map to a source = misaligned basis, fail loudly
    (tmp_path / "M").mkdir()
    (tmp_path / "M" / "A.lean").write_text("theorem a : True := trivial\n")
    with pytest.raises(StepError, match="source file for build-set module"):
        elabside.measure_heartbeats(tmp_path, _cfg(), tmp_path / "out",
                                    ["M.A", "M.Ghost"])


def test_aggregate_via_fake_run(tmp_path, monkeypatch):
    (tmp_path / "M").mkdir()
    (tmp_path / "M" / "A.lean").write_text("theorem a : True := trivial\n")
    (tmp_path / "M" / "B.lean").write_text("theorem b : True := trivial\n")

    def fake_run(cmd, cwd, timeout):
        mod, out = _mod_out(cmd)
        out.write_text(json.dumps({"module": mod, "total": 10, "misc": 2,
                                   "decls": {f"{mod}.thm": 8}}))
        return CmdResult(True, "")

    monkeypatch.setattr(elabside, "_run", fake_run)
    hb = elabside.measure_heartbeats(tmp_path, _cfg(), tmp_path / "out",
                                     ["M.A", "M.B"])
    assert hb["total"] == 20
    assert set(hb["modules"]) == {"M.A", "M.B"}
    assert hb["decls"]["M.A.thm"] == 8 and hb["decls"]["M.B.thm"] == 8
    assert hb["misc"]["M.B"] == 2


def test_decls_cross_module_same_name_summed(tmp_path, monkeypatch):
    (tmp_path / "M").mkdir()
    (tmp_path / "M" / "A.lean").write_text("theorem a : True := trivial\n")
    (tmp_path / "M" / "B.lean").write_text("theorem b : True := trivial\n")

    def fake_run(cmd, cwd, timeout):
        mod, out = _mod_out(cmd)
        # two modules emit the same declaration name (the legitimate regeneration form of lazy auxiliary lemmas of imported constants) -> summed
        out.write_text(json.dumps({"module": mod, "total": 10, "misc": 2,
                                   "decls": {"shared.eq_1": 8}}))
        return CmdResult(True, "")

    monkeypatch.setattr(elabside, "_run", fake_run)
    hb = elabside.measure_heartbeats(tmp_path, _cfg(), tmp_path / "out",
                                     ["M.A", "M.B"])
    assert hb["decls"]["shared.eq_1"] == 16
    # conservation: total = Σdecls + Σmisc = Σmodules
    assert hb["total"] == 20
    assert (sum(hb["decls"].values()) + sum(hb["misc"].values())
            == hb["total"] == sum(hb["modules"].values()))


def test_single_module_run_failure_names_module(tmp_path, monkeypatch):
    (tmp_path / "M").mkdir()
    (tmp_path / "M" / "A.lean").write_text("theorem a : True := trivial\n")

    monkeypatch.setattr(elabside, "_run",
                        lambda cmd, cwd, timeout: CmdResult(False, "boom"))
    with pytest.raises(StepError, match="M.A"):
        elabside.measure_heartbeats(tmp_path, _cfg(), tmp_path / "out", ["M.A"])


def test_bad_json_output_fails(tmp_path, monkeypatch):
    (tmp_path / "M").mkdir()
    (tmp_path / "M" / "A.lean").write_text("theorem a : True := trivial\n")

    def fake_run(cmd, cwd, timeout):
        _mod_out(cmd)[1].write_text("{not json")
        return CmdResult(True, "")

    monkeypatch.setattr(elabside, "_run", fake_run)
    with pytest.raises(StepError, match="not parseable"):
        elabside.measure_heartbeats(tmp_path, _cfg(), tmp_path / "out", ["M.A"])


def test_lean_options_injected_into_argv(tmp_path, monkeypatch):
    # lakefile.toml [leanOptions] must appear as a JSON object in the last argv position:
    # `lake env` does not apply leanOptions, the script relies on this argument to setOptions before elaboration
    (tmp_path / "M").mkdir()
    (tmp_path / "M" / "A.lean").write_text("theorem a : True := trivial\n")
    (tmp_path / "lakefile.toml").write_text(
        '[leanOptions]\nautoImplicit = false\nmaxSynthPendingDepth = 3\n')
    seen = []

    def fake_run(cmd, cwd, timeout):
        seen.append(cmd)
        mod, out = _mod_out(cmd)
        out.write_text(json.dumps({"module": mod, "total": 1, "misc": 1,
                                   "decls": {}}))
        return CmdResult(True, "")

    monkeypatch.setattr(elabside, "_run", fake_run)
    elabside.measure_heartbeats(tmp_path, _cfg(), tmp_path / "out", ["M.A"])
    assert json.loads(seen[0][-1]) == {"autoImplicit": False,
                                       "maxSynthPendingDepth": 3}


def test_no_lakefile_toml_injects_empty_options(tmp_path, monkeypatch):
    # lakefile.lean project: falls back to an empty object (status quo, the Lean DSL is not parsed)
    (tmp_path / "M").mkdir()
    (tmp_path / "M" / "A.lean").write_text("theorem a : True := trivial\n")
    seen = []

    def fake_run(cmd, cwd, timeout):
        seen.append(cmd)
        mod, out = _mod_out(cmd)
        out.write_text(json.dumps({"module": mod, "total": 1, "misc": 1,
                                   "decls": {}}))
        return CmdResult(True, "")

    monkeypatch.setattr(elabside, "_run", fake_run)
    elabside.measure_heartbeats(tmp_path, _cfg(), tmp_path / "out", ["M.A"])
    assert seen[0][-1] == "{}"


def test_cache_key_distinct_rev(tmp_path):
    p1 = elabside.cached_heartbeats_path(tmp_path, "p", "feature/x", ["M"])
    p2 = elabside.cached_heartbeats_path(tmp_path, "p", "feature_x", ["M"])
    assert p1 != p2 and p1.name.endswith("-hb.json")


def test_resolve_jobs_env_override(monkeypatch):
    monkeypatch.setenv("OPAL_ELAB_JOBS", "2")
    assert elabside._resolve_jobs(_cfg(elab_jobs=8)) == 2
    assert elabside._resolve_jobs(_cfg()) == 2
    monkeypatch.setenv("OPAL_ELAB_JOBS", "")
    assert elabside._resolve_jobs(_cfg(elab_jobs=8)) == 8
