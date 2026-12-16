"""Helpers for scripts/gate.sh: kept findings, counts, rehearsal types and the wheelhouse.

Every subcommand prints what it found and exits non-zero with a reason. Nothing here starts
a process or calls a network address except `wheelhouse`, which fetches a locked wheel that
is not already in its cache and checks it against the lock before keeping it.

The restricted paths (WK-10) never enter an archive, a staging folder, an image or the
evidence the gate keeps. The archive, staging and evidence commands run with the standard
library alone, on any Python from 3.9, so the launcher can use the host's interpreter.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
import re
import shutil
import stat
import sys
import tarfile
import urllib.request
import xml.etree.ElementTree as ElementTree
import zipfile
import zlib
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from ipaddress import IPv4Network
from pathlib import Path, PurePosixPath
from typing import IO, Any

ROOT = Path(__file__).resolve().parents[1]
BASELINE = ROOT / "scripts/gate_baseline.json"
SECTIONS = ("ruff-lint", "ruff-format", "mypy")
# Files that hold the customer environment's identifiers by the owner's decision (WK-10).
RESTRICTED_PATHS = ("source-of-truth/AZURE_INVENTORY.md",)
Findings = Counter[tuple[str, str]]


def _relative(name: str, root: Path) -> str:
    path = Path(name)
    if path.is_absolute():
        try:
            path = path.resolve().relative_to(root.resolve())
        except ValueError:
            path = path.relative_to(root)
    return PurePosixPath(*path.parts).as_posix()


def lint_findings(text: str, root: Path = ROOT) -> Findings:
    """Ruff's JSON output, kept by file and rule."""
    return Counter((_relative(row["filename"], root), row["code"]) for row in json.loads(text))


_FORMAT_LINES = (
    re.compile(r"^(?P<path>.+?):\d+:\d+: unformatted: "),
    re.compile(r"^Would reformat: (?P<path>.+)$"),
)


def format_findings(text: str, root: Path = ROOT) -> Findings:
    """Files `ruff format --check` would change, read from its concise or older output."""
    found: Findings = Counter()
    for line in text.splitlines():
        for pattern in _FORMAT_LINES:
            match = pattern.match(line.strip())
            if match:
                found[(_relative(match["path"], root), "format")] = 1
    return found


_MYPY_ERROR = re.compile(r"^(?P<path>[^:\s][^:]*):\d+(?::\d+)?: error: .*\[(?P<code>[a-z0-9-]+)\]$")


def mypy_findings(text: str, root: Path = ROOT) -> Findings:
    """mypy's errors, kept by file and error code. Notes and the summary are not findings."""
    found: Findings = Counter()
    for line in text.splitlines():
        if ": error: " not in line:
            continue
        match = _MYPY_ERROR.match(line.rstrip())
        if match is None:
            raise ValueError(f"unrecognised mypy error line: {line}")
        found[(_relative(match["path"], root), match["code"])] += 1
    return found


@dataclass(frozen=True)
class Comparison:
    grown: list[tuple[str, str, int, int]]
    shrunk: list[tuple[str, str, int, int]]

    @property
    def passed(self) -> bool:
        return not self.grown and not self.shrunk


def compare(current: Findings, baseline: Findings) -> Comparison:
    """Equal passes. More is a regression. Fewer passes only once the baseline is updated."""
    grown, shrunk = [], []
    for key in sorted(set(current) | set(baseline)):
        before, after = baseline.get(key, 0), current.get(key, 0)
        if after > before:
            grown.append((*key, before, after))
        elif after < before:
            shrunk.append((*key, before, after))
    return Comparison(grown, shrunk)


def _read_baseline(path: Path) -> dict[str, Any]:
    data: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    return data


def load_baseline(path: Path, section: str) -> Findings:
    rows = _read_baseline(path).get(section, [])
    return Counter({(row["file"], row["rule"]): int(row["count"]) for row in rows})


def update_baseline(path: Path, section: str, current: Findings) -> None:
    """Record fewer findings. A baseline may only shrink, so growth is refused."""
    result = compare(current, load_baseline(path, section))
    if result.grown:
        raise ValueError(f"{section}: a baseline may only shrink; it would grow: {result.grown}")
    data = _read_baseline(path)
    data[section] = [
        {"file": file, "rule": rule, "count": count}
        for (file, rule), count in sorted(current.items())
        if count
    ]
    path.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")


def tap_counts(text: str) -> dict[str, int]:
    """The summary node's test runner prints at the end of TAP output."""
    counts: dict[str, int] = {}
    for name in ("tests", "pass", "fail", "cancelled", "skipped", "todo"):
        values = re.findall(rf"^# {name} (\d+)$", text, re.M)
        if not values:
            raise ValueError(f"No '# {name}' line in the test runner's output")
        counts[name] = int(values[-1])
    return counts


def junit_counts(path: Path) -> dict[str, int]:
    root = ElementTree.parse(path).getroot()
    suites = [root] if root.tag == "testsuite" else root.findall("testsuite")
    total = Counter[str]()
    for suite in suites:
        for name in ("tests", "failures", "errors", "skipped"):
            total[name] += int(suite.get(name, "0"))
    return {
        "tests": total["tests"],
        "passed": total["tests"] - total["failures"] - total["errors"] - total["skipped"],
        "failed": total["failures"],
        "errors": total["errors"],
        "skipped": total["skipped"],
    }


def check_counts(
    name: str, counts: Mapping[str, int], floors: Mapping[str, Mapping[str, int]]
) -> list[str]:
    """A count below the recorded one is a difference to explain, as is any failure or skip."""
    floor = floors[name]
    problems = []
    passed = counts.get("passed", counts.get("pass", 0))
    if passed < floor["passed"]:
        problems.append(f"{name}: {passed} passed, below the recorded {floor['passed']}")
    for failure in ("failed", "fail", "errors", "cancelled"):
        if counts.get(failure, 0):
            problems.append(f"{name}: {counts[failure]} {failure}")
    skipped = counts.get("skipped", 0)
    if skipped > floor.get("skipped", 0):
        problems.append(f"{name}: {skipped} skipped, above the recorded {floor.get('skipped', 0)}")
    return problems


def rehearsal_types() -> list[str]:
    """Every type the Studio offers that reserves no workflow ID, which the type rehearsal takes."""
    from workflow_studio_server import type_packs

    type_packs.validate()
    # A type is rehearsed by ID, which names its default version; a type with a version that
    # reserves a workflow ID (pricing review version 1) is not taken, whatever its later
    # versions are.
    return sorted(
        {
            pack.descriptor.id
            for pack in type_packs.packs()
            if pack.descriptor.workflow_id is None
            and type_packs.get(pack.descriptor.id).descriptor.workflow_id is None
        }
    )


def browser_problems(directory: Path, manifest: Mapping[str, Sequence[str]]) -> list[str]:
    on_disk = {path.name.removesuffix(".browser.mjs") for path in directory.glob("*.browser.mjs")}
    named = [name for names in manifest.values() for name in names]
    problems = [
        f"studio-ui/tests/{name}.browser.mjs is not named in the gate"
        for name in sorted(on_disk - set(named))
    ]
    problems += [
        f"the gate names {name}, which has no browser file" for name in sorted(set(named) - on_disk)
    ]
    problems += [
        f"the gate names {name} more than once"
        for name, count in sorted(Counter(named).items())
        if count > 1
    ]
    return problems


def _normal(path: str) -> str:
    return PurePosixPath(os.path.normpath(path.replace("\\", "/"))).as_posix().lstrip("/")


def _restricted(path: str) -> bool:
    return _normal(path) in RESTRICTED_PATHS


def restricted_pathspecs() -> list[str]:
    """git pathspecs that leave the restricted paths out of an archive or a listing."""
    return [f":(exclude){path}" for path in RESTRICTED_PATHS]


def release_files(paths: Iterable[str]) -> list[str]:
    return [path for path in paths if not _restricted(path)]


# Names of credential and dotenv files (10-RULES.md section 1, rule 5). A path with one of
# these names is never opened: by name alone it fails staging and is skipped as evidence.
_CREDENTIAL = re.compile(
    r"^(\.env.*|\.npmrc|\.netrc|\.pypirc|credentials.*|secrets.*|.*\.(key|pem|pfx|p12))$",
    re.IGNORECASE,
)


def credential_name(path: str) -> bool:
    return bool(_CREDENTIAL.match(PurePosixPath(_normal(path)).name))


def _release_file(root: Path, path: str) -> Path | None:
    """The regular file a release path names inside the checkout, decided before any read.

    A path that leaves the checkout, or names a credential or a restricted file, directly or
    through a link, is refused. A directory, a link to one, or a missing path is None.
    """
    name = _normal(path)
    if name == ".." or name.startswith("../"):
        raise ValueError(f"A release path is outside the checkout: {path}")
    if credential_name(name):
        raise ValueError(f"A release path has a credential file name: {name}")
    source = root / name
    if not os.path.lexists(source):
        return None
    real = source.resolve()
    if not real.is_relative_to(root):
        raise ValueError(f"A release path leads outside the checkout: {name}")
    inside = real.relative_to(root).as_posix()
    if _restricted(inside) or _restricted(name):
        raise ValueError(f"{name} leads to a restricted path")
    if credential_name(inside):
        raise ValueError(f"A release path has a credential file name: {name}")
    return real if stat.S_ISREG(os.stat(real).st_mode) else None


class Uncertified(Exception):
    """Output that has not been cleared, and so is neither shown nor published."""


_ARCHIVE_TYPES = (
    tarfile.REGTYPE,
    tarfile.AREGTYPE,
    tarfile.DIRTYPE,
    tarfile.SYMTYPE,
    tarfile.LNKTYPE,
)


def _member_problem(member: tarfile.TarInfo) -> str | None:
    """Why an archive member may not pass, decided from its header alone."""
    raw = member.name.replace("\\", "/")
    if raw.startswith("/") or re.match(r"^[A-Za-z]:", raw):
        return "absolute path"
    name = _normal(raw)
    if name == ".." or name.startswith("../"):
        return "path outside the archive"
    if member.type not in _ARCHIVE_TYPES:
        return "file type"
    if credential_name(name):
        return "credential file name"
    if _restricted(name):
        return "restricted path"
    if member.issym() or member.islnk():
        link = member.linkname.replace("\\", "/")
        if link.startswith("/"):
            return "link outside the archive"
        target = (
            posixpath_join(PurePosixPath(name).parent, link) if member.issym() else _normal(link)
        )
        if target == ".." or target.startswith("../"):
            return "link outside the archive"
        if credential_name(target):
            return "link to a credential file name"
        if _restricted(target):
            return "link to a restricted path"
    return None


def filter_archive(source: IO[bytes], target: IO[bytes]) -> int:
    """Copy a tar stream. Each member is judged from its header before its data is read."""
    count = 0
    with (
        tarfile.open(fileobj=source, mode="r|") as reading,
        tarfile.open(fileobj=target, mode="w|") as writing,
    ):
        for member in reading:
            problem = _member_problem(member)
            if problem:
                raise ValueError(f"The archive member {member.name} is refused: {problem}")
            data = reading.extractfile(member) if member.isfile() else None
            writing.addfile(member, data)
            count += 1
    return count


def posixpath_join(parent: PurePosixPath, link: str) -> str:
    return _normal((parent / link).as_posix())


def stage(root: Path, paths: Iterable[str], destination: Path) -> int:
    """Copy the manifest's release files into a new folder for the scan.

    Every path is decided before anything is read: restricted paths are left out, and a
    credential name, a path or link leaving the checkout, or a link to a restricted file fails.
    """
    root = root.resolve()
    chosen = []
    for path in release_files(paths):
        real = _release_file(root, path)
        if real is not None:
            chosen.append((_normal(path), real))
    destination.mkdir(parents=True, exist_ok=False)
    for name, real in chosen:
        target = destination / name
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(real, target)
    return len(chosen)


def scan_metadata(report: Path, prefix: str) -> list[dict[str, Any]]:
    """Rule, file and line of each finding. No matched text, secret or line content."""
    rows = json.loads(report.read_text(encoding="utf-8")) or []
    marker = prefix.rstrip("/") + "/"
    return [
        {
            "rule": str(row["RuleID"]),
            "file": str(row["File"]).split(marker, 1)[-1],
            "line": int(row["StartLine"]),
        }
        for row in rows
    ]


# --- Environment values (WK-10) ---------------------------------------------------------
# Values are read from the restricted files in memory and compared, never printed, written
# or fingerprinted. Each is classed by what it is. Standard terms, headings, shapes and public
# Azure constants are not environment values. Only a path and a class are ever reported.

_GUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
_ADDRESS = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?(?![\w.])")
_HOST = re.compile(r"(?<![\w.@-])(?:[a-z0-9](?:[a-z0-9-]*[a-z0-9])?\.)+[a-z]{2,}(?![\w-])")
_RESOURCE = re.compile(r"(?<![\w.-])[a-z][a-z0-9]*(?:-[a-z0-9]+)+(?![\w-])")
_HOST_ENDINGS = (
    "com",
    "net",
    "org",
    "io",
    "cloud",
    "dev",
    "app",
    "gov",
    "edu",
    "us",
    "uk",
    "co",
    "internal",
)
# Naming prefixes Azure's adoption framework gives to resources.
_RESOURCE_PREFIXES = {
    "rg",
    "vnet",
    "snet",
    "kv",
    "acr",
    "cr",
    "st",
    "app",
    "asp",
    "plan",
    "ca",
    "cae",
    "law",
    "log",
    "appi",
    "pe",
    "pep",
    "nsg",
    "pip",
    "agw",
    "afd",
    "fd",
    "waf",
    "sql",
    "sqldb",
    "psql",
    "pg",
    "id",
    "mi",
    "uami",
    "nic",
    "vm",
    "vmss",
    "pdns",
    "dns",
    "nat",
    "ng",
    "apim",
    "func",
    "sb",
    "evh",
    "evhns",
    "cosmos",
    "redis",
    "aks",
    "bas",
    "fw",
    "rt",
    "udr",
    "ase",
}
# RFC 5737 reserves these three networks exclusively for documentation.
_DOCUMENTATION_NETWORKS = tuple(
    IPv4Network(prefix) for prefix in ("192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24")
)
_PUBLIC_ADDRESSES = {
    "0.0.0.0",
    "0.0.0.0/0",
    "127.0.0.1",
    "127.0.0.0/8",
    "255.255.255.255",
    "10.0.0.0/8",
    "172.16.0.0/12",
    "192.168.0.0/16",
    "100.64.0.0/10",
    "169.254.0.0/16",
    "169.254.169.254",
    "168.63.129.16",
}
_PUBLIC_HOST_SUFFIXES = (
    "azurecr.io",
    "azurewebsites.net",
    "azurecontainerapps.io",
    "windows.net",
    "azure.com",
    "azure.net",
    "microsoft.com",
    "microsoftonline.com",
    "azureedge.net",
    "azurefd.net",
    "visualstudio.com",
    "github.com",
    "githubusercontent.com",
    "python.org",
    "pythonhosted.org",
    "npmjs.org",
    "npmjs.com",
    "docker.com",
    "docker.io",
    "astral.sh",
    "anthropic.com",
    "example.com",
    "example.org",
    "example.net",
)
_STANDARD_LABELS = {"privatelink", "login", "management", "graph", "www", "portal", "api"}
_RESERVED_ENDINGS = (".example", ".invalid", ".test", ".localhost", ".local")
_STANDARD_TERMS = {"sha-256", "sha-1", "utf-8", "x-509", "tls-1", "ipv-4", "ipv-6", "rfc-1918"}


def _public_host(host: str) -> bool:
    host = host.lower()
    if host.endswith(_RESERVED_ENDINGS):
        return True
    for suffix in _PUBLIC_HOST_SUFFIXES:
        if host == suffix:
            return True
        if host.endswith("." + suffix):
            labels = host[: -len(suffix) - 1].split(".")
            return all(label in _STANDARD_LABELS for label in labels)
    return False


def _public_address(value: str) -> bool:
    if value in _PUBLIC_ADDRESSES:
        return True
    try:
        network = IPv4Network(value, strict=False)
    except ValueError:
        return True
    return any(network.subnet_of(example) for example in _DOCUMENTATION_NETWORKS)


# Words a table may hold that name no particular environment: kinds, states, tiers, roles.
_GENERIC_WORDS = {
    "production",
    "prod",
    "development",
    "dev",
    "test",
    "testing",
    "staging",
    "nonprod",
    "non-production",
    "uat",
    "sandbox",
    "pilot",
    "standard",
    "basic",
    "premium",
    "free",
    "enabled",
    "disabled",
    "on",
    "off",
    "yes",
    "no",
    "none",
    "true",
    "false",
    "pending",
    "active",
    "inactive",
    "unknown",
    "tbd",
    "n/a",
    "na",
    "owner",
    "contributor",
    "reader",
    "platform",
    "team",
    "network",
    "private",
    "public",
    "internal",
    "external",
    "shared",
    "default",
    "global",
    "primary",
    "secondary",
    "customer",
    "synthetic",
    "required",
    "optional",
    "allow",
    "deny",
    "inbound",
    "outbound",
    "linux",
    "windows",
    "managed",
    "system",
    "user",
    "group",
    "service",
    "application",
    "app",
    "dedicated",
    "consumption",
    "lrs",
    "zrs",
    "grs",
    "hot",
    "cool",
    "archive",
    "v1",
    "v2",
}
_REGION = re.compile(
    r"^(?:east|west|north|south|central|northcentral|southcentral|westcentral|eastasia|"
    r"southeastasia)?(?:us|europe|asia|uk|canada|australia|brazil|japan|korea|india|france|"
    r"germany|norway|switzerland|uae|sweden|poland|italy|qatar|israel|mexico|spain)?"
    r"(?:east|west|north|south|central)?\d?$"
)
_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}(?:[T ][\d:.]+Z?)?$")
_NAME_TOKEN = re.compile(r"^[A-Za-z][A-Za-z0-9_.-]{2,62}$")
_PERSON = re.compile(r"^[A-Z][a-z]+(?:[ -][A-Z][a-z]+){1,2}$")
# Labels whose values name a particular resource, host or person.
_IDENTIFYING_LABELS = (
    "name",
    "registry",
    "vault",
    "account",
    "workspace",
    "server",
    "host",
    "database",
    "group",
    "subscription",
    "tenant",
    "owner",
    "contact",
    "approver",
    "admin",
    "person",
    "site",
    "identity",
    "principal",
    "endpoint",
    "fqdn",
    "domain",
    "gateway",
    "vnet",
    "subnet",
    "cluster",
    "resource",
    "storage",
    "instance",
    "application id",
    "client",
)
_PERSON_LABELS = ("owner", "contact", "approver", "admin", "person", "lead", "manager")
_IGNORED_LABELS = (
    "example",
    "region",
    "location",
    "sku",
    "tier",
    "kind",
    "type",
    "created",
    "date",
    "status",
    "size",
    "version",
    "note",
    "purpose",
    "description",
    "provider",
    "team",
    "role",
    "zone",
)
_ROW_LABEL_HEADERS = {"field", "setting", "property", "item", "key", "attribute", "parameter"}


def _label_kind(label: str) -> str | None:
    """Whether a field or a column names an identifying value, and which kind."""
    label = label.strip().strip("*`").lower()
    if not label or any(word in label for word in _IGNORED_LABELS):
        return None
    # An ID column holds IDs, which their shape finds; its words are descriptions.
    if re.search(r"\bids?\b", label):
        return None
    if any(word in label for word in _PERSON_LABELS):
        return "person"
    if any(word in label for word in _IDENTIFYING_LABELS):
        return "resource"
    return None


def _cell_value(cell: str, kind: str) -> tuple[str, str] | None:
    value = cell.strip().strip("`*_").strip()
    if not value or value.lower() in _GENERIC_WORDS or _DATE.match(value):
        return None
    if kind == "person":
        if not _PERSON.match(value):
            return None
        words = value.lower().replace("-", " ").split()
        return None if all(word in _GENERIC_WORDS for word in words) else (value, "person")
    if " " in value or not _NAME_TOKEN.match(value) or value.isdigit():
        return None
    # Resource names are lowercase, or carry a digit, hyphen, underscore or dot; a single
    # capitalised word is display text.
    if value != value.lower() and not re.search(r"[0-9_.-]", value):
        return None
    if _REGION.match(value.lower()) or value.startswith("Microsoft."):
        return None
    if "." in value and _public_host(value):
        return None
    return (value, "resource")


def _table_values(text: str) -> dict[str, str]:
    """Identifying values in Markdown tables, judged by the field or the column they are in."""
    found: dict[str, str] = {}
    header: list[str] | None = None
    for line in text.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            header = None
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", cell) for cell in cells if cell):
            continue
        if header is None:
            header = [cell.lower().strip("*` ") for cell in cells]
            continue
        pairs: list[tuple[str | None, str]]
        if len(header) >= 2 and header[0] in _ROW_LABEL_HEADERS:
            kind = _label_kind(cells[0])
            pairs = [(kind, cell) for cell in cells[1:]] if kind else []
        else:
            pairs = [
                (_label_kind(header[index]), cell)
                for index, cell in enumerate(cells)
                if index < len(header)
            ]
        for kind, cell in pairs:
            if kind:
                value = _cell_value(cell, kind)
                if value:
                    found.setdefault(*value)
    return found


_RESOURCE_PATH = re.compile(r"/subscriptions/[^\s`'\")|]+", re.IGNORECASE)


def _path_values(text: str) -> dict[str, str]:
    """Resource group and resource names in Azure resource IDs."""
    found: dict[str, str] = {}
    for match in _RESOURCE_PATH.finditer(text):
        parts = [part for part in match.group(0).split("/") if part]
        for index, part in enumerate(parts[:-1]):
            if part.lower() == "resourcegroups":
                found.setdefault(parts[index + 1], "resource")
            if part.lower() == "providers" and index + 2 < len(parts):
                # After the namespace come type and name, type and name.
                names = parts[index + 3 :: 2]
                for name in names:
                    if _NAME_TOKEN.match(name):
                        found.setdefault(name, "resource")
    return found


def environment_values(text: str) -> dict[str, str]:
    """The environment-identifying values in a text, each with its class.

    GUIDs, addresses, e-mail addresses and host names are found by their shape anywhere.
    Names are found by context only: the field or column of a table they sit in, or their
    place in an Azure resource ID. Prose, headings, kinds, states, regions, dates, public
    Azure constants and standard examples are not values.
    """
    found: dict[str, str] = {}
    remaining = text
    for pattern, kind in ((_EMAIL, "email"), (_GUID, "guid"), (_ADDRESS, "address")):
        for match in pattern.finditer(remaining):
            value = match.group(0)
            if kind == "guid" and len(set(value.replace("-", ""))) == 1:
                continue
            if kind == "address" and _public_address(value):
                continue
            if kind == "email" and _public_host(value.split("@", 1)[1]):
                continue
            found[value] = kind
        remaining = pattern.sub(" ", remaining)
    for match in _HOST.finditer(remaining):
        value = match.group(0)
        if value.rsplit(".", 1)[1] in _HOST_ENDINGS and not _public_host(value):
            found[value] = "host"
    for value, kind in {**_table_values(text), **_path_values(text)}.items():
        # A labelled short name is kept beside its host name: both identify the resource.
        if value not in found:
            found[value] = kind
    return found


def _reference_values(root: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    present = False
    for name in RESTRICTED_PATHS:
        source = root / name
        if source.is_file() and not source.is_symlink():
            present = True
            values.update(environment_values(source.read_bytes().decode("utf-8", "replace")))
    if not present:
        raise Uncertified("The restricted files are not here, so nothing can be cleared.")
    return values


def _value_classes(data: str, values: Mapping[str, str]) -> set[str]:
    folded = data.lower()
    classes = set()
    for value, kind in values.items():
        if kind in classes or value.split()[0].lower() not in folded:
            continue
        body = r"\s+".join(re.escape(word) for word in value.split())
        pattern = r"(?<![A-Za-z0-9_.-])" + body + r"(?![A-Za-z0-9_-])"
        if re.search(pattern, data, re.IGNORECASE):
            classes.add(kind)
    return classes


def _name_hit(
    path: str, values: Mapping[str, str], *, folder: bool = False
) -> tuple[str, str, str] | None:
    """If a path's own name holds a value: the internal prefix to act on, a location that
    holds no value to report, and the class. `folder` says the path itself is a folder."""
    parts = [part for part in _normal(path).split("/") if part]
    for index, part in enumerate(parts):
        classes = {
            kind
            for value, kind in values.items()
            if re.search(
                r"(?<![A-Za-z0-9])"
                + r"[\s_-]+".join(re.escape(w) for w in value.split())
                + r"(?![A-Za-z0-9])",
                part,
                re.IGNORECASE,
            )
        }
        if classes:
            where = "/".join(parts[:index]) + "/" if index else "(top)"
            last = index == len(parts) - 1
            what = "a file name" if last and not folder else "a folder name"
            return "/".join(parts[: index + 1]), f"{where} ({what})", sorted(classes)[0]
    return None


def _target_hit(link: str, target: str, values: Mapping[str, str]) -> tuple[str, str] | None:
    """If a link's target, as written or once resolved, holds a value."""
    raw = target.replace("\\", "/")
    resolved = posixpath_join(PurePosixPath(_normal(link)).parent, raw)
    # The target as written, component by component with nothing collapsed, and resolved.
    written = "/".join(part for part in raw.split("/") if part not in ("", ".", ".."))
    for form in (written, resolved):
        hit = _name_hit(form, values, folder=True) if form else None
        if hit:
            parent = "/".join(_normal(link).split("/")[:-1])
            return f"{parent + '/' if parent else '(top)'} (a link target)", hit[2]
    return None


def tree_name_leaks(
    entries: Iterable[str], links: Mapping[str, str], values: Mapping[str, str]
) -> list[tuple[str, str]]:
    """Values in a tree's names: folders, files, links and links' targets. Each offending
    name is reported once, by a location that holds no value."""
    hits: dict[str, tuple[str, str]] = {}
    for mode, kind, _sha, name in _tree_entries(entries):
        hit = _name_hit(name, values, folder=kind == "tree")
        if hit:
            hits.setdefault(hit[0], (hit[1], hit[2]))
        elif mode == "120000" and name in links:
            target = _target_hit(name, links[name], values)
            if target:
                hits.setdefault("link:" + name, target)
    return sorted(hits.values())


def _name_finding(path: str, values: Mapping[str, str]) -> tuple[str, str] | None:
    """If a path's own name holds a value: a location that does not, and the class."""
    hit = _name_hit(path, values)
    return (hit[1], hit[2]) if hit else None


def release_value_leaks(
    root: Path, manifest: Iterable[str], reference: Path | None = None
) -> list[tuple[str, str]]:
    """Release files outside the exception that hold an environment value: path and class.

    The files are read from `root`; the values come from the restricted files under
    `reference`, the checkout itself unless another is named.
    """
    root = root.resolve()
    values = _reference_values((reference or root).resolve())
    found = []
    for name in release_files(manifest):
        named = _name_finding(name, values)
        if named:
            found.append(named)
            continue
        link = root / _normal(name)
        if link.is_symlink():
            # The stored target, as written and resolved, is cleared like any name before the
            # link is followed; a link to a folder has no content of its own to read.
            target = _target_hit(name, os.readlink(link), values)
            if target:
                found.append(target)
                continue
            if not link.exists():
                continue
        real = _release_file(root, name)
        if real is None:
            continue
        data = real.read_bytes().decode("utf-8", "replace")
        found += [(_normal(name), kind) for kind in sorted(_value_classes(data, values))]
    return sorted(found)


# Both the launcher and the in-place gate keep Studio archives. Inspect the exact
# bytes in quarantine, with no extraction and no package code or external tools.
_MAX_PACKAGE_ARCHIVE = 16 * 1024 * 1024
_MAX_PACKAGE_MEMBER = 8 * 1024 * 1024
_MAX_PACKAGE_CONTENT = 64 * 1024 * 1024
_MAX_PACKAGE_ENTRIES = 2048


def _package_classes(raw: bytes, values: Mapping[str, str], *, wheel: bool) -> set[str]:
    classes: set[str] = set()
    seen: set[str] = set()
    total = 0
    files = 0

    def member(name: str, size: int, folder: bool) -> None:
        nonlocal total, files
        clean = name.removesuffix("/") if folder else name
        total += size
        files += int(not folder)
        if (
            not clean
            or clean == "."
            or clean != _normal(clean)
            or ".." in clean.split("/")
            or re.match(r"^[A-Za-z]:", clean)
            or any(ord(c) < 32 for c in clean)
            or clean in seen
            or credential_name(clean)
            or any(clean == path or clean.endswith("/" + path) for path in RESTRICTED_PATHS)
            or len(seen) >= _MAX_PACKAGE_ENTRIES
            or (folder and size)
            or not 0 <= size <= _MAX_PACKAGE_MEMBER
            or total > _MAX_PACKAGE_CONTENT
        ):
            raise Uncertified("A package member is invalid or exceeds the clearance limits")
        seen.add(clean)
        hit = _name_hit(clean, values, folder=folder)
        if hit:
            classes.add(hit[2])

    def content(data: bytes, size: int) -> None:
        if len(data) != size or data.startswith((b"PK\x03\x04", b"\x1f\x8b")):
            raise Uncertified("A package member is incomplete or holds a nested archive")
        classes.update(_value_classes(data.decode("utf-8", "replace"), values))

    try:
        if wheel:
            with zipfile.ZipFile(io.BytesIO(raw)) as archive:
                for entry in archive.infolist():
                    folder = entry.is_dir()
                    if (
                        entry.orig_filename != entry.filename
                        or entry.flag_bits & 1
                        or entry.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED)
                        or stat.S_IFMT(entry.external_attr >> 16)
                        not in (0, stat.S_IFDIR if folder else stat.S_IFREG)
                    ):
                        raise Uncertified("The wheel holds an unsupported member")
                    member(entry.filename, entry.file_size, folder)
                    with archive.open(entry) as stream:
                        content(stream.read(entry.file_size + 1), entry.file_size)
        else:
            # Bound the entire tar stream, including headers, padding and any trailing data.
            # Reading to the end verifies the gzip checksum even when tar reaches EOF first.
            limit = _MAX_PACKAGE_CONTENT + 2 * 1024 * 1024
            with gzip.GzipFile(fileobj=io.BytesIO(raw)) as compressed:
                data = compressed.read(limit + 1)
            if len(data) > limit:
                raise Uncertified("The packed client exceeds the clearance limits")
            with tarfile.open(fileobj=io.BytesIO(data), mode="r:") as packed:
                for item in packed:
                    if (
                        item.type not in (tarfile.REGTYPE, tarfile.AREGTYPE, tarfile.DIRTYPE)
                        or item.issparse()
                    ):
                        raise Uncertified("The client package holds an unsupported member")
                    member(item.name, item.size, item.isdir())
                    header = data[item.offset : item.offset_data]
                    classes.update(_value_classes(header.decode("utf-8", "replace"), values))
                    if item.isfile():
                        content(data[item.offset_data : item.offset_data + item.size], item.size)
                if len(data) < packed.offset + 1024 or any(data[packed.offset :]):
                    raise Uncertified("Incomplete or trailing data in the package")
        if not files:
            raise Uncertified("The package has no files to clear")
    except (
        ValueError,
        OSError,
        EOFError,
        RuntimeError,
        zipfile.BadZipFile,
        tarfile.TarError,
        zlib.error,
    ):
        # Never put an untrusted inner path or parser diagnostic in the gate log.
        raise Uncertified("Package contents could not be cleared") from None
    return classes


def _evidence_classes(path: Path, relative: str, root: Path, values: Mapping[str, str]) -> set[str]:
    package = relative.lower().endswith((".whl", ".tgz", ".tar.gz"))
    if package and path.stat().st_size > _MAX_PACKAGE_ARCHIVE:
        raise Uncertified("A package exceeds the archive clearance limit")
    data = path.read_bytes()
    classes = _value_classes(data.decode("utf-8", "replace"), values)
    if package:
        # Only local runs retain third-party input wheels (including public CA
        # bundles). A lock match never exempts any archive in the release handoff.
        if relative == f"wheelhouse/{path.name}" and path.suffix == ".whl":
            locked = f'/{path.name}", hash = "sha256:{hashlib.sha256(data).hexdigest()}"'
            lock = root / "uv.lock"
            if lock.is_file() and not lock.is_symlink() and locked in lock.read_text("utf-8"):
                return classes
        classes.update(_package_classes(data, values, wheel=path.suffix.lower() == ".whl"))
    return classes


def _evidence_hits(evidence: Path, root: Path) -> list[tuple[Path, str, str]]:
    """Evidence that holds an environment value, in a name or in content: the real path to
    act on, a location that holds no value to report, and the class. Uncertified if the
    restricted files are absent, or if any entry is a link or a special file, which is
    refused before anything is opened. A credential name is not opened."""
    values = _reference_values(root.resolve())
    entries = sorted(evidence.rglob("*"))
    for kept in entries:
        if kept.is_symlink():
            raise Uncertified("The evidence holds a link, which is not opened")
        if not (kept.is_dir() or stat.S_ISREG(os.stat(kept).st_mode)):
            raise Uncertified("The evidence holds a special file, which is not opened")
    hits: dict[Path, tuple[str, set[str]]] = {}
    for kept in entries:
        relative = kept.relative_to(evidence).as_posix()
        if any(kept.is_relative_to(target) for target in hits):
            continue
        named = _name_hit(relative, values, folder=kept.is_dir())
        if named:
            hits.setdefault(evidence / named[0], (named[1], set()))[1].add(named[2])
            continue
        if kept.is_dir() or credential_name(relative):
            continue
        classes = _evidence_classes(kept, relative, root, values)
        if classes:
            hits[kept] = (relative, set(classes))
    return sorted(
        (target, place, kind) for target, (place, kinds) in hits.items() for kind in kinds
    )


def evidence_value_leaks(evidence: Path, root: Path) -> list[tuple[str, str]]:
    """Evidence entries that hold an environment value: a safe location and a class."""
    return sorted({(place, kind) for _target, place, kind in _evidence_hits(evidence, root)})


@dataclass
class RemovalReport:
    removed: int
    failed: int
    lines: list[str]


def remove_rejected_evidence(evidence: Path, root: Path) -> RemovalReport:
    """Remove each rejected file or folder by its real path, never following a link, and
    prove each one gone. Reports name only safe locations; a failure is never called a
    removal."""
    report = RemovalReport(0, 0, [])
    grouped: dict[Path, tuple[str, list[str]]] = {}
    for target, place, kind in _evidence_hits(evidence, root):
        grouped.setdefault(target, (place, []))[1].append(kind)
    for target, (place, kinds) in sorted(grouped.items()):
        kind = ", ".join(sorted(set(kinds)))
        try:
            if target.is_dir() and not target.is_symlink():
                shutil.rmtree(target)
            else:
                target.unlink()
        except OSError:
            pass
        if os.path.lexists(target):
            report.failed += 1
            report.lines.append(f"Could not remove rejected evidence at {place} ({kind})")
        else:
            report.removed += 1
            report.lines.append(f"Removed rejected evidence at {place} ({kind})")
    return report


# --- Git trees, judged before any blob is read -------------------------------------------------
_TREE_ENTRY = re.compile(r"^(\d{6}) (\w+) ([0-9a-f]{40,64})\t(.*)$", re.S)


def _tree_entries(entries: Iterable[str]) -> list[tuple[str, str, str, str]]:
    parsed = []
    for entry in entries:
        match = _TREE_ENTRY.match(entry)
        if not match:
            raise ValueError("An entry of the tree listing could not be read")
        parsed.append((match[1], match[2], match[3], match[4]))
    return parsed


def tree_problems(entries: Iterable[str], links: Mapping[str, str] | None = None) -> list[str]:
    """Why a tree may not be archived, from its entries' names and modes, and the targets of
    its links where given. The inventory is allowed only where it is, and is never read."""
    problems = []
    for mode, kind, _sha, name in _tree_entries(entries):
        if name.startswith("/") or _normal(name) == ".." or _normal(name).startswith("../"):
            problems.append(f"{name}: path outside the tree")
            continue
        if "\n" in name or "\r" in name:
            problems.append(f"{name}: unrepresentable path")
            continue
        if kind == "tree":
            continue
        if mode == "160000":
            problems.append(f"{name}: submodule")
        elif credential_name(name):
            problems.append(f"{name}: credential file name")
        elif mode == "120000" and links is not None and name in links:
            target = links[name]
            joined = posixpath_join(PurePosixPath(name).parent, target)
            if target.startswith("/") or joined == ".." or joined.startswith("../"):
                problems.append(f"{name}: link outside the tree")
            elif credential_name(joined) or _restricted(joined):
                problems.append(f"{name}: link to a protected path")
    return problems


def safe_refusal(problem: str, values: Mapping[str, str]) -> str:
    """A refusal to print. Without a reference to redact with, no path is named at all."""
    name, _, reason = problem.rpartition(": ")
    if not values or "\n" in name or "\r" in name:
        return f"Refused: (a path): {reason}"
    named = _name_finding(name, values)
    return f"Refused: {named[0] if named else name}: {reason}"


def tree_selection(entries: Iterable[str]) -> list[str]:
    """The blobs of a tree that are release files: all but the restricted paths."""
    return [
        name
        for mode, kind, _sha, name in _tree_entries(entries)
        if kind == "blob" and mode != "120000" and not _restricted(name)
    ]


def tree_value_leaks(
    paths: Iterable[str], reader: Callable[[str], bytes], values: Mapping[str, str]
) -> list[tuple[str, str]]:
    """Release blobs holding an environment value, read one at a time in memory."""
    found = []
    for name in paths:
        if _restricted(name) or credential_name(name):
            continue
        named = _name_finding(name, values)
        if named:
            # Its name is reported only by a safe location, and its content is not read.
            found.append(named)
            continue
        data = reader(name).decode("utf-8", "replace")
        found += [(name, kind) for kind in sorted(_value_classes(data, values))]
    return sorted(found)


class GitReader:
    """Blobs of one commit, read through one `git cat-file --batch`, never written out."""

    def __init__(self, repository: Path, commit: str) -> None:
        import subprocess

        self.commit = commit
        self.process = subprocess.Popen(
            ["git", "-C", str(repository), "cat-file", "--batch"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
        )

    def object(self, sha: str) -> bytes | None:
        """A blob by the object ID a tree listing gave: no path is parsed at all."""
        if not re.fullmatch(r"[0-9a-f]{40,64}", sha):
            raise ValueError("Not an object ID")
        return self._ask(sha)

    def __call__(self, path: str) -> bytes | None:
        if "\n" in path or "\r" in path:
            raise ValueError("A path the reader cannot carry")
        return self._ask(f"{self.commit}:{path}")

    def _ask(self, spec: str) -> bytes | None:
        assert self.process.stdin is not None and self.process.stdout is not None
        self.process.stdin.write(f"{spec}\n".encode())
        self.process.stdin.flush()
        header = self.process.stdout.readline().decode().split()
        if len(header) < 3 or header[1] != "blob":
            if len(header) >= 3:
                self.process.stdout.read(int(header[2]) + 1)
            return None
        data = self.process.stdout.read(int(header[2]))
        self.process.stdout.read(1)
        return data

    def close(self) -> None:
        if self.process.stdin:
            self.process.stdin.close()
        self.process.wait(timeout=60)


def _git(repository: Path, *args: str) -> bytes:
    import subprocess

    return subprocess.run(
        ["git", "-C", str(repository), *args], check=True, capture_output=True, timeout=300
    ).stdout


def _listing(repository: Path, commit: str) -> list[str]:
    raw = _git(repository, "ls-tree", "-r", "-t", "-z", "--full-tree", commit).decode("utf-8")
    return [entry for entry in raw.split("\0") if entry]


# --- Receipts and clearance ---------------------------------------------------------------
RECEIPT = "gate-receipt.json"
CERTIFICATE = "gate-certified.json"


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _evidence_entries(directory: Path) -> tuple[list[Path], list[Path]]:
    """The evidence's files and folders. A link, a special file or a credential name makes
    the evidence unfit, and is refused before anything is opened."""
    files, folders = [], []
    for kept in sorted(directory.rglob("*")):
        relative = kept.relative_to(directory).as_posix()
        if relative in (RECEIPT, CERTIFICATE):
            continue
        if kept.is_symlink():
            raise Uncertified("The evidence holds a link")
        if kept.is_dir():
            folders.append(kept)
            continue
        if credential_name(relative):
            raise Uncertified("The evidence holds a credential file name")
        if not stat.S_ISREG(os.stat(kept).st_mode):
            raise Uncertified("The evidence holds a special file")
        files.append(kept)
    return files, folders


def _evidence_files(directory: Path) -> list[Path]:
    return _evidence_entries(directory)[0]


def write_receipt(directory: Path, receipt: Path) -> None:
    """Every evidence folder, and every file's size and digest, written last, so that a
    copy can be proved whole, with nothing missing and nothing added."""
    files, folders = _evidence_entries(directory)
    rows: list[dict[str, Any]] = [
        {"path": kept.relative_to(directory).as_posix(), "kind": "folder"} for kept in folders
    ]
    rows += [
        {
            "path": kept.relative_to(directory).as_posix(),
            "size": kept.stat().st_size,
            "sha256": _digest(kept),
        }
        for kept in files
    ]
    receipt.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")


def receipt_problems(directory: Path) -> list[str]:
    """How a copy differs from its receipt. Nothing is named: a name could hold a value."""
    receipt = directory / RECEIPT
    if not receipt.is_file():
        return ["the copy has no receipt"]
    rows = json.loads(receipt.read_text(encoding="utf-8"))
    listed_folders = {row["path"] for row in rows if row.get("kind") == "folder"}
    listed = {row["path"]: row for row in rows if row.get("kind") != "folder"}
    files, folders = _evidence_entries(directory)
    present = {kept.relative_to(directory).as_posix(): kept for kept in files}
    present_folders = {kept.relative_to(directory).as_posix() for kept in folders}
    problems = []
    problems += ["a folder is missing from the copy"] * len(listed_folders - present_folders)
    problems += ["a folder is not in the receipt"] * len(present_folders - listed_folders)
    problems += ["a file is missing from the copy"] * len(set(listed) - set(present))
    problems += ["a file is not in the receipt"] * len(set(present) - set(listed))
    for name in sorted(set(listed) & set(present)):
        kept, row = present[name], listed[name]
        if kept.stat().st_size != row["size"] or _digest(kept) != row["sha256"]:
            problems.append("a file differs from the receipt")
    return problems


_receipt_problems = receipt_problems


def publish_cleared(
    quarantine: Path, out: Path, root: Path, *, expect_exit: int | None = None
) -> None:
    """Publish a quarantined copy only when it is whole and clear; otherwise discard it.

    With `expect_exit`, the gate's own recorded exit must equal the one the container
    reported, so a copy from a run that ended any other way is never published.
    """
    try:
        if out.exists():
            raise Uncertified(f"{out.name} already exists")
        if expect_exit is not None:
            recorded = quarantine / "gate-exit"
            if not recorded.is_file() or recorded.read_text("utf-8").strip() != str(expect_exit):
                raise Uncertified("The gate's recorded exit does not match the container's exit")
        problems = _receipt_problems(quarantine)
        if problems:
            raise Uncertified("Incomplete copy: " + "; ".join(problems))
        leaks = evidence_value_leaks(quarantine, root)
        if leaks:
            raise Uncertified(
                "Environment values in: " + ", ".join(f"{name} ({kind})" for name, kind in leaks)
            )
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.move(str(quarantine), str(out))
        (out / CERTIFICATE).write_text(
            json.dumps({"receipt": _digest(out / RECEIPT), "cleared": True}) + "\n",
            encoding="utf-8",
        )
    except BaseException:
        shutil.rmtree(quarantine, ignore_errors=True)
        raise


def certified(out: Path) -> bool:
    """Whether a published folder is still exactly what was cleared."""
    try:
        marker = json.loads((out / CERTIFICATE).read_text("utf-8"))
        return (
            marker.get("cleared") is True
            and marker.get("receipt") == _digest(out / RECEIPT)
            and not _receipt_problems(out)
        )
    except (OSError, ValueError, Uncertified):
        return False


# --- The image's contents -------------------------------------------------------------------
API_DOCS = ("audit.json", "index.html", "openapi.json", "reference.css", "reference.js")
_PAGE_REFERENCE = re.compile(r"""(?:src|href)=["'](/?(?!https?:|data:|#|//)[^"'?#]+)""")
_SCRIPT_REFERENCE = re.compile(
    r"""(?:import\s*\(\s*|from\s*|import\s*)["'](\./[^"']+)["']"""
    r"""|["'](/?assets/[^"']+\.(?:js|css))["']"""
)


def ui_problems(dist: Path) -> list[str]:
    """The screens' files reachable from index.html, and the five API reference files."""
    problems = []
    page = dist / "index.html"
    if not page.is_file():
        return ["index.html is missing"]
    pending = [_normal(reference) for reference in _PAGE_REFERENCE.findall(page.read_text("utf-8"))]
    seen: set[str] = set()
    while pending:
        name = pending.pop()
        if name in seen:
            continue
        seen.add(name)
        kept = dist / name
        if not kept.is_file():
            problems.append(f"{name} is referenced and missing")
            continue
        if kept.stat().st_size == 0:
            problems.append(f"{name} is empty")
        if name.endswith(".js"):
            for relative, absolute in _SCRIPT_REFERENCE.findall(kept.read_text("utf-8", "replace")):
                pending.append(
                    _normal(absolute)
                    if absolute
                    else posixpath_join(PurePosixPath(name).parent, relative)
                )
    if not any(name.endswith(".js") for name in seen) or not any(
        name.endswith(".css") for name in seen
    ):
        problems.append("index.html loads no script or no style sheet")
    for name in API_DOCS:
        kept = dist / "api-docs" / name
        if not kept.is_file():
            problems.append(f"api-docs/{name} is missing")
            continue
        if kept.stat().st_size == 0:
            problems.append(f"api-docs/{name} is empty")
        if name.endswith(".json"):
            try:
                document = json.loads(kept.read_text("utf-8"))
            except ValueError:
                problems.append(f"api-docs/{name} is not a JSON document")
                continue
            if name == "openapi.json" and not {"openapi", "paths"} <= set(document):
                problems.append("api-docs/openapi.json is not an OpenAPI document")
    reference = dist / "api-docs/index.html"
    if reference.is_file():
        page_text = reference.read_text("utf-8")
        for name in ("reference.css", "reference.js"):
            if name not in page_text:
                problems.append(f"api-docs/index.html does not load {name}")
    return sorted(problems)


def sdk_problems(source: Path, installed: Path) -> list[str]:
    """Every file of the SDK's source package, Python and data alike, as the image holds it."""
    problems = []
    for kept in sorted(source.rglob("*")):
        relative = kept.relative_to(source)
        if kept.is_dir() or "__pycache__" in relative.parts or kept.suffix == ".pyc":
            continue
        name = relative.as_posix()
        copy = installed / relative
        if not copy.is_file():
            problems.append(f"{name} is missing from the image")
        elif _digest(copy) != _digest(kept):
            problems.append(f"{name} differs from the source")
    return problems


# --- Breakage selection --------------------------------------------------------------------
# The breakage check is required whenever a screen or a rehearsal changed (08-SECURITY-AND-
# TESTS.md section 2). Screens are named by prefix. A rehearsal is its drivers, screen parts
# and walk-through, and every file they reach by import or by naming it to run.
BREAKAGE_NEEDED, BREAKAGE_NOT_NEEDED = 0, 3
SCREEN_PREFIXES = (
    "studio-ui/src/",
    "studio-ui/index.html",
    "studio-ui/vite.config.ts",
    "studio-ui/tsconfig.json",
    "studio-ui/package.json",
    "studio-ui/package-lock.json",
    "packages/workflow-studio-client/src/",
    "packages/workflow-studio-server/src/workflow_studio_server/packs/",
    "packages/workflow-studio-server/src/workflow_studio_server/type_packs.py",
)
REHEARSAL_ENTRIES = (
    "scripts/pricing_demo_rehearsal.py",
    "scripts/type_demo_rehearsal.py",
    "scripts/type_rehearsal_breakage_check.py",
    "scripts/seed_demo_workspace.py",
    "scripts/demo_walkthrough.py",
    "studio-ui/tests/pricing-rehearsal.browser.mjs",
    "studio-ui/tests/type-rehearsal.browser.mjs",
    "studio-ui/tests/type-rehearsal-breakage.browser.mjs",
    "studio-ui/tests/demo-walkthrough.browser.mjs",
)
_MODULE_IMPORT = re.compile(r"""(?:from|import)\s*\(?\s*["'](\.{1,2}/[^"']+)["']""")
_NAMED_FILE = re.compile(r"""["'`]((?:scripts|studio-ui/tests)/[\w./-]+\.(?:py|mjs))["'`]""")
# First-party Python packages and where their sources are.
PACKAGE_ROOTS = {
    "workflow_studio_server": "packages/workflow-studio-server/src/workflow_studio_server",
    "scripts": "scripts",
    "examples": "examples",
    "workflow_studio_sdk": "packages/workflow-studio-sdk/src/workflow_studio_sdk",
    "finance_desk": "apps/finance-review-desk/backend/finance_desk",
}


class _Uncertain(Exception):
    """A source whose dependencies cannot be read, so every change is taken to matter."""


def _module_files(module: str, read: Callable[[str], str | None]) -> list[str]:
    parts = module.split(".")
    base = PACKAGE_ROOTS.get(parts[0])
    if base is None:
        return []
    files = []
    for depth in range(1, len(parts) + 1):
        stem = "/".join([base, *parts[1:depth]])
        for candidate in (f"{stem}.py", f"{stem}/__init__.py"):
            if read(candidate) is not None:
                files.append(candidate)
    return files


def _python_imports(name: str, text: str, read: Callable[[str], str | None]) -> list[str]:
    import ast

    try:
        tree = ast.parse(text)
    except SyntaxError:
        raise _Uncertain(name) from None
    package = None
    for top, base in PACKAGE_ROOTS.items():
        if name == base + ".py" or name.startswith(base + "/"):
            inner = name[len(base) :].strip("/").removesuffix(".py").removesuffix("/__init__")
            package = ".".join([top, *[p for p in inner.split("/") if p]])
            if not name.endswith("__init__.py"):
                package = package.rsplit(".", 1)[0] if "." in package else top
            break
    modules = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                if package is None:
                    raise _Uncertain(name)
                anchor = package.split(".")
                anchor = anchor[: len(anchor) - (node.level - 1)] if node.level > 1 else anchor
                base_module = ".".join(anchor + ([node.module] if node.module else []))
            else:
                base_module = node.module or ""
            modules.append(base_module)
            modules += [f"{base_module}.{alias.name}" for alias in node.names]
    files = []
    for module in modules:
        files += _module_files(module, read)
    return files


def breakage_sources_from(read: Callable[[str], str | None]) -> set[str]:
    """The rehearsals' files at one end of a range: their entries and all they reach."""
    found = set(REHEARSAL_ENTRIES)
    pending = list(REHEARSAL_ENTRIES)
    while pending:
        name = pending.pop()
        text = read(name)
        if text is None:
            continue
        reached = [m for m in _NAMED_FILE.findall(text)]
        if name.endswith((".mjs", ".js", ".ts", ".tsx")):
            reached += [
                posixpath_join(PurePosixPath(name).parent, m) for m in _MODULE_IMPORT.findall(text)
            ]
        elif name.endswith(".py"):
            reached += _python_imports(name, text, read)
        for other in reached:
            other = _normal(other)
            if other not in found and read(other) is not None:
                found.add(other)
                pending.append(other)
    return found


def _file_reader(root: Path) -> Callable[[str], str | None]:
    def read(name: str) -> str | None:
        source = root / name
        return source.read_text("utf-8", "replace") if source.is_file() else None

    return read


def breakage_sources(root: Path = ROOT) -> set[str]:
    return breakage_sources_from(_file_reader(root))


def _is_screen(path: str) -> bool:
    return _normal(path).startswith(SCREEN_PREFIXES)


def breakage_triggers(
    changed: Iterable[str],
    base: Callable[[str], str | None],
    head: Callable[[str], str | None],
) -> list[str]:
    """Changed paths that are screens, or rehearsal sources at either end of the range. If
    a source at either end cannot be read for its dependencies, every change counts."""
    changed = sorted({_normal(path) for path in changed})
    try:
        sources = breakage_sources_from(base) | breakage_sources_from(head)
    except _Uncertain:
        return changed
    return [path for path in changed if _is_screen(path) or path in sources]


def needs_breakage(changed: Iterable[str], root: Path = ROOT) -> list[str]:
    """The changed paths that are screens or rehearsals, judged on one tree."""
    reader = _file_reader(root)
    return breakage_triggers(changed, reader, reader)


def _git_text_reader(
    repository: Path, commit: str
) -> tuple[GitReader, Callable[[str], str | None]]:
    git = GitReader(repository, commit)

    def read(name: str) -> str | None:
        data = git(name)
        return None if data is None else data.decode("utf-8", "replace")

    return git, read


def range_triggers(repository: Path, base: str, head: str) -> list[str] | None:
    """The screen or rehearsal paths touched anywhere in base..head, by any of its commits,
    added, changed or deleted. None when nothing changed, which is not evidence of safety."""
    logged = _git(
        repository, "log", "--format=", "--name-only", "-z", "--no-renames", f"{base}..{head}"
    )
    diffed = _git(repository, "diff", "--name-only", "-z", "--no-renames", base, head)
    changed = {
        name.strip("\n")
        for name in (logged + b"\0" + diffed).decode("utf-8").split("\0")
        if name.strip()
    }
    if not changed:
        return None
    base_git, base_read = _git_text_reader(repository, base)
    head_git, head_read = _git_text_reader(repository, head)
    try:
        return breakage_triggers(changed, base_read, head_read)
    finally:
        base_git.close()
        head_git.close()


# --- Accepted history -----------------------------------------------------------------------
# The first adoption of the gate is held to this commit, which the owner knows to be clean,
# and to the findings measured on it. Afterwards, accepted history is the source of a
# successful run of the gate's own pipeline on the protected branch.
BOOTSTRAP_COMMIT = "f3b6905a9e89abaf72de2c74d5144db444a585f8"


class NoAcceptedHistory(Exception):
    """No commit could be proved to be accepted history."""


class Unverifiable(NoAcceptedHistory):
    """A successful build's commit is not here, so nothing about it can be proved."""


def choose_accepted(
    head: str,
    record: Mapping[str, Any] | None,
    expected: Mapping[str, str],
    *,
    is_ancestor: Callable[[str, str], bool],
    exists: Callable[[str], bool],
) -> tuple[str, str]:
    """The commit kept findings are held to, and why: a verified record, or the bootstrap.

    A record may say the history is verified empty: this pipeline has no successful run on
    the protected branch yet. Then, as with no record at all, the bootstrap is the answer.
    """
    if record is not None and record.get("history") == "empty":
        for key, value in expected.items():
            if record.get(key) != value:
                raise NoAcceptedHistory(f"The empty history's {key} is not this gate's")
        record = None
    if record is not None:
        for key, value in expected.items():
            if record.get(key) != value:
                raise NoAcceptedHistory(f"The record's {key} is not this gate's")
        if record.get("result") != "succeeded":
            raise NoAcceptedHistory("The record is not of a successful run")
        if "commits" in record:
            return _latest_by_ancestry(head, record["commits"], is_ancestor, exists), "record"
        commit = str(record.get("commit", ""))
        if not re.fullmatch(r"[0-9a-f]{40}", commit):
            raise NoAcceptedHistory("The record names no commit")
        if not exists(commit):
            raise Unverifiable("The record's commit is not here, so it cannot be verified")
        if not is_ancestor(commit, head):
            raise NoAcceptedHistory("The record's commit is not an ancestor of this one")
        return commit, "record"
    if not exists(BOOTSTRAP_COMMIT) or not is_ancestor(BOOTSTRAP_COMMIT, head):
        raise NoAcceptedHistory("The pinned bootstrap commit is not an ancestor of this one")
    return BOOTSTRAP_COMMIT, "bootstrap"


def _latest_by_ancestry(
    head: str,
    commits: Sequence[Any],
    is_ancestor: Callable[[str, str], bool],
    exists: Callable[[str], bool],
) -> str:
    """Of the successful builds' commits on HEAD's line, the one all the others precede.

    Finish order says nothing: an older build can finish after a newer one. Git ancestry
    decides, and if it does not order the candidates, nothing is guessed.
    """
    if not commits or not all(
        isinstance(c, str) and re.fullmatch(r"[0-9a-f]{40}", c) for c in commits
    ):
        raise NoAcceptedHistory("The record names no commits")
    missing = [c for c in commits if not exists(c)]
    if missing:
        raise Unverifiable(
            f"{len(missing)} successful build commit(s) are not here, so the history cannot be"
            " verified; fetch the protected branch and run again"
        )
    candidates = sorted({str(c) for c in commits if is_ancestor(c, head)})
    if not candidates:
        raise NoAcceptedHistory("No successful build is an ancestor of this commit")
    latest = [c for c in candidates if all(is_ancestor(other, c) for other in candidates)]
    if len(latest) != 1:
        raise NoAcceptedHistory("Git ancestry does not order the successful builds")
    return latest[0]


def accepted_from_pages(
    pages: Sequence[Mapping[str, Any]], expected: Mapping[str, str]
) -> dict[str, Any]:
    """Every successful build on every page, or a verified empty history.

    Each build must be this pipeline's, on the protected branch, and successful. A page
    that cannot be read makes the whole answer unreadable, never empty.
    """
    commits: list[str] = []
    for page in pages:
        builds = page.get("value")
        count = page.get("count")
        if not isinstance(builds, list) or not isinstance(count, int) or count != len(builds):
            raise NoAcceptedHistory("The build service's answer could not be read")
        for build in builds:
            try:
                fields = {
                    "repository": build["repository"]["name"],
                    "branch": build["sourceBranch"],
                    "pipeline": build["definition"]["name"],
                }
                commit, result = build["sourceVersion"], build["result"]
            except (KeyError, TypeError):
                raise NoAcceptedHistory("The build service's answer could not be read") from None
            if fields != dict(expected) or result != "succeeded":
                raise NoAcceptedHistory("The answer holds a build this query did not ask for")
            if not (isinstance(commit, str) and re.fullmatch(r"[0-9a-f]{40}", commit)):
                raise NoAcceptedHistory("The build service's answer could not be read")
            commits.append(commit)
    if not commits:
        return {**expected, "history": "empty"}
    return {**expected, "result": "succeeded", "commits": commits}


def accepted_from_builds(
    response: Mapping[str, Any], expected: Mapping[str, str]
) -> dict[str, Any]:
    """The record of the latest successful build, or a verified empty history.

    `response` is the build service's answer to a query for this pipeline's completed,
    successful builds on the protected branch, newest first. An answer that cannot be read
    is never taken for an empty history.
    """
    builds = response.get("value")
    count = response.get("count")
    if not isinstance(builds, list) or not isinstance(count, int) or count != len(builds):
        raise NoAcceptedHistory("The build service's answer could not be read")
    if not builds:
        return {**expected, "history": "empty"}
    try:
        build = builds[0]
        return {
            "repository": build["repository"]["name"],
            "branch": build["sourceBranch"],
            "pipeline": build["definition"]["name"],
            "commit": build["sourceVersion"],
            "result": build["result"],
        }
    except (KeyError, TypeError):
        raise NoAcceptedHistory("The build service's answer could not be read") from None


# --- Trusted baselines ----------------------------------------------------------------------
def _grown(
    candidate: Findings, accepted: Mapping[tuple[str, str], int], section: str, against: str
) -> list[str]:
    return [
        f"{section}: {file} {rule} is {count} against {accepted.get((file, rule), 0)} {against}"
        for (file, rule), count in sorted(candidate.items())
        if count > accepted.get((file, rule), 0)
    ]


def trusted_problems(candidate: Path, trusted: Path) -> list[str]:
    """A candidate's kept findings may not exceed accepted history's, file by file and rule."""
    problems = []
    for section in SECTIONS:
        problems += _grown(
            load_baseline(candidate, section),
            load_baseline(trusted, section),
            section,
            "in accepted history",
        )
    return problems


def bootstrap_problems(
    candidate: Path, measured: Mapping[str, Mapping[tuple[str, str], int]]
) -> list[str]:
    """The first baseline may keep no more than accepted history itself holds."""
    problems = []
    for section in SECTIONS:
        problems += _grown(
            load_baseline(candidate, section),
            measured.get(section, {}),
            section,
            "measured on accepted history",
        )
    return problems


def chain_problems(chain: Sequence[tuple[str, bytes | None]]) -> list[str]:
    """Kept findings along history, oldest first, may only shrink from one commit to the
    next, file by file and rule: a shrink cannot be undone by any later commit, whether or
    not the shrinking commit's own run has finished. A baseline may appear, never vanish."""
    # Every message is a fixed category, counts and a commit: a baseline between accepted
    # history and HEAD has not been cleared, so none of its text is ever shown.
    problems = []
    previous: dict[str, Findings] | None = None
    for commit, data in chain:
        if data is None:
            if previous is not None:
                problems.append(f"the baseline is removed at {commit[:12]}")
            continue
        try:
            sections = json.loads(data.decode("utf-8"))
            current = {
                section: Counter(
                    {
                        (str(row["file"]), str(row["rule"])): int(row["count"])
                        for row in sections.get(section, [])
                    }
                )
                for section in SECTIONS
            }
            if not all(
                isinstance(row["file"], str) and isinstance(row["rule"], str)
                for section in SECTIONS
                for row in sections.get(section, [])
            ):
                raise TypeError
        except (ValueError, KeyError, TypeError, AttributeError):
            problems.append(f"the baseline at {commit[:12]} could not be read")
            return problems
        if previous is not None:
            for section in SECTIONS:
                for key, count in sorted(current[section].items()):
                    before = previous[section].get(key, 0)
                    if count > before:
                        problems.append(
                            f"{section}: a kept finding grew from {before} to {count}"
                            f" at {commit[:12]}"
                        )
        previous = current
    return problems


def count_floors(counts: Mapping[str, Any]) -> dict[str, dict[str, int]]:
    """Each recorded count, less the tests a lane removed under the plan's exceptions."""
    floors = {}
    for name, entry in counts.items():
        if "recorded" in entry:
            removed = entry.get("removed", [])
            floors[name] = {
                key: entry["recorded"][key] - sum(row[key] for row in removed)
                for key in ("passed", "skipped")
            }
        else:
            floors[name] = {key: entry.get(key, 0) for key in ("passed", "skipped")}
    return floors


# --- Generated files --------------------------------------------------------------------------
_TEMPLATES = "packages/workflow-studio-sdk/src/workflow_studio_sdk/templates"


def regenerated_files() -> list[str]:
    return list(_builders())


def _pricing_starter(name: str) -> Callable[[], str]:
    def build() -> str:
        import importlib
        import tempfile

        # The generator writes to its TEMPLATE folder; point it at a throwaway one.
        module: Any = importlib.import_module("scripts.generate_pricing_starter")
        with tempfile.TemporaryDirectory() as folder:
            original = module.TEMPLATE
            module.TEMPLATE = Path(folder)
            try:
                module.main()
            finally:
                module.TEMPLATE = original
            return (Path(folder) / name).read_text(encoding="utf-8")

    return build


def _supplier_starter(name: str) -> Callable[[], str]:
    def build() -> str:
        import importlib

        module: Any = importlib.import_module("scripts.generate_supplier_onboarding_starter")
        bundle, suite = module.starter_documents()
        if name == "workflow.bundle.json":
            return str(bundle.dumps())
        return str(suite.model_dump_json(indent=2)) + "\n"

    return build


def _sales_movers_starter(name: str) -> Callable[[], str]:
    def build() -> str:
        import importlib

        module: Any = importlib.import_module("scripts.generate_sales_movers_review_starter")
        bundle, suite = module.starter_documents()
        if name == "workflow.bundle.json":
            return str(bundle.dumps())
        return str(suite.model_dump_json(indent=2)) + "\n"

    return build


def _bundle(module: str, **options: Any) -> Callable[[], str]:
    def build() -> str:
        import importlib

        return str(importlib.import_module(module).make_bundle(**options).dumps())

    return build


def _scoped_starters() -> dict[str, Callable[[], str]]:
    """Register the default version of each generic scoped pack with the same builder."""
    from workflow_studio_server import pack_conformance, type_packs

    def from_pack(pack: type_packs.TypePack, name: str) -> Callable[[], str]:
        return lambda: pack_conformance.starter_files(pack)[name]

    builders = {}
    for type_id in rehearsal_types():
        pack = type_packs.get(type_id)
        if pack.policy.record is not None:
            for name in ("workflow.bundle.json", "review-cases.json"):
                builders[f"{_TEMPLATES}/{type_id}/{name}"] = from_pack(pack, name)
    return builders


def _builders() -> dict[str, Callable[[], str]]:
    return {
        **_scoped_starters(),
        "examples/finance_review/workflow.bundle.json": _bundle("examples.finance_review.catalog"),
        "examples/finance_review/workflow.business.bundle.json": _bundle(
            "examples.finance_review.business"
        ),
        "examples/finance_review/workflow.v2.bundle.json": _bundle(
            "examples.finance_review.evolution"
        ),
        "examples/finance_review/workflow.breaking.bundle.json": _bundle(
            "examples.finance_review.evolution", breaking=True
        ),
        "examples/human_approval/workflow.bundle.json": _bundle(
            "examples.human_approval.build_bundle"
        ),
        "examples/supplier_approval/workflow.bundle.json": _bundle(
            "examples.supplier_approval.build_bundle"
        ),
        "examples/supplier_review/workflow.bundle.json": _bundle(
            "examples.supplier_review.build_bundle"
        ),
        f"{_TEMPLATES}/pricing-review/workflow.bundle.json": _pricing_starter(
            "workflow.bundle.json"
        ),
        f"{_TEMPLATES}/pricing-review/review-cases.json": _pricing_starter("review-cases.json"),
        f"{_TEMPLATES}/supplier-onboarding/workflow.bundle.json": _supplier_starter(
            "workflow.bundle.json"
        ),
        f"{_TEMPLATES}/supplier-onboarding/review-cases.json": _supplier_starter(
            "review-cases.json"
        ),
        f"{_TEMPLATES}/sales-movers-review/workflow.bundle.json": _sales_movers_starter(
            "workflow.bundle.json"
        ),
        f"{_TEMPLATES}/sales-movers-review/review-cases.json": _sales_movers_starter(
            "review-cases.json"
        ),
    }


def generated_drift(root: Path, builders: Mapping[str, Callable[[], str]]) -> list[str]:
    """Generated files whose committed bytes differ from a fresh build. Nothing is written."""
    return [
        name
        for name, build in builders.items()
        if not (root / name).is_file() or (root / name).read_bytes() != build().encode("utf-8")
    ]


@dataclass(frozen=True)
class Wheel:
    requirement: str
    filename: str
    url: str
    sha256: str


@dataclass(frozen=True)
class _Pin:
    name: str
    version: str
    marker: str | None
    hashes: frozenset[str]


def _pins(export: str) -> list[_Pin]:
    joined = re.sub(r"\\\n\s*", " ", export)
    pins = []
    for line in joined.splitlines():
        line = line.strip()
        if not line or line.startswith(("#", "-")):
            continue
        hashes = frozenset(re.findall(r"--hash=sha256:([0-9a-f]{64})", line))
        requirement = line.split(" --hash=", 1)[0].strip()
        spec, _, marker = requirement.partition(";")
        name, separator, version = spec.strip().partition("==")
        if not separator or not hashes:
            raise ValueError(f"Expected a pinned, hashed requirement: {requirement}")
        pins.append(_Pin(name.strip(), version.strip(), marker.strip() or None, hashes))
    return pins


def _canonical(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def plan_wheelhouse(
    export: str,
    lock: Mapping[str, Any],
    tags: Sequence[Any],
    environment: Mapping[str, str] | None = None,
) -> list[Wheel]:
    """The locked wheel for this platform of each requirement the export selects."""
    from packaging.markers import Marker
    from packaging.utils import parse_wheel_filename

    priority = {tag: index for index, tag in enumerate(tags)}
    packages = {(_canonical(p["name"]), p["version"]): p for p in lock["package"]}
    plan = []
    for pin in _pins(export):
        if pin.marker and not Marker(pin.marker).evaluate(dict(environment or {})):
            continue
        requirement = f"{pin.name}=={pin.version}"
        package = packages.get((_canonical(pin.name), pin.version))
        if package is None:
            raise ValueError(f"{requirement} is not in the lock")
        best: tuple[int, Wheel] | None = None
        for wheel in package.get("wheels", []):
            filename = wheel["url"].rsplit("/", 1)[1]
            digest = wheel["hash"].removeprefix("sha256:")
            if digest not in pin.hashes:
                continue
            ranks = [priority[tag] for tag in parse_wheel_filename(filename)[3] if tag in priority]
            if ranks and (best is None or min(ranks) < best[0]):
                best = (min(ranks), Wheel(requirement, filename, wheel["url"], digest))
        if best is None:
            raise ValueError(f"{requirement} has no locked wheel for this platform")
        plan.append(best[1])
    return sorted(plan, key=lambda wheel: wheel.filename)


def _verified(path: Path, digest: str) -> bool:
    return path.is_file() and hashlib.sha256(path.read_bytes()).hexdigest() == digest


def build_wheelhouse(
    plan: Iterable[Wheel], out: Path, cache: Path, fetch: Callable[[str], bytes]
) -> None:
    """Copy each planned wheel into a new folder, from the cache or fetched, checked by hash."""
    out.mkdir(parents=True, exist_ok=False)
    cache.mkdir(parents=True, exist_ok=True)
    for wheel in plan:
        cached = cache / wheel.filename
        if not _verified(cached, wheel.sha256):
            data = fetch(wheel.url)
            if hashlib.sha256(data).hexdigest() != wheel.sha256:
                raise ValueError(f"{wheel.filename} does not match the lock")
            partial = cache / (wheel.filename + ".partial")
            partial.write_bytes(data)
            partial.replace(cached)
        (out / wheel.filename).write_bytes(cached.read_bytes())


def _fetch(url: str) -> bytes:
    if not url.startswith("https://"):
        raise ValueError(f"Refusing a wheel address that is not https: {url}")
    with urllib.request.urlopen(url, timeout=120) as response:  # noqa: S310 - https only
        data: bytes = response.read()
    return data


def _findings_for(section: str, path: Path, root: Path = ROOT) -> Findings:
    text = path.read_text(encoding="utf-8")
    if section == "ruff-lint":
        return lint_findings(text, root)
    if section == "ruff-format":
        return format_findings(text, root)
    return mypy_findings(text, root)


def _baseline_command(args: argparse.Namespace) -> int:
    current = _findings_for(args.section, args.findings)
    if args.update:
        update_baseline(args.baseline, args.section, current)
        print(f"{args.section}: baseline recorded with {sum(current.values())} findings")
        return 0
    result = compare(current, load_baseline(args.baseline, args.section))
    total = sum(current.values())
    if result.passed:
        print(f"{args.section}: {total} kept findings, as recorded by file and rule")
        return 0
    for file, rule, before, after in result.grown:
        print(f"{args.section}: NEW {file} {rule}: {before} recorded, {after} now")
    for file, rule, before, after in result.shrunk:
        print(f"{args.section}: FEWER {file} {rule}: {before} recorded, {after} now")
    if result.shrunk and not result.grown:
        print(
            f"{args.section}: findings shrank. Record it with: "
            f"scripts/gate_support.py baseline {args.section} --findings <log> --update"
        )
    return 1


def _counts_command(args: argparse.Namespace) -> int:
    if args.kind == "junit":
        counts = junit_counts(args.output)
    else:
        counts = tap_counts(args.output.read_text(encoding="utf-8"))
    floors = count_floors(_read_baseline(args.baseline)["counts"])
    problems = check_counts(args.name, counts, floors)
    print(f"{args.name}: " + ", ".join(f"{key} {value}" for key, value in counts.items()))
    for problem in problems:
        print(problem)
    return 1 if problems else 0


def _wheelhouse_command(args: argparse.Namespace) -> int:
    import tomllib

    from packaging.markers import default_environment
    from packaging.tags import sys_tags

    lock = tomllib.loads(args.lock.read_text(encoding="utf-8"))
    environment = {key: str(value) for key, value in default_environment().items()}
    plan = plan_wheelhouse(
        args.export.read_text(encoding="utf-8"), lock, list(sys_tags()), environment
    )
    build_wheelhouse(plan, args.out, args.cache, _fetch)
    print(f"{len(plan)} locked wheels for this platform in {args.out}")
    return 0


def _browser_command(args: argparse.Namespace) -> int:
    manifest = {
        "check": args.checks,
        "rehearsal": args.rehearsals,
        "walk-through": args.walkthrough,
        "breakage": args.breakage,
    }
    problems = browser_problems(args.directory, manifest)
    for problem in problems:
        print(problem)
    if not problems:
        print(
            f"{sum(map(len, manifest.values()))} browser files: "
            + ", ".join(f"{len(names)} {kind}" for kind, names in manifest.items())
        )
    return 1 if problems else 0


def _filter_command(args: argparse.Namespace) -> int:
    count = filter_archive(sys.stdin.buffer, sys.stdout.buffer)
    print(f"{count} archive members, none restricted", file=sys.stderr)
    return 0


def _stage_command(args: argparse.Namespace) -> int:
    paths = [p for p in sys.stdin.buffer.read().decode("utf-8").split("\0") if p]
    count = stage(args.root, paths, args.destination)
    print(
        f"{count} release files staged; {len(paths) - len(release_files(paths))} restricted left out"
    )
    return 0


def _metadata_command(args: argparse.Namespace) -> int:
    rows = scan_metadata(args.report, args.prefix)
    args.out.write_text(json.dumps(rows, indent=1) + "\n", encoding="utf-8")
    for row in rows:
        print(f"{row['rule']} {row['file']}:{row['line']}")
    return 0


def _manifest(path: Path | None) -> list[str]:
    if path is None:
        return []
    return [name for name in path.read_bytes().decode("utf-8").split("\0") if name]


def _report(found: Sequence[tuple[str, str]], where: str) -> int:
    for name, kind in found:
        print(f"Environment value ({kind}) in {where}: {name}")
    return 1 if found else 0


def _evidence_command(args: argparse.Namespace) -> int:
    try:
        if args.remove:
            report = remove_rejected_evidence(args.evidence, args.root)
            for line in report.lines:
                print(line)
            if report.failed:
                print("Not cleared: rejected evidence could not all be removed")
                return UNCERTIFIED
            if report.removed:
                return 1
            print("No environment value in the evidence")
            return 0
        found = evidence_value_leaks(args.evidence, args.root)
    except Uncertified as error:
        print(f"Not cleared: {error}")
        return UNCERTIFIED
    if not found:
        print("No environment value in the evidence")
    return _report(found, "evidence")


def _release_values_command(args: argparse.Namespace) -> int:
    try:
        found = release_value_leaks(args.root, _manifest(args.manifest), args.reference)
    except Uncertified as error:
        print(f"Not checked: {error}")
        return UNCERTIFIED
    if found:
        print("Stop for the owner (10-RULES.md section 4; rule 17): an environment value is")
        print("outside source-of-truth/AZURE_INVENTORY.md. Only the path and class are shown.")
        return _report(found, "a release file")
    print("No environment value outside the inventory")
    return 0


def _receipt_command(args: argparse.Namespace) -> int:
    write_receipt(args.directory, args.directory / RECEIPT)
    return 0


def _publish_command(args: argparse.Namespace) -> int:
    try:
        publish_cleared(args.quarantine, args.out, args.root, expect_exit=args.expect_exit)
    except Uncertified as error:
        print(f"Discarded, not published: {error}")
        return UNCERTIFIED
    print(f"Cleared and published to {args.out}")
    return 0


def _image_contents_command(args: argparse.Namespace) -> int:
    problems = ui_problems(args.dist) + sdk_problems(args.sdk_source, args.sdk_installed)
    for problem in problems:
        print(problem)
    if not problems:
        print("The screens, the five API reference files and every SDK file are in the image")
    return 1 if problems else 0


def _trust_command(args: argparse.Namespace) -> int:
    accepted = args.trusted / "scripts/gate_baseline.json"
    if accepted.is_file():
        problems = trusted_problems(args.candidate, accepted)
        basis = "the accepted baseline"
    else:
        if not (args.lint and args.format and args.mypy):
            print("Accepted history has no baseline: give its measured findings")
            return 2
        measured = {
            "ruff-lint": _findings_for("ruff-lint", args.lint, args.trusted),
            "ruff-format": _findings_for("ruff-format", args.format, args.trusted),
            "mypy": _findings_for("mypy", args.mypy, args.trusted),
        }
        problems = bootstrap_problems(args.candidate, measured)
        basis = "findings measured on accepted history"
    for problem in problems:
        print(problem)
    if not problems:
        print(f"Kept findings are within {basis}, file by file and rule")
    return 1 if problems else 0


def _generated_command(args: argparse.Namespace) -> int:
    # The generators are the repository's own modules, imported from its root.
    sys.path.insert(0, str(args.root.resolve()))
    drift = generated_drift(args.root, _builders())
    for name in drift:
        print(f"Drift: {name} differs from what its generator writes")
    if not drift:
        print(f"{len(_builders())} generated files match a fresh build")
    return 1 if drift else 0


def _breakage_command(args: argparse.Namespace) -> int:
    if args.base or args.head:
        if not (args.base and args.head):
            print("Give both --base and --head")
            return 2
        triggers = range_triggers(args.repo, args.base, args.head)
        if triggers is None:
            print("Nothing changed in the range, which is not evidence of no change")
            return BREAKAGE_NEEDED
    else:
        changed = [name for name in re.split(r"[\0\n]", sys.stdin.read()) if name.strip()]
        if not changed:
            print("No changed path was given, which is not evidence of no change")
            return 2
        triggers = needs_breakage(changed)
    for path in triggers:
        print(f"screen or rehearsal changed: {path}")
    return BREAKAGE_NEEDED if triggers else BREAKAGE_NOT_NEEDED


def _tree_check_command(args: argparse.Namespace) -> int:
    entries = _listing(args.repo, args.tree)
    links: dict[str, str] = {}
    unsafe_names = {problem.split(":")[0] for problem in tree_problems(entries)}
    reader = GitReader(args.repo, args.tree)
    try:
        for mode, _kind, sha, name in _tree_entries(entries):
            # A link's target is a path, read only once the link's own name is known safe.
            if mode == "120000" and name not in unsafe_names:
                target = reader.object(sha)
                links[name] = (target or b"").decode("utf-8", "replace")
    finally:
        reader.close()
    problems = tree_problems(entries, links)
    try:
        values = _reference_values(ROOT)
    except Uncertified:
        values = {}
    for problem in problems:
        print(safe_refusal(problem, values))
    if not problems:
        print(f"{len(entries)} paths in {args.tree[:12]}, none refused")
    return 1 if problems else 0


def _tree_values_command(args: argparse.Namespace) -> int:
    try:
        values = _reference_values(args.reference.resolve())
    except Uncertified as error:
        print(f"Not checked: {error}")
        return UNCERTIFIED
    entries = _listing(args.repo, args.tree)
    if tree_problems(entries):
        print("The tree has refused paths; its blobs are not read")
        return 1
    git = GitReader(args.repo, args.tree)
    try:
        # Names first, then the targets of links whose own names are clear, then contents.
        found = tree_name_leaks(entries, {}, values)
        objects = {name: sha for _mode, _kind, sha, name in _tree_entries(entries)}
        if not found:
            links = {
                name: (git.object(sha) or b"").decode("utf-8", "replace")
                for mode, _kind, sha, name in _tree_entries(entries)
                if mode == "120000"
            }
            found = tree_name_leaks(entries, links, values)
        if not found:
            found = tree_value_leaks(
                tree_selection(entries), lambda name: git.object(objects[name]) or b"", values
            )
    finally:
        git.close()
    if found:
        print("Stop for the owner (10-RULES.md section 4; rule 17): an environment value is")
        print("outside source-of-truth/AZURE_INVENTORY.md. Only the path and class are shown.")
        return _report(found, "a release file")
    print(f"No environment value outside the inventory in {args.tree[:12]}")
    return 0


def _accepted_command(args: argparse.Namespace) -> int:
    import subprocess

    def exists(commit: str) -> bool:
        return (
            subprocess.run(
                ["git", "-C", str(args.repo), "cat-file", "-e", f"{commit}^{{commit}}"],
                capture_output=True,
                timeout=60,
            ).returncode
            == 0
        )

    def is_ancestor(commit: str, head: str) -> bool:
        return (
            subprocess.run(
                ["git", "-C", str(args.repo), "merge-base", "--is-ancestor", commit, head],
                capture_output=True,
                timeout=60,
            ).returncode
            == 0
        )

    record = None
    if args.record is not None:
        try:
            record = json.loads(args.record.read_text("utf-8"))
        except (OSError, ValueError):
            print("The accepted-run record could not be read")
            return 2
    expected = {"repository": args.repository, "branch": args.branch, "pipeline": args.pipeline}
    try:
        commit, kind = choose_accepted(
            args.head, record, expected, is_ancestor=is_ancestor, exists=exists
        )
    except Unverifiable as error:
        print(f"Unverifiable accepted history: {error}")
        return 5
    except NoAcceptedHistory as error:
        print(f"No accepted history: {error}")
        return 2
    print(f"{commit} {kind}")
    return 0


def _fetch_accepted_command(args: argparse.Namespace) -> int:
    """Ask the build service for this pipeline's last successful protected build."""
    import urllib.error
    import urllib.parse

    if args.out.exists() or args.out.is_symlink():
        print(f"{args.out} already exists; only a fresh answer is taken")
        return 2
    query = {
        "definitions": args.definition,
        "branchName": args.branch,
        "resultFilter": "succeeded",
        "statusFilter": "completed",
        "$top": "100",
        "api-version": "7.1",
    }
    scheme = urllib.parse.urlparse(args.api).scheme
    if scheme not in ("https", "file"):
        print("The build service must be reached over https")
        return 2
    expected = {"repository": args.repository, "branch": args.branch, "pipeline": args.pipeline}
    pages: list[Mapping[str, Any]] = []
    token: str | None = None
    try:
        for _ in range(200):
            if scheme == "https":
                page_query = {**query, **({"continuationToken": token} if token else {})}
                address = (
                    f"{args.api.rstrip('/')}/build/builds?{urllib.parse.urlencode(page_query)}"
                )
                request = urllib.request.Request(address)
                job = os.environ.get("SYSTEM_ACCESSTOKEN")
                if job:
                    request.add_header("Authorization", f"Bearer {job}")
            else:
                # Local synthetic answers for the gate's own tests: one file a page, the
                # continuation token in the body where the service puts it in a header.
                request = urllib.request.Request(f"{args.api}.{token}" if token else args.api)
            with urllib.request.urlopen(request, timeout=30) as answer:  # noqa: S310
                body = json.loads(answer.read().decode("utf-8"))
                header = answer.headers.get("x-ms-continuationtoken") if scheme == "https" else None
            pages.append(body)
            token = header or (body.get("continuationToken") if scheme == "file" else None)
            if not token:
                break
        else:
            raise NoAcceptedHistory("The build service gave more pages than are read")
        record = accepted_from_pages(pages, expected)
    except (OSError, ValueError, urllib.error.URLError, NoAcceptedHistory) as error:
        print(f"The lookup is unavailable, so nothing is accepted: {type(error).__name__}")
        return 2
    with args.out.open("x", encoding="utf-8") as stream:
        json.dump(record, stream)
    print(
        "Verified empty history"
        if record.get("history")
        else f"{len(record['commits'])} successful builds over {len(pages)} pages"
    )
    return 0


def _chain_command(args: argparse.Namespace) -> int:
    """Hold kept findings to accepted history at every first-parent step up to HEAD."""
    after = [
        c
        for c in _git(
            args.repo, "rev-list", "--first-parent", "--reverse", f"{args.accepted}..{args.head}"
        )
        .decode()
        .split()
        if c
    ]
    reader = GitReader(args.repo, args.accepted)
    chain = []
    try:
        for commit in [args.accepted, *after]:
            reader.commit = commit
            chain.append((commit, reader("scripts/gate_baseline.json")))
    finally:
        reader.close()
    problems = chain_problems(chain)
    for problem in problems:
        print(problem)
    if not problems:
        print(f"Kept findings only shrink over {len(chain)} commits since accepted history")
    return 1 if problems else 0


def _certified_command(args: argparse.Namespace) -> int:
    return 0 if certified(args.directory) else 1


UNCERTIFIED = 4


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=(__doc__ or "").splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)

    baseline = commands.add_parser("baseline", help="Compare kept findings with the baseline")
    baseline.add_argument("section", choices=SECTIONS)
    baseline.add_argument("--findings", type=Path, required=True)
    baseline.add_argument("--baseline", type=Path, default=BASELINE)
    baseline.add_argument("--update", action="store_true", help="Record fewer findings")
    baseline.set_defaults(run=_baseline_command)

    counts = commands.add_parser("counts", help="Compare a test count with the recorded one")
    counts.add_argument("name")
    counts.add_argument("kind", choices=("junit", "tap"))
    counts.add_argument("output", type=Path)
    counts.add_argument("--baseline", type=Path, default=BASELINE)
    counts.set_defaults(run=_counts_command)

    types = commands.add_parser("rehearsal-types", help="Types the type rehearsal takes")
    types.set_defaults(run=lambda _: print("\n".join(rehearsal_types())) or 0)

    wheels = commands.add_parser("wheelhouse", help="Gather this platform's locked wheels")
    wheels.add_argument("--export", type=Path, required=True)
    wheels.add_argument("--lock", type=Path, default=ROOT / "uv.lock")
    wheels.add_argument("--out", type=Path, required=True)
    wheels.add_argument("--cache", type=Path, required=True)
    wheels.set_defaults(run=_wheelhouse_command)

    browser = commands.add_parser("browser-files", help="Check the gate names each browser file")
    browser.add_argument("--directory", type=Path, default=ROOT / "studio-ui/tests")
    for name in ("checks", "rehearsals", "walkthrough", "breakage"):
        browser.add_argument(f"--{name}", nargs="*", default=[])
    browser.set_defaults(run=_browser_command)

    specs = commands.add_parser("restricted-pathspecs", help="git excludes for restricted paths")
    specs.set_defaults(run=lambda _: print("\n".join(restricted_pathspecs())) or 0)

    names = commands.add_parser("restricted-names", help="File names of restricted paths")
    names.set_defaults(
        run=lambda _: print("\n".join(PurePosixPath(p).name for p in RESTRICTED_PATHS)) or 0
    )

    archive = commands.add_parser(
        "filter-archive", help="Pass a tar stream with no restricted path"
    )
    archive.set_defaults(run=_filter_command)

    staging = commands.add_parser("stage", help="Copy NUL-separated release files for the scan")
    staging.add_argument("--root", type=Path, default=ROOT)
    staging.add_argument("--destination", type=Path, required=True)
    staging.set_defaults(run=_stage_command)

    metadata = commands.add_parser("scan-metadata", help="Keep a scan's rule, file and line")
    metadata.add_argument("--report", type=Path, required=True)
    metadata.add_argument("--prefix", required=True)
    metadata.add_argument("--out", type=Path, required=True)
    metadata.set_defaults(run=_metadata_command)

    evidence = commands.add_parser(
        "evidence-check", help="Name evidence holding environment values"
    )
    evidence.add_argument("--evidence", type=Path, required=True)
    evidence.add_argument("--root", type=Path, default=ROOT)
    evidence.add_argument("--remove", action="store_true", help="Delete each file it names")
    evidence.set_defaults(run=_evidence_command)

    values = commands.add_parser("release-values", help="Environment values outside the inventory")
    values.add_argument("--root", type=Path, default=ROOT)
    values.add_argument("--manifest", type=Path, required=True, help="NUL-separated paths")
    values.add_argument("--reference", type=Path, help="The checkout that holds the inventory")
    values.set_defaults(run=_release_values_command)

    receipt = commands.add_parser("receipt", help="Write a copy's receipt")
    receipt.add_argument("--directory", type=Path, required=True)
    receipt.set_defaults(run=_receipt_command)

    publish = commands.add_parser(
        "publish-cleared", help="Publish a whole, clear copy or discard it"
    )
    publish.add_argument("--quarantine", type=Path, required=True)
    publish.add_argument("--out", type=Path, required=True)
    publish.add_argument("--root", type=Path, default=ROOT)
    publish.add_argument("--expect-exit", type=int, help="The exit the container reported")
    publish.set_defaults(run=_publish_command)

    contents = commands.add_parser("image-contents", help="Check the files copied from an image")
    contents.add_argument("--dist", type=Path, required=True)
    contents.add_argument("--sdk-source", type=Path, required=True)
    contents.add_argument("--sdk-installed", type=Path, required=True)
    contents.set_defaults(run=_image_contents_command)

    trust = commands.add_parser("baseline-trust", help="Hold kept findings to accepted history")
    trust.add_argument("--candidate", type=Path, default=BASELINE)
    trust.add_argument("--trusted", type=Path, required=True, help="The accepted tree")
    trust.add_argument("--lint", type=Path)
    trust.add_argument("--format", type=Path)
    trust.add_argument("--mypy", type=Path)
    trust.set_defaults(run=_trust_command)

    generated = commands.add_parser("generated", help="Regenerate and compare generated files")
    generated.add_argument("--root", type=Path, default=ROOT)
    generated.set_defaults(run=_generated_command)

    breakage = commands.add_parser("needs-breakage", help="Whether a range needs breakage")
    breakage.add_argument("--repo", type=Path, default=Path("."))
    breakage.add_argument("--base", help="The range's start; otherwise paths come on stdin")
    breakage.add_argument("--head")
    breakage.set_defaults(run=_breakage_command)

    tree = commands.add_parser("tree-check", help="Refuse a tree by its names, before any read")
    tree.add_argument("--repo", type=Path, default=Path("."))
    tree.add_argument("--tree", required=True)
    tree.set_defaults(run=_tree_check_command)

    tree_values = commands.add_parser("tree-values", help="Environment values in a tree")
    tree_values.add_argument("--repo", type=Path, default=Path("."))
    tree_values.add_argument("--tree", required=True)
    tree_values.add_argument("--reference", type=Path, required=True)
    tree_values.set_defaults(run=_tree_values_command)

    accepted = commands.add_parser("accepted", help="The commit that is accepted history")
    accepted.add_argument("--repo", type=Path, default=Path("."))
    accepted.add_argument("--head", required=True)
    accepted.add_argument("--record", type=Path, help="A successful run of this pipeline")
    accepted.add_argument("--repository", required=True)
    accepted.add_argument("--branch", required=True)
    accepted.add_argument("--pipeline", required=True)
    accepted.set_defaults(run=_accepted_command)

    fetch = commands.add_parser("fetch-accepted", help="The last successful protected build")
    fetch.add_argument("--api", required=True, help="The project's REST address")
    fetch.add_argument("--definition", required=True, help="This pipeline's definition ID")
    fetch.add_argument("--repository", required=True)
    fetch.add_argument("--branch", required=True)
    fetch.add_argument("--pipeline", required=True)
    fetch.add_argument("--out", type=Path, required=True)
    fetch.set_defaults(run=_fetch_accepted_command)

    chain = commands.add_parser("baseline-chain", help="Findings only shrink along history")
    chain.add_argument("--repo", type=Path, default=Path("."))
    chain.add_argument("--accepted", required=True)
    chain.add_argument("--head", required=True)
    chain.set_defaults(run=_chain_command)

    certified_parser = commands.add_parser("verify-certified", help="Whether a folder is cleared")
    certified_parser.add_argument("directory", type=Path)
    certified_parser.set_defaults(run=_certified_command)

    args = parser.parse_args(argv)
    try:
        result: int = args.run(args)
    except (OSError, ValueError, KeyError, Uncertified) as error:
        print(f"{args.command}: {error}", file=sys.stderr)
        return 1
    return result


if __name__ == "__main__":
    sys.exit(main())
