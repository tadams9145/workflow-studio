// One private endpoint, on a subnet the platform team names (07-INFRASTRUCTURE.md sections 4
// and 6; IN-10). Written on paper.
//
// The program creates the endpoint. It does not create a name zone and cannot write the
// endpoint's name into the platform team's zone: the platform team does that after the first
// pass. Where they instead give the first pass the right to join the zone (07 section 7,
// "Names for private endpoints"), passing the zone's id makes the endpoint register its own name.
targetScope = 'resourceGroup'

param name string
param location string
param tags object
param targetResourceId string

@description('The sub-resource: postgresqlServer, vault or registry.')
param groupId string

param subnetId string

@description('Empty: the platform team writes the name. Otherwise the id of their zone.')
param privateDnsZoneId string = ''

resource endpoint 'Microsoft.Network/privateEndpoints@2023-11-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    subnet: {
      id: subnetId
    }
    privateLinkServiceConnections: [
      {
        name: name
        properties: {
          privateLinkServiceId: targetResourceId
          groupIds: [
            groupId
          ]
        }
      }
    ]
  }
}

resource zoneGroup 'Microsoft.Network/privateEndpoints/privateDnsZoneGroups@2023-11-01' = if (!empty(privateDnsZoneId)) {
  parent: endpoint
  name: 'default'
  properties: {
    privateDnsZoneConfigs: [
      {
        name: 'zone'
        properties: {
          privateDnsZoneId: privateDnsZoneId
        }
      }
    ]
  }
}

output name string = endpoint.name
output id string = endpoint.id
