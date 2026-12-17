// API Management (Consumption). One API per service + 'agents' API (docs/02 §6, ADR-008).
// Route: /api/<prefix>/v1/... -> https://<app>.<caeDefaultDomain>/v1/...  (option B: external ingress
// restricted to APIM outbound IPs; see infra/apim/README.md).
param location string
param tags object
param name string
param publisherEmail string
param publisherName string = 'Smart Hospital'
param containerAppsDefaultDomain string
param appInsightsName string
@description('OpenID configuration URL used by validate-jwt. Empty = identity-service discovery document.')
param jwtOpenIdConfigUrl string = ''
param jwtIssuer string
param jwtAudience string

// prefix (gateway path segment, matches web/src/api/routes.ts) -> container app name
var apis = [
  { prefix: 'identity', app: 'identity-service' }
  { prefix: 'patients', app: 'patient-service' }
  { prefix: 'doctors', app: 'doctor-staff-service' }
  { prefix: 'appointments', app: 'appointment-service' }
  { prefix: 'emr', app: 'emr-service' }
  { prefix: 'lab', app: 'lab-service' }
  { prefix: 'pharmacy', app: 'pharmacy-service' }
  { prefix: 'billing', app: 'billing-service' }
  { prefix: 'beds', app: 'bed-ward-service' }
  { prefix: 'notifications', app: 'notification-service' }
  { prefix: 'agents', app: 'orchestrator' }
]

var openIdUrl = empty(jwtOpenIdConfigUrl) ? 'https://identity-service.${containerAppsDefaultDomain}/.well-known/openid-configuration' : jwtOpenIdConfigUrl

resource apim 'Microsoft.ApiManagement/service@2023-05-01-preview' = {
  name: name
  location: location
  tags: tags
  sku: { name: 'Consumption', capacity: 0 }
  properties: {
    publisherEmail: publisherEmail
    publisherName: publisherName
  }
}

resource nvOpenId 'Microsoft.ApiManagement/service/namedValues@2023-05-01-preview' = {
  parent: apim
  name: 'jwt-openid-config-url'
  properties: { displayName: 'jwt-openid-config-url', value: openIdUrl }
}

resource nvIssuer 'Microsoft.ApiManagement/service/namedValues@2023-05-01-preview' = {
  parent: apim
  name: 'jwt-issuer'
  properties: { displayName: 'jwt-issuer', value: jwtIssuer }
}

resource nvAudience 'Microsoft.ApiManagement/service/namedValues@2023-05-01-preview' = {
  parent: apim
  name: 'jwt-audience'
  properties: { displayName: 'jwt-audience', value: jwtAudience }
}

resource globalPolicy 'Microsoft.ApiManagement/service/policies@2023-05-01-preview' = {
  parent: apim
  name: 'policy'
  properties: {
    format: 'rawxml'
    value: loadTextContent('../../apim/global-policy.xml')
  }
  dependsOn: [ nvOpenId, nvIssuer, nvAudience ]
}

resource appi 'Microsoft.Insights/components@2020-02-02' existing = {
  name: appInsightsName
}

// gateway.request spans/requests -> App Insights (docs/07 §6)
resource logger 'Microsoft.ApiManagement/service/loggers@2023-05-01-preview' = {
  parent: apim
  name: 'appi-logger'
  properties: {
    loggerType: 'applicationInsights'
    resourceId: appi.id
    credentials: { instrumentationKey: appi.properties.InstrumentationKey }
  }
}

resource diag 'Microsoft.ApiManagement/service/diagnostics@2023-05-01-preview' = {
  parent: apim
  name: 'applicationinsights'
  properties: {
    loggerId: logger.id
    alwaysLog: 'allErrors'
    httpCorrelationProtocol: 'W3C'
    sampling: { samplingType: 'fixed', percentage: 100 }
    // Never log bodies (docs/07 §5: log identifiers, never payloads)
    frontend: { request: { body: { bytes: 0 } }, response: { body: { bytes: 0 } } }
    backend: { request: { body: { bytes: 0 } }, response: { body: { bytes: 0 } } }
  }
}

module apiMods 'apim-api.bicep' = [for a in apis: {
  name: 'apim-api-${a.prefix}'
  params: {
    apimName: apim.name
    apiName: a.prefix
    displayName: '${a.app} (${a.prefix})'
    path: 'api/${a.prefix}'
    serviceUrl: 'https://${a.app}.${containerAppsDefaultDomain}'
  }
}]

output id string = apim.id
output name string = apim.name
output gatewayUrl string = apim.properties.gatewayUrl
output publicIps array = apim.properties.?publicIPAddresses ?? []
