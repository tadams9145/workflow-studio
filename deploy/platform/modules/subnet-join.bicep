// The right to join a subnet, and nothing else (07-INFRASTRUCTURE.md sections 6 and 7, "A subnet
// in another group"). Written on paper: not compiled, never run.
//
// Run at the scope of the resource group that holds the customer's network, by someone with
// authority over that group. It declares no network and changes nothing of one: the virtual
// network and each subnet are referenced with `existing`, and the only things created are one
// custom role and its assignments, one on each named subnet.
//
// In development the operator's own role gives the right for the first run, and the pipeline
// identity is given it here. For test and production the platform team gives it before the
// first pass (07 section 6, "Before the first").
targetScope = 'resourceGroup'

param virtualNetworkName string
@description('The names of the subnets the identity may join, and no others.')
param subnetNames array
@description('The identity that runs pass 1 for the environment.')
param principalId string

resource joinRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(resourceGroup().id, 'subnet-joiner')
  properties: {
    roleName: 'Join a subnet (${resourceGroup().name})'
    description: 'Join container environments and private endpoints to a named subnet. No other right on the network.'
    type: 'CustomRole'
    permissions: [
      {
        actions: [
          'Microsoft.Network/virtualNetworks/read'
          'Microsoft.Network/virtualNetworks/subnets/read'
          'Microsoft.Network/virtualNetworks/subnets/join/action'
        ]
        notActions: []
        dataActions: []
        notDataActions: []
      }
    ]
    assignableScopes: [
      resourceGroup().id
    ]
  }
}

resource network 'Microsoft.Network/virtualNetworks@2023-11-01' existing = {
  name: virtualNetworkName
}

resource subnet 'Microsoft.Network/virtualNetworks/subnets@2023-11-01' existing = [for name in subnetNames: {
  parent: network
  name: name
}]

resource joinAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (name, index) in subnetNames: {
  name: guid(subnet[index].id, principalId, joinRole.id)
  scope: subnet[index]
  properties: {
    principalId: principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: joinRole.id
  }
}]
