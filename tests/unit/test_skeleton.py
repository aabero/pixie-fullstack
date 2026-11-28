# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
from datetime import timedelta

from pixie_runtime.clock import Clock, SystemClock
from pixie_runtime.cli import main


class FakeClock(Clock):
    def __init__(self, start):
        self._now = start
        self._mono = 0.0

    def now(self):
        return self._now

    def monotonic(self):
        return self._mono

    def advance(self, seconds):
        self._now += timedelta(seconds=seconds)
        self._mono += seconds


def test_system_clock_is_timezone_aware():
    assert SystemClock().now().tzinfo is not None


def test_fake_clock_advances_without_sleeping():
    clock = FakeClock(SystemClock().now())
    start = clock.now()
    clock.advance(5)
    assert clock.now() - start == timedelta(seconds=5)
    assert clock.monotonic() == 5.0


def test_cli_version(capsys):
    assert main(["--version"]) == 0
    assert capsys.readouterr().out.startswith("pixie ")
