"""diff rules: ΔR, null propagation, three census columns, guardrail flags, meta comparability."""
import json

from opal.metrics.cli import main as cli_main
from opal.metrics.diff import R_KEYS, compute_diff


def _mk(R_over=None, census=None, meta_over=None, node_count=3, nodes=None,
        suspects=None, anchor_counts=None):
    R = {"elab_heartbeats": None, "mathlib_dup": 0, "code_tokens": 100,
         "import_closure": 10, "deprecated_refs": 0, "blueprint_deviation": 0}
    R.update(R_over or {})
    meta = {"schema_version": 3, "tier": "env", "script_hash": "h",
            "heartbeats_script_hash": "hh", "mathlib_rev": "m", "project": "p"}
    meta.update(meta_over or {})
    bp = {"node_count": node_count}
    if nodes is not None:
        bp["nodes"] = nodes
    if anchor_counts is not None:
        bp["anchor_node_counts"] = anchor_counts
    return {"meta": meta, "R": R,
            "breakdown": {
                "blueprint_deviation": bp,
                "code_tokens_suspects": suspects or {
                    "adjacency": {}, "interpolated_str_defs": {}},
            },
            "census": census or {}}


def test_delta_and_null_propagation():
    d = compute_diff(_mk(), _mk({"code_tokens": 90, "elab_heartbeats": 5}), set())
    assert d["delta_R"]["code_tokens"] == -10
    assert d["delta_R"]["elab_heartbeats"] is None   # null on the base side
    assert d["delta_R"]["import_closure"] == 0


def test_census_three_columns_and_deletion_flag():
    base = _mk(census={"a": "1", "b": "2", "c": "3"})
    patch = _mk(census={"a": "1", "b": "9", "d": "4"})
    d = compute_diff(base, patch, set())
    assert d["census_diff"] == {"added": ["d"], "removed": ["c"],
                                "type_changed": ["b"]}
    assert d["undeclared_deletions"] == ["c"]


def test_declared_deletion_not_flagged():
    d = compute_diff(_mk(census={"a": "1", "c": "3"}),
                     _mk(census={"a": "1"}), {"c"})
    assert d["census_diff"]["removed"] == ["c"]
    assert d["undeclared_deletions"] == []


def test_blueprint_node_decrease_flag():
    assert compute_diff(_mk(node_count=3), _mk(node_count=2), set())[
        "blueprint_node_decrease"] is True
    assert compute_diff(_mk(node_count=3), _mk(node_count=3), set())[
        "blueprint_node_decrease"] is False
    assert compute_diff(_mk(node_count=None), _mk(node_count=2), set())[
        "blueprint_node_decrease"] is False   # missing data causes no false alarm


def test_blueprint_node_removed_catches_count_neutral_swap():
    # delete 1 uncovered node + add 1 filler node: the count is unchanged but the vanished identity must be flagged
    # (count-neutral laundering-channel regression)
    base = _mk(nodes=["t1", "lem:old"], node_count=2)
    patch = _mk(nodes=["t1", "filler:new"], node_count=2)
    d = compute_diff(base, patch, set())
    assert d["blueprint_node_removed"] == ["lem:old"]
    assert d["blueprint_node_decrease"] is False
    # no identity table (old schema): no false alarm
    assert compute_diff(_mk(nodes=None), _mk(nodes=None), set())[
        "blueprint_node_removed"] == []


def test_blueprint_anchor_reuse_flag():
    # killing two birds with one stone (the observed CFT-open shape): the node count covered by one declaration rising to >= 2 must be flagged
    base = _mk(anchor_counts={"Rep.norm_comm": 1, "Old.shared": 2})
    patch = _mk(anchor_counts={"Rep.norm_comm": 2, "Old.shared": 2,
                               "New.single": 1})
    d = compute_diff(base, patch, set())
    assert d["blueprint_anchor_reuse"] == ["Rep.norm_comm"]
    # legitimate paths do not false-alarm: a new anchor of multiplicity 1 (New.single) and
    # pre-existing reuse in base that did not grow (Old.shared) are both unflagged; identical sides -> empty
    assert compute_diff(patch, patch, set())["blueprint_anchor_reuse"] == []
    # a brand-new declaration anchoring two nodes directly (0 -> 2) is also killing two birds with one stone
    d = compute_diff(_mk(anchor_counts={}),
                     _mk(anchor_counts={"Fresh.two": 2}), set())
    assert d["blueprint_anchor_reuse"] == ["Fresh.two"]


def test_blueprint_anchor_reuse_missing_data_degrades_empty():
    # old schema / old envdata cache has no anchor_node_counts: missing data on either side causes no false alarm
    assert compute_diff(_mk(), _mk(anchor_counts={"A": 2}), set())[
        "blueprint_anchor_reuse"] == []
    assert compute_diff(_mk(anchor_counts={}), _mk(), set())[
        "blueprint_anchor_reuse"] == []


def test_new_interpolation_suspects_flag():
    base = _mk(suspects={"adjacency": {"A.lean": ['x!"a"']},
                         "interpolated_str_defs": {}})
    patch = _mk(suspects={"adjacency": {"A.lean": ['x!"a"', 'y!"b"'],
                                        "B.lean": ['z!"c"']},
                          "interpolated_str_defs": {"C.lean": 1}})
    d = compute_diff(base, patch, set())
    assert d["new_interpolation_suspects"]["adjacency_files"] == ["A.lean", "B.lean"]
    assert d["new_interpolation_suspects"]["interpolated_str_defs"] == ["C.lean"]


def test_adjacency_line_identity_stable_and_swap_flagged():
    # identity = multiset of line text: the same text does not false-alarm on a position move; changed content (including in-place replacement) must be reported
    base = _mk(suspects={"adjacency": {"A.lean": ['x!"a"']},
                         "interpolated_str_defs": {}})
    moved = _mk(suspects={"adjacency": {"A.lean": ['x!"a"']},
                          "interpolated_str_defs": {}})
    assert compute_diff(base, moved, set())[
        "new_interpolation_suspects"]["adjacency_files"] == []
    swapped = _mk(suspects={"adjacency": {"A.lean": ['y!"b"']},
                            "interpolated_str_defs": {}})
    assert compute_diff(base, swapped, set())[
        "new_interpolation_suspects"]["adjacency_files"] == ["A.lean"]
    # a rise in the multiplicity of the same line text (duplicating an existing suspicious line) must also be reported
    dup = _mk(suspects={"adjacency": {"A.lean": ['x!"a"', 'x!"a"']},
                        "interpolated_str_defs": {}})
    assert compute_diff(base, dup, set())[
        "new_interpolation_suspects"]["adjacency_files"] == ["A.lean"]


def test_interpolated_defs_count_increase_flagged():
    # add one more interpolatedStr definition in a file that already has one: no new file but the count rises
    base = _mk(suspects={"adjacency": {}, "interpolated_str_defs": {"D.lean": 1}})
    patch = _mk(suspects={"adjacency": {}, "interpolated_str_defs": {"D.lean": 2}})
    d = compute_diff(base, patch, set())
    assert d["new_interpolation_suspects"]["interpolated_str_defs"] == ["D.lean"]
    # v1 old format (file list) reads as 1 each, no crash and no false alarm
    old = _mk(suspects={"adjacency": {}, "interpolated_str_defs": ["D.lean"]})
    assert compute_diff(old, base, set())[
        "new_interpolation_suspects"]["interpolated_str_defs"] == []


def test_meta_mismatch_flags():
    d = compute_diff(_mk(), _mk(), set())
    assert not any(d["meta"].values())
    d = compute_diff(_mk(meta_over={"schema_version": 1}), _mk(), set())
    assert d["meta"]["schema_version_mismatch"] is True
    # a different tier silently disables the census guardrail, so there must be a signal
    d = compute_diff(_mk(meta_over={"tier": "fast"}), _mk(), set())
    assert d["meta"]["tier_mismatch"] is True
    d = compute_diff(_mk(meta_over={"script_hash": "other"}), _mk(), set())
    assert d["meta"]["script_hash_mismatch"] is True


def test_cli_diff_end_to_end(tmp_path):
    base_p = tmp_path / "base.json"
    patch_p = tmp_path / "patch.json"
    out_p = tmp_path / "delta.json"
    base_p.write_text(json.dumps(_mk(census={"a": "1", "b": "2"})),
                      encoding="utf-8")
    patch_p.write_text(json.dumps(_mk(census={"a": "1"})), encoding="utf-8")
    declared_p = tmp_path / "declared.txt"
    declared_p.write_text("\ufeffb\n", encoding="utf-8")  # must still match with a BOM
    rc = cli_main(["diff", str(base_p), str(patch_p), "--out", str(out_p),
                   "--declared-deletions", str(declared_p)])
    assert rc == 0
    d = json.loads(out_p.read_text(encoding="utf-8"))
    assert d["census_diff"]["removed"] == ["b"]
    assert d["undeclared_deletions"] == []

    rc = cli_main(["diff", str(base_p), str(patch_p), "--out", str(out_p)])
    assert rc == 0
    d = json.loads(out_p.read_text(encoding="utf-8"))
    assert d["undeclared_deletions"] == ["b"]


def test_cli_diff_error_clears_stale_output(tmp_path):
    # an error path must not leave the previous round's delta.json (same stale-artifact contract as measure)
    base_p = tmp_path / "base.json"
    out_p = tmp_path / "delta.json"
    base_p.write_text(json.dumps(_mk()), encoding="utf-8")
    corrupt = tmp_path / "corrupt.json"
    corrupt.write_text("{not json", encoding="utf-8")
    rc = cli_main(["diff", str(base_p), str(base_p), "--out", str(out_p)])
    assert rc == 0 and out_p.exists()
    rc = cli_main(["diff", str(base_p), str(corrupt), "--out", str(out_p)])
    assert rc == 2
    assert not out_p.exists()


def test_unreached_delta_informational():
    base = {"R": {k: 0 for k in R_KEYS}, "census": {}, "meta": {},
            "breakdown": {"unreached_files": {"P/Dead.lean": 100,
                                              "P/Gone.lean": 5}}}
    patch = {"R": {k: 0 for k in R_KEYS}, "census": {}, "meta": {},
             "breakdown": {"unreached_files": {"P/Dead.lean": 8,
                                               "P/New.lean": 3}}}
    d = compute_diff(base, patch, set())
    assert d["unreached_delta"] == {
        "added": {"P/New.lean": 3},
        "removed": {"P/Gone.lean": 5},
        "changed": {"P/Dead.lean": [100, 8]},
    }
    # informational only: must produce no guardrail flag
    assert d["undeclared_deletions"] == []


def test_unreached_delta_missing_field_degrades_empty():
    base = {"R": {k: 0 for k in R_KEYS}, "census": {}, "meta": {},
            "breakdown": {}}
    d = compute_diff(base, dict(base), set())
    assert d["unreached_delta"] == {"added": {}, "removed": {}, "changed": {}}

def test_suppress_blueprint_none_breakdown_no_crash():
    """suppress_blueprint regression: when the blueprint_deviation breakdown key exists with value
    None (R is also None on that side), compute_diff must not crash;
    delta propagates None and the node guardrail flags stay empty."""
    def _suppress(m):
        m["breakdown"]["blueprint_deviation"] = None
        m["R"]["blueprint_deviation"] = None
        return m

    d = compute_diff(_suppress(_mk()), _suppress(_mk()), set())
    assert d["delta_R"]["blueprint_deviation"] is None
    assert d["blueprint_node_removed"] == []
    assert d["blueprint_node_decrease"] is False
    assert d["blueprint_anchor_reuse"] == []
