// Azure OpenAI (S0) with one chat and one embedding deployment (ADR-021). Small capacity to cap cost.
param location string
param tags object
param name string
param chatDeploymentName string = 'chat'
param chatModelName string
param chatModelVersion string
param chatCapacity int
param embedDeploymentName string = 'embed'
param embedModelName string
param embedModelVersion string
param embedCapacity int
@description('Deployment SKU: GlobalStandard (pay per token, widest regional availability) or Standard.')
param deploymentSkuName string = 'GlobalStandard'

resource aoai 'Microsoft.CognitiveServices/accounts@2024-10-01' = {
  name: name
  location: location
  tags: tags
  kind: 'OpenAI'
  sku: { name: 'S0' }
  properties: {
    customSubDomainName: name
    disableLocalAuth: true // managed identity only; no API keys (docs/06 §3)
    publicNetworkAccess: 'Enabled'
  }
}

resource chat 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: aoai
  name: chatDeploymentName
  sku: { name: deploymentSkuName, capacity: chatCapacity }
  properties: {
    model: { format: 'OpenAI', name: chatModelName, version: chatModelVersion }
    versionUpgradeOption: 'OnceNewDefaultVersionAvailable'
  }
}

resource embed 'Microsoft.CognitiveServices/accounts/deployments@2024-10-01' = {
  parent: aoai
  name: embedDeploymentName
  sku: { name: deploymentSkuName, capacity: embedCapacity }
  properties: {
    model: { format: 'OpenAI', name: embedModelName, version: embedModelVersion }
  }
  dependsOn: [ chat ] // deployments on one account must be created sequentially
}

output id string = aoai.id
output name string = aoai.name
output endpoint string = aoai.properties.endpoint
output chatDeployment string = chat.name
output embedDeployment string = embed.name
