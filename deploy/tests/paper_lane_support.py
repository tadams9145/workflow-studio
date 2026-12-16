"""Shared helpers for the static scans of lane 8A's templates and lane 8B's pipeline files.

Nothing here compiles a template, signs in to anything or opens a socket. The templates and
the pipeline files are read as text. A compiled-template check is a hosted prerequisite
(deploy/platform/HOSTED-PREREQUISITES.md).
"""

from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PLATFORM = ROOT / "deploy" / "platform"
PIPELINES = ROOT / "pipelines"

GUID = re.compile(
    r"\b[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}\b"
)
ADDRESS = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?:/\d{1,2})?(?![\w.])")
EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}\b")
RESOURCE_PATH = re.compile(r"/subscriptions/", re.IGNORECASE)

# Built-in Azure role definition IDs are public constants (05-PLAN.md check PC-05 lets them
# through by a short named list). Each is listed here with the role it names, and a template
# may use no other GUID.
BUILT_IN_ROLES = {
    "7f951dda-4ed3-4680-a7ca-43fe172d538d": "AcrPull",
    "8311e382-0749-4cb8-b61a-304f252e45ec": "AcrPush",
    "4633458b-17de-408a-b874-0445c86b69e6": "Key Vault Secrets User",
    "b86a8fe4-44ce-4948-aee5-eccb2c155cd7": "Key Vault Secrets Officer",
    "12338af0-0e69-4776-bea7-57ae8d297424": "Key Vault Crypto User",
    "3913510d-42f4-4e42-8a64-420c390055eb": "Monitoring Metrics Publisher",
    "b24988ac-6180-42a0-ab88-20f7382dd24c": "Contributor",
    "acdd72a7-3385-48ef-bd42-f606fba81ae7": "Reader",
}

# RFC 5737 documentation ranges: the only addresses an example in this repository may use.
# "0.0.0.0" is the vendor's marker for "addresses inside Azure" in a database firewall rule,
# and names no address of the customer's.
DOCUMENTATION_PREFIXES = ("192.0.2.", "198.51.100.", "203.0.113.", "0.0.0.0")

# Four-part numbers that are not addresses: the content version of an ARM parameter file.
NOT_ADDRESSES = {"1.0.0.0"}

# Resource types that belong to the customer's platform team below production (IN-10;
# 07-INFRASTRUCTURE.md section 7, rule 7). A template for development or test may refer to
# one with `existing` and may never declare one. `privateEndpoints` are the program's own.
PLATFORM_TEAM_TYPES = (
    "Microsoft.Network/virtualNetworks",
    "Microsoft.Network/networkSecurityGroups",
    "Microsoft.Network/routeTables",
    "Microsoft.Network/privateDnsZones",
    "Microsoft.Network/natGateways",
    "Microsoft.Network/publicIPAddresses",
    "Microsoft.Network/virtualNetworks/subnets",
    "Microsoft.Network/virtualNetworks/virtualNetworkPeerings",
    "Microsoft.Network/azureFirewalls",
    "Microsoft.ApiManagement/service",
)

# Files that exist for production only. No entry point for development or test may use them.
PRODUCTION_ONLY_FILES = (
    "production-network.bicep",
    "api-management.bicep",
    "production-gateway.bicep",
)


def read(path: Path) -> str:
    return path.read_text(encoding="utf-8")


class Resource:
    """A resource declaration read from Bicep text: its symbol, type, API version, whether it
    is only a reference (`existing`), and its body text."""

    def __init__(self, symbol: str, type_name: str, api: str, existing: bool, body: str) -> None:
        self.symbol = symbol
        self.type = type_name
        self.api = api
        self.existing = existing
        self.body = body

    def __repr__(self) -> str:  # pragma: no cover - for failure messages
        return f"Resource({self.symbol!r}, {self.type!r}, existing={self.existing})"


_RESOURCE_HEAD = re.compile(
    r"^resource\s+(\w+)\s+'([^'@]+)@([^']+)'(\s+existing)?\s*=\s*(?:if\s*\([^\n]*\)\s*)?(?=[\{\[])",
    re.MULTILINE,
)


def _balanced(text: str, start: int) -> str:
    """The text from an opening brace or bracket to its match, skipping quoted strings."""
    opener = text[start]
    closer = {"{": "}", "[": "]"}[opener]
    depth = 0
    in_string = False
    index = start
    while index < len(text):
        char = text[index]
        if in_string:
            if char == "\\":
                index += 1
            elif char == "'":
                in_string = False
        elif char == "'":
            in_string = True
        elif char in "{[":
            depth += 1
        elif char in "}]":
            depth -= 1
            if depth == 0:
                assert char == closer, f"unbalanced {opener} in template text"
                return text[start : index + 1]
        index += 1
    raise AssertionError("a declaration is never closed")


def resources(text: str) -> list[Resource]:
    found: list[Resource] = []
    for match in _RESOURCE_HEAD.finditer(text):
        found.append(
            Resource(
                match.group(1),
                match.group(2),
                match.group(3),
                bool(match.group(4)),
                _balanced(text, match.end()),
            )
        )
    return found


def declared(text: str, type_name: str) -> list[Resource]:
    return [item for item in resources(text) if item.type == type_name and not item.existing]


def strip_comments(text: str) -> str:
    """Bicep text without `//` and `/* */` comments, leaving quoted strings alone (a string
    may hold `//`, as `api://` does)."""
    out: list[str] = []
    index = 0
    in_string = False
    while index < len(text):
        char = text[index]
        pair = text[index : index + 2]
        if in_string:
            out.append(char)
            if char == "\\" and index + 1 < len(text):
                out.append(text[index + 1])
                index += 1
            elif char == "'":
                in_string = False
        elif char == "'":
            in_string = True
            out.append(char)
        elif pair == "//":
            while index < len(text) and text[index] != "\n":
                index += 1
            continue
        elif pair == "/*":
            end = text.find("*/", index + 2)
            index = len(text) if end == -1 else end + 2
            continue
        else:
            out.append(char)
        index += 1
    return "".join(out)


def module_files(text: str) -> list[str]:
    """The files a template pulls in as modules."""
    return re.findall(r"^module\s+\w+\s+'([^']+)'", text, flags=re.MULTILINE)


def tree(directory: Path, *suffixes: str) -> list[Path]:
    return sorted(
        path
        for path in directory.rglob("*")
        if path.is_file()
        and (not suffixes or path.suffix in suffixes)
        and "tests" not in path.parts
    )


def environment_values(text: str) -> list[str]:
    """Shapes that identify an environment: GUIDs (but built-in roles), addresses (but
    documentation ranges), e-mail addresses and resource paths."""
    found: list[str] = []
    for match in GUID.finditer(text):
        if match.group(0).lower() not in BUILT_IN_ROLES:
            found.append(match.group(0))
    for match in ADDRESS.finditer(text):
        value = match.group(0)
        if not value.startswith(DOCUMENTATION_PREFIXES) and value not in NOT_ADDRESSES:
            found.append(value)
    found.extend(EMAIL.findall(text))
    found.extend(RESOURCE_PATH.findall(text))
    return found
