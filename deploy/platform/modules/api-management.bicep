// API Management for production only (07-INFRASTRUCTURE.md section 8.1; IN-03). THE TARGET,
// UNCONFIRMED until the customer names a landing zone. Written on paper: not compiled, never
// run. No earlier environment has a gateway, so this module runs for the first time when
// production is created, and the smoke check through it is part of going live
// (09-GATES.md section 4).
//
// Inside the network (internal mode), behind the customer's web application firewall, on a tier
// with a service-level agreement that can sit inside a virtual network. THE TIER AND ITS COST
// ARE NOT CONFIRMED: `Premium` is the planning session's assumption, and the vendor's current
// tiers and prices have not been read from here (deploy/platform/README.md, "Points to check";
// 07 section 7, "The gateway's tier"). If no suitable tier exists, IN-03's fallback applies:
// the web application firewall forwards to `studio` directly and nothing in the application changes.
//
// The older protocols are off on the gateway and on the leg to the backend. It logs nothing
// but what a diagnostic setting sends: no body and no Authorization header is captured, because
// no logger and no diagnostic capture is declared.
targetScope = 'resourceGroup'

param name string
param location string
param tags object
param workspaceId string
param subnetId string

@description('The tier. Premium is the assumption to confirm.')
param skuName string = 'Premium'
param capacity int = 1

@description('The service requires a publisher. Passed in at deployment.')
param publisherEmail string
param publisherName string

resource service 'Microsoft.ApiManagement/service@2022-08-01' = {
  name: name
  location: location
  tags: tags
  sku: {
    name: skuName
    capacity: capacity
  }
  properties: {
    publisherEmail: publisherEmail
    publisherName: publisherName
    virtualNetworkType: 'Internal'
    virtualNetworkConfiguration: {
      subnetResourceId: subnetId
    }
    customProperties: {
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Protocols.Tls10': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Protocols.Tls11': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Protocols.Ssl30': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Backend.Protocols.Tls10': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Backend.Protocols.Tls11': 'False'
      'Microsoft.WindowsAzure.ApiManagement.Gateway.Security.Backend.Protocols.Ssl30': 'False'
    }
  }
}

resource diagnostics 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-workspace'
  scope: service
  properties: {
    workspaceId: workspaceId
    logs: [
      { categoryGroup: 'allLogs', enabled: true }
    ]
  }
}

output id string = service.id
output name string = service.name
