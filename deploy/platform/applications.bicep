// Pass 3 of 07-INFRASTRUCTURE.md section 6: both services, the two jobs, the mock source outside
// production, and the alerts. Run by the pipeline (IN-15). The gateway's configuration in
// production is its own entry, production-gateway.bicep, so that this file never mentions it.
//
// Written on paper (lane 8A): not compiled, never run. Identifiers are passed in at deployment.
// Setting names come from setting-names.json and nowhere else.
//
// ORDER (07 section 6, "Inside the third pass the order is fixed"). The key ring does not exist
// until `rotate-key` has run once, and `studio` mounts it, so this template runs in two phases
// and the pipeline runs the jobs between them:
//   1. phase 'jobs'      creates or updates `migrate` and `rotate-key`.
//   2. the pipeline starts `rotate-key` (on the very first run only, so that no person ever sees
//      a key) and then `migrate`, and waits for each to succeed.
//   3. phase 'services'  starts `broker`, then `studio` (the mock source first, where there is one).
// A first deployment and every later release run 1, 2 and 3 in that order. Phase 'all' is for a
// preview of the whole change and for a fresh deployment where the key ring already exists.
targetScope = 'resourceGroup'

@allowed([
  'development'
  'test'
  'production'
])
param environment string

@description('development for the development environment; production for test and production (06-SPECS.md section 11).')
@allowed([
  'development'
  'production'
])
param profile string

@allowed([
  'jobs'
  'services'
  'all'
])
param phase string

param location string
param tags object

@description('Passed in: studioEnvironment, brokerEnvironment, apps {studio, broker, mockSource}, jobs {migrate, rotateKey}, actionGroup.')
param names object

@description('Each identity as {id, clientId}: studio, broker, migrate, rotateKey, mockSource.')
param identities object
param studioPrincipalId string
param pipelinePrincipalId string

@description('Repository and digest for each image: studio, broker, mockSource. A job runs the studio image unless images.migrate or images.rotateKey names another. Never a tag.')
param images object
param registryLoginServer string

param keyVaultUri string
param keyRingSecretName string = 'studio-key-ring'
param databaseHost string
param databaseName string
@description('The database role names {studio, migrate}: the managed identities\' names, as database-roles.sql made them.')
param databaseRoleNames object

param workspaceId string
param appInsightsConnectionString string
@description('The audit anchor stream (connections C-11 and C-21; lane 7E). All three are identifiers read from the first pass\'s outputs and passed at deployment, never in a parameter file: the workspace\'s customer id, the address the anchors are sent to, and the data collection rule\'s immutable id.')
param auditWorkspaceId string
param auditIngestionEndpoint string
param auditDcrId string
param alertEmailAddresses array

@description('Passed in at deployment, never in a parameter file (DM-06). Corporate ranges and the one address the pipeline\'s agents call from; in production, the API Management subnet. Empty locks ingress to one address that nothing uses.')
param allowedIpRanges array

// ---- Identifiers of the environment's registration, from the second pass ----------------------
param entraApiAudience string
param entraApiScope string
param entraSpaClientId string
param entraBrokerAudience string

@description('In production, the gateway\'s host name. Empty: the application\'s own address (development and test).')
param publicHostOverride string = ''

// ---- Switches and sizes: the parameter file holds exactly these ------------------------------------
param separateBrokerEnvironment bool
@description('Switched off until lane 9A merges; absent in production.')
param deployMockSource bool
param studioCpu string
param studioMemory string
param brokerCpu string
param brokerMemory string
@minValue(1)
@maxValue(2)
param brokerMinReplicas int
@minValue(1)
@maxValue(2)
param brokerMaxReplicas int
@allowed([
  'none'
  'scripted'
  'gateway'
])
param modelAdapter string
@allowed([
  'required'
  'provisional'
])
param certification string
param allowUncertified bool
@allowed([
  'off'
  'azure-monitor'
])
param telemetry string
@description('One entry for each registered source: {name, adapter, data}. adapter is fixture or http-contract; data is synthetic or live.')
param sources array

// ---- Identifiers passed in at deployment ------------------------------------------------------------
@description('Required when modelAdapter is gateway: {endpoint, deployment, audience}, from the model gateway\'s owner.')
param modelGateway object = {}
@description('A live source\'s address, keyed by source name. A source that reads the mock needs none.')
param sourceUrls object = {}

var settingNames = loadJsonContent('setting-names.json').names
var telemetryNames = loadJsonContent('telemetry-names.json').names
var keyRingDirectory = '/run/key-ring'
var keyRingFile = '${keyRingDirectory}/key-ring'
var keyRingSecretUri = '${keyVaultUri}secrets/${keyRingSecretName}'

resource studioEnvironment 'Microsoft.App/managedEnvironments@2025-01-01' existing = {
  name: names.studioEnvironment
}

resource brokerEnvironment 'Microsoft.App/managedEnvironments@2025-01-01' existing = if (separateBrokerEnvironment) {
  name: names.brokerEnvironment
}

var studioDomain = studioEnvironment.properties.defaultDomain
var studioHost = empty(publicHostOverride) ? '${names.apps.studio}.${studioDomain}' : publicHostOverride
// Where `broker` and the mock source live. Test and production: the broker's own internal
// environment, whose applications are reached by their plain names. Development: the one shared
// environment, whose internal applications carry the `internal` label (07 section 7, "One
// environment calling another").
var internalHostSuffix = separateBrokerEnvironment ? brokerEnvironment!.properties.defaultDomain : 'internal.${studioDomain}'
var brokerHost = '${names.apps.broker}.${internalHostSuffix}'
var brokerEnvironmentId = separateBrokerEnvironment ? brokerEnvironment.id : studioEnvironment.id
var mockSourceUrl = 'https://${names.apps.mockSource}.${internalHostSuffix}'

// ---- Settings, each named once, in setting-names.json ---------------------------------------------
var studioSettings = [
  { name: settingNames.profile, value: profile }
  // Today's build reads 'entra'; lane 7C adds 'entra-token' (setting-names.json, valueNotes).
  { name: settingNames.signInMode, value: 'entra-token' }
  { name: settingNames.allowedHosts, value: studioHost }
  { name: settingNames.publicBaseUrl, value: 'https://${studioHost}' }
  { name: settingNames.databaseUrl, value: 'postgresql://${databaseRoleNames.studio}@${databaseHost}/${databaseName}' }
  { name: settingNames.databaseAuth, value: 'entra' }
  { name: settingNames.storeMacKeyFile, value: keyRingFile }
  { name: settingNames.broker, value: 'https://${brokerHost}' }
  { name: settingNames.brokerAudience, value: entraBrokerAudience }
  { name: settingNames.entraTenantId, value: tenant().tenantId }
  { name: settingNames.entraApiAudience, value: entraApiAudience }
  { name: settingNames.entraApiScope, value: entraApiScope }
  { name: settingNames.entraSpaClientId, value: entraSpaClientId }
  { name: settingNames.allowRoleApplications, value: 'false' }
  { name: settingNames.allowUncertified, value: allowUncertified ? 'true' : 'false' }
  { name: settingNames.certification, value: certification }
  { name: settingNames.telemetry, value: telemetry }
  { name: settingNames.auditWorkspaceId, value: auditWorkspaceId }
  { name: settingNames.auditIngestionEndpoint, value: auditIngestionEndpoint }
  { name: settingNames.auditDcrId, value: auditDcrId }
  { name: settingNames.azureClientId, value: identities.studio.clientId }
  { name: settingNames.appInsightsConnectionString, value: appInsightsConnectionString }
]

var modelGatewaySettings = modelAdapter == 'gateway' ? [
  { name: settingNames.modelEndpoint, value: modelGateway.endpoint }
  { name: settingNames.modelDeployment, value: modelGateway.deployment }
  { name: settingNames.modelAudience, value: modelGateway.audience }
] : []

// One adapter, one data mark and, where it reads over a contract, one address, for each source.
var sourceSettings = flatten(map(sources, source => concat([
  { name: '${settingNames.sourcePrefix}${toUpper(source.name)}_ADAPTER', value: source.adapter }
  { name: '${settingNames.sourcePrefix}${toUpper(source.name)}_DATA', value: source.data }
], source.adapter == 'http-contract' ? [
  {
    name: '${settingNames.sourcePrefix}${toUpper(source.name)}_URL'
    value: sourceUrls[?source.name] ?? mockSourceUrl
  }
] : [])))

var brokerSettings = concat([
  { name: settingNames.brokerProfile, value: profile }
  { name: settingNames.brokerEntraTenantId, value: tenant().tenantId }
  { name: settingNames.brokerServiceAudience, value: entraBrokerAudience }
  { name: settingNames.brokerAllowedCaller, value: studioPrincipalId }
  { name: settingNames.modelAdapter, value: modelAdapter }
  { name: settingNames.azureClientId, value: identities.broker.clientId }
  { name: settingNames.appInsightsConnectionString, value: appInsightsConnectionString }
], modelGatewaySettings, sourceSettings)

// One job image, separate identity and action. Bootstrap retries preserve the existing ring.
var jobCommands = {
  migrate: [
    'python'
    '-m'
    'workflow_studio_server.platform_jobs'
    'migrate'
  ]
  rotateKey: [
    'python'
    '-m'
    'workflow_studio_server.platform_jobs'
    'initialize'
  ]
}

var migrateSettings = [
  { name: settingNames.profile, value: profile }
  { name: settingNames.databaseUrl, value: 'postgresql://${databaseRoleNames.migrate}@${databaseHost}/${databaseName}' }
  { name: settingNames.databaseAuth, value: 'entra' }
  { name: settingNames.azureClientId, value: identities.migrate.clientId }
]

// No database setting and no secret: it reads the key ring through its own identity and writes
// a new version, and prints nothing.
var rotateKeySettings = [
  { name: settingNames.profile, value: profile }
  { name: settingNames.keyRingVaultUri, value: keyVaultUri }
  { name: settingNames.keyRingSecretName, value: keyRingSecretName }
  { name: settingNames.azureClientId, value: identities.rotateKey.clientId }
]

module migrateJob 'modules/job.bicep' = if (phase != 'services') {
  name: 'migrate-job'
  params: {
    name: names.jobs.migrate
    location: location
    tags: tags
    environmentId: studioEnvironment.id
    identityId: identities.migrate.id
    registryLoginServer: registryLoginServer
    image: images.?migrate ?? images.studio
    command: jobCommands.migrate
    settings: migrateSettings
  }
}

module rotateKeyJob 'modules/job.bicep' = if (phase != 'services') {
  name: 'rotate-key-job'
  params: {
    name: names.jobs.rotateKey
    location: location
    tags: tags
    environmentId: studioEnvironment.id
    identityId: identities.rotateKey.id
    registryLoginServer: registryLoginServer
    image: images.?rotateKey ?? images.studio
    command: jobCommands.rotateKey
    settings: rotateKeySettings
  }
}

module mockSourceApp 'modules/mock-source.bicep' = if (phase != 'jobs' && deployMockSource && environment != 'production') {
  name: 'mock-source-app'
  params: {
    name: names.apps.mockSource
    location: location
    tags: tags
    environmentId: brokerEnvironmentId
    identityId: identities.mockSource.id
    registryLoginServer: registryLoginServer
    image: images.mockSource
  }
}

module brokerApp 'modules/broker-app.bicep' = if (phase != 'jobs') {
  name: 'broker-app'
  dependsOn: [
    mockSourceApp
  ]
  params: {
    name: names.apps.broker
    location: location
    tags: tags
    environmentId: brokerEnvironmentId
    identityId: identities.broker.id
    registryLoginServer: registryLoginServer
    image: images.broker
    cpu: brokerCpu
    memory: brokerMemory
    minReplicas: brokerMinReplicas
    maxReplicas: brokerMaxReplicas
    settings: brokerSettings
  }
}

module studioApp 'modules/studio-app.bicep' = if (phase != 'jobs') {
  name: 'studio-app'
  // `broker` starts before `studio` (07 section 6).
  dependsOn: [
    brokerApp
  ]
  params: {
    name: names.apps.studio
    location: location
    tags: tags
    environmentId: studioEnvironment.id
    identityId: identities.studio.id
    registryLoginServer: registryLoginServer
    image: images.studio
    cpu: studioCpu
    memory: studioMemory
    allowedIpRanges: allowedIpRanges
    ingressExternal: environment != 'production'
    publicHost: studioHost
    keyRingSecretUri: keyRingSecretUri
    keyRingMountPath: keyRingDirectory
    settings: studioSettings
  }
}

module alerts 'modules/alerts.bicep' = if (phase != 'jobs') {
  name: 'alerts'
  params: {
    location: location
    tags: tags
    workspaceId: workspaceId
    actionGroupName: names.actionGroup
    emailAddresses: alertEmailAddresses
    pipelinePrincipalId: pipelinePrincipalId
    studioAppName: names.apps.studio
    telemetryNames: telemetryNames
  }
}

output studioHost string = studioHost
output redirectUri string = 'https://${studioHost}/'
