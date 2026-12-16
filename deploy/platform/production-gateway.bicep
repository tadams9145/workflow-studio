// The gateway's configuration in production (07-INFRASTRUCTURE.md section 8.1; IN-03; ID-01,
// SE-14). THE TARGET, UNCONFIRMED until a landing zone is named. Written on paper: not
// compiled, never run. It is its own entry so that applications.bicep never mentions it.
//
// What it publishes:
//   - `/api/`, which must carry a token. The gateway checks its issuer, tenant and audience and
//     passes the call on with the token unchanged. `studio` checks it again; the gateway is not
//     trusted to have done so.
//   - the interface's files, read only and with no token: they hold no data.
//   - NOT the health check, and no operation that could reach it.
// It caches nothing, repeats no call (during a deployment `studio` answers writes with 503 and a
// retry time, which the gateway passes through unchanged), and captures no body and no
// Authorization header. The policy is policies/studio-api.xml.
targetScope = 'resourceGroup'

param serviceName string

@description('The address of `studio` inside the network. Passed in at deployment.')
param studioBackendUrl string
@description('The audience of the environment\'s registration, from the second pass.')
param apiAudience string

@description('A first line of defence for each caller, by object id. The limits that matter are enforced in `studio` (06-SPECS.md section 10).')
param callsPerMinutePerCaller int = 600

resource service 'Microsoft.ApiManagement/service@2022-08-01' existing = {
  name: serviceName
}

// Named values are not secret: the tenant, the audience, the sign-in endpoint and a number.
resource tenantId 'Microsoft.ApiManagement/service/namedValues@2022-08-01' = {
  parent: service
  name: 'tenant-id'
  properties: {
    displayName: 'tenant-id'
    value: tenant().tenantId
    secret: false
  }
}

resource audience 'Microsoft.ApiManagement/service/namedValues@2022-08-01' = {
  parent: service
  name: 'api-audience'
  properties: {
    displayName: 'api-audience'
    value: apiAudience
    secret: false
  }
}

resource loginEndpoint 'Microsoft.ApiManagement/service/namedValues@2022-08-01' = {
  parent: service
  name: 'login-endpoint'
  properties: {
    displayName: 'login-endpoint'
    value: environment().authentication.loginEndpoint
    secret: false
  }
}

resource rateLimit 'Microsoft.ApiManagement/service/namedValues@2022-08-01' = {
  parent: service
  name: 'rate-limit-calls'
  properties: {
    displayName: 'rate-limit-calls'
    value: string(callsPerMinutePerCaller)
    secret: false
  }
}

resource studioApi 'Microsoft.ApiManagement/service/apis@2022-08-01' = {
  parent: service
  name: 'studio-api'
  properties: {
    displayName: 'studio-api'
    path: 'api'
    protocols: [
      'https'
    ]
    serviceUrl: studioBackendUrl
    subscriptionRequired: false
  }
}

var apiMethods = [
  'GET'
  'POST'
  'PUT'
  'PATCH'
  'DELETE'
]

resource apiOperations 'Microsoft.ApiManagement/service/apis/operations@2022-08-01' = [for method in apiMethods: {
  parent: studioApi
  name: 'any-${toLower(method)}'
  properties: {
    displayName: 'any-${toLower(method)}'
    method: method
    urlTemplate: '/*'
  }
}]

resource studioApiPolicy 'Microsoft.ApiManagement/service/apis/policies@2022-08-01' = {
  parent: studioApi
  name: 'policy'
  dependsOn: [
    tenantId
    audience
    loginEndpoint
    rateLimit
  ]
  properties: {
    format: 'rawxml'
    value: loadTextContent('policies/studio-api.xml')
  }
}

// The interface's files: no token, read only. They contain no data.
resource studioInterface 'Microsoft.ApiManagement/service/apis@2022-08-01' = {
  parent: service
  name: 'studio-interface'
  properties: {
    displayName: 'studio-interface'
    path: ''
    protocols: [
      'https'
    ]
    serviceUrl: studioBackendUrl
    subscriptionRequired: false
  }
}

resource interfaceGet 'Microsoft.ApiManagement/service/apis/operations@2022-08-01' = {
  parent: studioInterface
  name: 'files-get'
  properties: {
    displayName: 'files-get'
    method: 'GET'
    urlTemplate: '/*'
  }
}

resource interfaceHead 'Microsoft.ApiManagement/service/apis/operations@2022-08-01' = {
  parent: studioInterface
  name: 'files-head'
  properties: {
    displayName: 'files-head'
    method: 'HEAD'
    urlTemplate: '/*'
  }
}
