// The mock source (07-INFRASTRUCTURE.md section 3; AR-11, 05-PLAN.md lane 9A). Written on paper.
//
// A synthetic source for development and test. It is its own image and every answer it gives
// is marked synthetic in the code. It starts SWITCHED OFF: applications.bicep declares it only
// when `deployMockSource` is true, which the lead sets when lane 9A merges. It is never
// deployed to production, and a test fails if the production parameter file asks for it.
// No call from outside: ingress is internal to its container environment.
targetScope = 'resourceGroup'

param name string
param location string
param tags object
param environmentId string
param identityId string
param registryLoginServer string

@description('The mock\'s own image, by digest. Lane 9A builds it.')
param image string

param cpu string = '0.25'
param memory string = '0.5Gi'

// PLACEHOLDER (lane 9A fixes the port and the health path).
param port int = 8080
param livenessPath string = '/healthz'
param settings array = []

resource app 'Microsoft.App/containerApps@2025-01-01' = {
  name: name
  location: location
  tags: tags
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: {
      '${identityId}': {}
    }
  }
  properties: {
    environmentId: environmentId
    configuration: {
      activeRevisionsMode: 'Single'
      identitySettings: [
        { identity: identityId, lifecycle: 'All' }
      ]
      ingress: {
        external: false
        targetPort: port
        transport: 'http'
        allowInsecure: false
      }
      registries: [
        {
          server: registryLoginServer
          identity: identityId
        }
      ]
    }
    template: {
      containers: [
        {
          name: 'mock-source'
          image: '${registryLoginServer}/${image}'
          resources: {
            cpu: json(cpu)
            memory: memory
          }
          env: settings
          probes: [
            { type: 'Liveness', httpGet: { path: livenessPath, port: port }, periodSeconds: 10 }
            { type: 'Readiness', httpGet: { path: livenessPath, port: port }, periodSeconds: 5 }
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

output id string = app.id
output fqdn string = app.properties.configuration.ingress.fqdn
