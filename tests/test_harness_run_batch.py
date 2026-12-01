"""run-batch orchestration: skip done / isolate prefetch failures / parallel spawn /
summary exit code. No real episodes: _spawn_run_instance and _prefetch are patched."""
import json
from pathlib import Path

import pytest

from opal.harness import cli as cli_mod
from opal.harness import provision as prov_mod
from opal.harness.cli import main
from tests.test_bench_manifest import _inst, make_data_root

PROFILE = """
cache_dir = "{root}"
[prompts]
code_tokens = "p.md"
[verify]
tier = "fast"
contract_cmd = "c"
metrics_measure_cmd = "m"
metrics_diff_cmd = "d"
"""


def _mk_inst_file(dir_: Path, base_commit: str, project: str = "P") -> str:
    inst = dict(project=project, base_commit=base_commit, toolchain="t",
                source="mined", objectives=["code_tokens"], scope_hint="s",
                scope_strength="module", config="c.toml", repo="",
                budget_usd=1.0,
                human_ref={"commit": "b" * 40, "subject": "x",
                           "delta_R": {"code_tokens": -20}},
                provenance={}, schema_version=2)
    from opal.bench.schema import TaskInstance
    ti = TaskInstance(**inst)
    (dir_ / f"{ti.instance_id}.json").write_text(json.dumps(inst),
                                                  encoding="utf-8")
    return ti.instance_id


def _write_ep(out_root: Path, inst_path: Path, episode_id: str,
              stop_reason: str) -> None:
    """Fake an episode.json following run-instance's layout (input of the
    invalid-sample check)."""
    from opal.bench.schema import load_instance
    ti = load_instance(inst_path)
    d = out_root / f"{ti.public_id}-{episode_id}"
    d.mkdir(parents=True)
    (d / "episode.json").write_text(json.dumps(
        {"agent": {"stop_reason": stop_reason},
         "instance": {"instance_id": ti.instance_id, "agent_view": {}}}),
        encoding="utf-8")


def _ok_prefetch(view, cache_dir):
    return None


def _setup(tmp_path, monkeypatch, spawn_rc=0, prefetch_fail=()):
    idir = tmp_path / "instances"
    idir.mkdir()
    iids = [_mk_inst_file(idir, c * 40) for c in ("1", "2", "3")]
    prof = tmp_path / "prof.toml"
    prof.write_text(PROFILE.format(root=tmp_path), encoding="utf-8")
    calls = []

    def fake_spawn(inst_path, args, log_path, episode_id=None):
        log_path.write_text("stub", encoding="utf-8")
        calls.append(inst_path.name)
        return spawn_rc

    def fake_prefetch(view, cache_dir):
        assert cache_dir == tmp_path
        if view["base_commit"] in prefetch_fail:
            raise prov_mod.ProvisionError("stub: sha missing")

    monkeypatch.setattr(cli_mod, "_spawn_run_instance", fake_spawn)
    monkeypatch.setattr(cli_mod, "_prefetch", fake_prefetch)
    return idir, prof, iids, calls


def test_batch_runs_all_and_exit_zero(tmp_path, monkeypatch):
    idir, prof, iids, calls = _setup(tmp_path, monkeypatch)
    code = main(["run-batch", "--instances", str(idir), "--profile",
                 str(prof), "--out-root", str(tmp_path / "out"),
                 "--jobs", "2"])
    assert code == 0 and len(calls) == 3


def test_batch_skips_done(tmp_path, monkeypatch):
    idir, prof, iids, calls = _setup(tmp_path, monkeypatch)
    ep = tmp_path / "out" / "done-ep"
    ep.mkdir(parents=True)
    (ep / "episode.json").write_text(json.dumps(
        {"status": "clean_pass",
         "instance": {"instance_id": iids[0], "agent_view": {}}}),
        encoding="utf-8")
    code = main(["run-batch", "--instances", str(idir), "--profile",
                 str(prof), "--out-root", str(tmp_path / "out")])
    assert code == 0 and len(calls) == 2


def test_batch_prefetch_failure_isolated(tmp_path, monkeypatch):
    idir, prof, iids, calls = _setup(tmp_path, monkeypatch,
                                     prefetch_fail=("1" * 40,))
    code = main(["run-batch", "--instances", str(idir), "--profile",
                 str(prof), "--out-root", str(tmp_path / "out")])
    assert code == 1 and len(calls) == 2      # the failed instance is not queued


def test_prefetch_provisions_into_a_throwaway_dir(tmp_path, monkeypatch):
    """_prefetch warms the caches through provision_checkout and leaves nothing
    behind."""
    seen = []

    def fake_provision(view, cache_dir, dest, revision="v1.0"):
        assert not dest.exists()
        dest.mkdir(parents=True)
        (dest / "A.lean").write_text("x")
        seen.append(dest)

    monkeypatch.setattr(prov_mod, "provision_checkout", fake_provision)
    cli_mod._prefetch({"project": "P"}, tmp_path)
    assert len(seen) == 1 and not seen[0].exists()


def test_batch_error_exit_code(tmp_path, monkeypatch):
    idir, prof, iids, calls = _setup(tmp_path, monkeypatch, spawn_rc=2)
    code = main(["run-batch", "--instances", str(idir), "--profile",
                 str(prof), "--out-root", str(tmp_path / "out")])
    assert code == 1 and len(calls) == 3


def test_batch_spawn_exception_isolated(tmp_path, monkeypatch):
    # An exception raised by _spawn_run_instance itself (OSError from
    # log_path.open()/subprocess.run, ...) must be caught per instance and not escape
    # pool.map: otherwise the other submitted children keep running but the summary
    # line is never printed and the interpreter exits with 1, indistinguishable from
    # "the batch had no_gain/fail verdicts" (one failing instance never aborts a batch).
    idir, prof, iids, calls = _setup(tmp_path, monkeypatch)
    boom_id = iids[0]

    def fake_spawn(inst_path, args, log_path, episode_id=None):
        calls.append(inst_path.name)
        if inst_path.stem == boom_id:
            raise OSError("boom")
        log_path.write_text("stub", encoding="utf-8")
        return 0

    monkeypatch.setattr(cli_mod, "_spawn_run_instance", fake_spawn)
    code = main(["run-batch", "--instances", str(idir), "--profile",
                 str(prof), "--out-root", str(tmp_path / "out")])
    assert code == 1 and len(calls) == 3      # all three ran, no early abort


def _setup_manifest(tmp_path):
    """Manifest-mode fixture: a public-format data root with one instance."""
    inst = _inst()
    mp = make_data_root(tmp_path / "bench", [inst], name="lite")
    prof = tmp_path / "prof.toml"
    prof.write_text(PROFILE.format(root=tmp_path), encoding="utf-8")
    return inst, mp, prof


def _recording_spawn(calls):
    def fake_spawn(inst_path, args, log_path, episode_id=None):
        log_path.write_text("stub", encoding="utf-8")
        calls.append(inst_path)
        return 0
    return fake_spawn


def test_batch_manifest_path_spawns_instance_files(tmp_path, monkeypatch):
    # Manifest mode: _spawn_run_instance gets <data_root>/instances/<id>.json, with
    # the data root derived from the manifest path
    inst, mp, prof = _setup_manifest(tmp_path)
    calls = []
    monkeypatch.setattr(cli_mod, "_spawn_run_instance", _recording_spawn(calls))
    monkeypatch.setattr(cli_mod, "_prefetch", _ok_prefetch)
    code = main(["run-batch", "--manifest", str(mp), "--profile", str(prof),
                 "--out-root", str(tmp_path / "out"),
                 "--repo-root", str(tmp_path)])
    assert code == 0
    assert calls == [(tmp_path / "bench").resolve() / "instances"
                     / f"{inst.instance_id}.json"]


def test_batch_manifest_name_with_data_root(tmp_path, monkeypatch):
    # A manifest name resolves under --data-root (no download)
    inst, mp, prof = _setup_manifest(tmp_path)
    calls = []
    monkeypatch.setattr(cli_mod, "_spawn_run_instance", _recording_spawn(calls))
    monkeypatch.setattr(cli_mod, "_prefetch", _ok_prefetch)
    code = main(["run-batch", "--manifest", "lite", "--data-root",
                 str(tmp_path / "bench"), "--profile", str(prof),
                 "--out-root", str(tmp_path / "out")])
    assert code == 0
    assert [p.name for p in calls] == [f"{inst.instance_id}.json"]


def test_batch_manifest_sha_mismatch_refuses_loudly(tmp_path, monkeypatch, capsys):
    # Tampered instance file without --skip-mismatch: load_included raises
    # ValueError (input error, not a batch failure) and nothing is spawned.
    inst, mp, prof = _setup_manifest(tmp_path)
    p = tmp_path / "bench" / "instances" / f"{inst.instance_id}.json"
    p.write_text(p.read_text().replace("golf", "GOLF"), encoding="utf-8")
    calls = []
    monkeypatch.setattr(cli_mod, "_spawn_run_instance", _recording_spawn(calls))
    monkeypatch.setattr(cli_mod, "_prefetch", _ok_prefetch)
    rc = main(["run-batch", "--manifest", str(mp), "--profile", str(prof),
               "--out-root", str(tmp_path / "out"),
               "--repo-root", str(tmp_path)])
    assert rc == 2
    assert "sha256 mismatch" in capsys.readouterr().err
    assert calls == []
    # With --skip-mismatch the instance is skipped and the batch runs (empty)
    code = main(["run-batch", "--manifest", str(mp), "--profile", str(prof),
                 "--out-root", str(tmp_path / "out"), "--skip-mismatch"])
    assert code == 0 and calls == []


def test_batch_retries_agent_session_death(tmp_path, monkeypatch):
    # The invalid-sample criterion is agent.stop_reason=="error" in episode.json,
    # regardless of the exit code (the gate still runs after the agent dies, rc can
    # be 0/1/2): a first run with rc=1 is still rerun; the invalid episode directory
    # moves to out_root/failed/ (outside collect_episodes' view), and the rerun's
    # episode_id has an -r2 suffix
    idir, prof, iids, calls = _setup(tmp_path, monkeypatch)
    out = tmp_path / "out"
    seen: dict[str, int] = {}
    eids: dict[str, list] = {}

    def fake_spawn(inst_path, args, log_path, episode_id=None):
        log_path.write_text("stub", encoding="utf-8")
        k = seen.get(inst_path.stem, 0) + 1
        seen[inst_path.stem] = k
        eids.setdefault(inst_path.stem, []).append(episode_id)
        died = inst_path.stem == iids[0] and k == 1
        _write_ep(Path(args.out_root), inst_path, episode_id,
                  "error" if died else "completed")
        return 1 if died else 0

    monkeypatch.setattr(cli_mod, "_spawn_run_instance", fake_spawn)
    code = main(["run-batch", "--instances", str(idir), "--profile",
                 str(prof), "--out-root", str(out)])
    assert code == 0
    assert seen[iids[0]] == 2 and seen[iids[1]] == seen[iids[2]] == 1
    assert eids[iids[0]][1].endswith("-r2")
    failed = list((out / "failed").iterdir())
    assert len(failed) == 1 and (failed[0] / "episode.json").is_file()


def test_batch_retry_disabled_and_gate_error_not_retried(tmp_path, monkeypatch):
    idir, prof, iids, calls = _setup(tmp_path, monkeypatch)
    out = tmp_path / "out"
    seen: dict[str, int] = {}

    def fake_spawn(inst_path, args, log_path, episode_id=None):
        log_path.write_text("stub", encoding="utf-8")
        seen[inst_path.stem] = seen.get(inst_path.stem, 0) + 1
        if inst_path.stem == iids[0]:      # agent session died
            _write_ep(Path(args.out_root), inst_path, episode_id, "error")
            return 2
        # gate-stage error: the agent finished normally; deterministic, not rerun
        _write_ep(Path(args.out_root), inst_path, episode_id, "completed")
        return 2

    monkeypatch.setattr(cli_mod, "_spawn_run_instance", fake_spawn)
    code = main(["run-batch", "--instances", str(idir), "--profile",
                 str(prof), "--out-root", str(out), "--retry-errors", "0"])
    assert code == 1
    assert all(v == 1 for v in seen.values())      # --retry-errors 0: nothing rerun
    assert not (out / "failed").exists()

    # Retries on: a gate error (agent completed) is still not rerun
    out2 = tmp_path / "out2"
    seen.clear()
    code = main(["run-batch", "--instances", str(idir), "--profile",
                 str(prof), "--out-root", str(out2), "--retry-errors", "1"])
    assert code == 1
    assert seen[iids[0]] == 2                      # the dead session was rerun
    assert seen[iids[1]] == seen[iids[2]] == 1     # gate errors were not


def test_batch_retries_bounded(tmp_path, monkeypatch):
    """A session that keeps dying is rerun at most --retry-errors times."""
    idir, prof, iids, calls = _setup(tmp_path, monkeypatch)
    out = tmp_path / "out"
    seen: dict[str, int] = {}

    def fake_spawn(inst_path, args, log_path, episode_id=None):
        log_path.write_text("stub", encoding="utf-8")
        seen[inst_path.stem] = seen.get(inst_path.stem, 0) + 1
        _write_ep(Path(args.out_root), inst_path, episode_id, "error")
        return 2

    monkeypatch.setattr(cli_mod, "_spawn_run_instance", fake_spawn)
    code = main(["run-batch", "--instances", str(idir), "--profile",
                 str(prof), "--out-root", str(out), "--retry-errors", "2"])
    assert code == 1
    assert all(v == 3 for v in seen.values())      # first run + 2 retries


def test_batch_project_interleave_and_mutexes(tmp_path, monkeypatch):
    # (1) same-project mutual exclusion (2) global heavy-class mutual exclusion
    # (3) round-robin interleaving of the queue by project
    import threading
    import time as time_mod

    from opal.bench.schema import load_instance
    idir = tmp_path / "instances"
    idir.mkdir()
    _mk_inst_file(idir, "1" * 40, project="P")
    _mk_inst_file(idir, "2" * 40, project="P")
    _mk_inst_file(idir, "3" * 40, project="Q")
    _mk_inst_file(idir, "4" * 40, project="Q")
    _mk_inst_file(idir, "5" * 40, project="R")
    prof = tmp_path / "prof.toml"
    prof.write_text('heavy_projects = ["P", "Q"]\n'
                    + PROFILE.format(root=tmp_path), encoding="utf-8")
    lock = threading.Lock()
    active: dict[str, int] = {}
    heavy_now = 0
    violations: list[str] = []
    order: list[str] = []

    def fake_spawn(inst_path, args, log_path, episode_id=None):
        nonlocal heavy_now
        proj = load_instance(inst_path).project
        with lock:
            order.append(proj)
            active[proj] = active.get(proj, 0) + 1
            if active[proj] > 1:
                violations.append(f"proj:{proj}")
            if proj in ("P", "Q"):
                heavy_now += 1
                if heavy_now > 1:
                    violations.append(f"heavy:{proj}")
        time_mod.sleep(0.02)
        with lock:
            active[proj] -= 1
            if proj in ("P", "Q"):
                heavy_now -= 1
        log_path.write_text("stub", encoding="utf-8")
        return 0

    monkeypatch.setattr(cli_mod, "_spawn_run_instance", fake_spawn)
    monkeypatch.setattr(cli_mod, "_prefetch", _ok_prefetch)
    code = main(["run-batch", "--instances", str(idir), "--profile",
                 str(prof), "--out-root", str(tmp_path / "out"),
                 "--jobs", "4"])
    assert code == 0 and not violations and len(order) == 5
    # round-robin: with jobs=1 the order rotates through projects (P,Q,R,P,Q)
    order.clear()
    code = main(["run-batch", "--instances", str(idir), "--profile",
                 str(prof), "--out-root", str(tmp_path / "out-serial"),
                 "--jobs", "1"])
    assert code == 0 and order == ["P", "Q", "R", "P", "Q"]
