"""Fix one storage misconfiguration, and only when the logs show nobody relies on it."""
from __future__ import annotations

from .refine import Change, Edit, Skipped, data_doubts, log_doubts

BLOCK = '''

resource "aws_s3_bucket_public_access_block" "{name}" {{
  bucket                  = aws_s3_bucket.{name}.id
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}}'''


def buckets(project, usage, coverage, findings, min_days=90) -> tuple[list[Change], list[Skipped]]:
    changes, skipped, done = [], [], set()
    wanted = {f["target"] for f in findings if f["id"] == "S3_NO_PUBLIC_ACCESS_BLOCK"}
    for r in project.resources:
        if r["address"] not in wanted:
            continue
        name = f"Public access block for {r['address']}"
        arn = str(r["values"].get("arn"))
        seen, _ = coverage.sees("s3:GetObject", (arn + "/*",))
        block = r["block"]
        if (block.file, block.start) in done:
            continue
        done.add((block.file, block.start))
        if usage.anonymous.get(arn):
            skipped.append(Skipped(name, f"{usage.anonymous[arn]} anonymous reads were logged, so people outside use "
                                         "this bucket. Decide whether it should be public"))
        elif not seen:
            skipped.append(Skipped(name, "object reads are not logged for this bucket, so public use cannot be ruled "
                                         "out"))
        elif "for_each" in block.attrs or "count" in block.attrs or \
                ("aws_s3_bucket_public_access_block", r["name"]) in r["module"].resources:
            skipped.append(Skipped(name, "the bucket is created in a loop or already has a partial block; add the "
                                         "settings by hand"))
        elif data_doubts(usage, min_days, {"AWS::S3::Object"}):
            skipped.append(Skipped(name, data_doubts(usage, min_days, {"AWS::S3::Object"})[0]))
        else:
            changes.append(Change(name, block.file, r["line"], [], [], [],
                                  [Edit(block.file, block.end, block.end, BLOCK.format(name=r["name"]))], [], 0,
                                  kind="harden", proof={"proved": True, "reason": "", "ms": 0},
                                  review=log_doubts(usage, coverage),
                                  notes=["The logs record every object read and none was anonymous."]))
    return changes, skipped
