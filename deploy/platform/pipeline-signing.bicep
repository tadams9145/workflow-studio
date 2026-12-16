// The key that signs images (SE-06; 07-INFRASTRUCTURE.md section 10): held in a key vault as a
// key that can be used and not read, in a vault that holds nothing else, in a resource group
// apart from every environment. Development's resource group serves until the platform team
// names one (IN-01; 09-GATES.md section 3). When it exists, run this template there to make a
// new key, and commit its public half beside the old one before the first production deployment.
//
// Written on paper (lane 8B): not compiled, never run. The one role assignment here is the
// signer's right to use the key. Only the identity behind development's service connection
// may sign, in the sign-and-push stage; a deployment checks a signature with the public half,
// which is committed in the repository, so no deployment needs a path to this vault.
//
// Who can administer the vault is recorded by lane 8B in docs/build-status.md, because
// whoever can administer it could sign. The ids of administrators are not parameters here.
targetScope = 'resourceGroup'

param location string
param tags object
param vaultName string
param keyName string
param workspaceId string
@description('The identity behind development\'s Azure DevOps service connection.')
param pipelinePrincipalId string
@description('The pipeline\'s agents sit in the non-production network. False needs a private path from them, which the platform team provides.')
param allowPublicNetworkAccess bool = false

var roles = {
  keyVaultCryptoUser: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', '12338af0-0e69-4776-bea7-57ae8d297424')
}

module vault 'modules/key-vault.bicep' = {
  name: 'signing-vault'
  params: {
    name: vaultName
    location: location
    tags: tags
    workspaceId: workspaceId
    allowPublicNetworkAccess: allowPublicNetworkAccess
  }
}

resource signingVault 'Microsoft.KeyVault/vaults@2023-07-01' existing = {
  name: vaultName
  dependsOn: [
    vault
  ]
}

// An elliptic-curve key that can sign and verify. It is not exportable, so its private half
// cannot be carried to another subscription: a new key is made when the platform team's group exists.
resource signingKey 'Microsoft.KeyVault/vaults/keys@2023-07-01' = {
  parent: signingVault
  name: keyName
  properties: {
    kty: 'EC'
    curveName: 'P-256'
    keyOps: [
      'sign'
      'verify'
    ]
    attributes: {
      enabled: true
    }
  }
}

resource signerUsesKey 'Microsoft.Authorization/roleAssignments@2022-04-01' = {
  name: guid(signingKey.id, pipelinePrincipalId, roles.keyVaultCryptoUser)
  scope: signingKey
  properties: {
    principalId: pipelinePrincipalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: roles.keyVaultCryptoUser
  }
}

// The key's address, which the signer names. The public half is downloaded from here once and
// committed (pipelines/signing/README.md). Nothing secret is an output.
output keyId string = signingKey.properties.keyUri
