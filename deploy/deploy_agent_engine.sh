#!/usr/bin/env bash
# Deploy the agent to Vertex AI Agent Engine with the ADK CLI.
# Prereqs: `terraform apply` in infra/terraform, gcloud auth, and the
# GOOGLE_API_KEY secret version added out-of-band (never committed).
set -euo pipefail

PROJECT_ID="${GOOGLE_CLOUD_PROJECT:?set GOOGLE_CLOUD_PROJECT}"
REGION="${GOOGLE_CLOUD_LOCATION:-us-central1}"
BUCKET="gs://${PROJECT_ID}-expense-concierge-staging"

adk deploy agent_engine \
  --project "${PROJECT_ID}" \
  --region "${REGION}" \
  --staging_bucket "${BUCKET}" \
  --display_name "expense-compliance-concierge" \
  --trace_to_cloud \
  --env_file .env.deploy \
  expense_concierge
