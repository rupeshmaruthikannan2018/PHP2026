"""A change is only called verified when the evidence can carry it. Each test is one way it could not."""
import copy
import gzip
import json
from datetime import date
from pathlib import Path

import pytest
from conftest import ACCOUNT, ALL_DATA, allow, azure_event, event, gcp_event, role
from test_azure import GROUP, VM, identity
from test_gcp import PROJECT, account
from test_k8s import call, go, manifest

from trimguard import history, schedules, support
from trimguard.events import read_logs
from trimguard.refine import Settings

ACTIONS = ["ec2:DescribeInstances", "ec2:TerminateInstances", "ec2:RunInstances"]
STEADY = range(0, 121, 10)
APP = role(allow(ACTIONS))


def work(who="app", name="DescribeInstances", days=STEADY):
    return [event(who, "ec2", name, day=d) for d in days]


def only(result):
    [c] = [c for c in result.changes if c.kind != "harden"]
    return c


def asks(c, words):
    assert c.tier == "review" and not c.blocked and any(words in r for r in c.review), (c.tier, c.review)


def test_steady_work_with_known_settings_is_verified(shop):
    c = only(shop(APP, work())[0])
    assert c.tier == "verified" and not c.unread
    assert c.scope == {"from": "2026-08-01", "to": "2026-11-29", "days": 120, "active": {"app": 13}, "runs": []}


# ---- was the identity itself seen often enough? ----
@pytest.mark.parametrize("days, words", [([60], "on 1 day only"), ([3, 100], "on 2 days only"),
                                         (range(111, 121), "only seen from 2026-11-20")])
def test_hardly_seen(shop, days, words):
    asks(only(shop(APP, work(days=days))[0]), words)


def test_how_many_days_is_a_setting(shop):
    c = only(shop(APP, work(days=[3, 100]), settings=Settings(min_active_days=2))[0])
    assert c.tier == "verified"


def test_a_co_holder_that_never_called(shop):
    group = f'''
resource "aws_iam_policy" "p" {{
  name   = "p"
  policy = jsonencode({{ Statement = [{{ Effect = "Allow", Action = {json.dumps(ACTIONS)}, Resource = "*" }}] }})
}}
'''
    for n in ("app", "idle"):
        group += role(allow(["sts:GetCallerIdentity"]), n) + f'''
resource "aws_iam_role_policy_attachment" "{n}" {{
  role       = aws_iam_role.{n}.name
  policy_arn = aws_iam_policy.p.arn
}}
'''
    result, _ = shop(group, work())
    asks(next(c for c in result.changes if "aws_iam_policy.p" in c.title), "idle holds the same permissions")


# ---- jobs that still have to come round ----
def rule(when, kind="aws_cloudwatch_event_rule", target="role_arn = aws_iam_role.app.arn"):
    return APP + f'''
resource "{kind}" "job" {{
  name                = "job"
  schedule_expression = "{when}"
}}
resource "aws_cloudwatch_event_target" "job" {{
  rule = {kind}.job.name
  arn  = "arn:aws:lambda:us-east-1:{ACCOUNT}:function:f"
  {target}
}}
'''


@pytest.mark.parametrize("when, late", [
    ("cron(0 0 1 1 ? *)", True), ("cron(0 5 ? DEC#1 *)", False), ("cron(0 3 L 12 ? *)", True), ("rate(180 days)", True),
    ("rate(30 days)", False), ("cron(0 0 1 * ? *)", False), ("rate(5 minutes)", False), ("at(2027-02-01T00:00:00)", True),
    ("cron(0 0 1 1,4,7,10 ? *)", False)])
def test_timetable_in_the_same_code(shop, when, late):
    c = only(shop(rule(when), work())[0])
    if late:
        asks(c, "did not run while" if "rate" not in when else "runs every 180 days")
    else:
        assert c.tier == "verified"


def test_a_run_before_the_identity_was_at_work_shows_nothing(shop):
    """Found by tools/compare.py --mixed: the day came round while the logs were kept, but the role was not there yet."""
    late = work(days=range(40, 121, 8))
    asks(only(shop(rule("cron(0 3 5 8 ? *)"), late)[0]), "was due on 2026-08-05, when the logs show no work")
    assert only(shop(rule("cron(0 3 25 9 ? *)"), late)[0]).tier == "verified"
    asks(only(shop(rule("rate(100 days)"), late)[0]), "the logs cover 80")


def test_a_scheduled_function_is_followed_to_its_role(shop):
    tf = APP + '''
resource "aws_lambda_function" "f" {
  function_name = "f"
  role          = aws_iam_role.app.arn
}
resource "aws_scheduler_schedule" "s" {
  schedule_expression = "cron(0 0 31 12 ? *)"
  target {
    arn      = aws_lambda_function.f.arn
    role_arn = "arn:aws:iam::111122223333:role/elsewhere"
  }
}
'''
    asks(only(shop(tf, work())[0]), "2026-12-31")


def test_a_job_of_another_role_is_no_doubt(shop):
    tf = rule("cron(0 0 1 1 ? *)", target="role_arn = aws_iam_role.other.arn") + role(allow(["sts:GetCallerIdentity"]), "other")
    result, _ = shop(tf, work())
    assert next(c for c in result.changes if "app" in c.title).tier == "verified"


def test_a_job_that_cannot_be_followed_asks_everywhere(shop):
    result, _ = shop('variable "who" {}\n' + rule("cron(0 0 1 1 ? *)", target="role_arn = var.who"), work())
    asks(only(result), "may work as this identity")
    assert any("could not be worked out" in n for n in result.notes)


def test_google_scheduler(cloud):
    tf = PROJECT + account("b", "roles/compute.admin") + '''
resource "google_cloud_scheduler_job" "y" {
  name     = "y"
  schedule = "0 0 1 1 *"
  http_target {
    uri = "https://x"
    oauth_token {
      service_account_email = google_service_account.b.email
    }
  }
}
'''
    calls = [gcp_event("b", "compute.instances.create", day=d) for d in STEADY]
    asks(cloud("gcp", tf, calls)[0].changes[0], "2027-01-01")


def test_azure_job(cloud):
    tf = GROUP + identity("app") + '''
resource "azurerm_container_app_job" "y" {
  name = "y"
  identity {
    type         = "UserAssigned"
    identity_ids = [azurerm_user_assigned_identity.app.id]
  }
  schedule_trigger_config {
    cron_expression = "0 0 1 1 *"
  }
}
'''
    asks(cloud("azure", tf, [azure_event("app", VM + "write", day=d) for d in STEADY])[0].changes[0], "2027-01-01")


def test_hardly_seen_in_google_and_azure(cloud):
    r, _ = cloud("gcp", PROJECT + account("b", "roles/compute.admin"), [gcp_event("b", "compute.instances.create", day=60)])
    asks(r.changes[0], "on 1 day only")
    r, _ = cloud("azure", GROUP + identity("app"), [azure_event("app", VM + "write", day=60)])
    asks(r.changes[0], "on 1 day only")


READ = "  - {apiGroups: [''], resources: [pods], verbs: [get, list, delete]}"


def test_a_cron_job_in_the_cluster(tmp_path):
    job = '''---
apiVersion: batch/v1
kind: CronJob
metadata: {name: close, namespace: ns}
spec:
  schedule: "0 0 1 1 *"
  jobTemplate: {spec: {template: {spec: {serviceAccountName: app}}}}
'''
    calls = [call("get", "pods", day=d) for d in STEADY]
    assert go(tmp_path, manifest(READ), calls)[0].changes[0].tier == "verified"
    asks(go(tmp_path, manifest(READ) + job, calls)[0].changes[0], "2027-01-01")


def test_a_cron_job_that_works_in_aws(shop, tmp_path):
    yaml = tmp_path / "k8s"
    yaml.mkdir()
    (yaml / "a.yaml").write_text(f'''apiVersion: v1
kind: ServiceAccount
metadata: {{name: app, namespace: ns, annotations: {{eks.amazonaws.com/role-arn: "arn:aws:iam::{ACCOUNT}:role/app"}}}}
---
apiVersion: batch/v1
kind: CronJob
metadata: {{name: close, namespace: ns}}
spec:
  schedule: "@yearly"
  jobTemplate: {{spec: {{template: {{spec: {{serviceAccountName: app}}}}}}}}
''')
    asks(only(shop(APP, work(), manifests=yaml)[0]), "CronJob/ns/close")


# ---- somebody outside this code ----
def test_a_policy_handed_to_other_code(shop):
    tf = f'''
resource "aws_iam_policy" "p" {{
  name   = "p"
  policy = jsonencode({{ Statement = [{{ Effect = "Allow", Action = {json.dumps(ACTIONS)}, Resource = "*" }}] }})
}}
resource "aws_iam_role_policy_attachment" "a" {{
  role       = aws_iam_role.app.name
  policy_arn = aws_iam_policy.p.arn
}}
''' + role(allow(["sts:GetCallerIdentity"]))
    named = lambda text: next(c for c in shop(text, work())[0].changes if "aws_iam_policy.p" in c.title)
    assert named(tf).tier == "verified"
    asks(named(tf + 'output "x" {\n  value = aws_iam_policy.p.arn\n}\n'), 'the output "x"')
    asks(named(tf + 'locals {\n  all = { p = aws_iam_policy.p.arn }\n}\noutput "x" {\n  value = local.all\n}\n'), 'the output "x"')


def test_a_binding_that_is_not_in_the_files(tmp_path):
    reason = 'RBAC: allowed by ClusterRoleBinding "{}" of ClusterRole "app" to ServiceAccount "{}"'
    say = lambda b, who: {"annotations": {"authorization.k8s.io/decision": "allow", "authorization.k8s.io/reason": reason.format(b, who)}}
    calls = [call("get", "pods", day=d, **say("app", "app/ns")) for d in STEADY]
    text = manifest(READ, "ClusterRole")
    assert go(tmp_path, text, calls)[0].changes[0].tier == "verified"
    calls += [call("delete", "pods", day=d, user="system:serviceaccount:x:helm", **say("other", "helm/x")) for d in STEADY]
    asks(go(tmp_path, text, calls)[0].changes[0], "system:serviceaccount:x:helm gets its access")


# ---- the settings of the trail ----
def test_settings_of_the_trail(shop, tmp_path):
    asks(only(shop(APP, work(), trail=None)[0]), "--trail")
    trail = 'resource "aws_cloudtrail" "t" {\n  name = "t"\n  is_multi_region_trail = true\n  s3_bucket_name = "b"\n}\n'
    assert only(shop(APP + trail, work(), trail=None)[0]).tier == "verified"


def test_the_event_history_needs_no_settings(shop, tmp_path, monkeypatch):
    """`lookup-events` always holds every management event, so there is nothing to assume."""
    result, _ = shop(APP, [{**e, "lookedUp": True} for e in work()], trail=None)
    asks(only(result), "--trail")  # one file of the trail among them is enough to ask
    log = tmp_path / "log.json"
    log.write_text(json.dumps({"Events": [{"CloudTrailEvent": json.dumps(e)} for e in json.loads(log.read_text())["Records"]]}))
    u = read_logs(log)
    assert u.recorded == 0 and u.looked_up and len(u.active[f"arn:aws:iam::{ACCOUNT}:role/app"]) == 13


# ---- what could not be read is named ----
def test_unread_parts_are_named(shop):
    tf = APP.replace('name               = "app"', 'name               = "app"\n  permissions_boundary = var.b') + '\nvariable "b" {}\n'
    assert only(shop(tf, work())[0]).unread == ["the permissions boundary of app, which is not in this code"]
    tf = APP.replace("Statement = [\n", "Statement = [\n      var.extra,\n", 2).replace(
        "Statement = [\n      var.extra,\n", "Statement = [\n", 0) + '\nvariable "extra" {}\n'
    c = only(shop(tf, work())[0])
    assert any(r.startswith("statement 1 of ") for r in c.unread)


# ---- timetables ----
Y = date(2026, 12, 25)


@pytest.mark.parametrize("text, day, runs", [
    ("cron(0 0 L * ? *)", date(2028, 2, 29), True), ("cron(0 0 L * ? *)", date(2028, 2, 28), False),
    ("cron(0 0 ? * 6L *)", Y, True), ("cron(0 0 ? * FRI#4 *)", Y, True), ("cron(0 0 ? * FRI#3 *)", Y, False),
    ("cron(0 0 25W * ? *)", Y, True), ("cron(0 0 ? * 2-6 2027)", Y, False), ("0 0 * * 7", date(2026, 12, 27), True),
    ("0 0 13 * 5", Y, True), ("0 0 13 * 5", date(2026, 12, 13), True), ("0 0 */5 * *", date(2026, 12, 26), True),
    ("TZ=Asia/Kolkata 0 0 1 4 *", date(2027, 4, 1), True), ("@yearly", date(2027, 1, 1), True),
    ("0 0 1 JAN,JUL *", date(2026, 7, 1), True)])
def test_reading_timetables(text, day, runs):
    assert schedules.runs_on(text)(day) is runs


@pytest.mark.parametrize("text", ["", "every day", "* * *", "cron(x)", "0 0 1 FOO *", "0 0 */0 * *"])
def test_what_is_no_timetable(text):
    assert schedules.runs_on(text) is None and schedules.missed(text, "2026-01-01T00:00:00Z", "2026-02-01T00:00:00Z") is None


# ---- memory ----
def test_history_keeps_and_guesses_the_days(shop, tmp_path):
    old = tmp_path / "h.gz"
    shop(APP, work(), history=old)
    app = f"arn:aws:iam::{ACCOUNT}:role/app"
    assert len(history.load(old).active[app]) == 13
    data = json.loads(gzip.open(old).read())
    older = copy.deepcopy(data)
    del older["active"], older["recorded"]
    with gzip.open(old, "wt") as fh:
        json.dump(older, fh)
    u = history.load(old)  # the file of an older version knows the first and the last day only
    assert u.active[app] == {"2026-08-01", "2026-11-29"} and u.recorded == u.events


# ---- the list of what is covered ----
def test_the_list_of_what_is_covered_is_backed_by_tests(capsys):
    from trimguard.cli import main
    here = Path(__file__).parent
    for cloud, rows in support.matrix().items():
        assert cloud in support.TITLES
        for r in rows:
            assert set(r) <= {"what", "how", "note", "test"} and r["how"] in support.HOW, r
            assert (r["how"] == "absent") != ("test" in r), r
            assert "test" not in r or (here / f"{r['test']}.py").exists(), r
    assert main(["--support"]) == 0 and "not looked at" in capsys.readouterr().out


def test_report_shows_the_scope(shop, tmp_path):
    from trimguard import pr, report
    result, _ = shop(APP.replace('name               = "app"', 'name               = "app"\n  permissions_boundary = "arn:x"'), work())
    data = report.data(result, result.root, "")
    assert data["changes"][0]["scope"]["active"] == {"app": 13} and data["support"]["aws"]
    assert "Not checked: the permissions boundary" in pr.body(result, result.root)
    assert ALL_DATA
