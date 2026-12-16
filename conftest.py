"""Every test in the repository runs under one guard and one synthetic row-signing key.

The guard forbids sockets, name look-ups and child processes. It lives here, in the root
conftest, which pytest loads before any test beneath it, so the studio's, the fixture's and
the Finance desk's tests are guarded whatever is collected first. The key is never sourced
from workstation credentials.
"""

import os
import secrets
import socket
import sys

import pytest

pytest_plugins = ["pytester"]


# Install before test modules import application code. This guards collection as well
# as execution, and keeps a caught attempt visible to the session's final assertion.
os.environ["LANGSMITH_TRACING"] = "false"
os.environ["LANGCHAIN_TRACING_V2"] = "false"
_ATTEMPTS = []
_ACTIVE_ATTEMPTS = None
_SOCKET = socket.socket
# urllib3 otherwise probes IPv6 loopback during import. This harness has no IP
# transport, so advertise that fact before imports without allowing its probe.
socket.has_ipv6 = False


def _denied(*args, **kwargs):
    _record_denial("socket_or_DNS")


def _record_denial(event):
    _ATTEMPTS.append(event)
    if _ACTIVE_ATTEMPTS is not None:
        _ACTIVE_ATTEMPTS.append(event)
    raise AssertionError(f"Synthetic tests forbid outbound access or child processes: {event}")


def _audit(event, arguments):
    # The audit hook also catches preexisting references to original socket APIs.
    if event == "socket.__new__" and arguments[1] in (socket.AF_INET, socket.AF_INET6):
        _record_denial(event)
    if event in {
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
        _record_denial(event)


sys.addaudithook(_audit)


class _LocalSocket(_SOCKET):
    def __init__(self, family=socket.AF_INET, *args, **kwargs):
        if family in (socket.AF_INET, socket.AF_INET6):
            _denied()
        super().__init__(family, *args, **kwargs)


socket.socket = _LocalSocket
for _name in (
    "getaddrinfo",
    "gethostbyname",
    "gethostbyname_ex",
    "gethostbyaddr",
    "getnameinfo",
    "create_connection",
):
    setattr(socket, _name, _denied)
for _name in ("connect", "connect_ex", "sendto", "sendmsg", "bind", "listen"):
    if hasattr(_SOCKET, _name):
        setattr(_LocalSocket, _name, _denied)


@pytest.fixture(scope="session", autouse=True)
def _assert_session_network_silence():
    yield
    assert not _ATTEMPTS, "A network attempt occurred during collection or execution"


@pytest.fixture(autouse=True)
def forbid_network():
    global _ACTIVE_ATTEMPTS
    attempts = []
    _ACTIVE_ATTEMPTS = attempts
    yield attempts
    _ACTIVE_ATTEMPTS = None
    assert not attempts, f"A forbidden attempt occurred, even if caught: {attempts}"


@pytest.fixture(autouse=True)
def synthetic_store_mac_key(monkeypatch):
    monkeypatch.setenv("STUDIO_STORE_MAC_KEY", secrets.token_hex(32))
    monkeypatch.delenv("STUDIO_STORE_MAC_KEY_FILE", raising=False)
