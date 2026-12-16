// Alerts and the action group (07-INFRASTRUCTURE.md section 9; IN-08, SE-03, SE-06, SE-13, AR-14).
// Written on paper: not compiled, never deployed.
//
// Fifteen alerts in the plan's table, the anchor-stream one as three rules: seventeen rules.
// Each is a scheduled query over the environment's log workspace. They go to the build team in
// development and test and to a group the customer names in production (OP-02): the addresses
// are a parameter passed in at deployment, and no address is written here.
//
// POINTS TO CHECK, not yet checked (deploy/platform/README.md, "Points to check"):
//   - Event, metric and property names come from telemetry-names.json and are PLACEHOLDERS
//     until lanes 7D, 7E and 7F fix them. A rule on a name that nothing emits never fires.
//   - The first rule reads the container platform's own system log in its resource-specific
//     table, which needs the environment's diagnostic setting to write to a dedicated table.
//   - The last rule needs the registry's logs and the subscription's activity log to reach
//     the workspace. A query over a table that does not exist fails, so both must flow.
//   - 07 section 7, "An alert on a log query": if a rule cannot run a query every few minutes,
//     a scheduled job in the customer's security tooling runs the same query.
//   - The three anchor rules run in the monitoring service and need nothing from `studio`
//     (SE-03): they read the anchor table and nothing else.
//     The startup probe writes a row with Sequence 0, which is no anchor, so each rule counts only
//     a Sequence above 0.
targetScope = 'resourceGroup'

param location string
param tags object
param workspaceId string
param actionGroupName string

@description('Passed in at deployment: the build team in development and test, the group the customer names in production (OP-02).')
param emailAddresses array

@description('The identity behind the environment\'s service connection. The only identity that may push an image or change a revision (SE-06).')
param pipelinePrincipalId string

param telemetryNames object
param studioAppName string

@description('A spike in refused tokens, roles or blocked callers, in five minutes.')
param signInRefusalThreshold int = 20

var fifteenMinutes = 'PT15M'

resource actionGroup 'Microsoft.Insights/actionGroups@2023-01-01' = {
  name: actionGroupName
  location: 'global'
  tags: tags
  properties: {
    groupShortName: 'studio'
    enabled: true
    emailReceivers: [for (address, index) in emailAddresses: {
      name: 'receiver-${index}'
      emailAddress: address
      useCommonAlertSchema: true
    }]
  }
}

// Queries are one line each. `Properties` is the custom-dimensions bag of the Application Insights tables.
var rules = [
  {
    name: 'service-unhealthy'
    description: 'studio or broker fails readiness for 5 minutes.'
    severity: 1
    frequency: 'PT1M'
    window: 'PT5M'
    query: 'ContainerAppSystemLogs | where Log contains "Readiness probe failed" | summarize failures = count() by ContainerAppName | where failures >= 5'
  }
  {
    name: 'no-writer'
    description: 'No studio process has held the store lease for 2 minutes.'
    severity: 1
    frequency: 'PT1M'
    window: 'PT5M'
    query: 'ContainerAppConsoleLogs | where ContainerAppName == "${studioAppName}" | extend record=parse_json(Log) | summarize lastWriter=maxif(TimeGenerated, record.event == "writer" and tobool(record.writer)) | where isnull(lastWriter) or lastWriter < ago(2m)'
  }
  {
    name: 'worker-stopped'
    description: 'The worker restarted three times in ten minutes.'
    severity: 2
    frequency: 'PT5M'
    window: 'PT10M'
    query: 'ContainerAppConsoleLogs | where ContainerAppName == "${studioAppName}" | extend record=parse_json(Log) | where record.event == "worker_restart" | summarize restarts=count() | where restarts >= 3'
  }
  {
    name: 'run-stuck'
    description: 'A run has been queued or running for more than 15 minutes, or waiting for a source for more than an hour.'
    severity: 2
    frequency: 'PT5M'
    window: 'PT15M'
    query: 'ContainerAppConsoleLogs | where ContainerAppName == "${studioAppName}" | extend record=parse_json(Log) | where record.event == "generic_queue" and (tobool(record.run_stuck) or tobool(record.source_stuck))'
  }
  {
    name: 'model-failing'
    description: 'More than 5 failed model calls in 15 minutes, or a run held because the model that answered is not the one approved.'
    severity: 2
    frequency: 'PT5M'
    window: fifteenMinutes
    query: 'AppEvents | where Name in ("${telemetryNames.modelFailureEvent}", "${telemetryNames.modelMismatchEvent}") | summarize failures = countif(Name == "${telemetryNames.modelFailureEvent}"), mismatches = countif(Name == "${telemetryNames.modelMismatchEvent}") | where failures > 5 or mismatches > 0'
  }
  {
    name: 'model-budget'
    description: 'The day\'s model-token budget is spent (AR-14).'
    severity: 3
    frequency: 'PT15M'
    window: 'PT1H'
    query: 'AppEvents | where Name == "${telemetryNames.modelBudgetEvent}" | summarize spent = count() | where spent > 0'
  }
  {
    name: 'source-failing'
    description: 'More than 5 failed source reads in 15 minutes.'
    severity: 2
    frequency: 'PT5M'
    window: fifteenMinutes
    query: 'AppEvents | where Name == "${telemetryNames.sourceFailureEvent}" | summarize failures = count() | where failures > 5'
  }
  {
    name: 'data-marker'
    description: 'The broker refused an answer because its data was marked synthetic where live was expected, or the reverse.'
    severity: 2
    frequency: 'PT5M'
    window: fifteenMinutes
    query: 'AppEvents | where Name == "${telemetryNames.dataMarkerEvent}" | summarize refusals = count() | where refusals > 0'
  }
  {
    name: 'broker-limits'
    description: 'The broker has been refusing calls as over its limits for 5 minutes (SE-13).'
    severity: 2
    frequency: 'PT1M'
    window: 'PT5M'
    query: 'AppEvents | where Name == "${telemetryNames.brokerLimitEvent}" | summarize minutes = dcount(bin(TimeGenerated, 1m)) | where minutes >= 5'
  }
  {
    name: 'sign-in-refusals'
    description: 'A spike in refused tokens, refused roles or blocked callers.'
    severity: 3
    frequency: 'PT5M'
    window: 'PT5M'
    query: 'AppEvents | where Name == "${telemetryNames.signInRefusalEvent}" | summarize refusals = count() | where refusals > ${signInRefusalThreshold}'
  }
  {
    name: 'audit-chain'
    description: 'The verifier in studio reports a break, a gap, an authority record with no audit record, or a chain behind its last anchor.'
    severity: 1
    frequency: 'PT5M'
    window: fifteenMinutes
    query: 'AppEvents | where Name == "${telemetryNames.auditChainEvent}" | summarize faults = count() | where faults > 0'
  }
  {
    name: 'anchor-number-backwards'
    description: 'An anchor\'s number goes backwards, in one store and team.'
    severity: 1
    frequency: 'PT15M'
    window: 'PT6H'
    query: '${telemetryNames.anchorTable} | where ${telemetryNames.anchorSequence} > 0 | extend AnchorTime = todatetime(tostring(parse_json(Entry)["time"])) | summarize AnchorTime = min(AnchorTime) by ${telemetryNames.anchorStore}, ${telemetryNames.anchorTeam}, ${telemetryNames.anchorSequence}, ${telemetryNames.anchorHash} | order by ${telemetryNames.anchorStore} asc, ${telemetryNames.anchorTeam} asc, AnchorTime asc, ${telemetryNames.anchorSequence} asc | extend previous = prev(${telemetryNames.anchorSequence}), previousStore = prev(${telemetryNames.anchorStore}), previousTeam = prev(${telemetryNames.anchorTeam}) | where ${telemetryNames.anchorStore} == previousStore and ${telemetryNames.anchorTeam} == previousTeam and ${telemetryNames.anchorSequence} < previous'
  }
  {
    name: 'anchor-two-hashes'
    description: 'Two hashes arrive for one anchor number, in one store and team.'
    severity: 1
    frequency: 'PT15M'
    window: 'PT6H'
    query: '${telemetryNames.anchorTable} | where ${telemetryNames.anchorSequence} > 0 | summarize hashes = dcount(${telemetryNames.anchorHash}) by ${telemetryNames.anchorStore}, ${telemetryNames.anchorTeam}, ${telemetryNames.anchorSequence} | where hashes > 1'
  }
  {
    name: 'anchor-silence'
    description: 'No anchor has arrived for 2 hours.'
    severity: 1
    frequency: 'PT15M'
    window: 'PT2H'
    query: 'let anchors = toscalar(${telemetryNames.anchorTable} | where ${telemetryNames.anchorSequence} > 0 | summarize count()); print anchors = anchors | where anchors == 0'
  }
  {
    name: 're-signing'
    description: 'Rows are still signed with an older key 24 hours after a key was added.'
    severity: 3
    frequency: 'PT1H'
    window: 'PT1H'
    query: 'AppMetrics | where Name == "${telemetryNames.resigningLagMetric}" | summarize maxLag = max(Max) | where maxLag > 24'
  }
  {
    name: 'queue-length'
    description: 'More than 80 of the 100 allowed runs are waiting.'
    severity: 3
    frequency: 'PT5M'
    window: 'PT5M'
    query: 'ContainerAppConsoleLogs | where ContainerAppName == "${studioAppName}" | extend record=parse_json(Log) | where record.event == "queue" and tolong(record.depth) > 80'
  }
  {
    name: 'image-or-revision-origin'
    description: 'An image was pushed, or a revision changed, by an identity other than the pipeline (SE-06).'
    severity: 1
    frequency: 'PT5M'
    window: 'PT15M'
    query: 'union (ContainerRegistryRepositoryEvents | where OperationName has "Push" | where Identity != "${pipelinePrincipalId}" | project TimeGenerated, Who = Identity), (AzureActivity | where ResourceProviderValue =~ "MICROSOFT.APP" and OperationNameValue endswith "CONTAINERAPPS/WRITE" and ActivityStatusValue == "Success" | where Caller != "${pipelinePrincipalId}" | project TimeGenerated, Who = Caller)'
  }
]

resource alertRules 'Microsoft.Insights/scheduledQueryRules@2023-12-01' = [for rule in rules: {
  name: rule.name
  location: location
  tags: tags
  kind: 'LogAlert'
  properties: {
    displayName: rule.name
    description: rule.description
    severity: rule.severity
    enabled: true
    scopes: [
      workspaceId
    ]
    evaluationFrequency: rule.frequency
    windowSize: rule.window
    criteria: {
      allOf: [
        {
          query: rule.query
          timeAggregation: 'Count'
          operator: 'GreaterThan'
          threshold: 0
          failingPeriods: {
            numberOfEvaluationPeriods: 1
            minFailingPeriodsToAlert: 1
          }
        }
      ]
    }
    actions: {
      actionGroups: [
        actionGroup.id
      ]
    }
  }
}]

output actionGroupId string = actionGroup.id
output ruleNames array = [for rule in rules: rule.name]
