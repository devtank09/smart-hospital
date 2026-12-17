// Key Vault (RBAC mode) + platform-generated secrets. App secrets (jwt-signing-key, system-client-secret,
// patient-ref-hmac-key) are set by infra/scripts/deploy.sh before apps.bicep runs.
param location string
param tags object
param name string
param appInsightsName string
param postgresServerName string
param postgresAdminLogin string
@secure()
param postgresAdminPassword string
param databases array

resource kv 'Microsoft.KeyVault/vaults@2023-07-01' = {
  name: name
  location: location
  tags: tags
  properties: {
    tenantId: subscription().tenantId
    sku: { family: 'A', name: 'standard' }
    enableRbacAuthorization: true
    enableSoftDelete: true
    softDeleteRetentionInDays: 7
    publicNetworkAccess: 'Enabled'
  }
}

resource appi 'Microsoft.Insights/components@2020-02-02' existing = {
  name: appInsightsName
}

resource pg 'Microsoft.DBforPostgreSQL/flexibleServers@2022-12-01' existing = {
  name: postgresServerName
}

resource appiSecret 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = {
  parent: kv
  name: 'appinsights-connection-string'
  properties: { value: appi.properties.ConnectionString }
}

// NOTE: uses the admin login for every DB; per-service DB users (ADR-006) are a later hardening step.
resource dbSecrets 'Microsoft.KeyVault/vaults/secrets@2023-07-01' = [for db in databases: {
  parent: kv
  name: 'database-url-${replace(db, '_', '-')}'
  properties: {
    value: 'postgresql+asyncpg://${postgresAdminLogin}:${uriComponent(postgresAdminPassword)}@${pg.properties.fullyQualifiedDomainName}:5432/${db}?ssl=require'
  }
}]

output id string = kv.id
output name string = kv.name
output uri string = kv.properties.vaultUri
