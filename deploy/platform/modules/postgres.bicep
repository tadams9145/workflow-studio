// PostgreSQL Flexible Server, version 16 (07-INFRASTRUCTURE.md section 3; IN-05, SE-07,
// AR-13, AR-23). Written on paper: not compiled, not deployed.
//
// Entra sign-in only: there is no administrator login and no password anywhere. Point-in-time
// backups are kept 14 days. TLS 1.2 minimum. The writer connects directly and never through
// a pooler that shares sessions (06-SPECS.md section 2.2), so no pooler is declared.
//
// Two things here cannot be changed after the first create, and are answered first:
//   - whether the customer holds the encryption key (SE-07). Default: Microsoft-held keys.
//   - the network mode. Default: a private endpoint, which the foundation template places.
// The two database roles and the server's Entra administrator are pass 2, not here.
targetScope = 'resourceGroup'

param name string
param location string
param tags object
param workspaceId string

@description('Burstable in development, GeneralPurpose in test and production (IN-05).')
@allowed([
  'Burstable'
  'GeneralPurpose'
])
param skuTier string

@description('For example a B-series name for Burstable, a D-series name for GeneralPurpose. Sizes are reviewed after the pilot (IN-14).')
param skuName string

@minValue(32)
param storageSizeGb int

param backupRetentionDays int = 14

@description('True only for development in the sandbox shape: public endpoint, Entra sign-in is the control.')
param allowPublicNetworkAccess bool

@description('Empty means Microsoft-held keys. A key vault key address means the customer holds it (SE-07).')
param customerManagedKeyUri string = ''
param customerManagedKeyIdentityId string = ''

// Values the lease in 06-SPECS.md section 2.2 item 6 needs: a dead peer noticed within a
// minute, and a limit on idle transactions. Lane 7B2 may change them.
var serverParameters = [
  { name: 'ssl_min_protocol_version', value: 'TLSv1.2' }
  { name: 'require_secure_transport', value: 'on' }
  { name: 'tcp_keepalives_idle', value: '20' }
  { name: 'tcp_keepalives_interval', value: '10' }
  { name: 'tcp_keepalives_count', value: '3' }
  { name: 'idle_in_transaction_session_timeout', value: '60000' }
]

resource server 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' = {
  name: name
  location: location
  tags: tags
  sku: {
    name: skuName
    tier: skuTier
  }
  identity: empty(customerManagedKeyUri) ? null : {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${customerManagedKeyIdentityId}': {}
    }
  }
  properties: {
    version: '16'
    createMode: 'Default'
    storage: {
      storageSizeGB: storageSizeGb
    }
    backup: {
      backupRetentionDays: backupRetentionDays
      geoRedundantBackup: 'Disabled'
    }
    highAvailability: {
      mode: 'Disabled'
    }
    authConfig: {
      activeDirectoryAuth: 'Enabled'
      passwordAuth: 'Disabled'
      tenantId: tenant().tenantId
    }
    network: {
      publicNetworkAccess: allowPublicNetworkAccess ? 'Enabled' : 'Disabled'
    }
    dataEncryption: empty(customerManagedKeyUri) ? {
      type: 'SystemManaged'
    } : {
      type: 'AzureKeyVault'
      primaryKeyURI: customerManagedKeyUri
      primaryUserAssignedIdentityId: customerManagedKeyIdentityId
    }
  }
}

// Server parameters are written one at a time: the service refuses concurrent writes to one server.
@batchSize(1)
resource configuration 'Microsoft.DBforPostgreSQL/flexibleServers/configurations@2024-08-01' = [for item in serverParameters: {
  parent: server
  name: item.name
  properties: {
    value: item.value
    source: 'user-override'
  }
}]

// Keep the public sandbox closed until its operator has verified the actual
// workload egress and added the required addresses. An existing firewall rule
// survives an incremental deployment and requires separate reconciliation.
resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-workspace'
  scope: server
  properties: {
    workspaceId: workspaceId
    logs: [
      { categoryGroup: 'allLogs', enabled: true }
    ]
  }
}

output id string = server.id
output name string = server.name
output fullyQualifiedDomainName string = server.properties.fullyQualifiedDomainName
