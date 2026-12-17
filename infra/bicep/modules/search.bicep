// Azure AI Search. 'free' by default (one free service per subscription); 'basic' if semantic/vector scale is needed.
param location string
param tags object
param name string
@allowed([ 'free', 'basic' ])
param sku string = 'free'

resource srch 'Microsoft.Search/searchServices@2023-11-01' = {
  name: name
  location: location
  tags: tags
  sku: { name: sku }
  properties: {
    replicaCount: 1
    partitionCount: 1
    hostingMode: 'default'
    publicNetworkAccess: 'enabled'
    authOptions: { aadOrApiKey: { aadAuthFailureMode: 'http401WithBearerChallenge' } }
  }
}

output id string = srch.id
output name string = srch.name
output endpoint string = 'https://${srch.name}.search.windows.net'
