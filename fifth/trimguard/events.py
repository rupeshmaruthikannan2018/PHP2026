"""Read CloudTrail files and reduce them to who used which permission on what."""
from __future__ import annotations

import re
from collections import Counter, defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, field
from datetime import date, datetime
from functools import lru_cache
from pathlib import Path

from . import catalog, logs

_TAG_KEYS = {"tag", "tags", "taglist", "tagset", "hostedzonetags"}
DENIED = ("AccessDenied", "UnauthorizedOperation", "AuthorizationError", "NotAuthorized")
_SUFFIX = re.compile(r"(20\d{6}(_\d+)?(v\d+)?)$")  # Lambda: CreateFunction20150331, ...20150331v2
_REFUSED = re.compile(r"not authorized to perform: ([\w-]+:\w+)(?: on resource: (arn:\S+))?")
_NOT_OURS = re.compile(r"with an explicit deny|because no (service control|resource control|session|VPC endpoint) policy "
                       r"allows|because no permissions boundary allows")
_OWN_DENY = re.compile(r"with an explicit deny in an? identity-based policy")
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
    "DeleteBucketPublicAccessBlock": ["PutBucketPublicAccessBlock"],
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


def tag_actions(action: str, params: dict) -> list[str]:
    """Creating something with tags also needs the service's tagging permission.

    AWS checks it but writes no event for it, so the tags in the request are the evidence.
    """
    svc, _, name = action.partition(":")
    if svc in ("s3", "ec2", "sts") or not any(k.lower() in _TAG_KEYS and v for k, v in params.items()):
        return []
    adders = [a for a in _taggers(svc) if a != action]
    if svc == "iam":  # iam:CreateRole goes with iam:TagRole
        adders = [a for a in adders if a == "iam:Tag" + re.sub("^(Create|Upload)", "", name)]
    return adders


@lru_cache(None)
def _taggers(svc: str) -> tuple:
    return tuple(a for a in catalog.all_actions() if a.startswith(svc + ":") and catalog.level(a) == "T"
                 and catalog.visibility(a)[0] != catalog.NEVER
                 and a.split(":")[1].startswith(("Tag", "AddTags", "CreateTags", "CreateOrUpdateTags")))


def partition(region: str) -> str:
    return "aws-cn" if region.startswith("cn-") else "aws-us-gov" if region.startswith("us-gov-") else "aws"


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
    return acts + tag_actions(acts[0], params)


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
    region, acct = event.get("awsRegion") or "*", event.get("recipientAccountId") or "*"
    part = f"arn:{partition(region)}"
    base = f"{part}:{svc}:{region}:{acct}:"
    get = p.get

    def full(value, prefix):
        return value if value.startswith("arn:") else base + prefix + value

    if svc == "s3" and get("bucketName"):
        bucket = f"{part}:s3:::{p['bucketName']}"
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
                return [f"{part}:iam::{acct}:{kind}/{p[key]}"]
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
    listed = [r for r in event.get("resources") or [] if isinstance(r, dict)]
    named = [r.get("ARN") or r["arn"] for r in listed if r.get("ARN") or r.get("arn")]
    hits = [a for a in dict.fromkeys(named + _derived_arns(svc, event))
            if any(match_resource(s, a) for s in shapes)]
    if svc == "s3":  # arn:aws:s3:::*  also matches object ARNs, so choose by the action's own shape
        wants_object = any("/*" in s and ":::" in s for s in shapes)
        hits = [h for h in hits if ("/" in h.split(":::")[-1]) == wants_object]
    return hits or [None]


def _time(text: str) -> datetime:
    return datetime.fromisoformat(text.replace("Z", "+00:00"))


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
    nameless: int = 0  # calls by a role or user the event does not identify
    refused: dict = field(default_factory=dict)  # (principal, action, resource) -> last time it was refused
    dates: set = field(default_factory=set)  # days with at least one event, YYYY-MM-DD
    regions: set = field(default_factory=set)
    shown_since: dict = field(default_factory=dict)  # data event type -> first time the log holds one
    barred: dict = field(default_factory=dict)  # (principal, action) -> last time a Deny of its own stopped it
    worn: dict = field(default_factory=dict)  # role ARN -> last time anybody, or an AWS service, took it on
    born: dict = field(default_factory=dict)  # ARN of a role or user -> when it was made, if the log shows that
    active: dict = field(default_factory=dict)  # principal -> days on which it did something, YYYY-MM-DD
    recorded: int = 0  # events that a trail wrote, whose settings decide what is missing
    looked_up: bool = False  # some of it comes from the event history, which is kept per Region
    aliases: dict = field(default_factory=dict)  # another name of a principal -> the one used here
    start: str = "9999"
    end: str = ""

    def add(self, principal, action, resource, when):
        key = (principal, action, resource)
        self.seen[key] += 1
        self.first[key] = min(self.first.get(key, "9999"), when)
        self.last[key] = max(self.last.get(key, ""), when)
        self.active.setdefault(principal, set()).add(when[:10])

    def merge(self, other: "Usage"):
        self.seen.update(other.seen)
        for k, v in other.refused.items():
            self.refused[k] = max(self.refused.get(k, ""), v)
        for k, v in other.barred.items():
            self.barred[k] = max(self.barred.get(k, ""), v)
        for k, v in other.born.items():
            self.born[k] = max(self.born.get(k, ""), v)
        for k, v in other.worn.items():
            self.worn[k] = max(self.worn.get(k, ""), v)
        for k, v in other.shown_since.items():
            self.shown_since[k] = min(self.shown_since.get(k, "9999"), v)
        for k, v in other.active.items():
            self.active.setdefault(k, set()).update(v)
        self.recorded += other.recorded
        self.aliases.update(other.aliases)
        self.dates |= other.dates
        self.regions |= other.regions
        self.looked_up |= other.looked_up
        self.nameless += other.nameless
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
                    anonymous=self.anonymous, dates=self.dates, regions=self.regions, looked_up=self.looked_up,
                    shown_since=self.shown_since, aliases=self.aliases)
        for k, v in self.first.items():
            if v < cutoff:
                out.seen[k], out.first[k], out.last[k] = self.seen[k], v, min(self.last[k], cutoff)
        out.active = {p: some for p, days in self.active.items() if (some := {d for d in days if d < cutoff})}
        return out

    def adopt(self, known) -> None:
        """Give calls whose event left out the role's path to the role of that name in `known` ARNs."""
        by_name = {(a.split(":")[4], a.rsplit("/", 1)[-1]): a for a in known if ":role/" in a}
        rename = {}
        for p in {k[0] for k in [*self.seen, *self.refused]} | set(self.unmapped):
            if p not in known and ":role/" in p and p.count("/") == 1:
                full = by_name.get((p.split(":")[4], p.rsplit("/", 1)[-1]))
                if full:
                    rename[p] = full
        self.rename(rename)

    def rename(self, rename: dict) -> None:
        """Give principals another name, joining what both names did."""
        if not rename:
            return
        old = Usage(seen=self.seen, first=self.first, last=self.last, refused=self.refused, unmapped=self.unmapped)
        self.seen, self.first, self.last = Counter(), {}, {}
        self.refused, self.unmapped = {}, defaultdict(Counter)
        for (p, a, r), n in old.seen.items():
            key = (rename.get(p, p), a, r)
            self.seen[key] += n
            self.first[key] = min(self.first.get(key, "9999"), old.first[(p, a, r)])
            self.last[key] = max(self.last.get(key, ""), old.last[(p, a, r)])
        for (p, a, r), when in old.refused.items():
            key = (rename.get(p, p), a, r)
            self.refused[key] = max(self.refused.get(key, ""), when)
        for p, c in old.unmapped.items():
            self.unmapped[rename.get(p, p)].update(c)
        for p in [p for p in self.active if p in rename]:
            days = self.active.pop(p)
            self.active.setdefault(rename[p], set()).update(days)

    def silence(self) -> tuple[int, str, str]:
        """The longest stretch with no event from anyone: (days, last day before it, first day after)."""
        days = sorted(self.dates)
        gaps = [((date.fromisoformat(b) - date.fromisoformat(a)).days - 1, a, b) for a, b in zip(days, days[1:])]
        return max(gaps, default=(0, "", ""))

    def since(self, moment: str) -> float:
        """Days from `moment` to the end of the log."""
        return (_time(self.end) - _time(moment)).total_seconds() / 86400

    @property
    def days(self) -> float:
        if not self.end or self.start == "9999":
            return 0.0
        return self.since(self.start)


def principal_of(event: dict) -> str | None:
    ident = event.get("userIdentity") or {}
    kind = ident.get("type")
    if kind in ("AssumedRole", "FederatedUser"):
        # A federated session acts with the permissions of the user who asked for it.
        issuer = (ident.get("sessionContext") or {}).get("sessionIssuer") or {}
        if issuer.get("arn"):
            return issuer["arn"]
        # Some events leave the issuer out. The session's ARN still names the role, without its path.
        parts = str(ident.get("arn") or "").split(":", 5)
        if len(parts) == 6 and parts[5].startswith("assumed-role/"):
            return f"{parts[0]}:{parts[1]}:iam::{parts[4]}:role/{parts[5].split('/')[1]}"
        return None
    if kind == "IAMUser":
        return ident.get("arn")
    return None


def _refusal(usage: Usage, event: dict, acts: list, when: str):
    """Remember what was refused. The error text names the exact permission, the event name may not."""
    who = principal_of(event)
    if not who:
        return
    said = _REFUSED.search(event.get("errorMessage") or "")
    action = catalog.canonical(said[1]) if said else None
    if _OWN_DENY.search(event.get("errorMessage") or ""):
        for a in [action] if action else acts[:1]:
            usage.barred[who, a] = max(usage.barred.get((who, a), ""), when)
    if _NOT_OURS.search(event.get("errorMessage") or ""):
        return  # adding a permission would not have changed the answer
    for a in [action] if action else acts[:1]:
        named = [said[2]] if said and said[2] else resources_for(event, a)
        for r in named:
            key = (who, a, r)
            usage.refused[key] = max(usage.refused.get(key, ""), when)


def _consume(usage: Usage, event: dict):
    usage.events += 1
    when = event.get("eventTime", "")
    if when:
        usage.start, usage.end = min(usage.start, when), max(usage.end, when)
        usage.dates.add(when[:10])
    if event.get("awsRegion"):
        usage.regions.add(event["awsRegion"])
    usage.looked_up |= event.get("lookedUp") is True
    usage.recorded += event.get("lookedUp") is not True
    ident = event.get("userIdentity") or {}
    acts = actions_for(event)
    for action in acts:
        kind, rtype = catalog.visibility(action)
        if kind == catalog.DATA_EVENT:
            usage.shown_since[rtype] = min(usage.shown_since.get(rtype, "9999"), when)
    code = event.get("errorCode") or ""
    if any(d in code for d in DENIED):
        usage.denied += 1  # a refused call never needed the permission
        _refusal(usage, event, acts, when)
        return
    if any(str(ident.get(k)).lower().startswith("anonymous") for k in ("accountId", "principalId")):
        for r in resources_for(event, "s3:GetObject"):
            if r:
                usage.anonymous[r.split("/")[0]] += 1
        return
    if str(event.get("eventName")).startswith("AssumeRole"):
        for role in {m for s in _strings([event.get("requestParameters"), (event.get("resources") or [])]) for m in _ROLE.findall(s)}:
            usage.worn[role] = max(usage.worn.get(role, ""), when)
    if event.get("eventName") in ("CreateRole", "CreateUser") and not code:
        kind = event["eventName"][6:].lower()
        made = ((event.get("responseElements") or {}).get(kind) or {}).get("arn")
        name = (event.get("requestParameters") or {}).get(f"{kind}Name")
        if made or name:
            usage.born[made or f"arn:{partition(event.get('awsRegion') or '')}:iam::{event.get('recipientAccountId')}:{kind}/{name}"] = when
    who = principal_of(event)
    if not who:
        usage.nameless += ident.get("type") in ("AssumedRole", "IAMUser", "FederatedUser")
        return
    svc = catalog.prefix_for_source(event.get("eventSource", ""))
    if not acts:
        usage.unmapped[who][svc] += 1
        usage.active.setdefault(who, set()).add(when[:10])
        return
    for action in acts:
        for res in resources_for(event, action):
            usage.add(who, action, res, when)
    params = event.get("requestParameters")
    if svc == "s3" and isinstance(params, dict) and params.get("x-amz-copy-source"):
        source = params["x-amz-copy-source"].lstrip("/").split("?")[0]
        usage.add(who, "s3:GetObject", f"arn:{partition(event.get('awsRegion') or '')}:s3:::{source}", when)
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
        part = partition(event.get("awsRegion") or "")
        usage.add(who, "iam:PassRole",
                  f"arn:{part}:iam::{event.get('recipientAccountId', '*')}:role/{params['roleName']}", when)


def read_file(path: Path, consume=_consume) -> Usage:
    usage = Usage()
    try:
        for event in logs.records(path):
            if not isinstance(event, dict):
                usage.malformed += 1
                continue
            try:
                consume(usage, event)
            except (AttributeError, TypeError, KeyError, ValueError):
                usage.malformed += 1
    except (OSError, ValueError, EOFError):
        usage.malformed += 1
    return usage


def _pack(usage: Usage):
    usage.unmapped = defaultdict(Counter, usage.unmapped)
    return usage


def _read_packed(job: tuple) -> dict:
    u = read_file(*job)
    d = dict(u.__dict__)
    d["unmapped"] = dict(u.unmapped)
    return d


def read_logs(source, workers: int = 1, consume=_consume) -> Usage:
    """Read one file, a folder tree or a list of files. `consume` knows one cloud's entries."""
    files = logs.files(source)
    total = Usage()
    if workers > 1 and len(files) > 1:
        with ProcessPoolExecutor(workers) as pool:
            jobs = [(f, consume) for f in files]
            for d in pool.map(_read_packed, jobs, chunksize=max(1, len(files) // (workers * 8))):
                total.merge(_pack(Usage(**d)))
    else:
        for f in files:
            total.merge(read_file(f, consume))
    return total
