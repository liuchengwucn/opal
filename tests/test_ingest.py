from opal.mining.ingest import parse_log, LOG_FORMAT, run_ingest
from opal.mining.meta import read_jsonl

SAMPLE = (
    "\x1e"
    "aaa111\x1f2026-07-01T10:00:00+00:00\x1fAlice\x1f"
    "chore(Combinatorics/SimpleGraph/Acyclic): golf `IsAcyclic.path_unique` (#40818)\n"
    "\n"
    "2\t25\tMathlib/Combinatorics/SimpleGraph/Acyclic.lean\n"
    "\x1e"
    "bbb222\x1f2026-07-02T11:00:00+00:00\x1fBob\x1ffeat: add new lemma (#41000)\n"
    "\n"
    "10\t0\tMathlib/Algebra/New.lean\n"
    "-\t-\tdocs/img.png\n"
)


def test_parse_log_basic():
    commits = parse_log(SAMPLE)
    assert len(commits) == 2
    c = commits[0]
    assert c["sha"] == "aaa111"
    assert c["author"] == "Alice"
    assert c["subject"].startswith("chore(Combinatorics")
    assert c["additions"] == 2 and c["deletions"] == 25
    assert c["files_changed"] == 1
    assert c["files"][0]["path"] == "Mathlib/Combinatorics/SimpleGraph/Acyclic.lean"


def test_parse_log_binary_files_are_null():
    commits = parse_log(SAMPLE)
    binary = commits[1]["files"][1]
    assert binary["added"] is None and binary["deleted"] is None
    assert commits[1]["additions"] == 10  # binary files are not counted


def test_parse_log_commit_without_files():
    commits = parse_log("\x1eccc\x1f2026-01-01T00:00:00+00:00\x1fC\x1fchore: empty\n")
    assert commits[0]["files"] == [] and commits[0]["files_changed"] == 0


def test_parse_log_survives_malformed_chunks(capsys):
    text = (
        "\x1eaaa\x1f2026-01-01T00:00:00+00:00\x1fA\x1fchore: ok (#1)\n"
        "\n1\t2\tMathlib/A.lean\n"
        "\x1egarbage-without-field-separators\n"
        "\x1ebbb\x1f2026-01-02T00:00:00+00:00\x1fB\x1ffeat: subject with \x1f stray byte (#2)\n"
    )
    commits = parse_log(text)
    assert [c["sha"] for c in commits] == ["aaa", "bbb"]
    assert commits[1]["subject"] == "feat: subject with \x1f stray byte (#2)"
    assert "skipped 1 malformed" in capsys.readouterr().out


def test_run_ingest_writes_jsonl(tmp_path, monkeypatch):
    import opal.mining.ingest as ingest_mod
    monkeypatch.setattr(ingest_mod.gitio, "run_git",
                        lambda repo, *a: SAMPLE if "log" in a else "deadbeef" * 5)
    monkeypatch.setattr(ingest_mod.gitio, "head_sha", lambda repo: "deadbeef")
    out = tmp_path / "commits.jsonl"
    n = run_ingest("fake_repo", out)
    assert n == 2
    meta, records = read_jsonl(out)
    assert meta["mathlib_head"] == "deadbeef"
    assert len(records) == 2
