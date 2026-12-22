"""Which ``winter`` CLI a workspace is run by, and the commands it takes for a feature environment."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class WinterCommands:
    """One CLI's commands: ``export_env`` is followed by the environment, ``restart_service`` by ``<env>/<service>``."""

    export_env: tuple[str, ...]
    restart_service: tuple[str, ...]


PYTHON_CLI = WinterCommands(
    export_env=("winter", "env", "--resolve"),
    restart_service=("winter", "service", "restart"),
)

WINTER_WORKSPACE = WinterCommands(
    export_env=("winter", "workspace", "env", "export", "--resolve"),
    restart_service=("winter", "workspace", "service", "restart"),
)


def is_python_workspace(workspace: Path) -> bool:
    """Whether ``workspace`` vendors the Python CLI, which its Python commands run from.

    The project file decides, not its directory: converting a workspace in place can leave the ignored virtualenv
    behind. A pinned Winter Workspace version does not decide, since a directory above a Python workspace can pin one.
    """
    return (workspace / "tools" / "winter-cli" / "pyproject.toml").is_file()


def winter_commands(workspace: Path) -> WinterCommands:
    return PYTHON_CLI if is_python_workspace(workspace) else WINTER_WORKSPACE
