"""Moto's server, with the real resource name of each call handed to its IAM check.

Moto can check a call's resource, but for most services it passes "*" because it does
not work the name out. A policy that names one table then fails for that table too. This
fills in the name for the services the lab uses, straight from the request. Moto's own
policy check stays as it is. A call whose resource is not known here keeps "*", so only a
policy for every resource allows it.
"""
from __future__ import annotations

import re
from urllib.parse import unquote

from moto.awslambda.responses import LambdaResponse
from moto.dynamodb.responses import DynamoHandler
from moto.iam.responses import IamResponse
from moto.secretsmanager.models import secretsmanager_backends
from moto.secretsmanager.responses import SecretsManagerResponse
from moto.server import main
from moto.sns.responses import SNSResponse
from moto.sqs.responses import SQSResponse
from moto.ssm.responses import SimpleSystemManagerResponse
from moto.sts.responses import TokenResponse


def arn(self, service: str, name: str, region: bool = True) -> str:
    return f"arn:aws:{service}:{self.region if region else ''}:{self.current_account}:{name}"


def table(self) -> str:
    name = self._get_param("TableName")
    return arn(self, "dynamodb", f"table/{name}") if name else "*"


def secret(self) -> str:
    wanted = self._get_param("SecretId")
    for s in secretsmanager_backends[self.current_account][self.region].secrets.values():
        if wanted in (s.name, s.arn):
            return s.arn
    return "*"


def function(self) -> str:
    found = re.search(r"/functions/([^/?]+)", unquote(self.raw_path or self.path))
    return arn(self, "lambda", f"function:{found[1]}") if found else "*"


def identity(self) -> str:
    for kind in ("Role", "User", "Group"):
        if name := self._get_param(f"{kind}Name"):
            return arn(self, "iam", f"{kind.lower()}/{name}", region=False)
    return self._get_param("PolicyArn") or "*"


def queue(self) -> str:
    name = (self._get_param("QueueUrl") or "").rsplit("/", 1)[-1] or self._get_param("QueueName")
    return arn(self, "sqs", name) if name else "*"


def parameter(self) -> str:
    name = self._get_param("Name")
    return arn(self, "ssm", f"parameter/{name.lstrip('/')}") if name else "*"


for response, resource in ((DynamoHandler, table), (SecretsManagerResponse, secret), (LambdaResponse, function),
                           (IamResponse, identity), (SNSResponse, lambda self: self._get_param("TopicArn") or "*"),
                           (SQSResponse, queue), (SimpleSystemManagerResponse, parameter),
                           (TokenResponse, lambda self: self._get_param("RoleArn") or "*")):
    response._determine_resource = resource

if __name__ == "__main__":
    main()
