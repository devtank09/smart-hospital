#!/usr/bin/env bash
# End-to-end, idempotent deployment of the Smart Hospital Platform to Azure.
#
#   ./infra/scripts/deploy.sh                 # uses defaults below
#   RG=rg-smarthospital-test LOCATION=centralindia ./infra/scripts/deploy.sh
#
# Steps: resource group -> main.bicep (shared infra) -> Key Vault app secrets (generated once)
#        -> az acr build (tag = git SHA) -> apps.bicep -> monitoring (workbooks + alerts) -> seed AI Search.
# Re-running is safe: Bicep deployments are declarative and secrets are only created when missing.
# COST: this creates billable resources. Use stop-apps.sh between sessions and teardown.sh after the demo.
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
# shellcheck source=images.sh
source "${SCRIPT_DIR}/images.sh"

RG="${RG:-rg-smarthospital-dev}"
LOCATION="${LOCATION:-centralindia}"
ALERT_EMAIL="${ALERT_EMAIL:?Set ALERT_EMAIL for the action group and budget notifications}"
PG_ADMIN_PASSWORD="${PG_ADMIN_PASSWORD:?Set PG_ADMIN_PASSWORD (never commit it)}"
IMAGE_TAG="${IMAGE_TAG:-$(git -C "${REPO_ROOT}" rev-parse --short HEAD 2>/dev/null || echo manual)}"
ONLY_IMAGES="${ONLY_IMAGES:-}"      # optional space-separated subset of app names to build
SKIP_BUILD="${SKIP_BUILD:-false}"
DEPLOYMENT_PREFIX="smarthospital"

log() { printf '\n==> %s\n' "$*"; }
require() { command -v "$1" >/dev/null 2>&1 || { echo "Missing dependency: $1" >&2; exit 1; }; }
require az; require openssl

log "Checking Azure login"
az account show --query "{subscription:name, id:id}" -o table

log "Resource group ${RG} (${LOCATION})"
az group create --name "${RG}" --location "${LOCATION}" --tags project=smart-hospital env=dev -o none

log "Resolving deployer principal (gets Key Vault Secrets Officer + search/blob/OpenAI data roles)"
if [[ -z "${DEPLOYER_PRINCIPAL_ID:-}" ]]; then
  if [[ "$(az account show --query user.type -o tsv)" == "servicePrincipal" ]]; then
    DEPLOYER_PRINCIPAL_ID="$(az ad sp show --id "$(az account show --query user.name -o tsv)" --query id -o tsv)"
    DEPLOYER_PRINCIPAL_TYPE="ServicePrincipal"
  else
    DEPLOYER_PRINCIPAL_ID="$(az ad signed-in-user show --query id -o tsv)"
    DEPLOYER_PRINCIPAL_TYPE="User"
  fi
fi
# main.bicepparam reads these via readEnvironmentVariable(); no secrets are stored in the repo.
export LOCATION ALERT_EMAIL PG_ADMIN_PASSWORD DEPLOYER_PRINCIPAL_ID
export DEPLOYER_PRINCIPAL_TYPE="${DEPLOYER_PRINCIPAL_TYPE:-User}"
export ALERT_WEBHOOK_URL="${ALERT_WEBHOOK_URL:-}"

log "Deploying shared infrastructure (main.bicep)"
az deployment group create \
  --resource-group "${RG}" \
  --name "${DEPLOYMENT_PREFIX}-main" \
  --template-file "${REPO_ROOT}/infra/bicep/main.bicep" \
  --parameters "${REPO_ROOT}/infra/bicep/main.bicepparam" \
  -o none

out() {
  az deployment group show -g "${RG}" -n "${DEPLOYMENT_PREFIX}-main" --query "properties.outputs.$1.value" -o tsv
}
ACR_NAME="$(out acrName)"
KV_NAME="$(out keyVaultName)"
APPI_ID="$(out appInsightsId)"
LAW_ID="$(out logAnalyticsId)"
AUDIT_LAW_ID="$(out auditLogAnalyticsId)"
AG_ID="$(out actionGroupId)"
PG_ID="$(out postgresServerId)"
SB_ID="$(out serviceBusNamespaceId)"
APIM_NAME="$(out apimName)"
APIM_URL="$(out apimGatewayUrl)"

log "Ensuring application secrets exist in Key Vault ${KV_NAME}"
# The deploying principal needs 'Key Vault Secrets Officer' on the vault (RBAC mode).
sleep 30  # allow the new Key Vault RBAC assignment to propagate
ensure_secret() {
  local name="$1" value="$2"
  if ! az keyvault secret show --vault-name "${KV_NAME}" --name "${name}" -o none 2>/dev/null; then
    az keyvault secret set --vault-name "${KV_NAME}" --name "${name}" --value "${value}" -o none
    echo "created secret ${name}"
  else
    echo "secret ${name} already present (kept)"
  fi
}
TMP_KEY="$(mktemp)"; trap 'rm -f "${TMP_KEY}"' EXIT
openssl genpkey -algorithm RSA -pkeyopt rsa_keygen_bits:2048 -out "${TMP_KEY}" 2>/dev/null
ensure_secret "jwt-signing-key" "$(cat "${TMP_KEY}")"
ensure_secret "system-client-secret" "$(openssl rand -hex 32)"
ensure_secret "patient-ref-hmac-key" "$(openssl rand -hex 32)"

if [[ "${SKIP_BUILD}" != "true" ]]; then
  log "Building images in ACR ${ACR_NAME} with tag ${IMAGE_TAG}"
  for entry in "${SH_IMAGES[@]}"; do
    app="${entry%%|*}"; dockerfile="${entry##*|}"
    if [[ -n "${ONLY_IMAGES}" && " ${ONLY_IMAGES} " != *" ${app} "* ]]; then continue; fi
    if [[ ! -f "${REPO_ROOT}/${dockerfile}" ]]; then echo "skip ${app}: ${dockerfile} not found"; continue; fi
    echo "--- ${app}"
    az acr build --registry "${ACR_NAME}" \
      --image "${app}:${IMAGE_TAG}" --image "${app}:latest" \
      --file "${REPO_ROOT}/${dockerfile}" "${REPO_ROOT}" --no-logs -o none
  done
fi

log "Resolving APIM outbound IPs for ingress IP restrictions (option B, docs/02 §6)"
APIM_IPS="$(az apim show -g "${RG}" -n "${APIM_NAME}" --query "publicIpAddresses" -o json 2>/dev/null || echo '[]')"
[[ "${APIM_IPS}" == "null" || -z "${APIM_IPS}" ]] && APIM_IPS='[]'
# Consumption-tier APIM has no static IPs: in that case pass APIM_OUTBOUND_IPS explicitly (JSON array of CIDRs)
# or set EXPOSE_VIA_APIM_IP_RESTRICTION=false for a short demo window.
APIM_IPS="${APIM_OUTBOUND_IPS:-${APIM_IPS}}"
EXPOSE="${EXPOSE_VIA_APIM_IP_RESTRICTION:-true}"

log "Deploying container apps (apps.bicep)"
az deployment group create \
  --resource-group "${RG}" \
  --name "${DEPLOYMENT_PREFIX}-apps" \
  --template-file "${REPO_ROOT}/infra/bicep/apps.bicep" \
  --parameters location="${LOCATION}" imageTag="${IMAGE_TAG}" \
               exposeViaApimIpRestriction="${EXPOSE}" apimOutboundIps="${APIM_IPS}" \
  -o none
WEB_URL="$(az deployment group show -g "${RG}" -n "${DEPLOYMENT_PREFIX}-apps" --query properties.outputs.webUrl.value -o tsv)"

log "Deploying monitoring (workbooks + alerts)"
az deployment group create -g "${RG}" -n "${DEPLOYMENT_PREFIX}-workbooks" \
  --template-file "${REPO_ROOT}/infra/monitoring/workbooks.bicep" \
  --parameters location="${LOCATION}" appInsightsId="${APPI_ID}" logAnalyticsId="${LAW_ID}" auditLogAnalyticsId="${AUDIT_LAW_ID}" \
  -o none
az deployment group create -g "${RG}" -n "${DEPLOYMENT_PREFIX}-alerts" \
  --template-file "${REPO_ROOT}/infra/monitoring/alerts.bicep" \
  --parameters location="${LOCATION}" appInsightsId="${APPI_ID}" logAnalyticsId="${LAW_ID}" \
               auditLogAnalyticsId="${AUDIT_LAW_ID}" actionGroupId="${AG_ID}" postgresServerId="${PG_ID}" \
               serviceBusNamespaceId="${SB_ID}" gatewayHealthUrl="${APIM_URL}/api/identity/health" \
  -o none

log "Seeding the AI Search index (kb-hospital)"
if command -v uv >/dev/null 2>&1; then
  (cd "${REPO_ROOT}" && \
    SEARCH_ENDPOINT="$(out searchEndpoint)" AOAI_ENDPOINT="$(out aoaiEndpoint)" SEARCH_INDEX="kb-hospital" \
    uv run python -m agents.rag.ingest) || echo "WARN: search seeding failed; re-run 'uv run python -m agents.rag.ingest' later"
else
  echo "WARN: uv not found; run 'python -m agents.rag.ingest' manually to seed the index"
fi

log "Done"
echo "Image tag : ${IMAGE_TAG}"
echo "Gateway   : ${APIM_URL}"
echo "Web app   : ${WEB_URL}"
echo "Remember  : ./infra/scripts/stop-apps.sh when idle, ./infra/scripts/teardown.sh after the demo."
