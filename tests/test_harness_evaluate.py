"""`opal evaluate`: provisioning is replaced by a tiny fixture tree; the gate runs for
real with the fake contract/metrics scripts from harness_stubs."""
import json
import shutil
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).parent))
from harness_stubs import FAKE_CONTRACT, FAKE_METRICS
from opal.bench.schema import TaskInstance
from opal.harness import evaluate as ev
from opal.harness import provision
from tests.test_bench_manifest import make_data_root

BASE_A = "def a := 1\ndef b := 2\n"                  # 8 tokens
GOOD_PATCH = """\
diff --git a/A.lean b/A.lean
--- a/A.lean
+++ b/A.lean
@@ -1,2 +1 @@
 def a := 1
-def b := 2
"""
BAD_PATCH = GOOD_PATCH.replace("def b := 2", "def zzz := 3")


def _inst(sha: str, peak=None) -> TaskInstance:
    return TaskInstance(
        project="P", base_commit=sha, toolchain="leanprover/lean4:v9.9.9",
        source="mined", objectives=["code_tokens"], scope_hint="A.lean",
        scope_strength="module", config="proj.toml",
        human_ref={"commit": "b" * 40, "subject": "golf",
                   "delta_R": {"code_tokens": -8}},
        peak_mem_gb=peak)


@pytest.fixture
def env(tmp_path, monkeypatch):
    fixture = tmp_path / "fixture"
    fixture.mkdir()
    (fixture / "A.lean").write_text(BASE_A)
    (fixture / "lean-toolchain").write_text("leanprover/lean4:v9.9.9\n")
    calls = []

    def fake_provision(view, cache_dir, dest, revision="v1.0"):
        calls.append(dest)
        shutil.copytree(fixture, dest)
        return dest

    monkeypatch.setattr(provision, "provision_checkout", fake_provision)
    (tmp_path / "fake_contract.py").write_text(FAKE_CONTRACT)
    (tmp_path / "fake_metrics.py").write_text(FAKE_METRICS)
    (tmp_path / "proj.toml").write_text("")
    (tmp_path / "p.md").write_text("unused")
    prof = tmp_path / "prof.toml"
    prof.write_text(f"""
cache_dir = "{tmp_path / 'cache'}"
[prompts]
code_tokens = "p.md"
[verify]
tier = "fast"
contract_cmd = "{{python}} {tmp_path}/fake_contract.py check --config x --base {{base}} --patch {{patch}} --out-dir {{out}}"
metrics_measure_cmd = "{{python}} {tmp_path}/fake_metrics.py measure --config {{project_config}} --checkout {{target}} --tier {{tier}} --out {{out}} --cache-dir {{cache}}"
metrics_diff_cmd = "{{python}} {tmp_path}/fake_metrics.py diff {{base}} {{patch}} --out {{out}}"
""")
    insts = [_inst("1" * 40), _inst("2" * 40, peak=500.0),
             _inst("3" * 40), _inst("4" * 40)]
    mp = make_data_root(tmp_path / "bench", insts, name="lite")
    return tmp_path, prof, mp, [i.instance_id for i in insts], calls


def _preds(path: Path, rows: list[tuple[str, str]], model="m/x") -> Path:
    path.write_text("".join(json.dumps({"instance_id": i, "model_name": model,
                                        "patch": p}) + "\n" for i, p in rows))
    return path


def _main(tmp_path, prof, mp, *extra):
    return ev.main(["--manifest", str(mp), "--profile", str(prof),
                    "--out", str(tmp_path / "out"),
                    "--repo-root", str(tmp_path), *extra])


def test_evaluate_rows_and_report(env):
    tmp_path, prof, mp, ids, calls = env
    preds = _preds(tmp_path / "preds.jsonl",
                   [(ids[0], GOOD_PATCH), (ids[1], GOOD_PATCH),
                    (ids[2], BAD_PATCH), ("nope", GOOD_PATCH)])
    assert _main(tmp_path, prof, mp, "--predictions", str(preds),
                 "--max-mem", "100", "--jobs", "2") == 0
    out = tmp_path / "out" / "m_x"

    ep = json.loads((out / ids[0] / "episode.json").read_text())
    assert ep["status"] == "clean_pass"
    assert ep["episode_schema_version"] == "harness-1"
    assert ep["agent"] is None
    assert ep["prediction"]["model_name"] == "m/x"
    assert ep["gate"]["delta_R"]["code_tokens"] == -4
    assert set(ep["instance"]) == {"instance_id", "agent_view"}
    assert (out / ids[0] / "patch.diff").is_file()
    assert not (out / ids[0] / "gate-src").exists()

    bad = json.loads((out / ids[2] / "episode.json").read_text())
    assert bad["status"] == "patch_apply_failed" and bad["error"]
    assert bad["gate"] is None
    assert not (out / ids[1]).exists()                 # skipped_mem: never run

    report = json.loads((out / "report.json").read_text())
    s = report["summary"]
    assert s["instances"] == 4 and s["evaluated"] == 2
    assert s["accepted"] == 1 and s["clean_pass"] == 1
    assert s["pass_rate"] == 0.5
    assert s["median_ratio"] == 0.5                    # -4 / -8
    assert s["skipped_mem"] == [ids[1]] and s["missing"] == [ids[3]]
    assert s["unknown"] == ["nope"]
    assert s["per_objective"]["code_tokens"]["median_delta_accepted"] == -4
    status = {r["instance_id"]: r["status"] for r in report["rows"]}
    assert status == {ids[0]: "clean_pass", ids[1]: "skipped_mem",
                      ids[2]: "patch_apply_failed", ids[3]: "missing"}
    md = (out / "report.md").read_text()
    assert "excluded" in md and "nope" in md and ids[3] in md

    # Rerun: finished episodes are reused (no provisioning), the error-free
    # patch_apply_failed row too
    n = len(calls)
    assert _main(tmp_path, prof, mp, "--predictions", str(preds),
                 "--max-mem", "100") == 0
    assert len(calls) == n


def test_evaluate_single_patch_and_empty_patch(env):
    tmp_path, prof, mp, ids, calls = env
    empty = tmp_path / "empty.diff"
    empty.write_text("")
    assert _main(tmp_path, prof, mp, "--instance-id", ids[3],
                 "--patch", str(empty)) == 0
    out = tmp_path / "out" / "single"
    ep = json.loads((out / ids[3] / "episode.json").read_text())
    assert ep["status"] == "no_gain"                   # empty patch is gated, not skipped
    s = json.loads((out / "report.json").read_text())["summary"]
    assert s["instances"] == 1 and s["evaluated"] == 1 and s["missing"] == []


def test_evaluate_instance_ids_filter_and_unknown_single(env):
    tmp_path, prof, mp, ids, calls = env
    preds = _preds(tmp_path / "preds.jsonl",
                   [(ids[0], GOOD_PATCH), (ids[2], GOOD_PATCH)])
    assert _main(tmp_path, prof, mp, "--predictions", str(preds),
                 "--instance-ids", ids[0]) == 0
    s = json.loads((tmp_path / "out" / "m_x" / "report.json").read_text())["summary"]
    assert s["instances"] == 1 and s["evaluated"] == 1 and s["accepted"] == 1

    patch = tmp_path / "p.diff"
    patch.write_text(GOOD_PATCH)
    assert _main(tmp_path, prof, mp, "--instance-id", "nope",
                 "--patch", str(patch)) == 2


@pytest.mark.parametrize("argv", [
    [],                                                   # nothing to evaluate
    ["--predictions", "x.jsonl", "--instance-id", "i"],   # both modes
    ["--instance-id", "i"],                               # --patch missing
    ["--predictions", "does-not-exist.jsonl"],            # unreadable input
])
def test_evaluate_usage_errors(env, argv):
    tmp_path, prof, mp, ids, calls = env
    assert _main(tmp_path, prof, mp, *argv) == 2


def test_evaluate_bad_manifest_is_config_error(env):
    tmp_path, prof, mp, ids, calls = env
    preds = _preds(tmp_path / "preds.jsonl", [(ids[0], GOOD_PATCH)])
    assert ev.main(["--predictions", str(preds), "--manifest",
                    str(tmp_path / "missing.json"), "--profile", str(prof),
                    "--repo-root", str(tmp_path)]) == 2


def test_apply_patch_handles_harness_patch_diff(tmp_path):
    """review.unified_diff_trees output (no mode lines) round-trips, including file
    creation and deletion."""
    from opal.harness.review import unified_diff_trees
    base, patched, work = tmp_path / "b", tmp_path / "p", tmp_path / "w"
    for d in (base, patched):
        d.mkdir()
    (base / "A.lean").write_text("a\nb\n")
    (base / "D.lean").write_text("x\n")
    (patched / "A.lean").write_text("a\n")
    (patched / "N.lean").write_text("new\n")
    shutil.copytree(base, work)
    assert ev.apply_patch(work, unified_diff_trees(base, patched)) == (True, "")
    assert sorted(p.name for p in work.rglob("*") if p.is_file()) == ["A.lean", "N.lean"]
    assert (work / "A.lean").read_text() == "a\n"
    assert ev.apply_patch(work, "")[0] is True
    ok, err = ev.apply_patch(work, "garbage\n")
    assert not ok and err


def test_evaluate_prefetch_once_per_clone_before_jobs(env, monkeypatch):
    from opal.harness import cli
    tmp_path, prof, mp, ids, calls = env
    events = []
    monkeypatch.setattr(cli, "_prefetch",
                        lambda view, cache: events.append(
                            ("prefetch", view["base_commit"])))
    orig = ev.evaluate_one
    monkeypatch.setattr(ev, "evaluate_one", lambda *a, **k: (
        events.append(("job",)), orig(*a, **k))[1])
    preds = _preds(tmp_path / "preds.jsonl",
                   [(ids[0], GOOD_PATCH), (ids[2], GOOD_PATCH),
                    (ids[3], "")])
    assert _main(tmp_path, prof, mp, "--predictions", str(preds)) == 0
    pre = [e for e in events if e[0] == "prefetch"]
    assert sorted(pre) == [("prefetch", c * 40) for c in "134"]
    first_job = next(i for i, e in enumerate(events) if e[0] == "job")
    assert all(e[0] == "prefetch" for e in events[:first_job])
    assert len(pre) == 3


def test_evaluate_prefetch_failure_marks_error(env, monkeypatch):
    from opal.harness import cli

    def boom(view, cache):
        raise RuntimeError("no network")
    monkeypatch.setattr(cli, "_prefetch", boom)
    tmp_path, prof, mp, ids, calls = env
    preds = _preds(tmp_path / "preds.jsonl", [(ids[0], GOOD_PATCH)])
    assert _main(tmp_path, prof, mp, "--predictions", str(preds)) == 0
    rows = json.loads((tmp_path / "out" / "m_x" / "report.json").read_text())["rows"]
    assert [r["status"] for r in rows if r["instance_id"] == ids[0]] == ["error"]
