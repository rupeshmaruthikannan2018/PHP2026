# A small shop on Google Cloud, with the shortcuts teams really take.
provider "google" {
  project = "shop-prod"
}

resource "google_project_iam_audit_config" "storage" {
  project = "shop-prod"
  service = "storage.googleapis.com"
  audit_log_config { log_type = "ADMIN_READ" }
  audit_log_config { log_type = "DATA_READ" }
  audit_log_config { log_type = "DATA_WRITE" }
}

resource "google_service_account" "deploy" {
  account_id = "deploy"
}
resource "google_project_iam_member" "deploy" {
  project = "shop-prod"
  role    = "roles/editor" # "just for the launch"
  member  = google_service_account.deploy.member
}

resource "google_service_account" "orders" {
  account_id = "orders"
}
resource "google_project_iam_custom_role" "orders" {
  project = "shop-prod"
  role_id = "orders"
  title   = "Orders service"
  permissions = [
    "pubsub.topics.publish",         # every order
    "pubsub.topics.create",          # new shops
    "pubsub.topics.setIamPolicy",    # nobody remembers
    "secretmanager.versions.access", # payment key
    "secretmanager.versions.destroy",
    "iam.serviceAccounts.setIamPolicy",
  ]
}
resource "google_project_iam_member" "orders" {
  project = "shop-prod"
  role    = google_project_iam_custom_role.orders.id
  member  = google_service_account.orders.member
}

resource "google_service_account" "reports" {
  account_id = "reports"
}
resource "google_project_iam_member" "reports" {
  project = "shop-prod"
  role    = "roles/storage.admin"
  member  = google_service_account.reports.member
}

resource "google_service_account" "admin" {
  account_id = "break-glass"
}
resource "google_project_iam_member" "admin" {
  # trimguard:keep
  project = "shop-prod"
  role    = "roles/owner"
  member  = google_service_account.admin.member
}
