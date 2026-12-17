// Log Analytics (operational + audit), workspace-based App Insights, action group.
param location string
param tags object
param retentionDays int = 30
param appInsightsDailyCapGb int = 1
param alertEmail string
param alertWebhookUrl string = ''

resource law 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'law-smarthospital'
  location: location
  tags: tags
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: retentionDays
    workspaceCapping: { dailyQuotaGb: appInsightsDailyCapGb }
  }
}

// Audit workspace (ADR-016): restricted RBAC, receives audit=true records via DCR.
resource auditLaw 'Microsoft.OperationalInsights/workspaces@2023-09-01' = {
  name: 'law-smarthospital-audit'
  location: location
  tags: union(tags, { purpose: 'audit' })
  properties: {
    sku: { name: 'PerGB2018' }
    retentionInDays: retentionDays
    features: { enableLogAccessUsingOnlyResourcePermissions: true }
  }
}

resource appi 'Microsoft.Insights/components@2020-02-02' = {
  name: 'appi-smarthospital'
  location: location
  tags: tags
  kind: 'web'
  properties: {
    Application_Type: 'web'
    WorkspaceResourceId: law.id
    IngestionMode: 'LogAnalytics'
    RetentionInDays: retentionDays
  }
}

resource appiCap 'Microsoft.Insights/components/pricingPlans@2017-10-01' = {
  parent: appi
  name: 'current'
  properties: {
    planType: 'Basic'
    cap: appInsightsDailyCapGb
    warningThreshold: 90
    stopSendNotificationWhenHitCap: false
  }
}

resource ag 'Microsoft.Insights/actionGroups@2023-01-01' = {
  name: 'ag-smarthospital'
  location: 'global'
  tags: tags
  properties: {
    groupShortName: 'smarthosp'
    enabled: true
    emailReceivers: [
      { name: 'oncall-email', emailAddress: alertEmail, useCommonAlertSchema: true }
    ]
    webhookReceivers: empty(alertWebhookUrl) ? [] : [
      { name: 'oncall-webhook', serviceUri: alertWebhookUrl, useCommonAlertSchema: true }
    ]
  }
}

output logAnalyticsId string = law.id
output logAnalyticsName string = law.name
output auditLogAnalyticsId string = auditLaw.id
output appInsightsId string = appi.id
output appInsightsName string = appi.name
output actionGroupId string = ag.id
