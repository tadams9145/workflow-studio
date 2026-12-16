"""The audit anchor stream's declarations (06-SPECS.md section 5; connections C-11 and C-21 in
04-ARCHITECTURE.md section 5; SE-03; 07-INFRASTRUCTURE.md sections 5, 7 and 9).

Lane 7E proposed the contract these tests pin: a custom table written through a data collection
rule, one stream, six columns, three settings, and two roles. They hold every template that has
to agree with it, and the alerts that watch it from outside. Source text only: nothing is
compiled, nothing is sent, nothing is read from a workspace, and no value is a real one.
"""

from __future__ import annotations

import json
import re

from deploy.tests.paper_lane_support import (
    PLATFORM,
    declared,
    environment_values,
    read,
    resources,
    strip_comments,
)

MONITORING = PLATFORM / "modules" / "monitoring.bicep"
ACCESS = PLATFORM / "access.bicep"
FOUNDATION = PLATFORM / "foundation.bicep"
APPLICATIONS = PLATFORM / "applications.bicep"
ALERTS = PLATFORM / "modules" / "alerts.bicep"
SETTINGS = PLATFORM / "setting-names.json"
TELEMETRY = PLATFORM / "telemetry-names.json"
CONTRACT = PLATFORM / "audit-anchors.md"

TABLE = "StudioAuditAnchors_CL"
STREAM = "Custom-StudioAuditAnchors_CL"
COLUMNS = [
    ("TimeGenerated", "datetime"),
    ("StoreId", "string"),
    ("Team", "string"),
    ("Sequence", "long"),
    ("Hash", "string"),
    ("Entry", "string"),
]
AUDIT_SETTINGS = {
    "auditWorkspaceId": "STUDIO_AUDIT_WORKSPACE_ID",
    "auditIngestionEndpoint": "STUDIO_AUDIT_INGESTION_ENDPOINT",
    "auditDcrId": "STUDIO_AUDIT_DCR_ID",
}


def src(path) -> str:
    assert path.is_file(), path.name
    return strip_comments(read(path))


def param_default(text: str, name: str) -> str:
    match = re.search(rf"^param {name} string = '([^']*)'$", text, re.MULTILINE)
    assert match, f"{name} has no string default"
    return match.group(1)


def columns_in(text: str) -> list[tuple[str, str]]:
    block = re.search(r"^var anchorColumns = \[(.*?)^\]", text, re.MULTILINE | re.DOTALL).group(1)
    return re.findall(r"\{ name: '(\w+)', type: '(\w+)' \}", block)


# ---- The table and the rule that writes it (monitoring.bicep) ----------------------------------


def test_the_anchor_table_is_a_custom_table_with_exactly_the_six_columns_and_the_audit_retention():
    text = src(MONITORING)
    assert param_default(text, "anchorTableName") == TABLE
    assert columns_in(text) == COLUMNS
    table = declared(text, "Microsoft.OperationalInsights/workspaces/tables")
    assert len(table) == 1
    body = table[0].body
    assert "name: anchorTableName" in body and "columns: anchorColumns" in body
    assert (
        "retentionInDays: auditRetentionInDays" in body
        and "totalRetentionInDays: auditRetentionInDays" in body
    )
    assert "AppEvents" not in text, "the anchors are no longer assumed to arrive as custom events"


def test_the_rule_is_a_direct_rule_with_one_stream_declared_from_the_same_columns_and_one_flow():
    text = src(MONITORING)
    rules = declared(text, "Microsoft.Insights/dataCollectionRules")
    assert len(rules) == 1
    body = rules[0].body
    assert "kind: 'Direct'" in body
    assert "'${anchorStreamName}': {" in body and "columns: anchorColumns" in body
    assert "var anchorStreamName = 'Custom-${anchorTableName}'" in text
    assert "workspaceResourceId: workspace.id" in body
    flow = re.search(r"dataFlows: \[(.*?)\n    \]", body, re.DOTALL).group(1)
    assert (
        flow.count("streams:") == 1 and "streams: [\n          anchorStreamName\n        ]" in flow
    )
    assert "outputStream: anchorStreamName" in flow
    assert "transformKql: 'source'" in flow, "no transformation: what is sent is what is kept"
    assert (
        "dataCollectionEndpointId: empty(dataCollectionEndpointId) ? null : dataCollectionEndpointId"
        in body
    )
    assert "ampl" not in body, "nothing on this path samples"


def test_the_rule_waits_for_the_table_it_writes_and_the_table_for_the_workspace():
    text = src(MONITORING)
    rule = declared(text, "Microsoft.Insights/dataCollectionRules")[0].body
    assert re.search(r"dependsOn: \[\s*anchorTable\s*\]", rule), (
        "the rule is made after the table it writes"
    )
    assert (
        "parent: workspace"
        in declared(text, "Microsoft.OperationalInsights/workspaces/tables")[0].body
    )


def test_monitoring_hands_back_the_three_values_studio_needs_and_nothing_secret():
    text = src(MONITORING)
    assert re.search(
        r"^output workspaceCustomerId string = workspace\.properties\.customerId$",
        text,
        re.MULTILINE,
    )
    assert re.search(
        r"^output anchorRuleImmutableId string = anchorRule\.properties\.immutableId$",
        text,
        re.MULTILINE,
    )
    assert re.search(r"^output anchorIngestionEndpoint string = ", text, re.MULTILINE)
    assert "logsIngestion" in text
    for output in re.findall(r"^output (\w+)", text, re.MULTILINE):
        assert not re.search(
            r"secret|password|token|sharedKey|primaryKey", output, re.IGNORECASE
        ), output


def test_foundation_passes_the_rule_its_name_and_an_optional_endpoint_and_returns_the_three_values():
    text = src(FOUNDATION)
    assert "anchorRuleName: names.anchorRule" in text
    assert re.search(r"^param dataCollectionEndpointId string = ''$", text, re.MULTILINE), (
        "an endpoint on a private link is the platform team's, passed in"
    )
    assert "dataCollectionEndpointId: dataCollectionEndpointId" in text
    for name, source in (
        ("auditWorkspaceId", "monitoring.outputs.workspaceCustomerId"),
        ("auditDcrId", "monitoring.outputs.anchorRuleImmutableId"),
        ("auditIngestionEndpoint", "monitoring.outputs.anchorIngestionEndpoint"),
    ):
        assert re.search(rf"^output {name} string = {re.escape(source)}$", text, re.MULTILINE), name
    assert "anchorRule" in re.search(r"@description\('Every resource name.*?'\)", text).group(0)


# ---- Who may write and who may read (access.bicep) --------------------------------------------------------------


def test_studio_alone_may_write_to_the_rule_and_only_to_the_rule():
    text = src(ACCESS)
    assert re.search(r"^param anchorRuleName string$", text, re.MULTILINE)
    existing = [item for item in resources(text) if item.symbol == "anchorRule"]
    assert (
        existing
        and existing[0].existing
        and existing[0].type == "Microsoft.Insights/dataCollectionRules"
    )
    writers = [
        item
        for item in declared(text, "Microsoft.Authorization/roleAssignments")
        if "scope: anchorRule" in item.body
    ]
    assert [item.symbol for item in writers] == ["studioAnchorWriter"]
    body = writers[0].body
    assert "roles.monitoringMetricsPublisher" in body and "studioPrincipalId" in body
    assert "brokerPrincipalId" not in body and "rotateKeyPrincipalId" not in body
    for item in declared(text, "Microsoft.Authorization/roleAssignments"):
        if "roles.monitoringMetricsPublisher" in item.body:
            assert "scope: anchorRule" in item.body or "scope: appInsights" in item.body, (
                item.symbol
            )


def test_the_reader_role_names_the_same_table_and_the_default_cannot_drift():
    text = src(ACCESS)
    assert param_default(text, "anchorTableName") == TABLE
    assert param_default(src(MONITORING), "anchorTableName") == param_default(
        text, "anchorTableName"
    )


# ---- What studio is told (applications.bicep, setting-names.json) ---------------------------------------------------


def names() -> dict:
    return json.loads(read(SETTINGS))


def test_studio_is_given_the_three_settings_from_values_passed_in_and_no_separate_client_id():
    text = src(APPLICATIONS)
    for parameter in AUDIT_SETTINGS:
        assert re.search(rf"^param {parameter} string$", text, re.MULTILINE), (
            f"{parameter} has a default: it is an identifier"
        )
    block = re.search(r"^var studioSettings = \[(.*?)^\]", text, re.MULTILINE | re.DOTALL).group(1)
    for parameter, key in ((p, p) for p in AUDIT_SETTINGS):
        assert f"{{ name: settingNames.{key}, value: {parameter} }}" in block, parameter
    assert "{ name: settingNames.azureClientId, value: identities.studio.clientId }" in block, (
        "the managed identity's client id is the shared setting"
    )
    assert "auditClientId" not in text and "STUDIO_AUDIT_CLIENT_ID" not in read(SETTINGS)


def test_the_settings_are_named_once_in_the_one_file_and_belong_to_lane_7e():
    data = names()
    for key, name in AUDIT_SETTINGS.items():
        assert data["names"][key] == name and data["state"][key] == "planned lane 7E", key


def test_nothing_sets_the_local_anchor_journal_and_the_broker_is_told_nothing_of_anchors():
    for path in (
        APPLICATIONS,
        SETTINGS,
        PLATFORM / "parameters" / "production.json",
        PLATFORM / "parameters" / "test.json",
    ):
        assert "STUDIO_AUDIT_ANCHOR_FILE" not in read(path), path.name
    broker = re.search(
        r"^var brokerSettings = concat\(\[(.*?)^\], modelGatewaySettings",
        src(APPLICATIONS),
        re.MULTILINE | re.DOTALL,
    ).group(1)
    assert "audit" not in broker.lower()


# ---- The alerts that watch the stream from outside (alerts.bicep, telemetry-names.json) ---------------------------


def test_the_telemetry_names_carry_the_table_the_stream_and_the_columns_the_alerts_read():
    data = json.loads(read(TELEMETRY))["names"]
    assert data["anchorTable"] == TABLE and data["anchorStream"] == STREAM
    assert (
        data["anchorStore"],
        data["anchorTeam"],
        data["anchorSequence"],
        data["anchorHash"],
    ) == (
        "StoreId",
        "Team",
        "Sequence",
        "Hash",
    )
    for gone in ("anchorEvent", "anchorNumber"):
        assert gone not in data, gone
    assert data["anchorTable"] == param_default(src(MONITORING), "anchorTableName")
    assert data["anchorStream"] == "Custom-" + data["anchorTable"]


def rule(name: str) -> str:
    return re.search(rf"name: '{name}'.*?\n  \}}", src(ALERTS), re.DOTALL).group(0)


def test_each_anchor_rule_reads_the_one_table_and_leaves_the_startup_probe_out_by_its_sequence():
    for name in ("anchor-number-backwards", "anchor-two-hashes", "anchor-silence"):
        block = rule(name)
        assert "${telemetryNames.anchorTable}" in block, name
        assert "AppEvents" not in block, name
        assert "${telemetryNames.anchorSequence} > 0" in block, (
            f"{name}: the probe is Sequence 0 and is no anchor"
        )


def test_the_backwards_rule_orders_by_the_original_event_time_per_store_and_team_after_collapsing_repeats():
    """`TimeGenerated` is each delivery's own time (so a window and silence work), and the original
    event time is the `time` member of `Entry`, the same on every copy. The order is read on the
    second: a retry or heartbeat of an old record keeps its place, even when its first delivery is
    outside the window. What this does is shown by test_anchor_alert_semantics.py, which runs this text."""
    backwards = rule("anchor-number-backwards")
    key = "${telemetryNames.anchorStore}, ${telemetryNames.anchorTeam}, ${telemetryNames.anchorSequence}, ${telemetryNames.anchorHash}"
    assert 'extend AnchorTime = todatetime(tostring(parse_json(Entry)["time"]))' in backwards
    assert "isnull(lastWriter) or lastWriter < ago(2m)" in rule("no-writer")
    assert f"summarize AnchorTime = min(AnchorTime) by {key}" in backwards
    assert (
        "order by ${telemetryNames.anchorStore} asc, ${telemetryNames.anchorTeam} asc, AnchorTime asc, "
        "${telemetryNames.anchorSequence} asc"
    ) in backwards, "the number breaks a tie between two anchors made at one time"
    for column in ("anchorSequence", "anchorStore", "anchorTeam"):
        assert f"prev(${{telemetryNames.{column}}})" in backwards, column
    assert (
        "where ${telemetryNames.anchorStore} == previousStore and ${telemetryNames.anchorTeam} == previousTeam "
        "and ${telemetryNames.anchorSequence} < previous"
    ) in backwards, "a step down is judged inside one store and team, and only there"
    assert (
        backwards.index("extend AnchorTime")
        < backwards.index("summarize")
        < backwards.index("order by")
    )
    assert "min(TimeGenerated)" not in backwards and "TimeGenerated asc" not in backwards, (
        "the delivery time is never the order"
    )


def test_the_two_hashes_rule_is_per_store_and_team_and_counts_distinct_hashes_so_a_repeat_is_nothing():
    two = rule("anchor-two-hashes")
    assert "dcount(${telemetryNames.anchorHash})" in two
    assert (
        "by ${telemetryNames.anchorStore}, ${telemetryNames.anchorTeam}, ${telemetryNames.anchorSequence}"
        in two
    )
    assert "| where hashes > 1" in two


def test_the_silence_rule_counts_every_arrival_so_the_hourly_heartbeat_keeps_it_quiet():
    silence = rule("anchor-silence")
    assert "window: 'PT2H'" in silence and "summarize count()" in silence
    for dedupe in ("summarize TimeGenerated", "min(", "distinct", "dcount("):
        assert dedupe not in silence, (
            f"a repeat is exactly what shows the stream is alive: {dedupe}"
        )


# ---- The contract document, for lane 7E --------------------------------------------------------------------------------


def test_the_contract_document_states_every_name_audience_role_and_limit_without_a_value():
    text = read(CONTRACT)
    for needed in (
        TABLE,
        STREAM,
        "STUDIO_AUDIT_WORKSPACE_ID",
        "STUDIO_AUDIT_INGESTION_ENDPOINT",
        "STUDIO_AUDIT_DCR_ID",
        "AZURE_CLIENT_ID",
        "https://monitor.azure.com",
        "https://api.loganalytics.io",
        "Monitoring Metrics Publisher",
        "Sequence = 0",
        "latency",
        "workspaces/tables/data/read",
        "dataCollectionRules/",
        "never sampled",
        "Not checked",
    ):
        assert needed in text, needed
    for column, kind in COLUMNS:
        assert f"| `{column}` | {kind} |" in text, column
    assert environment_values(text) == []


# ---- Studio's startup budget (the adapter's bounded write and read wait comes first) -------------------------------------

STUDIO_APP = PLATFORM / "modules" / "studio-app.bicep"
# Lane 7E: the adapter waits at most this long for a written row to be readable, at start.
ADAPTER_WAIT_SECONDS = 420
# What database and identity I/O may add to it, which this lane does not know: a margin, not a measurement.
IO_MARGIN_SECONDS = 60


def int_default(text: str, name: str) -> int:
    match = re.search(rf"^param {name} int = (\d+)$", text, re.MULTILINE)
    assert match, f"{name} has no integer default"
    return int(match.group(1))


def startup_window() -> int:
    """The least time a container has to become ready before the platform gives up on it: the first
    check, then one period for each further failure it must see."""
    text = src(STUDIO_APP)
    line = next(line for line in text.splitlines() if "type: 'Startup'" in line)
    assert (
        "initialDelaySeconds: startupInitialDelaySeconds" in line
        and "periodSeconds: startupPeriodSeconds" in line
    )
    threshold = int(re.search(r"failureThreshold: (\d+)", line).group(1))
    assert threshold <= 10, (
        "the platform's documented maximum for a threshold, as the planning session knew it: not checked"
    )
    return int_default(text, "startupInitialDelaySeconds") + (threshold - 1) * int_default(
        text, "startupPeriodSeconds"
    )


def test_the_startup_probe_gives_studio_at_least_525_seconds_to_become_ready():
    assert startup_window() >= 525


def test_that_budget_exceeds_the_adapters_wait_and_the_io_around_it():
    assert startup_window() > ADAPTER_WAIT_SECONDS + IO_MARGIN_SECONDS


def test_only_the_startup_probe_was_lengthened_so_a_running_studio_is_still_checked_as_fast():
    text = src(STUDIO_APP)
    assert "{ type: 'Liveness', httpGet: livenessRequest, periodSeconds: 10 }" in text
    assert "{ type: 'Readiness', httpGet: readinessRequest, periodSeconds: 5 }" in text


def test_the_startup_budget_is_two_parameters_of_the_module_and_no_environment_overrides_it():
    text = src(STUDIO_APP)
    assert re.search(r"^param startupInitialDelaySeconds int = \d+$", text, re.MULTILINE)
    assert re.search(r"^param startupPeriodSeconds int = \d+$", text, re.MULTILINE)
    assert "startupPeriodSeconds" not in src(
        APPLICATIONS
    ) and "startupInitialDelaySeconds" not in src(APPLICATIONS)
    assert "startupPeriodSeconds" not in "".join(
        read(path) for path in (PLATFORM / "parameters").glob("*.json")
    )


def test_the_broker_and_the_mock_source_keep_their_own_startup_probe():
    assert "periodSeconds: 12, failureThreshold: 10" in src(
        PLATFORM / "modules" / "broker-app.bicep"
    )


def test_the_contract_document_states_the_partition_the_repeats_and_the_startup_budget():
    text = read(CONTRACT)
    for needed in ("(`StoreId`, `Team`)", "heartbeat", "420", "525", "TimeGenerated"):
        assert needed in text, needed


def test_the_contract_document_states_the_two_clocks_and_withdraws_the_earlier_advice():
    text = read(CONTRACT)
    for needed in (
        "`sent_at`",
        "`Entry.time`",
        "hash-bound",
        "identity",
        "ingestion_time()",
        "AnchorTime",
        "withdrawn",
    ):
        assert needed in text, needed
    assert "TimeGenerated` is the anchor's own time" not in text, (
        "the advice that was wrong is not left standing as a requirement"
    )


def test_the_contract_document_states_the_large_entry_parts_and_that_every_rule_ignores_them():
    text = read(CONTRACT)
    for needed in (
        "part rows",
        "negative `Sequence`",
        "manifest",
        "`Sequence` above 0",
        "same table",
        "retention",
    ):
        assert needed in text, needed


def test_the_contract_document_names_what_only_an_operator_can_validate_without_claiming_any_of_it():
    text = read(CONTRACT)
    section = text.split("## Operator validation", 1)[1].split("\n## ", 1)[0]
    for needed in (
        "window",
        "TimeGenerated",
        "evaluation",
        "latency",
        "null",
        "prev(",
        "outside the window",
        "verifier",
        "not run",
    ):
        assert needed in section, needed
    for claim in ("verified in a workspace", "confirmed in a workspace", "has been run"):
        assert claim not in section
