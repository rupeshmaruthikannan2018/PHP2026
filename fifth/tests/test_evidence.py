"""Holes in the evidence, memory between runs, and giving a permission back."""
import json

import pytest
from conftest import ACCOUNT, ALL_DATA, allow, event, policy_change, role, verdicts

from trimguard import history, report
from trimguard.cli import main
from trimguard.events import Usage, _consume, principal_of
from trimguard.iam import expand

GET = {"bucketName": "data", "key": "a/1"}


def usage_of(*events) -> Usage:
    u = Usage()
    for e in events:
        _consume(u, e)
    return u


# ---- what the log could not have shown -----------------------------------------
@pytest.mark.parametrize("name", ["elasticfilesystem:ClientMount", "eks:AccessKubernetesApi", "codecommit:GitPull"])
def test_a_permission_that_is_never_logged_and_was_asked_for_by_name_stays(shop, name):
    tf = role(allow([name, "ec2:RunInstances", "ec2:StopInstances"]))
    result, _ = shop(tf, [event("app", "ec2", "StopInstances")])
    assert verdicts(policy_change(result))[name] == "blind"


def test_a_wildcard_over_a_silent_permission_needs_a_person(shop):
    result, _ = shop(role(allow(["elasticfilesystem:*", "ec2:StopInstances"])), [event("app", "ec2", "StopInstances")])
    c = policy_change(result)
    assert verdicts(c)["elasticfilesystem:ClientMount"] == "assumed" and c.tier == "review"


def test_creating_with_tags_keeps_the_tagging_permission(shop):
    acts = ["lambda:CreateFunction", "lambda:TagResource", "lambda:UntagResource"]
    made = {"functionName": "f", "tags": {"team": "a"}}
    result, _ = shop(role(allow(acts)), [event("app", "lambda", "CreateFunction20150331", made)])
    assert verdicts(policy_change(result)) == {"lambda:CreateFunction": "used", "lambda:TagResource": "used",
                                               "lambda:UntagResource": "unused"}
    result, _ = shop(role(allow(acts)), [event("app", "lambda", "CreateFunction20150331", {"functionName": "f"})])
    assert verdicts(policy_change(result))["lambda:TagResource"] == "unused"


def test_iam_create_role_only_implies_tag_role():
    u = usage_of(event("app", "iam", "CreateRole", {"roleName": "x", "tags": [{"key": "a", "value": "b"}]}))
    assert {a for _, a, _ in u.seen} == {"iam:CreateRole", "iam:TagRole"}


def test_data_events_switched_on_late_are_flagged(shop):
    tf = role(allow(["s3:GetObject", "s3:DeleteObject"], '"arn:aws:s3:::data/*"'))
    early = policy_change(shop(tf, [event("app", "s3", "GetObject", GET, day=d) for d in range(0, 120, 20)])[0])
    late = policy_change(shop(tf, [event("app", "s3", "GetObject", GET, day=110)])[0])
    assert early.tier == "verified"
    assert late.tier == "review" and "only appear from 2026-11-19" in " ".join(late.review)


def test_a_silent_stretch_is_flagged(shop, monkeypatch):
    tf = role(allow(["ec2:RunInstances", "ec2:StopInstances"]))
    result, _ = shop(tf, [event("app", "ec2", "StopInstances", day=d) for d in range(0, 120, 20)])
    c = policy_change(result)
    assert c.tier == "verified"
    u = usage_of(event("a", "sts", "GetCallerIdentity", day=0), event("a", "sts", "GetCallerIdentity", day=40))
    assert u.silence() == (39, "2026-08-01", "2026-09-10")


def test_a_trail_for_one_region_is_flagged(shop):
    tf = role(allow(["ec2:RunInstances", "ec2:StopInstances"]))
    for multi, tier in ((False, "review"), (True, "verified")):
        trail = {**ALL_DATA, "Trail": {"IsMultiRegionTrail": multi, "HomeRegion": "us-east-1"}}
        calls = [event("app", "ec2", "StopInstances", day=d) for d in range(0, 120, 20)]
        assert policy_change(shop(tf, calls, trail=trail)[0]).tier == tier


# ---- who did it ------------------------------------------------------------------
def test_sessions_without_an_issuer_still_name_their_role(shop):
    session = {"type": "AssumedRole", "arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/app/i-0abc"}
    tf = role(allow(["ec2:RunInstances", "ec2:StopInstances"])).replace(
        '  name               = "app"', '  name               = "app"\n  path               = "/teams/shop/"')
    result, _ = shop(tf, [{**event("app", "ec2", "StopInstances"), "userIdentity": session}])
    assert verdicts(policy_change(result)) == {"ec2:RunInstances": "unused", "ec2:StopInstances": "used"}


def test_federated_sessions_count_for_their_user():
    ident = {"type": "FederatedUser", "arn": f"arn:aws:sts::{ACCOUNT}:federated-user/x",
             "sessionContext": {"sessionIssuer": {"arn": f"arn:aws:iam::{ACCOUNT}:user/ann"}}}
    assert principal_of({"userIdentity": ident}) == f"arn:aws:iam::{ACCOUNT}:user/ann"


def test_other_partitions_get_their_own_arns():
    e = {**event("app", "s3", "GetObject", GET), "awsRegion": "us-gov-west-1"}
    assert [r for _, _, r in usage_of(e).seen] == ["arn:aws-us-gov:s3:::data/a/1"]


ISSUER = {"sessionIssuer": {"arn": f"arn:aws:iam::{ACCOUNT}:role/app", "type": "Role", "userName": "app"}}
DENIED = f"User: arn:aws:sts::{ACCOUNT}:assumed-role/app/s is not authorized to perform: "


@pytest.mark.parametrize("source,name,extra,uses,refused_too", [
    # The shapes below follow events recorded on AWS, with made-up values.
    ("kms", "Decrypt", {"requestParameters": {"encryptionContext": {"aws:lambda:FunctionArn": "arn:aws:lambda:x"}},
                        "resources": [{"ARN": f"arn:aws:kms:us-east-1:{ACCOUNT}:key/1", "type": "AWS::KMS::Key"}]},
     {("kms:Decrypt", f"arn:aws:kms:us-east-1:{ACCOUNT}:key/1")}, False),
    ("ssm", "GetParameter", {"requestParameters": {"name": "/a/b", "withDecryption": True},
                             "resources": [{"arn": f"arn:aws:ssm:us-east-1:{ACCOUNT}:parameter/a/b"}]},
     {("ssm:GetParameter", f"arn:aws:ssm:us-east-1:{ACCOUNT}:parameter/a/b")}, False),
    ("s3", "DeleteBucketPublicAccessBlock", {"requestParameters": {
        "bucketName": "docs", "host": "docs.s3.amazonaws.com", "publicAccessBlock": ""}},
     {("s3:PutBucketPublicAccessBlock", "arn:aws:s3:::docs")}, False),
    ("lambda", "UpdateFunctionConfiguration20150331v2", {"requestParameters": {"functionName": "api"}},
     {("lambda:UpdateFunctionConfiguration", f"arn:aws:lambda:us-east-1:{ACCOUNT}:function:api")}, False),
    ("sts", "AssumeRole", {"requestParameters": None, "resources": ["{'arn': 'not json'}"]},
     {("sts:AssumeRole", None)}, False),
    ("organizations", "LeaveOrganization", {
        "requestParameters": None, "errorCode": "AccessDenied",
        "errorMessage": DENIED + "organizations:LeaveOrganization on resource: * because no identity-based policy"},
     {("organizations:LeaveOrganization", "*")}, True),
    ("ec2", "GetPasswordData", {
        "requestParameters": {"instanceId": "i-1"}, "errorCode": "Client.UnauthorizedOperation",
        "errorMessage": "You are not authorized to perform this operation. " + DENIED
        + f"ec2:GetPasswordData on resource: arn:aws:ec2:us-east-1:{ACCOUNT}:instance/i-1 because no"},
     {("ec2:GetPasswordData", f"arn:aws:ec2:us-east-1:{ACCOUNT}:instance/i-1")}, True),
    ("lambda", "CreateFunction20150331", {  # the refusal is about the role that was handed over
        "requestParameters": {"functionName": "f"}, "errorCode": "AccessDeniedException",
        "errorMessage": DENIED + f"iam:PassRole on resource: arn:aws:iam::{ACCOUNT}:role/worker because no"},
     {("iam:PassRole", f"arn:aws:iam::{ACCOUNT}:role/worker")}, True),
])
def test_shapes_seen_in_real_logs(source, name, extra, uses, refused_too):
    ident = {"type": "AssumedRole", "arn": f"arn:aws:sts::{ACCOUNT}:assumed-role/app/s", "sessionContext": ISSUER}
    u = usage_of({**event("app", source, name), "userIdentity": ident, **extra})
    assert {(a, r) for _, a, r in (u.refused if refused_too else u.seen)} == uses


# ---- memory ------------------------------------------------------------------------
def test_history_outlives_the_logs(shop, tmp_path):
    tf = role(allow(["ec2:RunInstances", "ec2:StopInstances", "ec2:DescribeInstances"]))
    memory = tmp_path / "mem" / "usage.json.gz"
    shop(tf, [event("app", "ec2", "StopInstances", day=-200)], history=memory)
    # The yearly job is no longer in the logs, but the file remembers it.
    result, _ = shop(tf, [event("app", "ec2", "DescribeInstances", day=5)], history=memory)
    assert verdicts(policy_change(result)) == {"ec2:RunInstances": "unused", "ec2:StopInstances": "used",
                                               "ec2:DescribeInstances": "used"}
    result, _ = shop(tf, [event("app", "ec2", "DescribeInstances", day=5)])
    assert verdicts(policy_change(result))["ec2:StopInstances"] == "unused"


def test_history_is_idempotent_and_forgets(tmp_path):
    e = [event("app", "ec2", "StopInstances", day=d) for d in (0, 1, 2)]
    once = usage_of(*e)
    history.save(once, tmp_path / "h")
    again = history.combine(history.load(tmp_path / "h"), usage_of(*e))
    assert again.seen == once.seen and again.events == once.events and again.days == once.days
    old = history.combine(history.load(tmp_path / "h"), usage_of(event("app", "ec2", "RunInstances", day=500)))
    assert {a for _, a, _ in old.seen} == {"ec2:RunInstances"} and old.days <= 400


@pytest.mark.parametrize("text", [b"", b"nonsense", b"\x1f\x8b broken"])
def test_a_damaged_history_file_stops_the_run(tmp_path, text):
    (tmp_path / "h").write_bytes(text)
    with pytest.raises(ValueError, match="history"):
        history.load(tmp_path / "h")


# ---- giving back -----------------------------------------------------------------------
def refused(name, day=130, who="app", action="", resource="*", source="ec2", **kw):
    said = f"User: x is not authorized to perform: {action} on resource: {resource} because no identity-based policy"
    return event(who, source, name, day=day, errorCode="Client.UnauthorizedOperation", errorMessage=said, **kw)


BLOCK = '''
resource "aws_iam_role" "app" {
  name               = "app"
  assume_role_policy = "{}"
}

data "aws_iam_policy_document" "app" {
  statement {
    actions   = ["ec2:StopInstances", "ec2:RunInstances"]
    resources = ["*"]
    condition {
      test     = "StringEquals"
      variable = "aws:PrincipalTag/team"
      values   = ["&{aws:username}"]
    }
  }
}

resource "aws_iam_role_policy" "app" {
  name   = "app"
  role   = aws_iam_role.app.name
  policy = data.aws_iam_policy_document.app.json
}
'''
HEREDOC = '''
resource "aws_iam_role" "app" {
  name               = "app"
  assume_role_policy = "{}"
}

resource "aws_iam_role_policy" "app" {
  name   = "app"
  role   = aws_iam_role.app.name
  policy = <<-JSON
    {"Version": "2012-10-17", "Statement": {"Effect": "Allow", "Action": ["ec2:StopInstances", "ec2:RunInstances"],
     "Resource": "*"}}
  JSON
}
'''


@pytest.mark.parametrize("tf", [role(allow(["ec2:StopInstances", "ec2:RunInstances"])), BLOCK, HEREDOC],
                         ids=["jsonencode", "document", "heredoc"])
def test_a_refused_job_gets_back_exactly_what_it_needs(tmp_path, tf):
    src, log = tmp_path / "tf", tmp_path / "log.json"
    src.mkdir()
    (src / "main.tf").write_text(tf)

    def go(events, *args):
        log.write_text(json.dumps({"Records": events}))
        code = main(["--terraform", str(src), "--cloudtrail", str(log), "--account", ACCOUNT, "--apply", *args])
        return code, (src / "main.tf").read_text()
    days = [event("other", "sts", "GetCallerIdentity", day=d) for d in range(0, 121, 10)]
    use = [event("app", "ec2", "StopInstances")]
    _, trimmed = go(days + use, "--out", str(tmp_path / "one"))
    assert "RunInstances" not in trimmed
    after = [refused("RunInstances", action="ec2:RunInstances"),
             refused("CreateUser", action="iam:CreateUser", source="iam"),  # never allowed, so none of our business
             refused("StopInstances", who="stranger", action="ec2:StopInstances")]
    code, back = go(days + use + after, "--out", str(tmp_path / "two"), "--restore", str(tmp_path / "one/report.json"))
    assert code == 0 and "RunInstances" in back and "CreateUser" not in back
    made = json.loads((tmp_path / "two/report.json").read_text())
    (change,) = made["changes"]
    assert change["tier"] == "review" and change["proof"]["proved"] and change["replayed"] == 1
    assert "stolen key" in (tmp_path / "two/pull-request.md").read_text()
    # Asking again changes nothing, and the next clean-up leaves the marked statement alone.
    assert go(days + use + after, "--out", str(tmp_path / "three"), "--restore",
              str(tmp_path / "one/report.json"))[1] == back
    if tf is not HEREDOC:
        assert go(days + use + after, "--out", str(tmp_path / "four"))[1] == back
    if tf is BLOCK:
        assert back.count("&{aws:username}") == 2


def test_restore_reads_only_its_own_reports(tmp_path, capsys):
    for text in ("{}", "[]", "nope", '{"changes": [{}], "until": ""}'):
        (tmp_path / "r.json").write_text(text)
        (tmp_path / "main.tf").write_text("")
        (tmp_path / "log.json").write_text("[]")
        assert main(["--terraform", str(tmp_path), "--cloudtrail", str(tmp_path / "log.json"), "--restore",
                     str(tmp_path / "r.json"), "--out", str(tmp_path / "o")]) == 1
        assert "not a report.json" in capsys.readouterr().err


def test_sarif_points_at_the_code(shop):
    result, _ = shop(role(allow(["ec2:RunInstances", "ec2:StopInstances"])), [event("app", "ec2", "StopInstances")])
    out = report.sarif(report.data(result, result.root, ""), "1")
    run = out["runs"][0]
    hit = next(r for r in run["results"] if r["ruleId"] == "UNUSED_PERMISSIONS")
    assert hit["locations"][0]["physicalLocation"]["artifactLocation"]["uri"] == "main.tf"
    assert {r["ruleId"] for r in run["results"]} <= {r["id"] for r in run["tool"]["driver"]["rules"]}


def test_state_does_not_bring_back_a_policy_the_code_dropped(shop, tmp_path):
    arn = f"arn:aws:iam::{ACCOUNT}:role/app"
    state = {"values": {"root_module": {"resources": [{"address": "aws_iam_role.app", "values": {
        "arn": arn, "name": "app", "managed_policy_arns": ["arn:aws:iam::aws:policy/AdministratorAccess"]}}]}}}
    (tmp_path / "state.json").write_text(json.dumps(state))
    result, _ = shop(role(allow(["ec2:StopInstances"])), [event("app", "ec2", "StopInstances")],
                     state=tmp_path / "state.json")
    assert not result.changes and not any(p["admin"] for p in result.paths_before)


# ---- a trail that records only part of the work ------------------------------------
def test_use_of_unrecorded_tables_is_not_narrowed_away(shop):
    table = f"arn:aws:dynamodb:us-east-1:{ACCOUNT}:table/"
    trail = {"EventSelectors": [{"DataResources": [{"Type": "AWS::DynamoDB::Table", "Values": [table + "one"]}]}]}
    used = [event("app", "dynamodb", "PutItem", {"tableName": "one"}, day=d) for d in range(0, 121, 5)]
    both = '"{0}one", "{0}two"'.format(table)
    _, text = shop(role('{ Effect = "Allow", Action = ["dynamodb:PutItem", "dynamodb:DeleteTable"], Resource = [%s] }' % both),
                           used, trail)
    assert "DeleteTable" not in text and both in text


@pytest.mark.parametrize("sides,gone", [("WriteOnly", False), ("ReadOnly", False), ("All", True)])
def test_a_call_the_log_may_file_under_the_other_kind(shop, sides, gone):
    """IAM calls kms:Decrypt a write. CloudTrail logs it as a read."""
    trail = {"EventSelectors": [{"ReadWriteType": sides}, {"ReadWriteType": sides}]}
    used = [event("app", "ec2", "CreateVolume", day=d) for d in range(0, 121, 5)]
    _, text = shop(role('{ Effect = "Allow", Action = ["ec2:CreateVolume", "kms:Decrypt"], Resource = "*" }'), used, trail)
    assert ("kms:Decrypt" not in text) == gone


def test_a_long_list_is_shortened_and_never_wider(shop):
    used = [event("app", "ec2", "CreateVolume", day=d) for d in range(0, 121, 5)]
    result, _ = shop(role('{ Effect = "Allow", Action = "ec2:*", Resource = "*" }'), used,
                        {"EventSelectors": [{"ReadWriteType": "WriteOnly"}]})
    c = result.changes[0]
    assert not c.blocked and c.proof["proved"] and any(a.startswith("ec2:DescribeVpc") for a in c.after[0].actions)
    kept = {d.action for d in c.decisions if d.verdict in ("used", "blind", "keep")}
    assert set(expand(c.after[0])) == kept
    again, _ = shop(next(iter(result.files.values())), used, {"EventSelectors": [{"ReadWriteType": "WriteOnly"}]})
    assert not again.changes
