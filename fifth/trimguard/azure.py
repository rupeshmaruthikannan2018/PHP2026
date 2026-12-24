"""Azure: role assignments, the Activity Log, resource logs, and what they can never show.

Sources, read in December 2026: "Activity log in Azure Monitor", "Azure Activity Log event
schema", "Azure custom roles", "Azure Blob Storage monitoring data reference", and the
LinkedAuthorizationFailed article. The Activity Log leaves out reads, work on the data inside a
resource, and requests that Azure refuses for lack of permission.
"""
from __future__ import annotations

import gzip
import json
import re
from bisect import bisect_left
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import hcl
from .events import Usage, read_logs
from .grants import DATA, NOT_SEEN, Grant, Model, Role, copied, fresh_name, named_statement, replace_list, same, string_list
from .iam import covers, match_action
from .refine import UNUSED, Edit, data_doubts
from .tfmodel import is_unknown

NAME, TITLE = "azure", "Azure"
_OID = "http://schemas.microsoft.com/identity/claims/objectidentifier"
# Azure checks these on a second resource while the first one is written ("linked access check").
# The log names only the first, so silence about them proves nothing.
_LINKED = re.compile(r"/(join\w*|assign|attach|use|deploy|link|privateendpointconnectionsapproval|"
                     r"joinviaserviceendpoint|sharedisks?)/action$")
# Questions rather than changes. No page confirms that each of them is logged.
_ASKING = re.compile(r"/(check|validate|query|search|get|preview|calculate|export|whatif|download|usages|read|evaluate|"
                     r"list(?!\w*(key|secret|credential|sas|connectionstring)))\w*/action$")
# Work on the tenant, a management group or a bill is logged elsewhere.
_ELSEWHERE = ("microsoft.billing/", "microsoft.management/", "microsoft.subscription/", "microsoft.support/",
              "microsoft.aad/", "microsoft.aadiam/", "microsoft.consumption/", "microsoft.costmanagement/",
              "microsoft.capacity/", "microsoft.authorization/elevateaccess/", "microsoft.azureactivedirectory/")
_BLOB = "Microsoft.Storage/storageAccounts/blobServices/containers/blobs/"
_VAULT = "Microsoft.KeyVault/vaults/"
# Key Vault logs name the call, not the permission.
VAULT_CALLS = {
    "SecretGet": "secrets/getSecret/action", "SecretList": "secrets/readMetadata/action",
    "SecretListVersions": "secrets/readMetadata/action", "SecretSet": "secrets/setSecret/action",
    "SecretDelete": "secrets/delete", "SecretBackup": "secrets/backup/action",
    "SecretRestore": "secrets/restore/action", "KeyGet": "keys/read", "KeyList": "keys/read",
    "KeyListVersions": "keys/read", "KeyCreate": "keys/create/action", "KeyDelete": "keys/delete",
    "KeySign": "keys/sign/action", "KeyVerify": "keys/verify/action", "KeyEncrypt": "keys/encrypt/action",
    "KeyDecrypt": "keys/decrypt/action", "KeyWrap": "keys/wrap/action", "KeyUnwrap": "keys/unwrap/action",
    "CertificateGet": "certificates/read", "CertificateList": "certificates/read",
    "CertificateCreate": "certificates/create/action", "CertificateDelete": "certificates/delete"}
STORAGE_LOGS = {"read": "StorageRead", "write": "StorageWrite", "delete": "StorageDelete"}


@lru_cache(None)
def _load() -> dict:
    with gzip.open(Path(__file__).parent / "data" / "azure.json.gz") as fh:
        return json.load(fh)


@lru_cache(None)
def _operations() -> tuple[dict, dict]:
    """({lower-case name: official name} of control operations, the same of data operations)."""
    ops = _load()["operations"]
    return tuple({n.lower(): n for n in sorted(ops) if ops[n] in (k, 2)} for k in (0, 1))


@lru_cache(None)
def _sorted(plane: int) -> tuple:
    return tuple(sorted(_operations()[plane]))


@lru_cache(4096)
def matching(pattern: str, plane: int) -> frozenset:
    """Official names of the operations a pattern covers. An unknown plain name stands for itself."""
    pattern = pattern.lower()
    names = _operations()[plane]
    if "*" not in pattern:
        return frozenset({names.get(pattern, pattern)})
    head, every = pattern.split("*", 1)[0], _sorted(plane)
    out = set()
    for i in range(bisect_left(every, head), len(every)):
        if not every[i].startswith(head):
            break
        if match_action(pattern, every[i]):
            out.add(names[every[i]])
    return frozenset(out)


def official(name: str) -> tuple[str, int] | None:
    """(official spelling, plane), or None when Azure lists no such operation."""
    for plane in (0, 1):
        found = _operations()[plane].get(name.lower())
        if found:
            return found, plane
    return None


def planes_of(name: str) -> tuple:
    """(0,) for managing, (1,) for data. Some names, such as vaults/keys/read, exist in both."""
    return tuple(plane for plane in (0, 1) if name.lower() in _operations()[plane])


def is_write(name: str) -> bool:
    name = name.lower()
    return not (name.endswith("/read") or _ASKING.search(name) or name.endswith("/readmetadata/action"))


# ---- logs ----------------------------------------------------------------------
def consume(usage: Usage, e: dict):
    """An Activity Log entry in either of its two shapes, or a Storage or Key Vault resource log entry."""
    value = lambda x: (x.get("value") if isinstance(x, dict) else x) or ""
    ident = e.get("identity") if isinstance(e.get("identity"), dict) else {}
    when = re.sub(r"\.\d+", "", e.get("eventTimestamp") or e.get("time") or "")
    category = value(e.get("category"))
    if category.startswith("Storage") or category == "AuditEvent":
        _data_entry(usage, e, ident, category, when)
        return
    if category not in ("Administrative", "Write", "Delete", "Action"):
        return  # service health, alerts, autoscale, policy: nobody's call
    _note_time(usage, when)
    auth = e.get("authorization") or ident.get("authorization") or {}
    auth = json.loads(auth) if isinstance(auth, str) else auth
    where = re.match(r"/subscriptions/([0-9a-f-]{36})", str(e.get("resourceId") or auth.get("scope") or "").lower())
    where = where[1] if where else str(e.get("subscriptionId") or "").lower()
    for key in ("activity", *([f"activity in {where}"] if where else [])):
        usage.shown_since[key] = min(usage.shown_since.get(key, "9999"), when)
    if where:
        usage.regions.add(where)
    claims = e.get("claims") or ident.get("claims") or {}
    claims = json.loads(claims) if isinstance(claims, str) else claims
    oid = str(claims.get(_OID) or claims.get("oid") or "").lower()
    if not oid:
        oid = str((auth.get("evidence") or {}).get("principalId") or "").lower()
        if re.fullmatch(r"[0-9a-f]{32}", oid):
            oid = "-".join((oid[:8], oid[8:12], oid[12:16], oid[16:20], oid[20:]))
    if not oid:
        usage.nameless += bool(e.get("caller"))
        return
    who = oid
    if claims.get("xms_mirid"):  # the managed identity's own resource name
        who = identity_name(str(claims["xms_mirid"]))
        usage.aliases[oid] = who
    actions = {str(a).lower() for a in (auth.get("action"), value(e.get("operationName"))) if a}
    known = {official(a)[0] for a in actions if official(a)}
    code = f"{value(e.get('subStatus'))} {(e.get('properties') or {}).get('statusCode') or ''} {e.get('resultSignature')}"
    if "Forbidden" in code or "Unauthorized" in code:
        usage.denied += 1
        for a in known:
            usage.refused[who, a, None] = max(usage.refused.get((who, a, None), ""), when)
        return
    for a in sorted(known):
        usage.add(who, a, None, when)
    if not known and actions:
        usage.unmapped[who][min(actions).split("/")[0]] += 1


def _note_time(usage, when):
    usage.events += 1
    if when:
        usage.start, usage.end = min(usage.start, when), max(usage.end, when)
        usage.dates.add(when[:10])


def _data_entry(usage, e, ident, category, when):
    _note_time(usage, when)
    if category == "AuditEvent":
        claim = ident.get("claim") or {}
        who = str(claim.get(_OID) or claim.get("oid") or "").lower()
        call = VAULT_CALLS.get(e.get("operationName") or "")
        actions = [_VAULT + call] if call else []
        ok = e.get("httpStatusCode") or (e.get("properties") or {}).get("httpStatusCode") or 200
        refused = str(ok) in ("401", "403")
        kind = "KeyVault"
    else:
        who = str((ident.get("requester") or {}).get("objectId") or "").lower()
        checks = [a for a in ident.get("authorization") or [] if isinstance(a, dict)]
        actions = [a["action"] for a in checks if a.get("action")]
        refused = any(a.get("result") == "Denied" for a in checks) or str(e.get("statusCode")) == "403"
        kind = category
    usage.shown_since[kind] = min(usage.shown_since.get(kind, "9999"), when)
    if not who:
        usage.anonymous[str(e.get("resourceId") or "").lower()] += ident.get("type") == "Anonymous"
        return
    usage.denied += refused
    for a in actions:
        found = official(a)
        if refused and found:
            usage.refused[who, found[0], None] = max(usage.refused.get((who, found[0], None), ""), when)
        elif found:
            usage.add(who, found[0], None, when)
        else:
            usage.unmapped[who][a.lower().split("/")[0]] += 1
    if not actions and not refused:
        usage.unmapped[who]["microsoft.keyvault" if kind == "KeyVault" else "microsoft.storage"] += 1


def identity_name(resource: str) -> str:
    """A managed identity by its resource, without the subscription: that part may not be in the code."""
    low = resource.lower()
    cut = low.find("/resourcegroups/")
    return "identity:" + (low[cut:] if cut >= 0 else low)


def read(source, workers=1) -> Usage:
    return read_logs(source, workers, consume)


def adopt(usage: Usage, model: "AzureModel"):
    """One name per identity, whether a log or the state knows it by object id or by resource."""
    usage.rename({k: v for k, v in {**usage.aliases, **model.aliases}.items() if k != v})


# ---- what the logs can show ----------------------------------------------------
@dataclass
class Coverage:
    usage: Usage = field(default_factory=Usage)
    on: list = field(default_factory=list)  # [(resource id, log category)] sent somewhere by a diagnostic setting
    scopes: dict = field(default_factory=dict)  # principal -> scopes of its grants
    source: str = "assumed: Activity Log only (the Azure default)"
    places: tuple = ()  # subscriptions the grant at hand works in
    settle: str = "Ask the owner, or watch the resource logs of those services for a while"

    def told(self, name, principals):
        return None

    def tracked(self, principal) -> bool:
        return False

    def sees(self, name: str, principals, used) -> tuple[bool, str]:
        low = name.lower()
        found = official(name)
        if found is None:
            return False, "this operation is not in the Azure list this tool ships with"
        if 1 in planes_of(name):
            seen = self._sees_data(name, principals)
            if found[1] or not seen[0]:
                return seen
        if low.endswith("/read"):
            return False, "the Activity Log leaves out reads"
        if low.startswith(_ELSEWHERE):
            return False, "work on the tenant or a bill is not in a subscription's Activity Log"
        if "activity" not in self.usage.shown_since:
            return False, "the logs given hold no Activity Log entries"
        if _LINKED.search(low):
            if not any(u.lower().endswith("/write") for u in used):
                return True, "only checked while writing another resource, and that never happened"
            return False, "Azure checks it while another resource is written, and logs only that resource"
        if _ASKING.search(low):
            return False, "it is not confirmed that the Activity Log records this kind of question"
        return True, ""

    def _sees_data(self, name, principals) -> tuple[bool, str]:
        scopes = [s for p in principals for s in self.scopes.get(p, ["?"])]
        if name.startswith(_BLOB) and name[len(_BLOB):] in STORAGE_LOGS:
            need = STORAGE_LOGS[name[len(_BLOB):]]
        elif name in {_VAULT + c for c in VAULT_CALLS.values()}:
            need = "AuditEvent"
        else:
            return False, "no log this tool reads names this data operation"
        on = [r for r, category in self.on if category in (need, "allLogs", "audit")]
        if scopes and all(any(s.startswith(r) for r in on) for s in scopes):
            return True, ""
        return False, f"{need} resource logs are not known to be on for everything this role covers"

    @staticmethod
    def keeps(name: str) -> bool:
        """Kept even when its provider looks idle: creating a machine joins it to a network, and only the
        machine is logged."""
        return name.lower().endswith("/read") or bool(_LINKED.search(name.lower()))

    def doubts(self, change, min_days: float) -> list[str]:
        types = set()
        for d in change.decisions:
            if d.verdict == UNUSED and d.reason == NOT_SEEN and 1 in planes_of(d.action):
                types.add("KeyVault" if d.action.startswith(_VAULT) else STORAGE_LOGS[d.action.rsplit("/", 1)[-1]])
        out = [x.replace("the trail is set", "a diagnostic setting is there").replace(" data events", " entries")
               for x in data_doubts(self.usage, min_days, types)]
        since = self.usage.shown_since.get("activity")
        if since and self.usage.since(since) < min(min_days, self.usage.days * 0.9):
            out.append(f"Activity Log entries only appear from {since[:10]}")
        return out


def coverage(model: "AzureModel", usage: Usage, evidence) -> Coverage:
    c = Coverage(usage=usage, scopes=model.scopes)
    found = []
    for r in model.rows["azurerm_monitor_diagnostic_setting"]:
        v = r["values"]
        for item in (v.get("enabled_log") or []) + [x for x in v.get("log") or [] if x.get("enabled") is not False]:
            found.append((str(v.get("target_resource_id")), item.get("category") or item.get("category_group"),
                          r["address"]))
    for path, doc in evidence:  # az monitor diagnostic-settings list
        for item in doc if isinstance(doc, list) else doc.get("value") or []:
            where = re.split(r"/providers/microsoft\.insights/", item.get("id") or "", flags=re.I)[0]
            for x in item.get("logs") or []:
                if x.get("enabled"):
                    found.append((where, x.get("category") or x.get("categoryGroup"), str(path)))
    for where, category, source in found:
        if where and not is_unknown(where):
            # The setting sits on the blob service, a role on the account above it.
            c.on.append((identity_name(re.sub(r"/blobservices/default/?$", "", where, flags=re.I)), category))
            c.source = source
    return c


def knows(doc) -> bool:
    items = doc if isinstance(doc, list) else doc.get("value") if isinstance(doc, dict) else None
    return any("diagnosticsettings" in str(i.get("id")).lower() for i in items or [] if isinstance(i, dict))


# ---- Terraform -----------------------------------------------------------------
# Resource type -> its Azure name. Enough to know identities, scopes and data.
ARM = {
    "azurerm_user_assigned_identity": "Microsoft.ManagedIdentity/userAssignedIdentities",
    "azurerm_linux_virtual_machine": "Microsoft.Compute/virtualMachines",
    "azurerm_windows_virtual_machine": "Microsoft.Compute/virtualMachines",
    "azurerm_linux_web_app": "Microsoft.Web/sites", "azurerm_windows_web_app": "Microsoft.Web/sites",
    "azurerm_linux_function_app": "Microsoft.Web/sites", "azurerm_windows_function_app": "Microsoft.Web/sites",
    "azurerm_container_app": "Microsoft.App/containerApps",
    "azurerm_container_group": "Microsoft.ContainerInstance/containerGroups",
    "azurerm_kubernetes_cluster": "Microsoft.ContainerService/managedClusters",
    "azurerm_data_factory": "Microsoft.DataFactory/factories", "azurerm_logic_app_workflow": "Microsoft.Logic/workflows",
    "azurerm_storage_account": "Microsoft.Storage/storageAccounts", "azurerm_key_vault": "Microsoft.KeyVault/vaults",
    "azurerm_container_registry": "Microsoft.ContainerRegistry/registries",
    "azurerm_network_interface": "Microsoft.Network/networkInterfaces",
    "azurerm_servicebus_namespace": "Microsoft.ServiceBus/namespaces",
    "azurerm_eventhub_namespace": "Microsoft.EventHub/namespaces",
    "azurerm_cosmosdb_account": "Microsoft.DocumentDB/databaseAccounts",
    "azurerm_mssql_server": "Microsoft.Sql/servers",
}
WEB = [t for t in ARM if t.endswith(("_web_app", "_function_app"))]
MACHINES = ["azurerm_linux_virtual_machine", "azurerm_windows_virtual_machine"]
_ROLE_ID = re.compile(r"([0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})$")


@lru_cache(None)
def _builtin() -> dict:
    """{lower-case name or id: role}"""
    out = {}
    for ident, (name, permissions) in sorted(_load()["roles"].items()):
        planes = tuple(named_statement(p.get(k) or [], p.get(n) or [], i) for p in permissions[:1]
                       for i, (k, n) in enumerate((("actions", "notActions"), ("dataActions", "notDataActions"))))
        role = Role(name, name, tuple(map(tuple, planes)) or ((), ()),
                    broad=any("*" in (p.get("actions") or []) for p in permissions))
        if len(permissions) > 1 or any(p.get("condition") for p in permissions):
            role.hold = "this role is made of several parts or carries a condition; look at it by hand"
        out[ident] = role
        out.setdefault(name.lower(), role)
    return out


class AzureModel(Model):
    cloud, title, unit = NAME, TITLE, "subscription"
    is_write = staticmethod(is_write)

    @staticmethod
    def service(name: str) -> str:
        return name.split("/")[0]

    @staticmethod
    def label(principal: str) -> str:
        return principal.rsplit("/", 1)[-1]

    def names(self, role: Role) -> tuple:
        return tuple(self._allowed(p, i) for i, p in enumerate(role.planes))

    @staticmethod
    def _allowed(statements, plane) -> frozenset:
        allow, deny = (frozenset().union(*(matching(a, plane) for s in statements if s.effect == e for a in s.actions))
                       for e in ("Allow", "Deny"))
        return allow - deny

    def expand(self, statements) -> frozenset:
        """Both planes at once, for counting and drawing. A subtraction holds within its own plane only."""
        out = set()
        for plane in (0, 1):
            mine = [s for s in statements if (s.sid == DATA) == bool(plane)]
            out |= {n for n in self._allowed(mine, plane) if plane in (planes_of(n) or (0, 1))}
        return frozenset(out)

    def role(self, key: str) -> Role | None:
        return self.roles.get(key) or _builtin().get(key.lower())

    def collect(self):
        self.aliases, self.scopes = {}, {}
        self.other_names: dict[str, str] = {}  # id or name of a custom role -> its address
        for r in self.project.resources:
            if r["type"] in ARM:
                made = r["module"]._computed(r["type"], r["address"], "id", r["block"], r["scope"])
                name = identity_name(str(made))
                inner = next(iter(r["values"].get("identity") or [{}]), {}) or {}
                for ident in (r["values"].get("principal_id"), inner.get("principal_id")
                              if isinstance(inner, dict) else None):
                    if isinstance(ident, str) and re.fullmatch(r"[0-9a-fA-F-]{36}", ident):
                        self.aliases[ident.lower()] = name
        for rows in self.blocks(self.rows["azurerm_role_definition"]):
            for r in rows:
                self._definition(r, rows)
        self.grants = [self._grant(rows) for rows in self.blocks(self.rows["azurerm_role_assignment"])]
        self.grants.sort(key=lambda g: (g.file, g.block.start))
        for g in self.grants:
            for r in g.rows:
                p = self._principal(r)
                if p:
                    self.scopes.setdefault(p, []).append(identity_name(str(r["values"].get("scope"))))

    def _definition(self, r, rows):
        v, key = r["values"], r["address"]
        parts = v.get("permissions") or [{}]
        lists = [string_list(parts[0].get(k)) if isinstance(parts[0], dict) else None
                 for k in ("actions", "not_actions", "data_actions", "not_data_actions")]
        role = Role(key, f"custom role {v.get('name')}", row=r, broad="*" in (lists[0] or []))
        if None in lists or r["block"].children("dynamic"):
            role.hold = "its permission list is computed, not written out"
        elif len(parts) > 1:
            role.hold = "it has several permission blocks; merge them first"
        elif len(rows) > 1 or self.shared(r):
            role.hold = "it is created several times from the same code; change it by hand"
        else:
            role.planes = (tuple(named_statement(lists[0], lists[1])), tuple(named_statement(lists[2], lists[3], 1)))
        self.roles[key] = role
        # A state file knows the role by its id. A name is only unique within the tenant.
        for other in (v.get("role_definition_id"), v.get("role_definition_resource_id"), v.get("name")):
            if isinstance(other, str) and not is_unknown(other):
                match = _ROLE_ID.search(other.lower())
                self.other_names[match[1] if match else other.lower()] = key

    def _principal(self, r) -> str:
        p = r["values"].get("principal_id")
        if not isinstance(p, str) or is_unknown(p):
            return ""
        return p if p.startswith("identity:") else self.aliases.get(p.lower(), p.lower())

    def _grant(self, rows) -> Grant:
        g = Grant(rows)
        roles = set()
        for r in rows:
            v = r["values"]
            named = v.get("role_definition_name") if "role_definition_name" in r["block"].attrs else None
            raw = str(named or v.get("role_definition_id") or v.get("role_definition_name"))
            ident = _ROLE_ID.search(raw.lower())
            raw = raw[:-1] if raw.endswith("|") else ident[1] if ident else raw
            roles.add(self.other_names.get(raw.lower(), raw))
            p = self._principal(r)
            if p:
                g.principals.append(p)
            else:
                g.hold = "who it is given to is only known to Terraform; supply a state file"
            if v.get("principal_type") in ("Group", "ForeignGroup"):
                g.hold = "it is given to a group, and the logs name people, not groups"
            if v.get("delegated_managed_identity_resource_id"):
                g.hold = "it is a cross-tenant assignment; look at it by hand"
        g.principals = sorted(set(g.principals))
        if len(roles) != 1:
            g.hold = "it hands out several roles in a loop"
        g.role = min(roles)
        if is_unknown(g.role):
            g.hold = "the role is only known to Terraform; supply a state file"
        return g

    def place(self, row) -> tuple[str, str]:
        scope = str(row["values"].get("scope"))
        named = re.match(r"/subscriptions/([0-9a-f-]{36})(/|$)", scope, re.I)
        if named:
            return named[1].lower(), ""
        if "managementgroup" in scope.lower() or "management_group" in copied_text(self.project, row["block"], "scope"):
            return "", "it covers every subscription in the management group. Make sure the logs do too"
        own, where = self.provider_place(row, ("azurerm",))
        where = where if own else self.project.provider_place.get(("azurerm", ""), "")
        if where:
            return where.lower(), ""
        seen = self.coverage.usage.regions if self.coverage else set()
        if len(seen) == 1 and not own:
            return min(seen), ""  # one subscription in the logs, one provider in the code
        return "", "the code does not say which subscription it works in. Make sure the logs cover it"

    # ---- writing ----------------------------------------------------------
    def smaller(self, role: Role, planes, kept) -> Role | None:
        best = None
        for name, other in _builtin().items():
            if name != other.title.lower() or other.hold or other.title.endswith("(Classic)") or \
                    "deprecated" in other.title.lower() or other.broad or other is role:
                continue
            have = self.names(other)
            if all(k <= h <= p for k, h, p in zip(kept, have, planes)) and have != planes and \
                    sum(len(h - k) for k, h in zip(kept, have)) <= 10 and \
                    not any(is_write(n) for k, h in zip(kept, have) for n in h - k) and \
                    all(within(a, b) for a, b in zip(other.planes, role.planes)):
                if best is None or (sum(map(len, have)), other.title) < best[0]:
                    best = ((sum(map(len, have)), other.title), other)
        return best[1] if best else None

    @staticmethod
    def _role_edit(g: Grant, name: str, text: str) -> Edit:
        a = g.block.attrs.get("role_definition_name") or g.block.attrs.get("role_definition_id")
        if a is None:
            raise ValueError("the role is not written in this block")
        return Edit(g.file, a.start, a.expr.end, f"{name} = {text}")

    def write_known(self, g: Grant, role: Role) -> list[Edit]:
        return [self._role_edit(g, "role_definition_name", hcl.quote(role.title))]

    def shrink(self, role: Role, kept) -> tuple:
        return tuple(self._shrink(p, k, i) for i, (p, k) in enumerate(zip(role.planes, kept)))

    @staticmethod
    def _shrink(statements, kept, plane) -> tuple:
        """The author's own patterns where everything they cover stays, then plain names."""
        if not kept:
            return ()
        patterns = [a for s in statements if s.effect == "Allow" for a in s.actions]
        minus = [a for s in statements if s.effect == "Deny" for a in s.actions]
        taken = frozenset().union(*(matching(m, plane) for m in minus)) if minus else frozenset()
        left, out = set(kept), []
        for p in [*patterns, *(["*/read", "*/join/action"] if "*" in patterns else [])]:
            covered = matching(p, plane) - taken
            if covered and covered <= kept:
                out.append(p)
                left -= covered
        out += sorted(left)
        near = [m for m in minus if any(matching(m, plane) & matching(p, plane) or match_action(p, m) for p in out)]
        if same(named_statement(out, near), statements):
            return tuple(statements)
        return tuple(named_statement(out, near, plane))

    def write_new(self, g: Grant, role: Role, kept, used) -> tuple:
        row, after = g.rows[0], self.shrink(role, kept)
        if self.shared(row):
            raise ValueError("this module is used several times, and each use would create the same new role; replace "
                             "it by hand")
        name = fresh_name(row["module"], "azurerm_role_definition", row["name"])
        scope = self._role_scope(g, bool(after[1]))
        lists = []
        for plane, (allow, deny) in zip(after, (("actions", "not_actions"), ("data_actions", "not_data_actions"))):
            for s in plane:
                items = "".join(f"      {hcl.quote(a)},\n" for a in s.actions)
                lists.append(f"    {allow if s.effect == 'Allow' else deny} = [\n{items}    ]\n")
        provider = copied(self.project, g.block, "provider")
        text = (f'\n\nresource "azurerm_role_definition" "{name}" {{\n' + (f"  provider = {provider}\n" if provider else "")
                + f'  name  = {hcl.quote("Least privilege for " + row["address"])}\n  scope = {scope}\n\n  permissions {{\n'
                + "".join(lists) + "  }\n}")
        note = ("Whoever applies this needs Microsoft.Authorization/roleDefinitions/write, which Owner and User Access "
                "Administrator have.")
        return after, [self._role_edit(g, "role_definition_id",
                                       f"azurerm_role_definition.{name}.role_definition_resource_id"),
                       Edit(g.file, g.block.end, g.block.end, text)], [note], \
            row["module"].full(f"azurerm_role_definition.{name}")

    def _role_scope(self, g: Grant, data: bool) -> str:
        """A custom role can live on a management group, a subscription or a resource group, not on one resource."""
        text = copied(self.project, g.block, "scope")
        value = str(g.rows[0]["values"].get("scope"))
        if re.fullmatch(r"(data\.)?azurerm_(resource_group|subscription)\.\w+\.id", text) or \
                re.fullmatch(r"/subscriptions/[^/]+(/resourceGroups/[^/]+)?/?", value, re.I):
            return text
        if re.fullmatch(r"(data\.)?azurerm_management_group\.\w+\.id", text) or "/managementGroups/" in value:
            if data:
                raise ValueError("Azure does not allow a custom role with data operations on a management group")
            return text
        ref = re.match(r"(azurerm_\w+)\.(\w+)\.id$", text)
        target = g.rows[0]["module"].resources.get((ref[1], ref[2])) if ref else None
        group = target.attrs.get("resource_group_name") if target else None
        if group:
            source = self.project.texts[target.file][group.expr.start:group.expr.end]
            found = re.fullmatch(r"((?:data\.)?azurerm_resource_group\.\w+)\.name", source)
            if found:
                return found[1] + ".id"
        raise ValueError("Azure keeps custom roles on a resource group or higher, and this code does not say which one; "
                         "replace it by hand")

    def write_custom(self, role: Role, after) -> list[Edit]:
        block = role.row["block"].children("permissions")[0]
        file, out = role.row["block"].file, []
        for old, new, keys in zip(role.planes, after, (("actions", "not_actions"), ("data_actions", "not_data_actions"))):
            for effect, key in zip(("Allow", "Deny"), keys):
                names = [[a for s in x if s.effect == effect for a in s.actions] for x in (old, new)]
                if names[0] != names[1]:
                    out.append(replace_list(self.project, block.attrs[key], file, names[1]))
        return out


def copied_text(project, block, name: str) -> str:
    a = block.attrs.get(name)
    return project.texts[block.file][a.expr.start:a.expr.end] if a else ""


def within(new, old) -> bool:
    """A quick look, before Z3 has the last word: is every pattern of `new` inside one of `old`?"""
    allow = [a for s in old if s.effect == "Allow" for a in s.actions]
    deny = [a for s in old if s.effect == "Deny" for a in s.actions]
    return all(any(covers(o, a, True) for o in allow) and not any(match_action(d, a) or match_action(a, d) for d in deny)
               for s in new if s.effect == "Allow" for a in s.actions)


def computed(module, rtype, addr, attr, own):
    """Values Azure gives to a resource that follow from its code. None when they do not."""
    full = module.full(addr) if not addr.startswith("module.") else addr
    if rtype == "azurerm_role_definition" and attr in ("role_definition_resource_id", "role_definition_id", "id"):
        return f"{full}|"
    if rtype == "azurerm_resource_group" and attr == "id":
        return f"/subscriptions/unknown/resourceGroups/{own('name')}"
    if rtype not in ARM:
        return None
    ident = f"/subscriptions/unknown/resourceGroups/{own('resource_group_name')}/providers/{ARM[rtype]}/{own('name')}"
    if attr == "id":
        return ident
    if attr == "principal_id" and rtype == "azurerm_user_assigned_identity":
        return identity_name(ident)
    if attr == "identity":
        return [{"principal_id": identity_name(ident)}]
    return None


# ---- graph ---------------------------------------------------------------------
ADMIN = "Azure owner"


def node(principal: str) -> str:
    if principal.startswith("identity:"):
        kind = "identity" if "userassignedidentities" in principal else "system identity of"
        return f"Azure {kind} {principal.rsplit('/', 1)[-1]}"
    return f"Azure principal {principal}"


def edges(g, model: AzureModel, changes, edge, sensitive, internet: str):
    """Ways to become somebody else or reach data, after the published Azure escalation research."""
    rows = {t: model.rows[t] for t in ARM}
    where = lambda r: identity_name(str(r["module"]._computed(r["type"], r["address"], "id", r["block"], r["scope"])))
    users = {where(r): r for r in rows["azurerm_user_assigned_identity"]}
    for i in users:
        g.add_node(node(i), kind="identity")
    runs = {}  # workload -> (its scope, identities it runs as, its type)
    for t in [*MACHINES, *WEB, "azurerm_container_app", "azurerm_container_group", "azurerm_kubernetes_cluster"]:
        for r in rows[t]:
            here = where(r)
            who = []
            for i in r["values"].get("identity") or []:
                if isinstance(i, dict):
                    who += [identity_name(str(x)) for x in i.get("identity_ids") or []]
                    who += [here] if "SystemAssigned" in str(i.get("type")) else []
            label = f"{'VM' if t in MACHINES else 'App' if t in WEB else 'Container'} {r['values'].get('name')}"
            runs[label] = (here, who, t)
            g.add_node(label, kind="workload")
            for w in who:
                edge(g, label, node(w), "runs as")
            if t in WEB and r["values"].get("public_network_access_enabled") is not False:
                edge(g, internet, label, "public web address")
    public = {where(r) for r in rows["azurerm_network_interface"]
              if any(isinstance(c, dict) and c.get("public_ip_address_id") for c in r["values"].get("ip_configuration") or [])}
    for t in MACHINES:
        for r in rows[t]:
            if any(identity_name(str(n)) in public for n in r["values"].get("network_interface_ids") or []):
                edge(g, internet, f"VM {r['values'].get('name')}", "public IP address")
    for r in model.rows["azurerm_federated_identity_credential"]:
        v = r["values"]
        ksa = re.fullmatch(r"system:serviceaccount:([^:]+):([^:]+)", str(v.get("subject")))
        parent = identity_name(str(v.get("parent_id") or v.get("user_assigned_identity_id")))
        if ksa and parent in users:
            edge(g, f"ServiceAccount {ksa[1]}/{ksa[2]}", node(parent), "workload identity")
    data = []
    from .graph import SENSITIVE_TAGS, SENSITIVE_VALUES
    for r in rows["azurerm_key_vault"] + rows["azurerm_storage_account"]:
        tags = r["values"].get("tags") if isinstance(r["values"].get("tags"), dict) else {}
        vault = r["type"] == "azurerm_key_vault"
        if vault or str(r["values"].get("name")) in sensitive or \
                any(str(k).lower() in SENSITIVE_TAGS and str(v).lower() in SENSITIVE_VALUES for k, v in tags.items()):
            label = f"Sensitive data {r['values'].get('name')}"
            g.add_node(label, kind="data")
            data.append((label, where(r), vault))
    for grant, statements, role in model.view(changes):
        names = {n.lower() for n in model.expand(statements)}
        launch = [a for a in ("microsoft.compute/virtualmachines/write", "microsoft.web/sites/write",
                              "microsoft.containerinstance/containergroups/write") if a in names]
        for r in grant.rows:
            p, scope = model._principal(r), identity_name(str(r["values"].get("scope")))
            if not p:
                continue
            me = node(p)
            if me not in g:
                g.add_node(me, kind="identity")
            covers_ = lambda resource, scope=scope: "/resourcegroups/" not in scope or \
                (resource + "/").startswith(scope.rstrip("/") + "/")
            if "microsoft.authorization/roleassignments/write" in names and not r["values"].get("condition"):
                edge(g, me, ADMIN, "can give itself any role")
            elif "microsoft.authorization/roledefinitions/write" in names and role and role.row:
                edge(g, me, ADMIN, "can add permissions to its own custom role")
            for i in users:
                if covers_(i) and "microsoft.managedidentity/userassignedidentities/assign/action" in names and launch:
                    edge(g, me, node(i), f"attaches it with {launch[0]}")
                if covers_(i) and "microsoft.managedidentity/userassignedidentities/federatedidentitycredentials/write" \
                        in names:
                    edge(g, me, node(i), "adds a sign-in of its own to it")
            for label, (here, _, t) in runs.items():
                if covers_(here):
                    takes = {"microsoft.compute/virtualmachines/runcommand/action": MACHINES,
                             "microsoft.compute/virtualmachines/extensions/write": MACHINES,
                             "microsoft.web/sites/publishxml/action": WEB, "microsoft.web/sites/config/list/action": WEB}
                    how = next((a for a, types in takes.items() if a in names and t in types), None)
                    if how:
                        edge(g, me, label, how.rsplit("/", 2)[-2])
            for label, here, vault in data:
                if covers_(here):
                    ways = ["microsoft.keyvault/vaults/secrets/getsecret/action",
                            "microsoft.keyvault/vaults/accesspolicies/write", "microsoft.keyvault/vaults/write"] if vault \
                        else ["microsoft.storage/storageaccounts/blobservices/containers/blobs/read",
                              "microsoft.storage/storageaccounts/listkeys/action"]
                    how = next((a for a in ways if a in names), None)
                    if how:
                        edge(g, me, label, how.removeprefix("microsoft."))

