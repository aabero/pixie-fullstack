# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Runtime_Home resolution and the fixed layout under it (design: Runtime_Home layout)."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

ENV_PIXIE_HOME = "PIXIE_HOME"
DEFAULT_HOME_NAME = ".pixie"


def resolve_home(env: Mapping[str, str] | None = None, user_home: Path | None = None) -> Path:
    """Return the absolute Runtime_Home: `PIXIE_HOME` if set and non-empty, else `~/.pixie`.

    The path is made absolute but symlinks are not resolved and nothing is created.
    """
    env = os.environ if env is None else env
    raw = env.get(ENV_PIXIE_HOME, "").strip()
    if raw:
        return Path(raw).expanduser().absolute()
    base = user_home if user_home is not None else Path.home()
    return (base / DEFAULT_HOME_NAME).absolute()


@dataclass(frozen=True)
class RuntimePaths:
    """Every fixed location under the Runtime_Home. Pure: creates nothing."""

    home: Path

    @classmethod
    def resolve(cls, env: Mapping[str, str] | None = None) -> RuntimePaths:
        return cls(resolve_home(env))

    @property
    def config_dir(self) -> Path:
        return self.home / "config"

    @property
    def config_file(self) -> Path:
        return self.config_dir / "pixie.toml"

    @property
    def secrets_file(self) -> Path:
        return self.config_dir / "secrets.toml"

    @property
    def state_dir(self) -> Path:
        return self.home / "state"

    @property
    def store_file(self) -> Path:
        return self.state_dir / "pixie.db"

    @property
    def run_dir(self) -> Path:
        return self.home / "run"

    @property
    def socket_file(self) -> Path:
        return self.run_dir / "runtime.sock"

    @property
    def lock_file(self) -> Path:
        return self.run_dir / "runtime.lock"

    @property
    def results_dir(self) -> Path:
        return self.home / "results"

    def results_location(self, task_id: str) -> Path:
        if not task_id or task_id in {".", ".."} or "/" in task_id or "\0" in task_id:
            raise ValueError("task_id is not a valid path component")
        return self.results_dir / task_id

    @property
    def default_agent_instructions(self) -> Path:
        return self.home / "agent" / "AGENTS.md"

    @property
    def default_codex_home(self) -> Path:
        return self.home / "codex"

    @property
    def backups_dir(self) -> Path:
        return self.home / "backups"

    @property
    def install_manifest(self) -> Path:
        return self.home / "install-manifest.json"

    @property
    def venv_dir(self) -> Path:
        return self.home / "venv"
