"""lakefile.toml [leanOptions] parsing: the source of options injected into single-module heavy elaboration.

Defect background: `lake env` only injects environment variables such as
LEAN_PATH and does not apply the lakefile's [leanOptions], so the heartbeats
script's heavy elaboration behaved differently from `lake build` (e.g. a
project setting maxSynthPendingDepth=3 made rcases/simp inside the script fail
unconditionally; another setting backward.isDefEq.respectTransparency=false
produced unsolved goals).

Injection channel: this module parses the scalar options, the JSON object is
passed to opal_heartbeats.lean via argv, and the script writes it into Options
(KVMap) before processHeader / Command.mkState. Not via `lean -D`: in `--run`
mode -D only affects the script's own elaboration and never reaches the module
under test; also, writing the KVMap directly silently ignores unknown options,
which naturally covers the `weak.` prefix semantics and avoids the validation
failure -D raises for unknown non-weak options (the checkout already passed
lake build, so the options are necessarily valid for this toolchain and
skipping a second validation is safe).

Coverage boundary (MVP, deliberate): only package-level [leanOptions];
lean_lib-level leanOptions and moreLeanArgs are not parsed (the benchmark
projects do not use them). Projects using lakefile.lean (the Lean DSL) get an
empty table, keeping the status quo; the DSL is not parsed.
"""
import sys
import tomllib
from pathlib import Path

from opal.metrics.runner import StepError

Scalar = bool | int | str


def lakefile_lean_options(checkout: Path) -> dict[str, Scalar]:
    """Scalar table of [leanOptions] in the lakefile.toml at the checkout root; empty if there is no toml.

    The `weak.` prefix is stripped: when lake turns it into -D, the prefix is only a
    "silently ignore if the option is not registered" marker and the real option name
    does not contain it; writing the KVMap directly already ignores unknown options,
    so stripping the prefix is semantically equivalent.
    Non-scalar values (arrays/inline tables/floats, etc.) are skipped with a warning:
    lake's leanOptions only accept scalars, so a non-scalar is most likely lakefile
    dialect drift and not worth a hard failure.
    """
    path = Path(checkout) / "lakefile.toml"
    if not path.is_file():
        return {}   # lakefile.lean project: no option injection (status quo fallback)
    try:
        raw = tomllib.loads(path.read_text(encoding="utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as e:
        # The checkout already passed lake build (the toml is necessarily valid), so a parse failure
        # = tomllib/lake disagreement or a corrupted file; silently dropping options would quietly
        # reproduce the original defect, so fail loudly.
        raise StepError(f"lakefile.toml parse failed: {path}: {e}") from e
    table = raw.get("leanOptions", {})
    if not isinstance(table, dict):
        raise StepError(
            f"leanOptions in lakefile.toml is not a table ({type(table).__name__}): {path}")
    opts: dict[str, Scalar] = {}

    def walk(prefix: str, node: dict) -> None:
        for k, v in node.items():
            key = f"{prefix}.{k}" if prefix else k
            if isinstance(v, dict):
                # TOML semantics: an unquoted dotted key (pp.unicode.fun = true) parses as
                # a nested table; join it back into the dotted option name (same as the quoted form "pp.unicode.fun")
                walk(key, v)
            elif isinstance(v, (bool, int, str)):   # bool is a subclass of int, so it is covered too
                opts[key.removeprefix("weak.")] = v
            else:
                print(f"warn: leanOptions {key} is non-scalar ({type(v).__name__}), "
                      "skipping injection", file=sys.stderr)

    walk("", table)
    return opts
