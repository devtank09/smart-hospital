// One user-assigned managed identity per app (id-<app>) and least-privilege role assignments (docs/06 §3).
param location string
param tags object
param apps array
param acrName string
param keyVaultName string
param serviceBusName string
param storageName string
param aoaiName string
param searchName string
@description('Optional object id of the deploying user/SP: gets data-plane roles to seed the KB index and blobs.')
param deployerPrincipalId string = ''
param deployerPrincipalType string = 'User'

var roles = {
  acrPull: '7f951dda-4ed3-4680-a7ca-43fe172d538d'
  kvSecretsUser: '4633458b-17de-408a-b874-0445c86b69e6'
  sbSender: '69a216fc-b8fb-44d8-bc22-1f3c2cd27a39'
  sbReceiver: '4f6d3b9b-027b-4f4c-9142-0e5a2a2247e0'
  blobContributor: 'ba92f5b4-2d11-453d-a403-e96b0029c9fe'
  openAiUser: '5e0bd9bd-7b93-4f28-af87-19fc36ad61bd'
  searchReader: '1407120a-92aa-4202-b7e9-c0e197c71c8f'
  searchContributor: '8ebe5a00-799e-43f5-93ac-243d3dce84a7'
  kvSecretsOfficer: 'b86a8fe4-44ce-4948-aee5-eccb2c155cd7'
}

// Producers (outbox relay) and consumers (subscriptions) per docs/04 §4. Orchestrator = 'agent-layer'.
var sbSenders = [ 'patient-service', 'appointment-service', 'emr-service', 'lab-service', 'pharmacy-service', 'bed-ward-service', 'billing-service' ]
var sbReceivers = [ 'billing-service', 'emr-service', 'notification-service', 'doctor-staff-service', 'lab-service', 'pharmacy-service', 'orchestrator' ]
var blobWriters = [ 'billing-service', 'orchestrator' ]
var aiUsers = filter(apps, a => a == 'orchestrator' || startsWith(a, 'agent-'))

resource ids 'Microsoft.ManagedIdentity/userAssignedIdentities@2023-01-31' = [for a in apps: {
  name: 'id-${a}'
  location: location
  tags: tags
}]

resource acr 'Microsoft.ContainerRegistry/registries@2023-07-01' existing = { name: acrName }
resource kv 'Microsoft.KeyVault/vaults@2023-07-01' existing = { name: keyVaultName }
resource sb 'Microsoft.ServiceBus/namespaces@2022-10-01-preview' existing = { name: serviceBusName }
resource st 'Microsoft.Storage/storageAccounts@2023-01-01' existing = { name: storageName }
resource aoai 'Microsoft.CognitiveServices/accounts@2024-10-01' existing = { name: aoaiName }
resource srch 'Microsoft.Search/searchServices@2023-11-01' existing = { name: searchName }

resource raAcr 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (a, i) in apps: {
  name: guid(acr.id, a, roles.acrPull)
  scope: acr
  properties: {
    principalId: ids[i].properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.acrPull)
  }
}]

resource raKv 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (a, i) in apps: if (a != 'web') {
  name: guid(kv.id, a, roles.kvSecretsUser)
  scope: kv
  properties: {
    principalId: ids[i].properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.kvSecretsUser)
  }
}]

resource raSbSend 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (a, i) in apps: if (contains(sbSenders, a)) {
  name: guid(sb.id, a, roles.sbSender)
  scope: sb
  properties: {
    principalId: ids[i].properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.sbSender)
  }
}]

resource raSbRecv 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (a, i) in apps: if (contains(sbReceivers, a)) {
  name: guid(sb.id, a, roles.sbReceiver)
  scope: sb
  properties: {
    principalId: ids[i].properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.sbReceiver)
  }
}]

resource raBlob 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (a, i) in apps: if (contains(blobWriters, a)) {
  name: guid(st.id, a, roles.blobContributor)
  scope: st
  properties: {
    principalId: ids[i].properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobContributor)
  }
}]

resource raAoai 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (a, i) in apps: if (contains(aiUsers, a)) {
  name: guid(aoai.id, a, roles.openAiUser)
  scope: aoai
  properties: {
    principalId: ids[i].properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.openAiUser)
  }
}]

resource raSearch 'Microsoft.Authorization/roleAssignments@2022-04-01' = [for (a, i) in apps: if (contains(aiUsers, a)) {
  name: guid(srch.id, a, roles.searchReader)
  scope: srch
  properties: {
    principalId: ids[i].properties.principalId
    principalType: 'ServicePrincipal'
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.searchReader)
  }
}]

// Deployer data-plane access for `python -m agents.rag.ingest` (seed kb-hospital) — optional.
resource raDeployerSearch 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(deployerPrincipalId)) {
  name: guid(srch.id, deployerPrincipalId, roles.searchContributor)
  scope: srch
  properties: {
    principalId: deployerPrincipalId
    principalType: deployerPrincipalType
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.searchContributor)
  }
}

resource raDeployerAoai 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(deployerPrincipalId)) {
  name: guid(aoai.id, deployerPrincipalId, roles.openAiUser)
  scope: aoai
  properties: {
    principalId: deployerPrincipalId
    principalType: deployerPrincipalType
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.openAiUser)
  }
}

// Deployer writes app secrets (jwt-signing-key, system-client-secret, patient-ref-hmac-key) in deploy.sh.
resource raDeployerKv 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(deployerPrincipalId)) {
  name: guid(kv.id, deployerPrincipalId, roles.kvSecretsOfficer)
  scope: kv
  properties: {
    principalId: deployerPrincipalId
    principalType: deployerPrincipalType
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.kvSecretsOfficer)
  }
}

resource raDeployerBlob 'Microsoft.Authorization/roleAssignments@2022-04-01' = if (!empty(deployerPrincipalId)) {
  name: guid(st.id, deployerPrincipalId, roles.blobContributor)
  scope: st
  properties: {
    principalId: deployerPrincipalId
    principalType: deployerPrincipalType
    roleDefinitionId: subscriptionResourceId('Microsoft.Authorization/roleDefinitions', roles.blobContributor)
  }
}

output identities array = [for (a, i) in apps: {
  app: a
  id: ids[i].id
  clientId: ids[i].properties.clientId
  principalId: ids[i].properties.principalId
}]
