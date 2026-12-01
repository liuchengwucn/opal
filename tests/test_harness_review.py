"""Episode review: tree diff on disk + HTML review report."""
import json

import pytest

from opal.harness.review import (main, render_report, unified_diff_trees,
                                 write_patch_diff)


def _mktree(root, files):
    for rel, content in files.items():
        p = root / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        if isinstance(content, bytes):
            p.write_bytes(content)
        else:
            p.write_text(content)


def _episode(tmp_path, base_files, patch_files, with_result_md=True):
    ep = tmp_path / "ep"
    _mktree(ep / "verify" / "base", base_files)
    _mktree(ep / "verify" / "patch", patch_files)
    (ep / "episode.json").write_text(json.dumps({
        "episode_id": "t-1", "status": "tradeoff_pass",
        "agent": {"model": "m", "cost_usd": 1.5, "num_turns": 7},
        "reward": {"status": "tradeoff_pass", "primary": "code_tokens",
                   "delta_primary": -132,
                   "side_regressions": {"elab_heartbeats": 41855726},
                   "reasons": ["primary metric improved"]},
    }, ensure_ascii=False))
    if with_result_md:
        (ep / "out").mkdir()
        (ep / "out" / "result.md").write_text("# self-report\n<b>not a tag</b>\n")
    return ep


def test_unified_diff_trees_shapes(tmp_path):
    base, patch = tmp_path / "b", tmp_path / "p"
    _mktree(base, {"A.lean": "x\ny\n", "gone.lean": "old\n",
                   "same.lean": "s\n", "bin.dat": b"\0\1\2",
                   ".lake/cache.lean": "junk\n"})
    _mktree(patch, {"A.lean": "x\nz\n", "new.lean": "fresh\n",
                    "same.lean": "s\n", "bin.dat": b"\0\3\3",
                    ".lake/cache.lean": "other\n"})
    d = unified_diff_trees(base, patch)
    assert "diff --git a/A.lean b/A.lean" in d
    assert "-y\n+z\n" in d
    assert "--- /dev/null\n" in d and "+fresh" in d       # added file
    assert "+++ /dev/null\n" in d and "-old" in d         # deleted file
    assert "Binary files a/bin.dat and b/bin.dat differ" in d
    assert "same.lean" not in d and ".lake" not in d


def test_diff_skips_symlinks(tmp_path):
    base, patch = tmp_path / "b", tmp_path / "p"
    _mktree(base, {"A.lean": "x\n"})
    _mktree(patch, {"A.lean": "x\n"})
    (patch / "loop").symlink_to(patch)          # cyclic link not followed
    (patch / "ln.lean").symlink_to(patch / "A.lean")
    assert unified_diff_trees(base, patch) == ""


def test_diff_no_trailing_newline(tmp_path):
    base, patch = tmp_path / "b", tmp_path / "p"
    _mktree(base, {"A.lean": "x"})
    _mktree(patch, {"A.lean": "y"})
    d = unified_diff_trees(base, patch)
    assert d.endswith("\n")
    assert "-x\n" in d and "+y\n" in d


def test_write_patch_diff_requires_trees(tmp_path):
    assert write_patch_diff(tmp_path) is None
    ep = _episode(tmp_path, {"A.lean": "x\n"}, {"A.lean": "y\n"})
    out = write_patch_diff(ep)
    assert out == ep / "patch.diff" and "-x" in out.read_text()


def test_render_report_end_to_end(tmp_path):
    ep = _episode(tmp_path, {"A.lean": "a b c d\n"}, {"A.lean": "a B c d\n"})
    html_text = render_report(ep)
    assert (ep / "patch.diff").is_file()        # diff computed when missing
    assert '<meta charset="utf-8">' in html_text
    assert "t-1" in html_text and "A.lean" in html_text
    assert "+41.9M" in html_text                # side-regression card (millions abbreviated)
    assert "-132" in html_text                  # primary-metric card
    assert 'class="mdel"' in html_text          # character-level highlighting applied
    assert "&lt;b&gt;not a tag&lt;/b&gt;" in html_text  # result.md escaped


def test_render_report_missing_everything(tmp_path):
    (tmp_path / "episode.json").write_text("{}")
    with pytest.raises(FileNotFoundError):
        render_report(tmp_path)


def test_main_writes_report(tmp_path, capsys):
    ep = _episode(tmp_path, {"A.lean": "x\n"}, {"A.lean": "y\n"},
                  with_result_md=False)
    assert main([str(ep)]) == 0
    assert (ep / "report.html").is_file()
    assert "report ->" in capsys.readouterr().out
