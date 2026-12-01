"""code_tokens lexical counting."""
import pytest

from opal.metrics.runner import StepError
from opal.metrics.textual import (_parse_header_imports, count_file_tokens,
                                  measure_code_tokens, measure_sources,
                                  partition_source_files)


def test_comments_and_docstrings_zero():
    assert count_file_tokens("-- line\n/- block /- nested -/ -/\n/-- doc -/\n") == 0


def test_basic_token_kinds():
    # def, f, :, =, 1 -- `:=` counts 2 as single characters (basis documented)
    assert count_file_tokens("def f := 1") == 5


def test_string_literal_is_one_token():
    # example, :, =, "a b c"
    assert count_file_tokens('example := "a b c"') == 4


def test_rename_and_layout_insensitive():
    a = "theorem foo_bar (n : Nat) : n = n := rfl"
    b = "theorem x (m : Nat) : m = m :=\n    rfl"
    assert count_file_tokens(a) == count_file_tokens(b)


def test_measure_scans_root_modules_only(tmp_path):
    (tmp_path / "P.lean").write_text("import P.A\n")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text("def a := 1\n-- comment\n")
    (tmp_path / "Other").mkdir()
    (tmp_path / "Other" / "B.lean").write_text("def b := 2\n")
    total, br = measure_code_tokens(tmp_path, ["P"])
    assert set(br) == {"P.lean", "P/A.lean"}
    assert total == br["P.lean"] + br["P/A.lean"]


def test_guillemet_quote_cannot_desync():
    # a quote inside the «"» quoted name must not swallow the following code: desync would break additivity
    decoy = 'def «"» := 1\n'
    body = "theorem t (n : Nat) : n = n := rfl\n"
    tail = 'def marker := "x"\n'
    assert count_file_tokens(decoy + body + tail) == \
        count_file_tokens(decoy) + count_file_tokens(body) + count_file_tokens(tail)


def test_raw_string_backslash_not_escape():
    # r"\" is a complete raw string (\ is not an escape)
    s = 'def x := r"\\"\n'
    t = "def y := 2\n"
    assert count_file_tokens(s + t) == count_file_tokens(s) + count_file_tokens(t)


def test_char_literal_with_quote():
    s = "def c := '\"'\n"
    t = 'def d := "z"\n'
    assert count_file_tokens(s + t) == count_file_tokens(s) + count_file_tokens(t)


def test_string_containing_comment_markers():
    assert count_file_tokens('def s := "-- /- x -/"') == count_file_tokens('def s := "y"')


def test_backslash_newline_in_string_bounded():
    # unterminated escape across lines: deterministic behavior that does not swallow a large stretch (matching the implementation convention is enough)
    text = 'def a := "x\\\n" \ndef b := 1\n'
    assert count_file_tokens(text) == count_file_tokens('def a := "x" \ndef b := 1\n')


def test_interpolation_quote_parity_cannot_desync():
    # a bare quote injected by a char literal inside an interpolation must not flip the parity and swallow the following text
    decoy = 'def x := s!"{\'"\'}"\n'     # i.e. s!"{'"'}" (bare quote, no \" escape)
    body = "theorem t (n : Nat) : n = n := rfl\n"
    tail = 'def marker := "x"\n'
    assert count_file_tokens(decoy + body + tail) == \
        count_file_tokens(decoy) + count_file_tokens(body) + count_file_tokens(tail)


def test_interpolation_code_counted_normally():
    # def, z, :, =, s!, "a string", x, +, y == 9; the interpolation delimiters {} do not count
    assert count_file_tokens('def z := s!"a{x + y}b"') == 9


def test_nested_interpolation():
    inner = 's!"{s!"{n}"}"'
    a = f"def u := {inner}\n"
    b = "def v := 2\n"
    assert count_file_tokens(a + b) == count_file_tokens(a) + count_file_tokens(b)


def test_panic_plain_string_cannot_desync():
    # panic! followed by an ordinary string: the { in "a{" is a literal character and must not enter a fake interpolation segment and swallow the following text
    decoy = 'def f : Nat := panic!"a{"\n'
    body = "theorem t (n : Nat) : n = n := rfl\n"
    tail = 'def marker := "x"\n'
    assert count_file_tokens(decoy + body + tail) == \
        count_file_tokens(decoy) + count_file_tokens(body) + count_file_tokens(tail)


def test_non_whitelist_bang_string_is_plain():
    # es! is not on the whitelist: treated as an ordinary string (correct only if the whole word segment is not equal to s!)
    a = 'def a := es!"x{y}"\n'
    b = "def b := 1\n"
    assert count_file_tokens(a + b) == count_file_tokens(a) + count_file_tokens(b)


def test_find_interpolation_suspects(tmp_path):
    (tmp_path / "P.lean").write_text("import P.A\nimport P.B\n")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text(
        'def f := panic!"boom"\ndef g := s!"{x}"\n')
    (tmp_path / "P" / "B.lean").write_text(
        "open Lean.Parser in\ndef myInterp := interpolatedStr term\n")
    from opal.metrics.textual import find_interpolation_suspects
    s = find_interpolation_suspects(tmp_path, ["P"])
    assert list(s["adjacency"]) == ["P/A.lean"]      # panic!" adjacency; s!" does not count
    # site identity = whitespace-stripped text of its line (a byte offset would be shifted by unrelated edits)
    assert s["adjacency"]["P/A.lean"] == ['def f := panic!"boom"']
    # defs are counted: adding another definition in the same file must also produce a diff signal
    assert s["interpolated_str_defs"] == {"P/B.lean": 1}


def test_bom_not_a_token(tmp_path):
    # a BOM is invisible to Lean and must not become a phantom token (stripping the BOM != free reward)
    (tmp_path / "P.lean").write_text("import P.A\nimport P.B\n")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text("def a := 1\n", encoding="utf-8-sig")
    (tmp_path / "P" / "B.lean").write_text("def a := 1\n", encoding="utf-8")
    from opal.metrics.textual import measure_code_tokens
    _, br = measure_code_tokens(tmp_path, ["P"])
    assert br["P/A.lean"] == br["P/B.lean"]


def test_spaced_whitelist_interpolator():
    # whitespace between s! and the quote is still an interpolated string (the Lean parser tolerates trivia)
    decoy = 'def x := s! "{\'"\'}"\n'      # target text def x := s! "{'"'}"
    body = "theorem t (n : Nat) : n = n := rfl\n"
    tail = 'def marker := "x"\n'
    assert count_file_tokens(decoy + body + tail) == \
        count_file_tokens(decoy) + count_file_tokens(body) + count_file_tokens(tail)
    # the spaced form and the adjacent form count the same
    assert count_file_tokens('def z := s! "a{x + y}b"') == \
        count_file_tokens('def z := s!"a{x + y}b"')


def test_comment_between_interpolator_and_string():
    a = 'def u := s! /- c -/ "{n}"\n'
    b = "def v := 2\n"
    assert count_file_tokens(a + b) == count_file_tokens(a) + count_file_tokens(b)


def test_spaced_panic_plain_and_unflagged(tmp_path):
    # the spaced form panic! is an ordinary string and does not enter the adjacency signal (the agreed basis)
    a = 'def f := panic! "a{"\n'
    b = "def g := 1\n"
    assert count_file_tokens(a + b) == count_file_tokens(a) + count_file_tokens(b)
    (tmp_path / "P.lean").write_text("import P.A\n")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text(a)
    from opal.metrics.textual import find_interpolation_suspects
    assert find_interpolation_suspects(tmp_path, ["P"])["adjacency"] == {}


def test_header_imports_skip_trivia_and_stop_at_first_decl():
    text = ("-- license\n/- block /- nested -/ still -/\nprelude\n"
            "import Foo.Bar\nimport Baz\n"
            "def x := 1\nimport After.Stop\n")
    assert _parse_header_imports(text) == ["Foo.Bar", "Baz"]


def test_header_imports_module_system_modifiers():
    text = ("module\npublic import A.B\nimport all C\nmeta import D\n"
            "theorem t : True := .intro\n")
    assert _parse_header_imports(text) == ["A.B", "C", "D"]


def test_header_import_adjacent_comment_bounded():
    # the ident shape excludes '-': Foo.Bar--x is cut at the comment (consistent with Lean a--b semantics)
    assert _parse_header_imports("import Foo.Bar--x\nimport Baz\n") == \
        ["Foo.Bar", "Baz"]


def test_header_import_in_string_not_an_edge():
    # Header parsing is immune to strings: a line-initial import hidden in a string produces no edge;
    # this is the core regression test for the false-negative Δ hole of the full-text-scan approach
    text = 'def s := "\nimport Hidden.Module\n"\ndef t := 1\n'
    assert _parse_header_imports(text) == []


def test_closure_chain_external_filtered_and_partition(tmp_path):
    (tmp_path / "P.lean").write_text("import Mathlib.Tactic\nimport P.A\n")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text("import P.B\ndef a := 1\n")
    (tmp_path / "P" / "B.lean").write_text("def b := 2\n")
    (tmp_path / "P" / "Dead.lean").write_text("def dead := 3\n")
    counted, dead = partition_source_files(tmp_path, ["P"])
    assert [str(p.relative_to(tmp_path)) for p in counted] == \
        ["P.lean", "P/A.lean", "P/B.lean"]
    assert [str(p.relative_to(tmp_path)) for p in dead] == ["P/Dead.lean"]


def test_closure_diamond_visits_once(tmp_path):
    (tmp_path / "P.lean").write_text("import P.A\nimport P.B\n")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text("import P.D\n")
    (tmp_path / "P" / "B.lean").write_text("import P.D\n")
    (tmp_path / "P" / "D.lean").write_text("def d := 4\n")
    counted, dead = partition_source_files(tmp_path, ["P"])
    assert [str(p.relative_to(tmp_path)) for p in counted] == \
        ["P.lean", "P/A.lean", "P/B.lean", "P/D.lean"]
    assert dead == []


def test_missing_root_seed_raises(tmp_path):
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text("def a := 1\n")
    with pytest.raises(StepError, match="seed file missing"):
        partition_source_files(tmp_path, ["P"])


def test_pathological_module_name_ignored(tmp_path):
    # `..evil` becomes `//evil.lean` after replace, which would reset to the filesystem root:
    # the escape guard must filter it out without crashing
    (tmp_path / "P.lean").write_text("import ..evil\nimport P.A\n")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text("def a := 1\n")
    counted, _ = partition_source_files(tmp_path, ["P"])
    assert [str(p.relative_to(tmp_path)) for p in counted] == \
        ["P.lean", "P/A.lean"]


def test_measure_excludes_dead_files(tmp_path):
    (tmp_path / "P.lean").write_text("import P.A\n")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text("def a := 1\n")
    (tmp_path / "P" / "Dead.lean").write_text("theorem big : True := .intro\n")
    total, br, _, unreached = measure_sources(tmp_path, ["P"])
    assert set(br) == {"P.lean", "P/A.lean"}
    assert total == br["P.lean"] + br["P/A.lean"]
    assert unreached == {
        "P/Dead.lean": count_file_tokens("theorem big : True := .intro\n")}


def test_flower_name_import_is_same_module(tmp_path):
    # «Impl» ≡ Impl (the guillemets are a syntax escape): missing it would be a free token channel
    (tmp_path / "P.lean").write_text("import «P».A\n")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text("import P.«B»\ndef a := 1\n")
    (tmp_path / "P" / "B.lean").write_text("def b := 2\n")
    counted, dead = partition_source_files(tmp_path, ["P"])
    assert [str(p.relative_to(tmp_path)) for p in counted] == \
        ["P.lean", "P/A.lean", "P/B.lean"]
    assert dead == []


def test_flower_name_with_dot_is_single_component(tmp_path):
    # «X.Y» is a single-component name (file name literally "X.Y.lean"): both readings enter the candidates
    (tmp_path / "P.lean").write_text("import «X.Y»\nimport P.A\n")
    (tmp_path / "P").mkdir()
    (tmp_path / "P" / "A.lean").write_text("def a := 1\n")
    (tmp_path / "X.Y.lean").write_text("def xy := 1\n")
    counted, _ = partition_source_files(tmp_path, ["P"])
    assert "X.Y.lean" in [str(p.relative_to(tmp_path)) for p in counted]
