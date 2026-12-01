r"""leanblueprint frontend: TeX \lean{} macros + statement-environment node census.

Lives in this leaf layer so that contract and metrics can both depend on it
without a contract<->metrics import cycle.
"""
import re
from pathlib import Path

from opal.frontend.base import BlueprintData

#: Default leanblueprint statement environments; custom \newtheorem
#: environments must be added via [metrics] blueprint_stmt_envs, otherwise they
#: are invisible to the census (part of the counting convention).
DEFAULT_STMT_ENVS = (
    "definition", "theorem", "lemma", "proposition", "corollary")

#: \lean{Name1, Name2}: comma-separated declarations; whitespace is tolerated between the macro name and {.
LEAN_MACRO = re.compile(r"\\lean\s*\{([^}]*)\}")
#: TeX line comment (% to end of line; escaped \% excluded).
TEX_COMMENT = re.compile(r"(?<!\\)%[^\n]*")
_LABEL_RE = re.compile(r"\\label\s*\{([^}]*)\}")


def _begin_re(stmt_envs: tuple[str, ...]) -> re.Pattern:
    return re.compile(
        r"\\begin\s*\{(" + "|".join(map(re.escape, stmt_envs)) + r")\}")


def _lean_names(body: str) -> set[str]:
    r"""Set of \lean{} declaration names inside a node body. Empty set =
    uncovered (an unclosed \lean{ and an empty \lean{} both count as none)."""
    return {name.strip()
            for lm in LEAN_MACRO.finditer(body)
            for name in lm.group(1).split(",") if name.strip()}


def extract_anchor_names(blueprint_dir: Path) -> dict[str, list[str]]:
    """Return {declaration name: [relative paths of tex files where it appears, ...]}; names are deduplicated, paths keep order."""
    anchors: dict[str, list[str]] = {}
    for tex in sorted(blueprint_dir.rglob("*.tex")):
        text = TEX_COMMENT.sub("", tex.read_text(encoding="utf-8", errors="replace"))
        rel = str(tex.relative_to(blueprint_dir))
        for m in LEAN_MACRO.finditer(text):
            for name in m.group(1).split(","):
                name = name.strip()
                if name:
                    anchors.setdefault(name, []).append(rel)
    return anchors


def scan_blueprint(
        blueprint_dir: Path,
        stmt_envs: tuple[str, ...] = DEFAULT_STMT_ENVS,
) -> tuple[list[str], list[str], dict[str, int]]:
    r"""Scan all .tex files in a single pass and return (uncovered node ids,
    all node ids, declaration name -> number of covering nodes). Counting
    convention: nodes are counted by \begin; the body is cut at the earlier of
    the next statement \begin and the node's own \end; node_id = \label if
    present, else file#index. Covering-node counts are deduplicated per node, so
    a value >1 only occurs when one declaration is anchored by several nodes,
    a structural signal of reusing one declaration to cover multiple nodes to
    game deviation (consumed by blueprint_anchor_reuse on the diff side)."""
    begin_re = _begin_re(stmt_envs)
    end_res = {env: re.compile(r"\\end\s*\{" + re.escape(env) + r"\}")
               for env in stmt_envs}
    uncovered: list[str] = []
    nodes: list[str] = []
    anchor_node_counts: dict[str, int] = {}
    for tex in sorted(blueprint_dir.rglob("*.tex")):
        text = TEX_COMMENT.sub(
            "", tex.read_text(encoding="utf-8", errors="replace"))
        rel = str(tex.relative_to(blueprint_dir))
        begins = list(begin_re.finditer(text))
        for i, m in enumerate(begins):
            start = m.end()
            bound = begins[i + 1].start() if i + 1 < len(begins) else len(text)
            end_m = end_res[m.group(1)].search(text, start, bound)
            body = text[start:end_m.start() if end_m else bound]
            label = _LABEL_RE.search(body)
            node_id = label.group(1) if label else f"{rel}#{i}"
            nodes.append(node_id)
            names = _lean_names(body)
            if not names:
                uncovered.append(node_id)
            for name in sorted(names):
                anchor_node_counts[name] = anchor_node_counts.get(name, 0) + 1
    return uncovered, nodes, anchor_node_counts


def find_blueprint_src(repo: Path) -> Path | None:
    """leanblueprint TeX directory: repo/blueprint/src if present, otherwise the
    parent directory of blueprint/**/*.tex. Single source of truth: the
    frontend-detection heuristics import this function too."""
    default = repo / "blueprint" / "src"
    if default.is_dir():
        return default
    hits = sorted(p.parent for p in repo.glob("blueprint/**/*.tex"))
    return hits[0] if hits else None


class LeanblueprintFrontend:
    name = "leanblueprint"

    def locate(self, repo: Path) -> Path | None:
        return find_blueprint_src(repo)

    def extract(self, repo: Path, src: Path | None,
                *, build_dir: Path | None = None,
                stmt_envs: tuple[str, ...] = DEFAULT_STMT_ENVS) -> BlueprintData | None:
        if src is None or not Path(src).is_dir():
            return None
        uncovered, nodes, counts = scan_blueprint(src, stmt_envs)
        return BlueprintData(anchors=extract_anchor_names(src),
                             nodes=nodes, uncovered=uncovered,
                             anchor_node_counts=counts)
