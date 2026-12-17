// One APIM API with wildcard operations per HTTP method (path is passed through to the backend).
param apimName string
param apiName string
param displayName string
param path string
param serviceUrl string

resource apim 'Microsoft.ApiManagement/service@2023-05-01-preview' existing = {
  name: apimName
}

resource api 'Microsoft.ApiManagement/service/apis@2023-05-01-preview' = {
  parent: apim
  name: apiName
  properties: {
    displayName: displayName
    path: path
    serviceUrl: serviceUrl
    protocols: [ 'https' ]
    subscriptionRequired: false // auth is JWT (global validate-jwt policy), not subscription keys
    apiType: 'http'
  }
}

resource ops 'Microsoft.ApiManagement/service/apis/operations@2023-05-01-preview' = [for m in [ 'GET', 'POST', 'PUT', 'PATCH', 'DELETE' ]: {
  parent: api
  name: toLower('${m}-all')
  properties: {
    displayName: '${m} /*'
    method: m
    urlTemplate: '/*'
  }
}]
