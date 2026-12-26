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


# ---- Google Cloud and Azure ----------------------------------------------------
START = datetime(2026, 8, 1, tzinfo=timezone.utc)
SUB = "/subscriptions/11111111-1111-1111-1111-111111111111"


def stamp(day):
    return (START + timedelta(days=day)).strftime("%Y-%m-%dT%H:%M:%SZ")


def gcp_event(who, *perms, day=0, log="activity", granted=True, project="shop-prod", types=(), **payload):
    email = who if "@" in who else f"{who}@{project}.iam.gserviceaccount.com"
    checks = [{"permission": p, "granted": granted, "resource": "x", **({"permissionType": t} if t else {})}
              for p, t in zip(perms, [*types, *[""] * len(perms)])]
    return {"logName": f"projects/{project}/logs/cloudaudit.googleapis.com%2F{log}", "timestamp": stamp(day),
            "protoPayload": {"authenticationInfo": {"principalEmail": email}, "authorizationInfo": checks,
                             "serviceName": f"{perms[0].split('.')[0] if perms else 'x'}.googleapis.com",
                             "status": {} if granted else {"code": 7}, **payload}}


def azure_event(who, action, day=0, group="shop", status="Succeeded", **extra):
    """`who` is the name of a user-assigned identity, or an object id."""
    claims = {"http://schemas.microsoft.com/identity/claims/objectidentifier": who}
    if "-" not in who or len(who) != 36:
        claims = {"http://schemas.microsoft.com/identity/claims/objectidentifier": oid(who),
                  "xms_mirid": f"{SUB}/resourcegroups/{group}/providers/Microsoft.ManagedIdentity/"
                               f"userAssignedIdentities/{who}"}
    return {"authorization": {"action": action, "scope": f"{SUB}/resourceGroups/{group}"}, "claims": claims,
            "caller": "x", "category": {"value": "Administrative"}, "eventTimestamp": stamp(day),
            "operationName": {"value": action}, "status": {"value": status}, "subStatus": {"value": ""}, **extra}


def oid(name):
    import uuid
    return str(uuid.uuid5(uuid.NAMESPACE_DNS, name))


@pytest.fixture
def cloud(tmp_path):
    """run("gcp" or "azure", tf, events) -> (result, text of main.tf after the change)."""
    if not (shutil.which("opa") or __import__("os").environ.get("TRIMGUARD_OPA")):
        pytest.skip("needs the opa binary")

    def go(name, tf, events, evidence=(), settings=None, days=120, files=None, **kw):
        src = tmp_path / "tf"
        src.mkdir(exist_ok=True)
        (src / "main.tf").write_text(tf)
        for n, text in (files or {}).items():
            (src / n).parent.mkdir(parents=True, exist_ok=True)
            (src / n).write_text(text)
        ends = [gcp_event("someone", "compute.instances.start", day=d) if name == "gcp" else
                azure_event("someone", "Microsoft.Compute/virtualMachines/start/action", day=d)
                for d in [*range(0, days, 10), days]]
        (tmp_path / "log.json").write_text(json.dumps(events + ends))
        paths = []
        for i, doc in enumerate(evidence):
            paths.append(tmp_path / f"evidence{i}.json")
            paths[-1].write_text(json.dumps(doc))
        result = run(Inputs(terraform=src, evidence=paths, settings=settings or Settings(),
                            **{f"{name}_logs": tmp_path / "log.json"}, **kw))
        return result, result.files.get(str((src / "main.tf").resolve()), tf)
    return go
