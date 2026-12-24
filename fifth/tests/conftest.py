import json
import shutil
from datetime import datetime, timedelta, timezone

import pytest

from trimguard.engine import Inputs, run
from trimguard.refine import Settings

ACCOUNT = "111122223333"
ALL_DATA = {"EventSelectors": [{"DataResources": [
    {"Type": "AWS::S3::Object", "Values": ["arn:aws:s3"]},
    {"Type": "AWS::DynamoDB::Table", "Values": ["arn:aws:dynamodb"]},
    {"Type": "AWS::Lambda::Function", "Values": ["arn:aws:lambda"]}]}]}


def event(role, source, name, params=None, day=0, kind="role", **extra):
    arn = f"arn:aws:iam::{ACCOUNT}:{kind}/{role}"
    ident = {"type": "IAMUser", "arn": arn} if kind == "user" else \
        {"type": "AssumedRole", "sessionContext": {"sessionIssuer": {"arn": arn}}}
    when = datetime(2026, 8, 1, tzinfo=timezone.utc) + timedelta(days=day)
    return {"userIdentity": ident, "eventSource": f"{source}.amazonaws.com", "eventName": name,
            "eventTime": when.strftime("%Y-%m-%dT%H:%M:%SZ"), "awsRegion": "us-east-1", "recipientAccountId": ACCOUNT,
            "requestParameters": params or {}, "readOnly": name.startswith(("Get", "List", "Describe")), **extra}


@pytest.fixture
def shop(tmp_path):
    """run(tf, events) -> (result, text of main.tf after the change)."""
    if not (shutil.which("opa") or __import__("os").environ.get("TRIMGUARD_OPA")):
        pytest.skip("needs the opa binary")

    def go(tf, events, trail=ALL_DATA, settings=None, files=None, days=120, **kw):
        src = tmp_path / "tf"
        src.mkdir(exist_ok=True)
        (src / "main.tf").write_text(tf)
        for name, text in (files or {}).items():
            (src / name).parent.mkdir(parents=True, exist_ok=True)
            (src / name).write_text(text)
        # An unrelated identity marks the start and the end of the log.
        ends = [event("other", "sts", "GetCallerIdentity", day=d) for d in [*range(0, days, 10), days]]
        (tmp_path / "log.json").write_text(json.dumps({"Records": events + ends}))
        path = None
        if trail is not None:
            path = tmp_path / "trail.json"
            path.write_text(json.dumps(trail))
        result = run(Inputs(terraform=src, cloudtrail=tmp_path / "log.json", trail=path, account=ACCOUNT,
                            settings=settings or Settings(), **kw))
        return result, result.files.get(str((src / "main.tf").resolve()), tf)
    return go


def role(body, name="app"):
    """A role with one inline policy whose statements are `body`."""
    return f'''
resource "aws_iam_role" "{name}" {{
  name               = "{name}"
  assume_role_policy = jsonencode({{ Statement = [{{
    Effect = "Allow", Action = "sts:AssumeRole", Principal = {{ Service = "lambda.amazonaws.com" }}
  }}] }})
}}

resource "aws_iam_role_policy" "{name}" {{
  name = "{name}"
  role = aws_iam_role.{name}.name
  policy = jsonencode({{
    Version = "2012-10-17"
    Statement = [
{body}
    ]
  }})
}}
'''


def allow(actions, resource='"*"', extra=""):
    return f'''      {{
        Effect   = "Allow"
        Action   = {json.dumps(actions)}
        Resource = {resource}
        {extra}
      }},'''


def policy_change(result):
    found = [c for c in result.changes if c.kind != "harden"]
    assert len(found) == 1, [c.title for c in result.changes]
    return found[0]


def verdicts(change):
    return {d.action: d.verdict for d in change.decisions}
