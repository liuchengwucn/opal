"""elab_heartbeats: dispatch the single-module heavy elaboration script per module in parallel and aggregate.

The module list comes from the build set (localModules of envdata, the same
source as census/import_closure) rather than scanning the source tree. This
deliberately differs from the code_tokens coverage set: dead files outside the
import tree count for tokens but not for heartbeats. Dead code is repository
debt and should count for tokens, but it has no olean and no elaboration to
measure (observed: 4 dead files under ToMathlib/Unused/ no longer compile
against the current mathlib). Coverage note: the case of "kicking a module out
of the import tree" is covered by the verification side's build coverage check
plus the census undeclared_deletions, and does not rely on this component
guarding itself.
Parallelism defaults to min(cpu, 12): each subprocess imports its own
dependency closure and a deep module peaks at several GB (about 5GB measured
for the verification side's whole-repo import script), so we do not fill all
cores. Budget 12 x worst case ~5GB ~ 60GB: ample on a large server and an
upper-bound protection on small-memory machines; a conservative initial value
to be revised after real measurements.
A single-module failure = loud StepError: source that compiles under lake build
but cannot be elaborated by this script can only be a script bug or an
environment mismatch, and silent degradation would pollute R.
"""
import functools
import hashlib
import json
import os
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from opal._paths import lean_script
from opal.metrics.config import MetricsConfig
from opal.metrics.leanopts import lakefile_lean_options
from opal.metrics.runner import StepError, _run

HEARTBEATS_SCRIPT = lean_script("opal_heartbeats.lean")


@functools.lru_cache(maxsize=1)
def heartbeats_script_hash() -> str:
    # Same basis as runner.script_hash: the script is immutable within the process, read it once.
    try:
        return hashlib.sha256(HEARTBEATS_SCRIPT.read_bytes()).hexdigest()[:16]
    except FileNotFoundError as e:
        raise StepError(
            f"heartbeats script not found: {HEARTBEATS_SCRIPT} (must run from a "
            "repo checkout installed in editable mode)") from e


def module_source(checkout: Path, mod: str) -> Path:
    """Build-set module name -> source path (root module "M" -> M.lean works as well)."""
    return checkout / (mod.replace(".", "/") + ".lean")


def _resolve_jobs(cfg: MetricsConfig) -> int:
    # OPAL_ELAB_JOBS (set by the gate from the profile's [verify] elab_jobs) overrides
    # the project's [metrics] elab_jobs: fewer parallel modules = lower peak memory.
    env = os.environ.get("OPAL_ELAB_JOBS", "").strip()
    if env.isdigit() and int(env) >= 1:
        return int(env)
    if cfg.elab_jobs is not None:
        return max(1, cfg.elab_jobs)
    return min(os.cpu_count() or 1, 12)


def _measure_one(checkout: Path, mod: str, src: Path, out_json: Path,
                 cfg: MetricsConfig, opts_json: str) -> dict:
    # Subprocess cwd=checkout: pass src/out as absolute paths, relative paths would be misplaced
    # (same handling as runner.run_metrics_script).
    # opts_json = JSON object of the lakefile [leanOptions] (may be "{}").
    # `lake env` does not apply leanOptions, so they must be passed to the script explicitly
    # and set via setOptions before elaboration, otherwise heavy elaboration would behave
    # differently from lake build (leanopts.py).
    src = Path(src).resolve()
    out_json = Path(out_json).resolve()
    r = _run(["lake", "env", "lean", "--run", str(HEARTBEATS_SCRIPT),
              mod, str(src), str(out_json), opts_json],
             checkout, cfg.elab_timeout_sec)
    if not r.ok:
        raise StepError(f"heartbeats script failed (module {mod}):\n{r.output[-3000:]}")
    try:
        return json.loads(out_json.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        raise StepError(f"heartbeats output not parseable (module {mod}): {e}") from e


def measure_heartbeats(checkout: Path, cfg: MetricsConfig,
                       work_dir: Path, modules: list[str]) -> dict:
    """Return the breakdown shape: {total, modules, decls, misc}.

    modules = list of build-set module names (localModules of envdata)."""
    mods = sorted(modules)
    if not mods:
        raise StepError(
            f"build-set module list is empty (envdata localModules): no in-repo "
            f"modules resolved under {checkout} (wrong checkout layout/config?)")
    # Validate the whole mapping before dispatching: the in-repo module sources of the build set
    # must exist, and a missing one means a misaligned basis; not worth burning minutes of elaboration before surfacing
    srcs: dict[str, Path] = {}
    for mod in mods:
        src = module_source(checkout, mod)
        if not src.is_file():
            raise StepError(
                f"source file for build-set module {mod} does not exist: {src} "
                "(build set misaligned with the source tree?)")
        srcs[mod] = src
    hb_dir = (work_dir / "heartbeats").resolve()
    hb_dir.mkdir(parents=True, exist_ok=True)
    # All modules share one set of lakefile options (package-level leanOptions), so parse once;
    # sort_keys keeps argv deterministic (logs stay comparable).
    opts_json = json.dumps(lakefile_lean_options(checkout), sort_keys=True)

    def task(mod: str) -> dict:
        out = hb_dir / (mod + ".json")
        return _measure_one(checkout, mod, srcs[mod], out, cfg, opts_json)

    with ThreadPoolExecutor(max_workers=_resolve_jobs(cfg)) as pool:
        try:
            results = list(pool.map(task, mods))   # any StepError bubbling up fails the whole run
        except BaseException:
            # Without this, the shutdown(wait=True) on leaving the with block would let queued
            # modules run to the end; on a large checkout an early failure would take tens of minutes to surface.
            pool.shutdown(cancel_futures=True)   # running ones finish, queued ones are cancelled
            raise
    modules: dict[str, int] = {}
    decls: dict[str, int] = {}
    misc: dict[str, int] = {}
    for r in results:
        modules[r["module"]] = int(r["total"])
        misc[r["module"]] = int(r["misc"])
        for n, h in r["decls"].items():
            # Sum same-named declarations across modules (no raise): the legitimate source of
            # duplicate names is lazily generated auxiliary lemmas of imported constants
            # (eq_N/match_N) being regenerated in each module's heavy elaboration
            # (e.g. TangentSpace.eq_1 appeared in two modules, 0 hb each). Per module
            # decls+misc=module total, so after summing Σdecls+Σmisc=Σmodules=total
            # holds strictly; semantics = the total elaboration work this declaration consumed repo-wide.
            decls[n] = decls.get(n, 0) + int(h)
    return {"total": sum(modules.values()), "modules": modules,
            "decls": decls, "misc": misc}


def cached_heartbeats_path(cache_dir: Path, project: str, rev: str,
                           root_modules: list[str]) -> Path:
    """Same key structure as runner.cached_envdata_path (including the rev hash suffix against collisions),
    using the hash of opal_heartbeats.lean itself, with a -hb filename suffix to tell them apart. The rev
    convention is the same as for envdata: only a clean base checkout passes rev, the patch side does not
    (it neither reads nor writes the cache)."""
    rev_tag = (re.sub(r"[^0-9a-zA-Z._-]", "_", rev)
               + "." + hashlib.sha256(rev.encode()).hexdigest()[:8])
    roots = hashlib.sha256("\n".join(root_modules).encode()).hexdigest()[:8]
    return (cache_dir /
            f"{project}-{rev_tag}-{roots}-{heartbeats_script_hash()}-hb.json")
