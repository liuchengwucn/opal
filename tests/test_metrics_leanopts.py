"""leanopts unit tests: lakefile.toml [leanOptions] parsing."""
import pytest

from opal.metrics.leanopts import lakefile_lean_options
from opal.metrics.runner import StepError


def test_flt_style_options(tmp_path):
    # FLT-style lakefile.toml: mixed bool + nat, types must be preserved as is
    (tmp_path / "lakefile.toml").write_text(
        'name = "FLT"\n'
        "[leanOptions]\n"
        "autoImplicit = false\n"
        "relaxedAutoImplicit = false\n"
        "maxSynthPendingDepth = 3\n"
        'pp.unicode.fun = true\n')
    opts = lakefile_lean_options(tmp_path)
    assert opts == {"autoImplicit": False, "relaxedAutoImplicit": False,
                    "maxSynthPendingDepth": 3, "pp.unicode.fun": True}
    assert isinstance(opts["maxSynthPendingDepth"], int)
    assert isinstance(opts["autoImplicit"], bool)


def test_proetale_style_options(tmp_path):
    (tmp_path / "lakefile.toml").write_text(
        'name = "proetale"\n'
        "[leanOptions]\n"
        '"backward.isDefEq.respectTransparency" = false\n')
    assert lakefile_lean_options(tmp_path) == {
        "backward.isDefEq.respectTransparency": False}


def test_no_lakefile_toml_falls_back_empty(tmp_path):
    # lakefile.lean project: the Lean DSL is not parsed, empty table keeps the status quo
    (tmp_path / "lakefile.lean").write_text("import Lake\n")
    assert lakefile_lean_options(tmp_path) == {}


def test_no_lean_options_table(tmp_path):
    (tmp_path / "lakefile.toml").write_text('name = "p"\n')
    assert lakefile_lean_options(tmp_path) == {}


def test_weak_prefix_stripped(tmp_path):
    # lake's weak. is only an "ignore if unregistered" marker, the real option name has no prefix;
    # writing the KVMap directly already ignores unknown options, so stripping the prefix is semantically equivalent
    (tmp_path / "lakefile.toml").write_text(
        "[leanOptions]\n"
        '"weak.linter.style.longLine" = false\n'
        "weak.debug.someOpt = 2\n")   # the unquoted nested form is stripped of the prefix as well
    assert lakefile_lean_options(tmp_path) == {"linter.style.longLine": False,
                                               "debug.someOpt": 2}


def test_non_scalar_skipped_with_warning(tmp_path, capsys):
    (tmp_path / "lakefile.toml").write_text(
        "[leanOptions]\n"
        "good = true\n"
        "bad_list = [1, 2]\n"
        "bad_float = 1.5\n")
    assert lakefile_lean_options(tmp_path) == {"good": True}
    err = capsys.readouterr().err
    assert "bad_list" in err and "bad_float" in err and "skipping injection" in err


def test_string_value_passed_through(tmp_path):
    (tmp_path / "lakefile.toml").write_text(
        "[leanOptions]\n"
        'someStringOpt = "value"\n')
    assert lakefile_lean_options(tmp_path) == {"someStringOpt": "value"}


def test_broken_toml_is_loud(tmp_path):
    # The checkout already passed lake build, so a toml parse failure = disagreement/corruption; silently
    # dropping options would quietly reproduce the defect, so a StepError is required
    (tmp_path / "lakefile.toml").write_text("[leanOptions\nbroken")
    with pytest.raises(StepError, match="lakefile.toml parse failed"):
        lakefile_lean_options(tmp_path)


def test_lean_options_not_a_table_is_loud(tmp_path):
    (tmp_path / "lakefile.toml").write_text("leanOptions = 3\n")
    with pytest.raises(StepError, match="is not a table"):
        lakefile_lean_options(tmp_path)
