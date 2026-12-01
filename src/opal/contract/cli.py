"""Contract check CLI: uv run python -m opal.contract.cli check ...

Three verdict values: pass / fail / error (error = StepError, an infrastructure
problem, not attributed to the patch; exit code: pass=0, fail=1, error=2).
"""
import argparse
import json
import sys
import traceback
from pathlib import Path


def _write_error(out_dir: Path, reason: str) -> None:
    """Single place that persists every error termination path, so the exit code and the artifacts never disagree."""
    (out_dir / "verdict.json").write_text(
        json.dumps({"status": "error", "reason": reason}, ensure_ascii=False, indent=1))
    (out_dir / "report.md").write_text(
        f"# OPAL Contract Check Report\n\n**Verdict: ERROR**\n\n```\n{reason}\n```\n")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="opal-contract")
    sub = parser.add_subparsers(dest="command", required=True)

    p = sub.add_parser("check", help="run the contract check on a base/patch pair of checkouts")
    p.add_argument("--config", required=True, help="configs/<project>.toml")
    p.add_argument("--base", required=True, help="base checkout directory")
    p.add_argument("--patch", required=True, help="patch checkout directory")
    p.add_argument("--base-rev", default=None,
                   help="git rev of base (fingerprint cache key; no caching if omitted)")
    p.add_argument("--fp-base-only", action="store_true",
                   help="only prepare the base-side fingerprint (build + fingerprint + "
                        "module set, cached to disk) and exit without touching the "
                        "patch. Lets a gate pre-warm a cache shared across episodes: "
                        "this mode executes no patch-side code, so the artifacts are "
                        "trustworthy and reusable")
    p.add_argument("--scope-mode", default="off",
                   choices=["off", "proof-body-only"],
                   help="theorem-level baseline: freeze the declaration set and all "
                        "statement fingerprints (rule 9)")
    p.add_argument("--out-dir", default="data/contract", help="artifact directory")
    args = parser.parse_args(argv)

    from opal.contract import anchors, guards, runner
    from opal.contract import verdict as verdict_mod
    from opal.contract.config import load_config
    from opal.frontend.leanarchitect import LEANARCHITECT_TEX_SUBDIR
    from opal.frontend.registry import resolve_frontend

    out_dir = Path(args.out_dir)

    try:
        # 0. Config/path handling is also inside the try: a bad --config etc. is an infrastructure problem (error), not a patch violation (fail)
        out_dir.mkdir(parents=True, exist_ok=True)
        # Clear stale artifacts from the previous run: an error path that exits midway must never leave an old verdict behind
        for stale in ("verdict.json", "report.md"):
            (out_dir / stale).unlink(missing_ok=True)
        cfg = load_config(args.config)
        base, patch = Path(args.base).resolve(), Path(args.patch).resolve()
        # Only warn about this repo's own build artifacts (.lake/build): stale oleans
        # can mask the module-set shrinkage of rule 6. .lake/packages (dependency
        # artifacts) is not part of the module-set enumeration and the harness
        # pre-populates it deliberately so the patch side does not rebuild mathlib,
        # so it must not warn
        if (patch / ".lake" / "build").exists():
            print("warn: patch checkout carries .lake/build; if it is stale output left "
                  "over from base, oleans may mask the module-set shrinkage of rule 6; "
                  "a fresh checkout is recommended",
                  file=sys.stderr)

        # 1. Guard pre-check (seconds; no short-circuit: report all violations at once for a better agent debugging experience.
        # The fp-base-only warm-up mode does not touch the patch, so it is skipped)
        guard_violations = ([] if args.fp_base_only
                            else guards.run_guards(base, patch, scope_mode=args.scope_mode))

        # 2-5. Base side (cacheable; fingerprint and module set are cached together, so a fresh
        # checkout that hits the cache no longer needs .lake artifacts, and a stale .lake cannot
        # clash with the cached fingerprint and produce a wrong rule 6 verdict)
        base_fp = base_modules = None
        cache_path = (runner.cached_fingerprint_path(
                          out_dir, cfg.name, args.base_rev, cfg.root_modules)
                      if args.base_rev else None)
        anchors_json = out_dir / "anchors.json"
        if cache_path and cache_path.exists():
            cached = json.loads(cache_path.read_text())
            if "modules" in cached:   # old shape (bare fingerprint) lacks modules -> treat as a miss, rebuild and overwrite
                base_fp = cached["fingerprint"]
                base_modules = set(cached["modules"])
                print(f"base fingerprint: cache hit {cache_path}")
        if base_fp is None:
            b = runner.lake_build(base, cfg,
                                  blueprint_facet=(cfg.frontend == "leanarchitect"))
            if not b.ok:
                print("error: base itself fails to build; base must be in a clean, buildable state", file=sys.stderr)
                print(b.output[-3000:], file=sys.stderr)
                _write_error(out_dir, "base itself fails to build:\n" + b.output[-3000:])
                return 2

        # 2. Anchor set. On a cache hit the anchor names come straight from the cached
        # fingerprint (its anchors entries carry the name) instead of the frontend parser:
        # anchors and fingerprint share the same key and source (project, rev, roots,
        # script_hash) and were parsed by the very run that produced the fingerprint, so
        # reuse introduces no new trust assumption. This is required for leanarchitect:
        # its anchors come from TeX generated in reverse by `lake build :blueprint`, and
        # rebuilding that on a fresh checkout needs network access to fetch mathlib, which
        # is the main failure source of a re-gate. On a cache miss base has just been
        # built, so the TeX is ready.
        if base_fp is not None and isinstance(base_fp.get("anchors"), list):
            anchor_names = [a["name"] for a in base_fp["anchors"]
                            if isinstance(a, dict) and "name" in a]
        else:
            provider = resolve_frontend(cfg.frontend)
            bp_src = (base / cfg.blueprint_src) if cfg.blueprint_src else None
            data = provider.extract(base, bp_src,
                                    build_dir=base / LEANARCHITECT_TEX_SUBDIR)
            if data is None and cfg.frontend == "leanarchitect":
                raise runner.StepError(
                    "leanarchitect anchor extraction needs a built base (the TeX generated "
                    "in reverse from .lake is missing); do not pass --base-rev caching in a "
                    "smoke run, so that base is built on the spot")
            anchor_names = data.anchors if data else {}
        anchors.write_anchors_json(anchor_names, anchors_json)
        print(f"anchors: {len(anchor_names)} names -> {anchors_json}")

        if base_fp is None:
            base_fp = runner.fingerprint(base, anchors_json, out_dir / "fp_base.json", cfg)
            base_modules = runner.build_module_set(base)
            if cache_path:
                cache_path.parent.mkdir(parents=True, exist_ok=True)
                cache_path.write_text(json.dumps(
                    {"fingerprint": base_fp, "modules": sorted(base_modules)},
                    ensure_ascii=False))

        # The fp-base-only warm-up mode stops here: it neither builds the patch nor writes a
        # verdict (its only consumer is the gate's cache warm-up, which collects just the
        # new cache/ entries; the authoritative verdict comes from the full check that follows)
        if args.fp_base_only:
            print("fp-base-only: base fingerprint and module set are ready, skipping the patch side")
            return 0

        # 3-5. Patch side. For leanarchitect, run the :blueprint facet here just like on the
        # base side: the contract itself no longer needs it (anchors are restored from the
        # cache), but after a contract pass the gate calls the env-tier metrics with
        # --no-build, and the blueprint_deviation component reads the reverse-generated TeX
        # under `.lake/build/blueprint/module`; only if the patch side builds it here is there
        # something for downstream to read (the base-side counterpart is the lake_build call above).
        pb = runner.lake_build(patch, cfg,
                               blueprint_facet=(cfg.frontend == "leanarchitect"))
        checker = (runner.leanchecker(patch, cfg) if pb.ok
                   else runner.CmdResult(False, "skipped: build failed"))
        patch_fp = (runner.fingerprint(patch, anchors_json, out_dir / "fp_patch.json", cfg)
                    if pb.ok else {"anchors": [], "defHashes": {}, "declHashes": {},
                                   "localDeclCount": 0,
                                   "sorryDepCount": 0, "anchorStatus": {}})
        patch_modules = (runner.build_module_set(patch) if pb.ok else set())

        # 6. verdict
        v = verdict_mod.evaluate(
            cfg, base_fp, patch_fp, guard_violations,
            base_modules, patch_modules,
            pb.ok, pb.output, checker.ok, checker.output,
            scope_mode=args.scope_mode)
    except runner.StepError as e:
        _write_error(out_dir, str(e))
        print(f"verdict: ERROR — {e}", file=sys.stderr)
        return 2
    except Exception:
        tb = traceback.format_exc()
        print(tb, file=sys.stderr)
        try:
            _write_error(out_dir, tb)
        except OSError:   # out_dir itself is unusable (mkdir failed etc.): then there is no stale artifact either
            print("warn: out_dir is not writable, error verdict was not persisted", file=sys.stderr)
        return 2

    (out_dir / "verdict.json").write_text(json.dumps({
        "status": v.status,
        "violations": [{"rule": x.rule, "kind": x.kind, "detail": x.detail}
                       for x in v.violations],
        "drifted_anchors": v.drifted_anchors,
    }, ensure_ascii=False, indent=1))
    (out_dir / "report.md").write_text(verdict_mod.render_markdown(v, cfg.name))
    print(f"verdict: {v.status.upper()} ({len(v.violations)} violations) -> {out_dir}/report.md")
    return 0 if v.status == "pass" else 1


if __name__ == "__main__":
    sys.exit(main())
