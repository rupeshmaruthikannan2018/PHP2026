"""Time a run on generated input: python tools/benchmark.py --roles 500 --events 1000000"""
from __future__ import annotations

import argparse
import gzip
import json
import random
import resource
import sys
import tempfile
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from trimguard.engine import Inputs, run  # noqa: E402

CALLS = [("s3", "GetObject", lambda i: {"bucketName": f"b{i}", "key": "k"}),
         ("s3", "PutObject", lambda i: {"bucketName": f"b{i}", "key": "k"}),
         ("dynamodb", "GetItem", lambda i: {"tableName": f"t{i}"}),
         ("ec2", "DescribeInstances", lambda i: {}), ("kms", "Decrypt", lambda i: {})]


def make(root: Path, roles: int, events: int, per_file: int = 20000):
    tf = root / "tf"
    tf.mkdir()
    for i in range(roles):
        (tf / f"r{i}.tf").write_text(f'''
resource "aws_s3_bucket" "b{i}" {{
  bucket = "b{i}"
}}
resource "aws_iam_role" "r{i}" {{
  name = "r{i}"
}}
resource "aws_iam_role_policy" "r{i}" {{
  role = aws_iam_role.r{i}.name
  policy = jsonencode({{
    Statement = [
      {{ Effect = "Allow", Action = ["s3:*", "kms:*"], Resource = "*" }},
      {{ Effect = "Allow", Action = ["dynamodb:GetItem", "dynamodb:DeleteTable", "ec2:*"], Resource = "*" }},
    ]
  }})
}}
''')
    logs = root / "logs"
    logs.mkdir()
    rng = random.Random(1)
    start = datetime(2026, 8, 1, tzinfo=timezone.utc)
    for n in range(0, events, per_file):
        batch = []
        for k in range(n, min(events, n + per_file)):
            i = rng.randrange(roles)
            source, name, params = CALLS[rng.randrange(len(CALLS))]
            arn = f"arn:aws:iam::111122223333:role/r{i}"
            batch.append({"userIdentity": {"type": "AssumedRole", "sessionContext": {"sessionIssuer": {"arn": arn}}},
                          "eventSource": f"{source}.amazonaws.com", "eventName": name, "awsRegion": "us-east-1",
                          "eventTime": (start + timedelta(seconds=k * 120 * 86400 // events)).isoformat()[:19] + "Z",
                          "recipientAccountId": "111122223333", "requestParameters": params(i), "readOnly": True})
        with gzip.open(logs / f"{n:09}.json.gz", "wt", compresslevel=1) as fh:
            json.dump({"Records": batch}, fh)
    (root / "trail.json").write_text(json.dumps({"EventSelectors": [{"DataResources": [
        {"Type": "AWS::S3::Object", "Values": ["arn:aws:s3"]},
        {"Type": "AWS::DynamoDB::Table", "Values": ["arn:aws:dynamodb"]}]}]}))


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--roles", type=int, default=500)
    p.add_argument("--events", type=int, default=1_000_000)
    p.add_argument("--workers", type=int, default=4)
    a = p.parse_args()
    with tempfile.TemporaryDirectory() as tmp:
        root = Path(tmp)
        make(root, a.roles, a.events)
        t = time.perf_counter()
        r = run(Inputs(terraform=root / "tf", cloudtrail=root / "logs", trail=root / "trail.json", workers=a.workers))
        total = time.perf_counter() - t
    peak = max(resource.getrusage(w).ru_maxrss for w in (resource.RUSAGE_SELF, resource.RUSAGE_CHILDREN)) // 1024
    print(json.dumps({"roles": a.roles, "events": a.events, "seconds": round(total, 1), "peak_mb": peak,
                      "changes": len(r.accepted), "blocked": len(r.changes) - len(r.accepted),
                      "steps": r.stats["seconds"]}, indent=1))


if __name__ == "__main__":
    main()
