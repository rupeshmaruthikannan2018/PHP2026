"""Google Cloud: roles, Cloud Audit Logs, and what those logs can never show.

Sources, read in December 2026: "Configure Data Access audit logs", the audit logging page of
each service named in CHECKED, "Create and manage custom roles", "Review policy insights".
"""
from __future__ import annotations

import gzip
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path

from . import hcl
from .events import Usage, read_logs
from .grants import NOT_SEEN, Grant, Model, Role, copied, fresh_name, named_statement, replace_list, string_list
from .refine import BLIND, UNUSED, USED, Edit, data_doubts
from .tfmodel import is_unknown

NAME, TITLE = "gcp", "Google Cloud"
ALWAYS, ADMIN_READ, DATA_READ, DATA_WRITE, NEVER, UNSURE = \
    "ADMIN_WRITE", "ADMIN_READ", "DATA_READ", "DATA_WRITE", "never", "unsure"
BROAD = {f"roles/{r}" for r in ("owner", "editor", "viewer", "admin", "writer", "reader")}
MAX_PERMISSIONS, MAX_BYTES = 3000, 64 * 1024  # of one custom role

_READ = re.compile(r"^(get|list|search|lookup|fetch|show|query|view|check|test|validate|verify|read|download|export|"
                   r"calculate|useReadOnly|access)")
# Verbs that change configuration, which Google always records as Admin Activity.
_ADMIN = re.compile(r"^(create|delete|update|patch|insert|undelete|enable|disable|destroy|restore|start|stop|reset|"
                    r"suspend|resume|restart|resize|move|rollback|commit|clone|failover|deprecate|promoteReplica|"
                    r"demoteMaster|(set|add|remove|attach|detach)([A-Z]\w*)?)$")
# Services whose audit logging page was checked, and which of their resource types it covers.
# Anywhere else a missing entry proves nothing, so it is never treated as proof.
CHECKED = {
    "storage": None, "pubsub": None, "secretmanager": None, "cloudkms": None, "cloudsql": None, "run": None,
    "cloudfunctions": None, "logging": None, "compute": None, "dns": None,
    "container": {"clusters", "operations"}, "iam": {"serviceAccounts", "serviceAccountKeys", "roles"},
    "resourcemanager": {"projects", "folders", "organizations"}, "artifactregistry": {"repositories"},
    "bigquery": {"datasets", "tables", "routines", "models", "jobs"},
}
# Permissions whose kind does not follow from their verb.
_KINDS = {
    NEVER: """pubsub.topics.publish pubsub.subscriptions.consume logging.logEntries.create run.routes.invoke
        serviceusage.services.use cloudkms.locations.generateRandomBytes""",
    DATA_READ: """storage.objects.get storage.objects.list storage.folders.get storage.folders.list
        storage.multipartUploads.list storage.multipartUploads.listParts secretmanager.versions.access
        cloudkms.cryptoKeyVersions.useToEncrypt cloudkms.cryptoKeyVersions.useToDecrypt
        cloudkms.cryptoKeyVersions.useToSign cloudkms.cryptoKeyVersions.useToVerify
        cloudkms.cryptoKeyVersions.useToDecapsulate cloudkms.cryptoKeyVersions.viewPublicKey
        cloudfunctions.functions.call cloudsql.instances.export cloudsql.databases.get cloudsql.databases.list
        cloudsql.users.get cloudsql.users.list iam.serviceAccounts.getAccessToken pubsub.topics.get pubsub.topics.list
        pubsub.subscriptions.get pubsub.subscriptions.list logging.logEntries.list logging.privateLogEntries.list
        logging.views.access logging.buckets.copyLogEntries run.locations.exportImage bigquery.tables.getData""",
    DATA_WRITE: """storage.objects.create storage.objects.delete storage.objects.update storage.objects.restore
        storage.objects.move storage.objects.setRetention storage.objects.overrideUnlockedRetention
        storage.folders.create storage.folders.delete storage.folders.rename storage.multipartUploads.create
        storage.multipartUploads.abort run.jobs.run run.jobs.runWithOverrides cloudsql.instances.import
        cloudsql.instances.login cloudsql.instances.executeSql cloudsql.databases.create cloudsql.databases.delete
        cloudsql.databases.update cloudsql.users.create cloudsql.users.delete cloudsql.users.update
        bigquery.tables.updateData bigquery.jobs.create""",
    ADMIN_READ: """iam.serviceAccounts.getOpenIdToken iam.serviceAccounts.signBlob iam.serviceAccounts.signJwt
        pubsub.snapshots.seek""",
    ALWAYS: """cloudsql.instances.connect pubsub.topics.detachSubscription pubsub.topics.attachSubscription
        cloudkms.importJobs.useToImport secretmanager.versions.add""",
    # An ACL that is set while the object is created leaves no entry of its own. The others: no page confirms them.
    UNSURE: """storage.objects.setIamPolicy storage.objects.getIamPolicy cloudsql.instances.query""",
}
_KIND = {p: kind for kind, names in _KINDS.items() for p in names.split()}
# On for everybody, whatever the audit configuration says.
ALWAYS_ON = {"bigquery.tables.getData", "bigquery.tables.updateData", "bigquery.jobs.create"}
# Work on a folder or organisation only. In a project grant they never had any effect, and Google
# refuses them in a project's custom role.
NOT_IN_PROJECT = re.compile(r"^resourcemanager\.(organizations|folders)\.|^resourcemanager\.projects\.list$|"
                            r"^orgpolicy\.(policy|policies)\.")
# Permission prefix -> names of the API that must be switched on for it to work.
_API = {"resourcemanager": ("cloudresourcemanager",), "cloudsql": ("sqladmin", "sql-component"),
        "datastore": ("datastore", "firestore"), "iam": ("iam", "iamcredentials"), "billing": ("cloudbilling",),
        "source": ("sourcerepo",), "errorreporting": ("clouderrorreporting",)}
# Reads that nearly every client makes on its way to something else.
_COMMON = {"resourcemanager.projects.get", "serviceusage.services.use"}
# Creating something that runs as a service account needs iam.serviceAccounts.actAs on that account.
LAUNCH = ["compute.instances.create", "compute.instances.setServiceAccount", "cloudfunctions.functions.create",
          "cloudfunctions.functions.update", "run.services.create", "run.services.update", "run.jobs.create",
          "cloudbuild.builds.create", "dataflow.jobs.create", "dataproc.clusters.create", "composer.environments.create",
          "notebooks.instances.create", "cloudscheduler.jobs.create", "workflows.workflows.create"]


@lru_cache(None)
def _load() -> dict:
    with gzip.open(Path(__file__).parent / "data" / "gcp.json.gz") as fh:
        return json.load(fh)


@lru_cache(None)
def permissions() -> frozenset:
    return frozenset(_load()["permissions"])


@lru_cache(None)
def predefined(name: str) -> frozenset | None:
    role = _load()["roles"].get(name)
    if role is None:
        return None
    names = _load()["permissions"]
    return frozenset(names[i] for a, b in role[2] for i in range(a, b + 1))


def is_write(name: str) -> bool:
    return not _READ.match(name.rsplit(".", 1)[-1])


@lru_cache(None)
def kind(name: str) -> str:
    """Which audit log records the use of this permission."""
    if name in _KIND:
        return _KIND[name]
    svc, _, rest = name.partition(".")
    if svc not in CHECKED or name not in permissions():
        return UNSURE
    if CHECKED[svc] is not None and rest.split(".")[0] not in CHECKED[svc]:
        return UNSURE
    verb = rest.rsplit(".", 1)[-1]
    if svc in ("artifactregistry", "bigquery") and verb not in ("create", "update", "delete", "setIamPolicy"):
        return UNSURE
    if re.match(r"(get|list|show)", verb) and verb != "listEffectiveTags" and svc not in ("compute",):
        return ADMIN_READ
    if svc == "compute" and verb in ("get", "list", "getIamPolicy"):
        return ADMIN_READ
    return ALWAYS if _ADMIN.match(verb) else UNSURE


# ---- logs ----------------------------------------------------------------------
_LOG = re.compile(r"cloudaudit\.googleapis\.com(?:%2F|/)(\w+)")


def person(email: str) -> str:
    return ("serviceAccount:" if email.endswith("gserviceaccount.com") else "user:") + email.lower()


def consume(usage: Usage, entry: dict):
    """One Cloud Logging entry. Google writes down every permission it checked, so nothing is guessed."""
    p = entry.get("protoPayload")
    log = _LOG.search(entry.get("logName") or "")
    if not isinstance(p, dict) or not log:
        return
    log = log[1]
    if log == "system_event":
        return  # Google's own work, not an identity's
    usage.events += 1
    when = _moment(entry.get("timestamp") or "")
    if when:
        usage.start, usage.end = min(usage.start, when), max(usage.end, when)
        usage.dates.add(when[:10])
    project = re.match(r"projects/([^/]+)/", entry.get("logName") or "")
    if project:
        usage.regions.add(project[1])  # the projects this log covers
    if log == "activity":
        for key in ("activity", *([f"activity in {project[1]}"] if project else [])):
            usage.shown_since[key] = min(usage.shown_since.get(key, "9999"), when)
    svc = (p.get("serviceName") or "").removesuffix(".googleapis.com")
    checks = [c for c in p.get("authorizationInfo") or [] if isinstance(c, dict) and c.get("permission")]
    for c in checks:
        t = c.get("permissionType") or kind(c["permission"])
        if t in (ADMIN_READ, DATA_READ, DATA_WRITE):
            key = f"{c['permission'].split('.')[0]} {t}"
            usage.shown_since[key] = min(usage.shown_since.get(key, "9999"), when)
    who = p.get("authenticationInfo") or {}
    email, subject = who.get("principalEmail") or "", who.get("principalSubject") or ""
    name = person(email) if "@" in email else subject if subject.startswith("principal://") else ""
    refused = (p.get("status") or {}).get("code") == 7  # PERMISSION_DENIED
    if refused:
        usage.denied += 1
    if not name:
        usage.nameless += 1
        return
    if not checks and not refused and not (entry.get("operation") or {}).get("last"):
        usage.unmapped[name][svc] += 1
    for c in checks:
        perm = c["permission"]
        if c.get("granted") is True:
            if perm in permissions():
                usage.add(name, perm, None, when)
            else:  # Kubernetes Engine names Kubernetes' own permissions, such as io.k8s.core.v1.pods.create
                usage.unmapped[name]["container" if perm.startswith("io.k8s.") else perm.split(".")[0]] += 1
        elif refused:
            key = (name, perm, None)
            usage.refused[key] = max(usage.refused.get(key, ""), when)


def _moment(text: str) -> str:
    """2026-08-01T10:00:00.123456789Z -> 2026-08-01T10:00:00Z, so moments compare as text."""
    return re.sub(r"\.\d+", "", text)


def read(source, workers=1) -> Usage:
    return read_logs(source, workers, consume)


def main_project(usage: Usage) -> str:
    """The project most identities in the log belong to."""
    seen = Counter(m[1] for p in sorted({k[0] for k in usage.seen})
                   if (m := re.search(r"@([a-z0-9-]+)\.iam\.gserviceaccount\.com$", p)))
    if seen:
        return seen.most_common(1)[0][0]
    return min(usage.regions, default="")


# ---- what the logs can show ----------------------------------------------------
@dataclass
class Coverage:
    """Data Access logs that are on: [(service or allServices, log type, exempted members, project or "" for all)]."""
    on: list = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    insights: dict = field(default_factory=dict)  # principal -> [(role's permissions, exercised, inferred, days)]
    enabled: set | None = None  # APIs that are switched on in the project
    unsupported: set = field(default_factory=set)  # permissions Google refuses in a custom role
    source: str = "assumed: Admin Activity only (the Google Cloud default)"
    main: str = ""  # the project that evidence files are about; they do not name it themselves
    places: tuple = ()  # projects the grant at hand works in; "" is one the code does not tell
    settle: str = "Google's own policy insights would settle it: pass them with --evidence"

    def told(self, name: str, principals) -> tuple | None:
        if set(self.places) - {self.main, ""}:
            return None  # these files say nothing about another project
        records = [i for p in principals for i in self.insights.get(p, []) if name in i[0]]
        covered = {p for p in principals if any(name in i[0] for i in self.insights.get(p, []))}
        if any(name in i[1] for i in records):
            return USED, "Google's policy insights show it was used"
        if any(name in i[2] for i in records):
            return BLIND, "Google's policy insights expect it to be needed"
        if principals and covered == set(principals):
            days = min(i[3] for i in records)
            return UNUSED, f"Google's record of permission checks shows no use in {days} days"
        if self.enabled is not None:
            svc = name.split(".")[0]
            apis = _API.get(svc, (svc,))
            if svc not in ("iam", "resourcemanager") and set(apis) <= set(_load()["apis"]) | {"sql-component"} \
                    and not set(apis) & self.enabled:
                return UNUSED, f"the {apis[0]} API is not switched on in this project"
        return None

    def tracked(self, principal: str) -> bool:
        return any(i[1] for i in self.insights.get(principal, []))

    def sees(self, name: str, principals, used) -> tuple[bool, str]:
        if name == "iam.serviceAccounts.actAs":
            if "activity" in self.usage.shown_since and not any(is_write(u) for u in used):
                return True, "only checked while creating or changing something, and that never happened"
            return False, "attaching a service account does not leave an entry in every service"
        k = kind(name)
        if k == NEVER:
            return False, "Google never records this permission"
        if k == UNSURE:
            return False, f"it is not confirmed how Google records this {name.split('.')[0]} permission"
        if k == ALWAYS:
            missing = [p for p in self.places if p and f"activity in {p}" not in self.usage.shown_since]
            if "activity" in self.usage.shown_since and not missing:
                return True, ""
            return False, f"the logs given hold no Admin Activity entries{' from ' + missing[0] if missing else ''}"
        if name in ALWAYS_ON:
            if f"bigquery {k}" in self.usage.shown_since:
                return True, ""
            return False, "the logs given hold no BigQuery data access entries"
        svc = {"resourcemanager": "cloudresourcemanager"}.get(name.split(".")[0], name.split(".")[0])
        on = {place for service, types, exempt, place in self.on if types == k and not set(principals) & exempt
              and service in ("allServices", svc + ".googleapis.com")}
        if "" in on or (on and all((p or self.main) in on for p in self.places or ("",))):
            return True, ""
        return False, f"{k} logs are not switched on for {name.split('.')[0]}"

    @staticmethod
    def keeps(name: str) -> bool:
        """Kept even when its service looks idle, because that service can be busy without a trace.

        Publishing a message or writing a log entry is never recorded, and attaching a service account
        is part of creating something in another service.
        """
        return name in _COMMON or name == "iam.serviceAccounts.actAs" or kind(name) == NEVER

    def doubts(self, change, min_days: float) -> list[str]:
        types = {f"{d.action.split('.')[0]} {kind(d.action)}" for d in change.decisions
                 if d.verdict == UNUSED and d.reason == NOT_SEEN}
        types = {t for t in types if t.split()[-1] in (ADMIN_READ, DATA_READ, DATA_WRITE)}
        out = [x.replace("the trail is set", "Data Access logs are set").replace(" data events", " entries")
               for x in data_doubts(self.usage, min_days, types)]
        since = self.usage.shown_since.get("activity")
        if since and self.usage.since(since) < min(min_days, self.usage.days * 0.9):
            out.append(f"Admin Activity entries only appear from {since[:10]}")
        short = min((i[3] for p in change.principals for i in self.insights.get(p, [])), default=min_days)
        if short < min_days:
            out.append(f"Google's policy insights cover {short} days, less than the {min_days:.0f} you asked for")
        return out


def coverage(model: "GcpModel", usage: Usage, evidence) -> Coverage:
    c = Coverage(usage=usage, main=model.project.gcp_project)
    for r in model.rows["google_project_iam_audit_config"] + model.rows["google_organization_iam_audit_config"]:
        v = r["values"]
        where = "" if "organization" in r["type"] else model.place(r)[0] or "a project the code does not tell"
        for item in v.get("audit_log_config") or []:
            c.on.append((str(v.get("service")), item.get("log_type"), _members(item.get("exempted_members")), where))
        c.source = r["address"]
    for path, doc in evidence:
        _evidence(c, path, doc)
    return c


def _members(raw) -> set:
    return {_lower(str(m)) for m in raw or []}


def _evidence(c: Coverage, path, doc):
    items = doc if isinstance(doc, list) else [doc]
    first = next((i for i in items if isinstance(i, dict)), {})
    if "auditConfigs" in first or "bindings" in first:  # gcloud projects get-iam-policy
        for conf in first.get("auditConfigs") or []:
            for item in conf.get("auditLogConfigs") or []:
                c.on.append((conf.get("service"), item.get("logType"), _members(item.get("exemptedMembers")), c.main))
        c.source = str(path)
    elif "content" in first:  # gcloud recommender insights list
        for i in items:
            content = i.get("content") or {}
            member, held = _lower(content.get("member") or ""), predefined(content.get("role") or "")
            if held is None or not member:
                continue
            names = [frozenset(x["permission"] for x in content.get(k) or [])
                     for k in ("exercisedPermissions", "inferredPermissions")]
            days = int(re.sub(r"\D", "", i.get("observationPeriod") or "0") or 0) // 86400
            c.insights.setdefault(member, []).append((held | names[0] | names[1], *names, days))
    elif "config" in first or "state" in first:  # gcloud services list --enabled
        c.enabled = {(i.get("config") or {}).get("name", i.get("name", "").rsplit("/", 1)[-1])
                     .removesuffix(".googleapis.com") for i in items if i.get("state") == "ENABLED"}
    elif "." in str(first.get("name")):  # gcloud iam list-testable-permissions
        c.unsupported |= {i["name"] for i in items if i.get("customRolesSupportLevel") == "NOT_SUPPORTED"}


def knows(doc) -> bool:
    """Is this evidence file one of ours?"""
    first = next((i for i in (doc if isinstance(doc, list) else [doc]) if isinstance(i, dict)), {})
    return "auditConfigs" in first or "bindings" in first or "exercisedPermissions" in (first.get("content") or {}) \
        or str((first.get("config") or {}).get("name", "")).endswith(".googleapis.com") \
        or bool(re.fullmatch(r"[a-z][\w-]*\.\w+\.\w+", str(first.get("name"))))


# ---- Terraform -----------------------------------------------------------------
_GRANT = re.compile(r"google_(\w+?)_iam_(member|binding)$")
_TARGET = {"service_account": "service_account_id", "storage_bucket": "bucket", "secret_manager_secret": "secret_id"}


def _lower(member: str) -> str:
    """Google ignores case in addresses. The word before the colon keeps its own."""
    sort, colon, name = member.partition(":")
    return member if member.startswith("principal") else f"{sort}:{name.lower()}" if colon else member.lower()


class GcpModel(Model):
    cloud, title, unit = NAME, TITLE, "project"
    is_write = staticmethod(is_write)

    @staticmethod
    def service(name: str) -> str:
        return name.split(".")[0]

    @staticmethod
    def label(principal: str) -> str:
        return principal.split(":", 1)[-1].split("@")[0]

    def expand(self, statements) -> frozenset:
        return frozenset(a for s in statements if s.effect == "Allow" for a in s.actions)

    def role(self, key: str) -> Role | None:
        if key not in self.roles:
            held = predefined(key)
            if held is None:
                return None
            self.roles[key] = Role(key, key, (tuple(named_statement(sorted(held))), ()), key in BROAD)
        return self.roles[key]

    def collect(self):
        self.accounts = {}
        for r in self.rows["google_service_account"]:
            email = r["values"].get("email") or r["module"]._computed(r["type"], r["address"], "email", r["block"],
                                                                      r["scope"])
            if not is_unknown(str(email)):
                self.accounts["serviceAccount:" + str(email).lower()] = r
        for t in ("google_project_iam_custom_role", "google_organization_iam_custom_role"):
            for rows in self.blocks(self.rows[t]):
                for r in rows:
                    v = r["values"]
                    names = string_list(v.get("permissions"))
                    key = str(v.get("name") if "/roles/" in str(v.get("name")) else r["module"]._computed(
                        t, r["address"], "id", r["block"], r["scope"]))
                    self.roles[key] = Role(key, f"custom role {v.get('role_id')}", (tuple(named_statement(names or [])),
                                                                                  ()), row=r)
                    if names is None:
                        self.roles[key].hold = "its permission list is computed, not written out"
                    elif len(rows) > 1 or self.shared(r):
                        self.roles[key].hold = "it is created several times from the same code; change it by hand"
        for rtype in sorted(self.rows):
            if _GRANT.match(rtype):
                self.grants += [self._grant(rows) for rows in self.blocks(self.rows[rtype])]
            elif re.match(r"google_\w+_iam_policy$", rtype):
                self.notes += [f"{r['address']}: it replaces a whole IAM policy at once, which this tool does not "
                               "rewrite. Use _iam_member or _iam_binding to have it analysed" for r in self.rows[rtype]]
        self.grants.sort(key=lambda g: (g.file, g.block.start))

    def _grant(self, rows) -> Grant:
        g = Grant(rows)
        roles = {str(r["values"].get("role")) for r in rows}
        members = []
        for r in rows:
            v = r["values"].get("members") if "members" in r["block"].attrs else r["values"].get("member")
            found = string_list(v)
            if found is None:
                g.hold = "who it is given to is only known to Terraform; supply a state file"
                found = []
            members += found
        g.principals = sorted({_lower(m) for m in members})
        if len(roles) != 1:
            g.hold = "it hands out several roles in a loop"
        g.role = min(roles)
        if is_unknown(g.role):
            g.hold = "the role is only known to Terraform; supply a state file"
        for m in g.principals:
            sort, _, name = m.partition(":")
            if m in ("allusers", "allauthenticatedusers"):
                g.hold = "it is given to everyone, and Google keeps no log of public access"
            elif sort in ("group", "domain", "deleted") or m.startswith("principalSet"):
                g.hold = f"it is given to a {'group' if sort != 'domain' else 'whole domain'} ({name}), and the logs " \
                         "name people, not groups"
            elif re.search(r"(^service-\d+@|@cloudservices\.|@cloudbuild\.|@gcp-sa-)", name):
                g.hold = f"{name} is an account Google itself works with"
            elif ".svc.id.goog[" in m:
                g.hold = f"{name} is a Kubernetes service account; it acts through the Google account it is tied to"
        return g

    def scope(self, g: Grant) -> tuple[str, str]:
        """("project" or a resource type, which one)."""
        kind_ = _GRANT.match(g.rows[0]["type"])[1]
        if kind_ in ("project", "folder", "organization"):
            return kind_, ""
        return kind_, str(g.rows[0]["values"].get(_TARGET.get(kind_, "name")))

    def place(self, row) -> tuple[str, str]:
        found = re.match(r"google_(folder|organization)_iam_", row["type"])
        if found:
            return "", f"it covers every project in the {found[1]}. Make sure the logs do too"
        v = row["values"]
        named = v.get("project")
        if "project" in row["block"].attrs:
            if isinstance(named, str) and not is_unknown(named):
                return named.removeprefix("projects/"), ""
            return "", "the project it works in is only known to Terraform. Make sure the logs cover it"
        kind_ = _GRANT.match(row["type"])
        key = _TARGET.get(kind_[1], "name") if kind_ else "project"
        if kind_ and kind_[1] != "project":
            value = str(v.get(key))
            inside = re.match(r"projects/([^/]+)/", value) or re.search(r"@([a-z0-9-]+)\.iam\.gserviceaccount\.com$", value)
            if inside and inside[1] not in ("-", "unknown-project"):
                return inside[1], ""
            target = self._target(row)
            if target:
                return self.place(target)
        own, where = self.provider_place(row, ("google", "google-beta"))
        if own:
            return where, "" if where else "its provider's project is not written out. Make sure the logs cover it"
        if kind_ and kind_[1] != "project":
            return self.project.gcp_project, f"the code does not say which project {v.get(key)} is in, so " \
                                             f"{self.project.gcp_project} is assumed"
        return self.project.gcp_project, ""

    def _target(self, row) -> dict | None:
        """The bucket, secret or other resource a grant is on, when this module creates it."""
        a = row["block"].attrs.get(_TARGET.get(_GRANT.match(row["type"])[1], "name"))
        text = self.project.texts[row["block"].file][a.expr.start:a.expr.end] if a else ""
        ref = re.match(r"(google_\w+)\.(\w+)(\[[^\]]*\])?\.\w+$", text)
        return next((r for r in self.rows.get(ref[1], []) if r["name"] == ref[2] and r["module"] is row["module"]),
                    None) if ref else None

    # ---- writing ----------------------------------------------------------
    def smaller(self, role: Role, planes, kept) -> Role | None:
        want, have = kept[0], planes[0]
        best = None
        for name in _load()["roles"]:
            title, stage, _ = _load()["roles"][name]
            if name in BROAD or stage != "GA" or name == role.key or "serviceAgent" in name:
                continue
            held = predefined(name)
            if want <= held < have and len(held - want) <= 10 and not any(map(is_write, held - want)):
                if best is None or (len(held), name) < best:
                    best = (len(held), name)
        return self.role(best[1]) if best else None

    @staticmethod
    def _role_edit(g: Grant, text: str) -> Edit:
        a = g.block.attrs.get("role")
        if a is None:
            raise ValueError("the role is not written in this block")
        return Edit(g.file, a.expr.start, a.expr.end, text)

    def write_known(self, g: Grant, role: Role) -> list[Edit]:
        return [self._role_edit(g, hcl.quote(role.key))]

    def shrink(self, role: Role, kept) -> tuple:
        order = [a for s in role.planes[0] for a in s.actions]
        return tuple(named_statement([a for a in order if a in kept[0]])), ()

    def write_new(self, g: Grant, role: Role, kept, used) -> tuple:
        row, kind_ = g.rows[0], self.scope(g)[0]
        drop = {p for p in kept[0] if kind_ not in ("organization", "folder") and NOT_IN_PROJECT.match(p)}
        refused = sorted((kept[0] - drop) & self.coverage.unsupported)
        names = sorted(kept[0] - drop - set(refused))
        after = tuple(named_statement(names)), ()
        size = sum(len(n.encode()) for n in names) + 200
        if kind_ == "folder":
            raise ValueError("a folder needs a custom role of the organisation, which this code does not name; replace "
                             "it by hand")
        if self.shared(row):
            raise ValueError("this module is used several times, and each use would create the same new role; replace "
                             "it by hand")
        if used & set(refused):
            raise ValueError(f"Google does not allow {', '.join(sorted(used & set(refused))[:3])} in a custom role")
        if not names:
            raise ValueError("what is left cannot be put in a custom role")
        if len(names) > MAX_PERMISSIONS or size > MAX_BYTES:
            raise ValueError(f"what has to be kept is {len(names)} permissions, more than one custom role may hold. "
                             "Switch on Data Access logs so that more can be shown to be unused")
        org = kind_ == "organization"
        rtype = "google_organization_iam_custom_role" if org else "google_project_iam_custom_role"
        name = fresh_name(row["module"], rtype, row["name"])
        role_id = "trimguard." + re.sub(r"[^a-zA-Z0-9_.]", "_", name)[:50]
        args = [("role_id", hcl.quote(role_id)), ("title", hcl.quote(f"Least privilege for {row['name']}"[:100]))]
        for key in ("org_id",) if org else ("project",):
            value = copied(self.project, g.block, key)
            if not value and key == "project":  # a role must live in the same project as the bucket it is used on
                target = self._target(row)
                value = copied(self.project, target["block"], key) if target else ""
            if value:
                args.insert(0, (key, value))
        provider = copied(self.project, g.block, "provider")
        if provider:
            args.insert(0, ("provider", provider))
        width = max(len(k) for k, _ in args + [("permissions", "")])
        body = "".join(f"  {k:<{width}} = {v}\n" for k, v in args)
        listed = "".join(f"    {hcl.quote(n)},\n" for n in names)
        text = f'\n\nresource "{rtype}" "{name}" {{\n{body}  {"permissions":<{width}} = [\n{listed}  ]\n}}'
        notes = []
        if drop:
            notes.append(f"{', '.join(sorted(drop))} left out: on a project it has no effect, and Google refuses it in a "
                         "project's custom role")
        if refused:
            notes.append(f"{len(refused)} permissions the logs cannot show were dropped, because Google does not allow "
                         f"them in a custom role: {', '.join(refused[:5])}")
        if not self.coverage.unsupported:
            notes.append("Google does not allow every permission in a custom role. If it refuses one, the apply stops "
                         "before the old grant is touched. The output of gcloud iam list-testable-permissions, passed "
                         "with --evidence, avoids that.")
        edits = [self._role_edit(g, f"{rtype}.{name}.id"), Edit(g.file, g.block.end, g.block.end, text)]
        return after, edits, notes, row["module"].full(f"{rtype}.{name}")

    def write_custom(self, role: Role, after) -> list[Edit]:
        block = role.row["block"]
        return [replace_list(self.project, block.attrs["permissions"], block.file,
                             [a for s in after[0] for a in s.actions])]


def computed(module, rtype, addr, attr, own):
    """Values Google Cloud gives to a resource that follow from its code. None when they do not."""
    project = str(own("project") or module.project.gcp_project)
    project = project.removeprefix("projects/")
    if rtype == "google_service_account":
        email = f"{own('account_id')}@{project}.iam.gserviceaccount.com"
        return {"email": email, "member": f"serviceAccount:{email}", "id": f"projects/{project}/serviceAccounts/{email}",
                "name": f"projects/{project}/serviceAccounts/{email}"}.get(attr)
    if rtype == "google_project_iam_custom_role" and attr in ("id", "name"):
        return f"projects/{project}/roles/{own('role_id')}"
    if rtype == "google_organization_iam_custom_role" and attr in ("id", "name"):
        return f"organizations/{own('org_id')}/roles/{own('role_id')}"
    if rtype == "google_storage_bucket" and attr == "id":
        return own("name")
    if rtype == "google_secret_manager_secret" and attr in ("id", "name"):
        return f"projects/{project}/secrets/{own('secret_id')}"
    if rtype == "google_project" and attr == "id":
        return f"projects/{own('project_id')}"
    return None


# ---- graph ---------------------------------------------------------------------
ADMIN = "Google Cloud owner"
IMPERSONATE = {"iam.serviceAccounts.getAccessToken": "mints its access token", "iam.serviceAccountKeys.create":
               "creates a key for it", "iam.serviceAccounts.signJwt": "signs tokens as it", "iam.serviceAccounts.signBlob":
               "signs data as it", "iam.serviceAccounts.implicitDelegation": "delegates through it",
               "iam.serviceAccounts.setIamPolicy": "gives itself access to it"}


def node(principal: str) -> str:
    sort, _, name = principal.partition(":")
    ksa = re.search(r"\.svc\.id\.goog\[([^/]+)/([^\]]+)\]", principal)
    if ksa:
        return f"ServiceAccount {ksa[1]}/{ksa[2]}"
    return f"{'Google account' if sort == 'serviceAccount' else sort} {name.split('@')[0]}"


def edges(g, model: GcpModel, changes, edge, sensitive, internet: str):
    """After Rhino Security Labs' list of Google Cloud privilege escalation methods."""
    accounts = {p: node(p) for p in model.accounts}
    for n in accounts.values():
        g.add_node(n, kind="identity")
    data = []
    for r in model.rows["google_secret_manager_secret"]:
        data.append((f"Sensitive data {r['values'].get('secret_id')}", "secretmanager.versions.access",
                     ("secret_manager_secret", str(r["values"].get("secret_id")))))
    for r in model.rows["google_storage_bucket"]:
        name = str(r["values"].get("name"))
        labels = r["values"].get("labels") if isinstance(r["values"].get("labels"), dict) else {}
        from .graph import SENSITIVE_TAGS, SENSITIVE_VALUES
        if name in sensitive or any(str(k).lower() in SENSITIVE_TAGS and str(v).lower() in SENSITIVE_VALUES
                                    for k, v in labels.items()):
            data.append((f"Sensitive data {name}", "storage.objects.get", ("storage_bucket", name)))
    for label, _, _ in data:
        g.add_node(label, kind="data")
    held = defaultdict(set)
    grants = model.view(changes)
    for grant, statements, _ in grants:
        for p in grant.principals:
            held[p] |= model.expand(statements) if model.scope(grant)[0] in ("project", "folder", "organization") \
                else set()
    public = set()
    for grant, statements, _ in grants:
        names = model.expand(statements)
        where, which = model.scope(grant)
        wide = where in ("project", "folder", "organization")
        for p in grant.principals:
            if p in ("allusers", "allauthenticatedusers"):
                if "run.routes.invoke" in names or "cloudfunctions.functions.invoke" in names:
                    public.add(str(grant.rows[0]["values"].get("name") or grant.rows[0]["values"].get("service")
                                   or grant.rows[0]["values"].get("cloud_function")))
                me = internet
            else:
                me = node(p)
                if me not in g:
                    g.add_node(me, kind="identity")
            if wide and "resourcemanager.projects.setIamPolicy" in names:
                edge(g, me, ADMIN, "can give itself any role")
            if wide and "iam.roles.update" in names and any(p in x.principals and r and r.row for x, _, r in grants):
                edge(g, me, ADMIN, "can add permissions to its own custom role")
            launch = next((a for a in LAUNCH if a in names | held[p]), None)
            for other, there in accounts.items():
                if not wide and not (where == "service_account" and other.split(":")[1] in which.lower()):
                    continue
                how = next((w for a, w in IMPERSONATE.items() if a in names), None)
                if how:
                    edge(g, me, there, how)
                elif "iam.serviceAccounts.actAs" in names and launch:
                    edge(g, me, there, f"actAs with {launch}")
            for label, need, (kind_, name) in data:
                if need in names and (wide or (where == kind_ and which.endswith(name))):
                    edge(g, me, label, need)
    runs = []
    for r in model.rows["google_compute_instance"]:
        nics = r["values"].get("network_interface") or []
        runs.append((f"VM {r['values'].get('name')}", r["values"].get("service_account"),
                     "public IP address" if any("access_config" in n for n in nics if isinstance(n, dict)) else ""))
    for t in ("google_cloud_run_v2_service", "google_cloud_run_v2_job", "google_cloudfunctions2_function",
              "google_cloudfunctions_function"):
        for r in model.rows[t]:
            v = r["values"]
            inner = next(iter(v.get("template") or v.get("service_config") or [{}]), {})
            if t.endswith("_job"):
                inner = next(iter(inner.get("template") or [{}]), {})
            who = v.get("service_account_email") or inner.get("service_account") or inner.get("service_account_email")
            runs.append((f"{'Function' if 'function' in t else 'Cloud Run'} {v.get('name')}", who,
                         "open to everyone" if str(v.get("name")) in public else ""))
    for name, who, way in runs:
        g.add_node(name, kind="workload")
        if isinstance(who, list):
            who = next((x.get("email") for x in who if isinstance(x, dict)), None)
        if who:
            edge(g, name, node("serviceAccount:" + str(who).lower()), "runs as")
        if way:
            edge(g, internet, name, way)
