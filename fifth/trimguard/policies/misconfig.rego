# Misconfigurations in Terraform and Kubernetes files.
package trimguard.misconfig

import rego.v1

finding(r, id, severity, title, fix) := {
	"id": id, "severity": severity, "target": r.address, "title": title, "fix": fix, "file": r.file, "line": r.line,
}

as_list(x) := x if is_array(x)

as_list(x) := [x] if not is_array(x)

# --- S3 -------------------------------------------------------------------------
blocked_buckets contains r.values.bucket if {
	some r in input.resources
	r.type == "aws_s3_bucket_public_access_block"
	every k in ["block_public_acls", "block_public_policy", "ignore_public_acls", "restrict_public_buckets"] {
		r.values[k] == true
	}
}

findings contains finding(r, "S3_NO_PUBLIC_ACCESS_BLOCK", "medium", "Bucket has no public access block in code", "Add aws_s3_bucket_public_access_block with all four settings on") if {
	some r in input.resources
	r.type == "aws_s3_bucket"
	not r.values.bucket in blocked_buckets
}

findings contains finding(r, "S3_PUBLIC_ACL", "high", "Bucket ACL opens it to everyone", "Use acl = \"private\"") if {
	some r in input.resources
	r.type in ["aws_s3_bucket_acl", "aws_s3_bucket"]
	r.values.acl in ["public-read", "public-read-write", "website"]
}

# --- network ----------------------------------------------------------------------
admin_ports := {22: "SSH", 3389: "Remote Desktop", 3306: "MySQL", 5432: "PostgreSQL", 27017: "MongoDB", 6379: "Redis"}

open_world(rule) if {
	some k in ["cidr_blocks", "ipv6_cidr_blocks", "cidr_ipv4", "cidr_ipv6"]
	some c in as_list(object.get(rule, k, []))
	c in ["0.0.0.0/0", "::/0"]
}

open_rules contains {"r": r, "rule": rule} if {
	some r in input.resources
	r.type in ["aws_security_group", "aws_default_security_group"]
	some rule in as_list(object.get(r.values, "ingress", []))
	is_object(rule)
	open_world(rule)
}

open_rules contains {"r": r, "rule": r.values} if {
	some r in input.resources
	r.type in ["aws_vpc_security_group_ingress_rule", "aws_security_group_rule"]
	object.get(r.values, "type", "ingress") == "ingress"
	open_world(r.values)
}

findings contains finding(o.r, "SG_ADMIN_PORT_OPEN", "high", sprintf("%s is open to the whole internet", [name]), "Limit the source range, or use SSM Session Manager") if {
	some o in open_rules
	some port, name in admin_ports
	is_number(o.rule.from_port)
	is_number(o.rule.to_port)
	any_port(o.rule, port)
}

any_port(rule, port) if {
	rule.from_port <= port
	port <= rule.to_port
}

any_port(rule, _) if {
	rule.from_port in [0, -1]
	rule.to_port in [0, -1]
}

# --- compute, database --------------------------------------------------------------
findings contains finding(r, "LAMBDA_URL_NO_AUTH", "medium", "Function URL needs no sign-in", "Use authorization_type = \"AWS_IAM\" unless it must be public") if {
	some r in input.resources
	r.type == "aws_lambda_function_url"
	r.values.authorization_type == "NONE"
}

findings contains finding(r, "RDS_PUBLIC", "high", "Database has a public address", "Set publicly_accessible = false") if {
	some r in input.resources
	r.type in ["aws_db_instance", "aws_rds_cluster_instance"]
	r.values.publicly_accessible == true
}

findings contains finding(r, "RDS_NOT_ENCRYPTED", "medium", "Database storage is not encrypted", "Set storage_encrypted = true (needs a new instance)") if {
	some r in input.resources
	r.type in ["aws_db_instance", "aws_rds_cluster"]
	not object.get(r.values, "storage_encrypted", false) == true
}

findings contains finding(r, "EC2_IMDSV1", "medium", "Instance still answers the old metadata protocol, which leaks role keys", "Set metadata_options { http_tokens = \"required\" }") if {
	some r in input.resources
	r.type == "aws_instance"
	not imdsv2(r)
}

imdsv2(r) if {
	some m in as_list(r.values.metadata_options)
	m.http_tokens == "required"
}

# --- trust --------------------------------------------------------------------------
findings contains finding(r, "ROLE_TRUSTS_EVERYONE", "critical", "Any AWS account can assume this role", "Name the accounts or services that need it") if {
	some r in input.resources
	r.type == "aws_iam_role"
	some s in r.trust
	object.get(s, "Effect", "Allow") == "Allow"
	not s.Condition
	trusts_all(s.Principal)
}

trusts_all("*")

trusts_all(p) if "*" in as_list(p.AWS)

findings contains finding(r, "OIDC_TRUST_TOO_WIDE", "high", "Anyone using this identity provider can assume the role", "Add a condition on the provider's :sub claim") if {
	some r in input.resources
	r.type == "aws_iam_role"
	some s in r.trust
	s.Principal.Federated
	not has_sub(s)
}

has_sub(s) if {
	some _, keys in s.Condition
	some k, _ in keys
	endswith(k, ":sub")
}

# --- logging ------------------------------------------------------------------------
findings contains finding({"address": sprintf("CloudTrail: %s", [t]), "file": "", "line": 0}, "NO_DATA_EVENTS", "medium", sprintf("Permissions that could not be judged because %s data events are not logged: %d", [t, n]), "Turn on data events for this type for a few weeks, then run again") if {
	some t, n in input.blind_types
}

# --- containers -----------------------------------------------------------------------
containers contains {"w": w, "c": c} if {
	some w in input.workloads
	some c in array.concat(object.get(w.spec, "containers", []), object.get(w.spec, "initContainers", []))
}

findings contains finding(x.w, "K8S_PRIVILEGED", "critical", sprintf("Container %s is privileged: it controls the node", [x.c.name]), "Set securityContext.privileged = false and add only the capability it needs") if {
	some x in containers
	x.c.securityContext.privileged == true
}

findings contains finding(x.w, "K8S_PRIVILEGE_ESCALATION", "medium", sprintf("Container %s may gain extra privileges", [x.c.name]), "Set securityContext.allowPrivilegeEscalation = false") if {
	some x in containers
	not object.get(object.get(x.c, "securityContext", {}), "allowPrivilegeEscalation", true) == false
}

findings contains finding(x.w, "K8S_RUNS_AS_ROOT", "medium", sprintf("Container %s may run as root", [x.c.name]), "Set securityContext.runAsNonRoot = true") if {
	some x in containers
	not object.get(object.get(x.c, "securityContext", {}), "runAsNonRoot", false) == true
	not object.get(object.get(x.w.spec, "securityContext", {}), "runAsNonRoot", false) == true
}

findings contains finding(x.w, "K8S_UNPINNED_IMAGE", "low", sprintf("Container %s uses an image tag that can change", [x.c.name]), "Pin a version or digest") if {
	some x in containers
	unpinned(x.c.image)
}

unpinned(image) if endswith(image, ":latest")

unpinned(image) if not contains(regex.replace(image, `^.*/`, ""), ":")

findings contains finding(w, "K8S_HOST_ACCESS", "high", "Pod shares the node's network, processes or files", "Remove hostNetwork, hostPID, hostIPC and hostPath") if {
	some w in input.workloads
	host_access(w.spec)
}

host_access(spec) if spec.hostNetwork == true

host_access(spec) if spec.hostPID == true

host_access(spec) if spec.hostIPC == true

host_access(spec) if {
	some v in spec.volumes
	v.hostPath
}

findings contains finding(w, "K8S_UNUSED_TOKEN", "low", "Pod carries a Kubernetes token it never used", "Set automountServiceAccountToken = false") if {
	some w in input.workloads
	w.token_unused
}
