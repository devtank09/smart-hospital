// Smart Hospital Platform - shared platform resources (docs/02-architecture.md §6).
// Deploy: az deployment group create -g rg-smarthospital-dev -f infra/bicep/main.bicep -p infra/bicep/main.bicepparam
// Container apps are deployed afterwards by apps.bicep (images must exist in ACR first).
targetScope = 'resourceGroup'

@description('Azure region for all resources.')
param location string = 'centralindia'
param environmentName string = 'dev'
@description('Email for alerts and budget notifications.')
param alertEmail string
param alertWebhookUrl string = ''
@description('Monthly budget in the billing currency (USD).')
param budgetAmount int = 100
@description('Budget start date (first day of a month).')
param budgetStartDate string = '${utcNow('yyyy-MM')}-01'
param postgresAdminLogin string = 'shadmin'
@secure()
param postgresAdminPassword string
@allowed([ 'free', 'basic' ])
param searchSku string = 'free'
param aoaiLocation string = location
param chatModelName string = 'gpt-4o-mini'
param chatModelVersion string = '2024-07-18'
param embedModelName string = 'text-embedding-3-small'
param embedModelVersion string = '1'
@description('Chat deployment capacity in thousands of tokens per minute.')
param chatCapacity int = 10
@description('Embedding deployment capacity in thousands of tokens per minute.')
param embedCapacity int = 10
@allowed([ 'GlobalStandard', 'Standard' ])
param aoaiDeploymentSku string = 'GlobalStandard'
@description('Daily ingestion cap (GB) for App Insights / operational Log Analytics.')
param appInsightsDailyCapGb int = 1
param logRetentionDays int = 30
@description('Deploy the optional Azure AI Foundry project for the hosted Billing agent (ADR-012). Off to save cost.')
param deployFoundry bool = false
@description('OpenID configuration URL for APIM validate-jwt. Empty = https://identity-service.<cae domain>/.well-known/openid-configuration.')
param jwksUrl string = ''
param jwtIssuer string = 'https://identity.smarthospital.local'
param jwtAudience string = 'smart-hospital'
@description('Optional object id of the deployer (gets Search/OpenAI/Blob data roles to seed the KB).')
param deployerPrincipalId string = ''
@allowed([ 'User', 'ServicePrincipal' ])
param deployerPrincipalType string = 'User'

var suffix = take(uniqueString(resourceGroup().id), 6)
var tags = {
  project: 'smart-hospital'
  environment: environmentName
  managedBy: 'bicep'
}
var names = {
  acr: 'acrsmarthosp${suffix}'
  pg: 'pg-smarthosp${suffix}'
  sb: 'sb-smarthosp${suffix}'
  kv: 'kv-smarthosp${suffix}'
  st: 'stsmarthosp${suffix}'
  apim: 'apim-smarthosp${suffix}'
  aoai: 'aoai-smarthosp${suffix}'
  srch: 'srch-smarthosp${suffix}'
  foundry: 'aif-smarthosp${suffix}'
}
var apps = loadJsonContent('apps.json')
var databases = [ 'identity', 'patient', 'doctor_staff', 'appointment', 'emr', 'lab', 'pharmacy', 'billing', 'bed_ward', 'notification', 'orchestrator' ]

module mon 'modules/monitoring.bicep' = {
  name: 'monitoring'
  params: {
    location: location
    tags: tags
    retentionDays: logRetentionDays
    appInsightsDailyCapGb: appInsightsDailyCapGb
    alertEmail: alertEmail
    alertWebhookUrl: alertWebhookUrl
  }
}

module acr 'modules/acr.bicep' = {
  name: 'acr'
  params: { location: location, tags: tags, name: names.acr }
}

module cae 'modules/containerenv.bicep' = {
  name: 'containerenv'
  params: { location: location, tags: tags, logAnalyticsName: mon.outputs.logAnalyticsName }
}

module pg 'modules/postgres.bicep' = {
  name: 'postgres'
  params: {
    location: location
    tags: tags
    name: names.pg
    adminLogin: postgresAdminLogin
    adminPassword: postgresAdminPassword
    databases: databases
  }
}

module sb 'modules/servicebus.bicep' = {
  name: 'servicebus'
  params: { location: location, tags: tags, name: names.sb }
}

module diag 'modules/diagnostics.bicep' = {
  name: 'diagnostics'
  params: {
    logAnalyticsId: mon.outputs.logAnalyticsId
    serviceBusName: sb.outputs.name
    postgresName: pg.outputs.name
  }
}

module st 'modules/storage.bicep' = {
  name: 'storage'
  params: { location: location, tags: tags, name: names.st }
}

module kv 'modules/keyvault.bicep' = {
  name: 'keyvault'
  params: {
    location: location
    tags: tags
    name: names.kv
    appInsightsName: mon.outputs.appInsightsName
    postgresServerName: pg.outputs.name
    postgresAdminLogin: postgresAdminLogin
    postgresAdminPassword: postgresAdminPassword
    databases: databases
  }
}

module aoai 'modules/openai.bicep' = {
  name: 'openai'
  params: {
    location: aoaiLocation
    tags: tags
    name: names.aoai
    chatModelName: chatModelName
    chatModelVersion: chatModelVersion
    chatCapacity: chatCapacity
    embedModelName: embedModelName
    embedModelVersion: embedModelVersion
    embedCapacity: embedCapacity
    deploymentSkuName: aoaiDeploymentSku
  }
}

module srch 'modules/search.bicep' = {
  name: 'search'
  params: { location: location, tags: tags, name: names.srch, sku: searchSku }
}

module ids 'modules/identities.bicep' = {
  name: 'identities'
  params: {
    location: location
    tags: tags
    apps: apps
    acrName: acr.outputs.name
    keyVaultName: kv.outputs.name
    serviceBusName: sb.outputs.name
    storageName: st.outputs.name
    aoaiName: aoai.outputs.name
    searchName: srch.outputs.name
    deployerPrincipalId: deployerPrincipalId
    deployerPrincipalType: deployerPrincipalType
  }
}

module apim 'modules/apim.bicep' = {
  name: 'apim'
  params: {
    location: location
    tags: tags
    name: names.apim
    publisherEmail: alertEmail
    containerAppsDefaultDomain: cae.outputs.defaultDomain
    appInsightsName: mon.outputs.appInsightsName
    jwtOpenIdConfigUrl: jwksUrl
    jwtIssuer: jwtIssuer
    jwtAudience: jwtAudience
  }
}

module budget 'modules/budget.bicep' = {
  name: 'budget'
  params: {
    amount: budgetAmount
    startDate: budgetStartDate
    contactEmails: [ alertEmail ]
    actionGroupId: mon.outputs.actionGroupId
  }
}

module foundry 'modules/foundry.bicep' = if (deployFoundry) {
  name: 'foundry'
  params: { location: aoaiLocation, tags: tags, name: names.foundry }
}

output acrName string = acr.outputs.name
output acrLoginServer string = acr.outputs.loginServer
output containerAppsEnvName string = cae.outputs.name
output containerAppsDefaultDomain string = cae.outputs.defaultDomain
output keyVaultName string = kv.outputs.name
output appInsightsId string = mon.outputs.appInsightsId
output logAnalyticsId string = mon.outputs.logAnalyticsId
output auditLogAnalyticsId string = mon.outputs.auditLogAnalyticsId
output actionGroupId string = mon.outputs.actionGroupId
output postgresServerId string = pg.outputs.id
output serviceBusNamespaceId string = sb.outputs.id
output serviceBusNamespaceName string = sb.outputs.name
output storageAccountName string = st.outputs.name
output apimName string = apim.outputs.name
output apimGatewayUrl string = apim.outputs.gatewayUrl
output apimPublicIps array = apim.outputs.publicIps
output aoaiEndpoint string = aoai.outputs.endpoint
output searchEndpoint string = srch.outputs.endpoint
output searchName string = srch.outputs.name
output foundryProjectEndpoint string = deployFoundry ? foundry!.outputs.projectEndpoint : ''
output appNames array = apps
