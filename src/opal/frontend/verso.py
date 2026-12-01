r"""verso-blueprint frontend: parses Verso document directives :::env "label" (... lean := "...").

Syntax reference: FLT/blueprint-verso/doc/MANUAL.md. Anchors = the
comma-separated, already fully qualified declaration names in (lean := "A, B"),
used as is. Statement nodes = definition/theorem/lemma_/proposition/corollary
directives; statement nodes without (lean:=) go into uncovered (matching
leanblueprint's "node without \lean{}"). Non-statement directives such as
:::proof are not part of the census.
"""
import re
from pathlib import Path

from opal.frontend.base import BlueprintData

#: Statement directive names (the underscore in lemma_ is a verso convention,
#: see MANUAL); node_id is the first string literal (label) after the directive.
_STMT_DIRECTIVES = ("definition", "theorem", "lemma_", "lemma",
                    "proposition", "corollary")
#: :::definition "label": directive name + label literal
_DIRECTIVE_RE = re.compile(
    r'^:::(' + "|".join(map(re.escape, _STMT_DIRECTIVES)) + r')\b[ \t]*"([^"]*)"',
    re.MULTILINE)
#: (lean := "Nat.add, Nat.succ"): whitespace around := is tolerated; captures everything inside the quotes
_LEAN_ATTR_RE = re.compile(r'\(\s*lean\s*:=\s*"([^"]*)"\s*\)')
_VERSO_DIRECTIVE_RE = re.compile(r"^:::\w", re.MULTILINE)


def _lean_names_on_line(line: str) -> list[str]:
    m = _LEAN_ATTR_RE.search(line)
    if not m:
        return []
    return [n.strip() for n in m.group(1).split(",") if n.strip()]


def extract_verso(src: Path) -> BlueprintData:
    anchors: dict[str, list[str]] = {}
    nodes: list[str] = []
    uncovered: list[str] = []
    anchor_node_counts: dict[str, int] = {}
    for lean in sorted(src.rglob("*.lean")):
        if ".lake" in lean.parts or "lake-packages" in lean.parts:
            continue
        rel = str(lean.relative_to(src))
        text = lean.read_text(encoding="utf-8", errors="replace")
        for i, m in enumerate(_DIRECTIVE_RE.finditer(text)):
            label = m.group(2)
            node_id = label if label else f"{rel}#{i}"
            nodes.append(node_id)
            # (lean:=) is normally on the same physical line as the directive;
            # take from the directive start to the end of that line
            line_end = text.find("\n", m.end())
            line = text[m.start():line_end if line_end != -1 else len(text)]
            names = _lean_names_on_line(line)
            if names:
                for name in names:
                    anchors.setdefault(name, []).append(rel)
                # Covering-node counts are deduplicated per node (repeated names
                # on one line count once), same convention as leanblueprint
                for name in sorted(set(names)):
                    anchor_node_counts[name] = anchor_node_counts.get(name, 0) + 1
            else:
                uncovered.append(node_id)
    return BlueprintData(anchors=anchors, nodes=nodes, uncovered=uncovered,
                         anchor_node_counts=anchor_node_counts)


class VersoBlueprintFrontend:
    name = "verso-blueprint"

    def locate(self, repo: Path) -> Path | None:
        hits = []
        for p in repo.rglob("*.lean"):
            if ".lake" in p.parts or "lake-packages" in p.parts:
                continue
            text = p.read_text(encoding="utf-8", errors="replace")
            if _VERSO_DIRECTIVE_RE.search(text) and _LEAN_ATTR_RE.search(text):
                hits.append(p.parent)
        return sorted(hits, key=lambda d: len(d.parts))[0] if hits else None

    def extract(self, repo: Path, src: Path | None,
                *, build_dir: Path | None = None) -> BlueprintData | None:
        if src is None or not Path(src).is_dir():
            return None
        return extract_verso(Path(src))
