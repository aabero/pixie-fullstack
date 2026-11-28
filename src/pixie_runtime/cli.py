# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Command line entry point. Subcommands arrive in later tasks."""

from __future__ import annotations

import sys
from collections.abc import Sequence

from pixie_runtime import __version__


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args == ["--version"]:
        print(f"pixie {__version__}")
        return 0
    print("pixie: no commands implemented yet", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
