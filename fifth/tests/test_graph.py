"""Routes come from the action catalogue, not from a list of the services somebody thought of."""
import json

import pytest

from trimguard import graph
from trimguard.refine import Settings
from trimguard.tfmodel import Project


def trust(service):
    return json.dumps(json.dumps({"Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole",
                                                 "Principal": {"Service": service}}]}))


def paths(tmp_path, body, actions, settings=None):
    policy = json.dumps(json.dumps({"Statement": [{"Effect": "Allow", "Action": actions, "Resource": "*"}]}))
    (tmp_path / "main.tf").write_text(f'''
resource "aws_iam_role" "me" {{
  name               = "me"
  assume_role_policy = {trust("ec2.amazonaws.com")}
}}
resource "aws_iam_role_policy" "me" {{
  role   = aws_iam_role.me.name
  policy = {policy}
}}
{body}''')
    g = graph.build(graph.View(Project(tmp_path), None), settings)
    return {b: d["why"] for a, b, d in g.edges(data=True) if a == "IAM role me"}


@pytest.mark.parametrize("service,action,there", [
    ("states.amazonaws.com", "states:CreateStateMachine", True), ("scheduler.amazonaws.com", "scheduler:CreateSchedule", True),
    ("ecs-tasks.amazonaws.com", "ecs:RunTask", True), ("ec2.amazonaws.com", "ec2:RequestSpotInstances", True),
    ("ec2.amazonaws.com", "ec2:CreateLaunchTemplate", False),  # a template starts nothing
    ("states.amazonaws.com", "scheduler:CreateSchedule", False), ("states.amazonaws.com", "states:ListStateMachines", False)])
def test_any_service_that_takes_a_role(tmp_path, service, action, there):
    role = f'resource "aws_iam_role" "t" {{\n  name               = "t"\n  assume_role_policy = {trust(service)}\n}}\n'
    assert ("IAM role t" in paths(tmp_path, role, [action, "iam:PassRole"])) == there


STREAM = 'resource "aws_kinesis_stream" "s" {\n  name = "s"\n  arn  = "arn:aws:kinesis:us-east-1:1:stream/s"\n  tags = { %s }\n}\n'


@pytest.mark.parametrize("tag,action,settings,there", [
    ('Classification = "PII"', "kinesis:GetRecords", None, True),
    ('Classification = "PII"', "kinesis:DescribeStream", None, False),  # tells about it, not what is in it
    ('Classification = "open"', "kinesis:GetRecords", None, False),
    ('tier = "gold"', "kinesis:GetRecords", Settings(sensitive_tags={"Tier": ["gold"]}), True),
    ('tier = "tin"', "kinesis:GetRecords", Settings(sensitive_tags={"Tier": "*"}), True)])
def test_sensitive_data_of_any_type(tmp_path, tag, action, settings, there):
    assert ("Sensitive data s" in paths(tmp_path, STREAM % tag, [action], settings)) == there


def test_every_known_call_exists():
    from trimguard import catalog
    named = {a for w in graph.DATA["pass_role"] for a in w["needs"] + w.get("one_of", [])}
    named |= {a for r in graph.DATA["reads"].values() for a in r["actions"]} | set(catalog.profile_passers())
    named |= {f"{s}:{a}" for s, names in catalog.passers().items() for a in names}
    assert named - set(catalog.all_actions()) <= {a for a in named if a.split(":")[0] == "datapipeline"}, named - set(catalog.all_actions())
