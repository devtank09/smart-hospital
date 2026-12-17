// Six Azure Workbooks for the Smart Hospital Platform (docs/07-observability-spec.md §7).
// Templates live in ./workbooks/*.json; placeholders are substituted at deploy time:
//   __LAW_ID__        operational workspace (law-smarthospital; workspace-based App Insights tables live here)
//   __AUDIT_LAW_ID__  audit workspace (law-smarthospital-audit; restricted RBAC, ADR-016)
//   __APPI_ID__       Application Insights component (used for the Application Map link)
// Workbooks are free; only the underlying query/ingestion cost applies.

@description('Azure region for the workbook resources.')
param location string = resourceGroup().location

@description('Resource id of the workspace-based Application Insights component (appi-smarthospital).')
param appInsightsId string

@description('Resource id of the operational Log Analytics workspace (law-smarthospital).')
param logAnalyticsId string

@description('Resource id of the audit Log Analytics workspace (law-smarthospital-audit).')
param auditLogAnalyticsId string

var templates = [
  {
    key: 'platform-health'
    displayName: 'Smart Hospital - 1 Platform and Service Health'
    content: loadTextContent('workbooks/01-platform-health.json')
    sourceId: appInsightsId
  }
  {
    key: 'api-dependency-performance'
    displayName: 'Smart Hospital - 2 API and Dependency Performance'
    content: loadTextContent('workbooks/02-api-dependency-performance.json')
    sourceId: appInsightsId
  }
  {
    key: 'clinical-operations'
    displayName: 'Smart Hospital - 3 Clinical Operations'
    content: loadTextContent('workbooks/03-clinical-operations.json')
    sourceId: appInsightsId
  }
  {
    key: 'messaging-workflow'
    displayName: 'Smart Hospital - 4 Messaging and Workflow'
    content: loadTextContent('workbooks/04-messaging-workflow.json')
    sourceId: appInsightsId
  }
  {
    key: 'agents-llm'
    displayName: 'Smart Hospital - 5 Agents and LLM'
    content: loadTextContent('workbooks/05-agents-llm.json')
    sourceId: appInsightsId
  }
  {
    key: 'security-audit'
    displayName: 'Smart Hospital - 6 Security and Audit'
    content: loadTextContent('workbooks/06-security-audit.json')
    sourceId: auditLogAnalyticsId
  }
]

resource workbooks 'Microsoft.Insights/workbooks@2023-06-01' = [
  for t in templates: {
    name: guid(resourceGroup().id, 'smarthospital-workbook', t.key)
    location: location
    kind: 'shared'
    properties: {
      displayName: t.displayName
      category: 'workbook'
      sourceId: t.sourceId
      version: 'Notebook/1.0'
      serializedData: replace(
        replace(replace(t.content, '__AUDIT_LAW_ID__', auditLogAnalyticsId), '__LAW_ID__', logAnalyticsId),
        '__APPI_ID__',
        appInsightsId
      )
    }
  }
]

output workbookIds array = [for (t, i) in templates: workbooks[i].id]
