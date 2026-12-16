// Pass 2 of 07-INFRASTRUCTURE.md section 6: only the role assignments of section 5, and the
// database's Entra administrator. Run by an administrator, or by a pipeline identity the
// platform team allows to assign roles within the resource group (IN-15). Neither the build
// team nor the pipeline's ordinary identity runs this (10-RULES.md section 3: a lane may not
// create a role assignment).
//
// Written on paper (lane 8A): not compiled, never run. Principal ids are read from the first
// pass's outputs at the keyboard and passed in. They are written nowhere in the repository.
//
// Not here: the database roles (database-roles.sql), the sign-in registration's roles and
// addresses (second-pass-requests.md), the private endpoints' names in the platform team's
// zones, and the pipeline's signing vault (pipeline-signing.bicep).
targetScope = 'resourceGroup'

// ---- Names of what pass 1 made ------------------------------------------------------------
param registryName string
param keyVaultName string

// The two NAMED SECRETS every key-vault role below is scoped to (SE-04, SE-05). Neither is made by
// a template. They are prerequisites that a person makes before this template runs, one request
// first in second-pass-requests.md. They are looked up here with `existing`, so if the key ring's
// secret is not there the deployment fails and grants nothing: nothing is granted on a vault.
param keyRingSecretName string = 'studio-key-ring'
@description('Empty while no source needs a secret. Then the broker is given no role on the vault at all.')
param sourceSecretName string = ''
param appInsightsName string
param workspaceName string
@description('The custom table that holds the audit anchors. Fixed by lane 7E; it must match the first pass and telemetry-names.json.')
@allowed(['StudioAuditAnchors_CL'])
param anchorTableName string = 'StudioAuditAnchors_CL'
@description('The data collection rule that is the only way into that table, made by the first pass.')
param anchorRuleName string

// ---- Principal ids, passed in at deployment ---------------------------------------------------
param studioPrincipalId string
param brokerPrincipalId string
param migratePrincipalId string
param rotateKeyPrincipalId string
@description('Empty where there is no mock source (production).')
param mockSourcePrincipalId string = ''
@description('The identity behind the environment\'s Azure DevOps service connection.')
param pipelinePrincipalId string
@description('Only in development, where the program made the pipeline identity (ID-11). In test and production the platform team gave its role on the group before the first pass.')
param grantPipelineResourceGroupRole bool = false
@description('Development only: the identities behind test\'s and production\'s service connections, which may read a release\'s images here and nothing else (SE-09).')
param releaseReaderPrincipalIds array = []
@description('Empty means no administrator is set. Otherwise the object id of the group that is empty in normal running and filled only through just-in-time elevation (ID-10).')
param databaseAdministratorGroupObjectId string = ''
param databaseAdministratorGroupName string = ''
param databaseServerName string = ''

var roles = {
  // Built-in role ids are public constants (05-PLAN.md check PC-05).
  acrPull: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '7f951dda-4ed3-4680-a7ca-43fe172d538d')
  acrPush: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '8311e382-0749-4cb8-b61a-304f252e45ec')
  keyVaultSecretsUser: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '4633458b-17de-408a-b874-0445c86b69e6')
  monitoringMetricsPublisher: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '3913510d-42f4-4e42-8a64-420c390055eb')
  contributor: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', 'b24988ac-6180-42a0-ab88-20f7382dd24c')
}

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: registryName
}

resource keyVault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: keyVaultName
}

// Never optional: the key ring's secret is a prerequisite of this pass.
resource keyRingSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = {
  parent: keyVault
  name: keyRingSecretName
}

// The broker's one source secret, if a source must have one. It can never be the key ring.
resource sourceSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' existing = if (!empty(sourceSecretName) && sourceSecretName != keyRingSecretName) {
  parent: keyVault
  name: sourceSecretName
}

resource appInsights 'Microsoft.Insights/components@2020-02-02' existing = {
  name: appInsightsName
}

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: workspaceName
}

resource anchorRule 'Microsoft.Insights/dataCollectionRules@2023-03-11' existing = {
  name: anchorRuleName
}

// ---- Two custom roles, so that nobody holds more than the design gives them ------------------
// POINT TO CHECK (07 section 7: "Access to one secret", "Reading anchors back"). The action
// names below are from the vendor's documentation as the planning session knew it and have not
// been confirmed against a deployment.

// The key ring: read it, add a version. `rotate-key` is the only identity that holds this, and it
// holds it on the one named secret.
resource keyRingWriterRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(resourceGroup().id, 'key-ring-writer')
  properties: {
    roleName: 'Studio key ring writer (${resourceGroup().name})'
    description: 'Read one named secret, the key ring, and write a new version of it. Granted on that secret alone, never on the vault.'
    type: 'CustomRole'
    permissions: [
      {
        actions: []
        notActions: []
        dataActions: [
          'Microsoft.KeyVault/vaults/secrets/getSecret/action'
          'Microsoft.KeyVault/vaults/secrets/readMetadata/action'
          'Microsoft.KeyVault/vaults/secrets/setSecret/action'
        ]
        notDataActions: []
      }
    ]
    assignableScopes: [
      resourceGroup().id
    ]
  }
}

// The audit anchors: `studio` reads back its own anchors, and no other table (07 section 5).
resource anchorReaderRole 'Microsoft.Authorization/roleDefinitions@2022-04-01' = {
  name: guid(resourceGroup().id, 'anchor-reader', anchorTableName)
  properties: {
    roleName: 'Studio anchor reader (${resourceGroup().name})'
    description: 'Query one table of the workspace, the audit anchors, and no other.'
    type: 'CustomRole'
    permissions: [
      {
        actions: [
          'Microsoft.OperationalInsights/workspaces/read'
          'Microsoft.OperationalInsights/workspaces/query/read'
        ]
        notActions: []
        dataActions: [
          'Microsoft.OperationalInsights/workspaces/tables/data/read'
        ]
        notDataActions: []
      }
    ]
    assignableScopes: [
      resourceGroup().id
    ]
  }
}

// ---- Images: every workload pulls its own; only the pipeline pushes -----------------------------
var pullPrincipalIds = filter([
  studioPrincipalId
  brokerPrincipalId
  migratePrincipalId
  rotateKeyPrincipalId
  mockSourcePrincipalId
], principal => !empty(principal))

resource pullAssignments 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for principal in pullPrincipalIds: {
  name: guid(registry.id, principal, roles.acrPull)
  scope: registry
  properties: {
    principalId: principal
    principalType: 'ServicePrincipal'
    roleDefinitionId: roles.acrPull
  }
}]

resource pipelinePush 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(pipelinePrincipalId)) {
  name: guid(registry.id, pipelinePrincipalId, roles.acrPush)
  scope: registry
  properties: {
    principalId: pipelinePrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: roles.acrPush
  }
}

resource releaseReaders 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for principal in releaseReaderPrincipalIds: {
  name: guid(registry.id, principal, roles.acrPull)
  scope: registry
  properties: {
    principalId: principal
    principalType: 'ServicePrincipal'
    roleDefinitionId: roles.acrPull
  }
}]

// ---- The key ring: `studio` reads it, `rotate-key` reads and writes it -----------------------
resource studioKeyRing 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyRingSecret.id, studioPrincipalId, roles.keyVaultSecretsUser)
  scope: keyRingSecret
  properties: {
    principalId: studioPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: roles.keyVaultSecretsUser
  }
}

resource rotateKeyRing 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(keyRingSecret.id, rotateKeyPrincipalId, keyRingWriterRole.id)
  scope: keyRingSecret
  properties: {
    principalId: rotateKeyPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: keyRingWriterRole.id
  }
}

// ---- The source secret, if one must exist: only the broker reads it, on that secret alone ------
resource brokerSourceSecret 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(sourceSecretName) && sourceSecretName != keyRingSecretName) {
  name: guid(sourceSecret.id, brokerPrincipalId, roles.keyVaultSecretsUser)
  scope: sourceSecret
  properties: {
    principalId: brokerPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: roles.keyVaultSecretsUser
  }
}

// ---- Telemetry and anchors ------------------------------------------------------------------------
resource studioTelemetry 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appInsights.id, studioPrincipalId, roles.monitoringMetricsPublisher)
  scope: appInsights
  properties: {
    principalId: studioPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: roles.monitoringMetricsPublisher
  }
}

resource brokerTelemetry 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(appInsights.id, brokerPrincipalId, roles.monitoringMetricsPublisher)
  scope: appInsights
  properties: {
    principalId: brokerPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: roles.monitoringMetricsPublisher
  }
}

resource studioAnchorReader 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(workspace.id, studioPrincipalId, anchorReaderRole.id)
  scope: workspace
  properties: {
    principalId: studioPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: anchorReaderRole.id
    // The table is a resource attribute, not a provider operation name.
    conditionVersion: '2.0'
    condition: '(!(ActionMatches{\'Microsoft.OperationalInsights/workspaces/tables/data/read\'}) OR (@Resource[Microsoft.OperationalInsights/workspaces/tables:name] StringEquals \'${anchorTableName}\'))'
  }
}

// `studio` alone sends anchors, to the one rule, and the role is scoped to that rule so that it
// opens no other table and no other rule (C-11). The token's audience is the monitor's own and
// is lane 7E's to ask for (audit-anchors.md). `broker` is given nothing here.
resource studioAnchorWriter 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(anchorRule.id, studioPrincipalId, roles.monitoringMetricsPublisher)
  scope: anchorRule
  properties: {
    principalId: studioPrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: roles.monitoringMetricsPublisher
  }
}

// ---- The pipeline in development: deploy into the group and start the jobs --------------------
// Its right to join development's subnets is given by someone with authority over the network's
// group: modules/subnet-join.bicep, run at that group's scope.
resource pipelineDeploy 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (grantPipelineResourceGroupRole) {
  name: guid(resourceGroup().id, pipelinePrincipalId, roles.contributor)
  properties: {
    principalId: pipelinePrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: roles.contributor
  }
}

// ---- The database's Entra administrator: a group, empty in normal running (ID-10) ---------------
resource databaseServer 'Microsoft.DBforPostgreSQL/flexibleServers@2024-08-01' existing = if (!empty(databaseAdministratorGroupObjectId)) {
  name: databaseServerName
}

resource databaseAdministrator 'Microsoft.DBforPostgreSQL/flexibleServers/administrators@2024-08-01' = if (!empty(databaseAdministratorGroupObjectId)) {
  parent: databaseServer
  name: databaseAdministratorGroupObjectId
  properties: {
    principalType: 'Group'
    principalName: databaseAdministratorGroupName
    tenantId: tenant().tenantId
  }
}
