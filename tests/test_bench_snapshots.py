"""Snapshot fetch: checksum verification and prefix-stripping extraction,
with hf_hub_download replaced by a local file lookup."""
import hashlib
import io
import tarfile
from pathlib import Path

import pytest

from opal.bench import snapshots

PROJECT, SHA = "demo-project", "d" * 40


def _make_tarball(path: Path, members: dict[str, bytes]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(path, "w:gz") as tf:
        if any(n.startswith(f"{PROJECT}/") for n in members):
            # `git archive --prefix=<project>/` emits the top-level directory
            # entry, which tarfile reports as "<project>" (no trailing slash)
            d = tarfile.TarInfo(PROJECT)
            d.type = tarfile.DIRTYPE
            tf.addfile(d)
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))


@pytest.fixture
def hub(tmp_path, monkeypatch):
    """A fake dataset repo in tmp_path/hub served through hf_hub_download."""
    repo = tmp_path / "hub"
    name = snapshots.snapshot_name(PROJECT, SHA)
    _make_tarball(repo / name, {
        f"{PROJECT}/lakefile.toml": b"name = \"demo\"\n",
        f"{PROJECT}/Demo/Basic.lean": b"theorem t : True := trivial\n",
    })
    digest = hashlib.sha256((repo / name).read_bytes()).hexdigest()
    (repo / "snapshots/SHA256SUMS").write_text(f"{digest}  {name}\n")

    def fake_download(repo_id, filename, **kw):
        assert repo_id == snapshots.DATASET and kw["repo_type"] == "dataset"
        return str(repo / filename)

    monkeypatch.setattr(snapshots, "hf_hub_download", fake_download)
    return repo


def test_extract_strips_prefix(hub, tmp_path):
    dest = tmp_path / "checkout"
    snapshots.fetch_snapshot(PROJECT, SHA, dest, cache_dir=tmp_path / "cache")
    assert (dest / "lakefile.toml").read_text() == "name = \"demo\"\n"
    assert (dest / "Demo/Basic.lean").is_file()
    assert not (dest / PROJECT).exists()


def test_empty_existing_dest_ok(hub, tmp_path):
    dest = tmp_path / "checkout"
    dest.mkdir()
    snapshots.fetch_snapshot(PROJECT, SHA, dest, cache_dir=tmp_path / "cache")
    assert (dest / "lakefile.toml").is_file()


def test_checksum_mismatch_raises(hub, tmp_path):
    sums = hub / "snapshots/SHA256SUMS"
    sums.write_text("0" * 64 + "  " + snapshots.snapshot_name(PROJECT, SHA) + "\n")
    with pytest.raises(RuntimeError, match="checksum mismatch"):
        snapshots.fetch_snapshot(PROJECT, SHA, tmp_path / "c", tmp_path / "cache")


def test_missing_entry_raises(hub, tmp_path):
    with pytest.raises(KeyError):
        snapshots.fetch_snapshot(PROJECT, "e" * 40, tmp_path / "c", tmp_path / "cache")


def test_non_empty_dest_raises(hub, tmp_path):
    dest = tmp_path / "checkout"
    dest.mkdir()
    (dest / "stale.txt").write_text("x")
    with pytest.raises(FileExistsError):
        snapshots.fetch_snapshot(PROJECT, SHA, dest, tmp_path / "cache")


def test_unexpected_member_raises(hub, tmp_path):
    name = snapshots.snapshot_name(PROJECT, SHA)
    _make_tarball(hub / name, {"other/evil.txt": b"x"})
    digest = hashlib.sha256((hub / name).read_bytes()).hexdigest()
    (hub / "snapshots/SHA256SUMS").write_text(f"{digest}  {name}\n")
    with pytest.raises(RuntimeError, match="unexpected member"):
        snapshots.fetch_snapshot(PROJECT, SHA, tmp_path / "c", tmp_path / "cache")


def test_resolve_manifest(tmp_path, monkeypatch):
    mp = tmp_path / "data" / "manifests" / "lite.json"
    mp.parent.mkdir(parents=True)
    mp.write_text("{}")
    # name + data root, path without data root, path + data root
    assert snapshots.resolve_manifest("lite", tmp_path / "data", None) == (
        tmp_path / "data" / "manifests" / "lite.json", tmp_path / "data")
    assert snapshots.resolve_manifest(str(mp), None, None) == (
        mp, (tmp_path / "data").resolve())
    assert snapshots.resolve_manifest(str(mp), tmp_path / "x", None) == (
        mp, tmp_path / "x")
    # a name without data root downloads the manifest + instances, not snapshots
    calls = []
    monkeypatch.setattr(snapshots, "fetch_data",
                        lambda name, cache, rev, with_snapshots=True:
                        calls.append((name, with_snapshots)) or tmp_path / "hf")
    assert snapshots.resolve_manifest("full", None, tmp_path / "c") == (
        tmp_path / "hf" / "manifests" / "full.json", tmp_path / "hf")
    assert calls == [("full", False)]
    with pytest.raises(ValueError, match="neither"):
        snapshots.resolve_manifest("nope", None, None)


def _hf_cache_layout(tmp_path, insts, name="lite"):
    """Mimic <cache>/datasets--x/{blobs,snapshots/<rev>/}: files under
    snapshots/<rev>/ are symlinks to ../../../blobs/<hash>."""
    import hashlib
    from opal.bench.schema import save_instance
    from tests.test_bench_manifest import make_data_root
    flat = tmp_path / "flat"
    mp = make_data_root(flat, insts, name=name)
    ds = tmp_path / "datasets--x--y"
    blobs, snap = ds / "blobs", ds / "snapshots" / "rev1"
    blobs.mkdir(parents=True)
    for f in [mp, *sorted((flat / "instances").iterdir())]:
        rel = f.relative_to(flat)
        b = blobs / hashlib.sha1(str(rel).encode()).hexdigest()
        b.write_bytes(f.read_bytes())
        link = snap / rel
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(Path(*[".."] * (len(rel.parts) + 1)) / "blobs" / b.name)
    return snap / "manifests" / f"{name}.json", snap


def test_hf_cache_symlinked_manifest_keeps_snapshot_root(tmp_path):
    from opal.bench.manifest import load_included, load_manifest
    from opal.bench.snapshots import resolve_manifest
    from tests.test_bench_manifest import _inst
    insts = [_inst(), _inst(sha="c" * 40)]
    mp, snap = _hf_cache_layout(tmp_path, insts)
    assert mp.is_symlink()
    p, root = resolve_manifest(str(mp), None, None)
    assert root == snap
    pairs, bad = load_included(root, load_manifest(p))
    assert bad == [] and [i for i, _ in pairs] == insts


def test_hf_cache_symlinked_manifest_score_path(tmp_path):
    from opal.bench.score import run_score
    from tests.test_bench_manifest import _inst
    mp, snap = _hf_cache_layout(tmp_path, [_inst()])
    eps = tmp_path / "eps"
    eps.mkdir()
    out = tmp_path / "tables.md"
    run_score(eps, None, out, manifest_path=mp)   # raises if the data root is wrong
    assert out.exists()
