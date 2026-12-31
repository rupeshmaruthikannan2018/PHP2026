"""What AWS actions exist, what they act on, and whether CloudTrail can show them."""
from __future__ import annotations

import gzip
import json
from functools import lru_cache
from pathlib import Path

DATA = Path(__file__).parent / "data"

MANAGEMENT, DATA_EVENT, NEVER, UNSURE = "management", "data", "never", "unsure"

# Actions CloudTrail records only when data events are switched on for that
# resource type. Source: "Logging data events" in the CloudTrail user guide and
# the CloudTrail page of each service.
DATA_EVENTS = {
    "s3": ("AWS::S3::Object", """AbortMultipartUpload DeleteObject DeleteObjectTagging DeleteObjectVersion
        DeleteObjectVersionTagging GetObject GetObjectAcl GetObjectAttributes GetObjectLegalHold
        GetObjectRetention GetObjectTagging GetObjectTorrent GetObjectVersion GetObjectVersionAcl
        GetObjectVersionAttributes GetObjectVersionTagging ListBucket ListBucketVersions
        ListMultipartUploadParts PutObject PutObjectAcl PutObjectLegalHold PutObjectRetention
        PutObjectTagging PutObjectVersionAcl PutObjectVersionTagging RestoreObject"""),
    "dynamodb": ("AWS::DynamoDB::Table", """BatchGetItem BatchWriteItem ConditionCheckItem DeleteItem GetItem
        PartiQLDelete PartiQLInsert PartiQLSelect PartiQLUpdate PutItem Query Scan UpdateItem
        GetRecords GetShardIterator"""),
    "lambda": ("AWS::Lambda::Function", "InvokeFunction InvokeAsync InvokeFunctionUrl"),
    "sqs": ("AWS::SQS::Queue", """ChangeMessageVisibility DeleteMessage GetQueueAttributes GetQueueUrl
        ListDeadLetterSourceQueues ListQueues ListQueueTags ReceiveMessage SendMessage"""),
    "sns": ("AWS::SNS::Topic", "Publish"),
    "kinesis": ("AWS::Kinesis::Stream", """GetRecords GetShardIterator ListShards PutRecord PutRecords
        SubscribeToShard"""),
    "logs": ("AWS::Logs::LogGroup", """PutLogEvents FilterLogEvents GetLogEvents GetLogRecord GetQueryResults
        StartQuery StopQuery StartLiveTail Unmask"""),
    "cloudwatch": ("AWS::CloudWatch::Metric", """PutMetricData GetMetricData GetMetricStatistics ListMetrics
        GetMetricWidgetImage"""),
    "xray": ("AWS::XRay::Trace", """PutTraceSegments PutTelemetryRecords GetSamplingRules GetSamplingTargets
        GetSamplingStatisticSummaries BatchGetTraces GetTraceSummaries GetServiceGraph GetTraceGraph"""),
    "events": ("AWS::Events::EventBus", "PutEvents"),
    "ssm": ("AWS::SSM::ManagedNode", "UpdateInstanceInformation PutComplianceItems PutInventory"),
    "states": ("AWS::StepFunctions::StateMachine", """GetActivityTask SendTaskFailure SendTaskHeartbeat
        SendTaskSuccess StartSyncExecution"""),
}
_DATA = {(s, a.lower()): t for s, (t, names) in DATA_EVENTS.items() for a in names.split()}

# Services whose split between management and data events was checked by hand.
# In any other service a missing event proves nothing, so it is never treated as proof.
CHECKED = set(DATA_EVENTS) | set("""iam sts kms ec2 rds ecr ecs eks secretsmanager autoscaling
    elasticloadbalancing cloudformation cloudtrail config athena glue route53 acm cloudfront guardduty
    organizations backup elasticache redshift efs elasticfilesystem budgets codebuild codepipeline
    codecommit wafv2 securityhub servicequotas access-analyzer application-autoscaling""".split())

# Recorded under another event name, so "no API with this name" does not mean "never recorded".
_RENAMED = {
    "s3": """ListAllMyBuckets GetAccelerateConfiguration PutAccelerateConfiguration GetAnalyticsConfiguration
        PutAnalyticsConfiguration GetBucketCORS PutBucketCORS GetBucketObjectLockConfiguration
        PutBucketObjectLockConfiguration GetBucketPublicAccessBlock PutBucketPublicAccessBlock
        GetEncryptionConfiguration PutEncryptionConfiguration GetInventoryConfiguration
        PutInventoryConfiguration GetLifecycleConfiguration PutLifecycleConfiguration
        GetMetricsConfiguration PutMetricsConfiguration GetReplicationConfiguration
        PutReplicationConfiguration ListBucketMultipartUploads GetBucketNotification PutBucketNotification
        GetBucketAcl PutBucketAcl""",
}
# No event of their own, but events.py infers them from the calls that use them.
INFERRED = {("iam", "passrole"), ("sts", "tagsession"), ("sts", "setsourceidentity"),
            ("kms", "reencryptfrom"), ("kms", "reencryptto")}
# Never recorded, and used without any other call to the same service: mounting a file system,
# reaching a cluster, cloning a repository, agents reporting in. Silence says nothing about these.
_SILENT = {
    "elasticfilesystem": "ClientMount ClientWrite ClientRootAccess Backup Restore ReplicationRead ReplicationWrite",
    "eks": "AccessKubernetesApi MutateViaKubernetesApi", "elasticache": "Connect",
    "codecommit": "GitPull GitPush", "lambda": "InvokeWebFunctionEndpoint ConnectMicrovm",
    "ecs": "Poll PutSystemLogEvents StartTelemetrySession", "ecr": "BatchImportUpstreamImage ReplicateImage",
    "events": "InvokeApiDestination PutWebhookEvents RetrieveConnectionCredentials",
    "states": "InvokeHTTPEndpoint RevealSecrets", "sts": "GetServiceBearerToken",
    "cloudwatch": "CallWithBearerToken", "logs": "CallWithBearerToken Link",
    "xray": "PutSpans PutSpansForIndexing CallWithBearerToken", "guardduty": "SendSecurityTelemetry",
    "backup": "CopyFromBackupVault CopyIntoBackupVault",
    "dynamodb": "ReadDataForReplication WriteDataForReplication ReplicateSettings",
    "glue": "PassConnection NotifyEvent ManagedConnector",
    "ssm": """ExecuteAPI GetManifest ListInstanceAssociations PutConfigurePackageResult RegisterManagedInstance
        RequestManagedInstanceRoleToken UpdateInstanceAssociationStatus UpdateManagedInstancePublicKey""",
}
SILENT = {f"{s}:{a}" for s, names in _SILENT.items() for a in names.split()}
_RENAMED_SET = {(s, a.lower()) for s, names in _RENAMED.items() for a in names.split()}


@lru_cache(None)
def _load():
    with gzip.open(DATA / "catalog.json.gz") as fh:
        return json.load(fh)


@lru_cache(None)
def managed_policies() -> dict:
    with gzip.open(DATA / "managed.json.gz") as fh:
        return json.load(fh)


def services() -> dict:
    return _load()["services"]


@lru_cache(None)
def _lower() -> dict:
    return {f"{s}:{a}".lower(): f"{s}:{a}" for s, d in services().items() for a in d["a"]}


@lru_cache(None)
def all_actions() -> tuple:
    return tuple(sorted(_lower().values()))


def canonical(action: str) -> str | None:
    """Official spelling of an action, or None when AWS has no such action."""
    return _lower().get(action.lower())


def level(action: str) -> str:
    """L list, R read, W write, T tagging, P permissions management."""
    svc, _, name = action.partition(":")
    return services()[svc]["a"][name][0]


def is_read(action: str) -> bool:
    return level(action) in "LR"


def passers() -> dict:
    """{service: operations that hand it a role to work as}, from the AWS service models."""
    return _load()["passers"]


def profile_passers() -> list[str]:
    """Actions that take an instance profile, which is how a role gets onto a machine."""
    return _load()["profiles"]


def resource_patterns(action: str) -> list[str]:
    """ARN shapes the action accepts. Empty means it only works with Resource "*"."""
    svc, _, name = action.partition(":")
    d = services()[svc]
    return [d["r"][t] for t in d["a"][name][1] if t in d["r"]]


def visibility(action: str) -> tuple[str, str | None]:
    """How CloudTrail records this action: (kind, data event resource type)."""
    svc, _, name = action.partition(":")
    key = (svc, name.lower())
    if key in _DATA:
        return DATA_EVENT, _DATA[key]
    if svc not in CHECKED:
        return UNSURE, None
    if services()[svc]["a"][name][2] or key in _RENAMED_SET or key in INFERRED:
        return MANAGEMENT, None
    return NEVER, None


_SOURCE = {
    "monitoring": "cloudwatch", "tagging": "tag", "states": "states", "email": "ses",
    "elasticfilesystem": "elasticfilesystem", "autoscaling": "autoscaling", "streams.dynamodb": "dynamodb",
}


def prefix_for_source(event_source: str) -> str:
    host = event_source.removesuffix(".amazonaws.com")
    if host in _SOURCE:
        return _SOURCE[host]
    if host in services():
        return host
    return _load()["sources"].get(host, host)
