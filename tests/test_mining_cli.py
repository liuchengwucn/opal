"""CLI argument pass-through tests: --repo-url / --repo reach gitio/pr_meta."""
from opal.mining import cli
from opal.mining.meta import write_jsonl


def test_ingest_threads_repo_url(tmp_path, monkeypatch):
    calls = {}
    import opal.mining.gitio as gitio
    import opal.mining.ingest as ingest_mod
    monkeypatch.setattr(gitio, "clone_or_update",
                        lambda dest, url=None: calls.update(dest=dest, url=url))
    monkeypatch.setattr(ingest_mod, "run_ingest", lambda repo, out: 0)
    cli.main(["--data-dir", str(tmp_path), "ingest",
             "--repo-dir", str(tmp_path / "pfr"),
             "--repo-url", "https://github.com/teorth/pfr.git"])
    assert calls["url"] == "https://github.com/teorth/pfr.git"


def test_ingest_defaults_to_mathlib_url(tmp_path, monkeypatch):
    calls = {}
    import opal.mining.gitio as gitio
    import opal.mining.ingest as ingest_mod
    monkeypatch.setattr(gitio, "clone_or_update",
                        lambda dest, url=None: calls.update(dest=dest, url=url))
    monkeypatch.setattr(ingest_mod, "run_ingest", lambda repo, out: 0)
    cli.main(["--data-dir", str(tmp_path), "ingest"])
    assert calls["url"] == gitio.MATHLIB_URL


def test_pr_meta_threads_repo_flag(tmp_path, monkeypatch):
    write_jsonl(tmp_path / "commits_classified.jsonl",
               [{"pr_number": 1}, {"pr_number": 2}])
    calls = {}
    import opal.mining.pr_meta as pr_meta_mod
    def fake_run_pr_meta(numbers, out_path, errors_path, **kwargs):
        calls["kwargs"] = kwargs
        return 0
    monkeypatch.setattr(pr_meta_mod, "run_pr_meta", fake_run_pr_meta)
    cli.main(["--data-dir", str(tmp_path), "pr-meta", "--repo", "teorth/pfr"])
    assert calls["kwargs"] == {"owner": "teorth", "repo": "pfr"}


def test_pr_meta_without_repo_flag_uses_defaults(tmp_path, monkeypatch):
    write_jsonl(tmp_path / "commits_classified.jsonl", [{"pr_number": 1}])
    calls = {}
    import opal.mining.pr_meta as pr_meta_mod
    def fake_run_pr_meta(numbers, out_path, errors_path, **kwargs):
        calls["kwargs"] = kwargs
        return 0
    monkeypatch.setattr(pr_meta_mod, "run_pr_meta", fake_run_pr_meta)
    cli.main(["--data-dir", str(tmp_path), "pr-meta"])
    assert calls["kwargs"] == {}
