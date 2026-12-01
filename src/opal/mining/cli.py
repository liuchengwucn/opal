"""Pipeline command-line entry point: python -m opal.mining.cli <subcommand>."""
import argparse
from pathlib import Path


def main(argv=None):
    parser = argparse.ArgumentParser(prog="opal-mine")
    parser.add_argument("--data-dir", default="data", help="artifact directory")
    sub = parser.add_subparsers(dest="command", required=True)

    p_ingest = sub.add_parser("ingest", help="clone/update the repository and export full commit history (default mathlib4)")
    p_ingest.add_argument("--repo-dir", default=None, help="clone location, default <data-dir>/cache/mathlib4")
    p_ingest.add_argument("--repo-url", default=None, help="git clone URL, default mathlib4")
    p_ingest.add_argument("--no-clone", action="store_true", help="skip clone/fetch and use the existing repository")

    p_enrich = sub.add_parser("enrich", help="parse per-diff extra fields for the chore/refactor/perf subset")
    p_enrich.add_argument("--repo-dir", default=None)

    p_classify = sub.add_parser("classify", help="label commits with prefixes and the six maintenance tendencies")
    p_classify.add_argument("--validate", action="store_true", help="also emit a stratified validation sample CSV")
    p_classify.add_argument("--in-file", default=None, help="default: commits_enriched.jsonl if present, else commits.jsonl")

    p_prmeta = sub.add_parser("pr-meta", help="fetch PR metadata via GraphQL (requires GITHUB_TOKEN)")
    p_prmeta.add_argument("--repo", default=None,
                          help="owner/name, default leanprover-community/mathlib4")

    p_analyze = sub.add_parser("analyze", help="aggregate statistics and render the report")
    p_analyze.add_argument("--report-dir", default="reports")

    args = parser.parse_args(argv)
    data = Path(args.data_dir)

    if args.command == "ingest":
        from opal.mining import gitio, ingest
        repo = Path(args.repo_dir) if args.repo_dir else data / "cache" / "mathlib4"
        if not args.no_clone:
            url = args.repo_url or gitio.MATHLIB_URL
            print(f"cloning/updating {url} into {repo} ...")
            gitio.clone_or_update(repo, url=url)
        n = ingest.run_ingest(repo, data / "commits.jsonl")
        print(f"ingest: {n} commits -> {data / 'commits.jsonl'}")
    elif args.command == "enrich":
        from opal.mining import enrich
        repo = Path(args.repo_dir) if args.repo_dir else data / "cache" / "mathlib4"
        n = enrich.run_enrich(repo, data / "commits.jsonl", data / "commits_enriched.jsonl")
        print(f"enrich: {n} commits enriched -> {data / 'commits_enriched.jsonl'}")
    elif args.command == "classify":
        from opal.mining import classify
        from opal.mining.meta import read_jsonl
        default_in = data / "commits_enriched.jsonl"
        in_path = Path(args.in_file) if args.in_file else (
            default_in if default_in.exists() else data / "commits.jsonl")
        out = data / "commits_classified.jsonl"
        n = classify.run_classify(in_path, out)
        print(f"classify: {n} commits -> {out}")
        if args.validate:
            _, classified = read_jsonl(out)
            rows = classify.sample_for_validation(classified)
            csv_path = data / "validation_sample.csv"
            classify.write_validation_csv(rows, csv_path)
            print(f"validation sample: {len(rows)} rows -> {csv_path}")
    elif args.command == "pr-meta":
        from opal.mining import pr_meta
        from opal.mining.meta import read_jsonl
        _, classified = read_jsonl(data / "commits_classified.jsonl")
        numbers = sorted({c["pr_number"] for c in classified if c.get("pr_number")})
        kwargs = {}
        if args.repo:
            owner, repo_name = args.repo.split("/", 1)
            kwargs = {"owner": owner, "repo": repo_name}
        n = pr_meta.run_pr_meta(numbers, data / "prs.jsonl", data / "errors.jsonl", **kwargs)
        print(f"pr-meta: {n} new PRs -> {data / 'prs.jsonl'}")
    elif args.command == "analyze":
        from opal.mining import analyze
        path = analyze.run_analyze(
            data / "commits_classified.jsonl", data / "prs.jsonl", args.report_dir)
        print(f"analyze: report -> {path}")


if __name__ == "__main__":
    main()
