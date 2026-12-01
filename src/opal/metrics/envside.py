"""Parse the opal_metrics.lean output -> the four env-tier metrics plus drift anchors.

The upstream script already guarantees: the imports of each importGraph module
are deduplicated; census keys are declaration names (private declarations use
the mangled name, so a cross-module move reads as remove+add); dupMatches may
contain degenerate matches such as True/trivial (base and patch are measured on
the same basis, so the delta semantics stay safe).
"""
from collections import deque


def transitive_closure_size(graph: dict[str, list[str]], start: str) -> int:
    """Size of the transitive import closure of start (excluding itself; nodes outside the graph are counted but not expanded)."""
    seen: set[str] = set()
    dq = deque(graph.get(start, []))
    while dq:
        m = dq.popleft()
        if m in seen:
            continue
        seen.add(m)
        dq.extend(graph.get(m, []))
    return len(seen)


def import_closure(envdata: dict) -> tuple[int, dict[str, int]]:
    graph = envdata["importGraph"]
    breakdown = {m: transitive_closure_size(graph, m)
                 for m in envdata["localModules"]}
    return sum(breakdown.values()), breakdown


def mathlib_dup(envdata: dict) -> tuple[int, dict[str, list[str]]]:
    return len(envdata["dupMatches"]), envdata["dupMatches"]


def deprecated_refs(envdata: dict) -> tuple[int, list[list[str]]]:
    return len(envdata["deprecatedRefs"]), envdata["deprecatedRefs"]


def missing_anchors(envdata: dict) -> list[str]:
    return sorted(n for n, s in envdata["anchorStatus"].items() if s == "missing")
