// Platform metrics -> law-smarthospital (AzureMetrics table) for the workbooks and alerts in infra/monitoring.
// Metrics only (no resource logs) to keep ingestion cost low.
param logAnalyticsId string
param serviceBusName string
param postgresName string

resource sb 'Microsoft.ServiceBus/namespaces@2022-10-01-preview' existing = { name: serviceBusName }
resource pg 'Microsoft.DBforPostgreSQL/flexibleServers@2022-12-01' existing = { name: postgresName }

resource sbDiag 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-law-smarthospital'
  scope: sb
  properties: {
    workspaceId: logAnalyticsId
    metrics: [ { category: 'AllMetrics', enabled: true } ]
  }
}

resource pgDiag 'Microsoft.Insights/diagnosticSettings@2021-05-01-preview' = {
  name: 'to-law-smarthospital'
  scope: pg
  properties: {
    workspaceId: logAnalyticsId
    metrics: [ { category: 'AllMetrics', enabled: true } ]
  }
}
