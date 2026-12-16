"""Manual Container Apps jobs. Run one execution at a time under the environment lock."""

import argparse
import os
import re
import sys
from collections.abc import Callable, Mapping

import httpx

from .key_rotation_job import SecretVersions
from .row_auth import KeyRing
from .store import entra, postgres
from .store import migrate as migrations

VAULT_AUDIENCE = "https://vault.azure.net"
_VERSION = re.compile(r"[0-9a-fA-F]{32}")


class Vault:
    """Only the named key ring. Never list a vault or print a response."""

    def __init__(self, env: Mapping[str, str], client: httpx.Client, acquire: Callable[[], str]):
        uri = env["STUDIO_KEY_RING_VAULT_URI"]
        name = env["STUDIO_KEY_RING_SECRET_NAME"]
        if not re.fullmatch(
            r"https://[a-zA-Z][a-zA-Z0-9-]{1,22}[a-zA-Z0-9]\.vault\.azure\.net/?", uri
        ):
            raise ValueError("Expected a public Azure Key Vault URI.")
        if not re.fullmatch("[a-zA-Z0-9-]{1,127}", name):
            raise ValueError("Expected a single secret name.")
        self.uri = uri.rstrip("/") + "/secrets/" + name
        self.client = client
        self.acquire = acquire

    def _request(self, value: str | None = None) -> tuple[str, str]:
        response = self.client.request(
            "GET" if value is None else "PUT",
            self.uri,
            params={"api-version": "2025-07-01"},
            headers={"Authorization": "Bearer " + self.acquire()},
            json=None if value is None else {"value": value},
            follow_redirects=False,
            timeout=15,
        )
        if response.status_code != 200:
            raise ValueError("The named secret is unavailable.")
        body = response.json()
        identifier = body["id"]
        version = identifier.removeprefix(self.uri + "/")
        if not _VERSION.fullmatch(version) or identifier != self.uri + "/" + version:
            raise ValueError("Unexpected secret version.")
        current = body["value"]
        if not isinstance(current, str) or not current.strip():
            raise ValueError("Missing key ring.")
        return version, current

    def read(self) -> tuple[str, str]:
        return self._request()

    def write(self, value: str, *, replacing: str) -> None:
        # Set Secret creates a version and has no atomic compare-and-swap. The
        # deployment environment must serialize all executions, including rotation.
        if self.read()[0] != replacing:
            raise ValueError("The key ring changed before the write.")
        version, returned = self._request(value)
        if version == replacing or returned != value or self.read() != (version, value):
            raise ValueError("Version not confirmed. Reconcile before retry.")


def update(vault: SecretVersions, expected: str | None) -> None:
    version, value = vault.read()
    if expected is None:
        if value != "uninitialized":
            KeyRing.load(value)  # A replay of bootstrap must not rotate an existing ring.
            return
        ring = KeyRing.initialize()
    else:
        if not _VERSION.fullmatch(expected) or version != expected:
            raise ValueError("Rotation needs the current version.")
        ring = KeyRing.load(value).rotated()
    vault.write(ring.document(), replacing=version)


def execute(action: str, env: Mapping[str, str], expected: str | None = None) -> None:
    client_id = env.get("AZURE_CLIENT_ID")
    if not client_id:
        raise ValueError("A job identity is required.")
    fetch = entra.platform_fetch(env, client_id=client_id)
    if not fetch:
        raise postgres.StoreUnavailable("Missing managed identity endpoint.")
    if action == "migrate":
        url = env["STUDIO_DATABASE_URL"]
        target = postgres.parse_url(url)
        from urllib.parse import urlsplit

        if (
            env.get("STUDIO_DATABASE_AUTH") != "entra"
            or not urlsplit(url).username
            or not target.user
        ):
            raise ValueError("Use the migration role and Entra authentication.")
        number = migrations.migrate(url, password=entra.DatabaseTokens(fetch))
        if number != postgres.SCHEMA_NUMBER:
            raise ValueError("Unexpected schema number.")
        return
    if action not in ("initialize", "rotate") or (action == "rotate") != bool(expected):
        raise ValueError("Only rotation takes an expected version.")
    with httpx.Client(trust_env=False) as client:
        update(Vault(env, client, entra.DatabaseTokens(fetch, audience=VAULT_AUDIENCE)), expected)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("migrate", "initialize", "rotate"))
    parser.add_argument("--expected-version")
    args = parser.parse_args(argv)
    if (args.action == "rotate") != bool(args.expected_version):
        parser.error("Use --expected-version only and always with rotate.")
    try:
        execute(args.action, os.environ, args.expected_version)
    except Exception:
        print(
            "Platform job failed. Check identity, configuration and operation state.",
            file=sys.stderr,
        )
        return 1
    print("Platform job completed.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
