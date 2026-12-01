"""Frontend-agnostic blueprint data model: anchor set + statement-node census.

The three frontends (leanblueprint / LeanArchitect / verso-blueprint) are each
normalized to BlueprintData by their own provider. extract returning None means
the provider has nothing parseable (e.g. leanarchitect not built). nodes holds
only node_id strings, matching the node identity convention of scan_blueprint
and diff.py (downstream consumes only node_id + uncovered + anchors).
"""
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True)
class BlueprintData:
    anchors: dict[str, list[str]]   # declaration name -> list of source locations
    nodes: list[str]                # statement node ids (\label if present, else file#index)
    uncovered: list[str]            # node_ids with no lean link
    # declaration name -> number of statement nodes covering it (repeats within
    # one node count once). None = the provider did not produce this information
    # (e.g. a census restored from an old envdata cache); downstream must
    # degrade as if there were no data.
    anchor_node_counts: dict[str, int] | None = None

    @property
    def node_count(self) -> int:
        return len(self.nodes)


class BlueprintFrontend(Protocol):
    name: str

    def locate(self, repo: Path) -> Path | None:
        """Find the blueprint source directory in the repo (None if not found)."""
        ...

    def extract(self, repo: Path, src: Path | None,
                *, build_dir: Path | None = None) -> BlueprintData | None:
        """Parse the source into BlueprintData; None if nothing is parseable."""
        ...
