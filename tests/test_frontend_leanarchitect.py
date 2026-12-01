from pathlib import Path

from opal.frontend.leanarchitect import LEANARCHITECT_TEX_SUBDIR, LeanArchitectFrontend

FIX = Path(__file__).parent / "fixtures" / "leanarchitect_gen"


def test_locate_finds_module_content_root():
    fe = LeanArchitectFrontend()
    assert fe.locate(FIX) == FIX / LEANARCHITECT_TEX_SUBDIR


def test_delegates_to_leanblueprint_on_build_tex():
    fe = LeanArchitectFrontend()
    data = fe.extract(FIX, None)
    assert data is not None
    assert "Proj.first_fourier" in data.anchors
    assert "Proj.myDef" in data.anchors
    # 2 artifact nodes + 1 aggregate docstring node without a link; the library index contributes nothing
    assert data.node_count == 3
    assert data.uncovered == ["def:informal"]


def test_none_without_build_artifacts(tmp_path):
    fe = LeanArchitectFrontend()
    assert fe.extract(tmp_path, None) is None
    assert fe.locate(tmp_path) is None


def test_build_dir_override_used_when_repo_has_no_artifacts(tmp_path):
    # The repo is an empty tmp_path (no .lake), so only an explicitly passed
    # build_dir can hit; this pins the branch in extract() where build_dir
    # overrides the default conventional path.
    fe = LeanArchitectFrontend()
    assert fe.extract(tmp_path, None,
                       build_dir=FIX / LEANARCHITECT_TEX_SUBDIR) is not None


def test_stmt_envs_forwarded_to_delegate():
    # The fixture has 3 nodes: first_fourier.tex is a lemma, myDef.tex is a
    # definition, and def:informal in the aggregate Proj.tex is also a
    # definition. Passing only ("definition",) should drop the lemma node from
    # the census, leaving 2 definitions. Anchor extraction (the \lean{} macro
    # scan) is independent of stmt_envs, so first_fourier stays in anchors.
    fe = LeanArchitectFrontend()
    data = fe.extract(FIX, None, stmt_envs=("definition",))
    assert data is not None
    assert data.node_count == 2
    assert "def:informal" in data.nodes
    assert "def:b" in data.nodes
    assert "lem:a" not in data.nodes
    assert "Proj.first_fourier" in data.anchors
