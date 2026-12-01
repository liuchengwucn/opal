import pytest

pytest.importorskip("pandas")
pytest.importorskip("scipy")
pytest.importorskip("matplotlib")

import pandas as pd
from opal.mining.analyze import (
    build_frame, prefix_distribution, subcategory_stats, latency_analysis, render_report,
    filter_post_port, pie_shares, latency_by_size, save_figures, monthly_counts,
    coverage_stats,
)


def make_commits():
    return [
        {"sha": "a", "date": "2026-06-01T00:00:00+00:00", "subject": "chore: remove x (#1)",
         "prefix": "chore", "subcategories": ["remove-dedup"], "pr_number": 1,
         "additions": 2, "deletions": 30, "files_changed": 1},
        {"sha": "b", "date": "2026-06-02T00:00:00+00:00", "subject": "feat: add y (#2)",
         "prefix": "feat", "subcategories": [], "pr_number": 2,
         "additions": 100, "deletions": 0, "files_changed": 3},
        {"sha": "c", "date": "2026-06-03T00:00:00+00:00", "subject": "refactor: golf z (#3)",
         "prefix": "refactor", "subcategories": ["golf"], "pr_number": 3,
         "additions": 1, "deletions": 20, "files_changed": 1},
        {"sha": "d", "date": "2026-06-04T00:00:00+00:00", "subject": "no prefix",
         "prefix": None, "subcategories": [], "pr_number": None,
         "additions": 5, "deletions": 5, "files_changed": 1},
    ]


def make_prs():
    return [
        {"number": 1, "created_at": "2026-05-30T00:00:00Z", "merged_at": "2026-05-31T00:00:00Z",
         "additions": 2, "deletions": 30, "labels": []},
        {"number": 2, "created_at": "2026-05-30T00:00:00Z", "merged_at": "2026-06-05T00:00:00Z",
         "additions": 100, "deletions": 0, "labels": []},
        {"number": 3, "created_at": "2026-06-01T00:00:00Z", "merged_at": "2026-06-02T12:00:00Z",
         "additions": 1, "deletions": 20, "labels": []},
    ]


def test_build_frame_merges_and_derives():
    df = build_frame(make_commits(), make_prs())
    assert len(df) == 4
    row = df[df.sha == "a"].iloc[0]
    assert row.net_lines == -28
    assert row.merge_latency_hours == 24.0
    assert pd.isna(df[df.sha == "d"].iloc[0].merge_latency_hours)


def test_build_frame_dedups_duplicate_pr_rows():
    prs = make_prs() + [make_prs()[0]]          # duplicated PR row
    df = build_frame(make_commits(), prs)
    assert len(df) == 4                          # no fan-out


def test_latency_analysis_values():
    import pytest
    commits = [
        {"sha": s, "date": f"2026-06-0{i+1}T00:00:00+00:00", "subject": f"chore: x (#{i+10})",
         "prefix": "chore", "subcategories": [], "pr_number": i + 10,
         "additions": add, "deletions": dele, "files_changed": 1}
        for i, (s, add, dele) in enumerate([
            ("e1", 0, 5), ("e2", 1, 4), ("e3", 4, 2), ("e4", 5, 1)])
    ]
    prs = [
        {"number": 10, "created_at": "2026-06-01T00:00:00Z", "merged_at": "2026-06-01T10:00:00Z",
         "additions": 0, "deletions": 0, "labels": []},
        {"number": 11, "created_at": "2026-06-01T00:00:00Z", "merged_at": "2026-06-01T20:00:00Z",
         "additions": 0, "deletions": 0, "labels": []},
        {"number": 12, "created_at": "2026-06-01T00:00:00Z", "merged_at": "2026-06-02T06:00:00Z",
         "additions": 0, "deletions": 0, "labels": []},
        {"number": 13, "created_at": "2026-06-01T00:00:00Z", "merged_at": "2026-06-02T16:00:00Z",
         "additions": 0, "deletions": 0, "labels": []},
    ]
    # net_lines: e1=-5, e2=-3 (improving); e3=+2, e4=+4 (other)
    # latencies: 10h, 20h, 30h, 40h
    out = latency_analysis(build_frame(commits, prs))
    assert out["n_improving"] == 2 and out["n_other"] == 2
    assert out["median_latency_improving"] == 15.0
    assert out["median_latency_other"] == 35.0
    assert out["mannwhitney_p"] == pytest.approx(1 / 3, abs=1e-9)   # exact two-sided p, n1=n2=2 fully separated
    assert out["spearman_rho"] == pytest.approx(1.0)                 # perfectly monotone


def test_build_frame_uses_closed_at_when_not_merged():
    commits = [{"sha": "a", "date": "2026-06-01T00:00:00+00:00", "subject": "chore: x (#9)",
                "prefix": "chore", "subcategories": [], "pr_number": 9,
                "additions": 1, "deletions": 2, "files_changed": 1}]
    prs = [{"number": 9, "created_at": "2026-05-30T00:00:00Z", "merged_at": None,
            "closed_at": "2026-05-31T12:00:00Z", "additions": 1, "deletions": 2, "labels": []}]
    df = build_frame(commits, prs)
    assert df.iloc[0].merge_latency_hours == 36.0


def test_prefix_distribution_includes_unclassified():
    dist = prefix_distribution(build_frame(make_commits(), make_prs()))
    assert dist.loc["chore", "count"] == 1
    assert dist.loc["unclassified", "count"] == 1
    assert abs(dist["pct"].sum() - 100.0) < 1e-6


def test_subcategory_stats():
    stats = subcategory_stats(build_frame(make_commits(), make_prs()))
    assert stats.loc["golf", "n"] == 1
    assert stats.loc["golf", "median_net_lines"] == -19


def test_latency_analysis_shapes():
    out = latency_analysis(build_frame(make_commits(), make_prs()))
    assert set(out) >= {"n_improving", "n_other", "median_latency_improving",
                        "median_latency_other", "mannwhitney_p", "spearman_rho", "spearman_p",
                        "rank_biserial"}


def test_render_report_contains_sections():
    df = build_frame(make_commits(), make_prs())
    md = render_report(prefix_distribution(df), subcategory_stats(df), latency_analysis(df),
                       meta={"mathlib_head": "abc", "n_commits": 4})
    assert "## Prefix distribution" in md and "## Six-tendency" in md and "## Merge latency" in md
    assert "abc" in md


def test_filter_post_port_cuts_port_era():
    commits = make_commits()
    commits[0] = {**commits[0], "date": "2023-03-01T00:00:00+00:00"}   # port era
    commits[1] = {**commits[1], "date": "2023-07-31T23:59:59+00:00"}   # last instant before the cutoff
    df = filter_post_port(build_frame(commits, make_prs()))
    assert set(df.sha) == {"c", "d"}


def test_pie_shares_merges_small_into_other():
    dist = pd.DataFrame(
        {"count": [60, 30, 5, 3, 1, 1], "pct": [60.0, 30.0, 5.0, 3.0, 1.0, 1.0]},
        index=["feat", "chore", "fix", "refactor", "ci", "test"],
    )
    shares = pie_shares(dist, min_pct=2.0)
    assert list(shares.index) == ["feat", "chore", "fix", "refactor", "other"]
    assert shares.loc["other"] == 2.0
    assert abs(shares.sum() - 100.0) < 1e-6


def test_pie_shares_no_other_when_all_large():
    dist = pd.DataFrame({"count": [70, 30], "pct": [70.0, 30.0]}, index=["feat", "chore"])
    shares = pie_shares(dist, min_pct=2.0)
    assert list(shares.index) == ["feat", "chore"]


def _size_bin_fixture():
    # engineering commits: churn = additions+deletions picks the bin; the sign of net_lines picks the group
    specs = [
        # (sha, add, del, latency_h)  → bin ≤10
        ("s1", 1, 5, 10.0),    # improving
        ("s2", 5, 1, 20.0),    # other
        # bin 11–50
        ("s3", 5, 20, 30.0),   # improving
        ("s4", 20, 5, 40.0),   # other
        # bin 51–200: only improving
        ("s5", 20, 100, 50.0),
    ]
    commits, prs = [], []
    for i, (sha, add, dele, lat) in enumerate(specs):
        commits.append({"sha": sha, "date": f"2026-06-0{i+1}T00:00:00+00:00",
                        "subject": f"chore: x (#{i+20})", "prefix": "chore",
                        "subcategories": [], "pr_number": i + 20,
                        "additions": add, "deletions": dele, "files_changed": 1})
        landed = pd.Timestamp("2026-06-01T00:00:00Z") + pd.Timedelta(hours=lat)
        prs.append({"number": i + 20, "created_at": "2026-06-01T00:00:00Z",
                    "merged_at": landed.isoformat(), "additions": add,
                    "deletions": dele, "labels": []})
    # non-engineering commits must be excluded
    commits.append({"sha": "s6", "date": "2026-06-06T00:00:00+00:00",
                    "subject": "feat: y (#26)", "prefix": "feat", "subcategories": [],
                    "pr_number": 26, "additions": 1, "deletions": 5, "files_changed": 1})
    prs.append({"number": 26, "created_at": "2026-06-01T00:00:00Z",
                "merged_at": "2026-06-01T05:00:00Z", "additions": 1, "deletions": 5,
                "labels": []})
    return build_frame(commits, prs)


def test_latency_by_size_medians_per_bin_and_group():
    table = latency_by_size(_size_bin_fixture())
    assert table.loc["≤10", "median_improving"] == 10.0
    assert table.loc["≤10", "median_other"] == 20.0
    assert table.loc["11–50", "median_improving"] == 30.0
    assert table.loc["11–50", "median_other"] == 40.0
    assert table.loc["51–200", "median_improving"] == 50.0
    assert table.loc["51–200", "n_other"] == 0
    assert table.loc["≤10", "n_improving"] == 1
    # the feat commit (s6) falls in no bin
    assert table["n_improving"].sum() + table["n_other"].sum() == 5


def test_render_report_with_size_table_adds_section():
    df = _size_bin_fixture()
    md = render_report(
        prefix_distribution(df), subcategory_stats(df), latency_analysis(df),
        meta={"mathlib_head": "abc", "n_commits": 6, "window_note": "post-port"},
        size_table=latency_by_size(df),
    )
    assert "by size bin" in md
    assert "post-port" in md


def test_monthly_counts_normalizes_prefix_like_distribution():
    commits = make_commits()
    commits[1] = {**commits[1], "prefix": "docs"}   # docs should merge into doc
    monthly = monthly_counts(build_frame(commits, make_prs()))
    assert "docs" not in monthly.columns
    assert monthly["doc"].sum() == 1
    assert monthly["unclassified"].sum() == 1


def test_coverage_stats_counts_labeled_engineering_commits():
    # make_commits: chore(labeled), feat, refactor(labeled), None-prefix
    cov = coverage_stats(build_frame(make_commits(), make_prs()))
    assert cov == {"n_eng": 2, "n_labeled": 2, "pct_labeled": 100.0}
    commits = make_commits()
    commits[0] = {**commits[0], "subcategories": []}
    cov = coverage_stats(build_frame(commits, make_prs()))
    assert cov["n_labeled"] == 1 and cov["pct_labeled"] == 50.0


def test_render_report_includes_coverage_note():
    df = build_frame(make_commits(), make_prs())
    md = render_report(prefix_distribution(df), subcategory_stats(df), latency_analysis(df),
                       meta={"mathlib_head": "abc", "n_commits": 4,
                             "coverage_note": "**Coverage disclosure**: rules cover 67.6%"})
    assert "Coverage disclosure" in md


def test_save_figures_writes_all_charts(tmp_path):
    df_full = build_frame(make_commits(), make_prs())
    save_figures(df_full, filter_post_port(df_full), tmp_path)
    assert (tmp_path / "monthly_by_prefix.png").exists()
    assert (tmp_path / "prefix_share.png").exists()
    assert (tmp_path / "subcategory_share.png").exists()
    assert (tmp_path / "latency_by_size.png").exists()
    assert not (tmp_path / "latency_by_improvement.png").exists()
