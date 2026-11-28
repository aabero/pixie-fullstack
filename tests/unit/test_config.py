# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Configuration, paths and secrets loading (task 4.2; Requirements 2.11, 3.15, 9.11, 15.x)."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

import pixie_runtime
from pixie_runtime.config import (
    ConfigError,
    MissingSecretError,
    load_config,
    load_secrets,
)
from pixie_runtime.paths import RuntimePaths, resolve_home

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "config" / "pixie.example.toml"


def _paths(tmp_path: Path) -> RuntimePaths:
    return RuntimePaths(tmp_path / "home")


def _write(paths: RuntimePaths, text: str) -> None:
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.config_file.write_text(text)


def test_home_from_pixie_home_env(tmp_path: Path) -> None:
    assert resolve_home({"PIXIE_HOME": str(tmp_path / "x")}) == tmp_path / "x"


def test_home_default_is_dot_pixie_under_user_home(tmp_path: Path) -> None:
    assert resolve_home({}, user_home=tmp_path) == tmp_path / ".pixie"
    assert resolve_home({"PIXIE_HOME": "  "}, user_home=tmp_path) == tmp_path / ".pixie"


def test_layout_matches_design(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    assert p.config_file == p.home / "config" / "pixie.toml"
    assert p.secrets_file == p.home / "config" / "secrets.toml"
    assert p.store_file == p.home / "state" / "pixie.db"
    assert p.socket_file == p.home / "run" / "runtime.sock"
    assert p.default_codex_home == p.home / "codex"
    assert p.results_location("t1") == p.home / "results" / "t1"
    with pytest.raises(ValueError):
        p.results_location("../escape")


def test_missing_file_gives_defaults_with_model_unset(tmp_path: Path) -> None:
    cfg = load_config(_paths(tmp_path))
    assert cfg.model is None and cfg.reasoning_effort is None
    assert cfg.vault_path is None
    assert cfg.codex_interface == "app_server"
    assert cfg.codex_home == cfg.paths.default_codex_home
    assert cfg.get("worker", "timeout_seconds") == 300


def test_example_config_loads_and_keeps_model_keys_commented(tmp_path: Path) -> None:
    text = EXAMPLE.read_text()
    assert re.search(r"^# model = ", text, re.M) and re.search(r"^# reasoning_effort = ", text, re.M)
    assert not re.search(r"^\s*(model|reasoning_effort)\s*=", text, re.M)
    p = _paths(tmp_path)
    _write(p, text)
    cfg = load_config(p)
    assert cfg.model is None and cfg.reasoning_effort is None
    assert cfg.vault_path == Path("/path/to/your/vault")


def test_vault_path_single_entry_expands_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    p = _paths(tmp_path)
    _write(p, '[paths]\nvault = "~/vault"\n')
    assert load_config(p).vault_path == tmp_path / "vault"


@pytest.mark.parametrize(
    ("toml", "key"),
    [
        ("bogus = 1\n", "bogus"),
        ("[worker]\nnope = 1\n", "worker.nope"),
        ("[nosuch]\na = 1\n", "nosuch"),
        ("[worker]\ntimeout_seconds = 0\n", "worker.timeout_seconds"),
        ("[worker]\ntimeout_seconds = 3601\n", "worker.timeout_seconds"),
        ("[worker]\nmax_retries = 11\n", "worker.max_retries"),
        ("[worker]\nmax_retries = true\n", "worker.max_retries"),
        ("[worker]\nheartbeat_seconds = 60\n", "worker.heartbeat_seconds"),
        ("[schedules]\nproposal_ttl_minutes = 1441\n", "schedules.proposal_ttl_minutes"),
        ("[codex]\ninterface = 'carrier-pigeon'\n", "codex.interface"),
        ("[codex]\nexecutable = 'codex'\n", "codex.executable"),
        ("[codex]\nmodel = ''\n", "codex.model"),
        ("[paths]\nvault = 'relative/dir'\n", "paths.vault"),
        ("[runtime]\ndefault_timezone = 'Not/AZone'\n", "runtime.default_timezone"),
        ("[scheduler]\nmissed_policy_default = 'later'\n", "scheduler.missed_policy_default"),
        ("config_version = 2\n", "config_version"),
    ],
)
def test_invalid_config_names_the_key(tmp_path: Path, toml: str, key: str) -> None:
    p = _paths(tmp_path)
    _write(p, toml)
    with pytest.raises(ConfigError) as err:
        load_config(p)
    assert err.value.key == key
    assert key in str(err.value)


def test_invalid_toml_reports_location_not_content(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    _write(p, "[worker\nSECRET-LOOKING-TEXT\n")
    with pytest.raises(ConfigError) as err:
        load_config(p)
    assert "SECRET-LOOKING-TEXT" not in str(err.value)


def test_configured_model_and_effort_are_passed_through(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    _write(p, '[codex]\nmodel = "placeholder-model"\nreasoning_effort = "placeholder-effort"\n')
    cfg = load_config(p)
    assert (cfg.model, cfg.reasoning_effort) == ("placeholder-model", "placeholder-effort")


def test_source_contains_no_model_identifier() -> None:
    src = Path(pixie_runtime.__file__).parent
    pattern = re.compile(r"\b(gpt-[\w.-]+|o[1-9]-(mini|pro)|codex-(mini|max)[\w.-]*|claude-[\w.-]+)", re.I)
    hits = [f.name for f in src.rglob("*.py") if pattern.search(f.read_text())]
    assert hits == []


def test_secrets_loader_never_exposes_values_in_errors_or_repr(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    p.config_dir.mkdir(parents=True)
    p.secrets_file.write_text('api_token = "placeholder-secret-value"\n')
    secrets = load_secrets(p)
    assert secrets.keys() == ("api_token",)
    assert secrets.require("api_token") == "placeholder-secret-value"
    assert "placeholder-secret-value" not in repr(secrets)
    assert "placeholder-secret-value" not in str(secrets)
    with pytest.raises(MissingSecretError) as err:
        secrets.require("other_key")
    assert "other_key" in str(err.value)


def test_secrets_bad_file_errors_do_not_leak(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    p.config_dir.mkdir(parents=True)
    p.secrets_file.write_text('token = "placeholder-secret-value" garbage\n')
    with pytest.raises(ConfigError) as err:
        load_secrets(p)
    assert "placeholder-secret-value" not in str(err.value)
    p.secrets_file.write_text("count = 5\n")
    with pytest.raises(ConfigError) as err2:
        load_secrets(p)
    assert err2.value.key == "secrets.count"


def test_missing_secrets_file_is_empty_and_require_fails_by_key(tmp_path: Path) -> None:
    secrets = load_secrets(_paths(tmp_path))
    assert secrets.keys() == ()
    with pytest.raises(MissingSecretError):
        secrets.require("api_token")
