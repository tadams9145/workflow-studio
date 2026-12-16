targetScope = 'resourceGroup'

param location string
param registryName string
param workspaceName string
param environmentName string
param appName string
param pullIdentityName string
param imageRepositoryAndDigest string
param tenantId string
param entraClientId string
param tags object
param allowedIpRanges array = []

@secure()
param storeMacKey string

@secure()
param entraClientSecret string = ''

resource registry 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = {
  name: registryName
}

resource workspace 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = {
  name: workspaceName
}

resource containerEnvironment 'Microsoft.App/managedEnvironments@2025-01-01' existing = {
  name: environmentName
}

resource pullIdentity 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = {
  name: pullIdentityName
}

var hasEntraClientSecret = !empty(entraClientSecret)
var ingressRanges = empty(allowedIpRanges) ? [
  '192.0.2.1/32' // TEST-NET-1
] : allowedIpRanges
var ingressRestrictions = [for (range, index) in ingressRanges: {
  name: 'allow-${index}'
  ipAddressRange: range
  action: 'Allow'
}]
var environmentDomain = containerEnvironment.properties.defaultDomain
var publicHost = '${appName}.${environmentDomain}'
var baseUrl = 'https://${publicHost}'
var healthRequest = {
  path: '/healthz'
  port: 8080
  httpHeaders: [
    { name: 'Host', value: publicHost }
  ]
}

resource app 'Microsoft.App/containerApps@2025-01-01' = {
  name: appName
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${pullIdentity.id}': {}
    }
  }
  properties: {
    environmentId: containerEnvironment.id
    configuration: {
      activeRevisionsMode: 'Single'
      identitySettings: [
        { identity: pullIdentity.id, lifecycle: 'None' }
      ]
      ingress: {
        external: true
        targetPort: 8080
        transport: 'http'
        allowInsecure: false
        ipSecurityRestrictions: ingressRestrictions
      }
      registries: [
        {
          server: registry.properties.loginServer
          identity: pullIdentity.id
        }
      ]
      secrets: [
        { name: 'store-mac-key', value: storeMacKey }
        ... (hasEntraClientSecret ? [
          { name: 'entra-client-secret', value: entraClientSecret }
        ] : [])
      ]
    }
    template: {
      containers: [
        {
          name: 'studio'
          image: '${registry.properties.loginServer}/${imageRepositoryAndDigest}'
          resources: {
            cpu: json('0.5')
            memory: '1Gi'
          }
          env: [
            { name: 'STUDIO_ALLOWED_HOSTS', value: publicHost }
            { name: 'STUDIO_PUBLIC_BASE_URL', value: baseUrl }
            { name: 'STUDIO_STORE_MAC_KEY', secretRef: 'store-mac-key' }
          ]
          probes: [
            { type: 'Startup', httpGet: healthRequest, periodSeconds: 12, failureThreshold: 10 }
            { type: 'Readiness', httpGet: healthRequest, periodSeconds: 5 }
            { type: 'Liveness', httpGet: healthRequest, periodSeconds: 10 }
          ]
        }
      ]
      scale: {
        minReplicas: 1
        maxReplicas: 1
      }
    }
  }
}

resource auth 'Microsoft.App/containerApps/authConfigs@2025-01-01' = {
  parent: app
  name: 'current'
  properties: {
    platform: {
      enabled: true
    }
    globalValidation: {
      unauthenticatedClientAction: 'RedirectToLoginPage'
      redirectToProvider: 'azureactivedirectory'
      excludedPaths: [
        '/healthz'
      ]
    }
    httpSettings: {
      requireHttps: true
    }
    identityProviders: {
      azureActiveDirectory: {
        enabled: true
        registration: {
          clientId: entraClientId
          ... (hasEntraClientSecret ? {
            clientSecretSettingName: 'entra-client-secret'
          } : {})
          openIdIssuer: uri(environment().authentication.loginEndpoint, '${tenantId}/v2.0')
        }
        validation: {
          allowedAudiences: [
            entraClientId
          ]
        }
      }
    }
  }
}

output publicBaseUrl string = baseUrl
output redirectUri string = '${baseUrl}/.auth/login/aad/callback'
output appId string = app.id
output logWorkspaceId string = workspace.id
