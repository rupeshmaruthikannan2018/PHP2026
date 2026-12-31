# How to repair a misconfiguration: which setting to write, and what can stop working when it is on.
# `trimguard --fix ID` or `--fix all` turns these into changes. A repair is only a value here; the program that writes it
# knows nothing about any single rule. Add your own with --policy-dir: a finding and a repair with the same id.
package trimguard.misconfig

import rego.v1

repair(set, risk) := {"set": set, "risk": risk}

# --- AWS ----------------------------------------------------------------------------
repairs["S3_PUBLIC_ACL"] := repair({"acl": "private"}, "anyone who opens these files without signing in loses access")

repairs["RDS_PUBLIC"] := repair({"publicly_accessible": false}, "programs outside the network can no longer reach the database")

repairs["LAMBDA_URL_NO_AUTH"] := repair({"authorization_type": "AWS_IAM"}, "callers must sign their requests from then on")

repairs["EC2_IMDSV1"] := repair({"metadata_options.http_tokens": "required"}, "very old AWS libraries on the machine cannot get their keys any more")

# RDS_NOT_ENCRYPTED has none on purpose: Terraform would delete the database and create an empty one.

# --- Google Cloud -------------------------------------------------------------------
repairs["GCP_BUCKET_ACL"] := repair({"uniform_bucket_level_access": true}, "access that was given on single files stops working")

repairs["GCP_BUCKET_PUBLIC_POSSIBLE"] := repair({"public_access_prevention": "enforced"}, "anyone who opens these files without signing in loses access")

repairs["GCP_GKE_LEGACY_ABAC"] := repair({"enable_legacy_abac": false}, "programs that relied on the old system need an RBAC role")

# --- Azure ----------------------------------------------------------------------------
repairs["AZ_BLOB_PUBLIC"] := repair({"container_access_type": "private"}, "anyone who opens these files without signing in loses access")

repairs["AZ_STORAGE_PUBLIC_POSSIBLE"] := repair({"allow_nested_items_to_be_public": false}, "anyone who opens these files without signing in loses access")

repairs["AZ_STORAGE_SHARED_KEY"] := repair({"shared_access_key_enabled": false}, "programs that sign in with an account key stop working")

repairs["AZ_VAULT_NO_PURGE_PROTECTION"] := repair({"purge_protection_enabled": true}, "it can never be switched off again for this vault")

repairs["AZ_APP_HTTP"] := repair({"https_only": true}, "callers that use http are sent to https")

repairs["AZ_AKS_LOCAL_ACCOUNTS"] := repair({"local_account_disabled": true}, "sign-in through Microsoft Entra must be set up first, or nobody can reach the cluster")

# --- containers -----------------------------------------------------------------------
# A path that starts with "container." is a setting of the container the finding names. Others belong to the pod.
repairs["K8S_PRIVILEGED"] := repair({"container.securityContext.privileged": false, "container.securityContext.allowPrivilegeEscalation": false}, "a container that really manages the node stops working")

repairs["K8S_PRIVILEGE_ESCALATION"] := repair({"container.securityContext.allowPrivilegeEscalation": false}, "programs that switch to another user, such as sudo, stop working")

repairs["K8S_RUNS_AS_ROOT"] := repair({"container.securityContext.runAsNonRoot": true}, "an image that is built to run as root will not start")

repairs["K8S_UNUSED_TOKEN"] := repair({"automountServiceAccountToken": false}, "a program that talks to the cluster less often than the log goes back loses its token")
