# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
.PHONY: test
# Smoke tests (tests/smoke) are excluded: they may need the real backend.
test:
	uv run pytest tests/unit tests/property tests/integration
