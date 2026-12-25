"""Fix one storage misconfiguration, and only when the logs show nobody relies on it."""
from __future__ import annotations

from collections import defaultdict

from .refine import Change, Edit, Skipped, data_doubts, log_doubts
from .tfmodel import in_json

BLOCK = '''

resource "aws_s3_bucket_public_access_block" "{name}" {{
{loop}  bucket                  = {bucket}
  block_public_acls       = true
  block_public_policy     = true
  ignore_public_acls      = true
  restrict_public_buckets = true
}}'''


def _block(name: str, attrs) -> str:
    """The new resource, one for each bucket when the buckets are made in a loop."""
    here = f"aws_s3_bucket.{name}"
    if "for_each" in attrs:
        return BLOCK.format(name=name, loop=f"  for_each                = {here}\n", bucket="each.value.id")
    if "count" in attrs:
        return BLOCK.format(name=name, loop=f"  count                   = length({here})\n", bucket=f"{here}[count.index].id")
    return BLOCK.format(name=name, loop="", bucket=f"{here}.id")


def buckets(project, usage, coverage, findings, min_days=90) -> tuple[list[Change], list[Skipped]]:
    changes, skipped = [], []
    wanted = {f["target"] for f in findings if f["id"] == "S3_NO_PUBLIC_ACCESS_BLOCK"}
    places = defaultdict(list)  # one block of code can make many buckets, and an edit reaches all of them
    for r in project.resources:
        if r["type"] == "aws_s3_bucket":
            places[r["block"].file, r["block"].start].append(r)
    for rows in places.values():
        r = next((r for r in rows if r["address"] in wanted), None)
        if r is None:
            continue
        name = f"Public access block for {r['address']}" + (f" and {len(rows) - 1} more" if len(rows) > 1 else "")
        arns = [str(x["values"].get("arn")) for x in rows]
        block = r["block"]
        public = sum(usage.anonymous.get(a, 0) for a in arns)
        if public:
            skipped.append(Skipped(name, f"{public} anonymous reads were logged, so people outside use "
                                         "this bucket. Decide whether it should be public"))
        elif not all(coverage.sees("s3:GetObject", (a + "/*",))[0] for a in arns):
            skipped.append(Skipped(name, "object reads are not logged for this bucket, so public use cannot be ruled "
                                         "out"))
        elif in_json(block.file):
            skipped.append(Skipped(name, "it is written in Terraform's JSON form, which this tool reads but does not edit"))
        elif ("aws_s3_bucket_public_access_block", r["name"]) in r["module"].resources:
            skipped.append(Skipped(name, "the bucket already has a partial block; add the settings by hand"))
        elif data_doubts(usage, min_days, {"AWS::S3::Object"}):
            skipped.append(Skipped(name, data_doubts(usage, min_days, {"AWS::S3::Object"})[0]))
        else:
            for f in findings:
                f["fixed"] = f.get("fixed") or f["id"] == "S3_NO_PUBLIC_ACCESS_BLOCK" and \
                    f["target"] in {x["address"] for x in rows}
            changes.append(Change(name, block.file, r["line"], [], [], [],
                                  [Edit(block.file, block.end, block.end, _block(r["name"], block.attrs))], [], 0,
                                  kind="harden", proof={"proved": True, "reason": ""},
                                  review=log_doubts(usage, coverage),
                                  notes=["Turns on the public access block. The logs record every object read and none "
                                         "was anonymous."]))
    return changes, skipped
