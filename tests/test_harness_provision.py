"""Checkout provisioning: snapshot first, git clone fallback; sha check / archive
without .git / toolchain check."""
import subprocess
from pathlib import Path

import pytest

from opal.harness import provision
from opal.harness.provision import (ProvisionError, ensure_commit,
                                    export_tree, provision_checkout)


def _run(repo, *args):
    subprocess.run(["git", "-C", str(repo), *args], check=True,
                   capture_output=True, text=True)


@pytest.fixture(autouse=True)
def offline_snapshots(monkeypatch):
    """By default the snapshot download fails (offline), so provision_checkout takes
    the git clone fallback. Tests of the snapshot path override this."""
    calls = []

    def _fail(project, sha, dest, cache_dir, revision="v1.0"):
        calls.append((project, sha, dest, cache_dir, revision))
        raise OSError("offline")

    monkeypatch.setattr(provision, "fetch_snapshot", _fail)
    return calls


@pytest.fixture
def cache_dir(tmp_path):
    """cache_dir/clones/P = local repository with one commit (a clone cache)."""
    repo = tmp_path / "clones" / "P"
    (repo / "Sub").mkdir(parents=True)
    (repo / "lean-toolchain").write_text("leanprover/lean4:v9.9.9\n",
                                         encoding="utf-8")
    (repo / "A.lean").write_text("def a := 1\n", encoding="utf-8")
    (repo / "Sub" / "B.lean").write_text("def b := 2\n", encoding="utf-8")
    _run(repo, "init", "-b", "main")
    _run(repo, "-c", "user.email=t@t", "-c", "user.name=t", "add", "-A")
    _run(repo, "-c", "user.email=t@t", "-c", "user.name=t",
         "commit", "-m", "base")
    return tmp_path


def _head(cache_dir):
    return subprocess.run(
        ["git", "-C", str(cache_dir / "clones" / "P"), "rev-parse", "HEAD"],
        check=True, capture_output=True, text=True).stdout.strip()


def _view(cache_dir, **kw):
    v = dict(project="P", repo="", base_commit=_head(cache_dir),
             toolchain="leanprover/lean4:v9.9.9")
    v.update(kw)
    return v


def test_provision_fallback_tree_has_no_git(cache_dir, tmp_path, capsys,
                                            offline_snapshots):
    dest = tmp_path / "co"
    provision_checkout(_view(cache_dir), cache_dir, dest)
    assert (dest / "A.lean").is_file() and (dest / "Sub" / "B.lean").is_file()
    assert not list(dest.rglob(".git"))       # no refs by construction
    # the snapshot was tried first, with the HF cache under cache_dir/hf
    assert offline_snapshots == [("P", _head(cache_dir), dest,
                                  cache_dir / "hf", "v1.0")]
    assert "falling back to git clone" in capsys.readouterr().err


def test_provision_uses_snapshot_when_available(cache_dir, tmp_path,
                                                monkeypatch):
    """A successful snapshot fetch is used as is; the clone cache is never touched."""
    def _ok(project, sha, dest, cache_dir_hf, revision="v1.0"):
        dest.mkdir(parents=True)
        (dest / "lean-toolchain").write_text("leanprover/lean4:v9.9.9\n",
                                             encoding="utf-8")
        (dest / "FromSnapshot.lean").write_text("def s := 0\n", encoding="utf-8")

    monkeypatch.setattr(provision, "fetch_snapshot", _ok)
    monkeypatch.setattr(provision, "ensure_commit",
                        lambda *a: pytest.fail("clone fallback must not run"))
    dest = tmp_path / "co"
    assert provision_checkout(_view(cache_dir, repo="o/P"), cache_dir, dest,
                              revision="v9") == dest
    assert (dest / "FromSnapshot.lean").is_file()
    assert not (dest / "A.lean").exists()


def test_provision_fallback_clears_partial_snapshot(cache_dir, tmp_path,
                                                    monkeypatch):
    """A snapshot extraction that fails midway leaves files behind; they are removed
    before the clone fallback exports the tree."""
    def _partial(project, sha, dest, cache_dir_hf, revision="v1.0"):
        dest.mkdir(parents=True)
        (dest / "Stale.lean").write_text("x\n", encoding="utf-8")
        raise RuntimeError("checksum mismatch")

    monkeypatch.setattr(provision, "fetch_snapshot", _partial)
    dest = tmp_path / "co"
    provision_checkout(_view(cache_dir), cache_dir, dest)
    assert (dest / "A.lean").is_file()
    assert not (dest / "Stale.lean").exists()


def test_provision_snapshot_toolchain_checked(cache_dir, tmp_path, monkeypatch):
    def _ok(project, sha, dest, cache_dir_hf, revision="v1.0"):
        dest.mkdir(parents=True)
        (dest / "lean-toolchain").write_text("other\n", encoding="utf-8")

    monkeypatch.setattr(provision, "fetch_snapshot", _ok)
    with pytest.raises(ProvisionError, match="toolchain mismatch"):
        provision_checkout(_view(cache_dir), cache_dir, tmp_path / "co")


def test_provision_existing_dest_rejected(cache_dir, tmp_path, offline_snapshots):
    """A pre-existing dest (leftover from a rerun) is refused before anything runs,
    and never deleted."""
    dest = tmp_path / "co"
    dest.mkdir()
    (dest / "keep").write_text("x", encoding="utf-8")
    with pytest.raises(ProvisionError, match="already exists"):
        provision_checkout(_view(cache_dir), cache_dir, dest)
    assert (dest / "keep").is_file() and offline_snapshots == []


def test_missing_sha_rejected(cache_dir):
    with pytest.raises(ProvisionError, match="not in"):
        ensure_commit(cache_dir / "clones", "P", "", "0" * 40)


def test_missing_clone_without_repo_rejected(cache_dir):
    with pytest.raises(ProvisionError, match="clone missing"):
        ensure_commit(cache_dir / "clones", "NoSuch", "", "0" * 40)


def test_toolchain_mismatch_rejected(cache_dir, tmp_path):
    with pytest.raises(ProvisionError, match="toolchain mismatch"):
        provision_checkout(_view(cache_dir, toolchain="other"),
                           cache_dir, tmp_path / "co2")


def test_archive_failure_reports_git_stderr(cache_dir, tmp_path):
    """When git archive fails on a bad sha its stdout is an empty stream and tarfile
    raises ReadError before wait(); the failure must surface as a ProvisionError
    carrying git's diagnostic, not a bare tarfile.ReadError (export_tree called
    directly, bypassing ensure_commit, covers the git non-zero exit path)."""
    with pytest.raises(ProvisionError, match="git archive") as exc_info:
        export_tree(cache_dir / "clones" / "P", "0" * 40, tmp_path / "co3")
    assert "not a tree" in str(exc_info.value) or "bad" in str(exc_info.value)


def test_dest_already_exists_rejected(cache_dir, tmp_path):
    """A pre-existing dest (rerun leftover) raises ProvisionError, not a bare
    FileExistsError."""
    dest = tmp_path / "co4"
    dest.mkdir()
    with pytest.raises(ProvisionError, match="already exists"):
        export_tree(cache_dir / "clones" / "P", _head(cache_dir), dest)


def test_fetch_failure_reported(cache_dir):
    """The fixture clone has no origin remote, so fetch always exits non-zero; the
    message must distinguish "fetch itself failed" from "the sha is not there",
    otherwise network/auth problems get misdiagnosed."""
    with pytest.raises(ProvisionError, match="fetch failed"):
        ensure_commit(cache_dir / "clones", "P", "", "0" * 40)
