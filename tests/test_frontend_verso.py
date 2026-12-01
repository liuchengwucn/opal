from pathlib import Path

from opal.frontend.verso import VersoBlueprintFrontend, extract_verso

FIX = Path(__file__).parent / "fixtures" / "verso_blueprint"


def test_anchors_include_comma_split():
    data = extract_verso(FIX)
    assert "Nat" in data.anchors
    assert "Nat.add" in data.anchors and "Nat.succ" in data.anchors  # comma-separated
    assert "FermatLastTheoremFor.mono" in data.anchors               # lemma_ with underscore


def test_proof_directive_not_anchor():
    data = extract_verso(FIX)
    assert "should_not_be_anchor" not in data.anchors   # :::proof is not a statement node


def test_unlinked_statement_is_uncovered():
    data = extract_verso(FIX)
    assert "unlinked_thm" in data.uncovered
    assert "natural_numbers" not in data.uncovered      # has a lean link


def test_node_count():
    data = extract_verso(FIX)
    # 4 statement nodes (2 definition + 1 lemma_ + 1 theorem); :::proof is not counted
    assert data.node_count == 4


def test_locate_and_extract_via_provider(tmp_path):
    (tmp_path / "pkg").mkdir()
    (tmp_path / "pkg" / "A.lean").write_text(
        ':::definition "d" (lean := "X")\n', encoding="utf-8")
    fe = VersoBlueprintFrontend()
    src = fe.locate(tmp_path)
    assert src == tmp_path / "pkg"
    assert "X" in fe.extract(tmp_path, src).anchors
