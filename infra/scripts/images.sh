#!/usr/bin/env bash
# Shared image catalogue: "<container-app-name>|<Dockerfile path relative to repo root>".
# Build context is always the repo root. Sourced by deploy.sh and stop-apps.sh.
SH_IMAGES=(
  "identity-service|services/identity/Dockerfile"
  "patient-service|services/patient/Dockerfile"
  "doctor-staff-service|services/doctor_staff/Dockerfile"
  "appointment-service|services/appointment/Dockerfile"
  "emr-service|services/emr/Dockerfile"
  "lab-service|services/lab/Dockerfile"
  "pharmacy-service|services/pharmacy/Dockerfile"
  "billing-service|services/billing/Dockerfile"
  "bed-ward-service|services/bed_ward/Dockerfile"
  "notification-service|services/notification/Dockerfile"
  "mcp-servers|agents/mcp_servers/Dockerfile"
  "orchestrator|agents/orchestrator/Dockerfile"
  "agent-concierge|agents/concierge/Dockerfile"
  "agent-triage|agents/triage/Dockerfile"
  "agent-clinical-docs|agents/clinical_docs/Dockerfile"
  "agent-lab-results|agents/lab_results/Dockerfile"
  "agent-pharmacy-safety|agents/pharmacy_safety/Dockerfile"
  "agent-billing-insurance|agents/billing_insurance/Dockerfile"
  "agent-operations|agents/operations/Dockerfile"
  "web|web/Dockerfile"
)
