"""Sandbox providers: DirSandbox really runs subprocesses, DockerSandbox only tests
command assembly (pure function)."""
import sys
from pathlib import Path

import pytest

from opal.harness.sandbox import DirSandbox, DockerSandbox, make_sandbox


@pytest.fixture
def episode_dir(tmp_path):
    (tmp_path / "work").mkdir()
    return tmp_path


def test_dir_sandbox_runs_in_work(episode_dir, tmp_path):
    sb = DirSandbox(episode_dir, tmp_path)
    r = sb.run([sys.executable, "-c", "import os; print(os.getcwd())"], {}, 30)
    assert r.exit_code == 0 and not r.timed_out
    assert r.output_tail.strip().endswith("work")


def test_dir_sandbox_extra_env_and_roots(episode_dir, tmp_path):
    sb = DirSandbox(episode_dir, tmp_path)
    r = sb.run([sys.executable, "-c", "import os; print(os.environ['X_OPAL'])"],
               {"X_OPAL": "42"}, 30)
    assert "42" in r.output_tail
    assert sb.episode_root() == str(episode_dir)
    assert sb.opal_src_root() == str(tmp_path / "src")
    assert sb.opal_root() == str(tmp_path)


def test_dir_sandbox_timeout(episode_dir, tmp_path):
    sb = DirSandbox(episode_dir, tmp_path)
    r = sb.run([sys.executable, "-c", "import time; time.sleep(5)"], {}, 1)
    assert r.timed_out and r.exit_code == -1


def test_docker_cmd_shape(episode_dir, tmp_path):
    sb = DockerSandbox(episode_dir, tmp_path, "img:tag", ["ANTHROPIC_API_KEY"])
    cmd = sb.docker_cmd(["python3", "/episode/driver.py"], {"PYTHONPATH": "/opt/opal/src"})
    assert cmd[:3] == ["docker", "run", "--rm"]
    import os
    assert ["--user", f"{os.getuid()}:{os.getgid()}"] == \
        cmd[cmd.index("--user"):cmd.index("--user") + 2]
    assert "HOME=/episode/home" in cmd
    assert f"{episode_dir}:/episode" in cmd
    assert f"{tmp_path / 'src'}:/opt/opal/src:ro" in cmd
    assert f"{tmp_path / 'lean'}:/opt/opal/lean:ro" in cmd
    assert f"{tmp_path / 'configs'}:/opt/opal/configs:ro" in cmd
    assert sb.opal_root() == "/opt/opal"
    assert ["-e", "ANTHROPIC_API_KEY"] == cmd[cmd.index("ANTHROPIC_API_KEY") - 1:
                                              cmd.index("ANTHROPIC_API_KEY") + 1]
    assert "-e" in cmd and "PYTHONPATH=/opt/opal/src" in cmd
    assert cmd[-3:] == ["img:tag", "python3", "/episode/driver.py"]
    assert sb.episode_root() == "/episode"


def test_docker_cmd_elan_root(episode_dir, tmp_path):
    sb = DockerSandbox(episode_dir, tmp_path, "img", [], elan_root="/data/elan")
    cmd = sb.docker_cmd(["x"], {})
    assert "/data/elan:/elan" in cmd
    assert "ELAN_HOME=/elan" in cmd
    # no mount by default: the image's built-in single toolchain in /opt/elan is used
    plain = DockerSandbox(episode_dir, tmp_path, "img", []).docker_cmd(["x"], {})
    assert "ELAN_HOME=/elan" not in plain


def test_docker_cmd_memory_limit(episode_dir, tmp_path):
    sb = DockerSandbox(episode_dir, tmp_path, "img", [], memory_limit="200g")
    cmd = sb.docker_cmd(["x"], {})
    i = cmd.index("--memory")
    assert cmd[i:i + 4] == ["--memory", "200g", "--memory-swap", "200g"]
    plain = DockerSandbox(episode_dir, tmp_path, "img", []).docker_cmd(["x"], {})
    assert "--memory" not in plain            # unlimited by default


def test_docker_cmd_resolves_relative_paths(tmp_path, monkeypatch):
    # docker -v needs absolute paths; a relative episode directory makes the
    # container fail to start (exit 125)
    monkeypatch.chdir(tmp_path)
    (tmp_path / "ep" / "work").mkdir(parents=True)
    sb = DockerSandbox(Path("ep"), Path("."), "img", [])
    cmd = sb.docker_cmd(["x"], {})
    assert f"{tmp_path / 'ep'}:/episode" in cmd
    assert f"{tmp_path / 'src'}:/opt/opal/src:ro" in cmd


def test_make_sandbox_dispatch(episode_dir, tmp_path):
    assert isinstance(make_sandbox("dir", episode_dir, tmp_path, "", []), DirSandbox)
    assert isinstance(make_sandbox("docker", episode_dir, tmp_path, "i", []), DockerSandbox)
    with pytest.raises(ValueError):
        make_sandbox("vm", episode_dir, tmp_path, "", [])


def _init_pkg_repo(pkg_dir, with_remote=True):
    import subprocess
    pkg_dir.mkdir(parents=True)
    subprocess.run(["git", "init", "-q"], cwd=pkg_dir, check=True)
    if with_remote:
        subprocess.run(["git", "remote", "add", "origin",
                        "https://example.com/x.git"], cwd=pkg_dir, check=True)


def test_git_preflight_ok_and_fixture_noop(episode_dir, tmp_path):
    from opal.harness.cli import git_preflight
    sb = DirSandbox(episode_dir, tmp_path)
    git_preflight(sb, 60)                      # no .lake/packages: passes trivially
    _init_pkg_repo(episode_dir / "work" / ".lake" / "packages" / "p1")
    git_preflight(sb, 60)                      # has a remote: passes


def test_git_preflight_fails_loud(episode_dir, tmp_path):
    from opal.harness.cli import git_preflight
    _init_pkg_repo(episode_dir / "work" / ".lake" / "packages" / "p1",
                   with_remote=False)          # no origin -> git exits non-zero
    sb = DirSandbox(episode_dir, tmp_path)
    with pytest.raises(RuntimeError, match="git preflight failed"):
        git_preflight(sb, 60)

