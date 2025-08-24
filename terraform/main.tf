# main.tf - GCP Infrastructure as Code

terraform {
  required_version = ">= 1.0"
  required_providers {
    google = {
      source  = "hashicorp/google"
      version = "~> 4.0"
    }
  }
  backend "gcs" {
    bucket = "engineerpro-tf-state"
    prefix = "terraform/state"
  }
}

provider "google" {
  project = var.project_id
  region  = var.region
}

# Cloud Run Service
resource "google_cloud_run_service" "api" {
  name     = "engineerpro-api"
  location = var.region

  template {
    spec {
      containers {
        image = "gcr.io/${var.project_id}/engineerpro-api:latest"
        resources {
          limits = {
            cpu    = "1000m"
            memory = "512Mi"
          }
        }
        env {
          name  = "GCP_PROJECT_ID"
          value = var.project_id
        }
        env {
          name  = "GCP_REGION"
          value = var.region
        }
      }
      container_concurrency = 80
    }
  }

  traffic {
    percent         = 100
    latest_revision = true
  }
}

# Firestore Database
resource "google_firestore_database" "main" {
  name        = "(default)"
  location_id = var.region
  type        = "FIRESTORE_NATIVE"
}

# Cloud SQL (PostgreSQL)
resource "google_sql_database_instance" "main" {
  name             = "engineerpro-db"
  database_version = "POSTGRES_14"
  region           = var.region

  settings {
    tier = "db-g1-small"
    ip_configuration {
      ipv4_enabled = true
    }
  }
}

resource "google_sql_database" "main" {
  name     = "engineerpro"
  instance = google_sql_database_instance.main.name
}

# Memorystore (Redis)
resource "google_redis_instance" "cache" {
  name           = "engineerpro-cache"
  tier           = "BASIC"
  memory_size_gb = 1
  region         = var.region
}

# Vertex AI Endpoint
resource "google_vertex_ai_endpoint" "gemini" {
  name         = "gemini-pro-endpoint"
  display_name = "Gemini Pro Endpoint"
  location     = var.region
}

# Pub/Sub Topics
resource "google_pubsub_topic" "engineer_created" {
  name = "engineer-created"
}

resource "google_pubsub_topic" "notifications" {
  name = "notifications"
}

# Cloud Storage Bucket
resource "google_storage_bucket" "uploads" {
  name          = "${var.project_id}-uploads"
  location      = var.region
  force_destroy = false
}

# IAM Permissions
resource "google_project_iam_member" "cloud_run_invoker" {
  project = var.project_id
  role    = "roles/run.invoker"
  member  = "allUsers"
}

# Outputs
output "api_url" {
  value = google_cloud_run_service.api.status[0].url
}

output "database_connection" {
  value = google_sql_database_instance.main.connection_name
}
