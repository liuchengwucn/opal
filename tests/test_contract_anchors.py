import json

from opal.contract.anchors import extract_anchor_names, write_anchors_json


def _mk_blueprint(tmp_path, content: str):
    d = tmp_path / "blueprint" / "src"
    d.mkdir(parents=True)
    (d / "content.tex").write_text(content, encoding="utf-8")
    return d


def test_extract_basic_and_multi(tmp_path):
    d = _mk_blueprint(
        tmp_path,
        r"""
\begin{theorem}\label{thm:a}\lean{Foo.bar}\leanok text \end{theorem}
\begin{definition}\lean{Foo.baz, Foo.qux}\end{definition}
\begin{lemma}\lean{Foo.bar}\end{lemma}
""",
    )
    anchors = extract_anchor_names(d)
    assert set(anchors) == {"Foo.bar", "Foo.baz", "Foo.qux"}
    assert anchors["Foo.bar"] == ["content.tex", "content.tex"]  # repeated occurrences keep their provenance


def test_empty_and_whitespace_names_skipped(tmp_path):
    d = _mk_blueprint(tmp_path, r"\lean{} \lean{ , A }")
    assert set(extract_anchor_names(d)) == {"A"}


def test_spaced_lean_macro_extracted(tmp_path):
    # TeX skips whitespace after a control word: \lean {X} and \lean{X} render the same, a rigid regex would miss it
    d = _mk_blueprint(tmp_path, "\\lean {Foo.a}\n\\lean\n{Foo.b}")
    assert set(extract_anchor_names(d)) == {"Foo.a", "Foo.b"}


def test_percent_line_continuation(tmp_path):
    d = _mk_blueprint(
        tmp_path,
        "\\lean{StepLandscape.improveStep_rel_t_eq_0, StepLandscape.improveStep_rel_C,%\n"
        "StepLandscape.improveStep_rel_compl_K₁, StepLandscape.improveStep_part_hol}",
    )
    assert set(extract_anchor_names(d)) == {
        "StepLandscape.improveStep_rel_t_eq_0",
        "StepLandscape.improveStep_rel_C",
        "StepLandscape.improveStep_rel_compl_K₁",
        "StepLandscape.improveStep_part_hol",
    }


def test_commented_out_macro_ignored(tmp_path):
    d = _mk_blueprint(tmp_path, "% \\lean{OldName}\n\\lean{NewName}")
    assert set(extract_anchor_names(d)) == {"NewName"}


def test_write_anchors_json(tmp_path):
    d = _mk_blueprint(tmp_path, r"\lean{B} \lean{A}")
    out = tmp_path / "out" / "anchors.json"
    write_anchors_json(extract_anchor_names(d), out)
    assert json.loads(out.read_text()) == ["A", "B"]
