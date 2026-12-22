from pathlib import Path

import pytest

from blizzard_mock.mock_data.internal.fixture_environment import (
    EnvironmentRefusal,
    environment_from_values,
    resolve_environment,
)


@pytest.fixture
def values(tmp_path: Path) -> dict[str, str]:
    state = tmp_path / "feature" / ".winter" / "state"
    return {
        "WINTER_ENV": "feature",
        "BZ_HUB_PORT": "12345",
        "BZ_FORGE_PORT": "12346",
        "BZ_HUB_URL": "http://127.0.0.1:12345",
        "BZ_HUB_RUNTIME": str(state / "hub"),
        "BZ_RUNNER_RUNTIME": str(state / "runner"),
        "CUSTOM": "winter value",
    }


def test_resolves_values_without_creating_runtime(tmp_path: Path, values: dict[str, str]) -> None:
    target = environment_from_values("feature", tmp_path, values)
    assert target.forge_url == "http://127.0.0.1:12346"
    assert target.variables["CUSTOM"] == "winter value"
    assert not target.hub_runtime.exists()
    target.validate_forge_url("http://localhost:12346/api")


@pytest.mark.parametrize(
    "url",
    ["https://127.0.0.1:12345", "http://example.com:12345", "http://127.0.0.1:9999", "http://x@127.0.0.1:12345"],
)
def test_refuses_unsafe_hub(tmp_path: Path, values: dict[str, str], url: str) -> None:
    values["BZ_HUB_URL"] = url
    with pytest.raises(EnvironmentRefusal, match="hub"):
        environment_from_values("feature", tmp_path, values)


def test_forges_are_fenced(tmp_path: Path, values: dict[str, str]) -> None:
    target = environment_from_values("feature", tmp_path, values)
    with pytest.raises(EnvironmentRefusal, match="forge"):
        target.validate_forge_url("http://127.0.0.1:12345")


@pytest.mark.parametrize("link", ["runtime", "data", "ledger"])
def test_refuses_symlink_escape(tmp_path: Path, values: dict[str, str], link: str) -> None:
    runtime = Path(values["BZ_HUB_RUNTIME"])
    outside = tmp_path / "outside"
    outside.mkdir()
    runtime.parent.mkdir(parents=True)
    if link == "runtime":
        runtime.symlink_to(outside)
    else:
        runtime.mkdir()
        (runtime / ("data" if link == "data" else "fixtures")).symlink_to(outside)
    with pytest.raises(EnvironmentRefusal):
        environment_from_values("feature", tmp_path, values)


@pytest.mark.parametrize("url", ["sqlite:////etc/other.db", "postgresql://localhost/db", "sqlite:///:memory:"])
def test_refuses_external_stores(tmp_path: Path, values: dict[str, str], url: str) -> None:
    runtime = Path(values["BZ_HUB_RUNTIME"])
    runtime.mkdir(parents=True)
    (runtime / "blizzard-hub.toml").write_text(f'db_url = "{url}"\n')
    with pytest.raises(EnvironmentRefusal, match="store"):
        environment_from_values("feature", tmp_path, values)


def _workspace(tmp_path: Path, *, python: bool) -> Path:
    """A workspace root of either CLI; the Winter Workspace one keeps the virtualenv a conversion leaves behind."""
    cli = tmp_path / "tools" / "winter-cli"
    (cli / ".venv").mkdir(parents=True)
    if python:
        (cli / "pyproject.toml").write_text("[project]\nname = 'winter-cli'\n")
    return tmp_path


def _winter(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, command: str, values: dict[str, str]) -> None:
    """The only program on ``PATH``: a ``winter`` that exports ``values`` for ``command`` and refuses any other."""
    binary = tmp_path / "bin" / "winter"
    binary.parent.mkdir()
    output = "\n".join(f"export {key}='{value}'" for key, value in values.items())
    binary.write_text(
        f"#!/bin/sh\n[ \"$*\" = '{command}' ] || {{ echo secret >&2; exit 2; }}\nprintf '%s\\n' \"{output}\"\n"
    )
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(binary.parent))


_PYTHON_EXPORT = "env --resolve feature"
_WORKSPACE_EXPORT = "workspace env export --resolve feature"


@pytest.mark.parametrize(("python", "command"), [(True, _PYTHON_EXPORT), (False, _WORKSPACE_EXPORT)])
def test_winter_output_is_only_substitution_source(
    tmp_path: Path, values: dict[str, str], monkeypatch: pytest.MonkeyPatch, python: bool, command: str
) -> None:
    _winter(tmp_path, monkeypatch, command, values)
    monkeypatch.setenv("AMBIENT_ONLY", "secret")
    target = resolve_environment("feature", _workspace(tmp_path, python=python))
    assert target.hub_url == values["BZ_HUB_URL"]
    assert "AMBIENT_ONLY" not in target.variables


@pytest.mark.parametrize(("python", "other"), [(True, _WORKSPACE_EXPORT), (False, _PYTHON_EXPORT)])
def test_a_workspaces_failed_export_is_refused_without_trying_the_other_cli(
    tmp_path: Path, values: dict[str, str], monkeypatch: pytest.MonkeyPatch, python: bool, other: str
) -> None:
    _winter(tmp_path, monkeypatch, other, values)
    with pytest.raises(EnvironmentRefusal, match=r"cannot resolve environment feature: .* exited 2") as refusal:
        resolve_environment("feature", _workspace(tmp_path, python=python))
    assert "secret" not in str(refusal.value)


def test_a_missing_winter_is_refused(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PATH", str(tmp_path))
    with pytest.raises(EnvironmentRefusal, match="cannot run winter"):
        resolve_environment("feature", tmp_path)


@pytest.mark.parametrize(("python", "command"), [(True, _PYTHON_EXPORT), (False, _WORKSPACE_EXPORT)])
@pytest.mark.parametrize(
    ("name", "value", "refusal"),
    [
        ("WINTER_ENV", "other", "did not resolve feature environment"),
        ("BZ_HUB_URL", "http://127.0.0.1:9999", "hub endpoint"),
        ("BZ_HUB_RUNTIME", "/elsewhere/hub", "hub runtime"),
        ("BZ_RUNNER_RUNTIME", "/elsewhere/runner", "runner runtime"),
        ("BZ_HUB_DB_URL", "sqlite:////etc/other.db", "store"),
    ],
)
def test_an_export_naming_another_target_is_refused_in_either_workspace(
    tmp_path: Path,
    values: dict[str, str],
    monkeypatch: pytest.MonkeyPatch,
    python: bool,
    command: str,
    name: str,
    value: str,
    refusal: str,
) -> None:
    _winter(tmp_path, monkeypatch, command, {**values, name: value})
    with pytest.raises(EnvironmentRefusal, match=refusal):
        resolve_environment("feature", _workspace(tmp_path, python=python))


def test_runner_url_is_fenced_to_the_environments_runner_port(tmp_path: Path, values: dict[str, str]) -> None:
    values["BZ_RUNNER_PORT"] = "12347"
    target = environment_from_values("feature", tmp_path, values)
    target.validate_runner_url("http://127.0.0.1:12347")
    with pytest.raises(EnvironmentRefusal, match="runner"):
        target.validate_runner_url("http://127.0.0.1:12346")


def test_runner_url_is_refused_without_a_runner_port(tmp_path: Path, values: dict[str, str]) -> None:
    target = environment_from_values("feature", tmp_path, values)
    with pytest.raises(EnvironmentRefusal, match="runner port"):
        target.validate_runner_url("http://127.0.0.1:12347")


@pytest.mark.parametrize("name", ["winter-hub.toml", "blizzard-hub.toml"])
def test_a_hub_store_outside_the_root_is_refused_under_either_filename(
    tmp_path: Path, values: dict[str, str], name: str
) -> None:
    runtime = Path(values["BZ_HUB_RUNTIME"])
    runtime.mkdir(parents=True)
    (runtime / name).write_text('db_url = "sqlite:////etc/other.db"\n')
    with pytest.raises(EnvironmentRefusal, match="store"):
        environment_from_values("feature", tmp_path, values)


@pytest.mark.parametrize("name", ["winter-host.toml", "blizzard-host.toml"])
def test_a_host_store_outside_the_root_is_refused_under_either_filename(
    tmp_path: Path, values: dict[str, str], name: str
) -> None:
    runtime = Path(values["BZ_RUNNER_RUNTIME"])
    runtime.mkdir(parents=True)
    (runtime / name).write_text('db_url = "sqlite:////etc/other.db"\n')
    with pytest.raises(EnvironmentRefusal, match="store"):
        environment_from_values("feature", tmp_path, values)


@pytest.mark.parametrize("variable", ["WH_DB_URL", "BZ_HUB_DB_URL"])
def test_a_hub_store_outside_the_root_is_refused_under_either_variable(
    tmp_path: Path, values: dict[str, str], variable: str
) -> None:
    values[variable] = "sqlite:////etc/other.db"
    with pytest.raises(EnvironmentRefusal, match="store"):
        environment_from_values("feature", tmp_path, values)


def test_a_store_inside_the_root_is_accepted_from_the_winter_file(tmp_path: Path, values: dict[str, str]) -> None:
    runtime = Path(values["BZ_HUB_RUNTIME"])
    (runtime / "data").mkdir(parents=True)
    (runtime / "winter-hub.toml").write_text(f'db_url = "sqlite:///{runtime}/data/hub.db"\n')
    environment_from_values("feature", tmp_path, values)


def test_differing_config_files_are_refused_naming_both(tmp_path: Path, values: dict[str, str]) -> None:
    runtime = Path(values["BZ_HUB_RUNTIME"])
    runtime.mkdir(parents=True)
    (runtime / "winter-hub.toml").write_text('db_url = "sqlite:///a.db"\n')
    (runtime / "blizzard-hub.toml").write_text('db_url = "sqlite:///b.db"\n')
    with pytest.raises(EnvironmentRefusal) as excinfo:
        environment_from_values("feature", tmp_path, values)
    assert "winter-hub.toml" in str(excinfo.value)
    assert "blizzard-hub.toml" in str(excinfo.value)


def test_the_winter_names_supply_the_hub_coordinates(tmp_path: Path, values: dict[str, str]) -> None:
    values["WH_PORT"] = values.pop("BZ_HUB_PORT")
    values["WH_URL"] = values.pop("BZ_HUB_URL")
    assert environment_from_values("feature", tmp_path, values).hub_url == "http://127.0.0.1:12345"


@pytest.mark.parametrize(("variable", "legacy"), [("WH_URL", "BZ_HUB_URL"), ("WH_DB_URL", "BZ_HUB_DB_URL")])
def test_disagreeing_names_are_refused_naming_both_and_no_value(
    tmp_path: Path, values: dict[str, str], variable: str, legacy: str
) -> None:
    values[legacy] = values.get(legacy, "sqlite:///secret-old.db")
    values[variable] = "http://127.0.0.1:12345/secret-new"
    with pytest.raises(EnvironmentRefusal) as excinfo:
        environment_from_values("feature", tmp_path, values)
    assert variable in str(excinfo.value)
    assert legacy in str(excinfo.value)
    assert "secret" not in str(excinfo.value)


def test_the_winter_runner_port_fences_the_runner_url(tmp_path: Path, values: dict[str, str]) -> None:
    values["WR_PORT"] = "12347"
    environment_from_values("feature", tmp_path, values).validate_runner_url("http://127.0.0.1:12347")
