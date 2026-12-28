"""--guard: what a change to the code adds, found without logs."""
import json
import subprocess
from datetime import date, timedelta

import pytest
from conftest import ACCOUNT, allow, role

from trimguard import cli, guard
from trimguard.engine import Inputs
from trimguard.guard import run
from trimguard.refine import Settings

pytestmark = pytest.mark.usefixtures("shop")  # skips without opa
S3 = '"arn:aws:s3:::a/*"'
SA = '''resource "google_service_account" "a" { account_id = "a" }
resource "google_storage_bucket" "b" {
  name = "b"
  project = "p"
  uniform_bucket_level_access = true
  public_access_prevention = "enforced"
}
'''


def member(name, kind="project", more='project = "p"', who="google_service_account.a.member", inside=""):
    return f'resource "google_{kind}_iam_member" "x" {{\n  {more}\n  role = "{name}"\n  member = {who}\n{inside}}}\n'


BUCKET = 'bucket = google_storage_bucket.b.name'
AZ = 'resource "azurerm_user_assigned_identity" "a" {\n  name = "a"\n  resource_group_name = "g"\n  location = "x"\n}\n'
SUB = "/subscriptions/11111111-1111-1111-1111-111111111111"


def assigned(name, scope=SUB):
    return AZ + ('resource "azurerm_role_assignment" "a" {\n  scope = "%s"\n  role_definition_name = "%s"\n'
                 '  principal_id = azurerm_user_assigned_identity.a.principal_id\n}\n' % (scope, name))


def trusted(principal, condition=""):
    old = 'Principal = { Service = "lambda.amazonaws.com" }'
    return role(allow("s3:GetObject", S3)).replace(old, f"Principal = {principal}{condition}")


def queue(principal, action="sqs:SendMessage", more=""):
    return '''resource "aws_sqs_queue" "q" { name = "q" }
resource "aws_sqs_queue_policy" "q" {
  queue_url = aws_sqs_queue.q.id
  policy = jsonencode({ Statement = [{ Effect = "Allow", Principal = %s, Action = "%s", Resource = aws_sqs_queue.q.arn%s }] })
}
''' % (principal, action, more)


@pytest.fixture
def compare(tmp_path):
    def go(old, new, name="main.tf", log=None, **settings):
        for side, text in (("old", old), ("new", new)):
            (tmp_path / side).mkdir(exist_ok=True)
            (tmp_path / side / name).write_text(text)
        where = {"manifests": tmp_path / "new"} if name.endswith("yaml") else {"terraform": tmp_path / "new"}
        return run(Inputs(**where, cloudtrail=log, account=ACCOUNT, gcp_project="p", settings=Settings(**settings)), str(tmp_path / "old"))
    return go


GET, PUT = allow("s3:GetObject", S3), allow(["s3:GetObject", "s3:PutObject"], S3)
NOT = '{ Effect = "Deny", Action = "s3:DeleteBucket", Resource = "*" }'
TLS = 'Condition = { Bool = { "aws:SecureTransport" = "true" } }'
WHEN = '  condition {\n    title = "t"\n    expression = "x"\n  }\n'
OTHER = '{ AWS = "arn:aws:iam::999999999999:root" }'
IF = ', Condition = { StringEquals = { "aws:SourceAccount" = "1" } }'
SAME = [
    (role(PUT), role(GET)),  # less
    (role(allow("s3:*", S3)), role(allow(["s3:Get*", "s3:DeleteObject"], '"arn:aws:s3:::a/x"'))),
    (role(GET + allow("s3:PutObject", S3)), role(PUT)),  # written differently
    (role(allow("*")), ""),
    (trusted('"*"'), trusted('"*"', IF)),
    (queue('"*"'), queue(f'{{ AWS = "arn:aws:iam::{ACCOUNT}:root" }}')),
    (SA + member("roles/editor"), SA + member("roles/viewer")),
    (SA + member("roles/storage.objectAdmin"), SA + member("roles/storage.objectViewer", "storage_bucket", BUCKET)),
    (assigned("Contributor"), assigned("Reader")),
    (assigned("Reader"), assigned("Reader", SUB + "/resourceGroups/g")),
]


@pytest.mark.parametrize("old,new", SAME)
def test_less_or_the_same_is_no_news(compare, old, new):
    found = compare(old, new)
    assert not [g.text() for g in found.gains if g.kind != "setting"]


MORE = [
    # (old, new, how serious, what the text must say)
    (role(GET), role(PUT), "look", "s3:PutObject"),
    (role(GET), role(allow("s3:GetObject")), "look", "everything"),
    (role(GET), role(allow("*")), "stop", "every action"),
    (role(GET), role(allow(["s3:GetObject", "iam:CreateAccessKey"])), "stop", "iam:CreateAccessKey"),
    (role(allow("s3:GetObject", S3, TLS)), role(GET), "look", "s3:GetObject"),
    (role(GET), role(GET) + role(GET, "second"), "look", "second"),
    (role(allow("s3:*") + NOT), role(allow("s3:*")), "stop", "s3:DeleteBucket"),
    (trusted(OTHER, IF), trusted(OTHER), "stop", "999999999999"),
    (role(GET), trusted('{ AWS = "*" }'), "stop", "Anybody may act as app"),
    (queue('{ Service = "sns.amazonaws.com" }'), queue('"*"'), "stop", "everybody"),
    (queue('"*"'), queue('"*"', "sqs:*"), "stop", "sqs:"),
    (SA + member("roles/viewer"), SA + member("roles/editor"), "stop", "roles/editor"),
    (SA + member("roles/storage.objectViewer", "storage_bucket", BUCKET), SA + member("roles/storage.objectViewer"), "look", "project:p"),
    (SA + member("roles/storage.objectViewer"), SA + member("roles/storage.objectViewer", who='"allUsers"'), "stop", "everybody"),
    (SA + member("roles/viewer", inside=WHEN), SA + member("roles/viewer"), "stop", "roles/viewer"),
    (assigned("Reader"), assigned("Owner"), "stop", "Owner"),
    (assigned("Reader", SUB + "/resourceGroups/g"), assigned("Reader"), "look", "Reader"),
    (assigned("Reader", SUB + "/resourceGroups/g"), assigned("Reader", SUB + "/resourceGroups/g2"), "look", "g2"),
]


@pytest.mark.parametrize("old,new,level,says", MORE)
def test_more_access_is_found(compare, old, new, level, says):
    found = compare(old, new)
    hits = [g for g in found.gains if g.kind in ("access", "trust") and says in g.title]
    assert hits, [g.text() for g in found.gains]
    assert min(hits, key=lambda g: g.level != "stop").level == level


def test_a_loop_is_compared_item_by_item(compare):
    """a may use one bucket and b the other. That is not a reason to let a use both."""
    tf = '''resource "google_storage_bucket_iam_member" "x" {
  for_each = { %s }
  bucket = each.key
  role = "roles/storage.objectViewer"
  member = each.value
}
'''
    found = compare(tf % 'one = "user:a@x.com", two = "user:b@x.com"', tf % 'one = "user:a@x.com", two = "user:a@x.com"')
    assert [g.who for g in found.gains if g.kind == "access"] == [["a"]]


def test_an_unread_policy_is_said_and_never_passed(compare):
    tf = 'variable "x" {}\n' + role(GET)
    unknown = tf.replace('"s3:GetObject"', "var.x")
    assert any(g.kind == "unclear" for g in compare(tf, unknown).gains)
    outside = tf + 'resource "aws_iam_role_policy_attachment" "o" {\n  role = aws_iam_role.app.name\n' \
        '  policy_arn = "arn:aws:iam::1:policy/else"\n}\n'
    assert any("not in this code" in g.detail for g in compare(tf, outside).gains)
    assert not compare(outside, outside).gains


def test_routes_and_settings_are_new_only_once(compare):
    other = 'resource "aws_security_group" "s" {\n  ingress {\n    from_port = 22\n    to_port = 22\n' \
        '    protocol = "tcp"\n    cidr_blocks = ["0.0.0.0/0"]\n  }\n}\n'
    found = compare(role(GET), role(allow(["iam:AttachRolePolicy"])) + other)
    assert any(g.kind == "route" and "administrator" in g.title for g in found.stops)
    assert any(g.kind == "setting" and g.level == "stop" for g in found.gains)
    assert not compare(role(allow("*")) + other, role(allow("*")) + other).gains


K8S = '''apiVersion: rbac.authorization.k8s.io/v1
kind: Role
metadata: {name: r, namespace: shop}
rules:
- apiGroups: [""]
  resources: [%s]
  verbs: [%s]
---
apiVersion: rbac.authorization.k8s.io/v1
kind: %s
metadata: {name: b, namespace: shop}
subjects: [{kind: ServiceAccount, name: web, namespace: shop}]
roleRef: {apiGroup: rbac.authorization.k8s.io, kind: %s, name: %s}
'''


@pytest.mark.parametrize("new,level,says", [
    (("pods", "get", "RoleBinding", "Role", "r"), None, ""),
    (("pods", "get, delete", "RoleBinding", "Role", "r"), "look", "delete pods in shop"),
    (("secrets", '"*"', "RoleBinding", "Role", "r"), "stop", "secrets"),
    (("pods", "get", "ClusterRoleBinding", "ClusterRole", "cluster-admin"), "stop", "whole cluster"),
    (("pods", "get", "ClusterRoleBinding", "ClusterRole", "edit"), "stop", "role edit"),
])
def test_kubernetes(compare, new, level, says):
    found = compare(K8S % ("pods", "get, list", "RoleBinding", "Role", "r"), K8S % new, "all.yaml")
    hits = [g.level for g in found.gains if g.kind == "access" and says in g.title]
    assert min(hits, default=None, key=lambda x: x != "stop") == level


def test_the_logs_say_whether_somebody_asked(compare, tmp_path):
    from conftest import event
    log = tmp_path / "log.json"
    log.write_text(json.dumps({"Records": [event("app", "s3", "PutObject", {"bucketName": "a", "key": "k"}, errorCode="AccessDenied")]}))
    says = {g.names[0]: g.evidence for g in compare(role(GET), role(PUT + allow("sqs:SendMessage")), log=log).gains if g.names}
    assert "being refused" in says["s3:PutObject"] and "no refused call" in says["sqs:SendMessage"]


def test_an_accepted_risk_ends_on_its_day(compare):
    def go(until):
        return compare(role(GET), role(allow("*")), accept=[{"what": "app may do every action", "until": until, "why": "launch"}])
    tomorrow, yesterday = (date.today() + timedelta(days=d) for d in (1, -1))
    assert not any("every action" in g.title for g in go(str(tomorrow)).stops)
    late = go(yesterday)
    assert any("every action" in g.title for g in late.stops) and "ended on" in late.notes[0]
    with pytest.raises(ValueError, match="not a date"):
        go("soon")


def test_against_a_branch_and_only_what_this_branch_changed(tmp_path, monkeypatch, capsys):
    def git(*a):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", *a], cwd=tmp_path, check=True, capture_output=True)
    main = tmp_path / "infra/main.tf"
    main.parent.mkdir()
    git("init", "-b", "main")
    main.write_text(role(PUT))
    git("add", "."), git("commit", "-m", "1"), git("checkout", "-b", "work")
    main.write_text(role(PUT) + role(allow("*"), "new"))
    git("commit", "-am", "2"), git("checkout", "main")
    main.write_text(role(GET))  # somebody cleans up meanwhile
    git("commit", "-am", "3"), git("checkout", "work")
    monkeypatch.chdir(tmp_path)
    assert cli.main(["infra", "--guard", "main", "--fail-on-findings"]) == 3
    said = capsys.readouterr().out
    assert "new may do every action" in said and "PutObject" not in said
    assert "infra/main.tf:" in (tmp_path / "trimguard-out/guard.md").read_text()
    assert cli.main(["infra", "--guard", "work", "--fail-on-findings"]) == 0
    for wrong in ("nowhere", "--upload-pack=x"):
        assert cli.main(["infra", f"--guard={wrong}"]) == 1
    assert cli.main(["infra", "--guard", "main", "--apply"]) == 2


def test_a_whole_service_is_named_once():
    from trimguard.catalog import all_actions
    lambdas = [a for a in all_actions() if a.startswith("lambda:")]
    assert guard._short([*lambdas, "iam:PassRole", "s3:GetObject"]) == "iam:PassRole, lambda:*, s3:GetObject"
    assert "lambda:*" not in guard._short(lambdas[1:]) and guard._short(["storage.objects.get"]) == "storage.objects.get"
