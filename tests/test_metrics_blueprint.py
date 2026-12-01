r"""Coverage gaps of blueprint statement environments."""
from pathlib import Path

from opal.metrics.blueprint import (
    scan_blueprint, statement_node_count, uncovered_nodes)


def test_uncovered_and_covered(tmp_path):
    (tmp_path / "a.tex").write_text(
        "\\begin{theorem}\\label{thm:a}\\lean{Foo.a}\\leanok ok\\end{theorem}\n"
        "\\begin{lemma}\\label{lem:b} no link \\end{lemma}\n"
        "\\begin{definition} nameless, no link \\end{definition}\n"
        "% \\begin{theorem}\\label{thm:c} commented out \\end{theorem}\n")
    assert uncovered_nodes(tmp_path) == ["lem:b", "a.tex#2"]


def test_non_statement_envs_ignored(tmp_path):
    (tmp_path / "b.tex").write_text(
        "\\begin{proof} no lean here, fine \\end{proof}\n"
        "\\begin{remark} also fine \\end{remark}\n")
    assert uncovered_nodes(tmp_path) == []


def test_fixture_fully_covered():
    fixture = Path("tests/fixtures/mini_blueprint/blueprint/src")
    assert uncovered_nodes(fixture) == []


def test_statement_node_count(tmp_path):
    (tmp_path / "a.tex").write_text(
        "\\begin{theorem}\\lean{X} t \\end{theorem}\n"
        "\\begin{lemma} l \\end{lemma}\n"
        "% \\begin{lemma} commented \\end{lemma}\n"
        "\\begin{proof} not a statement \\end{proof}\n")
    assert statement_node_count(tmp_path) == 2


def test_fixture_node_count():
    assert statement_node_count(
        Path("tests/fixtures/mini_blueprint/blueprint/src")) == 3


def test_malformed_lean_not_covered(tmp_path):
    # An unclosed \lean{ and an empty \lean{} both do not count as coverage (laundering-channel regression)
    (tmp_path / "a.tex").write_text(
        "\\begin{theorem}\\label{t1} x \\lean{ \\end{theorem}\n"
        "\\begin{lemma}\\label{l1} y \\lean{} \\end{lemma}\n"
        "\\begin{lemma}\\label{l2} z \\lean{ , } \\end{lemma}\n")
    assert uncovered_nodes(tmp_path) == ["t1", "l1", "l2"]
    assert statement_node_count(tmp_path) == 3


def test_nested_cross_type_envs_counted_separately(tmp_path):
    # lemma nested in a theorem: both nodes count in the census; the child's \lean does not cover the parent
    (tmp_path / "a.tex").write_text(
        "\\begin{theorem}\\label{parent} p "
        "\\begin{lemma}\\label{child}\\lean{Foo.c} c \\end{lemma} "
        "rest \\end{theorem}\n")
    assert statement_node_count(tmp_path) == 2
    assert uncovered_nodes(tmp_path) == ["parent"]


def test_spaced_macros_not_invisible(tmp_path):
    # \begin {theorem} / \lean {X} is valid TeX (whitespace is skipped after a control word), rendered the same
    # as the compact form; the spaced form once hid from both census and coverage (hidden-node-channel regression)
    (tmp_path / "a.tex").write_text(
        "\\begin {theorem}\\label{t1} no link \\end {theorem}\n"
        "\\begin{lemma}\\label{l1} \\lean {Foo.a} ok \\end{lemma}\n")
    assert statement_node_count(tmp_path) == 2
    assert uncovered_nodes(tmp_path) == ["t1"]


def test_custom_stmt_envs_configurable(tmp_path):
    # A custom \newtheorem environment must enter the census through config; being invisible outside
    # the default list is part of the basis (documented), and the node is visible once configured
    (tmp_path / "a.tex").write_text(
        "\\begin{claim}\\label{c1} no link \\end{claim}\n"
        "\\begin{theorem}\\label{t1}\\lean{Foo.a} ok \\end{theorem}\n")
    assert statement_node_count(tmp_path) == 1          # the default list cannot see claim
    envs = ("definition", "theorem", "lemma", "proposition", "corollary",
            "claim")
    assert statement_node_count(tmp_path, envs) == 2
    assert uncovered_nodes(tmp_path, envs) == ["c1"]


def test_scan_returns_node_identities(tmp_path):
    # Node identity table (label first) lets diff catch a count-neutral delete-old-add-new laundering
    (tmp_path / "a.tex").write_text(
        "\\begin{theorem}\\label{t1}\\lean{Foo.a} ok \\end{theorem}\n"
        "\\begin{lemma} unlabeled, no link \\end{lemma}\n")
    uncovered, nodes, counts = scan_blueprint(tmp_path)
    assert nodes == ["t1", "a.tex#1"]
    assert uncovered == ["a.tex#1"]
    assert counts == {"Foo.a": 1}


def test_anchor_node_counts_dedupe_per_node(tmp_path):
    # Covered node count is deduplicated per node: a repeated name within one node (including a repeated
    # comma list) counts once; one declaration anchoring two nodes counts 2: the basis of the
    # "killing two birds with one stone" structural signal (CFT-open regression)
    (tmp_path / "a.tex").write_text(
        "\\begin{theorem}\\label{t1}\\lean{Rep.norm_comm}"
        "\\lean{Rep.norm_comm, Rep.norm_comm} ok \\end{theorem}\n"
        "\\begin{lemma}\\label{l1}\\lean{Rep.norm_comm, Other.b} y \\end{lemma}\n")
    _, _, counts = scan_blueprint(tmp_path)
    assert counts == {"Rep.norm_comm": 2, "Other.b": 1}
