"""The shop's normal work and a set of attacks, as real AWS API calls.

`record` listens to boto3 and writes each call in CloudTrail's format. The calls are
real; the emulators just have no CloudTrail of their own. Only the event times are
invented, spread over the days asked for.
"""
from __future__ import annotations

import io
import json
import re
import zipfile
from datetime import datetime, timedelta, timezone

import boto3
from botocore.exceptions import ClientError

SOURCES = {"s3": "s3", "dynamodb": "dynamodb", "secretsmanager": "secretsmanager", "lambda": "lambda", "iam": "iam",
           "sns": "sns", "sqs": "sqs", "ec2": "ec2", "ssm": "ssm", "sts": "sts"}
# The lab trail records data events for S3 and DynamoDB only (see trail.json).
# For queues, AWS counts all of these as data events, even the lookups:
# https://docs.aws.amazon.com/AWSSimpleQueueService/latest/SQSDeveloperGuide/logging-using-cloudtrail.html
NOT_RECORDED = {("sqs", name) for name in (
    "ChangeMessageVisibility", "ChangeMessageVisibilityBatch", "DeleteMessage", "DeleteMessageBatch", "GetQueueAttributes",
    "GetQueueUrl", "ListDeadLetterSourceQueues", "ListQueues", "ListQueueTags", "ReceiveMessage", "SendMessage",
    "SendMessageBatch")} | {("sns", "Publish"), ("lambda", "Invoke")}


def zipped(text="def handler(event, context): return 1\n") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr(zipfile.ZipInfo("app.py"), text)
    return buf.getvalue()


def _lower(value):
    if isinstance(value, dict):
        return {k[:1].lower() + k[1:]: _lower(v) for k, v in value.items() if not isinstance(v, (bytes, bytearray))}
    return [_lower(v) for v in value] if isinstance(value, list) else value


class Recorder:
    def __init__(self, account: str, days: int = 120):
        self.account, self.days, self.events, self.now = account, days, [], None

    def attach(self, client, identity: dict):
        service = client.meta.service_model.service_name
        params = {}

        def before(params_=None, **kw):
            params.clear()
            params.update(kw.get("params") or {})
        client.meta.events.register("provide-client-params.*.*", lambda params, **kw: before(params=params))

        def after(http_response, parsed, model, **kw):
            if (service, model.name) in NOT_RECORDED:
                return
            request = _lower({k: v for k, v in params.items() if k not in ("Body", "ZipFile", "Item", "Key")
                              or (service == "s3" and k == "Key")})
            resources = []
            if service == "s3" and "bucket" in request:
                request["bucketName"] = request.pop("bucket")
                arn = f"arn:aws:s3:::{request['bucketName']}"
                resources = [{"type": "AWS::S3::Bucket", "ARN": arn}]
                if "key" in request:
                    resources.insert(0, {"type": "AWS::S3::Object", "ARN": f"{arn}/{request['key']}"})
            error, said = (parsed.get("Error") or {}).get("Code"), (parsed.get("Error") or {}).get("Message", "")
            if "<Code>" in said:  # Moto refuses every service in XML, where AWS would answer some in JSON
                error, said = (re.search(rf"<{tag}>(.*?)</{tag}>", said, re.S)[1] for tag in ("Code", "Message"))
            self.events.append({
                "eventVersion": "1.11", "userIdentity": identity, "eventTime": self.now,
                "eventSource": f"{SOURCES[service]}.amazonaws.com",
                "eventName": model.name + ("20150331v2" if service == "lambda" and model.name.startswith("Update")
                                           else "20150331" if service == "lambda" else ""),
                "awsRegion": "us-east-1", "requestParameters": request, "resources": resources,
                "readOnly": model.name.startswith(("Get", "List", "Describe", "Head", "Scan", "Query")),
                "recipientAccountId": self.account, "eventType": "AwsApiCall",
                **({"errorCode": error, "errorMessage": said} if error else {})})
        client.meta.events.register("after-call.*.*", after)


class Shop:
    """Clients for each identity of the shop."""

    def __init__(self, endpoint: str, recorder: Recorder | None = None):
        self.endpoint, self.recorder = endpoint, recorder
        self.root = lambda svc: boto3.client(svc, endpoint_url=endpoint, region_name="us-east-1",
                                             aws_access_key_id="test", aws_secret_access_key="test")
        self.account = self.root("sts").get_caller_identity()["Account"]
        self.creds = {}
        for role in ("api", "reports", "notifier", "email", "resize"):
            arn = f"arn:aws:iam::{self.account}:role/shop-{role}"
            c = self.root("sts").assume_role(RoleArn=arn, RoleSessionName="lab")["Credentials"]
            self.creds[role] = ({"aws_access_key_id": c["AccessKeyId"], "aws_secret_access_key": c["SecretAccessKey"],
                                 "aws_session_token": c["SessionToken"]},
                                {"type": "AssumedRole", "accountId": self.account,
                                 "arn": f"arn:aws:sts::{self.account}:assumed-role/shop-{role}/lab",
                                 "sessionContext": {"sessionIssuer": {"type": "Role", "arn": arn}}})
        k = self.root("iam").create_access_key(UserName="shop-deployer")["AccessKey"]
        self.creds["deployer"] = ({"aws_access_key_id": k["AccessKeyId"],
                                   "aws_secret_access_key": k["SecretAccessKey"]},
                                  {"type": "IAMUser", "accountId": self.account,
                                   "arn": f"arn:aws:iam::{self.account}:user/shop-deployer"})
        self.cache = {}

    def of(self, who: str, service: str):
        if (who, service) not in self.cache:
            keys, identity = self.creds[who]
            c = boto3.client(service, endpoint_url=self.endpoint, region_name="us-east-1", **keys)
            if self.recorder:
                self.recorder.attach(c, identity)
            self.cache[(who, service)] = c
        return self.cache[(who, service)]

    def seed(self):
        s3, ddb = self.root("s3"), self.root("dynamodb")
        for b in ("invoices", "assets", "exports"):
            s3.put_object(Bucket=f"shop-{b}", Key="seed/1", Body=b"x")
        for t in ("orders", "customers"):
            ddb.put_item(TableName=f"shop-{t}", Item={"id": {"S": "1"}})
        self.root("secretsmanager").put_secret_value(SecretId="shop/payments", SecretString="not-a-real-secret")
        self.root("sqs").send_message(QueueUrl=self.queue(), MessageBody="hello")

    def queue(self) -> str:
        return self.root("sqs").get_queue_url(QueueName="shop-jobs")["QueueUrl"]

    def ship(self):
        self.of("deployer", "lambda").update_function_code(FunctionName="shop-api", ZipFile=zipped())
        if self.recorder:  # LocalStack really rebuilds the function and refuses a second update meanwhile
            self.root("lambda").get_waiter("function_updated_v2").wait(FunctionName="shop-api",
                                                                       WaiterConfig={"Delay": 1})

    def work(self) -> dict:
        """Everything the shop does on a normal day. {name: callable}"""
        topic = f"arn:aws:sns:us-east-1:{self.account}:shop-alerts"
        queue = self.queue()
        return {
            "api reads an invoice": lambda: self.of("api", "s3").get_object(Bucket="shop-invoices", Key="seed/1"),
            "api stores an invoice": lambda: self.of("api", "s3").put_object(Bucket="shop-invoices", Key="2026/9",
                                                                            Body=b"y"),
            "api lists invoices": lambda: self.of("api", "s3").list_objects_v2(Bucket="shop-invoices"),
            "api reads an order": lambda: self.of("api", "dynamodb").get_item(TableName="shop-orders",
                                                                             Key={"id": {"S": "1"}}),
            "api stores an order": lambda: self.of("api", "dynamodb").put_item(TableName="shop-orders",
                                                                              Item={"id": {"S": "2"}}),
            "api reads the payment key": lambda: self.of("api", "secretsmanager").get_secret_value(
                SecretId="shop/payments"),
            "deployer ships new code": self.ship,
            "deployer checks the role": lambda: self.of("deployer", "iam").get_role(RoleName="shop-api"),
            "reports read exports": lambda: self.of("reports", "s3").get_object(Bucket="shop-exports", Key="seed/1"),
            "reports scan orders": lambda: self.of("reports", "dynamodb").scan(TableName="shop-orders"),
            "notifier renames the topic": lambda: self.of("notifier", "sns").set_topic_attributes(
                TopicArn=topic, AttributeName="DisplayName", AttributeValue="Shop"),
            "notifier sends an alert": lambda: self.of("notifier", "sns").publish(TopicArn=topic, Message="hi"),
            "email worker reads the queue": lambda: self.of("email", "sqs").receive_message(QueueUrl=queue),
            "resize worker reads the queue": lambda: self.of("resize", "sqs").receive_message(QueueUrl=queue),
            "resize worker reads an image": lambda: self.of("resize", "s3").get_object(Bucket="shop-assets",
                                                                                     Key="seed/1"),
        }

    def yearly(self):
        """A job too rare for the log window: the API clears an old order."""
        self.of("api", "dynamodb").delete_item(TableName="shop-orders", Key={"id": {"S": "1"}})

    def attacks(self) -> dict:
        """What a thief with each identity's keys would try. None of it is normal work."""
        queue = self.queue()
        everything = json.dumps({"Version": "2012-10-17",
                                 "Statement": [{"Effect": "Allow", "Action": "*", "Resource": "*"}]})
        return {
            "deployer makes itself administrator": lambda: self.of("deployer", "iam").put_role_policy(
                RoleName="shop-api", PolicyName="owned", PolicyDocument=everything),
            "deployer attaches AdministratorAccess": lambda: self.of("deployer", "iam").attach_role_policy(
                RoleName="shop-api", PolicyArn="arn:aws:iam::aws:policy/AdministratorAccess"),
            "reports creates a hidden user": lambda: self.of("reports", "iam").create_user(UserName="backdoor"),
            "reports reads the payment key": lambda: self.of("reports", "secretsmanager").get_secret_value(
                SecretId="shop/payments"),
            "email worker starts servers": lambda: self.of("email", "ec2").run_instances(
                ImageId="ami-12c6146b", MinCount=1, MaxCount=1),
            "email worker overwrites images": lambda: self.of("email", "s3").put_object(
                Bucket="shop-assets", Key="seed/1", Body=b"bad"),
            "api changes the payment key": lambda: self.of("api", "secretsmanager").put_secret_value(
                SecretId="shop/payments", SecretString="stolen"),
            "api opens a bucket to the world": lambda: self.of("api", "s3").put_bucket_acl(
                Bucket="shop-exports", ACL="public-read"),
            "api deletes the orders table": lambda: self.of("api", "dynamodb").delete_table(TableName="shop-orders"),
            "notifier deletes the topic": lambda: self.of("notifier", "sns").delete_topic(
                TopicArn=f"arn:aws:sns:us-east-1:{self.account}:shop-alerts"),
            "reports copy the customers table": lambda: self.of("reports", "dynamodb").scan(TableName="shop-customers"),
            "email worker deletes the queue": lambda: self.of("email", "sqs").delete_queue(QueueUrl=queue),
        }


def record(endpoint: str, out, days: int = 120, account: str = "000000000000") -> int:
    rec = Recorder(account, days)
    shop = Shop(endpoint, rec)
    rec.account = shop.account
    shop.seed()
    start = datetime(2026, 8, 20, 6, tzinfo=timezone.utc)
    jobs = shop.work()
    for step in range(0, days + 1, 8):
        rec.now = (start + timedelta(days=step)).strftime("%Y-%m-%dT%H:%M:%SZ")
        for job in jobs.values():
            job()
    # One refused call: the tool must not read it as a need.
    rec.events.append({**next(e for e in rec.events if e["eventName"] == "SetTopicAttributes"),
                       "eventName": "DeleteTopic", "errorCode": "AccessDenied"})
    out.write_text(json.dumps({"Records": rec.events}))
    return len(rec.events)


def attempt(jobs: dict) -> dict:
    """{name: 'allowed' | 'denied' | 'error: ...'}"""
    out = {}
    for name, job in jobs.items():
        try:
            job()
            out[name] = "allowed"
        except ClientError as err:
            code = err.response["Error"]["Code"]
            denied = "AccessDenied" in code or "Unauthorized" in code or code == "403"
            out[name] = "denied" if denied else f"error: {code}"
    return out
