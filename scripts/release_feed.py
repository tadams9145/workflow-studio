"""Publish signed archives to one Azure Artifacts feed, safely across job retries.

Only the release job uses this module's authenticated paths. Twine and npm keep
their own task-provided authentication. No package-manager output or address is
included in evidence, and a failed lookup cannot count as a successful upload.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from html.parser import HTMLParser
from importlib import import_module
from pathlib import Path
from typing import Any
from urllib.parse import urldefrag, urljoin


@dataclass(frozen=True)
class Feed:
    alias: str
    registry: str
    python: str

    @classmethod
    def checked(cls, collection: str, feed: str, registry: str) -> Feed:
        org = re.fullmatch(r"https://dev\.azure\.com/([A-Za-z0-9-]+)/?", collection)
        component = r"[a-zA-Z0-9][a-zA-Z0-9._-]*"
        if not org or not re.fullmatch(rf"(?:{component}/)?{component}", feed):
            raise ValueError("Expected an Azure DevOps organization and private feed name.")
        project, slash, name = feed.rpartition("/")
        if name.lower() in {"pypi", "testpypi"}:
            raise ValueError("A public Twine repository alias cannot name the private feed.")
        base = f"https://pkgs.dev.azure.com/{org[1]}/{project}{slash}_packaging/{name}/"
        if registry != base + "npm/registry/":
            raise ValueError("The npm registry must be the organization's exact private feed.")
        return cls(name, registry, base + "pypi/")

    @classmethod
    def configured(cls) -> Feed:
        return cls.checked(
            os.environ.get("SYSTEM_COLLECTIONURI", ""),
            os.environ.get("STUDIO_PACKAGE_FEED", ""),
            os.environ.get("NPM_FEED_URL", ""),
        )

    def fingerprint(self) -> str:
        # Bind the organization, project (when present), feed and each endpoint
        # without writing environment identifiers into a portable artifact.
        return hashlib.sha256(
            json.dumps([self.alias, self.python + "upload/", self.registry]).encode()
        ).hexdigest()


def _twine_settings(repository_name: str, config_file: str) -> Any:
    # Let the upload client's own parser select the repository. The Twine
    # installation is needed only in the agent's authenticated package step.
    try:
        return import_module("twine.settings").Settings(
            non_interactive=True, repository_name=repository_name, config_file=config_file
        )
    except Exception:
        raise ValueError("Twine did not select the configured feed.") from None


class _Links(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.links: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a" and (href := dict(attrs).get("href")):
            self.links.append(href)


def _read_wheel(session: Any, feed: Feed, name: str, size: int) -> str | None:
    """Use the private Simple Repository API. An absent version and a failed GET differ."""
    project = name.partition("-")[0].replace("_", "-")
    index = feed.python + f"simple/{project}/"
    try:
        with closing(session.get(index, stream=True, timeout=60, allow_redirects=False)) as page:
            if page.status_code == 404:
                return None
            if page.status_code != 200:
                raise ValueError
            html = bytearray()
            for chunk in page.iter_content(65536):
                html.extend(chunk)
                if len(html) > 4 * 1024 * 1024:
                    raise ValueError
        parser = _Links()
        parser.feed(html.decode())
        parser.close()
        if not parser.links:
            raise ValueError
        links = [urldefrag(urljoin(index, href)).url for href in parser.links]
        matches = [url for url in links if url.endswith("/" + name)]
        if not matches:
            return None
        if len(matches) != 1 or not matches[0].startswith(feed.python + "download/"):
            raise ValueError
        # Artifact downloads can redirect to Azure blob storage. Twine's
        # requests session strips authorization on a cross-host redirect.
        with closing(session.get(matches[0], stream=True, timeout=60)) as wheel:
            if wheel.status_code != 200:
                raise ValueError
            digest = hashlib.sha256()
            for chunk in wheel.iter_content(65536):
                size -= len(chunk)
                if size < 0:
                    raise ValueError
                digest.update(chunk)
            return digest.hexdigest()
    except Exception:
        # Never include a package manager's response, credentials or download URL.
        raise ValueError("Could not verify the wheel on the private feed.") from None


class Publisher:
    def __init__(self, feed: Feed, work: Path) -> None:
        self.feed = feed
        self.work = work
        self.config = os.environ["PYPIRC_PATH"]
        user = Path(os.environ["NPM_CONFIG_USERCONFIG"])
        if user != Path(os.environ["FEED_DIR"]) / ".npmrc" or user.is_symlink():
            raise ValueError("Expected the job's isolated npm configuration.")
        # Do not inherit a contributor's environment or registry overrides.
        self.env = {
            "PATH": os.environ["PATH"],
            "HOME": str(work),
            "NPM_CONFIG_USERCONFIG": str(user),
            "NPM_CONFIG_GLOBALCONFIG": os.devnull,
            "NPM_CONFIG_CACHE": str(work / "cache"),
        }

    def _run(self, *args: str) -> subprocess.CompletedProcess[bytes]:
        return subprocess.run(
            list(args),
            cwd=self.work,
            env=self.env,
            timeout=180,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            stdin=subprocess.DEVNULL,
        )

    def endpoints(self) -> Any:
        settings = _twine_settings(self.feed.alias, self.config)
        selected = settings.repository_config.get("repository")
        expected = self.feed.python + "upload"
        if selected not in (expected, expected + "/"):
            raise ValueError("Twine selected a different upload endpoint.")
        for key in ("registry", "@workflow-studio:registry"):
            result = self._run("npm", "config", "get", key)
            if result.returncode or result.stdout.strip() != self.feed.registry.encode():
                raise ValueError("npm selected a different registry.")
        return settings

    def _read_client(self, name: str, version: str) -> str | None:
        # Only a version metadata lookup can establish absence. A listed
        # version's tarball can be temporarily unavailable, including a 404.
        with tempfile.TemporaryDirectory(dir=self.work) as tmp:
            spec = f"@workflow-studio/client@{version}"
            options = (
                "--registry",
                self.feed.registry,
                "--json",
                "--ignore-scripts",
                "--cache",
                str(Path(tmp) / "cache"),
                "--fetch-retries=0",
            )
            result = self._run("npm", "view", spec, "version", *options)
            if result.returncode:
                try:
                    missing = json.loads(result.stdout)["error"]["code"] in ("E404", "ETARGET")
                except (KeyError, TypeError, ValueError):
                    missing = False
                if missing:
                    return None
                raise ValueError("Could not look up the client on the private feed.")
            try:
                if json.loads(result.stdout) != version:
                    raise ValueError
            except ValueError:
                raise ValueError(
                    "Could not confirm the client version on the private feed."
                ) from None
            result = self._run("npm", "pack", spec, *options, "--pack-destination", tmp)
            path = Path(tmp) / name
            if result.returncode or path.is_symlink() or not path.is_file():
                raise ValueError("The private feed did not return the expected client tarball.")
            with path.open("rb") as handle:
                return hashlib.file_digest(handle, "sha256").hexdigest()

    def upload(self, path: Path) -> None:
        self.endpoints()
        if path.suffix == ".whl":
            result = self._run(
                sys.executable,
                "-m",
                "twine",
                "upload",
                "--non-interactive",
                "--repository",
                self.feed.alias,
                "--config-file",
                self.config,
                str(path),
            )
        else:
            result = self._run(
                "npm",
                "publish",
                str(path),
                "--registry",
                self.feed.registry,
                "--ignore-scripts",
                "--access",
                "restricted",
            )
        if result.returncode:
            raise ValueError("Publication was not confirmed. Retry this job to check the feed.")

    def run(
        self,
        paths: tuple[Path, Path, Path],
        version: str,
        signed: dict[str, str],
        verify: Callable[[], None],
    ) -> None:
        with closing(self.endpoints().create_repository()) as repository:

            def present(path: Path) -> bool:
                actual = (
                    self._read_client(path.name, version)
                    if path.suffix == ".tgz"
                    else _read_wheel(repository.session, self.feed, path.name, path.stat().st_size)
                )
                if actual is not None and actual != signed[path.name]:
                    raise ValueError("The private feed holds different bytes for this version.")
                return actual is not None

            # Check the whole set before writing. A prior job can have stopped
            # between any two packages or lost the final acknowledgement.
            missing = [path for path in paths if not present(path)]
            for path in missing:
                verify()
                self.upload(path)
                if not present(path):
                    raise ValueError("A new package is not visible yet. Retry the job.")
            verify()
            if not all(present(path) for path in paths):
                raise ValueError("The private feed has not confirmed all three signed packages.")
