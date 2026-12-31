"""Decisions people made, the receipt of a run, and the live account beside the code."""
import json
import shutil
import subprocess

import pytest
import yaml
from conftest import ACCOUNT, ALL_DATA, allow, event, gcp_event, role
from test_doubt import ACTIONS, APP, READ, STEADY, asks, only, work
from test_gcp import PROJECT, account
from test_k8s import call, manifest

from trimguard import decisions
from trimguard.cli import main
from trimguard.engine import Inputs, run

MANAGED = f'''
resource "aws_iam_policy" "p" {{
  name   = "p"
  policy = jsonencode({{ Statement = [{{ Effect = "Allow", Action = {json.dumps(ACTIONS)}, Resource = "*" }}] }})
}}
resource "aws_iam_role_policy_attachment" "a" {{
  role       = aws_iam_role.app.name
  policy_arn = aws_iam_policy.p.arn
}}
''' + role(allow(["sts:GetCallerIdentity"]))


# ---- decisions ----
def test_a_rejected_change_stays_away_until_the_logs_are_newer(shop):
    result, _ = shop(APP, work(), decide={"rejected": {"1"}}, why="the auditors need it", by="Asha")
    c = only(result)
    assert not c.chosen and "rejected by Asha" in c.blocked and "auditors" in c.blocked and not result.files
    assert "2027-02-27" in c.blocked  # 90 days after the logs ended
    assert not shop(APP, work())[0].files
    c = only(shop(APP, work(days=range(0, 220, 10)), days=220)[0])
    asks(c, "The logs are newer now, so decide again")


def test_a_rejected_change_comes_back_when_the_policy_changes_or_on_its_day(shop, tmp_path):
    shop(APP, work(), decide={"rejected": {"app"}}, why="x", until="2026-12-10")
    assert "2026-12-10" in only(shop(APP, work())[0]).blocked
    asks(only(shop(APP, work(days=range(0, 140, 10)), days=140)[0]), "decide again")
    wider = role(allow([*ACTIONS, "ec2:CreateVpc"]))
    asks(only(shop(wider, work())[0]), "the policy has changed since")


def test_an_approval_is_for_one_exact_change(shop):
    shop(APP, work(), decide={"approved": {"1"}}, why="checked with the team", by="Asha")
    c = only(shop(APP, work())[0])
    assert c.ruling["by"] == "Asha" and any("exact change was approved by Asha" in n for n in c.notes)
    c = only(shop(APP, work() + work(name="RunInstances"))[0])
    asks(c, "another form of this change was approved")
    assert not c.ruling


def test_the_file_of_decisions_is_checked(shop, tmp_path):
    (tmp_path / "tf").mkdir()
    (tmp_path / "tf" / decisions.FILE).write_text("- {policy: x, decision: maybe}\n")
    with pytest.raises(ValueError, match="an entry it does not know"):
        shop(APP, work())
    with pytest.raises(ValueError, match="not a date"):
        (tmp_path / "tf" / decisions.FILE).unlink()
        shop(APP, work(), decide={"rejected": {"1"}}, why="x", until="soon")


def test_what_was_given_back_long_ago_is_brought_up(shop):
    mark = "      # trimguard:keep: given back on 2026-08-02 after the call was refused\n"
    tf = role(mark + allow(["ec2:RunInstances"]) + "\n" + allow(ACTIONS[:2]))
    result, _ = shop(tf, work())
    assert "ec2:RunInstances" in str(result.files) and any("given back on 2026-08-02" in n for n in result.notes)
    assert not [n for n in shop(tf.replace("2026-08-02", "2026-11-02"), work())[0].notes if "given back" in n]


# ---- the receipt ----
@pytest.fixture
def folder(tmp_path):
    (tmp_path / "main.tf").write_text(APP)
    ends = [event("other", "sts", "GetCallerIdentity", day=d) for d in STEADY]
    (tmp_path / "log.json").write_text(json.dumps({"Records": work() + ends}))
    (tmp_path / "trail.json").write_text(json.dumps(ALL_DATA))
    return tmp_path


def go(folder, *more):
    return main([str(folder), "--out", str(folder / "out"), *more])


def check(folder, *more):
    return main([str(folder), "--check-receipt", str(folder / "out"), *more])


def test_a_receipt_follows_the_code(folder, capsys):
    assert go(folder) == 0 and check(folder) == 0
    assert "Nothing of this run has been written" in capsys.readouterr().out
    r = json.loads((folder / "out" / "receipt.json").read_text())
    [c] = r["changes"]
    assert c["decision"] == {"decision": "pending"} and c["evidence"]["active"] == {"app": 13} and c["proof"]["allows nothing new"]
    assert r["made_from"]["logs"]["files"] == 1 and set(r["made_from"]) == {"code", "logs", "trail"} and str(folder) not in str(r)
    assert go(folder, "--apply") == 0
    out = capsys.readouterr()
    assert check(folder) == 0 and "exactly the result" in capsys.readouterr().out, out
    tf = folder / "main.tf"
    tf.write_text(tf.read_text() + "\n# edited\n")
    assert check(folder) == 1 and "not what was judged: main.tf" in capsys.readouterr().out
    (folder / "out" / "report.json").write_text("{}")
    assert check(folder) == 1 and "Changed since the run: report.json" in capsys.readouterr().out


def test_the_same_input_gives_the_same_receipt(folder):
    go(folder)
    first = (folder / "out" / "receipt.json").read_bytes()
    go(folder)
    assert first == (folder / "out" / "receipt.json").read_bytes()


@pytest.mark.skipif(not shutil.which("ssh-keygen"), reason="needs ssh-keygen")
def test_a_signature(folder, capsys, tmp_path_factory):
    keys = tmp_path_factory.mktemp("keys")
    for n in "ab":
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-f", str(keys / n)], check=True)
        (keys / f"{n}.list").write_text(f"{n}@example.org {(keys / f'{n}.pub').read_text()}")
    assert go(folder, "--sign", str(keys / "a")) == 0
    assert check(folder, "--signers", str(keys / "a.list")) == 0 and "Signed by a@example.org" in capsys.readouterr().out
    assert check(folder) == 0 and "Whose key that is was not checked" in capsys.readouterr().out
    assert check(folder, "--signers", str(keys / "b.list")) == 1
    slip = folder / "out" / "receipt.json"
    slip.write_text(slip.read_text().replace('"pending"', '"approved"'))
    assert check(folder, "--signers", str(keys / "a.list")) == 1 and "signature is not good" in capsys.readouterr().out
    assert go(folder) == 0 and not (folder / "out" / "receipt.json.sig").exists()  # an old signature is not left behind


def test_the_command_line(folder, capsys):
    assert go(folder, "--reject", "1") == 2 and "needs --why" in capsys.readouterr().err
    assert go(folder, "--reject", "1", "--why", "yearly audit", "--by", "Asha") == 0
    [row] = yaml.safe_load((folder / decisions.FILE).read_text())
    assert row["decision"] == "rejected" and row["why"] == "yearly audit" and str(row["evidence_until"]) == "2026-11-29"
    [c] = json.loads((folder / "out" / "receipt.json").read_text())["changes"]
    assert c["decision"]["by"] == "Asha"
    assert go(folder, "--verified-only", "--apply") == 0 and (folder / "main.tf").read_text() == APP


# ---- the live account ----
def export(inline=None, attached=(), more=(), policies=(), boundary=None, acct=ACCOUNT):
    """What `aws iam get-account-authorization-details` prints."""
    arn = f"arn:aws:iam::{acct}:"
    app = {"RoleName": "app", "Arn": f"{arn}role/app", "AttachedManagedPolicies": [{"PolicyArn": f"{arn}policy/{p}"} for p in attached],
           "RolePolicyList": [{"PolicyName": n, "PolicyDocument": {"Statement": s}} for n, s in (inline or {}).items()]}
    if boundary:
        app["PermissionsBoundary"] = {"PermissionsBoundaryType": "Policy", "PermissionsBoundaryArn": boundary}
    others = [{"RoleName": n, "Arn": f"{arn}role/{n}", "RolePolicyList": [], "AttachedManagedPolicies": [{"PolicyArn": f"{arn}policy/{p}"}]}
              for n, p in more]
    return {"RoleDetailList": [app, *others], "UserDetailList": [], "GroupDetailList": [], "Policies": [
        {"PolicyName": n, "Arn": f"{arn}policy/{n}", "PolicyVersionList": [{"IsDefaultVersion": True, "Document": {"Statement": s}}]}
        for n, s in policies]}


ALL = [{"Effect": "Allow", "Action": ACTIONS, "Resource": "*"}]


@pytest.fixture
def live(shop, tmp_path):
    def go(tf, doc, **kw):
        path = tmp_path / "live.json"
        path.write_text(json.dumps(doc))
        return shop(tf, work(), evidence=[path], **kw)[0]
    return go


def test_live_policy(live):
    r = live(APP, export({"app": [dict(ALL[0], Action=[a]) for a in ACTIONS]}))  # written differently, means the same
    assert only(r).tier == "verified" and any("compared with the live account" in n for n in r.notes)
    asks(only(live(APP, export({"app": [*ALL, {"Effect": "Allow", "Action": "sqs:*", "Resource": "*"}]}))), "it allows more, such as")
    asks(only(live(APP, export({"app": [dict(ALL[0], Action=ACTIONS[:2])]}))), "it allows less, for example not ec2:RunInstances")
    asks(only(live(APP, export({}))), "does not have the policy app of app")


def test_live_holders_settle_who_else_has_a_policy(live):
    tf = MANAGED + 'output "x" {\n  value = aws_iam_policy.p.arn\n}\n'
    named = lambda r: next(c for c in r.changes if "aws_iam_policy.p" in c.title)
    assert named(live(tf, export(attached=["p"], policies=[("p", ALL)]))).tier == "verified"
    asks(named(live(tf, export(attached=["p"], policies=[("p", ALL)], more=[("ops", "p")]))), "in the live account ops holds")


def test_live_boundary_and_other_account(live):
    tf = APP.replace('name               = "app"', 'name               = "app"\n  permissions_boundary = var.b') + '\nvariable "b" {}\n'
    assert "policy/limit" in only(live(tf, export({"app": ALL}, boundary=f"arn:aws:iam::{ACCOUNT}:policy/limit"))).unread[0]
    r = live(APP, export({}, acct="999999999999"))
    assert only(r).tier == "verified" and any("left aside" in n for n in r.notes)


def test_a_broken_export_is_an_error(live):
    with pytest.raises(ValueError, match="cut off"):
        live(APP, {"RoleDetailList": [{"RoleName": "app"}]})


def test_live_google(cloud):
    calls = [gcp_event("b", "compute.instances.create", day=d) for d in STEADY]
    who = "serviceAccount:b@shop-prod.iam.gserviceaccount.com"
    tf = PROJECT + account("b", "roles/compute.admin")
    c = cloud("gcp", tf, calls, evidence=[{"bindings": [{"role": "roles/compute.admin", "members": [who]}]}])[0].changes[0]
    assert c.tier == "verified"
    asks(cloud("gcp", tf, calls, evidence=[{"bindings": [{"role": "roles/viewer", "members": [who]}]}])[0].changes[0], "does not give")
    own = PROJECT + '''
resource "google_project_iam_custom_role" "r" {
  role_id     = "r"
  title       = "r"
  permissions = ["compute.instances.create", "compute.instances.delete", "compute.disks.create"]
}
''' + account("b", "google_project_iam_custom_role.r.id")
    held = {"bindings": [{"role": "projects/shop-prod/roles/r", "members": [who, "user:kim@example.org"]}]}
    asks(cloud("gcp", own, calls, evidence=[held])[0].changes[0], "user:kim@example.org holds this role too")


def test_live_cluster(tmp_path):
    text = manifest(READ)
    (tmp_path / "k").mkdir()
    (tmp_path / "k" / "a.yaml").write_text(text)
    (tmp_path / "audit.log").write_text("\n".join(json.dumps(call("get", "pods", day=d)) for d in STEADY))
    (tmp_path / "policy.yaml").write_text("rules: [{level: Metadata}]")
    items = [d for d in yaml.safe_load_all(text) if d["kind"] in ("Role", "RoleBinding")]

    def change(*more):
        (tmp_path / "live.json").write_text(json.dumps({"kind": "List", "items": [*items, *more]}))
        return run(Inputs(manifests=tmp_path / "k", k8s_audit=tmp_path / "audit.log", audit_policy=tmp_path / "policy.yaml",
                          evidence=[tmp_path / "live.json"])).changes[0]
    assert change().tier == "verified"
    other = json.loads(json.dumps(items[1]))
    other["metadata"]["name"] = "helm"
    asks(change(other), "RoleBinding/ns/helm uses this role too")
    items[0]["rules"][0]["verbs"] = ["get", "list", "delete", "create"]
    asks(change(), "it allows more, such as")
