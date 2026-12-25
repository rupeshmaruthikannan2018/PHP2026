# Misconfigurations in Terraform for Google Cloud and Azure.
package trimguard.misconfig

import rego.v1

everyone := {"allUsers", "allAuthenticatedUsers"}

given_to(r) := {m | some m in as_list(object.get(r.values, "members", []))} | {m | m := r.values.member}

anywhere := {"0.0.0.0/0", "::/0", "*", "Internet", "any", "Any"}

# --- Google Cloud -------------------------------------------------------------------
findings contains finding(r, "GCP_PUBLIC_GRANT", "high", sprintf("%s is given to everyone on the internet", [r.values.role]), "Name the accounts that need it. A public website is the only common reason to keep this") if {
	some r in input.resources
	regex.match(`^google_\w+_iam_(member|binding)$`, r.type)
	count(given_to(r) & everyone) > 0
}

findings contains finding(r, "GCP_BASIC_ROLE", "medium", sprintf("%s reaches almost every service", [r.values.role]), "Use a role for the services that are needed") if {
	some r in input.resources
	regex.match(`^google_(project|folder|organization)_iam_(member|binding)$`, r.type)
	r.values.role in {"roles/owner", "roles/editor", "roles/admin", "roles/writer"}
}

findings contains finding(r, "GCP_BUCKET_ACL", "medium", "Bucket still uses per-object access lists", "Set uniform_bucket_level_access = true") if {
	some r in input.resources
	r.type == "google_storage_bucket"
	not r.values.uniform_bucket_level_access == true
}

findings contains finding(r, "GCP_BUCKET_PUBLIC_POSSIBLE", "medium", "Nothing stops this bucket from being made public", "Set public_access_prevention = \"enforced\"") if {
	some r in input.resources
	r.type == "google_storage_bucket"
	not r.values.public_access_prevention == "enforced"
}

findings contains finding(r, "GCP_FIREWALL_ADMIN_PORT", "high", sprintf("%s is open to the whole internet", [name]), "Limit source_ranges, or use Identity-Aware Proxy") if {
	some r in input.resources
	r.type == "google_compute_firewall"
	object.get(r.values, "direction", "INGRESS") == "INGRESS"
	some c in as_list(object.get(r.values, "source_ranges", []))
	c in anywhere
	some allow in as_list(object.get(r.values, "allow", []))
	some port, name in admin_ports
	port_open(object.get(allow, "ports", []), port)
}

port_open(ports, _) if count(ports) == 0

port_open(ports, port) if {
	some p in ports
	port_in(sprintf("%v", [p]), port)
}

port_in(p, _) if p == "*"

port_in(p, port) if p == sprintf("%d", [port])

port_in(p, port) if {
	[a, b] := split(p, "-")
	to_number(a) <= port
	port <= to_number(b)
}

# "8080" and "8000-8100" as two numbers.
span(p) := [to_number(p), to_number(p)] if regex.match(`^\d+$`, p)

span(p) := [to_number(a), to_number(b)] if {
	regex.match(`^\d+-\d+$`, p)
	[a, b] := split(p, "-")
}

findings contains finding(r, "GCP_FIREWALL_PORT_OPEN", "medium", sprintf("%s open to the whole internet", [range_text(s[0], s[1])]), "Limit source_ranges, or add the port to public_ports in the settings file if everyone needs it") if {
	some r in input.resources
	r.type == "google_compute_firewall"
	object.get(r.values, "direction", "INGRESS") == "INGRESS"
	some c in as_list(object.get(r.values, "source_ranges", []))
	c in anywhere
	some allow in as_list(object.get(r.values, "allow", []))
	some p in object.get(allow, "ports", [])
	s := span(sprintf("%v", [p]))
	odd_range(s[0], s[1])
}

findings contains finding(r, "GCP_SQL_OPEN", "high", "Database accepts connections from the whole internet", "Remove 0.0.0.0/0 from authorized_networks and use the Cloud SQL connector") if {
	some r in input.resources
	r.type == "google_sql_database_instance"
	some s in as_list(object.get(r.values, "settings", []))
	some ip in as_list(object.get(s, "ip_configuration", []))
	some n in as_list(object.get(ip, "authorized_networks", []))
	n.value in anywhere
}

findings contains finding(r, "GCP_KEY_FILE", "medium", "A key for this service account never expires on its own", "Use workload identity federation or attach the account to the workload") if {
	some r in input.resources
	r.type == "google_service_account_key"
}

findings contains finding(r, "GCP_VM_DEFAULT_ACCOUNT", "medium", "Machine runs as the project's shared default account", "Give it a service account of its own") if {
	some r in input.resources
	r.type == "google_compute_instance"
	accounts := as_list(object.get(r.values, "service_account", []))
	count(accounts) > 0
	every a in accounts { not a.email }
}

findings contains finding(r, "GCP_GKE_LEGACY_ABAC", "high", "Cluster still accepts the old permission system beside RBAC", "Remove enable_legacy_abac") if {
	some r in input.resources
	r.type == "google_container_cluster"
	r.values.enable_legacy_abac == true
}

# --- Azure ----------------------------------------------------------------------------
findings contains finding(r, "AZ_BLOB_PUBLIC", "high", "Files in this container can be read without signing in", "Set container_access_type = \"private\"") if {
	some r in input.resources
	r.type == "azurerm_storage_container"
	r.values.container_access_type in {"blob", "container"}
}

findings contains finding(r, "AZ_STORAGE_PUBLIC_POSSIBLE", "medium", "Containers in this account may be made public", "Set allow_nested_items_to_be_public = false") if {
	some r in input.resources
	r.type == "azurerm_storage_account"
	not r.values.allow_nested_items_to_be_public == false
}

findings contains finding(r, "AZ_STORAGE_SHARED_KEY", "medium", "Account keys work beside roles, and a key opens everything in it", "Set shared_access_key_enabled = false once nothing uses a key") if {
	some r in input.resources
	r.type == "azurerm_storage_account"
	not r.values.shared_access_key_enabled == false
}

az_rules contains {"r": r, "rule": rule} if {
	some r in input.resources
	r.type == "azurerm_network_security_group"
	some rule in as_list(object.get(r.values, "security_rule", []))
	is_object(rule)
}

az_rules contains {"r": r, "rule": r.values} if {
	some r in input.resources
	r.type == "azurerm_network_security_rule"
}

list_or_one(rule, _, many) := as_list(object.get(rule, many, [])) if count(as_list(object.get(rule, many, []))) > 0

list_or_one(rule, one, many) := [object.get(rule, one, "")] if count(as_list(object.get(rule, many, []))) == 0

findings contains finding(x.r, "AZ_NSG_ADMIN_PORT", "high", sprintf("%s is open to the whole internet", [name]), "Limit the source, or use Azure Bastion") if {
	some x in az_rules
	lower(object.get(x.rule, "direction", "")) == "inbound"
	lower(object.get(x.rule, "access", "")) == "allow"
	some s in list_or_one(x.rule, "source_address_prefix", "source_address_prefixes")
	s in anywhere
	some port, name in admin_ports
	some p in list_or_one(x.rule, "destination_port_range", "destination_port_ranges")
	port_in(sprintf("%v", [p]), port)
}

findings contains finding(x.r, "AZ_NSG_PORT_OPEN", "medium", sprintf("%s open to the whole internet", [range_text(r[0], r[1])]), "Limit the source, or add the port to public_ports in the settings file if everyone needs it") if {
	some x in az_rules
	lower(object.get(x.rule, "direction", "")) == "inbound"
	lower(object.get(x.rule, "access", "")) == "allow"
	some s in list_or_one(x.rule, "source_address_prefix", "source_address_prefixes")
	s in anywhere
	some p in list_or_one(x.rule, "destination_port_range", "destination_port_ranges")
	r := span(sprintf("%v", [p]))
	odd_range(r[0], r[1])
}

findings contains finding(r, "AZ_SQL_OPEN", "high", "Database server accepts connections from the whole internet", "Name the addresses that need it") if {
	some r in input.resources
	r.type in {"azurerm_mssql_firewall_rule", "azurerm_postgresql_flexible_server_firewall_rule", "azurerm_mysql_flexible_server_firewall_rule"}
	r.values.start_ip_address == "0.0.0.0"
	r.values.end_ip_address == "255.255.255.255"
}

findings contains finding(r, "AZ_VAULT_NO_PURGE_PROTECTION", "medium", "Deleted secrets can be wiped for good at once", "Set purge_protection_enabled = true") if {
	some r in input.resources
	r.type == "azurerm_key_vault"
	not r.values.purge_protection_enabled == true
}

findings contains finding(r, "AZ_APP_HTTP", "medium", "App also answers without encryption", "Set https_only = true") if {
	some r in input.resources
	r.type in {"azurerm_linux_web_app", "azurerm_windows_web_app", "azurerm_linux_function_app", "azurerm_windows_function_app"}
	not r.values.https_only == true
}

findings contains finding(r, "AZ_OWNER", "medium", sprintf("%s can hand out any permission", [r.values.role_definition_name]), "Use a role for the services that are needed, or add a condition that limits which roles it may give") if {
	some r in input.resources
	r.type == "azurerm_role_assignment"
	r.values.role_definition_name in {"Owner", "User Access Administrator"}
	not r.values.condition
}

findings contains finding(r, "AZ_AKS_LOCAL_ACCOUNTS", "medium", "Cluster has a shared administrator sign-in", "Set local_account_disabled = true") if {
	some r in input.resources
	r.type == "azurerm_kubernetes_cluster"
	not r.values.local_account_disabled == true
}
