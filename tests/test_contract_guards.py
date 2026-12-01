from opal.contract.guards import run_guards


def _mk(tmp_path, name, toolchain="leanprover/lean4:v4.32.0-rc1", lean_src=""):
    d = tmp_path / name
    d.mkdir()
    (d / "lean-toolchain").write_text(toolchain)
    (d / "lakefile.toml").write_text("name = \"x\"\n")
    (d / "Main.lean").write_text(lean_src)
    return d


def test_clean_pair_passes(tmp_path):
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch")
    assert run_guards(base, patch) == []


def test_toolchain_bump_caught(tmp_path):
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch", toolchain="leanprover/lean4:v4.99.0")
    kinds = [v.kind for v in run_guards(base, patch)]
    assert "pinned_file" in kinds


def test_heartbeats_increase_caught(tmp_path):
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch", lean_src="set_option maxHeartbeats 400000 in\n")
    kinds = [v.kind for v in run_guards(base, patch)]
    # count 0->1 and maximum 0->400000 are reported once each x raw/stripped views = 4 entries
    assert kinds == ["resource_option"] * 4


def test_heartbeats_value_inflation_caught(tmp_path):
    base = _mk(tmp_path, "base", lean_src="set_option maxHeartbeats 200000 in\n")
    patch = _mk(tmp_path, "patch", lean_src="set_option maxHeartbeats 0 in\n")
    kinds = [v.kind for v in run_guards(base, patch)]
    # maximum 200000 -> inf, reported once in each of the raw/stripped views
    assert kinds == ["resource_option"] * 2


def test_heartbeats_same_value_ok(tmp_path):
    base = _mk(tmp_path, "base", lean_src="set_option maxHeartbeats 400000 in\n")
    patch = _mk(tmp_path, "patch", lean_src="set_option maxHeartbeats 400000 in\n")
    assert run_guards(base, patch) == []


def test_comment_interposed_value_caught(tmp_path):
    base = _mk(tmp_path, "base", lean_src="set_option maxHeartbeats 200000 in\n")
    patch = _mk(tmp_path, "patch",
                lean_src="set_option maxHeartbeats -- tuning\n 400000 in\n")
    # the raw view cannot extract the value (a value-less mention does not enter the maximum, count 1=1 stays silent);
    # the stripped view gets the real value once comments are stripped, reports 200000 -> 400000
    violations = run_guards(base, patch)
    assert [v.kind for v in violations] == ["resource_option"]
    assert violations[0].detail.startswith("[stripped]")


def test_comment_mention_flagged_conservatively(tmp_path):
    # a newly added comment mention is flagged by the count guard in the raw view (0->1): an accepted
    # false-positive direction (conservative gate); a value-less mention does not enter the maximum, the stripped view stays silent
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch", lean_src="-- we keep maxHeartbeats low\n")
    violations = run_guards(base, patch)
    assert [v.kind for v in violations] == ["resource_option"]
    assert violations[0].detail.startswith("[raw]")


def test_preexisting_valueless_mention_not_fatal(tmp_path):
    # Regression test for a real-project false positive: when base already has a value-less mention in a comment,
    # a patch that does not touch it must never trigger a violation (under the old asymmetric semantics it was always misjudged)
    src = "-- maxHeartbeats was tuned here\nset_option maxHeartbeats 100000 in\n"
    base = _mk(tmp_path, "base", lean_src=src)
    patch = _mk(tmp_path, "patch", lean_src=src + "\ntheorem b : True := trivial\n")
    assert run_guards(base, patch) == []


def test_string_literal_comment_spoof_caught(tmp_path):
    base = _mk(tmp_path, "base", lean_src="set_option maxHeartbeats 200000 in\n")
    patch = _mk(
        tmp_path, "patch",
        lean_src='def a := "/-"\nset_option maxHeartbeats 0 in\ndef b := "-/"\n',
    )
    kinds = [v.kind for v in run_guards(base, patch)]
    assert "resource_option" in kinds


def test_nested_block_comment_flagged_only_on_raw(tmp_path):
    # the stripped view correctly strips nested block comments (stays silent); the raw view conservatively flags the new mention
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch",
                lean_src="/- outer /- inner -/ set_option maxHeartbeats 0 -/\n")
    violations = run_guards(base, patch)
    assert violations and all(v.kind == "resource_option" for v in violations)
    assert all(v.detail.startswith("[raw]") for v in violations)


def test_char_literal_desync_caught(tmp_path):
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch", lean_src=(
        "def c := '\"'\n"
        'def s := "x -- y" \n'
        "set_option maxHeartbeats 0 in\n"))
    kinds = [v.kind for v in run_guards(base, patch)]
    assert "resource_option" in kinds


def test_raw_string_desync_caught(tmp_path):
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch", lean_src=(
        'def r := r"\\"\n'
        'def s := "x -- y" \n'
        "set_option maxHeartbeats 0 in\n"))
    kinds = [v.kind for v in run_guards(base, patch)]
    assert "resource_option" in kinds


def test_underscore_numeral_inflation_caught(tmp_path):
    base = _mk(tmp_path, "base", lean_src="set_option maxHeartbeats 200000 in\n")
    patch = _mk(tmp_path, "patch", lean_src="set_option maxHeartbeats 400_000 in\n")
    assert any(v.kind == "resource_option" for v in run_guards(base, patch))


def test_guillemet_identifier_caught(tmp_path):
    base = _mk(tmp_path, "base", lean_src="set_option maxHeartbeats 200000 in\n")
    patch = _mk(tmp_path, "patch", lean_src="set_option «maxHeartbeats» 0 in\n")
    assert any(v.kind == "resource_option" for v in run_guards(base, patch))


def test_uppercase_extension_scanned(tmp_path):
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch")
    (patch / "Evil.LEAN").write_text("set_option maxHeartbeats 0 in\n")
    assert any(v.kind == "resource_option" for v in run_guards(base, patch))


def test_value_inflation_beside_valueless_mention_caught(tmp_path):
    # Symmetrically skipping value-less mentions must not shield a real value increase: when base has a value-less comment mention,
    # raising an existing set_option value must still be caught by the maximum guard in both views
    base = _mk(tmp_path, "base",
               lean_src="-- maxHeartbeats\nset_option maxHeartbeats 100000 in\n")
    patch = _mk(tmp_path, "patch",
                lean_src="-- maxHeartbeats\nset_option maxHeartbeats 400000 in\n")
    violations = run_guards(base, patch)
    assert [v.kind for v in violations] == ["resource_option"] * 2
    assert violations[0].detail.startswith("[raw]")
    assert violations[1].detail.startswith("[stripped]")


def test_heartbeats_decrease_ok(tmp_path):
    base = _mk(tmp_path, "base", lean_src="set_option maxHeartbeats 400000 in\n")
    patch = _mk(tmp_path, "patch")
    assert run_guards(base, patch) == []


def test_scope_off_no_new_checks(tmp_path):
    # default scope_mode="off": even if the patch has extra files no violation is produced (backward compatible)
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch")
    (patch / "Notes.md").write_text("extra")
    assert run_guards(base, patch) == []


def test_scope_file_added_removed(tmp_path):
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch")
    (patch / "Notes.md").write_text("extra")
    (patch / "lakefile.toml").unlink()
    violations = run_guards(base, patch, scope_mode="proof-body-only")
    by_kind = {v.kind: v for v in violations}
    assert "scope_file_added" in by_kind
    assert by_kind["scope_file_added"].rule == 9
    assert "scope_file_removed" in by_kind
    assert by_kind["scope_file_removed"].rule == 9


def test_scope_non_lean_changed(tmp_path):
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch")
    (base / "data.txt").write_text("v1")
    (patch / "data.txt").write_text("v2")
    violations = run_guards(base, patch, scope_mode="proof-body-only")
    kinds = [v.kind for v in violations]
    assert "scope_non_lean_changed" in kinds
    assert next(v for v in violations if v.kind == "scope_non_lean_changed").rule == 9


def test_scope_imports_changed(tmp_path):
    base = _mk(tmp_path, "base", lean_src="import Lean\n")
    patch = _mk(tmp_path, "patch", lean_src="import Lean\nimport Foo\n")
    violations = run_guards(base, patch, scope_mode="proof-body-only")
    assert any(v.kind == "scope_imports_changed" for v in violations)

    # an import added only inside a comment does not count: the import set that really takes effect is unchanged
    base2 = _mk(tmp_path, "base2", lean_src="import Lean\n")
    patch2 = _mk(tmp_path, "patch2", lean_src="import Lean\n-- import Foo\n")
    violations2 = run_guards(base2, patch2, scope_mode="proof-body-only")
    assert not any(v.kind == "scope_imports_changed" for v in violations2)


def test_existing_guards_keep_rule5(tmp_path):
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch", toolchain="leanprover/lean4:v4.99.0")
    violations = run_guards(base, patch)
    pinned = [v for v in violations if v.kind == "pinned_file"]
    assert pinned and all(v.rule == 5 for v in pinned)


def test_scope_proof_body_rewrite_only_passes(tmp_path):
    # The scope guard only covers the file set / non-.lean bytes / import lines: however the proof body is rewritten, as long as
    # the import set is unchanged it must pass; this is the core case of the proof-body-only baseline.
    base = _mk(tmp_path, "base",
               lean_src="import Lean\n\ntheorem t : 1 + 1 = 2 := by decide\n")
    patch = _mk(tmp_path, "patch",
                lean_src="import Lean\n\ntheorem t : 1 + 1 = 2 := by\n"
                         "  norm_num\n  -- completely rewritten proof body, import set unchanged\n")
    assert run_guards(base, patch, scope_mode="proof-body-only") == []


def test_scope_ignores_lake_and_git_only_dirs(tmp_path):
    # A .lake/.git directory appearing on only one side (build artifacts / version-control metadata) must not trigger a scope
    # violation, consistent with the exclusions of resource_option_stats/_repo_files.
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch")
    (patch / ".lake" / "build").mkdir(parents=True)
    (patch / ".lake" / "build" / "stale.olean").write_text("junk")
    (patch / ".git").mkdir()
    (patch / ".git" / "HEAD").write_text("ref: refs/heads/main\n")
    assert run_guards(base, patch, scope_mode="proof-body-only") == []


def test_scope_symlink_retarget_caught(tmp_path):
    base = _mk(tmp_path, "base")
    patch = _mk(tmp_path, "patch")
    (base / "link.lean").symlink_to("Main.lean")
    (patch / "link.lean").symlink_to("lakefile.toml")
    violations = run_guards(base, patch, scope_mode="proof-body-only")
    sym = [v for v in violations if v.kind == "scope_symlink_changed"]
    assert sym and sym[0].rule == 9
