"""External command orchestration: lake build / cache / leanchecker / fingerprint script; caching and timeouts.

This module runs on the host side and calls lake directly through subprocess.
StepError = infrastructure failure (verdict=error); business failures of a
command (build does not compile, leanchecker non-zero) are passed to the
verdict layer as return values and judged as fail.
"""
import hashlib
import json
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path

from opal._paths import lean_script
from opal.contract.config import ProjectConfig

FINGERPRINT_SCRIPT = lean_script("opal_fingerprint.lean")


class StepError(Exception):
    """Checker infrastructure problem (timeout, cache fetch failure, script elaboration failure, etc.)."""


@dataclass
class CmdResult:
    ok: bool
    output: str
    returncode: int = 0


def _run(cmd: list[str], cwd: Path, timeout: int,
         env: dict[str, str] | None = None) -> CmdResult:
    # Validate cwd first: subprocess raises the same FileNotFoundError for a missing cwd,
    # and without distinguishing them a mistyped checkout path would be misdiagnosed as
    # "lake is not installed"
    if not Path(cwd).is_dir():
        raise StepError(f"working directory does not exist: {cwd} (wrong checkout path?)")
    try:
        proc = subprocess.run(
            cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout,
            env=env)
    except subprocess.TimeoutExpired as e:
        raise StepError(f"timeout ({timeout}s): {' '.join(cmd)}") from e
    except FileNotFoundError as e:
        raise StepError(f"command not found: {cmd[0]} (must run on the host side)") from e
    return CmdResult(proc.returncode == 0,
                     (proc.stdout or "") + (proc.stderr or ""),
                     proc.returncode)


def _raise_if_killed(r: CmdResult, what: str) -> None:
    """Being killed by a signal (cgroup OOM/SIGKILL/SIGTERM) is an infrastructure
    resource problem, not a business failure of the patch under check; letting it
    through to the verdict layer would record an OOM as a rule 7/8 violation (a false
    fail with an empty leanchecker log under a tight memory cap). Return-code
    convention: a Python subprocess killed directly yields a negative value; when
    relayed through lake/shell wrappers it is 128+signal (137=KILL, 143=TERM)."""
    if not r.ok and (r.returncode < 0 or r.returncode in (137, 143)):
        raise StepError(
            f"{what} was killed by a signal (rc={r.returncode}, usually a container memory "
            f"limit OOM; a resource infrastructure problem: raise the memory limit or "
            f"re-verify serially; not judged as a violation):\n"
            f"{r.output[-500:]}")


def toolchain_version(checkout: Path) -> tuple[int, int]:
    """Parse lean-toolchain, e.g. leanprover/lean4:v4.32.0-rc1 -> (4, 32)."""
    text = (checkout / "lean-toolchain").read_text().strip()
    m = re.search(r"v(\d+)\.(\d+)", text)
    if not m:
        raise StepError(f"cannot parse toolchain: {text!r}")
    return int(m.group(1)), int(m.group(2))


def lake_build(checkout: Path, cfg: ProjectConfig, *,
               blueprint_facet: bool = False) -> CmdResult:
    """A build failure returns ok=False (a rule 8 fail) and does not raise StepError.

    blueprint_facet=True: after the main build succeeds, also run `lake build :blueprint`,
    a package facet registered by LeanArchitect that generates the anchor TeX in reverse.
    A bare `lake build` does not trigger it. A facet build failure is an infrastructure
    problem (not a build failure of the patch under check) and fails loudly as StepError."""
    if cfg.mathlib_cache:
        cache = _run(["lake", "exe", "cache", "get"], checkout, 1800)
        if not cache.ok:
            raise StepError(f"mathlib cache fetch failed:\n{cache.output[-2000:]}")
    r = _run(["lake", "build"], checkout, cfg.build_timeout_sec)
    _raise_if_killed(r, "lake build")
    if r.ok and blueprint_facet:
        fr = _run(["lake", "build", ":blueprint"], checkout, cfg.build_timeout_sec)
        if not fr.ok:
            raise StepError(
                f"blueprint facet build failed (lake build :blueprint):\n"
                f"{fr.output[-3000:]}")
    return r


# leanchecker honors LEAN_NUM_THREADS. By default it uses all cores and each worker
# holds its own copy of the large environment, which inflates peak memory by an order
# of magnitude on big repositories; on a many-core machine this shows up as spurious
# out-of-memory failures that are purely a fan-out symptom. Capping at 16 threads
# brings peak memory down to a manageable level with identical results. The value is
# fixed at 16 rather than scaled with the core count: the peak is predictable and
# budgetable, and the time cost is negligible (total kernel-replay CPU time is only
# minutes). On a low-memory machine the cap can be lowered with the env variable
# OPAL_LEANCHECKER_THREADS (set by the gate from the profile's [verify]
# leanchecker_threads): lower peak memory, longer replay, same verdict.
LEANCHECKER_NUM_THREADS = "16"


def leanchecker_threads() -> str:
    v = os.environ.get("OPAL_LEANCHECKER_THREADS", "").strip()
    return v if v.isdigit() and int(v) >= 1 else LEANCHECKER_NUM_THREADS


def leanchecker(checkout: Path, cfg: ProjectConfig) -> CmdResult:
    """Kernel replay (rule 7). Toolchains <4.28 have no built-in leanchecker:
    the MVP deliberately does not fall back to lean4checker for old versions
    and reports error directly."""
    if toolchain_version(checkout) < (4, 28):
        raise StepError("toolchain <4.28 has no built-in leanchecker (an old-version fallback is a documented follow-up)")
    r = _run(["lake", "env", "leanchecker"] + cfg.root_modules,
             checkout, cfg.build_timeout_sec,
             env=os.environ | {"LEAN_NUM_THREADS": leanchecker_threads()})
    _raise_if_killed(r, "leanchecker")
    return r


def fingerprint(checkout: Path, anchors_json: Path, out_json: Path,
                 cfg: ProjectConfig) -> dict:
    """Run the fingerprint script; a failure of the script itself (non-zero exit code) is an infrastructure problem -> StepError."""
    anchors_json = Path(anchors_json).resolve()   # the subprocess cwd is checkout, so a relative path would be misplaced
    out_json = Path(out_json).resolve()
    r = _run(["lake", "env", "lean", "--run", str(FINGERPRINT_SCRIPT),
              str(anchors_json), str(out_json)] + cfg.root_modules,
             checkout, cfg.fingerprint_timeout_sec)
    if not r.ok:
        raise StepError(f"fingerprint script failed:\n{r.output[-3000:]}")
    return json.loads(out_json.read_text(encoding="utf-8"))


def build_module_set(checkout: Path) -> set[str]:
    """Infer the set of modules covered by the build from the .olean artifacts under .lake/build/lib (rule 6)."""
    mods = set()
    lib = checkout / ".lake" / "build" / "lib"
    if not lib.is_dir():
        raise StepError(f"build artifact directory does not exist: {lib} (run lake build first)")
    for olean in lib.rglob("*.olean"):
        rel = olean.relative_to(lib)
        parts = rel.with_suffix("").parts
        if parts and parts[0] == "lean":   # newer lake has an extra lib/lean/ level
            parts = parts[1:]
        if parts:
            mods.add(".".join(parts))
    return mods


def script_hash() -> str:
    return hashlib.sha256(FINGERPRINT_SCRIPT.read_bytes()).hexdigest()[:16]


def cached_fingerprint_path(out_dir: Path, project: str, rev: str,
                            root_modules: list[str]) -> Path:
    """The fingerprint cache is anchored under <out_dir>/cache: the same out_dir shares
    the cache across runs, different out_dirs do not interfere, and nothing is ever
    written outside out_dir.
    The key must include root_modules, since both the fingerprint output and the build
    module set vary with it.
    The rev part = a sanitized readable prefix (a branch name containing / would create
    nested directories) + an 8-character hash of the original rev: sanitizing alone would
    let feat/x and feat_x collide into the same cache and silently hit the wrong
    fingerprint."""
    rev_tag = (re.sub(r"[^0-9a-zA-Z._-]", "_", rev)
               + "." + hashlib.sha256(rev.encode()).hexdigest()[:8])
    roots = hashlib.sha256("\n".join(root_modules).encode()).hexdigest()[:8]
    return out_dir / "cache" / f"{project}-{rev_tag}-{roots}-{script_hash()}.json"
