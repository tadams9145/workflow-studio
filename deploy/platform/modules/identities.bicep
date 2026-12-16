// Managed identities, one for each workload; none shared, none with a secret
// (07-INFRASTRUCTURE.md section 5). Written on paper.
//
// What each may do is a role assignment, and role assignments are pass 2 (access.bicep),
// run by someone who may grant access. This template creates the identities only.
//
// Development's pipeline identity is created here, in the first pass, and tied to the
// customer's project through a federated credential (IN-11). Test's and production's are
// made by the platform team before the first pass (ID-11), so `createPipelineIdentity` is off
// for them and no pipeline identity is created.
targetScope = 'resourceGroup'

param location string
param tags object

@description('Names for studio, broker, migrate, rotateKey, mockSource and pipeline. Passed in at deployment.')
param identityNames object

param deployMockSource bool
param createPipelineIdentity bool

@description('The issuer and subject that the customer\'s Azure DevOps service connection presents. Empty means no federated credential is made here.')
param pipelineFederationIssuer string = ''
param pipelineFederationSubject string = ''

resource studio 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: identityNames.studio
  location: location
  tags: tags
}

resource broker 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: identityNames.broker
  location: location
  tags: tags
}

resource migrate 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: identityNames.migrate
  location: location
  tags: tags
}

resource rotateKey 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = {
  name: identityNames.rotateKey
  location: location
  tags: tags
}

resource mockSource 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = if (deployMockSource) {
  name: identityNames.mockSource
  location: location
  tags: tags
}

resource pipeline 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = if (createPipelineIdentity) {
  name: identityNames.pipeline
  location: location
  tags: tags
}

resource pipelineFederation 'Microsoft.ManagedIdentity/userAssignedIdentities/federatedIdentityCredentials@2023-01-31' = if (createPipelineIdentity && !empty(pipelineFederationSubject)) {
  parent: pipeline
  name: 'azure-devops-service-connection'
  properties: {
    issuer: pipelineFederationIssuer
    subject: pipelineFederationSubject
    audiences: [
      'api://AzureADTokenExchange'
    ]
  }
}

output studioId string = studio.id
output studioPrincipalId string = studio.properties.principalId
output studioClientId string = studio.properties.clientId
output brokerId string = broker.id
output brokerPrincipalId string = broker.properties.principalId
output brokerClientId string = broker.properties.clientId
output migrateId string = migrate.id
output migratePrincipalId string = migrate.properties.principalId
output migrateClientId string = migrate.properties.clientId
output rotateKeyId string = rotateKey.id
output rotateKeyPrincipalId string = rotateKey.properties.principalId
output rotateKeyClientId string = rotateKey.properties.clientId
output mockSourceId string = deployMockSource ? mockSource!.id : ''
output mockSourcePrincipalId string = deployMockSource ? mockSource!.properties.principalId : ''
output pipelinePrincipalId string = createPipelineIdentity ? pipeline!.properties.principalId : ''
output pipelineClientId string = createPipelineIdentity ? pipeline!.properties.clientId : ''
