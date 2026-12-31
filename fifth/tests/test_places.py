"""The same code used in several places, young permissions, and the last look at the whole result."""
import json
import os
import subprocess
from datetime import date
from pathlib import Path

import pytest
from conftest import ACCOUNT, ALL_DATA, allow, event, gcp_event, role

from trimguard import cli, engine, envs, start
from trimguard.engine import Inputs
from trimguard.tfmodel import plain, several

OTHER = "444455556666"
ACTIONS = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
BODY = role(allow(ACTIONS))
NAMED = 'variable "env" {}\n' + BODY.replace('name               = "app"', 'name               = "app-${var.env}"')
BUCKET = 'resource "aws_s3_bucket" "d" {\n  bucket = "data-${var.env}"\n}\n'
FILES = {"dev.tfvars": 'env = "dev"\n', "envs/prod.tfvars": 'env = "prod"\n'}


def use(name, action="GetObject", account=ACCOUNT, bucket="b", days=range(0, 121, 5)):
    rows = [event(name, "s3", action, {"bucketName": bucket, "key": "k"}, day=d) for d in days]
    return json.loads(json.dumps(rows).replace(ACCOUNT, account))


def kept(change) -> set:
    return {a for s in change.after for a in s.actions}


def only(result):
    [c] = [c for c in result.changes if c.kind == "edit"]
    return c


@pytest.mark.parametrize("given", [True, False])
def test_use_in_another_account_counts(shop, given):
    result, _ = shop(BODY, use("app") + use("app", "PutObject", OTHER, days=range(0, 121, 40)))
    c = only(result)
    assert not c.blocked and kept(c) == {"s3:GetObject", "s3:PutObject"}
    assert any(n.startswith(OTHER) for n in result.notes)


def test_somebody_elses_role_in_another_account_does_not_count(shop):
    result, _ = shop(BODY, use("app") + use("stranger", "PutObject", OTHER))
    assert kept(only(result)) == {"s3:GetObject"} and not any(OTHER in n for n in result.notes)


def test_every_variable_file_is_a_place(shop):
    events = use("app-dev", bucket="data-dev") + use("app-prod", "PutObject", OTHER, "data-prod")
    result, text = shop(NAMED + BUCKET, events, files=FILES)
    c = only(result)
    assert c.tier == "verified" and kept(c) == {"s3:GetObject", "s3:PutObject"}
    assert '"${aws_s3_bucket.d.arn}/*"' in text and "data-dev" not in text
    after = sorted(s.resources[0] for _, new in c.pairs for s in new)
    assert after == ["arn:aws:s3:::data-dev/*", "arn:aws:s3:::data-prod/*"]
    assert c.title == "aws_iam_role_policy.app" and len({f["title"] for f in result.findings}) == len(result.findings)


def test_a_default_is_a_place_when_the_logs_know_it(shop):
    tf = NAMED.replace('variable "env" {}', 'variable "env" {\n  default = "dev"\n}')
    result, _ = shop(tf, use("app-dev") + use("app-prod", "PutObject"), files={"prod.tfvars": 'env = "prod"\n'})
    assert kept(only(result)) == {"s3:GetObject", "s3:PutObject"}


@pytest.mark.parametrize("files, tf, name", [
    (FILES, NAMED, "app-dev"),
    # The same names cannot exist twice in one account, so these are two accounts and only one is in the logs.
    ({"dev.tfvars": "size = 1\n", "prod.tfvars": "size = 2\n"}, 'variable "size" {}\n' + BODY, "app")])
def test_a_place_without_logs_needs_a_person(shop, files, tf, name):
    c = only(shop(tf, use(name), files=files)[0])
    assert c.tier == "review" and any("prod" in r and "nothing from there" in r for r in c.review)


def test_one_file_with_the_only_values_is_no_doubt(shop):
    assert only(shop(NAMED, use("app-prod"), files={"prod.tfvars": 'env = "prod"\n'})[0]).tier == "verified"


def test_workspaces(shop):
    tf = BODY.replace('name               = "app"', 'name               = "app-${terraform.workspace}"')
    result, _ = shop(tf, use("app-dev") + use("app-prod", "PutObject"), workspaces=["dev", "prod"])
    assert kept(only(result)) == {"s3:GetObject", "s3:PutObject"}
    assert not [c for c in shop(tf, use("app-dev"))[0].changes if c.kind == "edit"]  # nobody said which there are


def test_an_attached_policy_is_judged_by_all_places(shop):
    tf = NAMED + """
resource "aws_iam_role_policy_attachment" "m" {
  role       = aws_iam_role.app.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonS3FullAccess"
}
"""
    result, text = shop(tf, use("app-dev") + use("app-prod", "PutObject"), files=FILES)
    [c] = [c for c in result.changes if c.kind == "replace-managed"]
    assert not c.blocked and {"s3:GetObject", "s3:PutObject"} <= kept(c) and "least-privilege-AmazonS3FullAccess" in text


def test_an_attached_policy_nobody_uses_is_taken_away(shop):
    extra = """
resource "aws_iam_role_policy_attachment" "m" {
  role       = aws_iam_role.app.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonSQSFullAccess"
}
"""
    result, text = shop(BODY + extra, use("app"))
    [c] = [c for c in result.changes if "SQS" in c.title]
    assert c.kind == "delete" and not c.blocked and "attachment" not in text
    result, text = shop(BODY + extra + 'output "x" {\n  value = aws_iam_role_policy_attachment.m.id\n}\n', use("app"))
    [c] = [c for c in result.changes if "SQS" in c.title]
    assert "other code refers to it" in c.blocked and "attachment" in text


def test_a_role_of_one_account_is_not_a_route_in_another(shop):
    tf = BODY.replace(json.dumps(ACTIONS), '["iam:PassRole", "lambda:*"]').replace('"app"', '"app-${var.env}"', 1) + "\n"
    tf = 'variable "env" {}\n' + tf.replace('resource "aws_iam_role" "app-${var.env}"', 'resource "aws_iam_role" "app"')
    tf = tf.replace('name               = "app"', 'name               = "app-${var.env}"')
    result, _ = shop(tf, use("app-dev") + use("app-prod", account=OTHER), files=FILES)
    assert not [p for p in result.paths_before if "dev" in p["start"] and "prod" in p["goal"]]


@pytest.mark.parametrize("where", ["project", "file"])
def test_google_projects(tmp_path, where):
    tf = """variable "p" {
  default = "shop-dev"
}
provider "google" {
  project = var.p
}
resource "google_service_account" "a" {
  account_id = "app"
}
resource "google_project_iam_member" "a" {
  project = var.p
  role    = "roles/editor"
  member  = google_service_account.a.member
}
"""
    (tmp_path / "tf").mkdir()
    (tmp_path / "tf/main.tf").write_text(tf)
    if where == "file":
        (tmp_path / "tf/prod.tfvars").write_text('p = "shop-prod"\n')
    rows = [gcp_event("app", "compute.instances.create", day=d, project="shop-dev") for d in range(0, 121, 10)]
    rows += [gcp_event("app", "compute.instances.delete", day=d, project="shop-prod") for d in range(0, 121, 20)]
    (tmp_path / "log.json").write_text(json.dumps(rows))
    result = engine.run(Inputs(terraform=tmp_path / "tf", gcp_logs=tmp_path / "log.json"))
    assert result.changes, result.skipped
    [c] = result.changes
    assert not c.blocked, c.blocked
    assert {"compute.instances.create", "compute.instances.delete"} <= {d.action for d in c.decisions if d.verdict == "used"}


def test_variable_files_that_are_not_places(tmp_path):
    (tmp_path / "main.tf").write_text('variable "a" {}\n')
    for name, text in {"terraform.tfvars": "a = 1", "x.auto.tfvars": "a = 1", "other.tfvars": "b = 1",
                       "live/prod/terraform.tfvars": "a = 2",
                       "test.tfvars.json": '{"a": 3}', ".hidden/z.tfvars": "a = 1", "module/main.tf": "",
                       "module/m.tfvars": "a = 1"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text + "\n")
    assert [e.label for e in envs.places(tmp_path)] == ["test", "live/prod"]
    assert plain("(a, b).module.x.y.z") == "module.x.y.z" and plain("(a)") == "" and several(["(a).x.y", "x.y", "x.z"]) == "x.y and 1 more"


# ---- how old a permission is --------------------------------------------------------------------
def commit(folder, day, **files):
    for name, text in files.items():
        (folder / name.replace("__", ".")).write_text(text)
    when = f"{day}T00:00:00Z"
    for a in (["init", "-q"], ["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
        subprocess.run(["git", *a], cwd=folder, check=True, env={**os.environ, "GIT_COMMITTER_DATE": when, "GIT_AUTHOR_DATE": when})


@pytest.fixture
def repo(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "infra").mkdir()
    ends = [event("other", "sts", "GetCallerIdentity", day=d) for d in range(0, 121, 10)]
    (tmp_path / "log.json").write_text(json.dumps({"Records": use("app") + ends}))
    (tmp_path / "trail.json").write_text(json.dumps(ALL_DATA))

    def go(*more):
        assert cli.main(["--terraform", "infra", "--logs", "log.json", "--trail", "trail.json", *more]) == 0
        return json.loads(Path("trimguard-out/report.json").read_text())
    return go


def test_a_permission_added_last_week_is_not_called_unused(repo, tmp_path):
    commit(tmp_path / "infra", "2026-07-01", main__tf=role(allow(ACTIONS[:2])))
    commit(tmp_path / "infra", "2026-11-20", main__tf=role(allow(ACTIONS)) + role(allow("s3:GetObject"), "fresh"))
    data = repo()
    [c] = data["changes"]
    assert c["tier"] == "review" and any(r.startswith("s3:DeleteObject was added") for r in c["review"]), c["review"]
    assert "added to the code" in data["idle"][0]["hold"]


def test_old_code_and_young_repositories_raise_no_doubt(repo, tmp_path):
    commit(tmp_path / "infra", "2026-07-01", main__tf=role(allow(ACTIONS)))
    commit(tmp_path / "infra", "2026-11-20", other__tf="# moved\n")
    assert repo()["changes"][0]["tier"] == "verified"
    subprocess.run(["rm", "-r", "infra/.git"], cwd=tmp_path, check=True)
    commit(tmp_path / "infra", "2026-11-20", main__tf=role(allow(ACTIONS)))
    assert repo()["changes"][0]["tier"] == "verified"  # the repository began after the logs, which says nothing


def test_a_shallow_copy_says_so(repo, tmp_path):
    commit(tmp_path / "infra", "2026-07-01", main__tf=role(allow(ACTIONS)))
    commit(tmp_path / "infra", "2026-11-20", other__tf="# x\n")
    (tmp_path / "infra").rename(tmp_path / "full")
    subprocess.run(["git", "clone", "-q", "--depth", "1", (tmp_path / "full").as_uri(), "infra"], cwd=tmp_path, check=True)
    assert any("fetch-depth: 0" in n for n in repo()["notes"])


def test_the_log_shows_when_a_role_was_made(shop):
    made = event("other", "iam", "CreateRole", {"roleName": "app"}, day=100)
    c = only(shop(BODY, [made, *use("app", days=range(100, 121))])[0])
    assert any("app was made on 2026-11-09" in r for r in c.review)
    old = event("other", "iam", "CreateRole", {"roleName": "app"}, day=2)
    assert not any("was made" in r for r in only(shop(BODY, [old, *use("app")])[0]).review)


def test_a_kubernetes_verb_added_last_week(tmp_path, monkeypatch):
    from trimguard.k8s import newer
    old = [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}, {"apiGroups": ["apps"], "resources": ["*"], "verbs": ["*"]}]
    new = [{"apiGroups": ["", "apps"], "resources": ["pods"], "verbs": ["get", "delete"]}, {"apiGroups": ["batch"], "resources": ["*"],
                                                                                          "verbs": ["*"]}]
    assert newer(old, new) == {"delete pods", 'everything else under "*"'}


# ---- the last look ------------------------------------------------------------------------------
def test_nothing_is_offered_when_the_whole_would_allow_more(shop, monkeypatch):
    real = engine.apply_edits
    calls = []

    def sloppy(texts, edits):
        out = real(texts, edits)
        calls.append(1)
        return {f: t.replace('"s3:GetObject"', '"s3:*"') for f, t in out.items()} if len(calls) > 1 else out
    monkeypatch.setattr(engine, "apply_edits", sloppy)
    c = only(shop(BODY, use("app"))[0])
    assert c.blocked.startswith("the chosen changes do not hold up as a whole")


def test_a_gain_is_named(tmp_path):
    from trimguard.guard import widened
    from trimguard.tfmodel import Project
    sides = []
    for name, actions in (("a", "s3:GetObject"), ("b", ["s3:GetObject", "s3:PutObject"])):
        (tmp_path / name).mkdir()
        (tmp_path / name / "main.tf").write_text(role(allow(actions)))
        sides.append(Project(tmp_path / name))
    assert "s3:PutObject" in widened(*sides, None, None, ("aws",))[0] and not widened(*reversed(sides), None, None, ("aws",))


def test_old_logs_are_said_on_the_screen():
    assert start.stale("2026-11-29T00:00:00Z", date(2026, 12, 28)) == 29
    assert not start.stale("2026-11-29T00:00:00Z", date(2026, 12, 5)) and not start.stale("")




def test_the_guard_looks_at_every_place(tmp_path):
    from trimguard.guard import run
    for name, action in (("old", "s3:GetObject"), ("new", "s3:*")):
        (tmp_path / name).mkdir()
        (tmp_path / name / "main.tf").write_text('variable "act" {}\n' + NAMED.replace(json.dumps(ACTIONS), "var.act"))
        for env, act in (("dev", "s3:GetObject"), ("prod", action)):
            (tmp_path / name / f"{env}.tfvars").write_text(f'env = "{env}"\nact = "{act}"\n')
    found = run(Inputs(terraform=tmp_path / "new"), str(tmp_path / "old"), given=[tmp_path / "new"])
    titles = [g.title for g in found.gains if g.kind == "access"]
    assert len(titles) == 1 and titles[0].startswith("app-prod may do s3:DeleteAccessGrant")


def test_a_refusal_in_one_place_gives_the_permission_back(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    (tmp_path / "tf").mkdir()
    code = tmp_path / "tf/main.tf"
    code.write_text(NAMED)
    for env in ("dev", "prod"):
        (tmp_path / f"tf/{env}.tfvars").write_text(f'env = "{env}"\n')
    (tmp_path / "trail.json").write_text(json.dumps(ALL_DATA))
    ends = [event("other", "sts", "GetCallerIdentity", day=d) for d in range(0, 121, 10)]
    (tmp_path / "log.json").write_text(json.dumps({"Records": use("app-dev") + use("app-prod", account=OTHER) + ends}))
    assert cli.main(["--terraform", "tf", "--logs", "log.json", "--trail", "trail.json", "--apply"]) == 0
    assert "PutObject" not in code.read_text()
    no = "User is not authorized to perform: s3:PutObject because no identity-based policy allows the s3:PutObject action"
    late = {**use("app-prod", "PutObject", OTHER, days=[125])[0], "errorCode": "AccessDenied", "errorMessage": no}
    (tmp_path / "log.json").write_text(json.dumps({"Records": use("app-dev") + use("app-prod", account=OTHER) + [late]}))
    assert cli.main(["--restore", "trimguard-out", "--terraform", "tf", "--logs", "log.json", "--out", "back", "--apply"]) == 0
    assert "PutObject" in code.read_text() and "DeleteObject" not in code.read_text()
