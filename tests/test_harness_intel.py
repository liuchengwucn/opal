"""intel: per-file token report + heuristic anchor ownership (approximate, advisory only)."""
from pathlib import Path

from opal.harness.intel import (build_token_report, map_anchors_to_files,
                                render_top_table, strip_anchor_fields)

FIXTURE = (Path(__file__).resolve().parent
           / "fixtures" / "mini_blueprint_harness")


def _make_tree(tmp_path):
    # Import-closure semantics: root module "P" needs a seed file P.lean that imports
    # every submodule to be scanned (otherwise a submodule falls outside the closure,
    # becomes a dead file, and is not returned by iter_source_files).
    (tmp_path / "P.lean").write_text(
        "import P.A\nimport P.B\n", encoding="utf-8")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text(
        "theorem foo : 1 = 1 := rfl\n", encoding="utf-8")
    (tmp_path / "P" / "B.lean").write_text(
        "def foo := 2\nlemma bar : True := trivial\n", encoding="utf-8")


def test_map_hit_multihit_and_miss(tmp_path):
    _make_tree(tmp_path)
    hits, unmapped = map_anchors_to_files(
        ["Ns.foo", "Ns.bar", "Ns.ghost"], tmp_path, ["P"])
    assert hits["P/A.lean"] == ["Ns.foo"]                # single hit
    assert hits["P/B.lean"] == ["Ns.bar", "Ns.foo"]      # a hit in several files is recorded per file
    assert unmapped == ["Ns.ghost"]                      # misses reported honestly


def test_short_name_word_boundary(tmp_path):
    (tmp_path / "P.lean").write_text("import P.A\n", encoding="utf-8")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text(
        "theorem foo_bar : True := trivial\n", encoding="utf-8")
    hits, unmapped = map_anchors_to_files(["foo"], tmp_path, ["P"])
    assert hits == {} and unmapped == ["foo"]            # foo_bar does not count as foo


def test_explicit_dotted_decl_matched(tmp_path):
    (tmp_path / "P.lean").write_text("import P.A\n", encoding="utf-8")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text(
        "theorem Ns.baz : True := trivial\n", encoding="utf-8")
    hits, unmapped = map_anchors_to_files(["Ns.baz"], tmp_path, ["P"])
    assert hits["P/A.lean"] == ["Ns.baz"] and unmapped == []


def test_primed_name_matched_and_not_prefix(tmp_path):
    (tmp_path / "P.lean").write_text("import P.A\n", encoding="utf-8")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text(
        "theorem add_comm' : True := trivial\n", encoding="utf-8")
    hits, unmapped = map_anchors_to_files(
        ["Ns.add_comm'", "Ns.add_comm"], tmp_path, ["P"])
    assert hits["P/A.lean"] == ["Ns.add_comm'"]   # primed name hits
    assert unmapped == ["Ns.add_comm"]            # unprimed name is not matched by add_comm'


def test_report_sorted_share_and_anchor_fields(tmp_path):
    _make_tree(tmp_path)
    bp = tmp_path / "blueprint" / "src"
    bp.mkdir(parents=True)
    (bp / "c.tex").write_text(r"\lean{Ns.foo, Ns.bar}", encoding="utf-8")
    baseline = {"breakdown": {"code_tokens": {"P/A.lean": 30, "P/B.lean": 70}}}
    report = build_token_report(baseline, tmp_path, bp, ["P"])
    assert report["schema_version"] == "token-report-1"
    assert report["total_tokens"] == 100
    assert [r["file"] for r in report["files"]] == ["P/B.lean", "P/A.lean"]
    assert report["files"][0]["share_pct"] == 70.0
    assert report["files"][0]["anchored_decls"] == ["Ns.bar", "Ns.foo"]
    assert report["files"][1]["anchor_count"] == 1
    assert report["unmapped_anchors"] == []


def test_report_degrades_without_blueprint(tmp_path):
    _make_tree(tmp_path)
    baseline = {"breakdown": {"code_tokens": {"P/A.lean": 30, "P/B.lean": 70}}}
    for bp in (None, tmp_path / "no_such_dir"):
        report = build_token_report(baseline, tmp_path, bp, ["P"])
        assert len(report["files"]) == 2                 # token table still complete
        assert all(r["anchor_count"] == 0 for r in report["files"])
        assert report["unmapped_anchors"] == []


def test_mini_fixture_anchors_all_mapped():
    breakdown = {  # fake token counts (report passes them through); anchor mapping uses real source and blueprint
        "MiniBlueprint/Basic.lean": 3, "MiniBlueprint/Extra.lean": 2,
        "MiniBlueprint/Golf.lean": 5, "MiniBlueprint.lean": 1}
    report = build_token_report(
        {"breakdown": {"code_tokens": breakdown}}, FIXTURE,
        FIXTURE / "blueprint" / "src", ["MiniBlueprint"])
    assert report["unmapped_anchors"] == []
    got = {r["file"]: r["anchored_decls"] for r in report["files"]}
    assert got["MiniBlueprint/Basic.lean"] == ["myAdd", "myAdd_comm"]
    assert got["MiniBlueprint/Extra.lean"] == ["wrapped_eq"]
    assert got["MiniBlueprint/Golf.lean"] == ["myAdd_rotate"]


def test_render_top_table_truncates_and_notes_unmapped():
    report = {"schema_version": "token-report-1", "total_tokens": 0,
              "files": [{"file": f"F{i}.lean", "tokens": 100 - i,
                         "share_pct": 1.0, "anchor_count": 0,
                         "anchored_decls": []} for i in range(10)],
              "unmapped_anchors": ["X.y"]}
    table = render_top_table(report)
    assert "F0.lean" in table and "F7.lean" in table
    assert "F8.lean" not in table                        # truncated at top-8
    assert "1 more anchors could not be located" in table


_ANCHORED_REPORT = {
    "schema_version": "token-report-1", "total_tokens": 100,
    "files": [
        {"file": "A.lean", "tokens": 70, "share_pct": 70.0,
         "anchor_count": 2, "anchored_decls": ["Ns.foo", "Ns.bar"]},
        {"file": "B.lean", "tokens": 30, "share_pct": 30.0,
         "anchor_count": 0, "anchored_decls": []},
    ],
    "unmapped_anchors": ["X.y"],
}


def test_strip_anchor_fields_drops_anchor_keys():
    stripped = strip_anchor_fields(_ANCHORED_REPORT)
    assert stripped["schema_version"] == "token-report-1"
    assert stripped["total_tokens"] == 100
    assert "unmapped_anchors" not in stripped
    assert "anchor_count" not in stripped
    assert "anchored_decls" not in stripped
    assert stripped["files"] == [
        {"file": "A.lean", "tokens": 70, "share_pct": 70.0},
        {"file": "B.lean", "tokens": 30, "share_pct": 30.0},
    ]
    for f in stripped["files"]:
        assert "anchor_count" not in f
        assert "anchored_decls" not in f


def test_render_top_table_anchors_false_omits_anchor_content():
    table = render_top_table(_ANCHORED_REPORT, anchors=False)
    assert "anchor" not in table
    assert "A.lean" in table and "70" in table
    assert "share" in table                                # non-anchor columns still present


def test_render_top_table_default_unchanged():
    table = render_top_table(_ANCHORED_REPORT)
    assert "anchors" in table
    assert "1 more anchors could not be located" in table
