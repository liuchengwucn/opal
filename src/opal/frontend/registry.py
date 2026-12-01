"""Frontend registry: frontend name -> provider instance."""
from opal.frontend.base import BlueprintFrontend
from opal.frontend.leanarchitect import LeanArchitectFrontend
from opal.frontend.leanblueprint import LeanblueprintFrontend
from opal.frontend.verso import VersoBlueprintFrontend

FRONTENDS: dict[str, BlueprintFrontend] = {
    "leanblueprint": LeanblueprintFrontend(),
    "leanarchitect": LeanArchitectFrontend(),
    "verso-blueprint": VersoBlueprintFrontend(),
}


def resolve_frontend(name: str) -> BlueprintFrontend:
    try:
        return FRONTENDS[name]
    except KeyError:
        raise ValueError(
            f"unknown frontend: {name!r} (available: {sorted(FRONTENDS)})") from None
