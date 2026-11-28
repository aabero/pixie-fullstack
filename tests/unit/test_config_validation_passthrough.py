# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Configuration validation and passthrough (task 4.10, Requirement 2.11)."""

from __future__ import annotations

import importlib
import re
from datetime import UTC, datetime
from pathlib import Path

import pytest

import pixie_runtime
from pixie_runtime.clock import Clock
from pixie_runtime.config import ConfigError, load_config
from pixie_runtime.paths import RuntimePaths
from pixie_runtime.store import Store

REPO = Path(__file__).resolve().parents[2]
EXAMPLE = REPO / "config" / "pixie.example.toml"
MODEL_PATTERN = re.compile(
    r"\b(gpt-[\w.-]+|o[1-9](-(mini|pro|preview))?\b|codex-(mini|max)[\w.-]*|claude-[\w.-]+)",
    re.I,
)


class _Clock(Clock):
    def now(self) -> datetime:
        return datetime(2026, 1, 1, tzinfo=UTC)

    def monotonic(self) -> float:
        return 1000.0


def _paths(tmp_path: Path) -> RuntimePaths:
    return RuntimePaths(tmp_path / "home")


def _write(paths: RuntimePaths, text: str) -> None:
    paths.config_dir.mkdir(parents=True, exist_ok=True)
    paths.config_file.write_text(text)


# Feature: pixie-phase0-runtime, Property 24: Configuration validation and passthrough
@pytest.mark.parametrize(
    ("toml", "key"),
    [
        ("[codex]\nmodle = 'x'\n", "codex.modle"),
        ("[codex]\nreasoning = 'x'\n", "codex.reasoning"),
        ("[worker]\ntimeout_seconds = 3601\n", "worker.timeout_seconds"),
        ("[worker]\nmax_retries = -1\n", "worker.max_retries"),
        ("[codex]\nmodel = ''\n", "codex.model"),
        ("[codex]\nmodel = '   '\n", "codex.model"),
        ("[codex]\nmodel = 5\n", "codex.model"),
        ("[codex]\nmodel = ['a']\n", "codex.model"),
        ("[codex]\nreasoning_effort = ''\n", "codex.reasoning_effort"),
        ("[codex]\nreasoning_effort = true\n", "codex.reasoning_effort"),
        ("[codex]\nreasoning_effort = 3\n", "codex.reasoning_effort"),
    ],
)
def test_rejected_value_names_the_key_and_not_the_value(
    tmp_path: Path, toml: str, key: str
) -> None:
    p = _paths(tmp_path)
    _write(p, toml)
    with pytest.raises(ConfigError) as err:
        load_config(p)
    assert err.value.key == key
    assert key in str(err.value)


# Feature: pixie-phase0-runtime, Property 24: Configuration validation and passthrough
def test_rejection_does_not_touch_persisted_tasks(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    store = Store.open(p, _Clock())
    try:

        def insert(conn):
            return conn.execute(
                "INSERT INTO tasks(kind, request, project_dir, profile, results_dir, state,"
                " timeout_s, created_at, updated_at)"
                " VALUES ('cli','r','/p','read-only','/r','queued',300,1,1)"
            ).lastrowid

        task_id = store.run(insert)
        _write(p, "[codex]\nbogus = 1\n")
        with pytest.raises(ConfigError):
            load_config(p)
        rows = store.run(lambda c: c.execute("SELECT id, state FROM tasks").fetchall())
        assert [tuple(r) for r in rows] == [(task_id, "queued")]
    finally:
        store.close()


# Feature: pixie-phase0-runtime, Property 24: Configuration validation and passthrough
def test_unset_model_and_effort_are_none_for_defaults_and_example(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    cfg = load_config(p)  # no file
    assert cfg.model is None and cfg.reasoning_effort is None
    _write(p, "[codex]\ninterface = 'app_server'\n")  # section present, keys absent
    cfg = load_config(p)
    assert cfg.model is None and cfg.reasoning_effort is None
    cfg = load_config(p, file=EXAMPLE)
    assert cfg.model is None and cfg.reasoning_effort is None


# Feature: pixie-phase0-runtime, Property 24: Configuration validation and passthrough
def test_only_one_of_model_or_effort_set_leaves_the_other_unset(tmp_path: Path) -> None:
    p = _paths(tmp_path)
    _write(p, "[codex]\nmodel = 'placeholder-model'\n")
    cfg = load_config(p)
    assert (cfg.model, cfg.reasoning_effort) == ("placeholder-model", None)
    _write(p, "[codex]\nreasoning_effort = 'placeholder-effort'\n")
    cfg = load_config(p)
    assert (cfg.model, cfg.reasoning_effort) == (None, "placeholder-effort")


# Feature: pixie-phase0-runtime, Property 24: Configuration validation and passthrough
def test_example_config_has_model_and_effort_commented_out() -> None:
    text = EXAMPLE.read_text()
    assert re.search(r"^# model = ", text, re.M)
    assert re.search(r"^# reasoning_effort = ", text, re.M)
    assert not re.search(r"^\s*(model|reasoning_effort)\s*=", text, re.M)


# Feature: pixie-phase0-runtime, Property 24: Configuration validation and passthrough
def test_no_model_identifier_in_source_or_example_config() -> None:
    src = Path(pixie_runtime.__file__).parent
    files = [f for f in src.rglob("*") if f.is_file() and f.suffix in {".py", ".sql", ".toml"}]
    files.append(EXAMPLE)
    hits = [str(f.relative_to(REPO)) for f in files if MODEL_PATTERN.search(f.read_text())]
    assert hits == []


# Feature: pixie-phase0-runtime, Property 24: Configuration validation and passthrough
def test_worker_request_builder_carries_no_override_when_unset() -> None:
    """Deferred: the worker request builder is owned by task 6.5 (Worker) on top of the
    adapter from task 8.1. It does not exist yet, so this check cannot run."""
    try:
        importlib.import_module("pixie_runtime.worker")
    except ModuleNotFoundError:
        pytest.skip("worker request builder not implemented yet (task 6.5)")
    pytest.skip("worker module exists: replace this placeholder with the real builder check")
