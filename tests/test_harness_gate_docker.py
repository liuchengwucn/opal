"""gate docker provider: a fake docker prepended to PATH (records argv and really
runs the command after mapping container paths back to host paths via the -v
mounts) checks how throwaway containers are assembled: ro/rw mounts, no credential
env, shared cache only on the base side, ulimit/proxy flags, in-container path
rendering, docker kill on timeout."""
import json
import os
import textwrap
from pathlib import Path

from opal.harness.config import HarnessConfig
from opal.harness.gate import run_gate

from tests.test_harness_gate import FAKE_CONTRACT, FAKE_METRICS

# Fake docker: argv is logged as one JSON line per call to $FAKE_DOCKER_LOG; the run
# subcommand parses the -v mounts, maps container paths in the command tokens back
# to host paths (longest prefix first) and really runs it (python3 -> current
# interpreter), passing the exit code through, so the contract's 0/1/2 semantics
# reach the gate via the "container".
FAKE_DOCKER = textwrap.dedent("""\
    #!/usr/bin/env python3
    import json, os, pathlib, subprocess, sys
    args = sys.argv[1:]
    with open(os.environ["FAKE_DOCKER_LOG"], "a") as f:
        f.write(json.dumps(args) + "\\n")
    if args[0] == "kill":
        sys.exit(0)
    assert args[0] == "run", args
    i, mounts, cmd = 1, [], None
    while i < len(args):
        a = args[i]
        if a == "--rm":
            i += 1
        elif a == "-v":
            mounts.append(args[i + 1]); i += 2
        elif a in ("--name", "--ulimit", "-e", "-w", "--add-host", "--user"):
            i += 2
        else:                                  # first non-flag token = image name
            cmd = args[i + 1:]; break
    maps = sorted((m.split(":")[1], m.split(":")[0]) for m in mounts)
    maps.reverse()                             # longest container prefix first
    def mp(tok):
        for cont, host in maps:
            if tok == cont or tok.startswith(cont + "/"):
                return host + tok[len(cont):]
        return tok
    real = [sys.executable if cmd[0] == "python3" else mp(cmd[0])]
    real += [mp(t) for t in cmd[1:]]
    sys.exit(subprocess.run(real).returncode)
""")


def _setup(tmp_path, monkeypatch, verdict="pass", **cfg_over):
    """tmp_path acts as repo_root with src/lean/configs; the fake scripts live in
    src/ (container paths /opt/opal/src/... map back through the mounts), and the
    fake docker is prepended to PATH."""
    for d in ("src", "lean", "configs", "fixture"):
        (tmp_path / d).mkdir()
    (tmp_path / "fixture" / "A.lean").write_text("def a := 1\n")   # 4 token
    (tmp_path / "src" / "fake_contract.py").write_text(FAKE_CONTRACT)
    (tmp_path / "src" / "fake_metrics.py").write_text(FAKE_METRICS)
    (tmp_path / "configs" / "expected_status.txt").write_text(verdict)
    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "docker"
    fake.write_text(FAKE_DOCKER)
    fake.chmod(0o755)
    log = tmp_path / "docker_argv.jsonl"
    monkeypatch.setenv("PATH", f"{bindir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_DOCKER_LOG", str(log))
    kw = dict(
        name="t", source_kind="fixture", source_path="fixture",
        project_config="configs/expected_status.txt", objective="code_tokens",
        prompt_template="p", max_cost_usd=1.0, tier="fast",
        verify_provider="docker", verify_image="opal-harness:test",
        contract_cmd=("{python} /opt/opal/src/fake_contract.py check "
                      "--config {project_config} "
                      "--base {base} --patch {patch} --out-dir {out}"),
        metrics_measure_cmd=("{python} /opt/opal/src/fake_metrics.py measure "
                             "--config {project_config} --checkout {target} "
                             "--tier {tier} --out {out} --cache-dir {cache}"),
        # diff always runs on the host: the template uses host paths + host interpreter
        metrics_diff_cmd=(f"{{python}} {tmp_path}/src/fake_metrics.py diff "
                          "{base} {patch} --out {out}"))
    kw.update(cfg_over)
    return HarnessConfig(**kw), log


def _mkwork(tmp_path, text="def a := 1\ndef b := 2\n"):
    work = tmp_path / "work"
    work.mkdir()
    (work / "A.lean").write_text(text)
    return work


def _runs(log):
    entries = [json.loads(l) for l in log.read_text().splitlines()]
    return ([e for e in entries if e[0] == "run"],
            [e for e in entries if e[0] == "kill"])


def _mounts(entry):
    return [entry[i + 1] for i, a in enumerate(entry) if a == "-v"]


def _envs(entry):
    return [entry[i + 1] for i, a in enumerate(entry) if a == "-e"]


def test_docker_gate_full_flow(tmp_path, monkeypatch):
    cfg, log = _setup(tmp_path, monkeypatch)
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "pass", g.detail
    assert g.delta_R["code_tokens"] == 4                 # the full flow really ran
    assert g.base_R["code_tokens"] == 4
    assert (tmp_path / "verify" / "home").is_dir()        # HOME recreated by run()
    runs, kills = _runs(log)
    # Exactly 4 throwaway containers: contract fingerprint warm-up (--fp-base-only),
    # contract, base measure, patch measure; diff runs on the host
    assert len(runs) == 4 and not kills
    assert all("--rm" in r for r in runs)
    for r in runs:
        m = _mounts(r)
        assert f"{tmp_path}/src:/opt/opal/src:ro" in m
        assert f"{tmp_path}/lean:/opt/opal/lean:ro" in m
        assert f"{tmp_path}/configs:/opt/opal/configs:ro" in m
        assert f"{tmp_path}/verify:/verify" in m         # rw (no :ro suffix)
        assert r[r.index("--ulimit") + 1] == "nofile=65536:65536"
        assert r[r.index("-w") + 1] == "/opt/opal"
        assert r[r.index("--user") + 1] == f"{os.getuid()}:{os.getgid()}"
        # no credentials injected: env is only PYTHONPATH + HOME
        assert sorted(_envs(r)) == sorted(["PYTHONPATH=/opt/opal/src",
                                           "HOME=/verify/home"])


def test_docker_gate_container_path_rendering(tmp_path, monkeypatch):
    cfg, log = _setup(tmp_path, monkeypatch)
    run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    warm, contract, m_base, m_patch = _runs(log)[0]
    assert "--fp-base-only" in warm                      # warm-up only touches base
    assert warm[warm.index("--base-rev") + 1].startswith("tree-")
    assert contract[contract.index("--base") + 1] == "/verify/base"
    assert contract[contract.index("--patch") + 1] == "/verify/patch"
    assert contract[contract.index("--out-dir") + 1] == "/verify/contract"
    assert contract[contract.index("--base-rev") + 1].startswith("tree-")
    assert "--fp-base-only" not in contract
    assert (contract[contract.index("--config") + 1]
            == "/opt/opal/configs/expected_status.txt")
    assert m_base[m_base.index("--checkout") + 1] == "/verify/base"
    assert m_base[m_base.index("--cache-dir") + 1] == "/shared_cache"
    assert m_base[m_base.index("--rev") + 1].startswith("tree-")
    assert m_patch[m_patch.index("--checkout") + 1] == "/verify/patch"
    assert (m_patch[m_patch.index("--cache-dir") + 1]
            == "/verify/metrics/patch_cache")
    assert "--rev" not in m_patch                        # patch never gets a rev


def test_docker_gate_shared_cache_only_base_side(tmp_path, monkeypatch):
    cfg, log = _setup(tmp_path, monkeypatch)
    run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    warm, contract, m_base, m_patch = _runs(log)[0]
    from opal.harness.gate import shared_cache_dir
    shared = shared_cache_dir(cfg, tmp_path)
    assert f"{shared}:/shared_cache" in _mounts(m_base)
    # contract containers (warm-up included) never see the shared cache mount:
    # fingerprint entries are exchanged on the host side only
    assert not any("/shared_cache" in m for m in _mounts(warm))
    assert not any("/shared_cache" in m for m in _mounts(contract))
    assert not any("/shared_cache" in m for m in _mounts(m_patch))
    assert shared.is_dir()               # pre-created on the host, no root-owned mount point


def test_docker_gate_proxy_passthrough(tmp_path, monkeypatch):
    proxy = "http://host.docker.internal:3128"
    cfg, log = _setup(tmp_path, monkeypatch, verify_proxy=proxy)
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "pass"
    for r in _runs(log)[0]:
        assert r[r.index("--add-host") + 1] == "host.docker.internal:host-gateway"
        envs = _envs(r)
        assert f"HTTP_PROXY={proxy}" in envs and f"HTTPS_PROXY={proxy}" in envs
        # still no credentials besides the proxy
        assert sorted(envs) == sorted([f"HTTP_PROXY={proxy}",
                                       f"HTTPS_PROXY={proxy}",
                                       "PYTHONPATH=/opt/opal/src",
                                       "HOME=/verify/home"])


def test_docker_gate_exit_code_passthrough(tmp_path, monkeypatch):
    cfg, log = _setup(tmp_path, monkeypatch, verdict="fail")
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "fail"                   # exit 1 passed through the container
    assert g.delta_R["code_tokens"] == 4                 # ΔR still measured on fail
    _, _, m_base, _ = _runs(log)[0]
    assert "--no-build" not in m_base                    # no --no-build after a fail


def test_docker_gate_timeout_kills_container(tmp_path, monkeypatch):
    cfg, log = _setup(
        tmp_path, monkeypatch, verify_timeout_sec=1,
        contract_cmd='{python} -c "import time; time.sleep(3)"')
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "error"
    assert "timed out" in g.detail
    runs, kills = _runs(log)
    # The warm-up and check containers both time out and are each killed explicitly
    # (a warm-up timeout is not fatal; only the check timeout yields error)
    names = [r[r.index("--name") + 1] for r in runs]
    assert all(n.startswith("opal-gate-") for n in names)
    assert kills == [["kill", n] for n in names]


def test_docker_gate_missing_docker_is_graceful(tmp_path, monkeypatch):
    """A missing docker binary (OSError) yields an error verdict, not a raw traceback."""
    cfg, log = _setup(tmp_path, monkeypatch)
    (tmp_path / "bin" / "docker").unlink()
    monkeypatch.setenv("PATH", str(tmp_path / "bin"))    # hide the host's real docker
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "error"
    assert "contract check could not run" in g.detail
