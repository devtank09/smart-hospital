// Smart Hospital Platform alert rules: the 12 alerts of docs/07-observability-spec.md §8.
// Every alert is wired to the action group ag-smarthospital and carries its runbook anchor
// (monitoring/runbook.md#<anchor>) in the description.
//
// COST NOTES (deliberately cautious):
//   * The standard availability test runs from exactly 2 locations, every 15 min by default
//     (availabilityTestFrequencySec = 900), roughly 5.8k executions/month.
//   * Log (scheduled query) alerts evaluate every 15 min (PT15M) by default. Only the Sev 1 alerts
//     (service down / no healthy replica, critical lab alert late) evaluate every 5 min. The daily
//     alerts (guardrail spike, token budget) evaluate hourly.
//   * Log queries are written to return rows ONLY when the condition is breached; the rule fires on Count > 0.
//   * The monthly Azure consumption budget (80% / 100% notifications) is NOT here: it lives in
//     infra/bicep/main.bicep (budget resource). The token-budget log alert below covers DAILY_TOKEN_BUDGET.
//   * skipQueryValidation is set because custom tables (ContainerAppSystemLogs_CL) and custom metrics
//     only appear after the first telemetry arrives; rules are still created on a brand-new environment.

@description('Azure region of the Log Analytics workspaces (scheduled query rules and the web test live here).')
param location string = resourceGroup().location

@description('Resource id of the workspace-based Application Insights component.')
param appInsightsId string

@description('Resource id of the operational Log Analytics workspace (law-smarthospital).')
param logAnalyticsId string

@description('Resource id of the audit Log Analytics workspace (law-smarthospital-audit).')
param auditLogAnalyticsId string

@description('Resource id of the action group (ag-smarthospital).')
param actionGroupId string

@description('Resource id of the PostgreSQL flexible server.')
param postgresServerId string

@description('Resource id of the Service Bus namespace.')
param serviceBusNamespaceId string

@description('Public health URL probed by the availability test (APIM gateway or web app), e.g. https://apim-x.azure-api.net/api/identity/health.')
param gatewayHealthUrl string

@description('Daily token budget across all agents (DAILY_TOKEN_BUDGET).')
param dailyTokenBudget int = 200000

@description('Availability test frequency in seconds (300, 600 or 900). Default 900 to save cost.')
@allowed([
  300
  600
  900
])
param availabilityTestFrequencySec int = 900

@description('Deploy the availability (web) test. Disable to save cost in throwaway environments.')
param enableAvailabilityTest bool = true

@description('PostgreSQL active-connection threshold (about 80% of max_connections; B1ms allows ~50).')
param pgConnectionsThreshold int = 40

@description('Evaluation frequency for non-Sev1 log alerts.')
param defaultEvaluationFrequency string = 'PT15M'

@description('Tags applied to all alert resources.')
param tags object = {
  project: 'smart-hospital'
  component: 'monitoring'
}

var runbook = 'monitoring/runbook.md'
var appInsightsName = last(split(appInsightsId, '/'))
var webTestName = 'webtest-gateway-health'

// ---------------------------------------------------------------- 1. Service down (availability + log)
resource webTest 'Microsoft.Insights/webtests@2022-06-15' = if (enableAvailabilityTest) {
  name: webTestName
  location: location
  tags: union(tags, {
    'hidden-link:${appInsightsId}': 'Resource'
  })
  kind: 'standard'
  properties: {
    SyntheticMonitorId: webTestName
    Name: 'Gateway health (${appInsightsName})'
    Description: 'Probes the public gateway /health endpoint from 2 locations.'
    Enabled: true
    Frequency: availabilityTestFrequencySec
    Timeout: 30
    Kind: 'standard'
    RetryEnabled: true
    Locations: [
      { Id: 'apac-sg-sin-azr' }
      { Id: 'apac-hk-hkn-azr' }
    ]
    Request: {
      RequestUrl: gatewayHealthUrl
      HttpVerb: 'GET'
      ParseDependentRequests: false
    }
    ValidationRules: {
      ExpectedHttpStatusCode: 200
      SSLCheck: false
    }
  }
}

resource serviceDownAvailability 'Microsoft.Insights/metricAlerts@2018-03-01' = if (enableAvailabilityTest) {
  name: 'alert-service-down-availability'
  location: 'global'
  tags: tags
  properties: {
    description: 'Service down: availability test failed from 2 locations. Runbook: ${runbook}#service-down'
    severity: 1
    enabled: true
    scopes: [
      webTest.id
      appInsightsId
    ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.WebtestLocationAvailabilityCriteria'
      webTestId: webTest.id
      componentId: appInsightsId
      failedLocationCount: 2
    }
    autoMitigate: true
    actions: [
      { actionGroupId: actionGroupId }
    ]
  }
}

// ---------------------------------------------------------------- 4 + 8. Metric alerts
resource deadLetterAge 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: 'alert-dead-letter-age'
  location: 'global'
  tags: tags
  properties: {
    description: 'Dead-letter messages: a subscription DLQ has been non-empty for 15 min (message older than 15 min). Runbook: ${runbook}#dead-letter-messages'
    severity: 2
    enabled: true
    scopes: [
      serviceBusNamespaceId
    ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT15M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'DlqNonEmpty15m'
          metricNamespace: 'Microsoft.ServiceBus/namespaces'
          metricName: 'DeadletteredMessages'
          dimensions: [
            {
              name: 'EntityName'
              operator: 'Include'
              values: [
                '*'
              ]
            }
          ]
          operator: 'GreaterThan'
          threshold: 0
          timeAggregation: 'Minimum'
        }
      ]
    }
    autoMitigate: true
    actions: [
      { actionGroupId: actionGroupId }
    ]
  }
}

resource dbCpu 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: 'alert-database-pressure-cpu'
  location: 'global'
  tags: tags
  properties: {
    description: 'Database pressure: PostgreSQL CPU > 85% for 10 min. Runbook: ${runbook}#database-pressure'
    severity: 3
    enabled: true
    scopes: [
      postgresServerId
    ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT10M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'PgCpuHigh'
          metricNamespace: 'Microsoft.DBforPostgreSQL/flexibleServers'
          metricName: 'cpu_percent'
          operator: 'GreaterThan'
          threshold: 85
          timeAggregation: 'Average'
        }
      ]
    }
    autoMitigate: true
    actions: [
      { actionGroupId: actionGroupId }
    ]
  }
}

resource dbConnections 'Microsoft.Insights/metricAlerts@2018-03-01' = {
  name: 'alert-database-pressure-connections'
  location: 'global'
  tags: tags
  properties: {
    description: 'Database pressure: PostgreSQL active connections > ~80% of max for 10 min. Runbook: ${runbook}#database-pressure'
    severity: 3
    enabled: true
    scopes: [
      postgresServerId
    ]
    evaluationFrequency: 'PT5M'
    windowSize: 'PT10M'
    criteria: {
      'odata.type': 'Microsoft.Azure.Monitor.SingleResourceMultipleMetricCriteria'
      allOf: [
        {
          criterionType: 'StaticThresholdCriterion'
          name: 'PgConnectionsHigh'
          metricNamespace: 'Microsoft.DBforPostgreSQL/flexibleServers'
          metricName: 'active_connections'
          operator: 'GreaterThan'
          threshold: pgConnectionsThreshold
          timeAggregation: 'Average'
        }
      ]
    }
    autoMitigate: true
    actions: [
      { actionGroupId: actionGroupId }
    ]
  }
}

// ---------------------------------------------------------------- Log (KQL) alerts
var logAlerts = [
  {
    key: 'service-down-no-healthy-replica'
    title: 'Service down: no healthy replica'
    anchor: 'service-down'
    severity: 1
    scope: logAnalyticsId
    frequency: 'PT5M'
    window: 'PT5M'
    query: 'ContainerAppSystemLogs_CL\n| where Reason_s in~ (\'ProbeFailed\', \'ContainerCrashing\', \'BackOff\', \'ReplicaUnhealthy\') or Log_s has_any (\'readiness probe failed\', \'liveness probe failed\')\n| summarize Failures = count() by App = ContainerAppName_s\n| where Failures >= 3'
  }
  {
    key: 'high-failure-rate'
    title: 'High failure rate (> 5% for 5 min)'
    anchor: 'high-failure-rate'
    severity: 2
    scope: logAnalyticsId
    frequency: defaultEvaluationFrequency
    window: 'PT15M'
    query: 'AppRequests\n| summarize Total = count(), Failed = countif(Success == false) by AppRoleName, bin(TimeGenerated, 5m)\n| where Total >= 10 and 100.0 * Failed / Total > 5'
  }
  {
    key: 'booking-latency'
    title: 'Booking latency p95 > 800 ms for 10 min'
    anchor: 'booking-latency'
    severity: 3
    scope: logAnalyticsId
    frequency: defaultEvaluationFrequency
    window: 'PT15M'
    query: 'AppRequests\n| where AppRoleName == \'appointment-service\' and Name has \'POST\' and Name has \'/v1/appointments\'\n| summarize P95 = percentile(DurationMs, 95) by bin(TimeGenerated, 5m)\n| where P95 > 800\n| summarize BreachedBins = count()\n| where BreachedBins >= 2'
  }
  {
    key: 'dead-letter-burst'
    title: 'Dead-letter messages (> 5 in 10 min)'
    anchor: 'dead-letter-messages'
    severity: 2
    scope: logAnalyticsId
    frequency: defaultEvaluationFrequency
    window: 'PT15M'
    query: 'AppMetrics\n| where Name == \'sh.events.dead_lettered\'\n| summarize DeadLettered = sum(Sum) by bin(TimeGenerated, 10m)\n| where DeadLettered > 5'
  }
  {
    key: 'event-backlog'
    title: 'Event backlog: oldest message age > 2 min on lab-events / emr-events'
    anchor: 'event-backlog'
    severity: 2
    scope: logAnalyticsId
    frequency: defaultEvaluationFrequency
    window: 'PT15M'
    query: 'AppMetrics\n| where Name == \'sh.events.latency_ms\'\n| extend EventType = tostring(Properties[\'event_type\'])\n| where EventType in (\'LabResultReady\', \'CriticalLabValueDetected\', \'LabOrdered\', \'PrescriptionIssued\', \'EncounterClosed\')\n| summarize MaxAgeMs = max(Max) by EventType, AppRoleName\n| where MaxAgeMs > 120000'
  }
  {
    key: 'critical-lab-alert-late'
    title: 'Critical lab alert late'
    anchor: 'critical-lab-alert-late'
    severity: 1
    scope: logAnalyticsId
    frequency: 'PT5M'
    window: 'PT5M'
    query: 'AppMetrics\n| where Name == \'sh.lab.critical_alerts\' and tostring(Properties[\'status\']) == \'late\'\n| summarize Late = sum(Sum)\n| where Late > 0'
  }
  {
    key: 'container-instability'
    title: 'Container instability (> 3 restarts in 15 min)'
    anchor: 'container-instability'
    severity: 2
    scope: logAnalyticsId
    frequency: defaultEvaluationFrequency
    window: 'PT15M'
    query: 'let fromMetrics = AzureMetrics\n| where ResourceProvider == \'MICROSOFT.APP\' and MetricName == \'RestartCount\'\n| summarize Restarts = sum(Total) by App = tolower(Resource);\nlet fromLogs = ContainerAppSystemLogs_CL\n| where Reason_s in~ (\'ContainerTerminated\', \'ContainerCrashing\', \'BackOff\') or Log_s has \'restart\'\n| summarize Restarts = todouble(count()) by App = tostring(ContainerAppName_s);\nunion fromMetrics, fromLogs\n| summarize Restarts = max(Restarts) by App\n| where Restarts > 3'
  }
  {
    key: 'llm-throttling'
    title: 'LLM throttling (429 rate > 10% for 10 min)'
    anchor: 'llm-throttling'
    severity: 3
    scope: logAnalyticsId
    frequency: defaultEvaluationFrequency
    window: 'PT15M'
    query: 'let calls = toscalar(union AppRequests, AppDependencies | where Name == \'llm.call\' | count);\nAppMetrics\n| where Name == \'sh.llm.errors\' and tostring(Properties[\'code\']) == \'429\'\n| summarize Throttled = sum(Sum)\n| extend Calls = calls\n| where Calls >= 10 and 100.0 * Throttled / Calls > 10'
  }
  {
    key: 'guardrail-spike'
    title: 'Guardrail spike (last hour > 3x daily hourly baseline)'
    anchor: 'guardrail-spike'
    severity: 3
    scope: logAnalyticsId
    frequency: 'PT1H'
    window: 'P1D'
    query: 'let blocks = AppMetrics | where Name == \'sh.agent.guardrail_blocks\';\nlet baselinePerHour = toscalar(blocks | where TimeGenerated < ago(1h) | summarize sum(Sum)) / 23.0;\nblocks\n| where TimeGenerated >= ago(1h)\n| summarize LastHour = sum(Sum)\n| where LastHour >= 5 and LastHour > 3 * baselinePerHour'
  }
  {
    key: 'suspicious-access'
    title: 'Suspicious access (forbidden burst or after-hours restricted access)'
    anchor: 'suspicious-access'
    severity: 2
    scope: auditLogAnalyticsId
    frequency: defaultEvaluationFrequency
    window: 'PT15M'
    query: 'let audit = AppTraces\n| where tostring(Properties[\'audit\']) == \'true\'\n| extend Event = tostring(Properties[\'event\']), Role = tostring(Properties[\'user_role\']), Source = coalesce(tostring(Properties[\'client_ip\']), tostring(Properties[\'source\']), \'unknown\');\nlet forbiddenBurst = audit\n| where Event == \'access.denied\'\n| summarize Hits = count() by Key = strcat(\'role=\', Role, \' source=\', Source), bin(TimeGenerated, 5m)\n| where Hits > 10\n| project Reason = \'forbidden-burst\', Key, Hits;\nlet afterHours = audit\n| where Event != \'access.denied\'\n| extend LocalHour = hourofday(TimeGenerated + 5h + 30m)\n| where LocalHour < 8 or LocalHour >= 20\n| summarize Hits = count() by Key = strcat(\'role=\', Role)\n| project Reason = \'after-hours-restricted-access\', Key, Hits;\nunion forbiddenBurst, afterHours'
  }
  {
    key: 'token-budget'
    title: 'Daily token budget exceeded'
    anchor: 'token-or-cost-budget'
    severity: 3
    scope: logAnalyticsId
    frequency: 'PT1H'
    window: 'P1D'
    query: 'AppMetrics\n| where Name == \'sh.llm.tokens\'\n| summarize Tokens = sum(Sum)\n| where Tokens > ${dailyTokenBudget}'
  }
]

resource logAlertRules 'Microsoft.Insights/scheduledQueryRules@2023-12-01' = [
  for a in logAlerts: {
    name: 'alert-${a.key}'
    location: location
    tags: tags
    properties: {
      displayName: a.title
      description: '${a.title}. Runbook: ${runbook}#${a.anchor}'
      severity: a.severity
      enabled: true
      evaluationFrequency: a.frequency
      windowSize: a.window
      scopes: [
        a.scope
      ]
      criteria: {
        allOf: [
          {
            query: a.query
            timeAggregation: 'Count'
            operator: 'GreaterThan'
            threshold: 0
            failingPeriods: {
              numberOfEvaluationPeriods: 1
              minFailingPeriodsToAlert: 1
            }
          }
        ]
      }
      autoMitigate: true
      skipQueryValidation: true
      actions: {
        actionGroups: [
          actionGroupId
        ]
      }
    }
  }
]

output logAlertRuleIds array = [for (a, i) in logAlerts: logAlertRules[i].id]
output metricAlertIds array = [
  deadLetterAge.id
  dbCpu.id
  dbConnections.id
]
