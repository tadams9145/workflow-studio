// Production's spoke network: four subnets, each with its own security group, peered to the
// customer's hub, with the default route to the hub firewall (07-INFRASTRUCTURE.md section 4.2;
// IN-02). THE TARGET, UNCONFIRMED until the customer names a production landing zone, and
// lane 8A creates nothing with it. No entry for development or test uses it: below production
// the network is the platform team's, and the program declares none (IN-10).
//
// Written on paper: not compiled, never run. No address is written here: the address space,
// each subnet's prefix, the hub's id, the firewall's address and the web application firewall's
// prefix are passed in at deployment.
//
// POINT TO CHECK (07 section 7, "Inbound limits on an internal container environment"; "Outbound
// through the hub, in production"): the container platform's own required rules are added to
// these groups after the platform team's review of the vendor's list, and the firewall
// allowlist is by name, not address (platform-team-input-list.md section 8).
targetScope = 'resourceGroup'

param location string
param tags object

@description('Names: virtualNetwork, routeTable, groups {studio, broker, endpoints, gateway}, subnets {studio, broker, endpoints, apim}.')
param names object
param addressSpace string
@description('The four subnets\' prefixes: studio, broker, endpoints, apim. Sizes follow the vendor\'s minimums with room to double.')
param subnetPrefixes object
param hubVirtualNetworkId string
param hubFirewallPrivateIp string
@description('Where the customer\'s web application firewall calls the gateway from.')
param webApplicationFirewallPrefix string

resource routeTable 'Microsoft.Network/routeTables@2023-11-01' = {
  name: names.routeTable
  location: location
  tags: tags
  properties: {
    disableBgpRoutePropagation: true
    routes: [
      {
        name: 'default-to-hub-firewall'
        properties: {
          addressPrefix: '0.0.0.0/0'
          nextHopType: 'VirtualAppliance'
          nextHopIpAddress: hubFirewallPrivateIp
        }
      }
    ]
  }
}

// The studio environment: inbound from the API Management subnet only; outbound to the private
// endpoints, the broker, and the hub firewall. Entra sign-in and monitoring go through the firewall's allowlist.
resource studioGroup 'Microsoft.Network/networkSecurityGroups@2023-11-01' = {
  name: names.groups.studio
  location: location
  tags: tags
  properties: {
    securityRules: [
      {
        name: 'allow-gateway-in'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '443'
          sourceAddressPrefix: subnetPrefixes.apim
          destinationAddressPrefix: subnetPrefixes.studio
        }
      }
      {
        name: 'deny-all-inbound'
        properties: {
          priority: 4096
          direction: 'Inbound'
          access: 'Deny'
          protocol: '*'
          sourcePortRange: '*'
          destinationPortRange: '*'
          sourceAddressPrefix: '*'
          destinationAddressPrefix: '*'
        }
      }
      {
        name: 'allow-endpoints-out'
        properties: {
          priority: 100
          direction: 'Outbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '*'
          sourceAddressPrefix: subnetPrefixes.studio
          destinationAddressPrefix: subnetPrefixes.endpoints
        }
      }
      {
        name: 'allow-broker-out'
        properties: {
          priority: 110
          direction: 'Outbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '443'
          sourceAddressPrefix: subnetPrefixes.studio
          destinationAddressPrefix: subnetPrefixes.broker
        }
      }
      {
        name: 'allow-hub-firewall-out'
        properties: {
          priority: 120
          direction: 'Outbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '443'
          sourceAddressPrefix: subnetPrefixes.studio
          destinationAddressPrefix: '${hubFirewallPrivateIp}/32'
        }
      }
    ]
  }
}

// The broker environment: inbound from the studio subnet only.
resource brokerGroup 'Microsoft.Network/networkSecurityGroups@2023-11-01' = {
  name: names.groups.broker
  location: location
  tags: tags
  properties: {
    securityRules: [
      {
        name: 'allow-studio-in'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '443'
          sourceAddressPrefix: subnetPrefixes.studio
          destinationAddressPrefix: subnetPrefixes.broker
        }
      }
      {
        name: 'deny-all-inbound'
        properties: {
          priority: 4096
          direction: 'Inbound'
          access: 'Deny'
          protocol: '*'
          sourcePortRange: '*'
          destinationPortRange: '*'
          sourceAddressPrefix: '*'
          destinationAddressPrefix: '*'
        }
      }
      {
        name: 'allow-endpoints-out'
        properties: {
          priority: 100
          direction: 'Outbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '*'
          sourceAddressPrefix: subnetPrefixes.broker
          destinationAddressPrefix: subnetPrefixes.endpoints
        }
      }
      {
        name: 'allow-hub-firewall-out'
        properties: {
          priority: 110
          direction: 'Outbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '443'
          sourceAddressPrefix: subnetPrefixes.broker
          destinationAddressPrefix: '${hubFirewallPrivateIp}/32'
        }
      }
    ]
  }
}

// The private endpoints: inbound from the two environment subnets, nothing out.
resource endpointGroup 'Microsoft.Network/networkSecurityGroups@2023-11-01' = {
  name: names.groups.endpoints
  location: location
  tags: tags
  properties: {
    securityRules: [
      {
        name: 'allow-environments-in'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '*'
          sourceAddressPrefixes: [
            subnetPrefixes.studio
            subnetPrefixes.broker
          ]
          destinationAddressPrefix: subnetPrefixes.endpoints
        }
      }
      {
        name: 'deny-all-inbound'
        properties: {
          priority: 4096
          direction: 'Inbound'
          access: 'Deny'
          protocol: '*'
          sourcePortRange: '*'
          destinationPortRange: '*'
          sourceAddressPrefix: '*'
          destinationAddressPrefix: '*'
        }
      }
    ]
  }
}

// API Management: inbound from the web application firewall only, plus the service's own
// management rule; outbound to the studio environment and the hub firewall.
resource gatewayGroup 'Microsoft.Network/networkSecurityGroups@2023-11-01' = {
  name: names.groups.gateway
  location: location
  tags: tags
  properties: {
    securityRules: [
      {
        name: 'allow-web-application-firewall-in'
        properties: {
          priority: 100
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '443'
          sourceAddressPrefix: webApplicationFirewallPrefix
          destinationAddressPrefix: subnetPrefixes.apim
        }
      }
      {
        name: 'allow-service-management-in'
        properties: {
          priority: 110
          direction: 'Inbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '3443'
          sourceAddressPrefix: 'ApiManagement'
          destinationAddressPrefix: 'VirtualNetwork'
        }
      }
      {
        name: 'deny-all-inbound'
        properties: {
          priority: 4096
          direction: 'Inbound'
          access: 'Deny'
          protocol: '*'
          sourcePortRange: '*'
          destinationPortRange: '*'
          sourceAddressPrefix: '*'
          destinationAddressPrefix: '*'
        }
      }
      {
        name: 'allow-studio-out'
        properties: {
          priority: 100
          direction: 'Outbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '443'
          sourceAddressPrefix: subnetPrefixes.apim
          destinationAddressPrefix: subnetPrefixes.studio
        }
      }
      {
        name: 'allow-hub-firewall-out'
        properties: {
          priority: 110
          direction: 'Outbound'
          access: 'Allow'
          protocol: 'Tcp'
          sourcePortRange: '*'
          destinationPortRange: '443'
          sourceAddressPrefix: subnetPrefixes.apim
          destinationAddressPrefix: '${hubFirewallPrivateIp}/32'
        }
      }
    ]
  }
}

resource network 'Microsoft.Network/virtualNetworks@2023-11-01' = {
  name: names.virtualNetwork
  location: location
  tags: tags
  properties: {
    addressSpace: {
      addressPrefixes: [
        addressSpace
      ]
    }
    subnets: [
      {
        name: names.subnets.studio
        properties: {
          addressPrefix: subnetPrefixes.studio
          networkSecurityGroup: {
            id: studioGroup.id
          }
          routeTable: {
            id: routeTable.id
          }
          delegations: [
            {
              name: 'container-platform'
              properties: {
                serviceName: 'Microsoft.App/environments'
              }
            }
          ]
        }
      }
      {
        name: names.subnets.broker
        properties: {
          addressPrefix: subnetPrefixes.broker
          networkSecurityGroup: {
            id: brokerGroup.id
          }
          routeTable: {
            id: routeTable.id
          }
          delegations: [
            {
              name: 'container-platform'
              properties: {
                serviceName: 'Microsoft.App/environments'
              }
            }
          ]
        }
      }
      {
        name: names.subnets.endpoints
        properties: {
          addressPrefix: subnetPrefixes.endpoints
          networkSecurityGroup: {
            id: endpointGroup.id
          }
          // The setting that makes the group's rules govern private endpoints (07 section 4.1).
          privateEndpointNetworkPolicies: 'Enabled'
        }
      }
      {
        name: names.subnets.apim
        properties: {
          addressPrefix: subnetPrefixes.apim
          networkSecurityGroup: {
            id: gatewayGroup.id
          }
        }
      }
    ]
  }
}

resource toHub 'Microsoft.Network/virtualNetworks/virtualNetworkPeerings@2023-11-01' = {
  parent: network
  name: 'to-hub'
  properties: {
    remoteVirtualNetwork: {
      id: hubVirtualNetworkId
    }
    allowVirtualNetworkAccess: true
    allowForwardedTraffic: true
    allowGatewayTransit: false
    useRemoteGateways: false
  }
}

output virtualNetworkId string = network.id
output studioSubnetName string = names.subnets.studio
output brokerSubnetName string = names.subnets.broker
output endpointSubnetName string = names.subnets.endpoints
output gatewaySubnetName string = names.subnets.apim
