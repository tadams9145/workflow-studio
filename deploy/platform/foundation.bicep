// Pass 1 of 07-INFRASTRUCTURE.md section 6, for development, test and production: monitoring,
// registry, key vault, database, managed identities, container environments on the subnets
// provided, and private endpoints. Nothing that grants access (that is access.bicep).
//
// Written on paper (lane 8A): not compiled, not deployed, never run. Names, subnet names and
// every other identifier are passed in at deployment from the pipeline's environment settings;
// the parameter file for each environment holds sizes and switches only (rule 1 of section 7).
//
// This is a separate entry point from the sandbox's deploy/main.bicep and deploy/foundation.bicep,
// which stay as lane 6A left them (rule 6 of section 7, DM-08). Its names are today's: the
// services are `studio` and `broker`. The setting names the applications use are in
// applications.bicep, in one place.
targetScope = 'resourceGroup'

@allowed([
  'development'
  'test'
  'production'
])
param environment string
param location string
param tags object

@description('Every resource name, passed in: registry, keyVault, postgres, workspace, appInsights, anchorRule, studioEnvironment, brokerEnvironment, identities {studio, broker, migrate, rotateKey, mockSource, pipeline}, endpoints {database, keyVault, registry}.')
param names object

// ---- Switches and sizes: the parameter file holds exactly these ---------------------------
@description('Development only, and only until its subnet exists (IN-02): environment joined to no network, database and key vault open to public networks behind their own controls. Ignored for test and production.')
param sandboxShape bool = false
@description('Test and production: broker in a container environment of its own (IN-04).')
param separateBrokerEnvironment bool
@description('The mock source starts switched off and is switched on by the lead when lane 9A merges. Absent in production.')
param deployMockSource bool
@description('Development only: the program makes the pipeline identity. Test and production: the platform team does, before the first pass (ID-11).')
param createPipelineIdentity bool
@allowed([
  'Basic'
  'Premium'
])
param registrySku string
@allowed([
  'Burstable'
  'GeneralPurpose'
])
param postgresSkuTier string
param postgresSkuName string
param postgresStorageSizeGb int
param auditRetentionInDays int = 365

// ---- Identifiers: passed in at deployment, never in a parameter file ----------------------
@description('SE-07: empty means Microsoft-held keys. Cannot be changed after the first create.')
param customerManagedKeyUri string = ''
param customerManagedKeyIdentityId string = ''
@description('Empty: the anchor rule takes anchors at its own address. Otherwise the id of the data collection endpoint the platform team made, for a private path. Passed in at deployment.')
param dataCollectionEndpointId string = ''
param networkResourceGroupName string = ''
param virtualNetworkName string = ''
param studioSubnetName string = ''
param brokerSubnetName string = ''
param endpointSubnetName string = ''
@description('Optional: ids of the platform team\'s zones, keyed database, keyVault and registry, when the first pass may join them. Empty: the platform team writes each endpoint\'s name.')
param privateDnsZoneIds object = {}
@description('Optional names for the resource groups the platform makes beside the program\'s, keyed studio and broker.')
param infrastructureResourceGroupNames object = {}
param pipelineFederationIssuer string = ''
param pipelineFederationSubject string = ''

// Test and production refuse the sandbox's shape, whatever the file says.
var effectiveSandboxShape = sandboxShape && environment == 'development'
var joinNetwork = !effectiveSandboxShape
var subnetType = 'Microsoft.Network/virtualNetworks/subnets'
var studioSubnetId = joinNetwork ? resourceId(networkResourceGroupName, subnetType, virtualNetworkName, studioSubnetName) : ''
var brokerSubnetId = joinNetwork && separateBrokerEnvironment ? resourceId(networkResourceGroupName, subnetType, virtualNetworkName, brokerSubnetName) : ''
var endpointSubnetId = joinNetwork ? resourceId(networkResourceGroupName, subnetType, virtualNetworkName, endpointSubnetName) : ''
var registryHasEndpoint = joinNetwork && registrySku == 'Premium'
var databaseZone = privateDnsZoneIds.?database ?? ''
var keyVaultZone = privateDnsZoneIds.?keyVault ?? ''
var registryZone = privateDnsZoneIds.?registry ?? ''
var studioInfrastructureGroup = infrastructureResourceGroupNames.?studio ?? ''
var brokerInfrastructureGroup = infrastructureResourceGroupNames.?broker ?? ''

module monitoring 'modules/monitoring.bicep' = {
  name: 'monitoring'
  params: {
    location: location
    tags: tags
    workspaceName: names.workspace
    appInsightsName: names.appInsights
    auditRetentionInDays: auditRetentionInDays
    anchorRuleName: names.anchorRule
    dataCollectionEndpointId: dataCollectionEndpointId
  }
}

module registry 'modules/registry.bicep' = {
  name: 'registry'
  params: {
    name: names.registry
    location: location
    tags: tags
    workspaceId: monitoring.outputs.workspaceId
    sku: registrySku
    // Development's Basic registry has a public endpoint with sign-in; Premium is private.
    allowPublicNetworkAccess: registrySku == 'Basic'
  }
}

// One vault. It holds the key ring and, if a source must have one, the broker's secret (SE-05),
// each as a NAMED SECRET that a person or the platform makes, never a template: a template that
// declared a secret would write a new version over the key ring on every deployment. Each role on
// either secret is granted on that secret alone, in access.bicep.
module keyVault 'modules/key-vault.bicep' = {
  name: 'key-vault'
  params: {
    name: names.keyVault
    location: location
    tags: tags
    workspaceId: monitoring.outputs.workspaceId
    allowPublicNetworkAccess: effectiveSandboxShape
  }
}

module postgres 'modules/postgres.bicep' = {
  name: 'postgres'
  params: {
    name: names.postgres
    location: location
    tags: tags
    workspaceId: monitoring.outputs.workspaceId
    skuTier: postgresSkuTier
    skuName: postgresSkuName
    storageSizeGb: postgresStorageSizeGb
    allowPublicNetworkAccess: effectiveSandboxShape
    customerManagedKeyUri: customerManagedKeyUri
    customerManagedKeyIdentityId: customerManagedKeyIdentityId
  }
}

module identities 'modules/identities.bicep' = {
  name: 'identities'
  params: {
    location: location
    tags: tags
    identityNames: names.identities
    deployMockSource: deployMockSource
    createPipelineIdentity: createPipelineIdentity
    pipelineFederationIssuer: pipelineFederationIssuer
    pipelineFederationSubject: pipelineFederationSubject
  }
}

// One container environment in development; two in test and production (IN-04).
module studioEnvironment 'modules/container-environment.bicep' = {
  name: 'studio-environment'
  params: {
    name: names.studioEnvironment
    location: location
    tags: tags
    workspaceId: monitoring.outputs.workspaceId
    subnetId: studioSubnetId
    internal: environment == 'production'
    infrastructureResourceGroupName: studioInfrastructureGroup
  }
}

module brokerEnvironment 'modules/container-environment.bicep' = if (separateBrokerEnvironment) {
  name: 'broker-environment'
  params: {
    name: names.brokerEnvironment
    location: location
    tags: tags
    workspaceId: monitoring.outputs.workspaceId
    subnetId: brokerSubnetId
    internal: true
    infrastructureResourceGroupName: brokerInfrastructureGroup
  }
}

module databaseEndpoint 'modules/private-endpoint.bicep' = if (joinNetwork) {
  name: 'database-endpoint'
  params: {
    name: names.endpoints.database
    location: location
    tags: tags
    targetResourceId: postgres.outputs.id
    groupId: 'postgresqlServer'
    subnetId: endpointSubnetId
    privateDnsZoneId: databaseZone
  }
}

module keyVaultEndpoint 'modules/private-endpoint.bicep' = if (joinNetwork) {
  name: 'key-vault-endpoint'
  params: {
    name: names.endpoints.keyVault
    location: location
    tags: tags
    targetResourceId: keyVault.outputs.id
    groupId: 'vault'
    subnetId: endpointSubnetId
    privateDnsZoneId: keyVaultZone
  }
}

module registryEndpoint 'modules/private-endpoint.bicep' = if (registryHasEndpoint) {
  name: 'registry-endpoint'
  params: {
    name: names.endpoints.registry
    location: location
    tags: tags
    targetResourceId: registry.outputs.id
    groupId: 'registry'
    subnetId: endpointSubnetId
    privateDnsZoneId: registryZone
  }
}

// What the second pass's four written requests need (07 section 6). Object ids are read from
// the deployment at the keyboard and written nowhere in the repository.
output studioPrincipalId string = identities.outputs.studioPrincipalId
output brokerPrincipalId string = identities.outputs.brokerPrincipalId
output migratePrincipalId string = identities.outputs.migratePrincipalId
output rotateKeyPrincipalId string = identities.outputs.rotateKeyPrincipalId
output mockSourcePrincipalId string = identities.outputs.mockSourcePrincipalId
output pipelinePrincipalId string = identities.outputs.pipelinePrincipalId
// The platform team writes each of these into its zone (07 section 6, pass 2).
output privateEndpointNames array = joinNetwork ? concat([
  databaseEndpoint!.outputs.name
  keyVaultEndpoint!.outputs.name
], registryHasEndpoint ? [
  registryEndpoint!.outputs.name
] : []) : []
output studioEnvironmentDomain string = studioEnvironment.outputs.defaultDomain
output brokerEnvironmentDomain string = separateBrokerEnvironment ? brokerEnvironment!.outputs.defaultDomain : ''
output registryLoginServer string = registry.outputs.loginServer
output keyVaultUri string = keyVault.outputs.vaultUri
output databaseHost string = postgres.outputs.fullyQualifiedDomainName
output appInsightsConnectionString string = monitoring.outputs.appInsightsConnectionString
// The three values for `studio`'s audit anchor settings (applications.bicep). With an endpoint
// passed in, the ingestion address is that endpoint's and this one is empty.
output auditWorkspaceId string = monitoring.outputs.workspaceCustomerId
output auditDcrId string = monitoring.outputs.anchorRuleImmutableId
output auditIngestionEndpoint string = monitoring.outputs.anchorIngestionEndpoint

// Bind subsequent parameter reviews to this development deployment.
output integrationContext object = {
  resourceGroupId: resourceGroup().id
  location: location
  environment: environment
  names: names
  sandboxShape: effectiveSandboxShape
  deployMockSource: deployMockSource
  separateBrokerEnvironment: separateBrokerEnvironment
  network: joinNetwork ? {
    networkResourceGroupName: networkResourceGroupName
    virtualNetworkName: virtualNetworkName
    studioSubnetName: studioSubnetName
    endpointSubnetName: endpointSubnetName
  } : {}
}
output workspaceId string = monitoring.outputs.workspaceId
output workloadIdentities object = {
  studio: {
    id: identities.outputs.studioId
    clientId: identities.outputs.studioClientId
  }
  broker: {
    id: identities.outputs.brokerId
    clientId: identities.outputs.brokerClientId
  }
  migrate: {
    id: identities.outputs.migrateId
    clientId: identities.outputs.migrateClientId
  }
  rotateKey: {
    id: identities.outputs.rotateKeyId
    clientId: identities.outputs.rotateKeyClientId
  }
  mockSource: {
    id: identities.outputs.mockSourceId
  }
}
