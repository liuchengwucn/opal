"""External command orchestration (metrics side): lake build / metrics script / env cache / mathlib rev.

Deliberately duplicates the verification-side runner to a small degree: the
verification side has its own independent implementation, so it is not dragged
along when the metrics layer iterates.
Difference: metric measurement requires a compilable checkout, so a build
failure is a StepError (infrastructure error), not a fail (the pass/fail
decision belongs to the verification layer, implemented separately).
"""
import functools
import hashlib
import json
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from opal._paths import lean_script
from opal.metrics.config import MetricsConfig

METRICS_SCRIPT = lean_script("opal_metrics.lean")


class StepError(Exception):
    """Infrastructure failure (timeout, compile failure, script elaboration failure, etc.)."""


@dataclass
class CmdResult:
    ok: bool
    output: str


def _run(cmd: list[str], cwd: Path, timeout: int) -> CmdResult:
    # Check cwd first: subprocess raises the same FileNotFoundError for a missing cwd,
    # and without telling them apart a mistyped checkout path would be misdiagnosed as "lake is not installed"
    if not Path(cwd).is_dir():
        raise StepError(f"working directory does not exist: {cwd} (wrong --checkout path?)")
    try:
        proc = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired as e:
        raise StepError(f"timeout({timeout}s): {' '.join(cmd)}") from e
    except FileNotFoundError as e:
        raise StepError(f"command not found: {cmd[0]} (must run where the Lean toolchain is installed)") from e
    return CmdResult(proc.returncode == 0, (proc.stdout or "") + (proc.stderr or ""))


def lake_build(checkout: Path, cfg: MetricsConfig, *,
               blueprint_facet: bool = False) -> None:
    """Metric measurement requires a compilable checkout: build failure -> StepError.

    blueprint_facet=True: after the main build succeeds, also run `lake build :blueprint`,
    a package facet registered by LeanArchitect that reverse-generates the anchor TeX.
    A bare `lake build` does not trigger it. A facet build failure also fails loudly."""
    if cfg.project.mathlib_cache:
        cache = _run(["lake", "exe", "cache", "get"], checkout, 1800)
        if not cache.ok:
            raise StepError(f"mathlib cache fetch failed:\n{cache.output[-2000:]}")
    r = _run(["lake", "build"], checkout, cfg.project.build_timeout_sec)
    if not r.ok:
        raise StepError(
            f"lake build failed (metrics require a buildable checkout):\n{r.output[-3000:]}")
    if blueprint_facet:
        fr = _run(["lake", "build", ":blueprint"], checkout, cfg.project.build_timeout_sec)
        if not fr.ok:
            raise StepError(
                f"blueprint facet build failed (lake build :blueprint):\n"
                f"{fr.output[-3000:]}")


def run_metrics_script(checkout: Path, anchors_json: Path, out_json: Path,
                       cfg: MetricsConfig) -> dict:
    anchors_json = Path(anchors_json).resolve()   # subprocess cwd=checkout, relative paths would be misplaced
    out_json = Path(out_json).resolve()
    r = _run(["lake", "env", "lean", "--run", str(METRICS_SCRIPT),
              str(anchors_json), str(out_json)] + cfg.project.root_modules,
             checkout, cfg.project.fingerprint_timeout_sec)
    if not r.ok:
        raise StepError(f"metrics script failed:\n{r.output[-3000:]}")
    return json.loads(out_json.read_text(encoding="utf-8"))


@functools.lru_cache(maxsize=1)
def script_hash() -> str:
    """The script is immutable within the process; reading it once is enough."""
    try:
        return hashlib.sha256(METRICS_SCRIPT.read_bytes()).hexdigest()[:16]
    except FileNotFoundError as e:
        # The script may be absent from the install layout: give a clear diagnosis rather than a traceback
        raise StepError(
            f"metrics script not found: {METRICS_SCRIPT} (must run from a repo "
            "checkout installed in editable mode; the env/full tiers depend on "
            "lean/opal_metrics.lean)") from e


def cached_envdata_path(cache_dir: Path, project: str, rev: str,
                        root_modules: list[str]) -> Path:
    """env-tier cache key = (project, rev, roots, script hash), same convention as the contract layer.

    The rev part = sanitized readable prefix + 8-char hash of the original rev:
    sanitizing characters alone would let feat/x and feat_x collide into one
    cache file and silently hit wrong data; the hash suffix guarantees
    different revs get different keys (a one-time miss for existing caches,
    as with the precedent of adding root_modules to the key).
    Convention: rev is a caller assertion with no guard: declaring the same rev
    for different directory contents yields a wrong cache with no signal. Use
    it only for a clean git checkout (no uncommitted changes) with its real
    rev; do not pass rev for a patch/dirty directory (same as the contract
    layer, which only caches base)."""
    rev_tag = (re.sub(r"[^0-9a-zA-Z._-]", "_", rev)
               + "." + hashlib.sha256(rev.encode()).hexdigest()[:8])
    roots = hashlib.sha256("\n".join(root_modules).encode()).hexdigest()[:8]
    return cache_dir / f"{project}-{rev_tag}-{roots}-{script_hash()}.json"


def mathlib_rev(checkout: Path) -> str | None:
    mf = checkout / "lake-manifest.json"
    if not mf.exists():
        return None
    try:
        for pkg in json.loads(mf.read_text(encoding="utf-8")).get("packages", []):
            if pkg.get("name") == "mathlib":
                return pkg.get("rev")
    except (json.JSONDecodeError, AttributeError):
        return None
    return None
