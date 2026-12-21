"""Unit coverage for the mock's two-name setting and config-file resolution."""

from __future__ import annotations

from pathlib import Path

import pytest

from blizzard_mock.harness.facades._transcript import transcripts_root
from blizzard_mock.setting_names import HUB_CONFIG_FILE, RUNNER_TRANSCRIPTS_ROOT, SettingConflict


def test_either_name_alone_supplies_the_setting() -> None:
    assert RUNNER_TRANSCRIPTS_ROOT.read({"WR_TRANSCRIPTS_ROOT": "/a"}) == "/a"
    assert RUNNER_TRANSCRIPTS_ROOT.read({"BZ_TRANSCRIPTS_ROOT": "/a"}) == "/a"
    assert RUNNER_TRANSCRIPTS_ROOT.read({}) is None


def test_both_names_agreeing_read_as_one_and_disagreeing_refuse_without_values() -> None:
    assert RUNNER_TRANSCRIPTS_ROOT.read({"WR_TRANSCRIPTS_ROOT": "/a", "BZ_TRANSCRIPTS_ROOT": "/a"}) == "/a"
    with pytest.raises(SettingConflict) as excinfo:
        RUNNER_TRANSCRIPTS_ROOT.read({"WR_TRANSCRIPTS_ROOT": "/secret-a", "BZ_TRANSCRIPTS_ROOT": "/secret-b"})
    assert "WR_TRANSCRIPTS_ROOT" in str(excinfo.value)
    assert "BZ_TRANSCRIPTS_ROOT" in str(excinfo.value)
    assert "secret" not in str(excinfo.value)


def test_the_transcript_writer_reads_either_name(tmp_path: Path) -> None:
    assert transcripts_root({"WR_TRANSCRIPTS_ROOT": "/new"}, fence_dir=tmp_path) == Path("/new")
    assert transcripts_root({"BZ_TRANSCRIPTS_ROOT": "/old"}, fence_dir=tmp_path) == Path("/old")


def test_config_file_resolution(tmp_path: Path) -> None:
    assert HUB_CONFIG_FILE.resolve(tmp_path) == tmp_path / "winter-hub.toml"
    (tmp_path / "blizzard-hub.toml").write_text("a = 1\n")
    assert HUB_CONFIG_FILE.resolve(tmp_path) == tmp_path / "blizzard-hub.toml"
    (tmp_path / "winter-hub.toml").write_text("a = 1\n")
    assert HUB_CONFIG_FILE.resolve(tmp_path) == tmp_path / "winter-hub.toml"
    (tmp_path / "winter-hub.toml").write_text("a = 2\n")
    with pytest.raises(SettingConflict):
        HUB_CONFIG_FILE.resolve(tmp_path)
