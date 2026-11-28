# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Load and validate `pixie.toml` and the secrets file (design: Configuration).

Validation rejects unknown keys and out-of-range values with an error naming the key
(Requirement 2.11). Error messages never include configuration values, and the secrets
loader never exposes a secret value in an error or a repr (Requirement 15.6).
"""

from __future__ import annotations

import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pixie_runtime.paths import RuntimePaths

CONFIG_VERSION = 1

# Value of `codex.interface`, from docs/spike-p0-01-report.md (D2) and the Operator decision
# recorded in docs/dev-log.md (task 3.1 follow-up): direct app-server JSON-RPC client.
DEFAULT_CODEX_INTERFACE = "app_server"
CODEX_INTERFACES = ("sdk", "app_server", "exec")
LOG_LEVELS = ("debug", "info", "warning", "error")
MISSED_POLICIES = ("skip", "catch_up")


class ConfigError(Exception):
    """Invalid configuration. `key` is the dotted key (or file) at fault; never a value."""

    def __init__(self, key: str, problem: str) -> None:
        self.key = key
        self.problem = problem
        super().__init__(f"configuration error at '{key}': {problem}")


class MissingSecretError(Exception):
    """A required credential key is absent. Carries the key name only."""

    def __init__(self, key: str) -> None:
        self.key = key
        super().__init__(f"required credential '{key}' is missing from the secrets file")


# ---------------------------------------------------------------- field specs

Check = Callable[[str, Any], Any]


def _int_range(lo: int, hi: int | None = None) -> Check:
    def check(key: str, value: Any) -> int:
        if isinstance(value, bool) or not isinstance(value, int):
            raise ConfigError(key, "must be an integer")
        if value < lo or (hi is not None and value > hi):
            bound = f"at least {lo}" if hi is None else f"between {lo} and {hi}"
            raise ConfigError(key, f"must be {bound}")
        return value

    return check


def _boolean(key: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise ConfigError(key, "must be true or false")
    return value


def _text(key: str, value: Any) -> str:
    if not isinstance(value, str):
        raise ConfigError(key, "must be a string")
    return value


def _nonempty_text(key: str, value: Any) -> str:
    if not isinstance(_text(key, value), str) or not value.strip():
        raise ConfigError(key, "must not be empty")
    return value


def _one_of(*allowed: str) -> Check:
    def check(key: str, value: Any) -> str:
        if not isinstance(value, str) or value not in allowed:
            raise ConfigError(key, "must be one of: " + ", ".join(allowed))
        return value

    return check


def _text_list(key: str, value: Any) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ConfigError(key, "must be a list of strings")
    return list(value)


def _timezone(key: str, value: Any) -> str:
    _nonempty_text(key, value)
    try:
        ZoneInfo(value)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ConfigError(key, "is not a known IANA time zone") from None
    return value


def _path_or_empty(key: str, value: Any) -> str:
    """A path as text; empty means unset. `~` is expanded later, the result must be absolute."""
    _text(key, value)
    if value and not Path(value).expanduser().is_absolute():
        raise ConfigError(key, "must be an absolute path (or empty)")
    return value


def _path_list(key: str, value: Any) -> list[str]:
    items = _text_list(key, value)
    for item in items:
        if not item or not Path(item).expanduser().is_absolute():
            raise ConfigError(key, "every entry must be an absolute path")
    return items


def _executable(key: str, value: Any) -> str:
    _text(key, value)
    if value and not Path(value).is_absolute():  # Requirement 9.11: never found through PATH
        raise ConfigError(key, "must be an absolute path (or empty)")
    return value


@dataclass(frozen=True)
class _Field:
    default: Any
    check: Check
    optional: bool = False  # True: key may be absent and then stays None


_SCHEMA: dict[str, dict[str, _Field]] = {
    "runtime": {
        "default_timezone": _Field("America/Montevideo", _timezone),
        "log_level": _Field("info", _one_of(*LOG_LEVELS)),
    },
    "paths": {
        "vault": _Field("", _path_or_empty),
        "agent_instructions": _Field("", _path_or_empty),
    },
    "projects": {
        "default": _Field("", _path_or_empty),
        "allowed_roots": _Field([], _path_list),
    },
    "codex": {
        "executable": _Field("", _executable),
        "interface": _Field(DEFAULT_CODEX_INTERFACE, _one_of(*CODEX_INTERFACES)),
        "home": _Field("", _path_or_empty),
        # Unset by default: the Codex integration's own default applies (Requirement 2.11).
        "model": _Field(None, _nonempty_text, optional=True),
        "reasoning_effort": _Field(None, _nonempty_text, optional=True),
    },
    "worker": {
        "lease_seconds": _Field(60, _int_range(1)),
        "heartbeat_seconds": _Field(15, _int_range(1)),
        "timeout_seconds": _Field(300, _int_range(1, 3600)),
        "max_retries": _Field(3, _int_range(0, 10)),
        "backoff_min_seconds": _Field(2, _int_range(0)),
        "backoff_max_seconds": _Field(60, _int_range(0)),
    },
    "scheduler": {
        "missed_policy_default": _Field("skip", _one_of(*MISSED_POLICIES)),
    },
    "schedules": {
        "proposal_ttl_minutes": _Field(30, _int_range(1, 1440)),
    },
    "chat": {
        "max_concurrent_turns": _Field(1, _int_range(1)),
        "context_messages": _Field(12, _int_range(1)),
    },
    "vault": {
        "index_file": _Field("VAULT-INDEX.md", _nonempty_text),
        "preferences_heading": _Field("My Preferences for Working with AI", _nonempty_text),
        "protected_headings": _Field(
            ["Who I Am", "My Preferences for Working with AI", "Vault Rules for AI"], _text_list
        ),
        "write_timeout_seconds": _Field(60, _int_range(1)),
    },
    "permissions": {
        "results_max_file_bytes": _Field(10485760, _int_range(1)),
        "results_max_files": _Field(100, _int_range(1)),
    },
    "notifications": {
        "enabled": _Field(True, _boolean),
    },
}


# ---------------------------------------------------------------- config object


@dataclass(frozen=True)
class Config:
    """Validated configuration. `values[section][key]` holds every key (None when unset)."""

    paths: RuntimePaths
    values: Mapping[str, Mapping[str, Any]]
    config_version: int = CONFIG_VERSION

    def get(self, section: str, key: str) -> Any:
        return self.values[section][key]

    @property
    def vault_path(self) -> Path | None:
        """The single authoritative Vault path (3.15). Every consumer derives it from here."""
        return _opt_path(self.values["paths"]["vault"])

    @property
    def agent_instructions_path(self) -> Path:
        return _opt_path(self.values["paths"]["agent_instructions"]) or (
            self.paths.default_agent_instructions
        )

    @property
    def codex_home(self) -> Path:
        return _opt_path(self.values["codex"]["home"]) or self.paths.default_codex_home

    @property
    def codex_executable(self) -> Path | None:
        return _opt_path(self.values["codex"]["executable"])

    @property
    def codex_interface(self) -> str:
        return self.values["codex"]["interface"]

    @property
    def model(self) -> str | None:
        return self.values["codex"]["model"]

    @property
    def reasoning_effort(self) -> str | None:
        return self.values["codex"]["reasoning_effort"]

    @property
    def project_default(self) -> Path | None:
        return _opt_path(self.values["projects"]["default"])

    @property
    def allowed_roots(self) -> tuple[Path, ...]:
        return tuple(Path(p).expanduser() for p in self.values["projects"]["allowed_roots"])


def _opt_path(raw: str | None) -> Path | None:
    return Path(raw).expanduser() if raw else None


def validate_config(raw: Mapping[str, Any], paths: RuntimePaths) -> Config:
    """Validate a parsed TOML mapping. Raises ConfigError naming the first offending key."""
    version = raw.get("config_version", CONFIG_VERSION)
    if isinstance(version, bool) or not isinstance(version, int) or version != CONFIG_VERSION:
        raise ConfigError("config_version", f"must be {CONFIG_VERSION}")

    for name in raw:
        if name != "config_version" and name not in _SCHEMA:
            raise ConfigError(name, "unknown key")

    values: dict[str, dict[str, Any]] = {}
    for section, fields in _SCHEMA.items():
        table = raw.get(section, {})
        if not isinstance(table, dict):
            raise ConfigError(section, "must be a table")
        for name in table:
            if name not in fields:
                raise ConfigError(f"{section}.{name}", "unknown key")
        values[section] = {}
        for name, spec in fields.items():
            key = f"{section}.{name}"
            if name in table:
                values[section][name] = spec.check(key, table[name])
            else:
                values[section][name] = spec.default if not isinstance(spec.default, list) else list(spec.default)

    worker = values["worker"]
    if worker["heartbeat_seconds"] >= worker["lease_seconds"]:
        raise ConfigError("worker.heartbeat_seconds", "must be less than worker.lease_seconds")
    if worker["backoff_min_seconds"] > worker["backoff_max_seconds"]:
        raise ConfigError(
            "worker.backoff_min_seconds", "must not exceed worker.backoff_max_seconds"
        )
    return Config(paths=paths, values=values)


def load_config(paths: RuntimePaths | None = None, file: Path | None = None) -> Config:
    """Read `<home>/config/pixie.toml` (or `file`). A missing file yields the defaults."""
    paths = paths or RuntimePaths.resolve()
    target = file or paths.config_file
    try:
        data = target.read_bytes()
    except FileNotFoundError:
        return validate_config({}, paths)
    except OSError as exc:
        raise ConfigError(str(target), f"cannot be read ({exc.strerror})") from None
    try:
        raw = tomllib.loads(data.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(str(target), f"is not valid TOML ({_toml_location(exc)})") from None
    return validate_config(raw, paths)


def _toml_location(exc: Exception) -> str:
    # tomllib messages carry only a reason and a position; drop anything else to be safe.
    text = str(exc)
    at = text.rfind("(at ")
    return text[at + 1 : -1] if at != -1 and text.endswith(")") else "syntax error"


# ---------------------------------------------------------------- secrets


@dataclass(frozen=True)
class Secrets:
    """Credential values keyed by name. Values are reachable only through `value()`/`require()`."""

    _values: Mapping[str, str] = field(repr=False, default_factory=dict)

    def __repr__(self) -> str:
        return f"Secrets(keys={sorted(self._values)})"

    __str__ = __repr__

    def keys(self) -> tuple[str, ...]:
        return tuple(sorted(self._values))

    def require(self, key: str) -> str:
        """Return the value for `key`, or raise MissingSecretError naming only the key."""
        value = self._values.get(key)
        if not value:
            raise MissingSecretError(key)
        return value

    def values_for_redaction(self) -> tuple[tuple[str, str], ...]:
        """(key, value) pairs for the Redactor. Callers must not log or display the result."""
        return tuple((k, v) for k, v in sorted(self._values.items()) if v)


def load_secrets(paths: RuntimePaths | None = None, file: Path | None = None) -> Secrets:
    """Read the secrets file: a flat table of `name = "value"` strings.

    A missing file gives an empty Secrets (use `require` to refuse a dependent operation).
    Errors name the file or the key, never a value (Requirement 15.6).
    """
    paths = paths or RuntimePaths.resolve()
    target = file or paths.secrets_file
    try:
        data = target.read_bytes()
    except FileNotFoundError:
        return Secrets({})
    except OSError as exc:
        raise ConfigError(str(target), f"cannot be read ({exc.strerror})") from None
    try:
        raw = tomllib.loads(data.decode("utf-8"))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError):
        # The decode error text can quote nothing sensitive, but it is dropped anyway.
        raise ConfigError(str(target), "is not valid TOML") from None
    out: dict[str, str] = {}
    for name, value in raw.items():
        if not isinstance(value, str):
            raise ConfigError(f"secrets.{name}", "must be a string")
        out[name] = value
    return Secrets(out)
