"""Batched GitHub GraphQL fetch of PR metadata, with resume support and
exponential backoff."""
import json
import os
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

from opal.mining.meta import append_jsonl, read_jsonl, write_jsonl

GRAPHQL_URL = "https://api.github.com/graphql"
BATCH_SIZE = 100
MAX_RETRIES = 5

DEFAULT_OWNER = "leanprover-community"
DEFAULT_REPO = "mathlib4"

PR_FIELDS = (
    "{ number createdAt mergedAt closedAt additions deletions "
    "labels(first: 20) { nodes { name } } }"
)


def build_query(pr_numbers, owner=DEFAULT_OWNER, repo=DEFAULT_REPO):
    aliases = "\n".join(
        f"pr{i}: pullRequest(number: {n}) {PR_FIELDS}"
        for i, n in enumerate(pr_numbers)
    )
    return (
        'query { rateLimit { remaining resetAt } '
        f'repository(owner: "{owner}", name: "{repo}") '
        f"{{ {aliases} }} }}"
    )


def parse_response(data, batch):
    repo = data["data"]["repository"]
    records, missing = [], []
    for i, number in enumerate(batch):
        val = repo.get(f"pr{i}")
        if val is None:
            missing.append(number)
            continue
        records.append({
            "number": val["number"],
            "created_at": val["createdAt"],
            "merged_at": val["mergedAt"],
            "closed_at": val.get("closedAt"),
            "additions": val["additions"],
            "deletions": val["deletions"],
            "labels": [n["name"] for n in val["labels"]["nodes"]],
        })
    return records, missing


def _post_with_retry(query, token):
    last_error = None
    for attempt in range(MAX_RETRIES):
        if attempt:
            time.sleep(5 * 2 ** (attempt - 1))
        try:
            resp = requests.post(
                GRAPHQL_URL,
                json={"query": query},
                headers={"Authorization": f"Bearer {token}"},
                timeout=60,
            )
        except requests.RequestException as e:
            last_error = repr(e)
            print(f"pr_meta: network error, will retry: {last_error}")
            continue
        if resp.status_code in (403, 429):
            retry_after = int(resp.headers.get("Retry-After") or 0)
            if retry_after:
                time.sleep(retry_after)
            last_error = f"HTTP {resp.status_code}"
            continue
        if resp.status_code == 200:
            try:
                payload = resp.json()
            except ValueError:
                last_error = "non-JSON 200 response body"
                print(f"pr_meta: {last_error}, will retry")
                continue
            if payload.get("data"):
                return payload
            last_error = json.dumps(payload.get("errors", []))[:500]
            print(f"pr_meta: retryable GraphQL failure: {last_error}")
            continue
        last_error = f"HTTP {resp.status_code}"
    raise RuntimeError(f"GraphQL request failed after {MAX_RETRIES} retries: {last_error}")


def run_pr_meta(pr_numbers, out_path, errors_path, token=None, batch_size=BATCH_SIZE,
                 owner=DEFAULT_OWNER, repo=DEFAULT_REPO):
    token = token or os.environ.get("GITHUB_TOKEN")
    if not token:
        raise SystemExit("GITHUB_TOKEN not set; run: export GITHUB_TOKEN=$(gh auth token)")
    out_path = Path(out_path)
    done = set()
    if out_path.exists():
        _, existing = read_jsonl(out_path)
        done = {r["number"] for r in existing}
    else:
        write_jsonl(out_path, [])
    todo = sorted(set(pr_numbers) - done)
    fetched = 0
    for start in range(0, len(todo), batch_size):
        batch = todo[start:start + batch_size]
        payload = _post_with_retry(build_query(batch, owner, repo), token)
        records, missing = parse_response(payload, batch)
        rate = (payload["data"].get("rateLimit") or {})
        if rate.get("remaining", 9999) < 100:
            reset = datetime.fromisoformat(rate["resetAt"].replace("Z", "+00:00"))
            wait = max(0.0, (reset - datetime.now(timezone.utc)).total_seconds()) + 5
            print(f"pr_meta: rate limit low ({rate['remaining']} left), sleeping {int(wait)}s until reset")
            time.sleep(wait)
        append_jsonl(out_path, records)
        if missing:
            with Path(errors_path).open("a", encoding="utf-8") as f:
                for n in missing:
                    f.write(json.dumps({"pr_number": n, "error": "not_found"}) + "\n")
        fetched += len(records)
        print(f"pr_meta: {min(start + batch_size, len(todo))}/{len(todo)} fetched")
    return fetched
