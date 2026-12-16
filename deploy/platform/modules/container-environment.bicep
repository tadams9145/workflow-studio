// A container environment (07-INFRASTRUCTURE.md sections 1, 3 and 4; IN-02, IN-04). Written
// on paper. Used once in development and twice in test and production: one for `studio` and
// the jobs, one for `broker` and, in test, the mock source.
//
// A container environment cannot join a network after it is created. With no subnet it is
// joined to no network, which is the sandbox's shape (IN-02); development is created again
// when its subnet arrives. The subnet is taken by id and never declared here (IN-10).
//
// Logs go through a diagnostic setting, with no workspace key (DM-02).
targetScope = 'resourceGroup'

param name string
param location string
param tags object
param workspaceId string

@description('Empty: joined to no network. Otherwise the id of a subnet the platform team added and delegated.')
param subnetId string = ''

@description('Internal only (no public address). True for the broker environment and for production.')
param internal bool

@description('The name for the resource group the platform makes beside the program\'s. Empty lets the platform name it. The customer\'s naming rules may need a value (07 section 7).')
param infrastructureResourceGroupName string = ''

resource environment 'Microsoft.App/managedEnvironments@2025-01-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    appLogsConfiguration: {
      destination: 'azure-monitor'
    }
    // Leaving by the network's outbound gateway requires workload profiles.
    workloadProfiles: [
      {
        name: 'Consumption'
        workloadProfileType: 'Consumption'
      }
    ]
    vnetConfiguration: empty(subnetId) ? null : {
      infrastructureSubnetId: subnetId
      internal: internal
    }
    infrastructureResourceGroup: empty(infrastructureResourceGroupName) ? null : infrastructureResourceGroupName
    // Traffic between the two services is encrypted as well (SE-07).
    peerTrafficConfiguration: {
      encryption: {
        enabled: true
      }
    }
    zoneRedundant: false
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'container-app-logs'
  scope: environment
  properties: {
    logAnalyticsDestinationType: 'Dedicated'
    workspaceId: workspaceId
    logs: [
      { category: 'ContainerAppConsoleLogs', enabled: true }
      { category: 'ContainerAppSystemLogs', enabled: true }
    ]
  }
}

output id string = environment.id
output name string = environment.name
output defaultDomain string = environment.properties.defaultDomain
output staticIp string = environment.properties.staticIp
