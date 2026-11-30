output "agent_runtime_service_account" {
  value = google_service_account.agent_runtime.email
}

output "agent_engine_id" {
  description = "Set as AGENT_ENGINE_ID so the app uses Vertex AI Sessions + Memory Bank."
  value       = google_vertex_ai_reasoning_engine.agent_engine.name
}

output "staging_bucket" {
  value = google_storage_bucket.staging.url
}

output "secret_ids" {
  value = [for s in google_secret_manager_secret.secrets : s.secret_id]
}
