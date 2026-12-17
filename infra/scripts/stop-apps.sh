#!/usr/bin/env bash
# Scales every container app in the resource group to zero replicas to save cost between sessions.
#   RG=rg-smarthospital-dev ./infra/scripts/stop-apps.sh            # stop
#   RG=rg-smarthospital-dev ./infra/scripts/stop-apps.sh --start    # restore defaults (min 1 for core apps)
# Note: PostgreSQL keeps billing while running; stop it too with --include-db.
set -euo pipefail
RG="${RG:-rg-smarthospital-dev}"
MODE="stop"; INCLUDE_DB="false"
for arg in "$@"; do
  case "${arg}" in
    --start) MODE="start" ;;
    --include-db) INCLUDE_DB="true" ;;
    *) echo "unknown argument ${arg}" >&2; exit 1 ;;
  esac
done
ALWAYS_ON="identity-service appointment-service doctor-staff-service orchestrator"

apps="$(az containerapp list -g "${RG}" --query "[].name" -o tsv)"
for app in ${apps}; do
  if [[ "${MODE}" == "stop" ]]; then
    min=0; max=1
  else
    min=0; max=3
    [[ " ${ALWAYS_ON} " == *" ${app} "* ]] && min=1
  fi
  echo "${MODE}: ${app} (min=${min}, max=${max})"
  az containerapp update -g "${RG}" -n "${app}" --min-replicas "${min}" --max-replicas "${max}" -o none
done

if [[ "${INCLUDE_DB}" == "true" ]]; then
  for pg in $(az postgres flexible-server list -g "${RG}" --query "[].name" -o tsv); do
    if [[ "${MODE}" == "stop" ]]; then az postgres flexible-server stop -g "${RG}" -n "${pg}" -o none
    else az postgres flexible-server start -g "${RG}" -n "${pg}" -o none; fi
    echo "${MODE}: postgres ${pg}"
  done
fi
echo "Done. Scale-to-zero apps cold-start on the next request."
