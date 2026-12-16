"""Exercise both offline parameter plans without an Azure login."""

import json

import pytest

from pipelines.scripts import platform_plan as plan


def values(result):
    return {k: v["value"] for k, v in result["parameters"].items()}


@pytest.mark.parametrize("target", ["sandbox", "vm"])
def test_plan_links_all_passes_with_scoped_identities_and_synthetic_sources(target):
    data = plan.example(target)
    foundation = values(plan.build(target, "foundation", data))
    access = values(plan.build(target, "access", data))
    assert foundation["sandboxShape"] == (target == "sandbox")
    assert foundation["registrySku"] == ("Basic" if target == "sandbox" else "Premium")
    assert ("studioSubnetName" in foundation) == (target == "vm")
    assert foundation["deployMockSource"] and not foundation["separateBrokerEnvironment"]
    assert not access["grantPipelineResourceGroupRole"]
    for phase in ("all", "jobs", "services"):
        app = values(plan.build(target, phase, data))
        assert app["phase"] == phase
        assert app["profile"] == "development" and app["modelAdapter"] == "scripted"
        assert app["sources"] == [
            {"name": "pricing", "adapter": "http-contract", "data": "synthetic"}
        ]
        assert app["names"] == foundation["names"]
        assert app["databaseRoleNames"]["studio"] == foundation["names"]["identities"]["studio"]
        assert app["workspaceId"].endswith("/" + access["workspaceName"])
        assert app["auditWorkspaceId"] != app["workspaceId"]
        assert app["images"]["studio"] == app["images"]["broker"]
        assert access["studioPrincipalId"] == app["studioPrincipalId"]
        assert access["mockSourcePrincipalId"]
        assert app["identities"]["studio"]["clientId"] != access["studioPrincipalId"]
        assert app["keyVaultUri"].endswith("/")


def test_plan_can_stop_before_foundation_or_application_outputs_exist():
    data = plan.example("sandbox")
    del data["application"]
    plan.build("sandbox", "access", data)
    del data["outputs"]
    plan.build("sandbox", "foundation", data)
    with pytest.raises(ValueError):
        plan.build("sandbox", "access", data)


@pytest.mark.parametrize(
    "change",
    [
        lambda d: d["application"].update(databaseName="postgres"),
        lambda d: d.update(target="sandbox"),
        lambda d: d.update(environment="production"),
        lambda d: d.update(prefix="other"),
        lambda d: d["network"].update(studioSubnetName=d["network"]["endpointSubnetName"]),
        lambda d: d["network"].update(virtualNetworkName="elsewhere"),
        lambda d: d["outputs"]["keyVaultUri"].update(value="https://wrong.invalid/"),
        lambda d: d["outputs"]["databaseHost"].update(value="bad@host"),
        lambda d: d["outputs"].pop("workspaceId"),
        lambda d: d["outputs"].update(brokerPrincipalId=d["outputs"]["studioPrincipalId"]),
        lambda d: d["outputs"]["workloadIdentities"]["value"]["broker"].update(id="bad"),
        lambda d: d["application"].update(allowedIpRanges=["0.0.0.0/0"]),
        lambda d: d["application"].update(allowedIpRanges=["bad"]),
        lambda d: d["application"].update(alertEmailAddresses=[]),
        lambda d: d["application"].update(sourceUrls={"pricing": "https://bad.invalid"}),
        lambda d: d["application"]["images"].update(studio="studio:latest"),
        lambda d: d["application"]["images"].update(
            mockSource="mock@" + d["application"]["images"]["studio"].split("@")[1]
        ),
    ],
)
def test_crossed_or_unsafe_settings_fail(change):
    data = plan.example("vm")
    change(data)
    with pytest.raises(ValueError):
        plan.build("vm", "services", data)


def test_cli_private_output_no_replacement_no_value_leaks(tmp_path, capsys):
    folder = tmp_path / "plan"
    args = ["--target", "sandbox", "--out", str(folder)]
    assert plan.main(args) == 0
    assert not folder.stat().st_mode & 0o077
    assert plan.main(args) != 0
    path = folder / "example.json"
    data = json.loads(path.read_text())
    data["application"]["images"]["studio"] = "forbidden-private-input"
    path.write_text(json.dumps(data))
    other = tmp_path / "invalid"
    assert plan.main(["--target", "sandbox", "--input", str(path), "--out", str(other)]) != 0
    assert not other.exists()
    assert "forbidden-private-input" not in capsys.readouterr().err


def test_foundation_and_applications_supply_downstream_contract():
    foundation = (plan.PLATFORM / "foundation.bicep").read_text()
    for name in plan.example("vm")["outputs"]:
        assert f"output {name} " in foundation
    apps = (plan.PLATFORM / "applications.bicep").read_text()
    broker = apps.split("module brokerApp ", 1)[1].split("module studioApp ", 1)[0]
    assert "dependsOn: [" in broker and "mockSourceApp" in broker


def test_operational_alerts_use_the_emitted_console_schema():
    from workflow_studio_server.telemetry import Telemetry

    alerts = (plan.PLATFORM / "modules/alerts.bicep").read_text()
    env = (plan.PLATFORM / "modules/container-environment.bicep").read_text()
    assert "logAnalyticsDestinationType: 'Dedicated'" in env
    records = []
    sink = Telemetry(records.append)
    sink.writer(True)
    sink.queue(81)
    sink.worker_restart()
    for event in records:
        assert f'record.event == "{event["event"]}"' in alerts
    assert "record.depth" in alerts and "record.writer" in alerts
    assert 'record.event == "generic_queue"' in alerts
    assert "parse_json(Log)" in alerts and "ContainerAppName_s" not in alerts


def test_deployment_parameters_use_private_temporaries_and_cleanup_on_failure():
    template = (plan.PLATFORM.parents[1] / "pipelines/templates/arm-deploy.yml").read_text()
    assert "umask 077" in template and "mktemp -d" in template
    assert template.index("trap ") < template.index('> "$work/identifiers.json"')


def test_compiler_contract_checks_required_fields_native_types_and_choices():
    compiled = {
        "parameters": {
            "phase": {"type": "string", "allowedValues": ["all"]},
            "qty": {"type": "int", "defaultValue": 1},
        }
    }
    for bad in (
        {},
        {"phase": "x"},
        {"phase": "all", "qty": True},
        {"phase": "all", "extra": "value"},
    ):
        with pytest.raises(ValueError):
            plan.match_compiled(compiled, {"parameters": {k: {"value": v} for k, v in bad.items()}})
    plan.match_compiled(compiled, {"parameters": {"phase": {"value": "all"}}})


def test_scope_length_must_fit_the_hosted_api():
    data = plan.example("vm")
    data["application"]["entraApiScope"] = "S" * 65
    with pytest.raises(ValueError):
        plan.build("vm", "services", data)


def test_roles_use_administration_database_then_grant_on_product_database():
    sql = (plan.PLATFORM / "database-roles.sql").read_text()
    switch = sql.index(r"\connect -reuse-previous=on :database")
    assert sql.index("current_database() = 'postgres'") < sql.index("SELECT format(")
    assert sql.index("pgaadauth_list_principals(false)") < switch
    assert "SELECT rolname AS rolename" in sql
    assert switch < sql.index("current_database() = :'database'") < sql.index("ALTER SCHEMA")
    assert sql.index("BEGIN;") < sql.index("ALTER SCHEMA") < sql.index("COMMIT;")
