# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Ordered schema migrations. Task 4.4 adds the runner; 4.3 only defines 0001."""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from pixie_runtime.migrations import v0001_initial


@dataclass(frozen=True)
class Migration:
    version: int
    name: str
    sql: str

    @property
    def checksum(self) -> str:
        return hashlib.sha256(self.sql.encode("utf-8")).hexdigest()


MIGRATIONS: tuple[Migration, ...] = (Migration(1, v0001_initial.NAME, v0001_initial.SQL),)
LATEST_VERSION = MIGRATIONS[-1].version
