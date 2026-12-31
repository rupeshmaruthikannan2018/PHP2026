"""Google Cloud: judging, rewriting and what the logs cannot show."""
import json

import pytest
from conftest import gcp_event, verdicts

from trimguard import gcp
from trimguard.events import Usage
from trimguard.refine import Settings

DAYS = range(0, 120, 5)
PROJECT = 'provider "google" {\n  project = "shop-prod"\n}\n'


def account(name, role, extra="", kind="google_project_iam_member"):
    return f'''
resource "google_service_account" "{name}" {{
  account_id = "{name}"
}}
resource "{kind}" "{name}" {{
  project = "shop-prod"
  role    = {json.dumps(role) if role.startswith("roles/") else role}
  member  = google_service_account.{name}.member
{extra}}}
'''


def audit(service="allServices", types=("ADMIN_READ", "DATA_READ", "DATA_WRITE"), exempt=""):
    items = "".join(f'  audit_log_config {{\n    log_type = "{t}"\n{exempt}  }}\n' for t in types)
    return f'resource "google_project_iam_audit_config" "a" {{\n  project = "shop-prod"\n  service = "{service}"\n{items}}}\n'


def every(who, *perms, **kw):
    return [gcp_event(who, *perms, day=d, **kw) for d in DAYS]


def one(result):
    assert len(result.changes) == 1, [(c.title, c.blocked) for c in result.changes] + result.skipped
    return result.changes[0]


def test_editor_becomes_a_custom_role_that_keeps_what_was_used(cloud):
    r, tf = cloud("gcp", PROJECT + account("builder", "roles/editor"),
                  every("builder", "compute.instances.create", "compute.disks.create"))
    c = one(r)
    assert not c.blocked and c.proof["proved"] and c.replayed == 2 and not c.broken
    assert 'google_project_iam_custom_role.builder_least_privilege.id' in tf and "roles/editor" not in tf
    kept = {a for s in c.after for a in s.actions}
    assert {"compute.instances.create", "compute.disks.create"} <= kept
    assert "compute.instances.delete" not in kept and "storage.buckets.delete" not in kept
    assert c.tier == "review"  # services that merely look idle were dropped


def test_condition_on_a_grant_survives(cloud):
    extra = '  condition {\n    title      = "t"\n    expression = "request.time < timestamp(\\"2027-01-01T00:00:00Z\\")"\n  }\n'
    r, tf = cloud("gcp", PROJECT + account("builder", "roles/compute.admin", extra), every("builder", "compute.instances.create"))
    assert not one(r).blocked and extra in tf


def test_work_google_never_records_is_kept(cloud):
    """Pub/Sub publishing leaves no entry even with every log switched on."""
    role = '''
resource "google_project_iam_custom_role" "r" {
  role_id     = "r"
  title       = "r"
  permissions = ["pubsub.topics.publish", "pubsub.topics.delete", "pubsub.topics.create", "logging.logEntries.create"]
}
'''
    r, tf = cloud("gcp", PROJECT + role + audit() + account("sender", "google_project_iam_custom_role.r.id"),
                  every("sender", "pubsub.topics.create") + every("x", "pubsub.topics.get", log="data_access"))
    v = verdicts(one(r))
    assert v["pubsub.topics.publish"] == v["logging.logEntries.create"] == "blind"
    assert v["pubsub.topics.delete"] == "unused" and '"pubsub.topics.publish"' in tf


def test_editor_keeps_unrecorded_work_of_services_that_look_idle(cloud):
    r, _ = cloud("gcp", PROJECT + account("builder", "roles/editor"), every("builder", "compute.instances.create"))
    v = verdicts(one(r))
    assert v["pubsub.topics.publish"] == v["pubsub.subscriptions.consume"] == v["iam.serviceAccounts.actAs"] == "blind"


@pytest.mark.parametrize("logs,verdict", [("", "blind"), (audit("storage.googleapis.com"), "unused"),
                                          (audit(), "unused"), (audit("pubsub.googleapis.com"), "blind"),
                                          (audit(types=("DATA_WRITE",)), "blind")])
def test_reads_count_as_unused_only_with_data_access_logs(cloud, logs, verdict):
    role = '''
resource "google_project_iam_custom_role" "r" {
  role_id     = "r"
  title       = "r"
  permissions = ["storage.objects.get", "storage.buckets.create", "storage.buckets.delete"]
}
'''
    r, _ = cloud("gcp", PROJECT + role + logs + account("worker", "google_project_iam_custom_role.r.id"),
                 every("worker", "storage.buckets.create") + every("x", "storage.objects.get", log="data_access"))
    assert verdicts(one(r))["storage.objects.get"] == verdict


def test_exempted_member_is_not_judged_by_logs_that_skip_it(cloud):
    skip = '    exempted_members = ["serviceAccount:worker@shop-prod.iam.gserviceaccount.com"]\n'
    r, _ = cloud("gcp", PROJECT + audit(exempt=skip) + account("worker", "roles/storage.objectAdmin"),
                 every("worker", "storage.objects.create", log="data_access"))
    v = verdicts(one(r))
    assert v["storage.objects.delete"] == v["storage.objects.get"] == v["storage.folders.delete"] == "blind"
    assert {a for a, x in v.items() if x == "unused"} == {f"storage.managedFolders.{x}" for x in ("create", "delete", "update")}


def test_data_logs_switched_on_late_need_a_person(cloud):
    r, _ = cloud("gcp", PROJECT + audit() + account("worker", "roles/storage.admin"),
                 [gcp_event("worker", "storage.objects.get", day=d, log="data_access") for d in range(100, 120)])
    assert any("only appear from 2026-11-09" in x for x in one(r).review)


def test_a_smaller_role_of_google_is_preferred(cloud):
    r, tf = cloud("gcp", PROJECT + audit() + account("reader", "roles/pubsub.editor"),
                  every("reader", "pubsub.topics.get", log="data_access"),
                  evidence=[[{"name": "projects/1/services/pubsub.googleapis.com", "state": "ENABLED",
                              "config": {"name": "pubsub.googleapis.com"}}]])
    c = one(r)
    assert not c.blocked, c.blocked
    assert "roles/pubsub.editor" not in tf


def test_policy_insights_settle_what_logs_cannot(cloud):
    insight = {"insightSubtype": "PERMISSIONS_USAGE", "observationPeriod": "7776000s", "content": {
        "role": "roles/pubsub.editor", "member": "serviceAccount:Sender@shop-prod.iam.gserviceaccount.com",
        "exercisedPermissions": [{"permission": "pubsub.topics.publish"}],
        "inferredPermissions": [{"permission": "pubsub.topics.get"}]}}
    r, tf = cloud("gcp", PROJECT + account("sender", "roles/pubsub.editor"), [], evidence=[[insight]])
    c = one(r)
    v = verdicts(c)
    assert v["pubsub.topics.publish"] == "used" and v["pubsub.topics.get"] == "blind"
    assert v["pubsub.subscriptions.consume"] == "unused" and '"pubsub.topics.publish"' in tf


def test_refused_calls_are_not_use(cloud):
    r, _ = cloud("gcp", PROJECT + account("builder", "roles/compute.instanceAdmin.v1"),
                 every("builder", "compute.instances.start") + every("builder", "compute.networks.delete", granted=False))
    assert r.stats["denied_ignored"] == len(DAYS)
    assert "compute.networks.delete" not in verdicts(one(r))


@pytest.mark.parametrize("member,why", [("group:team@x.com", "group"), ("allUsers", "everyone"),
                                        ("domain:x.com", "domain"),
                                        ("serviceAccount:service-1@gcp-sa-pubsub.iam.gserviceaccount.com", "Google itself"),
                                        ("${var.unset}", "only known to Terraform")])
def test_grants_the_logs_cannot_explain_are_left_alone(cloud, member, why):
    tf = PROJECT + f'''
resource "google_project_iam_member" "m" {{
  project = "shop-prod"
  role    = "roles/editor"
  member  = "{member}"
}}
'''
    r, after = cloud("gcp", tf, [])
    assert not r.changes and after == tf and any(why in s.reason for s in r.skipped)


def test_binding_and_loops_use_everyones_calls(cloud):
    tf = PROJECT + '''
resource "google_project_iam_binding" "b" {
  project = "shop-prod"
  role    = "roles/compute.admin"
  members = ["serviceAccount:first@shop-prod.iam.gserviceaccount.com", "user:Ann@x.com"]
}
resource "google_project_iam_member" "loop" {
  for_each = toset(["roles/compute.admin", "roles/storage.admin"])
  project  = "shop-prod"
  role     = each.value
  member   = "user:ann@x.com"
}
resource "google_project_iam_member" "people" {
  for_each = toset(["user:ann@x.com", "user:bob@x.com"])
  project  = "shop-prod"
  role     = "roles/dns.admin"
  member   = each.value
}
'''
    r, after = cloud("gcp", tf, every("first", "compute.instances.start") + every("ann@x.com", "compute.instances.stop")
                     + every("bob@x.com", "dns.managedZones.create"))
    by = {c.title.split(" ")[0]: verdicts(c) for c in r.changes}
    b = by["google_project_iam_binding.b"]
    assert b["compute.instances.start"] == b["compute.instances.stop"] == "used"
    assert by["google_project_iam_member.people"]["dns.managedZones.create"] == "used"
    assert any("several roles in a loop" in s.reason for s in r.skipped) and "role     = each.value" in after


def test_nothing_used_and_nothing_hidden_removes_the_grant(cloud):
    role = '''
resource "google_project_iam_custom_role" "r" {
  role_id     = "r"
  title       = "r"
  permissions = ["dns.managedZones.create", "dns.managedZones.delete"]
}
'''
    r, tf = cloud("gcp", PROJECT + role + account("worker", "google_project_iam_custom_role.r.id"),
                  every("worker", "compute.instances.start"))
    assert one(r).kind == "delete-grant" and not one(r).blocked
    assert 'resource "google_project_iam_member" "worker"' not in tf and "custom_role" in tf


def test_comments_and_order_of_a_custom_role_survive(cloud):
    role = '''
resource "google_project_iam_custom_role" "r" {
  role_id = "r"
  title   = "r"
  permissions = [
    "compute.instances.stop", # nightly
    "compute.instances.delete",
    "compute.instances.start", # morning
  ]
}
'''
    _, tf = cloud("gcp", PROJECT + role + account("night", "google_project_iam_custom_role.r.id"),
                  every("night", "compute.instances.stop", "compute.instances.start"))
    assert tf == PROJECT + role.replace('    "compute.instances.delete",\n', "") + \
        account("night", "google_project_iam_custom_role.r.id")


def test_permission_google_refuses_in_custom_roles(cloud):
    refused = [{"name": "compute.instances.get", "customRolesSupportLevel": "NOT_SUPPORTED"},
               {"name": "compute.instances.start"}]
    tf = PROJECT + account("builder", "roles/compute.admin")
    r, after = cloud("gcp", tf, every("builder", "compute.instances.start"), evidence=[refused])
    assert '"compute.instances.get"' not in after and any("dropped" in n for n in one(r).notes)
    refused[0]["name"], refused[1]["name"] = "compute.instances.start", "compute.instances.get"
    r, after = cloud("gcp", tf, every("builder", "compute.instances.start"), evidence=[refused])
    assert "does not allow compute.instances.start" in one(r).blocked and after == tf


def test_module_used_twice_is_not_given_one_role_for_both(cloud):
    files = {"m/main.tf": 'variable "n" {}\n' + account("x", "roles/compute.admin").replace(
        'account_id = "x"', "account_id = var.n")}
    tf = PROJECT + ''.join(f'module "{n}" {{\n  source = "./m"\n  n      = "{n}-account"\n}}\n' for n in "ab")
    r, _ = cloud("gcp", tf, every("a-account", "compute.instances.start") + every("b-account", "compute.instances.stop"),
                 files=files)
    assert "used several times" in one(r).blocked and not r.files


def test_resource_grant_and_folder(cloud):
    tf = PROJECT + '''
resource "google_storage_bucket_iam_member" "b" {
  bucket = "files"
  role   = "roles/storage.admin"
  member = "user:ann@x.com"
}
resource "google_folder_iam_member" "f" {
  folder = "folders/1"
  role   = "roles/compute.admin"
  member = "user:ann@x.com"
}
'''
    r, after = cloud("gcp", tf, every("ann@x.com", "storage.buckets.update", "compute.instances.start"))
    by = {c.title.split(".")[0]: c for c in r.changes}
    assert not by["google_storage_bucket_iam_member"].blocked and "b_least_privilege.id" in after
    assert "organisation" in by["google_folder_iam_member"].blocked


def test_permissions_that_do_nothing_in_a_project_are_not_written(cloud):
    _, tf = cloud("gcp", PROJECT + account("builder", "roles/compute.admin"),
                  every("builder", "compute.instances.start"))
    assert '"resourcemanager.projects.get"' in tf and "resourcemanager.projects.list" not in tf


def test_routes_to_owner_close(cloud):
    tf = PROJECT + audit() + account("boss", "roles/owner") + account("deploy", "roles/editor") + \
        account("signer", "roles/iam.serviceAccountTokenCreator")
    r, _ = cloud("gcp", tf, every("deploy", "compute.instances.start") + every("boss", "compute.instances.start")
                 + every("signer", "iam.serviceAccounts.getAccessToken", log="data_access"))
    before = {(p["start"], p["goal"]) for p in r.paths_before}
    after = {(p["start"], p["goal"]) for p in r.paths_after}
    assert ("Google account signer", gcp.ADMIN) in before and ("Google account boss", gcp.ADMIN) in before
    assert ("Google account deploy", gcp.ADMIN) in before  # actAs with instances.create
    assert not after


def test_keep_mark_and_keep_list(cloud):
    tf = PROJECT + account("builder", "roles/editor", "  # trimguard:keep\n")
    r, _ = cloud("gcp", tf, every("builder", "compute.instances.start"))
    assert not r.changes
    r, _ = cloud("gcp", PROJECT + account("builder", "roles/editor"), every("builder", "compute.instances.start"),
                 settings=Settings(keep_principals=["builder@*"]))
    assert not r.changes


@pytest.mark.parametrize("name,kind", [
    ("storage.objects.create", gcp.DATA_WRITE), ("storage.buckets.create", gcp.ALWAYS), ("cloudsql.instances.connect",
                                                                                         gcp.ALWAYS),
    ("run.jobs.run", gcp.DATA_WRITE), ("pubsub.topics.publish", gcp.NEVER), ("secretmanager.versions.access",
                                                                            gcp.DATA_READ),
    ("compute.subnetworks.use", gcp.UNSURE), ("datastore.entities.create", gcp.UNSURE), ("container.pods.delete",
                                                                                       gcp.UNSURE),
    ("nothing.like.this", gcp.UNSURE)])
def test_which_log_records_a_permission(name, kind):
    assert gcp.kind(name) == kind


def test_every_listed_exception_is_a_real_permission():
    odd = {"cloudkms.locations.generateRandomBytes", "cloudsql.instances.query", "run.locations.exportImage"}
    assert {p for p in gcp._KIND if p not in gcp.permissions()} - odd == set()


def test_damaged_and_odd_entries_do_not_stop_the_reader(tmp_path):
    good = gcp_event("a", "compute.instances.start")
    lines = [json.dumps(good), "{broken", json.dumps({"logName": good["logName"], "protoPayload": "x"}),
             json.dumps({**good, "protoPayload": {**good["protoPayload"], "authenticationInfo": None}}), "[]", "7"]
    (tmp_path / "x.json").write_text("\n".join(lines))
    u = gcp.read(tmp_path)
    assert isinstance(u, Usage) and u.events == 2 and u.nameless == 1 and u.malformed == 3 and len(u.seen) == 1


def again(tmp_path, result, tf, events, name="gcp"):
    """Merge `result`, let `events` happen, then run --restore with the report of the first run."""
    from trimguard import report
    from trimguard.engine import Inputs
    from trimguard.restore import run as give_back
    (tmp_path / "report.json").write_text(json.dumps(report.data(result, tmp_path, "")))
    src = tmp_path / "merged"
    src.mkdir(exist_ok=True)
    (src / "main.tf").write_text(tf)
    (tmp_path / "later.json").write_text(json.dumps(events))
    r = give_back(Inputs(terraform=src, clouds=(name,), **{f"{name}_logs": tmp_path / "later.json"}),
                  tmp_path / "report.json")
    return r, r.files.get(str((src / "main.tf").resolve()), tf)


def test_a_refused_permission_comes_back_and_only_that_one(cloud, tmp_path):
    first, tf = cloud("gcp", PROJECT + account("builder", "roles/editor"), every("builder", "compute.instances.create"))
    assert '"compute.instances.delete"' not in tf
    refused = [gcp_event("builder", "compute.instances.delete", day=125, granted=False),
               gcp_event("builder", "resourcemanager.projects.setIamPolicy", day=125, granted=False),  # never had it
               gcp_event("stranger", "compute.disks.delete", day=125, granted=False)]
    r, back = again(tmp_path, first, tf, refused)
    c = one(r)
    assert not c.blocked, c.blocked
    assert [d.action for d in c.decisions] == ["compute.instances.delete"] and c.tier == "review"
    assert '"compute.instances.delete"' in back and "setIamPolicy" not in back and "compute.disks.delete" not in back
    r, _ = again(tmp_path, first, back, refused)
    assert not r.changes


def test_given_back_permission_is_not_removed_by_the_next_run(cloud):
    role = '''
resource "google_project_iam_custom_role" "r" {
  role_id     = "r"
  title       = "r"
  permissions = ["compute.instances.start", "compute.instances.stop", "compute.instances.delete"]
}
'''
    r, _ = cloud("gcp", PROJECT + role + account("w", "google_project_iam_custom_role.r.id"),
                 every("w", "compute.instances.start") + [gcp_event("w", "compute.instances.delete", granted=False)])
    v = verdicts(one(r))
    assert v["compute.instances.delete"] == "keep" and v["compute.instances.stop"] == "unused"


def test_a_give_back_survives_a_run_that_never_saw_the_refusal(cloud, tmp_path):
    role = PROJECT + '''resource "google_project_iam_custom_role" "r" {
  role_id     = "r"
  title       = "r"
  permissions = ["compute.instances.start", "compute.instances.stop", "compute.instances.delete"]
}
''' + account("w", "google_project_iam_custom_role.r.id")
    first, tf = cloud("gcp", role, every("w", "compute.instances.start"))
    assert "instances.delete" not in tf
    r, back = again(tmp_path, first, tf, [gcp_event("w", "compute.instances.delete", day=125, granted=False)])
    assert not one(r).blocked and back.count("trimguard:keep") == 1
    _, after = cloud("gcp", back, every("w", "compute.instances.start"))  # an old log, in which nothing was refused
    assert after == back
    # The mark speaks for one permission, not for the whole role.
    wide = back.replace('"compute.instances.start"', '"compute.instances.reset",\n    "compute.instances.start"', 1)
    _, after = cloud("gcp", wide, every("w", "compute.instances.start"))
    assert "trimguard:keep" in after and "instances.delete" in after and "instances.reset" not in after


def elsewhere(kind, body):
    return PROJECT + f'resource "google_{kind}_iam_member" "m" {{\n{body}  member = "serviceAccount:app@shop-prod.iam.' \
                     'gserviceaccount.com"\n}\n'


BUCKET = 'resource "google_storage_bucket" "b" {\n  name    = "b"\n  project = "other"\n}\n'


@pytest.mark.parametrize("tf", [
    elsewhere("project", '  project = "other"\n  role = "roles/dns.admin"\n'),
    elsewhere("project", '  provider = google.dev\n  role = "roles/dns.admin"\n')
    + 'provider "google" {\n  alias = "dev"\n  project = "other"\n}\n',
    BUCKET + elsewhere("storage_bucket", '  bucket = google_storage_bucket.b.name\n  role = "roles/storage.admin"\n')])
def test_logs_of_one_project_say_nothing_about_another(cloud, tf):
    """The account is busy in shop-prod. Its silence in `other` is only the silence of a log nobody passed."""
    r, after = cloud("gcp", tf, every("app", "compute.instances.start"))
    assert not r.changes and after == tf and any("works in other" in s.reason for s in r.skipped)


def test_role_for_a_bucket_is_made_in_the_buckets_project(cloud):
    tf = BUCKET + elsewhere("storage_bucket", '  bucket = google_storage_bucket.b.name\n  role = "roles/storage.admin"\n')
    r, after = cloud("gcp", tf, every("app@shop-prod.iam.gserviceaccount.com", "storage.buckets.update", project="other"))
    assert not one(r).blocked and after.count('"other"') == 2


def test_audit_settings_of_one_project_do_not_count_in_another(cloud):
    tf = audit() + elsewhere("project", '  project = "other"\n  role = "roles/storage.objectAdmin"\n')
    r, _ = cloud("gcp", tf, every("app@shop-prod.iam.gserviceaccount.com", "storage.managedFolders.create", project="other"))
    assert verdicts(one(r))["storage.objects.delete"] == "blind"


def test_project_whose_log_starts_late_needs_a_person(cloud):
    tf = elsewhere("project", '  project = "other"\n  role = "roles/dns.admin"\n')
    r, _ = cloud("gcp", tf, [gcp_event("app@shop-prod.iam.gserviceaccount.com", "dns.managedZones.create", day=d,
                                       project="other") for d in range(110, 120)])
    assert any("entries from other only appear from" in x for x in one(r).review)
