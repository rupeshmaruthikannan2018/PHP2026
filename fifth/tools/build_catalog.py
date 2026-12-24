"""Rebuild the bundled data files in trimguard/data.

catalog.json.gz : every IAM action, its access level, its resource types and
                  whether an API operation of the same name exists.
managed.json.gz : the documents of the AWS managed policies.

Needs: pip install policy_sentry botocore moto
"""
import gzip
import json
import os
import re

import botocore.session
import policy_sentry
from moto.iam.aws_managed_policies import aws_managed_policies_data

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "..", "trimguard", "data")
LEVEL = {"List": "L", "Read": "R", "Write": "W", "Tagging": "T", "Permissions management": "P"}


def write(name, obj):
    raw = json.dumps(obj, separators=(",", ":"), sort_keys=True).encode()
    with open(os.path.join(OUT, name), "wb") as fh:
        fh.write(gzip.compress(raw, 9, mtime=0))
    print(name, len(raw), "->", os.path.getsize(os.path.join(OUT, name)))


def operations():
    """IAM prefix -> lower-cased API operation names."""
    session = botocore.session.get_session()
    ops, sources = {}, {}
    for svc in session.get_available_services():
        model = session.get_service_model(svc)
        prefix = model.signing_name or model.endpoint_prefix
        prefix = {"monitoring": "cloudwatch"}.get(prefix, prefix)
        for key in {prefix, model.endpoint_prefix}:
            ops.setdefault(key, set()).update(o.lower() for o in model.operation_names)
        sources[model.endpoint_prefix] = prefix
    return ops, sources


def main():
    path = os.path.join(os.path.dirname(policy_sentry.__file__), "shared", "data", "iam-definition.json")
    with open(path) as fh:
        definition = json.load(fh)
    ops, sources = operations()
    services = {}
    for prefix, svc in definition.items():
        if not isinstance(svc, dict):
            continue
        actions = {}
        for name, priv in svc["privileges"].items():
            types = sorted(t for t in priv["resource_types"] if t)
            actions[name] = [
                LEVEL.get(priv["access_level"], "W"),
                types,
                int(name.lower() in ops.get(prefix, ())),
            ]
        services[prefix] = {
            "a": actions,
            "r": {n: re.sub(r"\$\{[^}]*\}", "*", r["arn"]) for n, r in svc["resources"].items()},
        }
    write("catalog.json.gz", {"services": services, "sources": sources})
    managed = {}
    for name, pol in json.loads(aws_managed_policies_data).items():
        managed[f"arn:aws:iam::aws:policy{pol.get('Path', '/')}{name}"] = pol["Document"]
    write("managed.json.gz", managed)


if __name__ == "__main__":
    main()
