"""The Google Cloud and Azure half of the lab: does normal work survive, and do attacks stop?

No free emulator is used here and no account is needed, so this is a simulation: a small stand-in
decides each request the way the two clouds document it. It shares nothing with the tool except the
published role list. It reads the Terraform with another parser (python-hcl2), has its own wildcard
rules, and leaves out of the log exactly what the real clouds leave out: Google's Pub/Sub publish
and actAs detail, Azure's reads and network joins. Those jobs would break if the tool trusted silence.

    pip install python-hcl2 && python lab/clouds.py
"""
from __future__ import annotations

import fnmatch
import gzip
import json
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import hcl2

HERE = Path(__file__).parent
DATA = HERE.parent / "trimguard" / "data"
START = datetime(2026, 8, 1, tzinfo=timezone.utc)
DAYS = 120
SUB = "/subscriptions/11111111-1111-1111-1111-111111111111"
VM, NET = "Microsoft.Compute/virtualMachines/", "Microsoft.Network/"
BLOB = "Microsoft.Storage/storageAccounts/blobServices/containers/blobs/"

# (who, job, every n days, permissions the log names, permissions it never names)
JOBS = {
    "gcp": [
        ("deploy", "release a new machine", 7, ["compute.instances.create", "compute.disks.create"],
         ["compute.subnetworks.use", "iam.serviceAccounts.actAs", "compute.images.useReadOnly"]),
        ("deploy", "look at machines", 3, [], ["compute.instances.get", "compute.instances.list"]),
        ("orders", "publish an order", 1, [], ["pubsub.topics.publish"]),
        ("orders", "open a new shop", 30, ["pubsub.topics.create"], []),
        ("orders", "read the payment key", 1, [], ["secretmanager.versions.access"]),
        ("reports", "write the daily report", 1, ["storage.objects.create", "storage.objects.get"], [])],
    "azure": [
        ("deploy", "release a new machine", 7, [VM + "write", NET + "networkInterfaces/write"],
         [NET + "virtualNetworks/subnets/join/action", NET + "networkInterfaces/join/action"]),
        ("deploy", "look at machines", 3, [], [VM + "read"]),
        ("nightly", "stop machines", 1, [VM + "deallocate/action"], [VM + "read"]),
        ("nightly", "start machines", 1, [VM + "start/action"], []),
        ("reports", "write the daily report", 1, [BLOB + "read", BLOB + "write"], [])]}
ATTACKS = {
    "gcp": [
        ("deploy", "wipe the file store", ["storage.buckets.delete"]),
        ("deploy", "delete the database", ["cloudsql.instances.delete"]),
        ("deploy", "make a permanent key for another account", ["iam.serviceAccountKeys.create"]),
        ("orders", "take over another account", ["iam.serviceAccounts.setIamPolicy"]),
        ("orders", "destroy the payment key", ["secretmanager.versions.destroy"]),
        ("reports", "open the bucket to everyone", ["storage.buckets.setIamPolicy"]),
        ("reports", "delete the buckets", ["storage.buckets.delete"])],
    "azure": [
        ("deploy", "delete the machines", [VM + "delete"]),
        ("deploy", "read all storage keys", ["Microsoft.Storage/storageAccounts/listKeys/action"]),
        ("deploy", "wipe the vault", ["Microsoft.KeyVault/vaults/delete"]),
        ("nightly", "make itself owner", ["Microsoft.Authorization/roleAssignments/write"]),
        ("nightly", "run a command on every machine", [VM + "runCommand/action"]),
        ("nightly", "read all storage keys", ["Microsoft.Storage/storageAccounts/listKeys/action"]),
        ("reports", "delete the files", [BLOB + "delete"])]}


# ---- the stand-in cloud ---------------------------------------------------------
def plain(x):
    """python-hcl2 keeps quotes and ${ } in some versions."""
    if isinstance(x, dict):
        return {plain(k): plain(v) for k, v in x.items() if not str(k).startswith("__")}
    if isinstance(x, list):
        return [plain(v) for v in x]
    if isinstance(x, str):
        return x.strip('"').removeprefix("${").removesuffix("}")
    return x


def resources(folder: Path) -> dict:
    out = {}
    for f in sorted(folder.glob("*.tf")):
        for block in plain(hcl2.loads(f.read_text())).get("resource", []):
            for kind, named in block.items():
                for name, body in named.items():
                    out[kind, name] = body
    return out


def published(cloud: str) -> dict:
    with gzip.open(DATA / f"{cloud}.json.gz") as fh:
        return json.load(fh)


def single(x):
    return x[0] if isinstance(x, list) else x


class Google:
    def __init__(self, folder: Path):
        res, book = resources(folder), published("gcp")
        self.can = {}
        for (kind, _), body in res.items():
            if kind != "google_project_iam_member":
                continue
            who = body["member"].split(".")[1]
            role = body["role"]
            if role.startswith("google_project_iam_custom_role."):
                names = res["google_project_iam_custom_role", role.split(".")[1]]["permissions"]
            else:
                names = predefined(book, role)
            self.can.setdefault(who, set()).update(names)

    def allows(self, who, permission) -> bool:
        return permission in self.can.get(who, ())


def predefined(book, role) -> list:
    """The published list stores each role as runs of positions in the list of permissions."""
    return [n for first, last in book["roles"][role][2] for n in book["permissions"][first:last + 1]]


class Azure:
    def __init__(self, folder: Path):
        res, book = resources(folder), published("azure")
        by_name = {name: parts for name, parts in book["roles"].values()}
        self.rules = {}
        for (kind, _), body in res.items():
            if kind != "azurerm_role_assignment":
                continue
            who = body["principal_id"].split(".")[1]
            if "role_definition_name" in body:
                parts = by_name[body["role_definition_name"]]
            else:
                own = res["azurerm_role_definition", body["role_definition_id"].split(".")[1]]["permissions"]
                parts = [{"actions": p.get("actions"), "notActions": p.get("not_actions"),
                          "dataActions": p.get("data_actions"), "notDataActions": p.get("not_data_actions")} for p in own]
            self.rules.setdefault(who, []).extend(parts)

    def allows(self, who, permission) -> bool:
        on = lambda patterns: any(fnmatch.fnmatchcase(permission.lower(), p.lower()) for p in patterns or [])
        data = permission.startswith(BLOB)
        yes, no = ("dataActions", "notDataActions") if data else ("actions", "notActions")
        return any(on(p.get(yes)) and not on(p.get(no)) for p in self.rules.get(who, []))


# ---- what the clouds would log -----------------------------------------------------
def entry(cloud, who, permission, when) -> dict:
    stamp = when.strftime("%Y-%m-%dT%H:%M:%SZ")
    if cloud == "gcp":
        log = "data_access" if permission.startswith("storage.objects") else "activity"
        return {"logName": f"projects/shop-prod/logs/cloudaudit.googleapis.com%2F{log}", "timestamp": stamp,
                "protoPayload": {"serviceName": permission.split(".")[0] + ".googleapis.com", "status": {},
                                 "authenticationInfo": {"principalEmail": f"{who}@shop-prod.iam.gserviceaccount.com"},
                                 "authorizationInfo": [{"permission": permission, "granted": True}]}}
    number = "%08x-0000-4000-8000-000000000000" % sum(map(ord, who))
    if permission.startswith(BLOB):
        kind = {"read": "StorageRead", "write": "StorageWrite", "delete": "StorageDelete"}[permission.rsplit("/", 1)[1]]
        return {"time": stamp, "category": kind, "statusCode": 200, "operationName": "Blob",
                "resourceId": f"{SUB}/resourceGroups/shop/providers/Microsoft.Storage/storageAccounts/shopfiles",
                "identity": {"type": "OAuth", "requester": {"objectId": number},
                             "authorization": [{"action": permission, "result": "Granted"}]}}
    return {"eventTimestamp": stamp, "category": {"value": "Administrative"}, "operationName": {"value": permission},
            "authorization": {"action": permission, "scope": f"{SUB}/resourceGroups/shop"},
            "claims": {"http://schemas.microsoft.com/identity/claims/objectidentifier": number,
                       "xms_mirid": f"{SUB}/resourcegroups/shop/providers/Microsoft.ManagedIdentity/"
                                    f"userAssignedIdentities/{who}"},
            "status": {"value": "Succeeded"}, "caller": who}


def record(cloud, path: Path):
    out = []
    for day in range(DAYS + 1):
        for who, _, every, logged, _ in JOBS[cloud]:
            if day % every == 0:
                out += [entry(cloud, who, p, START + timedelta(days=day, minutes=i)) for i, p in enumerate(logged)]
    if cloud == "azure":  # the reports identity touches management once, which ties its number to its name
        out.append(entry(cloud, "reports", "Microsoft.Storage/storageAccounts/blobServices/generateUserDelegationKey/action",
                         START))
    path.write_text("\n".join(map(json.dumps, out)))


def broken(cloud_now, jobs) -> list:
    return [(who, job, p) for who, job, _, logged, hidden in jobs for p in logged + hidden
            if not cloud_now.allows(who, p)]


def main() -> int:
    good = True
    with tempfile.TemporaryDirectory() as tmp:
        for cloud, stand_in, folder in (("gcp", Google, "shop-gcp"), ("azure", Azure, "shop-azure")):
            tf, log = Path(tmp, cloud), Path(tmp, f"{cloud}.json")
            shutil.copytree(HERE / folder, tf, ignore=shutil.ignore_patterns(".terraform*"))
            record(cloud, log)
            before = stand_in(tf)
            assert not broken(before, JOBS[cloud]), "the lab itself is wrong: a job fails before any change"
            open_before = [a for a in ATTACKS[cloud] if all(before.allows(a[0], p) for p in a[2])]
            done = subprocess.run([sys.executable, "-m", "trimguard", "--cloud", cloud, "--terraform", tf, "--logs", log,
                                   "--out", Path(tmp, "out", cloud), "--apply"], cwd=HERE.parent, capture_output=True,
                                  text=True)
            if done.returncode:
                print(done.stdout, done.stderr)
                return 1
            after = stand_in(tf)
            fails = broken(after, JOBS[cloud])
            left = [a for a in open_before if all(after.allows(a[0], p) for p in a[2])]
            naive = {(who, job) for who, job, _, _, hidden in JOBS[cloud] if hidden}
            print(f"{cloud}: {len(JOBS[cloud])} jobs, {len({f[:2] for f in fails})} broken after the change "
                  f"({len(naive)} would break if silence in the log were trusted). "
                  f"{len(open_before)} attacks worked before, {len(left)} work now.")
            for f in fails:
                print("  BROKEN", *f)
            for a in left:
                print("  STILL OPEN", *a)
            good &= not fails and not left and len(open_before) == len(ATTACKS[cloud])
    print("PASS" if good else "FAIL")
    return 0 if good else 1


if __name__ == "__main__":
    sys.exit(main())
