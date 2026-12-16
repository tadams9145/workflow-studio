// The `studio` application (07-INFRASTRUCTURE.md section 3; AR-23, ID-01, DM-06, SE-04).
// Written on paper: not compiled, never deployed.
//
// Exactly one replica, minimum and maximum, in single-revision mode: in a deployment the new
// revision starts as a standby and takes over when the old one stops (AR-23). The platform's
// stop signal gets a grace period of 30 seconds. Inbound is limited to an address list passed
// in at deployment: an empty list keeps ingress ON and locks it to one address that nothing
// uses (DM-06), because closing ingress would stop the probes.
//
// The key ring is a secret read from the key vault with this application's own identity and
// mounted as a file. A new version is picked up when a new revision starts (07 section 7). No
// secret has a value in this template and none is a parameter (rule 2 of section 7).
targetScope = 'resourceGroup'

param name string
param location string
param tags object
param environmentId string
param identityId string
param registryLoginServer string

@description('A repository and a digest: name@sha256:... Never a tag (rule 4 of section 7). The pipeline refuses anything else before it deploys.')
param image string

param cpu string
param memory string
param port int = 8080

@description('Address ranges that may reach the application. Passed in at deployment, never in a parameter file (DM-06). In production: the API Management subnet.')
param allowedIpRanges array

@description('True for development and test, where the application has a public address. False in production, where only the gateway reaches it.')
param ingressExternal bool

@description('The host name the application is called by, for the probes\' Host header. The application checks it (STUDIO_ALLOWED_HOSTS).')
param publicHost string

@description('The address of the key ring secret, without a version: the newest version is read at each revision start.')
param keyRingSecretUri string
param keyRingMountPath string

@description('Name and value pairs. Built in applications.bicep from setting-names.json.')
param settings array

// Lane 7F's contract (06-SPECS.md section 6): one anonymous path, GET and HEAD, an empty body.
// Plain `/healthz` is LIVENESS. `/healthz?probe=ready` is READINESS: 200 when the database is
// reachable, the schema is supported, the type packs are valid and, on the writer, the worker
// has reported; 503 otherwise. A standby is ready. Detail needs a signed-in read. The startup
// probe asks the same question as readiness.
//
// START. At start in production `studio` opens its audit anchor stream (06-SPECS.md section 5; audit-anchors.md):
// it writes one row and waits, bounded at 420 seconds, for it to be readable, then reads the
// database and the identity's token. The startup probe asks the same question as readiness and
// must outlast all of that, or the platform replaces a container that was only waiting. Its window
// is the delay and then one period for each failure after the first, and the threshold is
// already at the most the platform is documented to allow, so the period carries it: at
// least 525 seconds. Only this probe is long. Once it has passed, liveness and readiness check
// the running container as fast as before.
param startupInitialDelaySeconds int = 30
param startupPeriodSeconds int = 55

// PAIRING: an image built before lane 7F answers 200 to `/healthz` whatever the query, so under
// this readiness path it would be reported ready when it is not. This template is for the image
// of the same commit, and the pipeline takes both from one commit, a roll-back included
// (pipelines/templates/deploy-stage.yml). The sandbox template, deploy/main.bicep, runs the
// older image and keeps the plain path.
param livenessPath string = '/healthz'
param readinessPath string = '/healthz?probe=ready'

var ingressRanges = empty(allowedIpRanges) ? [
  '192.0.2.1/32' // TEST-NET-1: an address that nothing uses
] : allowedIpRanges
var ingressRestrictions = [for (range, index) in ingressRanges: {
  name: 'allow-${index}'
  ipAddressRange: range
  action: 'Allow'
}]

var hostHeader = [
  { name: 'Host', value: publicHost }
]
var livenessRequest = { path: livenessPath, port: port, httpHeaders: hostHeader }
var readinessRequest = { path: readinessPath, port: port, httpHeaders: hostHeader }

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
        external: ingressExternal
        targetPort: port
        transport: 'http'
        allowInsecure: false
        ipSecurityRestrictions: ingressRestrictions
      }
      registries: [
        {
          server: registryLoginServer
          identity: identityId
        }
      ]
      secrets: [
        {
          name: 'key-ring'
          keyVaultUrl: keyRingSecretUri
          identity: identityId
        }
      ]
    }
    template: {
      terminationGracePeriodSeconds: 30
      containers: [
        {
          name: 'studio'
          image: '${registryLoginServer}/${image}'
          resources: {
            cpu: json(cpu)
            memory: memory
          }
          env: settings
          volumeMounts: [
            { volumeName: 'key-ring', mountPath: keyRingMountPath }
          ]
          probes: [
            { type: 'Startup', httpGet: readinessRequest, initialDelaySeconds: startupInitialDelaySeconds, periodSeconds: startupPeriodSeconds, failureThreshold: 10 }
            { type: 'Liveness', httpGet: livenessRequest, periodSeconds: 10 }
            { type: 'Readiness', httpGet: readinessRequest, periodSeconds: 5 }
          ]
        }
      ]
      volumes: [
        {
          name: 'key-ring'
          storageType: 'Secret'
          secrets: [
            { secretRef: 'key-ring', path: 'key-ring' }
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
