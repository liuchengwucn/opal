"""Episode review: write the patch's unified diff + a single-page HTML review report.

The diff is taken from the verify/base <-> verify/patch trees materialized by the
authoritative verification, so it shows exactly what the gate judged; computed in
pure Python without git (episode trees have no .git). Meant for reading: git-style
headers + standard hunks, but no index/mode lines, so `git apply` is not guaranteed.
The HTML is self-contained (inline CSS, no external resources), opens directly in a
browser, and adapts to light/dark themes.

Usage: python -m opal.harness.review <episode_dir> [--out report.html]
"""
import argparse
import difflib
import html
import json
import re
import sys
from pathlib import Path

_EXCLUDE = frozenset({".lake", ".git"})
_CTX_LINES = 3


# ---------- tree diff ----------

def _tree_files(root: Path) -> dict[str, Path]:
    """rel_posix -> absolute path. Skips excluded directories and every symlink (the
    agent-controlled patch tree may contain cyclic/outward links; never follow)."""
    out = {}
    stack = [root]
    while stack:
        d = stack.pop()
        for p in d.iterdir():
            if p.is_symlink():
                continue
            if p.is_dir():
                if p.name not in _EXCLUDE:
                    stack.append(p)
            elif p.is_file():
                out[p.relative_to(root).as_posix()] = p
    return out


def _is_binary(data: bytes) -> bool:
    return b"\0" in data[:8192]


def unified_diff_trees(base: Path, patch: Path) -> str:
    """Git-style unified diff of two trees (only files whose content differs)."""
    bf, pf = _tree_files(base), _tree_files(patch)
    chunks = []
    for rel in sorted(bf.keys() | pf.keys()):
        old = bf[rel].read_bytes() if rel in bf else b""
        new = pf[rel].read_bytes() if rel in pf else b""
        if old == new:
            continue
        head = [f"diff --git a/{rel} b/{rel}\n"]
        if _is_binary(old) or _is_binary(new):
            chunks.append("".join(
                head + [f"Binary files a/{rel} and b/{rel} differ\n"]))
            continue
        body = difflib.unified_diff(
            old.decode("utf-8", errors="replace").splitlines(keepends=True),
            new.decode("utf-8", errors="replace").splitlines(keepends=True),
            fromfile=f"a/{rel}" if rel in bf else "/dev/null",
            tofile=f"b/{rel}" if rel in pf else "/dev/null",
            n=_CTX_LINES)
        chunks.append("".join(
            head + [ln if ln.endswith("\n") else ln + "\n" for ln in body]))
    return "".join(chunks)


def write_patch_diff(episode_dir: Path) -> Path | None:
    """If both verify trees exist, write patch.diff and return its path; else None."""
    base = episode_dir / "verify" / "base"
    patch = episode_dir / "verify" / "patch"
    if not (base.is_dir() and patch.is_dir()):
        return None
    out = episode_dir / "patch.diff"
    out.write_text(unified_diff_trees(base, patch), encoding="utf-8")
    return out


# ---------- diff parsing (for rendering) ----------

def _parse_diff(text: str) -> list[dict]:
    files, cur, hunk = [], None, None
    old_no = new_no = 0
    for line in text.splitlines():
        m = re.match(r"^diff --git a/(.+) b/", line)
        if m:
            cur = {"path": m.group(1), "hunks": [], "add": 0, "del": 0,
                   "binary": False}
            files.append(cur)
            hunk = None
            continue
        if cur is None:
            continue
        if line.startswith("Binary files "):
            cur["binary"] = True
            continue
        if line.startswith(("index ", "--- ", "+++ ")):
            continue
        m = re.match(r"^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@ ?(.*)", line)
        if m:
            old_no, new_no = int(m.group(1)), int(m.group(2))
            hunk = {"header": m.group(3), "lines": []}
            cur["hunks"].append(hunk)
            continue
        if hunk is None or line.startswith("\\"):
            continue
        tag, body = (line[0], line[1:]) if line else (" ", "")
        if tag == "-":
            hunk["lines"].append(("del", old_no, None, body))
            old_no, cur["del"] = old_no + 1, cur["del"] + 1
        elif tag == "+":
            hunk["lines"].append(("add", None, new_no, body))
            new_no, cur["add"] = new_no + 1, cur["add"] + 1
        else:
            hunk["lines"].append(("ctx", old_no, new_no, body))
            old_no, new_no = old_no + 1, new_no + 1
    return files


# ---------- HTML rendering ----------

def _esc(s: str) -> str:
    return html.escape(s, quote=False)


def _chardiff(old: str, new: str):
    """Character-level highlighting; given up when the lines are too dissimilar
    (a whole-line replacement reads better)."""
    sm = difflib.SequenceMatcher(None, old, new, autojunk=False)
    if sm.ratio() < 0.5:
        return None, None
    dh, ah = [], []
    for op, a1, a2, b1, b2 in sm.get_opcodes():
        o, n = _esc(old[a1:a2]), _esc(new[b1:b2])
        if op == "equal":
            dh.append(o)
            ah.append(n)
        else:
            if o:
                dh.append(f'<mark class="mdel">{o}</mark>')
            if n:
                ah.append(f'<mark class="madd">{n}</mark>')
    return "".join(dh), "".join(ah)


def _mark_intraline(lines):
    """Pairwise character-level highlighting for equal-length runs of del/add lines."""
    out = [list(x) + [None] for x in lines]
    i = 0
    while i < len(lines):
        if lines[i][0] != "del":
            i += 1
            continue
        j = i
        while j < len(lines) and lines[j][0] == "del":
            j += 1
        k = j
        while k < len(lines) and lines[k][0] == "add":
            k += 1
        if j - i == k - j:
            for d, a in zip(range(i, j), range(j, k)):
                out[d][4], out[a][4] = _chardiff(lines[d][3], lines[a][3])
        i = k
    return out


def _anchor(path: str) -> str:
    return "f-" + re.sub(r"[^A-Za-z0-9]+", "-", path)


def _render_file(f: dict) -> str:
    if f["binary"]:
        body = '<div class="binnote">Binary files differ (not rendered)</div>'
    else:
        rows = []
        for h in f["hunks"]:
            rows.append('<tr class="hunk"><td class="ln"></td>'
                        '<td class="ln"></td><td class="code">@@ '
                        f'{_esc(h["header"] or "…")}</td></tr>')
            for kind, o, n, raw, marked in _mark_intraline(h["lines"]):
                code = marked if marked is not None else _esc(raw)
                rows.append(
                    f'<tr class="{kind}"><td class="ln">{o or ""}</td>'
                    f'<td class="ln">{n or ""}</td>'
                    f'<td class="code"><span class="sig"></span>'
                    f'{code or "&nbsp;"}</td></tr>')
        body = f'<div class="tblwrap"><table class="diff">{"".join(rows)}</table></div>'
    return (f'<details class="file" id="{_anchor(f["path"])}" open>'
            f'<summary><code class="fpath">{_esc(f["path"])}</code>'
            f'<span class="fstat"><b class="plus">+{f["add"]}</b> '
            f'<b class="minus">−{f["del"]}</b></span></summary>'
            f'{body}</details>')


def _fmt_delta(v: int) -> str:
    return f"{v / 1e6:+.1f}M" if abs(v) >= 1e6 else f"{v:+d}"


def _stat_cards(ep: dict, files: list[dict]) -> str:
    cards = []
    reward = ep.get("reward") or {}
    if reward.get("delta_primary") is not None:
        cards.append((f"Δ {reward['primary']}",
                      _fmt_delta(reward["delta_primary"]),
                      "good" if reward["delta_primary"] < 0 else "warn"))
    for k, v in sorted((reward.get("side_regressions") or {}).items()):
        cards.append((f"Δ {k}", _fmt_delta(v), "warn"))
    cards.append(("Verdict", ep.get("status", "?"), "verdict"))
    agent = ep.get("agent")
    if agent:
        cards.append(("Cost", f"${agent['cost_usd']:.2f} · "
                      f"{agent['num_turns']} turns", ""))
    add = sum(f["add"] for f in files)
    dele = sum(f["del"] for f in files)
    cards.append(("Changes", f"{len(files)} files · +{add}/−{dele} lines", ""))
    return "".join(
        f'<div class="stat {cls}"><span class="k">{_esc(k)}</span>'
        f'<span class="v">{_esc(v)}</span></div>' for k, v, cls in cards)


def _file_list(files: list[dict]) -> str:
    if not files:
        return '<p class="empty">The base and patch trees are identical.</p>'
    scale = max(f["add"] + f["del"] for f in files) or 1
    items = []
    for f in files:
        total = f["add"] + f["del"]
        blocks = max(1, round(total / scale * 5)) if total else 0
        a = round(blocks * f["add"] / total) if total else 0
        bar = ('<span class="bar">' + '<i class="ba"></i>' * a
               + '<i class="bd"></i>' * (blocks - a) + "</span>")
        items.append(
            f'<li><a href="#{_anchor(f["path"])}"><code>{_esc(f["path"])}'
            f'</code></a>{bar}<span class="fstat">'
            f'<b class="plus">+{f["add"]}</b> '
            f'<b class="minus">−{f["del"]}</b></span></li>')
    return f'<div class="filelist"><h3>Changed files</h3><ul>{"".join(items)}</ul></div>'


_CSS = """
:root{
  --bg:#f6f7f5; --panel:#ffffff; --ink:#22282a; --muted:#66716f; --line:#dde3df;
  --accent-ink:#0a5c54;
  --add-bg:#e3f2e6; --add-ink:#1c6b32; --add-hl:#b9e2c1;
  --del-bg:#fbe9e7; --del-ink:#a13425; --del-hl:#f4c4bc;
  --hunk-bg:#eef1ee; --code-bg:#fbfcfa; --warn:#9a6a00;
}
@media (prefers-color-scheme: dark){:root{
  --bg:#151a19; --panel:#1c2321; --ink:#dee5e2; --muted:#8fa09b; --line:#2c3633;
  --accent-ink:#7eddd2;
  --add-bg:#17301d; --add-ink:#7fca8e; --add-hl:#245c31;
  --del-bg:#391f1b; --del-ink:#e59787; --del-hl:#6b3128;
  --hunk-bg:#222b28; --code-bg:#181e1c; --warn:#d9a93f;
}}
*{box-sizing:border-box}
body{background:var(--bg); color:var(--ink); margin:0;
  font:15px/1.65 "Avenir Next","Helvetica Neue",system-ui,"PingFang SC","Microsoft YaHei",sans-serif;}
code,pre,.diff{font-family:ui-monospace,"SF Mono",Menlo,Consolas,monospace;}
main{max-width:1080px; margin:0 auto; padding:0 24px 80px;}
.masthead{padding:38px 0 14px; border-bottom:2px solid var(--ink); margin-bottom:20px;}
.masthead h1{margin:0 0 4px; font-size:22px; letter-spacing:-.01em; text-wrap:balance;}
.masthead .sub{margin:0; color:var(--muted); font-size:13.5px;}
.stats{display:flex; flex-wrap:wrap; gap:10px; margin:18px 0;}
.stat{background:var(--panel); border:1px solid var(--line); border-radius:8px;
  padding:8px 14px; min-width:118px;}
.stat .k{display:block; font-size:11px; letter-spacing:.08em; color:var(--muted);}
.stat .v{font-size:16.5px; font-weight:700; font-variant-numeric:tabular-nums;}
.stat.good .v{color:var(--add-ink);} .stat.warn .v{color:var(--warn);}
.stat.verdict .v{color:var(--accent-ink); font-size:14.5px;}
.selfreport{margin:10px 0 22px;}
.selfreport summary,.file summary{cursor:pointer; user-select:none;}
.selfreport summary{color:var(--accent-ink); font-weight:600; font-size:13.5px;}
.selfreport pre{background:var(--panel); border:1px solid var(--line); border-radius:8px;
  padding:16px 18px; overflow-x:auto; font-size:12.5px; line-height:1.6;}
.filelist{background:var(--panel); border:1px solid var(--line); border-radius:8px;
  padding:14px 18px; margin-bottom:22px;}
.filelist h3{margin:0 0 8px; font-size:12px; letter-spacing:.1em; color:var(--muted);}
.filelist ul{list-style:none; margin:0; padding:0;}
.filelist li{display:flex; align-items:center; gap:10px; padding:3px 0; font-size:13px;}
.filelist a{color:var(--accent-ink); text-decoration:none;}
.filelist a:hover,.filelist a:focus-visible{text-decoration:underline; outline:none;}
.bar i{display:inline-block; width:7px; height:9px; margin-right:1px; border-radius:1px;}
.bar .ba{background:var(--add-ink);} .bar .bd{background:var(--del-ink); opacity:.85;}
.fstat{margin-left:auto; white-space:nowrap; font-size:12px;}
.fstat .plus{color:var(--add-ink);} .fstat .minus{color:var(--del-ink);}
.file{border:1px solid var(--line); border-radius:8px; margin:14px 0;
  background:var(--code-bg); overflow:hidden;}
.file summary{display:flex; align-items:center; gap:10px; padding:9px 14px;
  background:var(--panel); border-bottom:1px solid var(--line); font-size:13px;}
.file:not([open]) summary{border-bottom:none;}
.file summary:focus-visible{outline:2px solid var(--accent-ink); outline-offset:-2px;}
.fpath{font-weight:600;}
.tblwrap{overflow-x:auto;}
.binnote,.empty{padding:12px 16px; color:var(--muted); font-size:13px;}
table.diff{border-collapse:collapse; width:100%; font-size:12.3px; line-height:1.55;}
.diff td{padding:0 10px; white-space:pre;}
.diff .ln{color:var(--muted); text-align:right; min-width:3.2em; user-select:none;
  font-variant-numeric:tabular-nums; border-right:1px solid var(--line); font-size:11px;}
.diff .code{width:100%;}
tr.add{background:var(--add-bg);} tr.add .code{color:var(--add-ink);}
tr.del{background:var(--del-bg);} tr.del .code{color:var(--del-ink);}
tr.add .sig::before{content:"+ ";} tr.del .sig::before{content:"− ";}
tr.ctx .sig::before{content:"  ";}
tr.hunk td{background:var(--hunk-bg); color:var(--muted); padding:3px 10px; font-size:11.5px;}
mark.madd{background:var(--add-hl); color:inherit; border-radius:2px; padding:0;}
mark.mdel{background:var(--del-hl); color:inherit; border-radius:2px; padding:0;}
@media (prefers-reduced-motion: no-preference){html{scroll-behavior:smooth;}}
"""


def render_report(episode_dir: Path) -> str:
    ep_json = episode_dir / "episode.json"
    if not ep_json.is_file():
        raise FileNotFoundError(f"episode.json not found: {ep_json}")
    ep = json.loads(ep_json.read_text(encoding="utf-8"))
    diff_path = episode_dir / "patch.diff"
    if not diff_path.is_file() and write_patch_diff(episode_dir) is None:
        raise FileNotFoundError(
            f"neither {diff_path} nor both verify/base+patch trees exist; cannot compute the diff")
    files = _parse_diff(diff_path.read_text(encoding="utf-8"))

    reward = ep.get("reward") or {}
    reasons = ";".join(reward.get("reasons") or []) or ep.get("status", "")
    result_md = episode_dir / "out" / "result.md"
    selfreport = ""
    if result_md.is_file():
        selfreport = ('<details class="selfreport">'
                      '<summary>Agent self-report (result.md verbatim)</summary>'
                      f'<pre>{_esc(result_md.read_text(encoding="utf-8"))}'
                      '</pre></details>')
    eid = ep.get("episode_id", episode_dir.name)
    model = (ep.get("agent") or {}).get("model", "")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{_esc(eid)} · patch review</title>
<style>{_CSS}</style></head><body><main>
<header class="masthead">
  <h1>{_esc(eid)}</h1>
  <p class="sub"><code>{_esc(model)}</code> · {_esc(reasons)}</p>
</header>
<div class="stats">{_stat_cards(ep, files)}</div>
{selfreport}
{_file_list(files)}
{"".join(_render_file(f) for f in files)}
</main></body></html>
"""


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        description="episode patch review report (patch.diff + report.html)")
    parser.add_argument("episode_dir", type=Path)
    parser.add_argument("--out", type=Path, default=None,
                        help="report output path, default <episode_dir>/report.html")
    args = parser.parse_args(argv)
    out = args.out or args.episode_dir / "report.html"
    out.write_text(render_report(args.episode_dir), encoding="utf-8")
    print(f"report -> {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
