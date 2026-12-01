"""gate: fake contract + fake metrics scripts; checks materialization, template
rendering, the two caches and the diff payload data flow."""
import json
import shutil
import textwrap
from pathlib import Path

from opal.harness.config import HarnessConfig
from opal.harness.gate import (materialize_patch, materialize_source,
                               run_gate, tree_rev)

FAKE_CONTRACT = textwrap.dedent("""\
    import argparse, json, pathlib, sys
    p = argparse.ArgumentParser()
    p.add_argument("check")
    for a in ("--config", "--base", "--patch", "--out-dir", "--base-rev",
              "--scope-mode"):
        p.add_argument(a, default=None)
    p.add_argument("--fp-base-only", action="store_true")
    args = p.parse_args()
    out = pathlib.Path(args.out_dir); out.mkdir(parents=True, exist_ok=True)
    # with edit_scope="theorem" the gate appends --scope-mode; record it so tests
    # can assert it was forwarded
    (out / "scope_mode.txt").write_text(args.scope_mode or "")
    # Mimic the real CLI's base fingerprint cache: a hit leaves a marker
    # (hit-fpbase/hit-check), a miss in warm-up mode writes a cache entry; the check
    # stage always drops a poison file into cache/ (simulating patch-side code
    # poisoning) to verify the gate only collects entries added by the warm-up
    if args.base_rev:
        cache = out / "cache"; cache.mkdir(exist_ok=True)
        cfile = cache / ("fp-" + args.base_rev + ".json")
        if cfile.exists():
            (out / ("hit-fpbase" if args.fp_base_only
                    else "hit-check")).write_text("1")
        elif args.fp_base_only:
            cfile.write_text(json.dumps({"fingerprint": {}, "modules": []}))
        if not args.fp_base_only:
            (cache / "poison.json").write_text("evil")
    if args.fp_base_only:                 # the real CLI writes no verdict in this mode
        sys.exit(0)
    status = pathlib.Path(args.config).read_text().strip()  # the test config file holds the expected status
    if status == "corrupt":                                  # corrupt: simulate broken JSON
        (out / "verdict.json").write_text("{not json")
    elif status != "missing":                                # missing: simulate no verdict
        (out / "verdict.json").write_text(json.dumps(
            {"status": None if status == "null" else status,
             "violations": [], "drifted_anchors": []}))
    sys.exit({"pass": 0, "fail": 1, "error": 2,
              "missing": 2, "null": 0, "corrupt": 0}[status])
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
        n = sum(len(f.read_text().split())
                for f in pathlib.Path(a.checkout).rglob("*.lean"))
        R = {k: None for k in R_KEYS}
        R["code_tokens"] = n
        pathlib.Path(a.out).write_text(json.dumps(
            {"meta": {"tier": a.tier}, "R": R,
             "breakdown": {"mathlib_dup": {"Mini.dupA": ["Mathlib.a"],
                                           "Mini.dupB": ["Mathlib.b"]}},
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


def _setup(tmp_path, verdict="pass", **cfg_over):
    src = tmp_path / "fixture"
    src.mkdir()
    (src / "A.lean").write_text("def a := 1\n")              # 4 tokens (whitespace split)
    (src / ".lake").mkdir()
    (src / ".lake" / "junk").write_text("x")
    (tmp_path / "fake_contract.py").write_text(FAKE_CONTRACT)
    (tmp_path / "fake_metrics.py").write_text(FAKE_METRICS)
    conf = tmp_path / "expected_status.txt"
    conf.write_text(verdict)
    kw = dict(
        name="t", source_kind="fixture", source_path="fixture",
        project_config=str(conf), objective="code_tokens",
        prompt_template="p", max_cost_usd=1.0, tier="fast",
        contract_cmd=(f"{{python}} {tmp_path}/fake_contract.py check "
                      "--config {project_config} "
                      "--base {base} --patch {patch} --out-dir {out}"),
        metrics_measure_cmd=(f"{{python}} {tmp_path}/fake_metrics.py measure "
                             "--config {project_config} --checkout {target} "
                             "--tier {tier} --out {out} --cache-dir {cache}"),
        metrics_diff_cmd=(f"{{python}} {tmp_path}/fake_metrics.py diff "
                          "{base} {patch} --out {out}"))
    kw.update(cfg_over)
    return HarnessConfig(**kw)


def _mkwork(tmp_path, text="def a := 1\ndef b := 2\n"):
    work = tmp_path / "work"
    work.mkdir()
    (work / "A.lean").write_text(text)
    return work


def test_materialize_excludes_lake(tmp_path):
    cfg = _setup(tmp_path)
    dest = tmp_path / "dest"
    materialize_source(cfg, tmp_path, dest)
    assert (dest / "A.lean").exists() and not (dest / ".lake").exists()


def test_tree_rev_deterministic_and_content_sensitive(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    (a / "x.lean").write_text("def a := 1\n")
    (b / "x.lean").write_text("def a := 1\n")
    assert tree_rev(a) == tree_rev(b)
    (b / "x.lean").write_text("def a := 2\n")
    assert tree_rev(a) != tree_rev(b)


def test_tree_rev_ignores_lake_and_git(tmp_path):
    """rev only reflects source: dir sources keep .lake when materialized, so the
    rev must be the same before and after a build."""
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir(); b.mkdir()
    (a / "x.lean").write_text("def a := 1\n")
    (b / "x.lean").write_text("def a := 1\n")
    (b / ".lake" / "build").mkdir(parents=True)
    (b / ".lake" / "build" / "x.olean").write_text("artifact")
    (b / ".git").mkdir()
    (b / ".git" / "HEAD").write_text("ref")
    assert tree_rev(a) == tree_rev(b)


def _dir_checkout(tmp_path):
    """Simulate an existing checkout of a real project: source + built .lake
    (project build artifacts + dependency packages) + .git at several levels."""
    src = tmp_path / "checkout"
    (src / ".lake" / "build" / "lib").mkdir(parents=True)
    (src / ".lake" / "build" / "lib" / "A.olean").write_text("built")
    (src / ".lake" / "packages" / "dep" / ".git").mkdir(parents=True)
    (src / ".lake" / "packages" / "dep" / "D.olean").write_text("dep built")
    (src / ".lake" / "packages" / "dep" / ".git" / "HEAD").write_text("ref")
    (src / ".git").mkdir()
    (src / ".git" / "HEAD").write_text("ref")
    (src / "A.lean").write_text("def a := 1\n")
    return src


def test_materialize_dir_keeps_lake_strips_root_git_only(tmp_path):
    """dir source: the project root .git is stripped, dependency .git kept. lake
    checks manifest revs through the package .git (especially packages with a null
    inputRev); without it lake deletes the package and re-clones, which hangs an
    offline sandbox."""
    src = _dir_checkout(tmp_path)
    cfg = _setup(tmp_path, source_kind="dir", source_path=str(src))
    dest = tmp_path / "dest"
    materialize_source(cfg, tmp_path, dest)
    assert (dest / "A.lean").exists()
    assert (dest / ".lake" / "build" / "lib" / "A.olean").exists()   # trusted side kept in full
    assert (dest / ".lake" / "packages" / "dep" / "D.olean").exists()
    assert not (dest / ".git").exists()
    assert (dest / ".lake" / "packages" / "dep" / ".git" / "HEAD").exists()


def test_root_only_git_ignore_callable(tmp_path):
    """Direct test of the ignore callable: only the source root's .git is ignored,
    nested .git directories are all kept."""
    from opal.harness.gate import _root_only_git_ignore
    src = tmp_path / "co"
    (src / ".git").mkdir(parents=True)
    (src / ".git" / "HEAD").write_text("ref")
    (src / ".lake" / "packages" / "mathlib" / ".git").mkdir(parents=True)
    (src / ".lake" / "packages" / "mathlib" / ".git" / "HEAD").write_text("ref")
    (src / "sub" / ".git").mkdir(parents=True)
    ig = _root_only_git_ignore(src)
    assert ig(str(src), [".git", "A.lean", ".lake"]) == {".git"}
    assert ig(str(src / ".lake" / "packages" / "mathlib"),
              [".git", "D.olean"]) == set()
    assert ig(str(src / "sub"), [".git"]) == set()
    dest = tmp_path / "dest"
    shutil.copytree(src, dest, symlinks=True, ignore=ig)
    assert not (dest / ".git").exists()
    assert (dest / ".lake" / "packages" / "mathlib" / ".git" / "HEAD").exists()
    assert (dest / "sub" / ".git").exists()


def test_materialize_patch_fixture_strips_lake(tmp_path):
    cfg = _setup(tmp_path)
    work = _mkwork(tmp_path)
    (work / ".lake").mkdir()
    (work / ".lake" / "evil").write_text("agent artifact")
    dest = tmp_path / "patch"
    materialize_patch(cfg, tmp_path, work, dest)
    assert (dest / "A.lean").exists() and not (dest / ".lake").exists()


def test_materialize_patch_dir_seeds_packages_only(tmp_path):
    """The patch side drops the agent's .lake (traces can be forged) and only
    reseeds the pristine dependency packages (with each package's .git, needed by
    lake to check manifest revs); never .lake/build, since preseeded project oleans
    would let rule 6 miss a shrunken module set. .git hidden in the agent's work is
    stripped."""
    src = _dir_checkout(tmp_path)
    cfg = _setup(tmp_path, source_kind="dir", source_path=str(src))
    work = _mkwork(tmp_path)
    (work / ".lake" / "build").mkdir(parents=True)
    (work / ".lake" / "evil").write_text("agent artifact")
    (work / "hidden" / ".git").mkdir(parents=True)        # .git hidden by the agent
    dest = tmp_path / "patch"
    materialize_patch(cfg, tmp_path, work, dest)
    assert (dest / ".lake" / "packages" / "dep" / "D.olean").exists()
    assert not (dest / ".lake" / "build").exists()
    assert not (dest / ".lake" / "evil").exists()
    assert not (dest / "hidden" / ".git").exists()
    assert (dest / ".lake" / "packages" / "dep" / ".git" / "HEAD").exists()


def _archive_checkout(tmp_path, name="archive_co"):
    """Simulate a run-instance checkout (snapshot/git archive): pure source, .lake
    never exists by construction. Same source content as _dir_checkout, hence the
    same tree_rev (.lake/.git are not hashed), so both kinds of checkout share one
    packages cache key."""
    src = tmp_path / name
    src.mkdir()
    (src / "A.lean").write_text("def a := 1\n")
    return src


def test_run_gate_harvests_then_seeds_packages_cache(tmp_path):
    """Packages cache end to end: episode 1 (source ships warm packages, a trusted
    tree) is harvested into the cache after the contract; episode 2 (archive-style
    checkout, no .lake) reseeds both base and patch from the cache via hard links,
    without needing the network."""
    import dataclasses

    from opal.harness.gate import packages_cache_dir
    src = _dir_checkout(tmp_path)
    cfg = _setup(tmp_path, source_kind="dir", source_path=str(src))
    g1 = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "v1")
    assert g1.contract_status == "pass"
    rev = tree_rev(tmp_path / "v1" / "base")
    payload = packages_cache_dir(cfg, tmp_path, rev)
    # key contains the project (config name stem) and rev; the payload holds the
    # dependency build artifacts and the package .git
    assert f"data/harness/pkgcache/expected_status/{rev}/packages" \
        in str(payload).replace("\\", "/")
    assert (payload / "dep" / "D.olean").is_file()
    assert (payload / "dep" / ".git" / "HEAD").is_file()
    # episode 2: same source content, no .lake -> same rev -> cache hit
    src2 = _archive_checkout(tmp_path)
    cfg2 = dataclasses.replace(cfg, source_path=str(src2))
    work2 = tmp_path / "work2"
    work2.mkdir()
    (work2 / "A.lean").write_text("def a := 1\ndef b := 2\n")
    g2 = run_gate(cfg2, tmp_path, work2, tmp_path / "v2")
    assert g2.contract_status == "pass"
    for side in ("base", "patch"):
        seeded = tmp_path / "v2" / side / ".lake" / "packages" / "dep"
        assert (seeded / "D.olean").is_file()
        assert (seeded / ".git" / "HEAD").is_file()   # needed by lake to check revs
        # reseeding uses hard links (copying a 5GB-scale tree per episode is unaffordable)
        assert (seeded / "D.olean").stat().st_ino == \
            (payload / "dep" / "D.olean").stat().st_ino


def test_run_gate_cold_pull_warns_and_never_harvests_agent_trees(tmp_path,
                                                                 capsys):
    """Cache miss and no packages in the source: both base and patch warn loudly (a
    silent skip hides the problem); packages the agent planted in work/ never enter
    the cache (trust rule: harvest only from the trusted base)."""
    from opal.harness.gate import packages_cache_dir
    src = _archive_checkout(tmp_path)
    cfg = _setup(tmp_path, source_kind="dir", source_path=str(src))
    work = _mkwork(tmp_path)
    evil = work / ".lake" / "packages" / "evil"
    evil.mkdir(parents=True)
    (evil / "E.olean").write_text("agent forged artifact")
    g = run_gate(cfg, tmp_path, work, tmp_path / "verify")
    assert g.contract_status == "pass"
    err = capsys.readouterr().err
    assert "gate base has no warm dependencies to reseed" in err
    assert "no warm dependencies to reseed on the patch side" in err
    assert "cold-pull all dependencies" in err
    # base never had packages (not built) and patch/work are untrusted -> cache
    # must stay empty
    rev = tree_rev(tmp_path / "verify" / "base")
    assert not packages_cache_dir(cfg, tmp_path, rev).exists()
    assert not (tmp_path / "data" / "harness" / "pkgcache").exists()


def test_materialize_patch_prefers_cache_over_source(tmp_path):
    """On a cache hit the cache wins (the source checkout's packages are only a
    fallback); the agent's .lake is still dropped entirely."""
    src = _dir_checkout(tmp_path)
    cfg = _setup(tmp_path, source_kind="dir", source_path=str(src))
    payload = tmp_path / "payload"
    (payload / "dep2").mkdir(parents=True)
    (payload / "dep2" / "X.olean").write_text("cached")
    work = _mkwork(tmp_path)
    (work / ".lake" / "evil").mkdir(parents=True)
    dest = tmp_path / "patch"
    materialize_patch(cfg, tmp_path, work, dest, pkg_cache=payload)
    assert (dest / ".lake" / "packages" / "dep2" / "X.olean").is_file()
    assert not (dest / ".lake" / "packages" / "dep").exists()   # source not mixed in
    assert not (dest / ".lake" / "evil").exists()


def test_seed_packages_skips_when_source_already_warm(tmp_path, capsys):
    """dest already has packages (existing machine checkout on the run path) ->
    no reseed and no warning."""
    from opal.harness.gate import seed_packages
    dest = tmp_path / "base"
    (dest / ".lake" / "packages" / "dep").mkdir(parents=True)
    assert seed_packages(dest, tmp_path / "nonexistent", "gate base") is False
    out = capsys.readouterr()
    assert out.err == ""


def test_copytree_link_falls_back_to_copy(tmp_path, monkeypatch, capsys):
    """os.link fails (cross-filesystem, etc.) -> loud fallback to a plain copy,
    content still complete."""
    import os

    from opal.harness.gate import _copytree_link
    src = tmp_path / "payload"
    (src / "dep").mkdir(parents=True)
    (src / "dep" / "D.olean").write_text("dep built")

    def boom(*a, **k):
        raise OSError(18, "Invalid cross-device link")

    monkeypatch.setattr(os, "link", boom)
    dest = tmp_path / "seeded"
    _copytree_link(src, dest)
    assert (dest / "dep" / "D.olean").read_text() == "dep built"
    assert "falling back to a plain copy" in capsys.readouterr().err


def test_publish_packages_cache_atomic_and_idempotent(tmp_path):
    """Harvest = atomic tmp+rename publish: an existing payload is neither
    overwritten nor an error; no tmp leftovers after publishing."""
    from opal.harness.gate import publish_packages_cache
    src = tmp_path / "base_pkgs"
    (src / "dep").mkdir(parents=True)
    (src / "dep" / "D.olean").write_text("v1")
    payload = tmp_path / "cache" / "rev1" / "packages"
    publish_packages_cache(src, payload)
    assert (payload / "dep" / "D.olean").read_text() == "v1"
    assert [p.name for p in payload.parent.iterdir()] == ["packages"]
    (src / "dep" / "D.olean").write_text("v2")          # already published -> not overwritten
    publish_packages_cache(src, payload)
    assert (payload / "dep" / "D.olean").read_text() == "v1"
    # harvesting always writes new inodes (no hard links shared with the trusted
    # tree, which may later become agent-writable)
    assert (payload / "dep" / "D.olean").stat().st_ino != \
        (src / "dep" / "D.olean").stat().st_ino


def test_run_gate_dir_source_end_to_end(tmp_path):
    """dir source end to end: base carries the full pristine .lake, patch only the
    dependency packages, and the delta is computed as usual."""
    src = _dir_checkout(tmp_path)
    cfg = _setup(tmp_path, source_kind="dir", source_path=str(src))
    work = _mkwork(tmp_path)
    (work / ".lake").mkdir()
    (work / ".lake" / "evil").write_text("agent artifact")
    g = run_gate(cfg, tmp_path, work, tmp_path / "verify")
    assert g.contract_status == "pass"
    assert g.delta_R["code_tokens"] == 4
    verify = tmp_path / "verify"
    assert (verify / "base" / ".lake" / "build" / "lib" / "A.olean").exists()
    assert (verify / "patch" / ".lake" / "packages" / "dep" / "D.olean").exists()
    assert not (verify / "patch" / ".lake" / "build").exists()
    assert not (verify / "patch" / ".lake" / "evil").exists()


def test_run_gate_pass_with_full_diff_payload(tmp_path):
    cfg = _setup(tmp_path)
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "pass"
    assert g.delta_R["code_tokens"] == 4                 # +"def b := 2"
    assert g.delta_R["elab_heartbeats"] is None
    assert g.diff["undeclared_deletions"] == []          # full payload passed through
    assert g.base_R["code_tokens"] == 4


def test_run_gate_cache_and_rev_split(tmp_path):
    cfg = _setup(tmp_path)
    run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    mdir = tmp_path / "verify" / "metrics"
    base_args = json.loads((mdir / "base" / "metrics.json.args").read_text())
    patch_args = json.loads((mdir / "patch" / "metrics.json.args").read_text())
    assert base_args["rev"] and base_args["rev"].startswith("tree-")
    assert patch_args["rev"] is None                     # patch never gets a rev
    # shared cache key = project config name + config content hash (shared across
    # instances, not keyed by instance name)
    from opal.harness.gate import shared_cache_dir
    assert base_args["cache"] == str(shared_cache_dir(cfg, tmp_path))
    assert "data/harness/cache/expected_status-" \
        in base_args["cache"].replace("\\", "/")
    assert "patch_cache" in patch_args["cache"]
    assert base_args["no_build"] and patch_args["no_build"]   # contract pass -> --no-build


def test_run_gate_short_circuit_identical_tree(tmp_path):
    """patch tree strictly identical to base -> contract and patch-side measurement
    skipped (the cheap path for empty patches from dead sessions); the gate writes
    the verdict, delta is all 0 -> judge no_gain."""
    cfg = _setup(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    (work / "A.lean").write_text("def a := 1\n")          # identical to base
    g = run_gate(cfg, tmp_path, work, tmp_path / "verify")
    assert g.contract_status == "pass"
    assert g.delta_R["code_tokens"] == 0
    assert "short circuit" in g.detail
    v = json.loads((tmp_path / "verify" / "contract" / "verdict.json")
                   .read_text(encoding="utf-8"))
    assert v["status"] == "pass" and "short circuit" in v["reason"]
    # neither the contract command nor patch-side measurement ran
    assert not (tmp_path / "verify" / "contract" / "hit-check").exists()
    assert not (tmp_path / "verify" / "metrics" / "patch").exists()
    from opal.harness import policy
    assert policy.judge(g.contract_status, g.diff, g.base_R,
                        cfg).status == "no_gain"


def test_run_gate_short_circuit_rejects_symlink_addition(tmp_path):
    """"Same content + one extra symlink" is not identical: the short-circuit
    criterion is strict, so the full gate runs."""
    cfg = _setup(tmp_path)
    work = tmp_path / "work"
    work.mkdir()
    (work / "A.lean").write_text("def a := 1\n")
    (work / "B.lean").symlink_to(work / "A.lean")
    g = run_gate(cfg, tmp_path, work, tmp_path / "verify")
    assert g.contract_status == "pass"                    # full pipeline
    assert (tmp_path / "verify" / "metrics" / "patch").exists()


def test_run_gate_contract_fp_cache_shared_across_episodes(tmp_path):
    """Base fingerprints are reused across episodes through the shared directory:
    warm-up output is collected, the second episode is injected and hits; files the
    check stage (which runs patch-side code) drops into cache/ are never collected."""
    cfg = _setup(tmp_path)
    run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "v1")
    from opal.harness.gate import shared_cache_dir
    shared = shared_cache_dir(cfg, tmp_path) / "contract"
    names = sorted(p.name for p in shared.glob("*.json"))
    assert len(names) == 1 and names[0].startswith("fp-tree-")
    assert "poison.json" not in names          # check-stage output not collected
    # second episode: same base -> injected, both warm-up and check hit the cache
    work2 = tmp_path / "work2"
    work2.mkdir()
    (work2 / "A.lean").write_text("def a := 1\ndef b := 2\n")
    g = run_gate(cfg, tmp_path, work2, tmp_path / "v2")
    assert g.contract_status == "pass"
    assert (tmp_path / "v2" / "contract" / "hit-fpbase").exists()
    assert (tmp_path / "v2" / "contract" / "hit-check").exists()
    assert sorted(p.name for p in shared.glob("*.json")) == names  # nothing new


def test_run_gate_fail_builds_metrics_itself(tmp_path):
    cfg = _setup(tmp_path, verdict="fail")
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "fail"
    assert g.delta_R["code_tokens"] == 4                 # ΔR still measured on contract fail
    args = json.loads((tmp_path / "verify" / "metrics" / "base" /
                       "metrics.json.args").read_text())
    assert not args["no_build"]                          # on fail, do not assume it was built


def test_run_gate_dedup_auto_exemption(tmp_path):
    """With objective=mathlib_dup the base-measured duplicate list joins the
    exemption set automatically, merged with explicit declared_deletions; other
    objectives get no exemption (see the next test)."""
    cfg = _setup(tmp_path, objective="mathlib_dup",
                 declared_deletions=["X.extra"])
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    dd = Path(g.diff["declared_file"]).read_text()
    assert {"Mini.dupA", "Mini.dupB", "X.extra"} <= set(dd.split())


def test_run_gate_declared_deletions_forwarded(tmp_path):
    cfg = _setup(tmp_path, declared_deletions=["Mini.foo", "Mini.bar"])
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    d = json.loads((tmp_path / "verify" / "metrics" / "delta.json").read_text())
    assert d["declared_file"].endswith("declared_deletions.txt")
    dd = Path(d["declared_file"]).read_text()
    assert "Mini.foo" in dd and "Mini.bar" in dd
    assert g.contract_status == "pass"


def test_run_gate_scope_mode_forwarded_for_theorem(tmp_path):
    cfg = _setup(tmp_path, edit_scope="theorem")
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    scope_mode = (tmp_path / "verify" / "contract" / "scope_mode.txt").read_text()
    assert scope_mode == "proof-body-only"
    assert g.contract_status == "pass"


def test_run_gate_scope_mode_absent_by_default(tmp_path):
    cfg = _setup(tmp_path)
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    scope_mode = (tmp_path / "verify" / "contract" / "scope_mode.txt").read_text()
    assert scope_mode == ""
    assert g.contract_status == "pass"


def test_run_gate_error_skips_metrics(tmp_path):
    # work must differ from base, otherwise the empty-patch short circuit is taken
    # and the contract error path is never reached
    cfg = _setup(tmp_path, verdict="error")
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "error"
    assert g.diff is None and g.delta_R == {}


def test_run_gate_missing_verdict_is_error(tmp_path):
    cfg = _setup(tmp_path, verdict="missing")
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "error"
    assert "exit=2" in g.detail


def test_run_gate_null_status_is_error(tmp_path):
    cfg = _setup(tmp_path, verdict="null")               # verdict.json: status=null
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "error"
    assert "invalid contract verdict status" in g.detail
    assert g.diff is None                                # metrics not run for nothing


def test_run_gate_corrupt_verdict_is_error(tmp_path):
    cfg = _setup(tmp_path, verdict="corrupt")
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "error"
    assert "verdict.json corrupt" in g.detail


def test_run_gate_metrics_failure_keeps_verdict(tmp_path):
    cfg = _setup(tmp_path)
    cfg.metrics_measure_cmd = "{python} /nonexistent_metrics_xyz.py {target} {tier} {out} {cache} {project_config}"
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "pass"                   # contract verdict kept
    assert g.diff is None and g.delta_R == {}            # policy turns this into error
    assert "metrics failed" in g.detail


def test_run_gate_diff_failure_keeps_verdict(tmp_path):
    cfg = _setup(tmp_path)
    (tmp_path / "fail_diff").touch()                     # sentinel: the diff subcommand exits 1
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "pass"                   # measure succeeds, diff fails
    assert g.diff is None and g.delta_R == {}
    assert "metrics failed" in g.detail


def test_run_gate_template_typo_keeps_verdict(tmp_path):
    cfg = _setup(tmp_path)
    cfg.metrics_measure_cmd = ("{python} fake_metrics.py measure "
                               "--checkout {targe} --out {out}")   # typo in placeholder
    g = run_gate(cfg, tmp_path, _mkwork(tmp_path), tmp_path / "verify")
    assert g.contract_status == "pass"                   # a rendering failure does not override the verdict
    assert g.diff is None and g.delta_R == {}
    assert "metrics failed" in g.detail


def test_run_gate_wipes_preplanted_verify(tmp_path):
    # episode_dir is mounted rw into the container, so the agent could pre-plant a
    # forged verdict in verify/; it must be wiped
    cfg = _setup(tmp_path)
    work = _mkwork(tmp_path)
    verify = tmp_path / "verify"
    (verify / "contract").mkdir(parents=True)
    (verify / "contract" / "verdict.json").write_text(
        json.dumps({"status": "pass", "violations": ["preplanted"]}))
    (verify / "marker.txt").write_text("preplanted")
    g = run_gate(cfg, tmp_path, work, verify)
    assert g.contract_status == "pass"
    assert not (verify / "marker.txt").exists()      # pre-planted content wiped
    assert g.delta_R["code_tokens"] == 4             # the full flow really ran


def test_run_gate_replaces_verify_symlink(tmp_path):
    cfg = _setup(tmp_path)
    work = _mkwork(tmp_path)
    target = tmp_path / "elsewhere"
    target.mkdir()
    verify = tmp_path / "verify"
    verify.symlink_to(target)
    g = run_gate(cfg, tmp_path, work, verify)
    assert g.contract_status == "pass"               # runs normally once the symlink is removed
    assert not verify.is_symlink() and verify.is_dir()
    assert not any(target.iterdir())                 # escape target not written


def test_docker_runner_cmd_shape(tmp_path):
    import os
    from opal.harness.gate import _DockerRunner
    r = _DockerRunner(tmp_path, tmp_path / "verify", tmp_path / "cache",
                      "img:tag", proxy="")
    cmd = r.docker_cmd(["python3", "-m", "x"], "gate-1", with_shared_cache=False)
    assert cmd[:3] == ["docker", "run", "--rm"]
    assert ["--user", f"{os.getuid()}:{os.getgid()}"] == \
        cmd[cmd.index("--user"):cmd.index("--user") + 2]
    assert "HOME=/verify/home" in cmd
    assert "PYTHONPATH=/opt/opal/src" in cmd
    assert cmd[-4:] == ["img:tag", "python3", "-m", "x"]
    assert "/shared_cache" not in " ".join(cmd)      # the patch side cannot see the shared cache
    with_cache = r.docker_cmd(["x"], "gate-2", with_shared_cache=True)
    assert f"{(tmp_path / 'cache').resolve()}:/shared_cache" in with_cache
    assert "ELAN_HOME=/elan" not in cmd              # no toolchain store mounted by default


def test_docker_runner_cmd_elan_root(tmp_path):
    from opal.harness.gate import _DockerRunner
    r = _DockerRunner(tmp_path, tmp_path / "verify", tmp_path / "cache",
                      "img:tag", proxy="", elan_root="/data/elan")
    cmd = r.docker_cmd(["x"], "gate-1", with_shared_cache=False)
    assert "/data/elan:/elan" in cmd
    assert "ELAN_HOME=/elan" in cmd
    assert "--memory" not in cmd              # unlimited by default


def test_docker_runner_cmd_memory_limit(tmp_path):
    from opal.harness.gate import _DockerRunner
    r = _DockerRunner(tmp_path, tmp_path / "verify", tmp_path / "cache",
                      "img:tag", proxy="", memory_limit="200g")
    cmd = r.docker_cmd(["x"], "gate-1", with_shared_cache=False)
    i = cmd.index("--memory")
    assert cmd[i:i + 4] == ["--memory", "200g", "--memory-swap", "200g"]


def test_docker_runner_cmd_gate_env_only_when_set(tmp_path):
    from types import SimpleNamespace
    from opal.harness.gate import _DockerRunner, gate_env
    unset = SimpleNamespace(verify_leanchecker_threads=None, verify_elab_jobs=None)
    assert gate_env(unset) == {}
    r = _DockerRunner(tmp_path, tmp_path / "verify", tmp_path / "cache",
                      "img:tag", proxy="", extra_env=gate_env(unset))
    cmd = r.docker_cmd(["x"], "gate-1", with_shared_cache=False)
    assert not any(a.startswith("OPAL_") for a in cmd)
    knobs = SimpleNamespace(verify_leanchecker_threads=1, verify_elab_jobs=4)
    r = _DockerRunner(tmp_path, tmp_path / "verify", tmp_path / "cache",
                      "img:tag", proxy="", extra_env=gate_env(knobs))
    cmd = r.docker_cmd(["x"], "gate-1", with_shared_cache=False)
    i = cmd.index("OPAL_LEANCHECKER_THREADS=1")
    assert cmd[i - 1] == "-e" and "OPAL_ELAB_JOBS=4" in cmd
    assert cmd[-2:] == ["img:tag", "x"]              # env flags precede the image
