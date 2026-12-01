"""Thin git subprocess wrappers."""
import os
import subprocess
from pathlib import Path

MATHLIB_URL = "https://github.com/leanprover-community/mathlib4.git"

# The cache is used for source analysis only, so LFS smudge is skipped:
# a corrupted LFS object must not block the clone.
_GIT_ENV = {**os.environ, "GIT_LFS_SKIP_SMUDGE": "1"}


def run_git(repo_dir, *args):
    result = subprocess.run(
        ["git", "-C", str(repo_dir), *args],
        capture_output=True, text=True, check=True,
        encoding="utf-8", errors="replace", env=_GIT_ENV,
    )
    return result.stdout


def head_sha(repo_dir):
    return run_git(repo_dir, "rev-parse", "HEAD").strip()


def _default_branch(dest):
    """Resolve the remote default branch (git ls-remote --symref origin HEAD);
    fall back to master if resolution fails."""
    try:
        out = run_git(dest, "ls-remote", "--symref", "origin", "HEAD")
    except subprocess.CalledProcessError:
        return "master"
    for line in out.splitlines():
        if line.startswith("ref:"):
            ref = line.split()[1]
            if ref.startswith("refs/heads/"):
                return ref[len("refs/heads/"):]
    return "master"


def clone_or_update(dest, url=MATHLIB_URL):
    """Fetch and check out the remote default branch if dest is already a git
    repository; otherwise clone it in full."""
    dest = Path(dest)
    if (dest / ".git").exists():
        branch = _default_branch(dest)
        run_git(dest, "fetch", "origin", branch)
        # The cache directory is a throwaway mirror; a forced checkout lets an
        # interrupted previous run self-heal (untracked leftovers would block a
        # plain checkout).
        run_git(dest, "checkout", "-qf", f"origin/{branch}")
    else:
        dest.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "clone", url, str(dest)], check=True,
                       env=_GIT_ENV)
