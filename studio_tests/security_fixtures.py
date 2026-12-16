"""Explicit trusted test enrollment; never installed in the application package.

Legacy functional tests used the now-removed anonymous-to-author bootstrap.
These helpers declare their authenticated test identity instead. Authentication
boundary regressions always use the real unauthenticated TestClient.
"""

from contextlib import contextmanager

from fastapi.testclient import TestClient
from workflow_studio_sdk import Client
from workflow_studio_server.runtime import Studio


def enroll_test_principal(transport, subject="author", team="lab"):
    token, _ = transport.app.state.sessions.mint(team, subject)
    transport.cookies.set("studio_session", token)


@contextmanager
def fixture_client(client, subject):
    """A separately enrolled identity, never a permission added to the author."""
    original = client.transport
    while not hasattr(original, "app"):
        original = getattr(original, "upstream_browser", getattr(original, "transport", None))
        if original is None:
            raise TypeError("Fixture enrollment requires an in-process TestClient")
    with TestClient(original.app) as transport:
        session = next(
            r for r in original.app.state.sessions.records.values() if r["csrf"] == client.csrf
        )
        enroll_test_principal(transport, subject, session["team"])
        yield Client(transport)


def approve_fixture(target, *args, **kwargs):
    if isinstance(target, Studio):
        return target.approve(*args, **kwargs, actor="approver")
    if not hasattr(target.transport, "app"):
        return target.approve(*args, **kwargs)
    with fixture_client(target, "approver") as approver:
        return approver.approve(*args, **kwargs)


def activate_fixture(target, release):
    with fixture_client(target, "publisher") as activator:
        activator.activate(release["id"])
    return release


def publish_active(target, *args, **kwargs):
    release = target.publish(*args, **kwargs)
    if isinstance(target, Studio):
        from workflow_studio_server import governance

        if governance.state(target, args[0], release["id"])["status"] != "active":
            target.activate(args[0], release["id"], actor="publisher")
    elif hasattr(target.transport, "app"):
        activate_fixture(target, release)
    return release


def install_fixture(installer, client, *args, **kwargs):
    with (
        fixture_client(client, "approver") as approver,
        fixture_client(client, "publisher") as activator,
    ):
        return installer(client, *args, approver=approver, activator=activator, **kwargs)
