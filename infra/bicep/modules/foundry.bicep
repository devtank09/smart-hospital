// OPTIONAL (deployFoundry=false by default to save cost): Azure AI Foundry resource + project that hosts
// the Billing and Insurance agent (ADR-012). The agent itself is created by a script, not Bicep.
param location string
param tags object
param name string
param projectName string = 'fdy-smarthosp'

resource foundry 'Microsoft.CognitiveServices/accounts@2025-06-01' = {
  name: name
  location: location
  tags: tags
  kind: 'AIServices'
  sku: { name: 'S0' }
  identity: { type: 'SystemAssigned' }
  properties: {
    customSubDomainName: name
    allowProjectManagement: true
    disableLocalAuth: true
    publicNetworkAccess: 'Enabled'
  }
}

resource project 'Microsoft.CognitiveServices/accounts/projects@2025-06-01' = {
  parent: foundry
  name: projectName
  location: location
  identity: { type: 'SystemAssigned' }
  properties: {
    displayName: 'Smart Hospital agents'
    description: 'Hosts the Billing and Insurance agent'
  }
}

output id string = foundry.id
output projectEndpoint string = 'https://${foundry.name}.services.ai.azure.com/api/projects/${project.name}'
