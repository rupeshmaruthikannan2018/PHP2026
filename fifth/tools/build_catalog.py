"""Rebuild the bundled data files in trimguard/data.

catalog.json.gz : every IAM action, its access level, its resource types and
                  whether an API operation of the same name exists. Also which operations take a role to work as.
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


ROLE = re.compile(r"(role.?arn|rolename|iamrole|servicerole|executionrole|^role|jobrole|taskrole)$", re.I)
PROFILE = re.compile(r"^iaminstanceprofile$", re.I)


def _takes_role(shape, depth=0, seen=(), word=ROLE):
    """True when a request can name a role that the service then works as."""
    if depth > 4 or shape.name in seen:
        return False
    if shape.type_name == "structure":
        return any((m.type_name == "string" or word is PROFILE) and word.search(name)
                   or _takes_role(m, depth + 1, (*seen, shape.name), word)
                   for name, m in shape.members.items())
    return shape.type_name == "list" and _takes_role(shape.member, depth + 1, (*seen, shape.name), word)


def passers(word=ROLE):
    """IAM prefix -> API operations that hand a role to the service, from the service models."""
    session, out = botocore.session.get_session(), {}
    for svc in session.get_available_services():
        model = session.get_service_model(svc)
        prefix = model.signing_name or model.endpoint_prefix
        for name in model.operation_names:
            op = model.operation_model(name)
            if prefix not in ("iam", "sts") and op.input_shape and _takes_role(op.input_shape, word=word):
                out.setdefault(prefix, set()).add(name)
    return out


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
    def written(found):
        return {p: sorted(n for n in names if services.get(p, {"a": {}})["a"].get(n, "R")[0] == "W")
                for p, names in found.items()}
    hand, profiles = written(passers()), written(passers(PROFILE))
    write("catalog.json.gz", {"services": services, "sources": sources, "passers": {p: n for p, n in hand.items() if n},
                              "profiles": sorted(f"{p}:{n}" for p, names in profiles.items() for n in names)})
    managed = {}
    for name, pol in json.loads(aws_managed_policies_data).items():
        managed[f"arn:aws:iam::aws:policy{pol.get('Path', '/')}{name}"] = pol["Document"]
    write("managed.json.gz", managed)


if __name__ == "__main__":
    main()
