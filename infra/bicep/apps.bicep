// Smart Hospital Platform - container apps (deploy AFTER main.bicep and after images are pushed to ACR).
// az deployment group create -g rg-smarthospital-dev -f infra/bicep/apps.bicep -p imageTag=<git-sha> apimOutboundIps='[...]'
// Networking = option B (docs/02 §6, ADR-024): APIM backends (10 services + orchestrator) get EXTERNAL ingress
// restricted by ipSecurityRestrictions to APIM outbound IPs; mcp-servers and agents are internal; web is public.
targetScope = 'resourceGroup'

param location string = resourceGroup().location
param environmentName string = 'dev'
@description('Image tag (git SHA) for every app.')
param imageTag string
@description('Option B: expose APIM backends via external ingress restricted to apimOutboundIps. false = all internal (option A / VNet).')
param exposeViaApimIpRestriction bool = true
@description('APIM outbound public IPs (CIDR or single IP). Consumption tier has no static IPs: use the regional AzureApiManagement service-tag ranges, or leave empty (no IP filter; in-service JWT validation still applies).')
param apimOutboundIps array = []
@description('Extra allowed CIDRs so that in-environment service-to-service calls are not blocked by the IP filter.')
param internalAllowCidrs array = [ '10.0.0.0/8', '172.16.0.0/12', '100.64.0.0/10' ]
param logLevel string = 'INFO'
param jwtIssuer string = 'https://identity.smarthospital.local'
param jwtAudience string = 'smart-hospital'
param chatDeployment string = 'chat'
param embedDeployment string = 'embed'
param searchIndex string = 'kb-hospital'
param maxTokensPerRequest int = 2000
param dailyTokenBudget int = 200000
param approvalTimeoutMin int = 60
param criticalAckTargetSec int = 300
param mockProviderFailureRate string = '0.05'
param foundryProjectEndpoint string = ''
param foundryAgentId string = ''
@description('Create tables on startup (dev demo). Set false once Alembic migration jobs run in CD.')
param dbAutoCreate bool = true
param maxReplicas int = 3

var suffix = take(uniqueString(resourceGroup().id), 6)
var tags = { project: 'smart-hospital', environment: environmentName, managedBy: 'bicep' }
var apps = loadJsonContent('apps.json')
var alwaysOn = [ 'identity-service', 'appointment-service', 'doctor-staff-service', 'orchestrator' ]
var apimBackends = [ 'identity-service', 'patient-service', 'doctor-staff-service', 'appointment-service', 'emr-service', 'lab-service', 'pharmacy-service', 'billing-service', 'bed-ward-service', 'notification-service', 'orchestrator' ]
var allowedCidrs = (exposeViaApimIpRestriction && !empty(apimOutboundIps)) ? concat(apimOutboundIps, internalAllowCidrs) : []

resource cae 'Microsoft.App/managedEnvironments@2024-03-01' existing = { name: 'cae-smarthospital' }
resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = { name: 'acrsmarthosp${suffix}' }
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' existing = { name: 'kv-smarthosp${suffix}' }
resource sb 'Microsoft.ServiceBus/namespaces@2022-10-01-preview' existing = { name: 'sb-smarthosp${suffix}' }
resource st 'Microsoft.Storage/storageAccounts@2023-01-01' existing = { name: 'stsmarthosp${suffix}' }
resource aoai 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = { name: 'aoai-smarthosp${suffix}' }
resource srch 'Microsoft.Search/searchServices@2023-11-01' existing = { name: 'srch-smarthosp${suffix}' }
resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' existing = { name: 'law-smarthospital' }
resource ids 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' existing = [for a in apps: { name: 'id-${a}' }]

// Per-app messaging + data config (docs/04 §4, docs/08 §5). produces = topic published; consumes = subscription topics.
var cfg = {
  'identity-service': { db: 'identity', produces: '', consumes: [], sub: '' }
  'patient-service': { db: 'patient', produces: 'patient-events', consumes: [], sub: '' }
  'doctor-staff-service': { db: 'doctor-staff', produces: '', consumes: [ 'appointment-events' ], sub: 'doctor-staff' }
  'appointment-service': { db: 'appointment', produces: 'appointment-events', consumes: [], sub: '' }
  'emr-service': { db: 'emr', produces: 'emr-events', consumes: [ 'patient-events', 'appointment-events', 'lab-events', 'pharmacy-events', 'bed-events' ], sub: 'emr' }
  'lab-service': { db: 'lab', produces: 'lab-events', consumes: [ 'emr-events' ], sub: 'lab' }
  'pharmacy-service': { db: 'pharmacy', produces: 'pharmacy-events', consumes: [ 'emr-events' ], sub: 'pharmacy' }
  'billing-service': { db: 'billing', produces: 'billing-events', consumes: [ 'patient-events', 'emr-events', 'lab-events', 'pharmacy-events', 'bed-events' ], sub: 'billing' }
  'bed-ward-service': { db: 'bed-ward', produces: 'bed-events', consumes: [], sub: '' }
  'notification-service': { db: 'notification', produces: '', consumes: [ 'patient-events', 'appointment-events', 'lab-events', 'pharmacy-events', 'bed-events', 'billing-events' ], sub: 'notification' }
  'mcp-servers': { db: '', produces: '', consumes: [], sub: '' }
  orchestrator: { db: 'orchestrator', produces: '', consumes: [ 'appointment-events', 'emr-events', 'lab-events', 'pharmacy-events', 'bed-events' ], sub: 'agent-layer' }
  'agent-concierge': { db: '', produces: '', consumes: [], sub: '' }
  'agent-triage': { db: '', produces: '', consumes: [], sub: '' }
  'agent-clinical-docs': { db: '', produces: '', consumes: [], sub: '' }
  'agent-lab-results': { db: '', produces: '', consumes: [], sub: '' }
  'agent-pharmacy-safety': { db: '', produces: '', consumes: [], sub: '' }
  'agent-billing-insurance': { db: '', produces: '', consumes: [], sub: '' }
  'agent-operations': { db: '', produces: '', consumes: [], sub: '' }
  web: { db: '', produces: '', consumes: [], sub: '' }
}

// Internal base URLs (http://<app-name>, docs/08 §5)
var urlEnv = [
  { name: 'IDENTITY_URL', value: 'http://identity-service' }
  { name: 'PATIENT_URL', value: 'http://patient-service' }
  { name: 'DOCTOR_STAFF_URL', value: 'http://doctor-staff-service' }
  { name: 'APPOINTMENT_URL', value: 'http://appointment-service' }
  { name: 'EMR_URL', value: 'http://emr-service' }
  { name: 'LAB_URL', value: 'http://lab-service' }
  { name: 'PHARMACY_URL', value: 'http://pharmacy-service' }
  { name: 'BILLING_URL', value: 'http://billing-service' }
  { name: 'BED_WARD_URL', value: 'http://bed-ward-service' }
  { name: 'NOTIFICATION_URL', value: 'http://notification-service' }
  { name: 'ORCHESTRATOR_URL', value: 'http://orchestrator' }
]

var commonEnv = [
  { name: 'LOG_LEVEL', value: logLevel }
  { name: 'ENVIRONMENT', value: environmentName }
  { name: 'JWT_ISSUER', value: jwtIssuer }
  { name: 'JWT_AUDIENCE', value: jwtAudience }
  { name: 'JWT_PUBLIC_KEY_URL', value: 'http://identity-service/.well-known/jwks.json' }
  { name: 'DB_AUTO_CREATE', value: string(dbAutoCreate) }
  { name: 'SERVICEBUS_NAMESPACE', value: '${sb.name}.servicebus.windows.net' }
  { name: 'BLOB_ACCOUNT_URL', value: st.properties.primaryEndpoints.blob }
  { name: 'CRITICAL_ACK_TARGET_SEC', value: string(criticalAckTargetSec) }
  { name: 'MOCK_PROVIDER_FAILURE_RATE', value: mockProviderFailureRate }
]

var mcpServers = [ 'appointment', 'patient', 'doctor', 'emr', 'lab', 'pharmacy', 'billing', 'operations' ]
var a2aAgents = [ 'concierge', 'triage', 'clinical-docs', 'lab-results', 'pharmacy-safety', 'billing-insurance', 'operations' ]

var aiEnv = concat([
  { name: 'AOAI_ENDPOINT', value: aoai.properties.endpoint }
  { name: 'CHAT_DEPLOYMENT', value: chatDeployment }
  { name: 'EMBED_DEPLOYMENT', value: embedDeployment }
  { name: 'SEARCH_ENDPOINT', value: 'https://${srch.name}.search.windows.net' }
  { name: 'SEARCH_INDEX', value: searchIndex }
  { name: 'MAX_TOKENS_PER_REQUEST', value: string(maxTokensPerRequest) }
  { name: 'DAILY_TOKEN_BUDGET', value: string(dailyTokenBudget) }
  { name: 'APPROVAL_TIMEOUT_MIN', value: string(approvalTimeoutMin) }
  { name: 'FOUNDRY_PROJECT_ENDPOINT', value: foundryProjectEndpoint }
  { name: 'FOUNDRY_AGENT_ID', value: foundryAgentId }
], map(mcpServers, s => { name: 'MCP_${toUpper(s)}_URL', value: 'http://mcp-servers/mcp/${s}' }),
   map(a2aAgents, g => { name: 'A2A_${toUpper(replace(g, '-', '_'))}_URL', value: 'http://agent-${g}' }))

module containerApps 'modules/containerapp.bicep' = [for (a, i) in apps: {
  name: 'app-${a}'
  params: {
    name: a
    location: location
    tags: tags
    environmentId: cae.id
    logAnalyticsId: law.id
    identityId: ids[i].id
    acrLoginServer: acr.properties.loginServer
    image: '${acr.properties.loginServer}/${a}:${imageTag}'
    keyVaultUri: kv.properties.vaultUri
    targetPort: a == 'web' ? 80 : 8000
    external: a == 'web' || (exposeViaApimIpRestriction && contains(apimBackends, a))
    allowInsecure: a != 'web'
    allowedCidrs: (a != 'web' && contains(apimBackends, a)) ? allowedCidrs : []
    livenessPath: a == 'web' ? '/' : '/health'
    readinessPath: a == 'web' ? '/' : '/ready'
    minReplicas: contains(alwaysOn, a) ? 1 : 0
    maxReplicas: maxReplicas
    env: a == 'web' ? [] : concat(
      [
        { name: 'SERVICE_NAME', value: a }
        { name: 'OTEL_SERVICE_NAME', value: a }
        { name: 'AZURE_CLIENT_ID', value: ids[i].properties.clientId }
        { name: 'SYSTEM_CLIENT_ID', value: a }
        { name: 'SB_ENABLED', value: string(!empty(cfg[a].produces) || !empty(cfg[a].consumes)) }
        { name: 'TOPIC_NAME', value: cfg[a].produces }
        { name: 'TOPIC_NAMES', value: cfg[a].produces }
        { name: 'SUBSCRIPTION_NAME', value: cfg[a].sub }
        { name: 'CONSUME_TOPICS', value: join(cfg[a].consumes, ',') }
      ],
      commonEnv,
      urlEnv,
      (a == 'orchestrator' || startsWith(a, 'agent-') || a == 'mcp-servers') ? aiEnv : []
    )
    kvSecrets: a == 'web' ? [] : concat(
      [
        { secretName: 'appinsights-connection-string', envName: 'APPLICATIONINSIGHTS_CONNECTION_STRING' }
        { secretName: 'patient-ref-hmac-key', envName: 'PATIENT_REF_HMAC_KEY' }
        { secretName: 'system-client-secret', envName: 'SYSTEM_CLIENT_SECRET' }
      ],
      empty(cfg[a].db) ? [] : [ { secretName: 'database-url-${cfg[a].db}', envName: 'DATABASE_URL' } ],
      a == 'identity-service' ? [ { secretName: 'jwt-signing-key', envName: 'JWT_SIGNING_KEY' } ] : []
    )
  }
}]

output webUrl string = 'https://${containerApps[indexOf(apps, 'web')].outputs.fqdn}'
output appFqdns array = [for (a, i) in apps: {
  app: a
  fqdn: containerApps[i].outputs.fqdn
}]
