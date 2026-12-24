"""Read CloudTrail files and reduce them to who used which permission on what."""
from __future__ import annotations

import gzip
import json
import re
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import catalog

DENIED = ("AccessDenied", "UnauthorizedOperation", "AuthorizationError", "NotAuthorized")
_SUFFIX = re.compile(r"(20\d{6}(_\d+)?(v\d+)?)$")  # Lambda: CreateFunction20150331, ...20150331v2
_ROLE = re.compile(r"arn:aws[\w-]*:iam::\d{12}:role/[\w+=,.@/-]+")

S3_ACTIONS = {
    "HeadObject": ["GetObject"], "SelectObjectContent": ["GetObject"],
    "HeadBucket": ["ListBucket"], "ListObjects": ["ListBucket"], "ListObjectsV2": ["ListBucket"],
    "ListObjectVersions": ["ListBucketVersions"], "ListBuckets": ["ListAllMyBuckets"],
    "CopyObject": ["PutObject"], "CreateMultipartUpload": ["PutObject"], "UploadPart": ["PutObject"],
    "UploadPartCopy": ["PutObject"], "CompleteMultipartUpload": ["PutObject"], "PostObject": ["PutObject"],
    "DeleteObjects": ["DeleteObject"], "ListParts": ["ListMultipartUploadParts"],
    "ListMultipartUploads": ["ListBucketMultipartUploads"],
    "GetObjectLockConfiguration": ["GetBucketObjectLockConfiguration"],
    "PutObjectLockConfiguration": ["PutBucketObjectLockConfiguration"],
    "GetObjectLockLegalHold": ["GetObjectLegalHold"], "PutObjectLockLegalHold": ["PutObjectLegalHold"],
    "GetObjectLockRetention": ["GetObjectRetention"], "PutObjectLockRetention": ["PutObjectRetention"],
    "GetBucketEncryption": ["GetEncryptionConfiguration"],
    "PutBucketEncryption": ["PutEncryptionConfiguration"],
    "DeleteBucketEncryption": ["PutEncryptionConfiguration"],
    "GetBucketLifecycle": ["GetLifecycleConfiguration"],
    "GetBucketLifecycleConfiguration": ["GetLifecycleConfiguration"],
    "PutBucketLifecycle": ["PutLifecycleConfiguration"],
    "PutBucketLifecycleConfiguration": ["PutLifecycleConfiguration"],
    "DeleteBucketLifecycle": ["PutLifecycleConfiguration"],
    "GetBucketReplication": ["GetReplicationConfiguration"],
    "PutBucketReplication": ["PutReplicationConfiguration"],
    "DeleteBucketReplication": ["PutReplicationConfiguration"],
    "GetPublicAccessBlock": ["GetBucketPublicAccessBlock"],
    "PutPublicAccessBlock": ["PutBucketPublicAccessBlock"],
    "DeletePublicAccessBlock": ["PutBucketPublicAccessBlock"],
    "GetBucketAccelerateConfiguration": ["GetAccelerateConfiguration"],
    "PutBucketAccelerateConfiguration": ["PutAccelerateConfiguration"],
    "GetBucketNotificationConfiguration": ["GetBucketNotification"],
    "PutBucketNotificationConfiguration": ["PutBucketNotification"],
    "DeleteBucketTagging": ["PutBucketTagging"], "DeleteBucketCors": ["PutBucketCORS"],
    "GetBucketCors": ["GetBucketCORS"], "PutBucketCors": ["PutBucketCORS"],
    **{f"{v}Bucket{n}Configuration{s}": [f"{'Put' if v in ('Put', 'Delete') else 'Get'}{n}Configuration"]
       for n in ("Analytics", "Inventory", "Metrics") for v in ("Get", "Put", "Delete", "List")
       for s in ("", "s")},
}
OTHER_ACTIONS = {
    ("lambda", "Invoke"): ["lambda:InvokeFunction"],
    ("dynamodb", "TransactGetItems"): ["dynamodb:GetItem"],
    ("dynamodb", "TransactWriteItems"): [
        "dynamodb:PutItem", "dynamodb:UpdateItem", "dynamodb:DeleteItem", "dynamodb:ConditionCheckItem"],
    ("dynamodb", "ExecuteStatement"): [
        "dynamodb:PartiQLSelect", "dynamodb:PartiQLInsert", "dynamodb:PartiQLUpdate", "dynamodb:PartiQLDelete"],
    ("sns", "PublishBatch"): ["sns:Publish"],
    ("sqs", "SendMessageBatch"): ["sqs:SendMessage"], ("sqs", "DeleteMessageBatch"): ["sqs:DeleteMessage"],
    ("sqs", "ChangeMessageVisibilityBatch"): ["sqs:ChangeMessageVisibility"],
    ("kms", "ReEncrypt"): ["kms:ReEncryptFrom", "kms:ReEncryptTo"],
    ("cloudfront", "CreateDistributionWithTags"): ["cloudfront:CreateDistribution", "cloudfront:TagResource"],
}
OTHER_ACTIONS[("dynamodb", "BatchExecuteStatement")] = OTHER_ACTIONS[("dynamodb", "ExecuteTransaction")] = \
    OTHER_ACTIONS[("dynamodb", "ExecuteStatement")]


def actions_for(event: dict) -> list[str]:
    """IAM actions a CloudTrail event needed. Empty when we cannot tell."""
    svc = catalog.prefix_for_source(event.get("eventSource", ""))
    name = _SUFFIX.sub("", event.get("eventName", ""))
    params = event.get("requestParameters") or {}
    if svc == "s3":
        acts = [f"s3:{a}" for a in S3_ACTIONS.get(name, [name])]
        if params.get("versionId") and name in ("GetObject", "HeadObject", "DeleteObject"):
            acts = ["s3:DeleteObjectVersion" if name == "DeleteObject" else "s3:GetObjectVersion"]
        if name in ("PutObject", "CopyObject", "CreateMultipartUpload"):
            if any(k.startswith(("x-amz-acl", "x-amz-grant")) for k in params):
                acts.append("s3:PutObjectAcl")
            if "x-amz-tagging" in params:
                acts.append("s3:PutObjectTagging")
    else:
        acts = OTHER_ACTIONS.get((svc, name), [f"{svc}:{name}"])
    acts = [c for c in map(catalog.canonical, acts) if c]
    if not acts:
        return []
    if svc == "sts" and name.startswith("AssumeRole"):
        if params.get("tags"):
            acts.append("sts:TagSession")
        if params.get("sourceIdentity"):
            acts.append("sts:SetSourceIdentity")
    if svc == "ec2" and params.get("tagSpecificationSet"):
        acts.append("ec2:CreateTags")
    return acts


def _strings(value):
    if isinstance(value, str):
        yield value
    elif isinstance(value, dict):
        for v in value.values():
            yield from _strings(v)
    elif isinstance(value, list):
        for v in value:
            yield from _strings(v)


def _derived_arns(svc: str, event: dict) -> list[str]:
    """ARNs implied by the request, for the common services that log names instead of ARNs."""
    p = event.get("requestParameters") or {}
    region, acct = event.get("awsRegion", "*"), event.get("recipientAccountId") or "*"
    base = f"arn:aws:{svc}:{region}:{acct}:"
    get = p.get

    def full(value, prefix):
        return value if value.startswith("arn:") else base + prefix + value

    if svc == "s3" and get("bucketName"):
        bucket = f"arn:aws:s3:::{p['bucketName']}"
        return [bucket] + ([f"{bucket}/{p['key']}"] if get("key") else [])
    if svc == "dynamodb":
        names = [get("tableName")] if get("tableName") else list(get("requestItems") or {})
        out = [full(n, "table/") for n in names]
        return [f"{out[0]}/index/{p['indexName']}", *out] if get("indexName") and out else out
    if svc == "lambda" and get("functionName"):
        return [full(get("functionName"), "function:")]
    if svc == "sqs":
        if get("queueUrl"):
            return [base + get("queueUrl").rstrip("/").rsplit("/", 1)[-1]]
        return [base + get("queueName")] if get("queueName") else []
    if svc == "sns":
        return [a for a in (get("topicArn"), get("targetArn")) if a] or (
            [base + get("name")] if get("name") else [])
    if svc == "secretsmanager" and get("secretId"):
        sid = get("secretId")
        return [sid] if sid.startswith("arn:") else [f"{base}secret:{sid}-??????"]
    if svc == "ssm":
        names = [get("name")] if isinstance(get("name"), str) else get("names") or []
        return [full(n, "parameter/").replace("parameter//", "parameter/") for n in names]
    if svc == "logs" and get("logGroupName"):
        group = f"{base}log-group:{p['logGroupName']}"
        return [f"{group}:log-stream:{p['logStreamName']}"] if get("logStreamName") else [f"{group}:*", group]
    if svc == "kinesis" and get("streamName"):
        return [base + "stream/" + get("streamName")]
    if svc == "ecr" and get("repositoryName"):
        return [base + "repository/" + get("repositoryName")]
    if svc == "iam":
        for key, kind in (("roleName", "role"), ("userName", "user"), ("groupName", "group"),
                          ("instanceProfileName", "instance-profile")):
            if get(key):
                return [f"arn:aws:iam::{acct}:{kind}/{p[key]}"]
        return [get("policyArn")] if get("policyArn") else []
    if svc == "sts" and get("roleArn"):
        return [get("roleArn")]
    if svc == "kms" and str(get("keyId", "")).startswith("arn:") and ":key/" in get("keyId"):
        return [get("keyId")]
    if svc == "ec2":
        items = ((get("instancesSet") or {}).get("items") or []) if isinstance(get("instancesSet"), dict) else []
        return [base + "instance/" + i["instanceId"] for i in items if i.get("instanceId")]
    return []


def resources_for(event: dict, action: str) -> list[str | None]:
    """Resources the action touched. [None] means the log does not say."""
    shapes = catalog.resource_patterns(action)
    if not shapes:
        return ["*"]
    from .iam import match_resource
    svc = catalog.prefix_for_source(event.get("eventSource", ""))
    named = [r["ARN"] for r in event.get("resources") or [] if r.get("ARN")]
    hits = [a for a in dict.fromkeys(named + _derived_arns(svc, event))
            if any(match_resource(s, a) for s in shapes)]
    if svc == "s3":  # arn:aws:s3:::*  also matches object ARNs, so choose by the action's own shape
        wants_object = any("/*" in s and ":::" in s for s in shapes)
        hits = [h for h in hits if ("/" in h.split(":::")[-1]) == wants_object]
    return hits or [None]


@dataclass
class Usage:
    """Counts of (principal, action, resource), small enough to keep for any log size."""
    seen: Counter = field(default_factory=Counter)
    first: dict = field(default_factory=dict)
    last: dict = field(default_factory=dict)
    unmapped: dict = field(default_factory=lambda: defaultdict(Counter))
    anonymous: Counter = field(default_factory=Counter)
    events: int = 0
    denied: int = 0
    malformed: int = 0
    start: str = "9999"
    end: str = ""

    def add(self, principal, action, resource, when):
        key = (principal, action, resource)
        self.seen[key] += 1
        self.first[key] = min(self.first.get(key, "9999"), when)
        self.last[key] = max(self.last.get(key, ""), when)

    def merge(self, other: "Usage"):
        self.seen.update(other.seen)
        for k, v in other.first.items():
            self.first[k] = min(self.first.get(k, "9999"), v)
        for k, v in other.last.items():
            self.last[k] = max(self.last.get(k, ""), v)
        for p, c in other.unmapped.items():
            self.unmapped[p].update(c)
        self.anonymous.update(other.anonymous)
        self.events += other.events
        self.denied += other.denied
        self.malformed += other.malformed
        self.start, self.end = min(self.start, other.start), max(self.end, other.end)

    def by_principal(self) -> dict:
        out = defaultdict(lambda: defaultdict(set))
        for p, a, r in self.seen:
            out[p][a].add(r)
        return out

    def before(self, cutoff: str) -> "Usage":
        """The usage a run on `cutoff` would have seen, for back-testing."""
        out = Usage(events=self.events, start=self.start, end=cutoff, unmapped=self.unmapped,
                    anonymous=self.anonymous)
        for k, v in self.first.items():
            if v < cutoff:
                out.seen[k], out.first[k], out.last[k] = self.seen[k], v, min(self.last[k], cutoff)
        return out

    @property
    def days(self) -> float:
        if not self.end or self.start == "9999":
            return 0.0
        from datetime import datetime
        parse = lambda s: datetime.fromisoformat(s.replace("Z", "+00:00"))
        return (parse(self.end) - parse(self.start)).total_seconds() / 86400


def principal_of(event: dict) -> str | None:
    ident = event.get("userIdentity") or {}
    kind = ident.get("type")
    if kind == "AssumedRole":
        issuer = (ident.get("sessionContext") or {}).get("sessionIssuer") or {}
        return issuer.get("arn")
    if kind == "IAMUser":
        return ident.get("arn")
    return None


def _consume(usage: Usage, event: dict):
    usage.events += 1
    when = event.get("eventTime", "")
    if when:
        usage.start, usage.end = min(usage.start, when), max(usage.end, when)
    ident = event.get("userIdentity") or {}
    code = event.get("errorCode") or ""
    if any(d in code for d in DENIED):
        usage.denied += 1  # a refused call never needed the permission
        return
    if ident.get("accountId") == "anonymous" or ident.get("principalId") == "anonymous":
        for r in resources_for(event, "s3:GetObject"):
            if r:
                usage.anonymous[r.split("/")[0]] += 1
        return
    who = principal_of(event)
    if not who:
        return
    acts = actions_for(event)
    svc = catalog.prefix_for_source(event.get("eventSource", ""))
    if not acts:
        usage.unmapped[who][svc] += 1
        return
    for action in acts:
        for res in resources_for(event, action):
            usage.add(who, action, res, when)
    params = event.get("requestParameters")
    if svc == "s3" and isinstance(params, dict) and params.get("x-amz-copy-source"):
        source = params["x-amz-copy-source"].lstrip("/").split("?")[0]
        usage.add(who, "s3:GetObject", f"arn:aws:s3:::{source}", when)
    if svc not in ("iam", "sts") and not event.get("readOnly", False) and params:
        # iam:PassRole is never logged; the role handed over in the request is the evidence.
        roles = {m for s in _strings(params) for m in _ROLE.findall(s)}
        profile = params.get("iamInstanceProfile") if isinstance(params, dict) else None
        if roles:
            for role in roles:
                usage.add(who, "iam:PassRole", role, when)
        elif profile:
            name = profile.get("name") or str(profile.get("arn", "")).rsplit("/", 1)[-1]
            usage.add(who, "iam:PassRole", f"instance-profile:{name}", when)
    elif svc == "iam" and event.get("eventName") == "AddRoleToInstanceProfile" and params.get("roleName"):
        usage.add(who, "iam:PassRole",
                  f"arn:aws:iam::{event.get('recipientAccountId', '*')}:role/{params['roleName']}", when)


def _records(path: Path):
    """Yield events from CloudTrail's {"Records": []}, a JSON list, or one event per line."""
    opener = gzip.open if path.suffix == ".gz" else open
    with opener(path, "rt", encoding="utf-8") as fh:
        if path.name.removesuffix(".gz").endswith((".jsonl", ".ndjson")):
            for line in fh:
                if line.strip():
                    try:
                        yield json.loads(line)
                    except ValueError:
                        yield None
            return
        data = json.load(fh)
    yield from data.get("Records", []) if isinstance(data, dict) else data


def read_file(path: Path) -> Usage:
    usage = Usage()
    try:
        for event in _records(path):
            if not isinstance(event, dict):
                usage.malformed += 1
                continue
            try:
                _consume(usage, event)
            except (AttributeError, TypeError, KeyError, ValueError):
                usage.malformed += 1
    except (OSError, ValueError, EOFError):
        usage.malformed += 1
    return usage


def _pack(usage: Usage):
    usage.unmapped = defaultdict(Counter, usage.unmapped)
    return usage


def _read_packed(path: Path) -> dict:
    u = read_file(path)
    d = dict(u.__dict__)
    d["unmapped"] = dict(u.unmapped)
    return d


def read_logs(source: Path, workers: int = 1) -> Usage:
    """Read one file or a folder tree of CloudTrail files."""
    source = Path(source)
    if source.is_file():
        files = [source]
    else:
        files = sorted(p for p in source.rglob("*")
                       if p.name.endswith((".json", ".json.gz", ".jsonl", ".jsonl.gz", ".ndjson")))
    total = Usage()
    if workers > 1 and len(files) > 1:
        with ProcessPoolExecutor(workers) as pool:
            for d in pool.map(_read_packed, files, chunksize=max(1, len(files) // (workers * 8))):
                total.merge(_pack(Usage(**d)))
    else:
        for f in files:
            total.merge(read_file(f))
    return total
