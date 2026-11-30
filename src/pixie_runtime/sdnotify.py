# SPDX-License-Identifier: AGPL-3.0-or-later
# Copyright (c) 2026 Pixie project contributors
"""Minimal systemd notification client (sd_notify) without third-party dependencies."""

from __future__ import annotations

import os
import socket
from collections.abc import Mapping

ENV_NOTIFY_SOCKET = "NOTIFY_SOCKET"
READY = "READY=1"
STOPPING = "STOPPING=1"


def notify(message: str, env: Mapping[str, str] | None = None) -> bool:
    """Send `message` to `$NOTIFY_SOCKET`. Returns False when unset or not deliverable.

    A leading `@` denotes an abstract socket. Failure to notify never raises: running
    outside systemd is a normal case.
    """
    env = os.environ if env is None else env
    address = env.get(ENV_NOTIFY_SOCKET, "")
    if not address:
        return False
    if address.startswith("@"):
        address = "\0" + address[1:]
    elif not address.startswith("/"):
        return False
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM | socket.SOCK_CLOEXEC) as sock:
            sock.connect(address)
            sock.sendall(message.encode("utf-8"))
    except OSError:
        return False
    return True


def notify_ready(env: Mapping[str, str] | None = None) -> bool:
    return notify(READY, env)


def notify_stopping(env: Mapping[str, str] | None = None) -> bool:
    return notify(STOPPING, env)
