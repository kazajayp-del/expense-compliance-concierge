variable "project_id" {
  description = "Google Cloud project that hosts the agent (a personal sandbox for this exercise)."
  type        = string
}

variable "region" {
  description = "Region for Vertex AI Agent Engine and the staging bucket."
  type        = string
  default     = "us-central1"
}

variable "app_name" {
  description = "Short app name used in resource ids."
  type        = string
  default     = "expense-concierge"
}

variable "secret_names" {
  description = "Secret Manager secrets the runtime reads via expense_concierge.config.get_secret."
  type        = list(string)
  default     = ["GOOGLE_API_KEY", "SESSION_DB_URL"]
}
