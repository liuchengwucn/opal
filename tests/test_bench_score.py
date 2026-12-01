"""score: join, latest-wins, ratio convention, not-run rows visible."""
import json
import os
from dataclasses import asdict
from pathlib import Path

import pytest

from opal.bench.schema import TaskInstance
from opal.bench.score import collect_episodes, run_score, score_row

SHA = "a" * 40


def _mk_instance(**kw):
    # Minimal mined instance: human delta_R code_tokens = -20, so ratio = -10/-20 = 0.5.
    base = dict(project="P", base_commit=SHA, toolchain="t",
               source="mined", objectives=["code_tokens"], scope_hint="s",
               scope_strength="module", config="c.toml",
               human_ref={"commit": "b" * 40, "subject": "x",
                          "delta_R": {"code_tokens": -20}})
    base.update(kw)
    return TaskInstance(**base)


def _write_ep(root: Path, name: str, iid: str, status: str,
              delta: int | None, cost=0.5, mtime=None,
              stop_reason="completed"):
    d = root / name
    d.mkdir(parents=True)
    gate = {"delta_R": {"code_tokens": delta}} if delta is not None else None
    (d / "episode.json").write_text(json.dumps(
        {"status": status, "instance": {"instance_id": iid, "agent_view": {}},
         "gate": gate,
         "agent": {"cost_usd": cost, "stop_reason": stop_reason}}),
        encoding="utf-8")
    if mtime is not None:
        os.utime(d / "episode.json", (mtime, mtime))


def test_score_end_to_end(tmp_path):
    inst = _mk_instance()          # human delta_R: code_tokens -20
    idir = tmp_path / "instances"
    idir.mkdir()
    (idir / f"{inst.instance_id}.json").write_text(
        json.dumps(asdict(inst)), encoding="utf-8")
    eps = tmp_path / "eps"
    _write_ep(eps, "e1", inst.instance_id, "clean_pass", -10)
    out = tmp_path / "r.md"
    summary = run_score(eps, idir, out)
    assert summary["accepted"] == 1 and summary["median_ratio"] == 0.5
    text = out.read_text()
    assert inst.instance_id in text and "0.50" in text
    assert "completed" in text


def test_latest_episode_wins(tmp_path):
    # Directory names follow the run-instance convention
    # (public_id-YYYYmmdd-HHMMSS): "latest" is the timestamp suffix of the
    # directory name, not filesystem mtime.
    _write_ep(tmp_path, "i1-20250101-000000", "i1", "fail", -1)
    _write_ep(tmp_path, "i1-20250101-000100", "i1", "clean_pass", -10)
    eps = collect_episodes(tmp_path)
    assert eps["i1"]["status"] == "clean_pass"


def test_latest_wins_even_if_worse_status(tmp_path):
    """"Latest wins" is not "best wins": the directory with the larger
    timestamp wins even if its status is worse; the join never cherry-picks.
    This also pins that collect_episodes uses directory names, not mtime."""
    _write_ep(tmp_path, "i1-20250101-000000", "i1", "clean_pass", -10)
    _write_ep(tmp_path, "i1-20250101-000100", "i1", "fail", -1)
    eps = collect_episodes(tmp_path)
    assert eps["i1"]["status"] == "fail"


def test_ratio_zero_when_gate_failed():
    inst = _mk_instance()
    row = score_row(inst, {"status": "no_gain",
                           "gate": {"delta_R": {"code_tokens": -3}},
                           "agent": {"cost_usd": 1.0,
                                     "stop_reason": "max_turns"}})
    assert row["ratio"] == 0.0 and row["agent_delta"] == -3
    assert row["stop_reason"] == "max_turns"


def test_unknown_cost_excluded_and_counted(tmp_path):
    """An early-crashed episode (agent block None) has unknown cost, not 0:
    it must not be swallowed by `or 0`, which would understate total cost.
    It is excluded from the total and reported via unknown_cost_count."""
    inst = _mk_instance()
    idir = tmp_path / "instances"
    idir.mkdir()
    (idir / f"{inst.instance_id}.json").write_text(
        json.dumps(asdict(inst)), encoding="utf-8")
    eps = tmp_path / "eps"
    d = eps / "e1-20250101-000000"
    d.mkdir(parents=True)
    (d / "episode.json").write_text(json.dumps(
        {"status": "error",
         "instance": {"instance_id": inst.instance_id, "agent_view": {}},
         "gate": None, "agent": None}), encoding="utf-8")
    out = tmp_path / "r.md"
    summary = run_score(eps, idir, out)
    assert summary["total_cost_usd"] == 0.0
    assert summary["unknown_cost_count"] == 1
    assert "unknown cost" in out.read_text()


def test_not_run_row_visible(tmp_path):
    inst = _mk_instance()
    idir = tmp_path / "instances"
    idir.mkdir()
    (idir / f"{inst.instance_id}.json").write_text(
        json.dumps(asdict(inst)), encoding="utf-8")
    out = tmp_path / "r.md"
    summary = run_score(tmp_path / "no-eps", idir, out)
    assert summary["run"] == 0
    assert "not-run" in out.read_text()


def test_score_manifest_mode_and_strata(tmp_path):
    """Manifest mode: only listed instances, each sha256-verified; the report
    ends with a strata section."""
    from tests.test_bench_manifest import _inst, make_data_root

    inst = _inst()                       # pfr / mined / code_tokens / module
    mp = make_data_root(tmp_path, [inst])
    eps = tmp_path / "eps"
    _write_ep(eps, f"{inst.public_id}-20250101-000000", inst.instance_id,
              "clean_pass", 10)
    out = tmp_path / "r.md"
    # data_root defaults to the directory containing manifests/
    summary = run_score(eps, None, out, manifest_path=mp)
    assert summary["instances"] == 1
    text = out.read_text()
    assert "## Strata" in text
    assert "| pfr | mined | code_tokens | module | 1 | 1 |" in text
    assert run_score(eps, None, out, manifest_path=mp,
                     data_root=tmp_path)["instances"] == 1
    # Tampered instance file -> sha mismatch, refuse to score
    p = tmp_path / "instances" / f"{inst.instance_id}.json"
    p.write_text(p.read_text().replace("golf", "GOLF"), encoding="utf-8")
    with pytest.raises(ValueError, match="sha256 mismatch"):
        run_score(eps, None, out, manifest_path=mp)


def _write_hb_ep(root: Path, name: str, iid: str, delta: int, base: int):
    d = root / name
    d.mkdir(parents=True)
    (d / "episode.json").write_text(json.dumps(
        {"status": "clean_pass",
         "instance": {"instance_id": iid, "agent_view": {}},
         "gate": {"delta_R": {"elab_heartbeats": delta},
                  "base_R": {"elab_heartbeats": base}},
         "agent": {"cost_usd": 0.5, "stop_reason": "completed"}}),
        encoding="utf-8")


def test_heartbeats_noise_truncation(tmp_path):
    """An "improvement" of a noisy component within the floor is truncated:
    the row keeps the raw Δ, is marked noise_truncated, and the summary
    counts it; above the floor it is not truncated. The REL term scales with
    base (0.1% × base wins over ABS when larger)."""
    inst = _mk_instance(source="wild", objectives=["elab_heartbeats"],
                        human_ref=None)
    idir = tmp_path / "instances"
    idir.mkdir()
    (idir / f"{inst.instance_id}.json").write_text(
        json.dumps(asdict(inst)), encoding="utf-8")
    eps = tmp_path / "eps"
    # base 1M -> floor max(10000, 1000) = 10000; Δ=-5000 is within the band
    _write_hb_ep(eps, "e1", inst.instance_id, -5000, 1_000_000)
    out = tmp_path / "r.md"
    summary = run_score(eps, idir, out)
    assert summary["noise_truncated"] == 1
    text = out.read_text()
    assert "-5000 ≈0 (within noise)" in text      # raw Δ kept
    # Above the floor: Δ=-50000 is not truncated
    import shutil
    shutil.rmtree(eps)
    _write_hb_ep(eps, "e2", inst.instance_id, -50_000, 1_000_000)
    assert run_score(eps, idir, out)["noise_truncated"] == 0
    # Large base: base 100M -> REL floor 100_000, Δ=-50000 is back in the band
    shutil.rmtree(eps)
    _write_hb_ep(eps, "e3", inst.instance_id, -50_000, 100_000_000)
    assert run_score(eps, idir, out)["noise_truncated"] == 1


def test_heartbeats_truncated_ratio_zero(tmp_path):
    """A truncated noisy component on a mined instance gets ratio 0 (no
    headroom credit for noise)."""
    inst = _mk_instance(objectives=["elab_heartbeats"],
                        human_ref={"commit": "b" * 40, "subject": "perf",
                                   "delta_R": {"elab_heartbeats": -200_000}})
    idir = tmp_path / "instances"
    idir.mkdir()
    (idir / f"{inst.instance_id}.json").write_text(
        json.dumps(asdict(inst)), encoding="utf-8")
    eps = tmp_path / "eps"
    _write_hb_ep(eps, "e1", inst.instance_id, -5000, 1_000_000)
    summary = run_score(eps, idir, tmp_path / "r.md")
    assert summary["median_ratio"] == 0.0
