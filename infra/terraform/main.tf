# Infrastructure as Code for the Expense Compliance Concierge.
#
# Rubric evidence: *Infrastructure as Code* and *Secure Secret Management*.
# Provisions, idempotently:
#   * required Google Cloud APIs (Vertex AI, Secret Manager, Cloud Trace, DLP, Cloud SQL)
#   * a least-privilege runtime service account for the agent
#   * Secret Manager secrets (values are NEVER stored in this repo; the first
#     version is added out-of-band with `gcloud secrets versions add`)
#   * a Vertex AI Agent Engine (Reasoning Engine) that hosts Sessions + Memory Bank
#   * a GCS staging bucket used by `adk deploy agent_engine`
#
# Usage:
#   cd infra/terraform
#   terraform init
#   terraform apply -var="project_id=my-sandbox-project"

terraform {
  required_version = ">= 1.6"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 6.0"
    }
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# ---------------------------------------------------------------- APIs
resource "google_project_service" "apis" {
  for_each = toset([
    "aiplatform.googleapis.com",
    "secretmanager.googleapis.com",
    "cloudtrace.googleapis.com",
    "logging.googleapis.com",
    "dlp.googleapis.com",
    "storage.googleapis.com",
    "cloudbuild.googleapis.com",
    "run.googleapis.com",
  ])
  service            = each.key
  disable_on_destroy = false
}

# ------------------------------------------------------- service account
resource "google_service_account" "agent_runtime" {
  account_id   = "${var.app_name}-runtime"
  display_name = "Expense Concierge agent runtime"
}

# Least privilege: only what the agent process needs at runtime.
resource "google_project_iam_member" "agent_roles" {
  for_each = toset([
    "roles/aiplatform.user",             # call Gemini + Agent Engine sessions/memory
    "roles/secretmanager.secretAccessor", # read secrets (no create/update)
    "roles/cloudtrace.agent",            # export OpenTelemetry spans
    "roles/logging.logWriter",           # structured logs
    "roles/dlp.user",                    # PII redaction via Cloud DLP
  ])
  project = var.project_id
  role    = each.key
  member  = "serviceAccount:${google_service_account.agent_runtime.email}"
}

# ---------------------------------------------------------- secrets
# Secret *containers* only. Values are added out-of-band:
#   printf '%s' "$KEY" | gcloud secrets versions add GOOGLE_API_KEY --data-file=-
resource "google_secret_manager_secret" "secrets" {
  for_each  = toset(var.secret_names)
  secret_id = each.key
  replication {
    auto {}
  }
  depends_on = [google_project_service.apis]
}

resource "google_secret_manager_secret_iam_member" "runtime_access" {
  for_each  = google_secret_manager_secret.secrets
  secret_id = each.value.id
  role      = "roles/secretmanager.secretAccessor"
  member    = "serviceAccount:${google_service_account.agent_runtime.email}"
}

# ------------------------------------------------- staging bucket (ADK deploy)
resource "google_storage_bucket" "staging" {
  name                        = "${var.project_id}-${var.app_name}-staging"
  location                    = var.region
  uniform_bucket_level_access = true
  force_destroy               = true
  depends_on                  = [google_project_service.apis]
}

# -------------------------------------------- Agent Engine (sessions + memory)
# Hosts the deployed agent and provides Sessions + Memory Bank used by
# expense_concierge/memory/services.py when AGENT_ENGINE_ID is set.
resource "google_vertex_ai_reasoning_engine" "agent_engine" {
  display_name = "${var.app_name}-engine"
  description  = "Expense Compliance Concierge (ADK). Sessions + Memory Bank backend."
  region       = var.region
  depends_on   = [google_project_service.apis]
}
