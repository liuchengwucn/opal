r"""Re-export shell for the blueprint census; the parsing implementation lives in opal.frontend.leanblueprint.

Keeps the import paths of scan_blueprint / uncovered_nodes / statement_node_count
so existing call sites and tests keep working.
"""
from opal.frontend.leanblueprint import DEFAULT_STMT_ENVS, scan_blueprint


def uncovered_nodes(blueprint_dir, stmt_envs=DEFAULT_STMT_ENVS):
    r"""Identifiers of statement nodes missing \lean{} (convenience view of scan_blueprint)."""
    return scan_blueprint(blueprint_dir, stmt_envs)[0]


def statement_node_count(blueprint_dir, stmt_envs=DEFAULT_STMT_ENVS):
    r"""Total number of statement environments (convenience view of scan_blueprint, same counting basis)."""
    return len(scan_blueprint(blueprint_dir, stmt_envs)[1])
