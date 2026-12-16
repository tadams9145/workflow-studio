"""Observable guard used by local developer rehearsals, never an OS sandbox."""

import os
import socket
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any


def _install_guard(active: Callable[[], bool]) -> list[str]:
    os.environ["LANGSMITH_TRACING"] = "false"
    os.environ["LANGCHAIN_TRACING_V2"] = "false"
    socket.has_ipv6 = False
    attempts: list[str] = []

    def audit(event: str, arguments: tuple[Any, ...]) -> None:
        if not active():
            return
        if (
            event == "socket.__new__" and arguments[1] in (socket.AF_INET, socket.AF_INET6)
        ) or event in {
            "socket.connect",
            "socket.bind",
            "socket.sendto",
            "socket.getaddrinfo",
            "socket.gethostbyname",
            "socket.gethostbyaddr",
            "socket.getnameinfo",
            "subprocess.Popen",
            "os.system",
            "os.exec",
            "os.posix_spawn",
            "os.fork",
            "os.forkpty",
        }:
            attempts.append(event)
            raise RuntimeError("Offline rehearsal forbids network and process access.")

    sys.addaudithook(audit)
    return attempts


def install_guard() -> list[str]:
    return _install_guard(lambda: True)


@contextmanager
def offline_guard() -> Iterator[list[str]]:
    active = True
    previous_ipv6 = socket.has_ipv6
    tracing_keys = ("LANGSMITH_TRACING", "LANGCHAIN_TRACING_V2")
    previous_tracing = {key: os.environ.get(key) for key in tracing_keys}
    attempts = _install_guard(lambda: active)
    try:
        yield attempts
    finally:
        active = False
        socket.has_ipv6 = previous_ipv6
        for key, value in previous_tracing.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
