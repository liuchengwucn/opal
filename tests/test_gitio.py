import subprocess
import pytest
from opal.mining.gitio import run_git, head_sha


@pytest.fixture
def tiny_repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    def g(*args):
        subprocess.run(["git", "-C", str(repo), *args], check=True,
                       capture_output=True,
                       env={"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
                            "HOME": str(tmp_path), "PATH": "/usr/bin:/bin"})
    g("init")
    (repo / "a.txt").write_text("hello\n")
    g("add", "a.txt")
    g("commit", "-m", "feat: first commit (#123)")
    return repo


def test_run_git_returns_stdout(tiny_repo):
    out = run_git(tiny_repo, "log", "--format=%s")
    assert out.strip() == "feat: first commit (#123)"


def test_head_sha(tiny_repo):
    sha = head_sha(tiny_repo)
    assert len(sha) == 40


def test_run_git_raises_on_error(tiny_repo):
    with pytest.raises(subprocess.CalledProcessError):
        run_git(tiny_repo, "not-a-command")
