"""The sibling application checkout, and the one import package it ships.

The package's name comes from the checkout's own project metadata, so the same test runs against a checkout from
before the package was renamed and one from after. A checkout that names none of the known packages, or several, fails
rather than leaving a test to read the wrong tree."""

from __future__ import annotations

import os
import tomllib
from pathlib import Path

#: The names the application's import package has shipped under, the current one first.
PACKAGES = ("winter_fleet", "blizzard")

#: The sibling checkout; ``$BLIZZARD_SOURCE`` names one that lives elsewhere.
CHECKOUT = Path(os.environ.get("BLIZZARD_SOURCE") or Path(__file__).resolve().parents[3] / "blizzard")


def package_of(checkout: Path) -> str:
    """The import package ``checkout``'s wheel carries. A checkout that is not there has the current name, so each
    test reports the missing file itself."""
    project = checkout / "pyproject.toml"
    if not project.is_file():
        return PACKAGES[0]
    wheel = tomllib.loads(project.read_text())["tool"]["hatch"]["build"]["targets"]["wheel"]
    named = [name for name in PACKAGES if f"src/{name}" in wheel["packages"]]
    if len(named) != 1:
        raise ValueError(f"{project} packages {wheel['packages']}, not exactly one of {', '.join(PACKAGES)}")
    return named[0]


PACKAGE = package_of(CHECKOUT)
SOURCE = CHECKOUT / "src" / PACKAGE


def script(text: str) -> str:
    """``text`` for the application's own interpreter, each ``APPLICATION.`` module path under its real package."""
    return text.replace("APPLICATION.", f"{PACKAGE}.")
