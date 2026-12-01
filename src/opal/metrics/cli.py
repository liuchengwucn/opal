"""Metrics measurement CLI:
  measure --config configs/<p>.toml --checkout DIR --tier fast|env --out metrics.json
          [--rev REV] [--cache-dir data/metrics/cache] [--no-build]

exit code: 0 = success; 2 = infrastructure error. There is no fail concept: the pass/fail decision belongs to the verification layer (implemented separately).
"""
import argparse
import json
import sys
import traceback
from pathlib import Path

from opal.metrics.diff import R_KEYS, compute_diff

#: v3: the perf-leaning component of R was replaced from perf_instructions by
#: elab_heartbeats (total per-decl heavy-elaboration heartbeats, env tier);
#: perf_instructions moved to the full-tier breakdown["perf_instructions_ref"] reference basis.
#: v4: the code_tokens scoring basis shrank to the textual import closure of
#: root_modules (closing the dead-file scoring loophole);
#: added the breakdown["unreached_files"] observation field (not in R, not in total).
METRIC_SCHEMA_VERSION = 4


def _read_cache(path: Path | None, label: str):
    """Read a cache; corrupted files self-heal: a parse failure is treated as a miss (unlink + stderr
    warning containing the path), never a bare traceback: a corrupted file that is not deleted would
    persist and be hit on every run."""
    if not (path and path.exists()):
        return None
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, OSError) as e:
        print(f"warn: {label} cache corrupted, deleted and re-measuring as a miss: {path} ({e})",
              file=sys.stderr)
        path.unlink(missing_ok=True)
        return None
    print(f"{label}: cache hit {path}")
    return data


def _write_cache(path: Path, data) -> None:
    """Atomic write via tmp+rename: Ctrl-C in the middle of a long measurement leaves no half-written cache file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def _measure(args) -> int:
    from opal.contract import anchors
    from opal.frontend.leanarchitect import LEANARCHITECT_TEX_SUBDIR
    from opal.frontend.registry import resolve_frontend
    from opal.metrics import elabside, envside, runner, textual
    from opal.metrics.config import load_metrics_config

    out_path = Path(args.out).resolve()
    out_path.parent.mkdir(parents=True, exist_ok=True)
    # Remove stale artifacts from the previous round (before config loading): when exiting midway
    # on an error path, a stale metrics.json must never be left behind to mislead downstream
    # (*.anchors.json is rewritten on a cache miss in the env tier, so it need not be removed)
    out_path.unlink(missing_ok=True)
    (out_path.parent / f"{out_path.stem}.envdata.json").unlink(missing_ok=True)
    cfg = load_metrics_config(args.config)
    checkout = Path(args.checkout).resolve()
    if not checkout.is_dir():
        raise runner.StepError(f"checkout directory does not exist: {checkout}")
    bp_src = (checkout / cfg.project.blueprint_src
              if cfg.project.blueprint_src else None)
    provider = resolve_frontend(cfg.project.frontend)
    arch_dir = checkout / LEANARCHITECT_TEX_SUBDIR
    # leanblueprint/verso require the blueprint source directory to exist (configuration
    # correctness, loud-fail); leanarchitect's blueprint comes from build artifacts with no
    # source pre-build, so skip this check
    if (cfg.project.frontend != "leanarchitect"
            and not cfg.project.suppress_blueprint
            and (bp_src is None or not bp_src.is_dir())):
        raise runner.StepError(f"blueprint source does not exist: {bp_src}")

    def _blueprint_extract():
        if cfg.project.suppress_blueprint:
            return None
        # blueprint_stmt_envs (custom statement environments via \newtheorem) is accepted only by
        # the extract of leanblueprint and leanarchitect (which delegates to leanblueprint to
        # parse the reverse-generated TeX, with the same TeX statement-environment basis); verso
        # nodes are document directives (:::definition etc.), not TeX \begin{...} environments,
        # so this configuration does not apply
        if cfg.project.frontend in ("leanblueprint", "leanarchitect"):
            return provider.extract(checkout, bp_src, build_dir=arch_dir,
                                    stmt_envs=cfg.blueprint_stmt_envs)
        return provider.extract(checkout, bp_src, build_dir=arch_dir)

    # The cache defaults to the directory next to out: this shrinks the blast radius of a wrong
    # cache to a single experiment directory (same as the contract layer's <out_dir>/cache
    # convention); an explicit --cache-dir uses the explicit value
    cache_dir = (Path(args.cache_dir) if args.cache_dir
                 else out_path.parent / "cache")
    R: dict = {k: None for k in R_KEYS}
    breakdown: dict = {}
    census: dict = {}

    # fast tier (plain text; token counts and interpolation-suspect signals are produced in one pass;
    # scoring set = textual import closure of root_modules, dead files outside the closure go to
    # the unreached_files observation)
    R["code_tokens"], breakdown["code_tokens"], suspects, unreached = \
        textual.measure_sources(checkout, cfg.project.root_modules)
    if not breakdown["code_tokens"]:
        # A "successful" empty closure would become a huge bogus negative delta on the diff side, so fail loudly
        raise runner.StepError(
            f"root_modules {cfg.project.root_modules} resolved to no .lean source "
            f"files under {checkout} (wrong checkout layout/config?)")
    breakdown["code_tokens_suspects"] = suspects
    breakdown["unreached_files"] = unreached
    # blueprint census: leanblueprint/verso are plain text and available on the fast side;
    # leanarchitect has no artifacts pre-build -> None, re-extracted on the env side after the build (see below).
    bp_data = _blueprint_extract()

    def _bp_breakdown(d):
        return (None if d is None else
                {"uncovered_nodes": d.uncovered, "node_count": d.node_count,
                 "nodes": d.nodes,
                 "anchor_node_counts": d.anchor_node_counts})

    def _bp_census(d):
        return (None if d is None else
                {"uncovered": d.uncovered, "nodes": d.nodes,
                 "anchor_node_counts": d.anchor_node_counts})
    breakdown["blueprint_deviation"] = _bp_breakdown(bp_data)

    # env tier (environment script; the R scalar of blueprint_deviation is completed here, since the drift sub-term needs the attribution table)
    if args.tier in ("env", "full"):
        cache_path = (runner.cached_envdata_path(
                          cache_dir, cfg.project.name,
                          args.rev, cfg.project.root_modules)
                      if args.rev else None)
        envdata = _read_cache(cache_path, "envdata")
        built = False
        if envdata is None:
            if not args.no_build:
                runner.lake_build(checkout, cfg, blueprint_facet=(
                    cfg.project.frontend == "leanarchitect"
                    and not cfg.project.suppress_blueprint))
                built = True
            # leanarchitect's reverse-generated TeX exists only after a build (including the
            # :blueprint facet), so extract again; the breakdown overwrite is left to the
            # assembly section below (assigning it here would be a dead assignment, the
            # assembly section always overwrites it)
            if bp_data is None and not cfg.project.suppress_blueprint:
                bp_data = _blueprint_extract()
            # If leanarchitect still cannot get the reverse-generated TeX on re-extraction
            # (not built / --no-build but upstream never ran the `lake build :blueprint`
            # facet), it must never silently degrade to None and be written into the cache:
            # that would poison the envdata cache with a "not built" wrong result, and later
            # cache hits would keep restoring a wrong None census. Fail loudly.
            if (bp_data is None and cfg.project.frontend == "leanarchitect"
                    and not cfg.project.suppress_blueprint):
                raise runner.StepError(
                    "leanarchitect reverse-generated TeX missing (no artifacts under "
                    ".lake/build/blueprint/module) — the env tier needs a built "
                    "checkout; with --no-build, make sure upstream has already run "
                    "the `lake build :blueprint` facet")
            anchor_names = bp_data.anchors if bp_data else {}
            # The intermediate file name must be bound to the out name: when several projects
            # run measure concurrently sharing one out directory (a batch head-metrics flow), a
            # fixed name would be overwritten by parallel repos, and `lake env lean` elaborates
            # the environment for tens of minutes before reading the anchor file, so the race
            # window is huge (a batch once got another repo's anchors this way, and
            # missing_anchors crossed repos for the whole batch)
            anchors_json = out_path.parent / f"{out_path.stem}.anchors.json"
            anchors.write_anchors_json(anchor_names, anchors_json)
            envdata = runner.run_metrics_script(
                checkout, anchors_json,
                out_path.parent / f"{out_path.stem}.envdata.json", cfg)
            # The blueprint census is cached together with envdata: on a cache-hit resume,
            # leanarchitect can restore uncovered/nodes without rebuilding
            # (additive key; an old cache lacking it = None)
            envdata["_blueprint_census"] = _bp_census(bp_data)
            if cache_path:
                _write_cache(cache_path, envdata)

        R["import_closure"], breakdown["import_closure"] = envside.import_closure(envdata)
        R["mathlib_dup"], breakdown["mathlib_dup"] = envside.mathlib_dup(envdata)
        R["deprecated_refs"], breakdown["deprecated_refs"] = envside.deprecated_refs(envdata)
        # census: leanblueprint/verso come from bp_data; when leanarchitect resumes on a cache
        # hit it is restored from envdata, but under suppress it must stay None and must never
        # be revived by the cache (the cache key does not include the suppress bit, so a
        # non-suppressed run followed by a suppressed run at the same rev hits the same envdata;
        # the suppress semantics must be enforced once more at the R assembly layer, not only by short-circuiting)
        bp_census = _bp_census(bp_data)
        if bp_census is None and not cfg.project.suppress_blueprint:
            bp_census = envdata.get("_blueprint_census")
        if bp_census is None:
            breakdown["blueprint_deviation"] = None
            R["blueprint_deviation"] = None
        else:
            missing = envside.missing_anchors(envdata)
            breakdown["blueprint_deviation"] = {
                "uncovered_nodes": bp_census["uncovered"],
                "node_count": len(bp_census["nodes"]),
                "nodes": bp_census["nodes"],
                "missing_anchors": missing,
                # Additive key: a census restored from an old envdata cache lacks it -> None,
                # and the diff side degrades as "no data" without false alarms
                "anchor_node_counts": bp_census.get("anchor_node_counts"),
            }
            R["blueprint_deviation"] = len(bp_census["uncovered"]) + len(missing)
        census = envdata["census"]

        hb_cache = (elabside.cached_heartbeats_path(
                        cache_dir, cfg.project.name,
                        args.rev, cfg.project.root_modules)
                    if args.rev else None)
        hb = _read_cache(hb_cache, "heartbeats")
        if hb is None:
            # Cache asymmetry trap: an envdata hit skips lake_build, but the heartbeats
            # key contains the script hash and can miss independently; then the checkout
            # (a temporary worktree) was never built, and `lake env` would materialize the
            # dependencies separately inside each concurrent worker of measure_heartbeats,
            # racing on concurrent clones (e.g. "checkdecls already exists" / "mathlib
            # packfile size changed"). The checkout must be built before heartbeats.
            if not built and not args.no_build:
                runner.lake_build(checkout, cfg)
            # Enumeration source = build set (envdata localModules, also carried on the cache-hit path);
            # dead files count for code_tokens but not for heartbeats (see the elabside docstring)
            hb = elabside.measure_heartbeats(
                checkout, cfg, out_path.parent, envdata["localModules"])
            if hb_cache:
                _write_cache(hb_cache, hb)
        # Aggregate check: a systematic misalignment between the accountable declarations and
        # the census = drift of the module enumeration basis, so fail loudly (a small
        # difference set is allowed: lazy equation lemmas, etc.).
        # With an empty census the guardrail is not armed (degenerate project, does not occur in practice).
        stray = set(hb["decls"]) - set(census)
        if census and len(stray) > max(10, len(census) // 10):
            raise runner.StepError(
                f"heartbeats declaration set systematically misaligned with census "
                f"({len(stray)} out-of-bounds declarations, census {len(census)}) — "
                f"module enumeration drift? examples: {sorted(stray)[:5]}")
        R["elab_heartbeats"] = hb["total"]
        breakdown["elab_heartbeats"] = hb

    # full tier (perf reference basis, Linux + CAP_PERFMON; not part of R: R always has
    # six keys, diff/policy only consume R, so the reference basis is invisible to the decision chain)
    if args.tier == "full":
        from opal.metrics import buildside
        breakdown["perf_instructions_ref"] = buildside.measure_instructions(checkout, cfg)

    # script_hash identifies the source of env-tier data; the fast tier does not consume the Lean
    # scripts, so we do not impose a "script file must exist" dependency on it
    # (non-editable installs do not ship lean/)
    meta = {"schema_version": METRIC_SCHEMA_VERSION, "project": cfg.project.name,
            "rev": args.rev, "mathlib_rev": runner.mathlib_rev(checkout),
            "tier": args.tier,
            "script_hash": (runner.script_hash()
                            if args.tier in ("env", "full") else None),
            "heartbeats_script_hash": (elabside.heartbeats_script_hash()
                                       if args.tier in ("env", "full")
                                       else None)}
    out_path.write_text(json.dumps(
        {"meta": meta, "R": R, "breakdown": breakdown, "census": census},
        ensure_ascii=False, indent=1), encoding="utf-8")
    print("R:", json.dumps(R, ensure_ascii=False))
    return 0


def _diff(args) -> int:
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    # Same stale-artifact convention as measure: an error path must not leave the previous round's delta.json
    out.unlink(missing_ok=True)
    declared = set()
    if args.declared_deletions:
        declared = {ln.strip()
                    for ln in Path(args.declared_deletions).read_text(
                        encoding="utf-8-sig").splitlines() if ln.strip()}
    base = json.loads(Path(args.base).read_text(encoding="utf-8"))
    patch = json.loads(Path(args.patch).read_text(encoding="utf-8"))
    d = compute_diff(base, patch, declared)
    out.write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    print("ΔR:", json.dumps(d["delta_R"], ensure_ascii=False))
    warns = []
    for k, v in d["meta"].items():
        if v:
            warns.append(f"the two measurements are not comparable: {k}")
    if d["undeclared_deletions"]:
        warns.append(f"{len(d['undeclared_deletions'])} undeclared deletions")
    if d["blueprint_node_removed"]:
        warns.append(f"{len(d['blueprint_node_removed'])} blueprint statement nodes disappeared")
    if d["blueprint_node_decrease"]:
        warns.append("blueprint statement node count decreased")
    if d["new_interpolation_suspects"]["adjacency_files"] or \
            d["new_interpolation_suspects"]["interpolated_str_defs"]:
        warns.append("new interpolation-suspect signals")
    for w in warns:
        print(f"warn: {w}", file=sys.stderr)
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(prog="opal-metrics")
    sub = parser.add_subparsers(dest="command", required=True)

    m = sub.add_parser("measure", help="measure the R vector of a checkout")
    m.add_argument("--config", required=True)
    m.add_argument("--checkout", required=True)
    m.add_argument("--tier", choices=["fast", "env", "full"], default="env")
    m.add_argument("--out", required=True, help="metrics.json output path")
    m.add_argument("--rev", default=None,
                   help="git rev of the checkout (for the env cache and meta). "
                        "Convention: use only when declaring the true rev of a clean "
                        "git checkout (no uncommitted changes); do not pass for "
                        "patch/dirty directories (same as the contract convention of "
                        "caching only the base)")
    m.add_argument("--cache-dir", default=None,
                   help="env tier cache directory (default: <out directory>/cache)")
    m.add_argument("--no-build", action="store_true",
                   help="skip lake build (checkout is known to be built, e.g. already "
                        "built in an upstream validation stage)")

    d = sub.add_parser("diff", help="two metrics.json files -> ΔR + census diff + guardrail flags")
    d.add_argument("base")
    d.add_argument("patch")
    d.add_argument("--out", required=True, help="delta.json output path")
    d.add_argument("--declared-deletions", default=None,
                   help="deletion list declared by the proposal (one declaration name per line)")
    args = parser.parse_args(argv)

    from opal.metrics.runner import StepError
    try:
        if args.command == "measure":
            return _measure(args)
        if args.command == "diff":
            return _diff(args)
    except StepError as e:
        print(f"error: {e}", file=sys.stderr)
        return 2
    except Exception:
        print(traceback.format_exc(), file=sys.stderr)
        return 2


if __name__ == "__main__":
    sys.exit(main())
