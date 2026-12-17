// One Container App: UAMI for ACR pull + Key Vault secret references, probes, HTTP scale rule.
param name string
param location string
param tags object
param environmentId string
param identityId string
param acrLoginServer string
param image string
param targetPort int = 8000
@description('true = external ingress (web, or APIM backends under option B); false = internal only.')
param external bool = false
@description('Allow-list CIDRs applied to ingress. Empty = no restriction.')
param allowedCidrs array = []
param minReplicas int = 0
param maxReplicas int = 3
param cpu string = '0.25'
param memory string = '0.5Gi'
param env array = []
@description('Log Analytics workspace id for platform metrics (AllMetrics -> AzureMetrics). Empty = none.')
param logAnalyticsId string = ''
@description('[{ secretName (Key Vault secret name), envName }]')
param kvSecrets array = []
param keyVaultUri string
param livenessPath string = '/health'
param readinessPath string = '/ready'
param concurrentRequests int = 50
@description('Allow plain HTTP inside the environment (service-to-service calls use http://<app-name>).')
param allowInsecure bool = true

var ipRules = [for (c, i) in allowedCidrs: {
  name: 'allow-${i}'
  description: 'Allowed source (APIM outbound / environment internal)'
  ipAddressRange: c
  action: 'Allow'
}]

resource app 'Microsoft.App/containerApps@2024-03-01' = {
  name: name
  location: location
  tags: union(tags, { app: name })
  identity: {
    type: 'UserAssigned'
    userAssignedIdentities: { '${identityId}': {} }
  }
  properties: {
    environmentId: environmentId
    workloadProfileName: 'Consumption'
    configuration: {
      activeRevisionsMode: 'Single'
      ingress: {
        external: external
        targetPort: targetPort
        transport: 'auto'
        allowInsecure: allowInsecure
        ipSecurityRestrictions: empty(allowedCidrs) ? null : ipRules
      }
      registries: [
        { server: acrLoginServer, identity: identityId }
      ]
      secrets: [for s in kvSecrets: {
        name: s.secretName
        keyVaultUrl: '${keyVaultUri}secrets/${s.secretName}'
        identity: identityId
      }]
    }
    template: {
      containers: [
        {
          name: name
          image: image
          resources: { cpu: json(cpu), memory: memory }
          env: concat(env, map(kvSecrets, s => { name: s.envName, secretRef: s.secretName }))
          probes: [
            {
              type: 'Liveness'
              httpGet: { path: livenessPath, port: targetPort }
              initialDelaySeconds: 10
              periodSeconds: 30
              failureThreshold: 3
            }
            {
              type: 'Readiness'
              httpGet: { path: readinessPath, port: targetPort }
              initialDelaySeconds: 5
              periodSeconds: 15
              failureThreshold: 3
            }
          ]
        }
      ]
      scale: {
        minReplicas: minReplicas
        maxReplicas: maxReplicas
        rules: [
          {
            name: 'http-scale'
            http: { metadata: { concurrentRequests: string(concurrentRequests) } }
          }
        ]
      }
    }
  }
}

resource appDiag 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = if (!empty(logAnalyticsId)) {
  name: 'to-law-smarthospital'
  scope: app
  properties: {
    workspaceId: logAnalyticsId
    metrics: [ { category: 'AllMetrics', enabled: true } ]
  }
}

output name string = app.name
output fqdn string = app.properties.configuration.ingress.fqdn
