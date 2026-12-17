// Dev parameter values for main.bicep. NO SECRETS here: the Postgres admin password is read from the
// environment variable PG_ADMIN_PASSWORD at deploy time (infra/scripts/deploy.sh generates/exports it).
using 'main.bicep'

param location = readEnvironmentVariable('LOCATION', 'centralindia')
param environmentName = 'dev'
param alertEmail = readEnvironmentVariable('ALERT_EMAIL', 'oncall@example.com')
param alertWebhookUrl = readEnvironmentVariable('ALERT_WEBHOOK_URL', '')
param budgetAmount = 100
param postgresAdminLogin = 'shadmin'
param postgresAdminPassword = readEnvironmentVariable('PG_ADMIN_PASSWORD', '')
param searchSku = 'free'
param chatModelName = 'gpt-4o-mini'
param chatModelVersion = '2024-07-18'
param embedModelName = 'text-embedding-3-small'
param embedModelVersion = '1'
param chatCapacity = 10
param embedCapacity = 10
param aoaiDeploymentSku = 'GlobalStandard'
param appInsightsDailyCapGb = 1
param logRetentionDays = 30
param deployFoundry = false
param deployerPrincipalId = readEnvironmentVariable('DEPLOYER_PRINCIPAL_ID', '')
param deployerPrincipalType = readEnvironmentVariable('DEPLOYER_PRINCIPAL_TYPE', 'User')
