"""Shared harness test stubs (used by test_harness_cli / test_harness_run_instance)."""
import textwrap

# Stub driver: delete one line of work/A.lean (4 fewer tokens), write driver_result.json
STUB_DRIVER = textwrap.dedent("""\
    import argparse, json, pathlib, sys
    p = argparse.ArgumentParser()
    for a in ("--prompt", "--work", "--out", "--model"):
        p.add_argument(a, default="")
    p.add_argument("--max-cost-usd", type=float)
    p.add_argument("--max-turns", type=int, default=150)
    p.add_argument("--rates", default="")
    args = p.parse_args()
    work = pathlib.Path(args.work)
    a = work / "A.lean"
    a.write_text(a.read_text().splitlines(keepends=True)[0])
    out = pathlib.Path(args.out); out.mkdir(parents=True, exist_ok=True)
    assert pathlib.Path(args.prompt).read_text()   # prompt was rendered
    (out / "driver_result.json").write_text(json.dumps(
        {"stop_reason": "completed", "total_cost_usd": 0.1, "est_cost_usd": 0.1,
         "num_turns": 3, "usage_visible": True, "sdk_version": "stub"}))
""")

# Idle stub: leaves work/ untouched, to check the no_gain verdict (the line has no
# indentation after dedent)
IDLE_DRIVER = STUB_DRIVER.replace(
    "a.write_text(a.read_text().splitlines(keepends=True)[0])\n", "")
assert IDLE_DRIVER != STUB_DRIVER

FAKE_CONTRACT = textwrap.dedent("""\
    import argparse, json, pathlib, sys
    p = argparse.ArgumentParser()
    p.add_argument("check")
    for a in ("--config", "--base", "--patch", "--out-dir", "--base-rev"):
        p.add_argument(a, default=None)
    p.add_argument("--fp-base-only", action="store_true")
    args = p.parse_args()
    out = pathlib.Path(args.out_dir); out.mkdir(parents=True, exist_ok=True)
    if args.fp_base_only:                 # gate warm-up call: the real CLI writes no verdict
        sys.exit(0)
    (out / "verdict.json").write_text(json.dumps(
        {"status": "pass", "violations": [], "drifted_anchors": []}))
    sys.exit(0)
""")

# Fake metrics: measure counts *.lean tokens split on whitespace, and writes the
# cache/rev/no-build arguments to <out>.args for tests to inspect. diff emits the
# full key set of a real delta.json.
FAKE_METRICS = textwrap.dedent("""\
    import argparse, json, pathlib
    from opal.metrics.diff import R_KEYS       # single source of truth ({python} = venv, importable)
    p = argparse.ArgumentParser()
    sub = p.add_subparsers(dest="cmd")
    m = sub.add_parser("measure")
    for a in ("--config", "--checkout", "--tier", "--out", "--cache-dir", "--rev"):
        m.add_argument(a, default=None)
    m.add_argument("--no-build", action="store_true")
    d = sub.add_parser("diff")
    d.add_argument("base"); d.add_argument("patch")
    d.add_argument("--out"); d.add_argument("--declared-deletions", default=None)
    a = p.parse_args()
    if a.cmd == "measure":
        if a.tier == "env" and pathlib.Path(__file__).with_name("fail_env").exists():
            raise SystemExit(1)                      # test switch: env-tier measurement fails
        n = sum(len(f.read_text().split())
                for f in pathlib.Path(a.checkout).rglob("*.lean"))
        R = {k: None for k in R_KEYS}
        R["code_tokens"] = n
        breakdown = {}
        if a.tier == "env":                      # env tier fills in the env-only components
            R["elab_heartbeats"] = 1000
            R["mathlib_dup"] = 2
            breakdown["mathlib_dup"] = {"Mini.dupA": ["Mathlib.a"],
                                        "Mini.dupB": ["Mathlib.b"]}
        pathlib.Path(a.out).write_text(json.dumps(
            {"meta": {"tier": a.tier}, "R": R, "breakdown": breakdown,
             "census": {}}))
        pathlib.Path(a.out + ".args").write_text(json.dumps(
            {"cache": a.cache_dir, "rev": a.rev, "no_build": a.no_build,
             "config": a.config}))
    else:
        if pathlib.Path(__file__).with_name("fail_diff").exists():
            raise SystemExit(1)                          # test switch: diff stage fails
        b = json.loads(pathlib.Path(a.base).read_text())
        q = json.loads(pathlib.Path(a.patch).read_text())
        delta = {k: (None if b["R"][k] is None or q["R"][k] is None
                     else q["R"][k] - b["R"][k]) for k in R_KEYS}
        pathlib.Path(a.out).write_text(json.dumps(
            {"delta_R": delta,
             "census_diff": {"added": [], "removed": [], "type_changed": []},
             "undeclared_deletions": [], "blueprint_node_removed": [],
             "blueprint_node_decrease": False,
             "new_interpolation_suspects": {"adjacency_files": [],
                                            "interpolated_str_defs": []},
             "meta": {},
             "declared_file": a.declared_deletions or ""}))
""")
