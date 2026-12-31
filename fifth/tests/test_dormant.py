"""Identities nobody uses, marks with an end date, and who to ask."""
import json
import os
import subprocess
from datetime import date, timedelta

import pytest
from conftest import ACCOUNT, allow, event, role

from trimguard import cli, marks, owners
from trimguard.iam import allows
from trimguard.refine import Settings
from trimguard.tfmodel import Project

BUSY = [event("busy", "s3", "GetObject", {"bucketName": "a", "key": "k"}, day=d) for d in range(0, 121, 10)]
TWO = role(allow("s3:*"), "busy") + role(allow("s3:*"), "idle")


def worn(name, **who):
    return {**event("x", "sts", "AssumeRole", {"roleArn": f"arn:aws:iam::{ACCOUNT}:role/{name}"}, day=60),
            "userIdentity": who or {"type": "AWSService", "invokedBy": "lambda.amazonaws.com"}}


def quarantined(result):
    return [c for c in result.changes if c.kind == "quarantine" and not c.blocked]


def test_only_the_unused_role_is_switched_off(shop, tmp_path):
    result, text = shop(TWO, BUSY, quarantine=True)
    assert [d["name"] for d in result.dormant] == ["idle"]
    [c] = quarantined(result)
    assert c.tier == "review" and text.count("Quarantine") == 0 and text.count("trimguard:quarantine") == 1
    again = tmp_path / "again"
    again.mkdir()
    (again / "main.tf").write_text(text)
    p = {x.name: x for x in Project(again, None, ACCOUNT).principals.values()}
    held = {n: [v for d in x.policies for s in d.statements for v in s.values] for n, x in p.items()}
    can = {n: allows(some, "s3:GetObject", "arn:aws:s3:::a/k") for n, some in held.items()}
    assert can == {"busy": True, "idle": False}


def test_nothing_is_switched_off_unasked(shop):
    result, text = shop(TWO, BUSY)
    assert result.dormant and not quarantined(result) and "quarantine" not in text


@pytest.mark.parametrize("why", ["worn", "short", "listed", "marked", "last accessed"])
def test_reasons_not_to_offer_a_quarantine(shop, why):
    idle = 'resource "aws_iam_role" "idle"'
    tf = TWO.replace(idle, "# trimguard:keep until 2999-01-01\n" + idle) if why == "marked" else TWO
    settings = {"listed": Settings(keep_principals=["id*"]), "short": Settings(min_days=200),
                "last accessed": Settings(last_accessed={f"arn:aws:iam::{ACCOUNT}:role/idle": {"s3"}})}.get(why)
    result, _ = shop(tf, BUSY + ([worn("idle")] if why == "worn" else []), settings=settings, quarantine=True)
    assert not quarantined(result)
    assert bool(result.dormant) is (why not in ("worn", "last accessed"))


LOOP = role(allow("s3:*"), "busy") + '''
locals { names = toset(["one", "two"]) }
resource "aws_iam_role" "many" {
  for_each           = local.names
  name               = each.key
  assume_role_policy = "{}"
}
resource "aws_iam_user" "u" {
  count = 2
  name  = "u${count.index}"
}
resource "aws_lambda_function" "f" {
  function_name = "f"
  role          = aws_iam_role.many["one"].arn
  filename      = "${path.module}/x.zip"
}
'''


def test_loops_are_switched_off_only_as_a_whole(shop, tmp_path):
    result, text = shop(LOOP, BUSY, quarantine=True)
    assert sorted(c.title for c in quarantined(result)) == [
        "Quarantine aws_iam_role.many[\"one\"] and 1 more", "Quarantine aws_iam_user.u[0] and 1 more"]
    assert "for_each = aws_iam_role.many" in text and "length(aws_iam_user.u)" in text
    result, _ = shop(LOOP, BUSY + [worn("two")], quarantine=True)
    assert len(quarantined(result)) == 1 and any("which is in use" in s.reason for s in result.skipped)


def test_the_history_remembers_who_took_on_a_role(shop, tmp_path):
    book = tmp_path / "h.gz"
    shop(TWO, [*BUSY, worn("idle")], history=book)
    assert not shop(TWO, BUSY, history=book)[0].dormant


def test_a_refused_quarantined_role_gets_everything_back(shop, tmp_path, capsys):
    _, plain = shop(TWO, BUSY)
    _, text = shop(TWO, BUSY, quarantine=True)
    code = tmp_path / "tf/main.tf"
    code.write_text(text)
    report = tmp_path / "r.json"
    report.write_text(json.dumps({"until": "2026-11-29T00:00:00Z", "changes": []}))
    refused = event("idle", "s3", "ListBuckets", day=125, errorCode="AccessDenied",
                    errorMessage="User is not authorized to perform: s3:ListAllMyBuckets with an explicit deny in an identity-based policy")
    for day, code_after in ((100, text), (125, None)):  # before and after the quarantine
        refused["eventTime"] = event("x", "s3", "x", day=day)["eventTime"]
        (tmp_path / "log.json").write_text(json.dumps({"Records": [refused]}))
        assert cli.main(["--restore", str(report), "--terraform", str(code.parent), "--logs", str(tmp_path / "log.json"),
                         "--out", str(tmp_path / "out"), "--account", ACCOUNT, "--apply"]) == 0
        assert code_after is None or code.read_text() == code_after
    assert code.read_text().split() == plain.split()


GCP = '''provider "google" { project = "p" }
resource "google_service_account" "a" {
  account_id = "a"
}
resource "google_project_iam_member" "a" {
  project = "p"
  role    = "roles/storage.objectAdmin"
  member  = google_service_account.a.member
}
'''


def gcp_log(path, *who, data=True):
    rows = []
    for w in who:
        for day in range(1, 30, 4):
            for month in (8, 9, 10, 11):
                rows.append({"logName": "projects/p/logs/cloudaudit.googleapis.com%2Fdata_access",
                             "timestamp": f"2026-{month:02}-{day:02}T00:00:00Z",
                             "protoPayload": {"serviceName": "storage.googleapis.com", "methodName": "storage.objects.get",
                                              "authenticationInfo": {"principalEmail": w}, "authorizationInfo": [
                                                  {"permission": "storage.objects.get", "granted": True}]}})
    path.write_text(json.dumps(rows))


@pytest.mark.parametrize("logged", [True, False])
def test_a_google_account_needs_logs_that_would_show_its_work(tmp_path, monkeypatch, logged):
    monkeypatch.chdir(tmp_path)
    config = 'resource "google_project_iam_audit_config" "all" {\n  project = "p"\n  service = "allServices"\n' + "".join(
        f'  audit_log_config {{ log_type = "{t}" }}\n' for t in ("ADMIN_READ", "DATA_READ", "DATA_WRITE")) + "}\n"
    (tmp_path / "tf").mkdir()
    (tmp_path / "tf/main.tf").write_text(GCP + (config if logged else ""))
    gcp_log(tmp_path / "log.json", "someone@x.com")
    assert cli.main(["--terraform", "tf", "--logs", "log.json", "--quarantine", "--apply"]) == 0
    assert ("disabled" in (tmp_path / "tf/main.tf").read_text()) is logged
    [d] = json.loads((tmp_path / "trimguard-out/report.json").read_text())["idle"]
    assert ("would not show" in d["hold"]) is not logged


def test_marks_end():
    today = date(2027, 3, 1)
    for text, n in (("# trimguard:keep", 1), ("trimguard:keep until 2027-03-01, asked by Ops", 1), ("trimguard:keep until 2027-02-28", 0),
                    ("trimguard:keep until 2027-02-28 trimguard:keep", 1), ("nothing", 0), ("trimguard:keep: given back", 1)):
        assert marks.active(text, today) == n, text
    with pytest.raises(ValueError):
        marks.active("trimguard:keep until next week", today)


@pytest.mark.parametrize("days,kept", [(1, True), (-1, False)])
def test_a_protected_statement_is_judged_again_after_its_day(shop, days, kept):
    until = date.today() + timedelta(days=days)
    tf = role("      # trimguard:keep until " + str(until) + "\n" + allow("ec2:TerminateInstances") + "\n" + allow("s3:*"), "busy")
    result, text = shop(tf, BUSY)
    assert ("ec2:TerminateInstances" in text) is kept
    assert any("protected until" in n for c in result.changes for n in c.notes) is not kept


def test_codeowners_follow_gitignore_rules(tmp_path):
    (tmp_path / "CODEOWNERS").write_text(
        "* @all\n*.tf @tf # note\n/infra/ @infra\ndocs/* @docs\napps/**/x.tf @deep\nfree.tf\nmy\\ dir/ @space\n")
    found = owners.rules(tmp_path)
    for file, who in (("a.txt", "@all"), ("x/y.tf", "@tf"),
                      ("infra/a/b.tf", "@infra"), ("docs/a.md", "@docs"), ("docs/a/b.md", "@all"),
                      ("apps/x.tf", "@deep"), ("apps/a/b/x.tf", "@deep"), ("x/free.tf", ""), ("my dir/a", "@space"),
                      ("x/infra/a.tf", "@tf")):
        assert owners.by_file(found, file) == who, file


def test_who_to_ask_comes_from_tag_then_codeowners_then_git(shop, tmp_path):
    def git(*a):
        subprocess.run(["git", "-c", "user.name=Kim Doe", "-c", "user.email=kim@example.com", *a],
                       cwd=tmp_path, check=True, capture_output=True)

    def ask(tf):
        result, _ = shop(tf, BUSY)
        git("add", "tf"), git("commit", "--allow-empty", "-m", "x")
        owners._tracked.cache_clear()
        owners.fill(result, tmp_path)
        return next(c.ask for c in result.changes)
    git("init")
    plain = role(allow("s3:*"), "busy")
    assert ask(plain).startswith("Kim Doe (") and "@" not in ask(plain)
    (tmp_path / "CODEOWNERS").write_text("tf/ @org/shop\n")
    assert ask(plain) == "@org/shop (CODEOWNERS)"
    assert ask(plain.replace('name               = "busy"', 'name = "busy"\n  tags = { Owner = "Payments" }')) == "Payments (tag)"


@pytest.mark.skipif(not os.environ.get("TRIMGUARD_TERRAFORM"), reason="needs Terraform and the AWS provider")
def test_terraform_plans_exactly_the_quarantine(shop, tmp_path, monkeypatch):
    provider = """provider "aws" {
  region                      = "us-east-1"
  access_key                  = "x"
  secret_key                  = "x"
  skip_credentials_validation = true
  skip_requesting_account_id  = true
  skip_metadata_api_check     = true
}
"""
    many = """
resource "aws_iam_user" "many" {
  count = 2
  name  = "u${count.index}"
}
"""
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tf").mkdir()
    (tmp_path / "tf/main.tf").write_text(provider + TWO + many)
    (tmp_path / "log.json").write_text(json.dumps({"Records": BUSY}))
    assert cli.main(["--terraform", "tf", "--logs", "log.json", "--quarantine", "--terraform-plan", "--apply"]) == 0
    code = (tmp_path / "tf/main.tf").read_text()
    assert code.count("trimguard:quarantine") == 2
    assert "count = length(aws_iam_user.many)" in code
