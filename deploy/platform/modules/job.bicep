// A manual job with its own identity: `migrate` and `rotate-key` (07-INFRASTRUCTURE.md
// sections 3 and 5; AR-26, AR-28, SE-04). Written on paper: not compiled, never run.
//
// Started by the pipeline, one run at a time, never by a person from a shell. The job's
// identity can pull its image and, by its own roles in access.bicep, do the one thing it is
// for. It prints nothing a person could not read in the repository: no setting here holds a
// secret value.
targetScope = 'resourceGroup'

param name string
param location string
param tags object
param environmentId string
param identityId string
param registryLoginServer string

@description('A repository and a digest: name@sha256:... Never a tag.')
param image string

param cpu string = '0.5'
param memory string = '1Gi'

@description('Run the Studio job module from the qualified image, with one explicit action.')
param command array

@description('Name and value pairs. Built in applications.bicep from setting-names.json.')
param settings array

@minValue(60)
param replicaTimeoutSeconds int = 600

resource job 'Microsoft.App/jobs@2025-01-01' = {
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
      triggerType: 'Manual'
      replicaTimeout: replicaTimeoutSeconds
      replicaRetryLimit: 0
      manualTriggerConfig: {
        parallelism: 1
        replicaCompletionCount: 1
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
          name: name
          image: '${registryLoginServer}/${image}'
          command: command
          args: []
          resources: {
            cpu: json(cpu)
            memory: memory
          }
          env: settings
        }
      ]
    }
  }
}

output id string = job.id
output name string = job.name
