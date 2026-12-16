// The `broker` application (07-INFRASTRUCTURE.md section 3; IN-04, SE-13, AR-24). Written on
// paper: not compiled, never deployed.
//
// It takes no call from outside: ingress is internal to its container environment, which in
// test and production is an internal-only environment of its own. It has no database setting
// and no credential to the database, and `studio` has none to a source or a model (PC-10).
// One to two replicas, and a stop period long enough for a call in flight.
//
// START. The broker is the studio image started with another command (06-SPECS.md section 4.3),
// so the container is given the broker service's own entry point and the image's default,
// which is studio's, is not left to run. The module's documented command is
//     python -m workflow_studio_server.broker.service --host 0.0.0.0 --port 8080
// and its host defaults to the loopback address, which no ingress can reach, so the host is given here.
// `command` and `args` are both set so that the image's CMD is replaced whichever of them the
// platform applies it to. The module's name is lane 7A's to rename, in this one place.
// PROBES. Plain `/healthz` is LIVENESS. `/healthz?probe=ready` is READINESS, and the startup
// probe asks the same question: it covers the broker's validated configuration and its
// constructed adapters, and nothing about whether a source can be reached, which is a question
// of each call and is never a reason to take the broker out of service. The broker checks no host,
// so its probes send no header. THE PAIRING: a broker image from before the service answers the
// ready probe itself ignores a query and answers 200 to it, so readiness would then be liveness
// and would say ready for a broker that is not. This template is for the image of the same commit,
// which the pipeline guarantees by taking deploy/platform from the commit the images were built
// from (pipelines/README.md).
targetScope = 'resourceGroup'

param name string
param location string
param tags object
param environmentId string
param identityId string
param registryLoginServer string

@description('A repository and a digest: name@sha256:... Never a tag.')
param image string

param cpu string
param memory string

@minValue(1)
@maxValue(2)
param minReplicas int
@minValue(1)
@maxValue(2)
param maxReplicas int

// The service's own port and health path (packages/workflow-studio-server/src/workflow_studio_server/broker/service.py: PORT, HEALTH_PATH).
param port int = 8080
param livenessPath string = '/healthz'
param readinessPath string = '/healthz?probe=ready'

@description('Long enough for a model call that is in flight to finish.')
param terminationGracePeriodSeconds int = 120

@description('Name and value pairs. Built in applications.bicep from setting-names.json.')
param settings array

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
      terminationGracePeriodSeconds: terminationGracePeriodSeconds
      containers: [
        {
          name: 'broker'
          image: '${registryLoginServer}/${image}'
          command: [
            'python'
            '-m'
            'workflow_studio_server.broker.service'
          ]
          args: [
            '--host'
            '0.0.0.0'
            '--port'
            string(port)
          ]
          resources: {
            cpu: json(cpu)
            memory: memory
          }
          env: settings
          probes: [
            { type: 'Startup', httpGet: { path: readinessPath, port: port }, periodSeconds: 12, failureThreshold: 10 }
            { type: 'Liveness', httpGet: { path: livenessPath, port: port }, periodSeconds: 10 }
            { type: 'Readiness', httpGet: { path: readinessPath, port: port }, periodSeconds: 5 }
          ]
        }
      ]
      scale: {
        minReplicas: minReplicas
        maxReplicas: maxReplicas
      }
    }
  }
}

output id string = app.id
output fqdn string = app.properties.configuration.ingress.fqdn
