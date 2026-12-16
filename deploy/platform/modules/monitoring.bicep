// Monitoring: the log workspace, Application Insights, and the audit anchor stream
// (07-INFRASTRUCTURE.md sections 3 and 9; IN-08, SE-03, SE-08; connections C-11 and C-21).
// Written on paper: not compiled, not deployed.
//
// Key-based ingestion is off in both (SE-05): telemetry is sent with a managed identity.
//
// THE AUDIT ANCHORS (06-SPECS.md section 5, items 4 and 5). Lane 7E's contract, in
// audit-anchors.md: `studio` sends each anchor to one custom table of the workspace through a
// data collection rule, with its managed identity, and reads its own anchors back from that
// table alone. The table is its own, so nothing samples it and its retention is its own: it is
// kept as long as the audit record. The rule is the only way in. `studio` is the only identity
// that may write to it (access.bicep), and the alerts that watch the stream read the table and
// nothing from `studio` (alerts.bicep).
// The workspace and Application Insights are not on section 3's private list, so their
// network access is left to the platform's default.
targetScope = 'resourceGroup'

param location string
param tags object
param workspaceName string
param appInsightsName string

@description('Interactive retention for tables other than the audit anchors, to the customer standard.')
@minValue(30)
@maxValue(730)
param retentionInDays int = 30

@description('The anchor table is kept as long as the audit record (SE-03).')
@minValue(4)
@maxValue(730)
param auditRetentionInDays int = 365

@description('The anchor table. Fixed by lane 7E: a custom table, so its name ends in _CL. access.bicep and telemetry-names.json hold the same name.')
param anchorTableName string = 'StudioAuditAnchors_CL'

@description('The data collection rule that is the only way into that table.')
param anchorRuleName string

@description('Empty: the rule takes anchors at its own address. Otherwise the id of an endpoint the platform team made, for a private path (07 section 4.2). Passed in at deployment.')
param dataCollectionEndpointId string = ''

// The stream's name is the table's, as the Logs Ingestion API names it.
var anchorStreamName = 'Custom-${anchorTableName}'

// What an anchor holds (06-SPECS.md section 5, item 4), once, for the table and the stream: no
// request content. `Entry` is the original journal entry's metadata, kept so that a restore can
// be reconciled in full.
var anchorColumns = [
  { name: 'TimeGenerated', type: 'datetime' }
  { name: 'StoreId', type: 'string' }
  { name: 'Team', type: 'string' }
  { name: 'Sequence', type: 'long' }
  { name: 'Hash', type: 'string' }
  { name: 'Entry', type: 'string' }
]

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: workspaceName
  location: location
  tags: tags
  properties: {
    sku: {
      name: 'PerGB2018'
    }
    retentionInDays: retentionInDays
    features: {
      disableLocalAuth: true
    }
  }
}

resource anchorTable 'Microsoft.OperationalInsights/workspaces/tables@2022-10-01' = {
  parent: workspace
  name: anchorTableName
  properties: {
    schema: {
      name: anchorTableName
      columns: anchorColumns
    }
    retentionInDays: auditRetentionInDays
    totalRetentionInDays: auditRetentionInDays
  }
}

// `Direct` gives the rule its own ingestion address, so no endpoint resource is needed below
// production. With an endpoint passed in, the rule is attached to it. No transformation: what
// is sent is what is kept, and nothing here samples.
resource anchorRule 'Microsoft.Insights/dataCollectionRules@2023-03-11' = {
  name: anchorRuleName
  location: location
  tags: tags
  kind: 'Direct'
  properties: {
    dataCollectionEndpointId: empty(dataCollectionEndpointId) ? null : dataCollectionEndpointId
    streamDeclarations: {
      '${anchorStreamName}': {
        columns: anchorColumns
      }
    }
    destinations: {
      logAnalytics: [
        {
          name: 'anchors'
          workspaceResourceId: workspace.id
        }
      ]
    }
    dataFlows: [
      {
        streams: [
          anchorStreamName
        ]
        destinations: [
          'anchors'
        ]
        transformKql: 'source'
        outputStream: anchorStreamName
      }
    ]
  }
  dependsOn: [
    anchorTable
  ]
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' = {
  name: appInsightsName
  location: location
  tags: tags
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: workspace.id
    IngestionMode: 'LogAnalytics'
    DisableLocalAuth: true
  }
}

output workspaceId string = workspace.id
output workspaceName string = workspace.name
// The three values `studio` is given for the anchor stream (applications.bicep). Identifiers,
// not secrets: each is passed at deployment and none is written in the repository.
output workspaceCustomerId string = workspace.properties.customerId
output anchorRuleImmutableId string = anchorRule.properties.immutableId
// The rule's own address when it is `Direct`. With an endpoint passed in, the operator reads
// that endpoint's address instead, which this output cannot see.
output anchorIngestionEndpoint string = empty(dataCollectionEndpointId) ? anchorRule.properties.endpoints.logsIngestion : ''
output appInsightsId string = appInsights.id
// With key-based ingestion off this string carries an endpoint and an identifier, and cannot
// be used to send anything without an identity that holds the publisher role. It is not a secret.
output appInsightsConnectionString string = appInsights.properties.ConnectionString
