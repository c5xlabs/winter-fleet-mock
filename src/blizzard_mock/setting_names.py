"""The settings a hub or runner host reads under two names — its Winter name and the deprecated Blizzard name — as
the mock's fixture and runtime readers resolve them, matching the daemons.

Either name alone supplies a setting. Both set must agree, else :class:`SettingConflict` naming the two sources and
never a value. A runtime root's config file resolves the same way: the legacy file while it alone exists, else the
Winter one; both present must hold the same bytes."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Final


class SettingConflict(ValueError):
    """Two sources of one setting disagree; the message names each source, never a value."""

    def __init__(self, first: str, second: str) -> None:
        self.sources = (first, second)
        super().__init__(f"{first} and {second} are both set and disagree; set only {first}")


@dataclass(frozen=True)
class SettingName:
    """A setting's Winter variable ``name`` and the deprecated ``legacy`` variable that supplies it."""

    name: str
    legacy: str

    def read(self, environ: Mapping[str, str] | None = None) -> str | None:
        values = os.environ if environ is None else environ
        new = values.get(self.name)
        old = values.get(self.legacy)
        if new is not None and old is not None and new != old:
            raise SettingConflict(self.name, self.legacy)
        return old if new is None else new


@dataclass(frozen=True)
class ConfigFileName:
    """A runtime root's config file under its Winter ``name`` and its deprecated ``legacy`` name."""

    name: str
    legacy: str

    def resolve(self, root: Path) -> Path:
        """The file under ``root`` a daemon reads; absent both, the path a fresh ``init`` writes."""
        new = root / self.name
        old = root / self.legacy
        if not old.is_file():
            return new
        if not new.is_file():
            return old
        if new.read_bytes() != old.read_bytes():
            raise SettingConflict(str(new), str(old))
        return new


HUB_PORT: Final = SettingName("WH_PORT", "BZ_HUB_PORT")
HUB_URL: Final = SettingName("WH_URL", "BZ_HUB_URL")
HUB_DB_URL: Final = SettingName("WH_DB_URL", "BZ_HUB_DB_URL")
RUNNER_PORT: Final = SettingName("WR_PORT", "BZ_RUNNER_PORT")
RUNNER_TRANSCRIPTS_ROOT: Final = SettingName("WR_TRANSCRIPTS_ROOT", "BZ_TRANSCRIPTS_ROOT")

HUB_CONFIG_FILE: Final = ConfigFileName("winter-hub.toml", "blizzard-hub.toml")
HOST_CONFIG_FILE: Final = ConfigFileName("winter-host.toml", "blizzard-host.toml")
