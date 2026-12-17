#!/usr/bin/env bash
# Deletes the whole Smart Hospital resource group (everything billable goes with it).
#   RG=rg-smarthospital-dev ./infra/scripts/teardown.sh [--yes]
set -euo pipefail
RG="${RG:-rg-smarthospital-dev}"

if ! az group exists --name "${RG}" | grep -qi true; then
  echo "Resource group ${RG} does not exist; nothing to do."; exit 0
fi
if [[ "${1:-}" != "--yes" ]]; then
  read -r -p "Delete resource group '${RG}' and ALL its resources? Type the RG name to confirm: " answer
  [[ "${answer}" == "${RG}" ]] || { echo "Aborted."; exit 1; }
fi
az group delete --name "${RG}" --yes --no-wait
echo "Deletion of ${RG} started (async). Soft-deleted Key Vault / Cognitive Services / APIM may need purging:"
echo "  az keyvault list-deleted -o table ; az keyvault purge --name <kv>"
echo "  az cognitiveservices account list-deleted -o table ; az cognitiveservices account purge ..."
echo "  az apim deletedservice list -o table ; az apim deletedservice purge --service-name <apim> --location <loc>"
