"""Lane 8A's first deliverable: the list for the customer's platform team (IN-10;
07-INFRASTRUCTURE.md sections 4 and 6; 09-GATES.md section 3, "Platform and DevOps")."""

from __future__ import annotations

import re

import pytest

from deploy.tests.paper_lane_support import PLATFORM, environment_values, read

LIST = PLATFORM / "platform-team-input-list.md"


@pytest.fixture(scope="module")
def text() -> str:
    assert LIST.is_file(), "the platform team's list is lane 8A's first deliverable"
    return read(LIST)


REQUIRED = {
    "three new subnets, named for what they hold": [
        "Development studio environment subnet",
        "Test studio environment subnet",
        "Test broker environment subnet",
    ],
    "delegation to the container platform": ["Microsoft.App/environments"],
    "attachment to the outbound gateway": ["outbound gateway"],
    "security-group rules for each subnet": ["Inbound", "Outbound", "service tag"],
    "the two ways to govern private endpoints": [
        "Option A",
        "Option B",
        "private endpoint network policies",
    ],
    "private name zones": [
        "database service",
        "key vault service",
        "registry",
        "internal container environment",
    ],
    "writing each endpoint's name into its zone": ["private endpoint", "zone group"],
    "the agents' one outbound address": ["pipeline agents", "outbound address"],
    "test's pipeline identity and connection made before the first pass": [
        "service connection",
        "before the first pass",
    ],
    "the right to join the subnets": ["join"],
    "resource groups for development, test and the pipeline's own resources": [
        "resource group for development",
        "resource group for test",
        "pipeline's own resources",
    ],
    "removal dates": ["removal date"],
    "headroom in the region's limit on container environments": ["container environments", "limit"],
    "a public address on a network-joined environment": ["public address"],
    "just-in-time elevation": ["just-in-time"],
    "a project, repository, feed and agent pool": ["Azure DevOps", "feed", "agent pool"],
    "whether the program's resources must be Terraform": ["Terraform"],
    "production's firewall by name": ["by name", "production"],
    "sizes with room to double": ["room to double"],
}


@pytest.mark.parametrize("what", sorted(REQUIRED))
def test_list_asks_for(text: str, what: str) -> None:
    lowered = text.lower()
    missing = [needle for needle in REQUIRED[what] if needle.lower() not in lowered]
    assert not missing, f"the list does not ask for {what}: missing {missing}"


def test_list_names_every_subnet_by_placeholder_not_by_value(text: str) -> None:
    placeholders = set(re.findall(r"<<[a-z0-9-]+>>", text))
    for needed in (
        "<<development-studio-subnet>>",
        "<<test-studio-subnet>>",
        "<<test-broker-subnet>>",
        "<<corporate-ranges>>",
        "<<pipeline-agent-outbound-address>>",
    ):
        assert needed in placeholders, needed


def test_list_holds_no_environment_value(text: str) -> None:
    assert environment_values(text) == []


def test_list_says_what_the_program_creates_and_what_it_does_not(text: str) -> None:
    lowered = text.lower()
    assert "the program creates no network" in lowered
    assert "changes nothing of the network" in lowered
    assert "attached file" in lowered, "ID-12: requests go as an attached file"


def test_every_row_says_what_waits_and_what_the_build_does_meanwhile(text: str) -> None:
    assert text.count("Meanwhile") >= 3
    assert "development runs in the sandbox's shape" in text.lower()
