// Key vault (07-INFRASTRUCTURE.md section 3; IN-06, SE-04). Written on paper.
//
// Holds the record-signing key ring, and a source secret only if one must exist (SE-05).
// Role-based access, soft delete and purge protection, everywhere. Private endpoint and no
// public access, except in development while development has the sandbox's shape (IN-02):
// then it is open to public networks and role-based access is its control.
//
// The image-signing key is NOT here. It is in a vault of the pipeline's own, in a resource
// group apart from every environment (SE-06; pipelines/README.md).
targetScope = 'resourceGroup'

param name string
param location string
param tags object
param workspaceId string

@description('True only for development in the sandbox shape.')
param allowPublicNetworkAccess bool

resource vault 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    tenantId: tenant().tenantId
    sku: {
      family: 'A'
      name: 'standard'
    }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 90
    enablePurgeProtection: true
    publicNetworkAccess: allowPublicNetworkAccess ? 'Enabled' : 'Disabled'
    networkAcls: {
      defaultAction: allowPublicNetworkAccess ? 'Allow' : 'Deny'
      bypass: 'AzureServices'
    }
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-workspace'
  scope: vault
  properties: {
    workspaceId: workspaceId
    logs: [
      { categoryGroup: 'audit', enabled: true }
    ]
  }
}

output id string = vault.id
output name string = vault.name
output vaultUri string = vault.properties.vaultUri
