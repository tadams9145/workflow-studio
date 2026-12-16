"""Production only (07-INFRASTRUCTURE.md sections 4.2 and 8.1; IN-02, IN-03): the spoke network,
API Management, and the gateway's configuration. Lane 8A keeps these modules and creates
nothing with them until the customer names a landing zone.

A source scan. Nothing is compiled or deployed.
"""

from __future__ import annotations

import re
from xml.etree import ElementTree

import pytest

from deploy.tests.paper_lane_support import (
    PLATFORM,
    PRODUCTION_ONLY_FILES,
    declared,
    environment_values,
    module_files,
    read,
    resources,
    strip_comments,
    tree,
)

NETWORK = PLATFORM / "production-network.bicep"
SERVICE = PLATFORM / "modules" / "api-management.bicep"
GATEWAY = PLATFORM / "production-gateway.bicep"
POLICY = PLATFORM / "policies" / "studio-api.xml"


def src(path) -> str:
    assert path.is_file(), f"missing {path.name}"
    return strip_comments(read(path))


def named(text: str, symbol: str):
    found = [item for item in resources(text) if item.symbol == symbol]
    assert len(found) == 1, f"expected one resource {symbol}"
    return found[0]


def test_production_only_files_are_exactly_the_ones_the_other_tests_forbid():
    assert set(PRODUCTION_ONLY_FILES) == {
        "production-network.bicep",
        "api-management.bicep",
        "production-gateway.bicep",
    }
    assert NETWORK.is_file() and SERVICE.is_file() and GATEWAY.is_file()


def test_no_entry_for_development_or_test_pulls_in_a_production_only_file():
    for entry in (
        "foundation.bicep",
        "access.bicep",
        "applications.bicep",
        "pipeline-signing.bicep",
    ):
        text = src(PLATFORM / entry)
        for name in PRODUCTION_ONLY_FILES:
            assert name not in text, f"{entry} uses {name}"
        for module_name in module_files(text):
            assert (PLATFORM / module_name).name not in PRODUCTION_ONLY_FILES, entry


# ---- The spoke network: four subnets, each with its own security group -------------------------


def test_the_spoke_has_four_subnets_each_with_its_own_security_group_and_the_default_route_to_the_hub():
    text = src(NETWORK)
    assert re.search(r"^targetScope\s*=\s*'resourceGroup'", text, re.MULTILINE)
    groups = declared(text, "Microsoft.Network/networkSecurityGroups")
    assert {g.symbol for g in groups} == {
        "studioGroup",
        "brokerGroup",
        "endpointGroup",
        "gatewayGroup",
    }
    network = declared(text, "Microsoft.Network/virtualNetworks")
    assert len(network) == 1
    for subnet in ("studio", "broker", "endpoints", "apim"):
        assert f"name: names.subnets.{subnet}" in network[0].body, subnet
    assert network[0].body.count("networkSecurityGroup: {") == 4
    routes = declared(text, "Microsoft.Network/routeTables")
    assert len(routes) == 1
    assert (
        "addressPrefix: '0.0.0.0/0'" in routes[0].body
        and "nextHopType: 'VirtualAppliance'" in routes[0].body
    )
    assert "nextHopIpAddress: hubFirewallPrivateIp" in routes[0].body
    assert "disableBgpRoutePropagation: true" in routes[0].body
    assert declared(text, "Microsoft.Network/virtualNetworks/virtualNetworkPeerings"), (
        "peered to the customer's hub"
    )


def test_container_subnets_are_delegated_and_each_group_ends_in_deny_all():
    text = src(NETWORK)
    network = declared(text, "Microsoft.Network/virtualNetworks")[0].body
    assert network.count("Microsoft.App/environments") == 2, "the studio and broker subnets only"
    for group in declared(text, "Microsoft.Network/networkSecurityGroups"):
        rule = re.search(r"\{\s*name: 'deny-all-inbound'.*?\n      \}", group.body, re.DOTALL)
        assert rule, f"{group.symbol} has no deny-all-inbound rule"
        assert "priority: 4096" in rule.group(0) and "access: 'Deny'" in rule.group(0), group.symbol
        assert "direction: 'Inbound'" in rule.group(0), group.symbol


def test_the_broker_takes_calls_from_the_studio_subnet_only_and_the_studio_from_the_gateway_only():
    text = src(NETWORK)
    broker = named(text, "brokerGroup").body
    studio = named(text, "studioGroup").body
    assert "sourceAddressPrefix: subnetPrefixes.studio" in broker
    assert "sourceAddressPrefix: subnetPrefixes.apim" in studio
    assert "subnetPrefixes.apim" not in broker
    inbound_part = studio.split("direction: 'Outbound'")[0]
    assert "sourceAddressPrefix: subnetPrefixes.studio" not in inbound_part, (
        "the studio subnet takes no call from itself"
    )
    assert "sourceAddressPrefix: subnetPrefixes.broker" not in inbound_part, "nor from the broker"
    endpoints = named(text, "endpointGroup").body
    assert (
        "sourceAddressPrefixes: [" in endpoints
        and "subnetPrefixes.studio" in endpoints
        and "subnetPrefixes.broker" in endpoints
    )


def test_the_gateway_subnet_takes_calls_from_the_web_application_firewall_only():
    gateway = named(src(NETWORK), "gatewayGroup").body
    assert "sourceAddressPrefix: webApplicationFirewallPrefix" in gateway
    assert "destinationPortRange: '443'" in gateway
    assert "'ApiManagement'" in gateway and "destinationPortRange: '3443'" in gateway, (
        "the service's own management rule"
    )


def test_no_address_in_the_network_template_is_written_down():
    text = read(NETWORK)
    assert environment_values(text) == []
    for parameter in (
        "addressSpace",
        "subnetPrefixes",
        "hubVirtualNetworkId",
        "hubFirewallPrivateIp",
        "webApplicationFirewallPrefix",
    ):
        assert re.search(rf"^param {parameter} ", text, re.MULTILINE), parameter
    for parameter in (
        "addressSpace",
        "hubVirtualNetworkId",
        "hubFirewallPrivateIp",
        "webApplicationFirewallPrefix",
    ):
        assert re.search(rf"^param {parameter} string$", text, re.MULTILINE), (
            f"{parameter} has a default"
        )
    assert re.search(r"^param subnetPrefixes object$", text, re.MULTILINE)


# ---- API Management ------------------------------------------------------------------------------


def test_api_management_is_inside_the_network_on_a_tier_with_a_service_level_and_tls_1_2():
    text = src(SERVICE)
    service = declared(text, "Microsoft.ApiManagement/service")
    assert len(service) == 1
    body = service[0].body
    assert "virtualNetworkType: 'Internal'" in body
    assert "subnetResourceId: subnetId" in body
    assert "name: skuName" in body and re.search(r"param skuName string = 'Premium'", text)
    assert "'External'" not in body, "no public gateway endpoint"
    for protocol in ("Tls10", "Tls11", "Ssl30"):
        assert f"Gateway.Security.Protocols.{protocol}': 'False'" in body, f"gateway {protocol}"
        assert f"Gateway.Security.Backend.Protocols.{protocol}': 'False'" in body, (
            f"backend leg {protocol}"
        )
    assert not declared(text, "Microsoft.ApiManagement/service/loggers")
    assert not declared(text, "Microsoft.ApiManagement/service/diagnostics"), (
        "no body and no Authorization header is logged"
    )
    settings = declared(text, "Microsoft.Insights/diagnosticSettings")
    assert settings and "workspaceId: workspaceId" in settings[0].body, (
        "logs by diagnostic settings, no key"
    )


# ---- The gateway's configuration -----------------------------------------------------------------


def test_gateway_publishes_the_api_with_a_token_and_the_interface_read_only_and_no_health_check():
    text = src(GATEWAY)
    apis = declared(text, "Microsoft.ApiManagement/service/apis")
    assert {a.symbol for a in apis} == {"studioApi", "studioInterface"}
    api = named(text, "studioApi").body
    assert "path: 'api'" in api and "subscriptionRequired: false" in api
    interface = named(text, "studioInterface").body
    assert "subscriptionRequired: false" in interface
    ops = declared(text, "Microsoft.ApiManagement/service/apis/operations")
    interface_methods = {
        m
        for o in ops
        if "parent: studioInterface" in o.body
        for m in re.findall(r"method: '([A-Z]+)'", o.body)
    }
    assert interface_methods == {"GET", "HEAD"}, "the interface's files are read-only"
    assert not re.search(r"healthz|/health|readyz", text, re.IGNORECASE), (
        "the health check is not published"
    )
    assert "loadTextContent('policies/studio-api.xml')" in text
    policy = declared(text, "Microsoft.ApiManagement/service/apis/policies")
    assert policy and "format: 'rawxml'" in policy[0].body
    for name in ("tenant-id", "api-audience"):
        assert f"name: '{name}'" in text, "the policy reads named values, which are not secret"
    assert not re.search(r"secret\s*:\s*true", text)


def test_policy_checks_the_token_adds_headers_and_never_caches_retries_or_logs_a_body():
    xml = read(POLICY)
    ElementTree.fromstring(xml)  # well formed
    lowered = xml.lower()
    assert "<validate-jwt" in xml and "{{tenant-id}}" in xml and "{{api-audience}}" in xml
    assert "RS256" in xml or "openid-config" in lowered
    assert 'name="Strict-Transport-Security"' in xml
    assert 'name="x-request-id"' in lowered or 'name="X-Request-Id"' in xml
    for forbidden in (
        "<cache-lookup",
        "<cache-store",
        "<retry",
        "<log-to-eventhub",
        "<trace",
        "context.request.body",
        "<set-body>@(context.request",
    ):
        assert forbidden not in lowered, forbidden
    assert "content-security-policy" not in lowered, (
        "the application's policy is passed through untouched"
    )
    assert "<rate-limit-by-key" in xml and "oid" in xml, (
        "a first limit for each caller, by object id"
    )
    assert "<on-error>" in xml and "<set-body>" in xml, (
        "the gateway's own errors use the application's shape"
    )


def test_the_policy_passes_the_token_on_unchanged():
    xml = read(POLICY)
    assert 'set-header name="Authorization"' not in xml
    assert "<authentication-" not in xml, (
        "the gateway signs in as nobody: the application checks the caller's own token"
    )
    assert "<validate-jwt" in xml and 'header-name="Authorization"' in xml
    assert "output-token-variable-name" not in xml, "the token is not copied into a variable"


@pytest.mark.parametrize("path", (NETWORK, SERVICE, GATEWAY))
def test_production_files_close_and_hold_no_identifier_or_secure_parameter(path):
    text = read(path)
    resources(strip_comments(text))
    assert environment_values(text) == []
    assert "@secure()" not in text


def test_every_bicep_file_in_the_tree_is_still_accounted_for():
    names = {p.name for p in tree(PLATFORM, ".bicep")}
    assert PRODUCTION_ONLY_FILES and set(PRODUCTION_ONLY_FILES) <= names
