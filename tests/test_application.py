"""The sibling's import package is read from its project metadata."""

from __future__ import annotations

from pathlib import Path

import pytest

from tests.support.application import package_of


def _checkout(root: Path, *packages: str) -> Path:
    listed = ", ".join(f'"src/{name}"' for name in packages)
    (root / "pyproject.toml").write_text(f"[tool.hatch.build.targets.wheel]\npackages = [{listed}]\n")
    return root


@pytest.mark.parametrize("name", ["blizzard", "winter_fleet"])
def test_the_package_is_the_one_the_wheel_carries(tmp_path: Path, name: str) -> None:
    assert package_of(_checkout(tmp_path, name)) == name


@pytest.mark.parametrize("names", [(), ("other",), ("blizzard", "winter_fleet")])
def test_no_known_package_or_several_fails(tmp_path: Path, names: tuple[str, ...]) -> None:
    with pytest.raises(ValueError, match="not exactly one of"):
        package_of(_checkout(tmp_path, *names))
