import json
import pytest
from opal.mining.pr_meta import build_query, parse_response, run_pr_meta
from opal.mining.meta import read_jsonl, write_jsonl


def test_build_query_aliases():
    q = build_query([40818, 41000])
    assert 'pr0: pullRequest(number: 40818)' in q
    assert 'pr1: pullRequest(number: 41000)' in q
    assert '"leanprover-community"' in q and '"mathlib4"' in q


def test_build_query_custom_repo():
    q = build_query([1], owner="teorth", repo="pfr")
    assert '"teorth"' in q and '"pfr"' in q
    assert '"leanprover-community"' not in q and '"mathlib4"' not in q


def test_parse_response_records_and_missing():
    data = {"data": {"repository": {
        "pr0": {"number": 40818, "createdAt": "2026-06-01T00:00:00Z",
                "mergedAt": "2026-06-02T00:00:00Z", "closedAt": "2026-06-02T00:00:00Z",
                "additions": 2, "deletions": 25,
                "labels": {"nodes": [{"name": "t-combinatorics"}]}},
        "pr1": None,
    }}}
    records, missing = parse_response(data, [40818, 99999999])
    assert records == [{"number": 40818, "created_at": "2026-06-01T00:00:00Z",
                        "merged_at": "2026-06-02T00:00:00Z",
                        "closed_at": "2026-06-02T00:00:00Z",
                        "additions": 2, "deletions": 25,
                        "labels": ["t-combinatorics"]}]
    assert missing == [99999999]


class FakeResponse:
    def __init__(self, payload, status=200):
        self.status_code = status
        self._payload = payload
    def json(self):
        return self._payload


def test_run_pr_meta_resume_skips_existing(tmp_path, monkeypatch):
    out = tmp_path / "prs.jsonl"
    write_jsonl(out, [{"number": 1, "created_at": "x", "merged_at": None,
                       "additions": 0, "deletions": 0, "labels": []}])
    calls = []
    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append(json["query"])
        return FakeResponse({"data": {"repository": {
            "pr0": {"number": 2, "createdAt": "c", "mergedAt": "m",
                    "additions": 1, "deletions": 1, "labels": {"nodes": []}}}}})
    import opal.mining.pr_meta as pm
    monkeypatch.setattr(pm.requests, "post", fake_post)
    n = run_pr_meta([1, 2], out, tmp_path / "errors.jsonl", token="t")
    assert n == 1                       # only #2 was fetched
    assert len(calls) == 1 and "number: 2" in calls[0] and "number: 1" not in calls[0]
    _, records = read_jsonl(out)
    assert {r["number"] for r in records} == {1, 2}


def test_run_pr_meta_forwards_custom_repo(tmp_path, monkeypatch):
    calls = []
    def fake_post(url, json=None, headers=None, timeout=None):
        calls.append(json["query"])
        return FakeResponse({"data": {"repository": {
            "pr0": {"number": 3, "createdAt": "c", "mergedAt": "m",
                    "additions": 1, "deletions": 1, "labels": {"nodes": []}}}}})
    import opal.mining.pr_meta as pm
    monkeypatch.setattr(pm.requests, "post", fake_post)
    n = run_pr_meta([3], tmp_path / "prs.jsonl", tmp_path / "errors.jsonl",
                    token="t", owner="fpvandoorn", repo="carleson")
    assert n == 1
    assert '"fpvandoorn"' in calls[0] and '"carleson"' in calls[0]


def test_run_pr_meta_records_missing_to_errors(tmp_path, monkeypatch):
    def fake_post(url, json=None, headers=None, timeout=None):
        return FakeResponse({"data": {"repository": {"pr0": None}}})
    import opal.mining.pr_meta as pm
    monkeypatch.setattr(pm.requests, "post", fake_post)
    errors = tmp_path / "errors.jsonl"
    run_pr_meta([7], tmp_path / "prs.jsonl", errors, token="t")
    lines = [json.loads(l) for l in errors.read_text().splitlines()]
    assert lines == [{"pr_number": 7, "error": "not_found"}]


def test_post_with_retry_survives_network_error(monkeypatch):
    import requests as req
    import opal.mining.pr_meta as pm
    calls = {"n": 0}
    def flaky_post(url, json=None, headers=None, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            raise req.ConnectionError("boom")
        return FakeResponse({"data": {"repository": {}}})
    monkeypatch.setattr(pm.requests, "post", flaky_post)
    monkeypatch.setattr(pm.time, "sleep", lambda s: None)
    payload = pm._post_with_retry("q", "t")
    assert payload["data"] == {"repository": {}}
    assert calls["n"] == 2


def test_post_with_retry_survives_non_json_body(monkeypatch):
    import opal.mining.pr_meta as pm
    calls = {"n": 0}
    class BadJSONResponse:
        status_code = 200
        def json(self):
            raise ValueError("Expecting value: line 1 column 1 (char 0)")
    def flaky_post(url, json=None, headers=None, timeout=None):
        calls["n"] += 1
        if calls["n"] == 1:
            return BadJSONResponse()
        return FakeResponse({"data": {"repository": {}}})
    monkeypatch.setattr(pm.requests, "post", flaky_post)
    monkeypatch.setattr(pm.time, "sleep", lambda s: None)
    payload = pm._post_with_retry("q", "t")
    assert payload["data"] == {"repository": {}}
    assert calls["n"] == 2


def test_run_pr_meta_throttles_on_low_rate_limit(tmp_path, monkeypatch):
    import opal.mining.pr_meta as pm
    def fake_post(url, json=None, headers=None, timeout=None):
        return FakeResponse({"data": {
            "rateLimit": {"remaining": 10, "resetAt": "2026-01-01T00:00:00Z"},
            "repository": {"pr0": {"number": 5, "createdAt": "c", "mergedAt": None,
                                   "additions": 0, "deletions": 0,
                                   "labels": {"nodes": []}}}}})
    sleeps = []
    monkeypatch.setattr(pm.requests, "post", fake_post)
    monkeypatch.setattr(pm.time, "sleep", lambda s: sleeps.append(s))
    n = run_pr_meta([5], tmp_path / "prs.jsonl", tmp_path / "errors.jsonl", token="t")
    assert n == 1
    assert sleeps and sleeps[-1] >= 5  # resetAt is in the past -> max(0)+5
