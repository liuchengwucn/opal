"""The unified `opal` entry point and the `opal run` wrapper."""
import pytest

from opal.cli import main


def test_top_level_help(capsys):
    assert main(["--help"]) == 0
    assert main([]) == 0
    assert "evaluate" in capsys.readouterr().out


def test_unknown_command():
    assert main(["frobnicate"]) == 2


@pytest.mark.parametrize("argv", [
    ["evaluate", "--help"], ["run", "--help"], ["data", "fetch", "--help"],
    ["contract", "--help"], ["metrics", "--help"], ["harness", "--help"], ["mining", "--help"],
    ["harness", "run-batch", "--help"]])
def test_subcommand_help_exits_zero(argv):
    with pytest.raises(SystemExit) as e:
        main(argv)
    assert e.value.code == 0


def test_data_requires_fetch():
    assert main(["data", "--help"]) == 0
    assert main(["data"]) == 2
    assert main(["data", "pull"]) == 2


# --- opal run -------------------------------------------------------------

PROFILE = """
cache_dir = "{root}"
[prompts]
code_tokens = "p.md"
[sandbox]
provider = "{provider}"
[verify]
contract_cmd = "c"
metrics_measure_cmd = "m"
metrics_diff_cmd = "d"
"""


@pytest.fixture
def run_env(tmp_path, monkeypatch):
    from opal.harness import cli as harness_cli
    from tests.test_bench_manifest import _inst, make_data_root
    inst = _inst()
    mp = make_data_root(tmp_path / "bench", [inst], name="lite")
    calls = []
    monkeypatch.setattr(harness_cli, "main", lambda argv: calls.append(argv) or 0)

    def profile(provider="docker"):
        p = tmp_path / f"prof-{provider}.toml"
        p.write_text(PROFILE.format(root=tmp_path, provider=provider))
        return str(p)
    return tmp_path, inst, mp, calls, profile


def test_run_single_instance_wiring(run_env):
    from opal.harness.run import main as run_main
    tmp_path, inst, mp, calls, profile = run_env
    assert run_main(["--instance-id", inst.instance_id, "--manifest", str(mp),
                     "--profile", profile(), "--out", str(tmp_path / "o"),
                     "--repo-root", str(tmp_path)]) == 0
    argv = calls[0]
    assert argv[0] == "run-instance"
    assert argv[argv.index("--instance") + 1].endswith(f"{inst.instance_id}.json")
    assert argv[argv.index("--out-root") + 1] == str(tmp_path / "o")


def test_run_batch_wiring(run_env):
    from opal.harness.run import main as run_main
    tmp_path, inst, mp, calls, profile = run_env
    assert run_main(["--manifest", "lite", "--data-root", str(tmp_path / "bench"),
                     "--jobs", "3", "--profile", profile(),
                     "--repo-root", str(tmp_path)]) == 0
    argv = calls[0]
    assert argv[0] == "run-batch" and argv[argv.index("--jobs") + 1] == "3"
    assert argv[argv.index("--data-root") + 1] == str(tmp_path / "bench")


def test_run_unknown_instance_and_usage(run_env):
    from opal.harness.run import main as run_main
    tmp_path, inst, mp, calls, profile = run_env
    assert run_main(["--instance-id", "nope", "--manifest", str(mp),
                     "--profile", profile(), "--repo-root", str(tmp_path)]) == 2
    assert run_main(["--profile", profile()]) == 2
    assert calls == []


def test_run_dir_sandbox_requires_agent_extra(run_env, monkeypatch, capsys):
    import importlib.util
    from opal.harness.run import main as run_main
    tmp_path, inst, mp, calls, profile = run_env
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    assert run_main(["--instance-id", inst.instance_id, "--manifest", str(mp),
                     "--profile", profile("dir"),
                     "--repo-root", str(tmp_path)]) == 2
    assert "uv sync --extra agent" in capsys.readouterr().err
    assert calls == []
    # docker sandbox: the image provides the SDK, no host check
    assert run_main(["--instance-id", inst.instance_id, "--manifest", str(mp),
                     "--profile", profile("docker"),
                     "--repo-root", str(tmp_path)]) == 0


def test_help_describes_commands(capsys):
    from opal.cli import COMMANDS
    main(["--help"])
    out = capsys.readouterr().out
    for name, desc in COMMANDS:
        assert name in out and desc in out
    main(["data", "--help"])
    out = capsys.readouterr().out
    assert "fetch" in out and "download" in out
