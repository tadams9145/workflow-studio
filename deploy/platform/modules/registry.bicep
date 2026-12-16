// Container registry (07-INFRASTRUCTURE.md section 3; IN-07, SE-06). Written on paper.
//
// Development: Basic, public endpoint with sign-in; everyone with the contributor role on the
// group can push, so the alert on who pushed is the control (SE-06). Test and production:
// Premium, private endpoint, only the pipeline may push (that is a role assignment, in the
// access template). Admin user off and anonymous pull off everywhere.
targetScope = 'resourceGroup'

param name string
param location string
param tags object
param workspaceId string

@allowed([
  'Basic'
  'Premium'
])
param sku string

@description('Public endpoint with sign-in. Premium only can turn it off.')
param allowPublicNetworkAccess bool

resource registry 'Microsoft.ContainerRegistry/registries@2025-04-01' = {
  name: name
  location: location
  tags: tags
  sku: {
    name: sku
  }
  properties: {
    adminUserEnabled: false
    anonymousPullEnabled: false
    dataEndpointEnabled: false
    publicNetworkAccess: allowPublicNetworkAccess ? 'Enabled' : 'Disabled'
    // The registry's own import needs the target to admit Azure's trusted services (07
    // section 7, "Copying an image between registries").
    networkRuleBypassOptions: 'AzureServices'
    zoneRedundancy: 'Disabled'
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-workspace'
  scope: registry
  properties: {
    workspaceId: workspaceId
    logs: [
      { categoryGroup: 'allLogs', enabled: true }
    ]
  }
}

output id string = registry.id
output name string = registry.name
output loginServer string = registry.properties.loginServer
