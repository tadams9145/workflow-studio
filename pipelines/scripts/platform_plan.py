"""Prepare synthetic development parameters locally. No Azure client or credentials."""

import argparse
import ipaddress
import json
import re
import sys
import uuid
from pathlib import Path

from . import pipeline_support as support

PLATFORM = Path(__file__).resolve().parents[2] / "deploy/platform"
TARGETS = ("sandbox", "vm")
PHASES = ("foundation", "access", "all", "jobs", "services")
WORKLOADS = ("studio", "broker", "migrate", "rotateKey", "mockSource")
NETWORK = {
    "networkResourceGroupName",
    "virtualNetworkName",
    "studioSubnetName",
    "endpointSubnetName",
}
SIGNALS = (
    "appInsightsConnectionString",
    "auditWorkspaceId",
    "auditDcrId",
    "auditIngestionEndpoint",
)


def require(ok, field):
    if not ok:
        raise ValueError(field)


def guid(value):
    require(str(uuid.UUID(value)) == value and uuid.UUID(value).int, "identifier")
    return value


def names_for(prefix):
    def names(*keys):
        return {key: f"{prefix}-{key.lower()}" for key in keys}

    return {
        **names(
            "workspace", "appInsights", "anchorRule", "postgres", "studioEnvironment", "actionGroup"
        ),
        "registry": prefix + "acr",
        "keyVault": prefix + "-vault",
        "identities": {k: v + "-id" for k, v in names(*WORKLOADS, "pipeline").items()},
        "apps": names("studio", "broker", "mockSource"),
        "jobs": names("migrate", "rotateKey"),
        "endpoints": {k: v + "-pe" for k, v in names("database", "keyVault", "registry").items()},
    }


def context(target, data):
    required = {"target", "prefix", "subscription", "group", "location", "network"}
    require(required <= data.keys() <= required | {"outputs", "application"}, "input fields")
    require(target in TARGETS and target == data["target"], "target")
    require(re.fullmatch("[a-z][a-z0-9]{3,11}", data["prefix"]), "prefix")
    require(re.fullmatch("[a-z][a-z0-9]{1,31}", data["location"]), "location")
    network = data["network"]
    require(
        isinstance(network, dict) and network.keys() == (NETWORK if target == "vm" else set()),
        "network",
    )
    for name in [data["group"], *network.values()]:
        require(re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_-]{0,62}", name), "resource name")
    if network:
        require(
            network["studioSubnetName"].lower() != network["endpointSubnetName"].lower(), "subnets"
        )
    return {
        "resourceGroupId": f"/subscriptions/{guid(data['subscription'])}/resourceGroups/{data['group']}",
        "location": data["location"],
        "environment": "development",
        "names": names_for(data["prefix"]),
        "network": dict(network),
        "sandboxShape": target == "sandbox",
        "deployMockSource": True,
        "separateBrokerEnvironment": False,
    }


def bindings(ctx):
    names = ctx["names"]
    base = ctx["resourceGroupId"] + "/providers/"
    resources = {
        "workspaceId": base + "Microsoft.OperationalInsights/workspaces/" + names["workspace"],
        "keyVaultUri": "https://" + names["keyVault"] + ".vault.azure.net/",
        "databaseHost": names["postgres"] + ".postgres.database.azure.com",
        "registryLoginServer": names["registry"] + ".azurecr.io",
    }
    ids = {
        role: base + "Microsoft.ManagedIdentity/userAssignedIdentities/" + names["identities"][role]
        for role in WORKLOADS
    }
    return resources, ids


def example(target):
    """The starter uses fictional outputs. Never transfer these as actual deployment results."""

    def ident(slot):
        return str(uuid.uuid5(uuid.NAMESPACE_DNS, f"{slot}.{target}.example.invalid"))

    data = {
        "target": target,
        "prefix": "labdemo" if target == "sandbox" else "vmdemo",
        "subscription": ident("sub"),
        "group": "example-" + target,
        "location": "eastus",
        "network": {k: "example-" + k for k in NETWORK} if target == "vm" else {},
    }
    ctx = context(target, data)
    resources, ids = bindings(ctx)
    output = {
        "integrationContext": ctx,
        **resources,
        "workloadIdentities": {
            k: {"id": v, **({} if k == "mockSource" else {"clientId": ident(k)})}
            for k, v in ids.items()
        },
        **{k + "PrincipalId": ident(k + "principal") for k in (*WORKLOADS, "pipeline")},
        "appInsightsConnectionString": "InstrumentationKey=" + ident("instrumentation"),
        "auditWorkspaceId": ident("workspace"),
        "auditDcrId": "dcr-" + ident("dcr").replace("-", ""),
        "auditIngestionEndpoint": "https://example.eastus.ingest.monitor.azure.com",
    }
    data["outputs"] = {k: {"value": v} for k, v in output.items()}
    data["application"] = {
        "allowedIpRanges": ["192.0.2.12/32"],
        "alertEmailAddresses": ["operator@example.invalid"],
        "entraApiAudience": ident("api"),
        "entraSpaClientId": ident("api"),
        "entraApiScope": "Studio.Use",
        "entraBrokerAudience": ident("broker-api"),
        "databaseName": "studio",
        "images": {
            "studio": "studio@sha256:" + "a" * 64,
            "mockSource": "mock-source@sha256:" + "b" * 64,
        },
    }
    return data


def downstream(ctx, data):
    require("outputs" in data, "foundation outputs")
    outputs = {key: entry["value"] for key, entry in data["outputs"].items()}
    resources, ids = bindings(ctx)
    require(outputs["integrationContext"] == ctx, "deployment context")
    for key, expected in resources.items():
        require(key in outputs and outputs[key].lower() == expected.lower(), "resource binding")
    principals = {
        k + "PrincipalId": guid(outputs[k + "PrincipalId"]) for k in (*WORKLOADS, "pipeline")
    }
    identities = outputs["workloadIdentities"]
    require(identities.keys() == ids.keys(), "workload identities")
    clients = []
    for role, path in ids.items():
        identity = identities[role]
        require(identity["id"].lower() == path.lower(), "identity resource")
        require(
            identity.keys() == ({"id"} if role == "mockSource" else {"id", "clientId"}),
            "identity fields",
        )
        if role != "mockSource":
            clients.append(guid(identity["clientId"]))
    all_ids = [*clients, *principals.values()]
    require(len(set(all_ids)) == len(all_ids), "identity separation")
    return outputs, principals


def application(data, outputs, profile):
    app = data["application"]
    fields = {
        "databaseName",
        "alertEmailAddresses",
        "allowedIpRanges",
        "entraApiAudience",
        "entraApiScope",
        "entraSpaClientId",
        "entraBrokerAudience",
        "images",
    }
    require(app.keys() == fields, "application fields")
    require(
        re.fullmatch("[a-z][a-z0-9_]{0,62}", app["databaseName"])
        and app["databaseName"]
        not in {"postgres", "template0", "template1", "azure_maintenance", "azure_sys"},
        "database",
    )
    require(re.fullmatch("[A-Za-z][A-Za-z0-9_.-]{0,63}", app["entraApiScope"]), "scope")
    guid(app["entraSpaClientId"])
    require(guid(app["entraApiAudience"]) != guid(app["entraBrokerAudience"]), "audiences")
    ranges = app["allowedIpRanges"]
    require(isinstance(ranges, list) and 1 <= len(ranges) <= 100, "ingress")
    for cidr in ranges:
        require(
            isinstance(cidr, str) and "/" in cidr and ipaddress.IPv4Network(cidr).prefixlen >= 8,
            "ingress",
        )
    emails = app["alertEmailAddresses"]
    require(isinstance(emails, list) and 1 <= len(emails) <= 10, "alert recipients")
    for address in emails:
        require(re.fullmatch(r"[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", address), "alert recipient")
    guid(outputs["auditWorkspaceId"])
    require(re.fullmatch("dcr-[a-f0-9]{32}", outputs["auditDcrId"]), "audit rule")
    require(
        re.fullmatch(
            r"https://[a-zA-Z0-9.-]+\.ingest\.monitor\.azure\.com/?",
            outputs["auditIngestionEndpoint"],
        ),
        "ingestion endpoint",
    )
    require(outputs["appInsightsConnectionString"].startswith("InstrumentationKey="), "telemetry")
    images = app["images"]
    require(
        images.keys() == {"studio", "mockSource"}
        and not support.image_problems(images, "development"),
        "images",
    )
    images = support.deployment_images(images, "development")
    require(not support.source_problems(profile, "development", {}, images), "sources")
    return {**app, "images": images}


def build(target, phase, data):
    """Build exactly one ARM parameter document. Refuse overrides to the synthetic profile."""
    require(phase in PHASES, "phase")
    ctx = context(target, data)
    names = ctx["names"]
    profile = support.synthetic_profile(
        json.loads((PLATFORM / "parameters/development.json").read_text()), {}
    )
    profile["foundation"].update(
        sandboxShape=ctx["sandboxShape"], registrySku="Basic" if ctx["sandboxShape"] else "Premium"
    )
    profile["access"]["grantPipelineResourceGroupRole"] = False
    common = {
        "names": names,
        "location": ctx["location"],
        "tags": {"purpose": "synthetic", "target": target},
    }
    section = phase
    if phase == "foundation":
        params = {**common, **ctx["network"]}
    else:
        outputs, principals = downstream(ctx, data)
        if phase == "access":
            params = {
                **principals,
                **{
                    k + "Name": names[k]
                    for k in ("workspace", "registry", "keyVault", "appInsights", "anchorRule")
                },
            }
        else:
            section = "applications"
            params = {
                **common,
                **application(data, outputs, profile),
                "phase": phase,
                **{
                    k: outputs[k]
                    for k in (
                        *SIGNALS,
                        *bindings(ctx)[0],
                        "studioPrincipalId",
                        "pipelinePrincipalId",
                    )
                },
                "identities": outputs["workloadIdentities"],
                "databaseRoleNames": {k: names["identities"][k] for k in ("studio", "migrate")},
            }
    template = (PLATFORM / f"{section}.bicep").read_text()
    require(params.keys() <= support.template_parameters(template).keys(), "template fields")
    return support.arm_parameters(profile, section, template, params)


def match_compiled(template, document):
    """Check the independent ARM declaration, including required inputs and Bicep enums."""
    types = {"string": str, "bool": bool, "int": int, "array": list, "object": dict}
    declared = template["parameters"]
    params = document["parameters"]
    require(params.keys() <= declared.keys(), "undeclared ARM input")
    for key, definition in declared.items():
        if key not in params:
            require("defaultValue" in definition, "missing ARM input")
            continue
        value = params[key]["value"]
        require(type(value) is types[definition["type"]], "ARM type")
        if "allowedValues" in definition:
            require(value in definition["allowedValues"], "ARM choice")
        if "minValue" in definition:
            require(value >= definition["minValue"], "ARM minimum")
        if "maxValue" in definition:
            require(value <= definition["maxValue"], "ARM maximum")


def unique(items):
    require(len(dict(items)) == len(items), "duplicate key")
    return dict(items)


def main(argv=None):
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--target", required=True, choices=TARGETS)
    cli.add_argument("--input", type=Path)
    cli.add_argument("--out", type=Path)
    cli.add_argument("--phase", choices=PHASES)
    args = cli.parse_args(argv)
    try:
        data = (
            json.loads(args.input.read_text(), object_pairs_hook=unique)
            if args.input
            else example(args.target)
        )
        phases = (args.phase,) if args.phase else PHASES
        files = {phase + ".parameters.json": build(args.target, phase, data) for phase in phases}
        if not args.input:
            files["example.json"] = data
        if args.out:
            args.out.mkdir(mode=0o700)
            for name, content in files.items():
                with (args.out / name).open("x") as handle:
                    json.dump(content, handle, indent=2, sort_keys=True)
                    handle.write("\n")
    except (KeyError, AttributeError, ValueError, TypeError, OSError, support.ParameterError):
        print(
            "Plan refused. Check target, inputs, template bindings and fresh destination.",
            file=sys.stderr,
        )
        return 1
    print(args.target, "synthetic development parameters checked:", *phases)
    return 0


if __name__ == "__main__":
    sys.exit(main())
