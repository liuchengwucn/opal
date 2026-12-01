"""envside pure functions: toy graph and fixed JSON."""
from opal.metrics.envside import (deprecated_refs, import_closure,
                                  mathlib_dup, missing_anchors)

ENVDATA = {
    "importGraph": {"P": ["P.A", "P.B"], "P.A": ["Init"],
                    "P.B": ["P.A"], "Init": []},
    "localModules": ["P", "P.A", "P.B"],
    "dupMatches": {"P.thm1": ["Mathlib.Foo.bar"]},
    "deprecatedRefs": [["P.f", "Old.g"]],
    "anchorStatus": {"a": "local", "b": "missing", "c": "external"},
}


def test_import_closure():
    total, br = import_closure(ENVDATA)
    assert br == {"P": 3, "P.A": 1, "P.B": 2}
    assert total == 6


def test_closure_handles_cycles():
    data = dict(ENVDATA, importGraph={"A": ["B"], "B": ["A"]}, localModules=["A"])
    total, br = import_closure(data)
    assert br["A"] == 2      # {B, A}, a cycle does not loop forever


def test_dup_and_deprecated_and_missing():
    assert mathlib_dup(ENVDATA) == (1, {"P.thm1": ["Mathlib.Foo.bar"]})
    assert deprecated_refs(ENVDATA) == (1, [["P.f", "Old.g"]])
    assert missing_anchors(ENVDATA) == ["b"]
