"""Run the real winter CLI against a fixture — the ``IWinterCli`` adapters.

Each runs from inside the fixture, so winter's root-walk resolves it rather than the outer workspace
(pinned by ``tests/test_pin_mock.py``).
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Sequence
from pathlib import Path

import structlog

from blizzard_mock.fixture_workspace.errors import FixtureError

log = structlog.get_logger(__name__)


def winter_env() -> dict[str, str]:
    """Let uv select an interpreter compatible with the fixture's winter project."""
    return {key: value for key, value in os.environ.items() if key != "UV_PYTHON"}


class SubprocessWinterCli:
    """``IWinterCli`` over the fixture's own ``tools/winter-cli`` (uv)."""

    def run(self, workspace: Path, args: Sequence[str]) -> None:
        cli = self._cli_dir(workspace)
        cmd = ["uv", "run", "--project", str(cli), "winter", *args]
        _run(cmd, cwd=cli, what=f"winter {' '.join(args)}")
        log.info("fixture.winter.run", workspace=str(workspace), args=list(args))

    @staticmethod
    def _cli_dir(workspace: Path) -> Path:
        cli = workspace / "tools" / "winter-cli"
        if not cli.is_dir():
            raise FixtureError(f"no tools/winter-cli under fixture workspace {workspace}")
        return cli


class SubprocessWinterLauncher:
    """``IWinterCli`` over the ``winter`` launcher on ``PATH``."""

    def run(self, workspace: Path, args: Sequence[str]) -> None:
        _run(["winter", *args], cwd=workspace, what=f"winter {' '.join(args)}")
        log.info("fixture.winter.run", workspace=str(workspace), args=list(args))


def _run(cmd: list[str], *, cwd: Path, what: str) -> None:
    try:
        result = subprocess.run(
            cmd,
            cwd=str(cwd),
            env=winter_env(),
            capture_output=True,
            text=True,
        )
    except FileNotFoundError as exc:
        raise FixtureError(f"{what} failed: no {cmd[0]} on PATH") from exc
    if result.returncode != 0:
        tail = (result.stderr or result.stdout).strip()[-2000:]
        raise FixtureError(f"{what} failed ({result.returncode}): {tail}")
