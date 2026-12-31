"""What gets removed, what is kept, and what the new file looks like."""
import json

from conftest import ACCOUNT, allow, event, policy_change, role, verdicts

from trimguard.refine import Settings

GET = {"bucketName": "data", "key": "a/1"}


def test_unused_actions_go_and_the_rest_of_the_file_stays(shop):
    tf = "# top comment\n" + role(allow(["s3:GetObject", "s3:DeleteObject"], '"arn:aws:s3:::data/*"')) + "\n# end\n"
    result, new = shop(tf, [event("app", "s3", "GetObject", GET, day=d) for d in range(0, 121, 20)])
    c = policy_change(result)
    assert verdicts(c) == {"s3:GetObject": "used", "s3:DeleteObject": "unused"}
    assert c.tier == "verified" and c.proof["proved"] and not c.broken and c.replayed == 1
    assert new == tf.replace('["s3:GetObject", "s3:DeleteObject"]', '"s3:GetObject"')


def test_data_events_off_means_keep(shop):
    result, _ = shop(role(allow(["s3:GetObject", "s3:DeleteBucket"])), [event("app", "s3", "ListBuckets")], trail=None)
    assert verdicts(policy_change(result)) == {"s3:GetObject": "blind", "s3:DeleteBucket": "unused"}


def test_data_events_on_for_another_bucket_means_keep(shop):
    trail = {"EventSelectors": [{"DataResources": [{"Type": "AWS::S3::Object", "Values": ["arn:aws:s3:::other/"]}]}]}
    result, _ = shop(role(allow(["s3:GetObject", "s3:DeleteBucket"], '"arn:aws:s3:::data/*"')),
                     [event("app", "s3", "ListBuckets")], trail=trail)
    assert verdicts(policy_change(result))["s3:GetObject"] == "blind"


def test_write_only_trail_cannot_show_reads(shop):
    trail = {"EventSelectors": [{"ReadWriteType": "WriteOnly"}]}
    result, _ = shop(role(allow(["ec2:DescribeInstances", "ec2:RunInstances"])),
                     [event("app", "ec2", "StopInstances")], trail=trail)
    assert verdicts(policy_change(result)) == {"ec2:DescribeInstances": "blind", "ec2:RunInstances": "unused"}


def test_a_filter_we_do_not_model_proves_nothing(shop):
    trail = {"AdvancedEventSelectors": [{"FieldSelectors": [
        {"Field": "eventCategory", "Equals": ["Management"]}, {"Field": "userIdentity.arn", "NotEquals": ["x"]}]}]}
    result, _ = shop(role(allow(["ec2:RunInstances", "ec2:StopInstances"])), [event("app", "ec2", "StopInstances")],
                     trail=trail)
    assert not result.changes


def test_refused_calls_are_not_needs(shop):
    result, _ = shop(role(allow(["s3:GetObject", "iam:CreateUser"])), [
        event("app", "s3", "GetObject", GET), event("app", "iam", "CreateUser", errorCode="AccessDenied")])
    assert verdicts(policy_change(result))["iam:CreateUser"] == "unused"


def test_pass_role_is_inferred_from_the_call_that_uses_it(shop):
    arn = f"arn:aws:iam::{ACCOUNT}:role/worker"
    result, new = shop(role(allow(["iam:PassRole", "lambda:CreateFunction"])), [
        event("app", "lambda", "CreateFunction20150331", {"functionName": "f", "role": arn})])
    assert verdicts(policy_change(result)) == {"iam:PassRole": "used", "lambda:CreateFunction": "used"}
    assert arn in new


def test_unknown_calls_protect_their_service(shop):
    result, _ = shop(role(allow(["sqs:DeleteQueue", "ec2:RunInstances"])), [
        event("app", "sqs", "SomethingBrandNew"), event("app", "ec2", "StopInstances")])
    assert verdicts(policy_change(result)) == {"sqs:DeleteQueue": "blind", "ec2:RunInstances": "unused"}


def test_a_call_no_statement_explains_protects_the_action(shop):
    """The logs say it worked on a resource the policy does not seem to cover: do not guess."""
    result, _ = shop(role(allow(["dynamodb:GetItem", "dynamodb:DeleteTable"],
                                f'"arn:aws:dynamodb:us-east-1:{ACCOUNT}:table/a"')),
                     [event("app", "dynamodb", "GetItem", {"tableName": "b"})])
    assert verdicts(policy_change(result)) == {"dynamodb:GetItem": "blind", "dynamodb:DeleteTable": "unused"}


def test_secret_with_random_suffix_is_recognised(shop):
    """Regression: the log names the secret, the state knows its full ARN."""
    arn = f"arn:aws:secretsmanager:us-east-1:{ACCOUNT}:secret:pay-AbCdEf"
    result, new = shop(role(allow(["secretsmanager:GetSecretValue", "secretsmanager:DeleteSecret"], f'"{arn}"')),
                       [event("app", "secretsmanager", "GetSecretValue", {"secretId": "pay"})])
    assert verdicts(policy_change(result))["secretsmanager:GetSecretValue"] == "used"
    assert '"secretsmanager:GetSecretValue"' in new and arn in new


def test_resources_are_narrowed_to_terraform_names(shop):
    tf = 'resource "aws_dynamodb_table" "t" {\n  name = "orders"\n}\n' + role(allow("dynamodb:GetItem"))
    result, new = shop(tf, [event("app", "dynamodb", "GetItem", {"tableName": "orders"}, day=d) for d in range(0, 121, 20)])
    assert "Resource = aws_dynamodb_table.t.arn" in new
    assert policy_change(result).tier == "verified"


def test_random_ids_are_not_pinned(shop):
    _, new = shop(role(allow(["ec2:StopInstances", "ec2:RunInstances"])), [
        event("app", "ec2", "StopInstances", {"instancesSet": {"items": [{"instanceId": "i-0123456789abcdef0"}]}})])
    assert ":instance/*" in new and "i-0123" not in new


def test_narrowing_can_be_switched_off(shop):
    _, new = shop(role(allow(["s3:GetObject", "s3:PutObject"])), [event("app", "s3", "GetObject", GET)],
                  settings=Settings(narrow_resources=False))
    assert 'Resource = "*"' in new


def test_conditions_and_deny_survive(shop):
    cond = 'Condition = { StringEquals = { "aws:PrincipalTag/team" = "$${aws:ResourceTag/team}" } }'
    deny = '      { Effect = "Deny", Action = "s3:DeleteObject", Resource = "*" },'
    result, new = shop(role(allow(["s3:GetObject", "s3:PutObject"], extra=cond) + "\n" + deny),
                       [event("app", "s3", "GetObject", GET)])
    assert cond in new and deny in new and policy_change(result).proof["proved"]


def test_not_action_becomes_a_short_list(shop):
    body = '      { Effect = "Allow", NotAction = "iam:*", Resource = "*" },'
    result, new = shop(role(body), [event("app", "s3", "GetObject", GET)])
    assert "NotAction" not in new and policy_change(result).tier == "review"


def test_bare_star_needs_review_until_last_accessed_data_settles_it(shop, tmp_path):
    tf, log = role(allow("*")), [event("app", "s3", "GetObject", GET)]
    assert policy_change(shop(tf, log)[0]).tier == "review"
    extra = tmp_path / "last.json"
    extra.write_text(json.dumps({f"arn:aws:iam::{ACCOUNT}:role/app": {"ServicesLastAccessed": [
        {"ServiceNamespace": "s3", "LastAuthenticated": "2026-11-01"}, {"ServiceNamespace": "bedrock"}]}}))
    c = policy_change(shop(tf, log, last_accessed=extra)[0])
    assert verdicts(c)["bedrock:InvokeModel"] == "unused"


def test_last_accessed_data_can_also_save_a_service(shop, tmp_path):
    extra = tmp_path / "last.json"
    extra.write_text(json.dumps({f"arn:aws:iam::{ACCOUNT}:role/app": ["s3", "bedrock"]}))
    c = policy_change(shop(role(allow(["s3:GetObject", "s3:PutObject", "bedrock:InvokeModel"])),
                           [event("app", "s3", "GetObject", GET)], last_accessed=extra)[0])
    assert verdicts(c)["bedrock:InvokeModel"] == "blind"


def test_short_history_is_flagged(shop):
    result, _ = shop(role(allow(["s3:GetObject", "s3:PutObject"])), [event("app", "s3", "GetObject", GET)], days=20)
    assert "20 days" in policy_change(result).review[0]


def test_backtest_flags_usage_that_is_still_growing(shop):
    result, _ = shop(role(allow(["s3:GetObject", "s3:PutObject", "s3:DeleteObject"])), [
        event("app", "s3", "GetObject", GET, day=1), event("app", "s3", "PutObject", GET, day=118)])
    c = policy_change(result)
    assert c.backtest["missed"] == ["s3:PutObject"] and c.tier == "review"


def test_idle_identity_is_reported_not_changed(shop):
    result, new = shop(role(allow("*")), [])
    assert not result.files and result.skipped[0].kind == "unused-principal"


def test_keep_marker_and_settings(shop):
    tf = role(allow(["s3:GetObject", "s3:PutObject"], extra="# trimguard:keep yearly restore"))
    assert not shop(tf, [event("app", "s3", "GetObject", GET)])[0].files
    plain = role(allow(["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]))
    log = [event("app", "s3", "GetObject", GET)]
    c = policy_change(shop(plain, log, settings=Settings(keep_actions=["s3:Put*"]))[0])
    assert verdicts(c) == {"s3:GetObject": "used", "s3:PutObject": "keep", "s3:DeleteObject": "unused"}
    assert not shop(plain, log, settings=Settings(keep_principals=["app"]))[0].files


def test_shared_policy_keeps_what_either_user_needs(shop):
    tf = role(allow("sns:Publish"), "a") + role(allow("sns:Publish"), "b") + '''
data "aws_iam_policy_document" "both" {
  statement {
    actions   = ["s3:GetObject", "s3:PutObject", "s3:DeleteObject"]
    resources = ["arn:aws:s3:::data/*"]
  }
}
resource "aws_iam_policy" "both" {
  name   = "both"
  policy = data.aws_iam_policy_document.both.json
}
resource "aws_iam_role_policy_attachment" "both" {
  for_each   = toset([aws_iam_role.a.name, aws_iam_role.b.name])
  role       = each.value
  policy_arn = aws_iam_policy.both.arn
}
'''
    result, new = shop(tf, [event("a", "s3", "GetObject", GET), event("b", "s3", "PutObject", GET)])
    c = next(c for c in result.changes if c.title == "aws_iam_policy.both")
    assert verdicts(c) == {"s3:GetObject": "used", "s3:PutObject": "used", "s3:DeleteObject": "unused"}
    assert len(c.principals) == 2


def test_group_members_count(shop):
    tf = '''
resource "aws_iam_group" "g" { name = "g" }
resource "aws_iam_user" "u" { name = "u" }
resource "aws_iam_user_group_membership" "m" {
  user   = aws_iam_user.u.name
  groups = [aws_iam_group.g.name]
}
resource "aws_iam_group_policy" "g" {
  group  = aws_iam_group.g.name
  policy = file("${path.module}/g.json")
}
'''
    doc = {"Version": "2012-10-17", "Statement": {"Effect": "Allow", "Action": ["ec2:RunInstances",
                                                                               "ec2:StopInstances"], "Resource": "*"}}
    result, _ = shop(tf, [event("u", "ec2", "StopInstances", kind="user")], files={"g.json": json.dumps(doc)})
    assert verdicts(policy_change(result)) == {"ec2:StopInstances": "used", "ec2:RunInstances": "unused"}
    (text,) = result.files.values()
    assert json.loads(text)["Statement"][0]["Action"] == "ec2:StopInstances"


def test_policy_with_nothing_used_is_deleted(shop):
    tf = role(allow("s3:GetObject", '"arn:aws:s3:::data/*"')) + '''
resource "aws_iam_policy" "old" {
  name   = "old"
  policy = jsonencode({ Statement = [{ Effect = "Allow", Action = "ec2:*", Resource = "*" }] })
}
resource "aws_iam_role_policy_attachment" "old" {
  role       = aws_iam_role.app.name
  policy_arn = aws_iam_policy.old.arn
}
'''
    result, new = shop(tf, [event("app", "s3", "GetObject", GET)])
    assert policy_change(result).kind == "delete" and '"old"' not in new and '"app"' in new


def test_unused_policy_referenced_elsewhere_is_blocked(shop):
    tf = role(allow("s3:GetObject", '"arn:aws:s3:::data/*"')) + '''
resource "aws_iam_policy" "old" {
  name   = "old"
  policy = jsonencode({ Statement = [{ Effect = "Allow", Action = "ec2:*", Resource = "*" }] })
}
resource "aws_iam_role_policy_attachment" "old" {
  role       = aws_iam_role.app.name
  policy_arn = aws_iam_policy.old.arn
}
output "old" { value = aws_iam_policy.old.arn }
'''
    result, _ = shop(tf, [event("app", "s3", "GetObject", GET)])
    assert "refers to it" in policy_change(result).blocked and not result.files


def test_managed_policy_is_replaced(shop):
    tf = role(allow("s3:GetObject", '"arn:aws:s3:::data/*"')) + '''
resource "aws_iam_role_policy_attachment" "power" {
  role       = aws_iam_role.app.name
  policy_arn = "arn:aws:iam::aws:policy/AmazonS3FullAccess"
}
'''
    result, new = shop(tf, [event("app", "s3", "GetObject", GET)])
    c = policy_change(result)
    assert c.kind == "replace-managed" and "policy_arn" not in new
    assert c.tier == "review" and c.proof["proved"] and [s.actions for s in c.after] == [("s3:GetObject",)]


def test_one_unused_delete_in_a_small_managed_policy_is_worth_a_change(shop):
    tf = role(allow("s3:GetObject", '"arn:aws:s3:::data/*"')) + '''
resource "aws_iam_role_policy_attachment" "clusters" {
  role       = aws_iam_role.app.name
  policy_arn = "arn:aws:iam::aws:policy/service-role/AWSElasticBeanstalkRoleECS"
}
'''
    calls = ("CreateCluster", "RegisterTaskDefinition", "DeregisterTaskDefinition")
    result, _ = shop(tf, [event("app", "s3", "GetObject", GET), *(event("app", "ecs", n) for n in calls)])
    c = policy_change(result)
    assert c.kind == "replace-managed" and verdicts(c)["ecs:DeleteCluster"] == "unused"


def test_anonymous_readers_stop_the_public_block(shop):
    tf = 'resource "aws_s3_bucket" "b" {\n  bucket = "data"\n}\n'
    anon = {**event("x", "s3", "GetObject", GET), "userIdentity": {"type": "AWSAccount", "accountId": "anonymous"}}
    assert not shop(tf, [anon])[0].files
    # No object read in the whole log: the trail's settings may not tell the truth, so nothing is claimed.
    held = shop(tf, [])[0]
    assert not held.files and "holds none from anyone" in held.skipped[0].reason
    result, new = shop(tf, [event("x", "s3", "GetObject", GET)])
    assert "aws_s3_bucket_public_access_block" in new and result.changes[0].kind == "harden"
    assert not shop(tf, [], trail=None)[0].files


def test_module_used_twice_is_edited_once(shop):
    tf = 'module "w" {\n  source   = "./w"\n  for_each = toset(["a", "b"])\n  name     = each.key\n}\n'
    mod = 'variable "name" {}\n' + role(allow(["s3:GetObject", "s3:PutObject", "s3:DeleteObject"])).replace(
        '"app"\n  assume', "var.name\n  assume").replace('name               = "app"', "name = var.name")
    result, _ = shop(tf, [event("a", "s3", "GetObject", GET), event("b", "s3", "PutObject", GET)],
                     files={"w/main.tf": mod})
    c = policy_change(result)
    assert verdicts(c)["s3:DeleteObject"] == "unused" and len(result.files) == 1 and len(c.principals) == 2


def test_computed_policies_are_left_alone(shop):
    body = '      for s in var.x : { Effect = "Allow", Action = s, Resource = "*" }'
    result, _ = shop(role(body), [event("app", "s3", "GetObject", GET)])
    assert not result.files and "computed" in result.skipped[0].reason
