"""Rebuild trimguard/data/gcp.json.gz and azure.json.gz.

Needs the public iam-dataset by Ian Mckay (MIT licence, github.com/iann0036/iam-dataset) as a zip:
    curl -L -o iam.zip https://proxy.golang.org/github.com/iann0036/iam-dataset/@v/VERSION.zip
    python tools/build_clouds.py iam.zip
"""
import gzip
import json
import os
import sys
import zipfile

OUT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "trimguard", "data")


def write(name, obj):
    raw = json.dumps(obj, separators=(",", ":"), sort_keys=True).encode()
    with open(os.path.join(OUT, name), "wb") as fh:
        fh.write(gzip.compress(raw, 9, mtime=0))
    print(name, len(raw), "->", os.path.getsize(os.path.join(OUT, name)))


def ranges(numbers):
    """[1, 2, 3, 7] -> [[1, 3], [7, 7]], since a role often holds long runs of neighbours."""
    out = []
    for n in sorted(numbers):
        if out and out[-1][1] == n - 1:
            out[-1][1] = n
        else:
            out.append([n, n])
    return out


def gcp(read):
    """Every permission, the predefined roles that can be granted, and the names of the APIs."""
    held, info = {}, {}
    for name in sorted(read.names):
        if name.startswith("gcp/roles/"):
            role = read(name)
            held[role["name"]] = role.get("includedPermissions") or []
            info[role["name"]] = [role.get("title") or "", role.get("stage") or "GA"]
    names = sorted({p for perms in held.values() for p in perms})
    index = {p: i for i, p in enumerate(names)}
    write("gcp.json.gz", {"permissions": names, "apis": sorted(read("gcp/methods.json")),
                          "roles": {r: [*info[r], ranges(index[p] for p in held[r])] for r in held}})


def azure(read):
    """Every operation, its plane (0 managing, 1 data, 2 a name that exists in both), and the built-in roles."""
    ops, spelled = {}, {}

    def walk(node):
        for o in node.get("operations") or []:
            plane = int(bool(o.get("isDataAction")))
            name = spelled.setdefault(o["name"].lower(), o["name"])  # spelled in more than one way here and there
            ops[name] = plane if ops.get(name, plane) == plane else 2
        for t in node.get("resourceTypes") or []:
            walk(t)
    for provider in read("azure/provider-operations.json"):
        walk(provider)
    roles = {}
    for r in read("azure/built-in-roles-raw.json"):
        roles[r["name"]] = [r["roleName"], [{k: p[k] for k in ("actions", "notActions", "dataActions", "notDataActions",
                                                              "condition") if p.get(k)} for p in r["permissions"]]]
    # A role that names an operation as data work proves that it is, whatever the list of operations says.
    for _, permissions in roles.values():
        for p in permissions:
            for plane, key in enumerate(("actions", "dataActions")):
                for name in p.get(key) or []:
                    if "*" not in name:
                        name = spelled.setdefault(name.lower(), name)
                        ops[name] = plane if ops.get(name, plane) == plane else 2
    write("azure.json.gz", {"operations": ops, "roles": roles})


def main():
    archive = zipfile.ZipFile(sys.argv[1])
    paths = {n.split("@", 1)[1].split("/", 1)[1]: n for n in archive.namelist()}

    def read(name):
        return json.loads(archive.read(paths[name]))
    read.names = paths
    gcp(read)
    azure(read)


if __name__ == "__main__":
    main()
