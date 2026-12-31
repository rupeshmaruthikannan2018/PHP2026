"""Work out the smallest policy the evidence supports, and write it back into the source."""
from __future__ import annotations

import json
import re
from collections import defaultdict
from dataclasses import dataclass, field, fields, replace
from datetime import date

from . import catalog, hcl, marks, waits
from .iam import Statement, as_list, covers, expand, match_action, match_resource, parse_policy, severe, touches
from .prove import never_wider
from .tfmodel import is_unknown, plain

USED, UNUSED, BLIND, KEEP, ASSUMED = "used", "unused", "blind", "keep", "assumed"
KEEP_MARK = marks.KEEP
KEEP_SID = "TrimguardKeep"  # the same for JSON, which has no comments: a statement id that starts like this

# Permissions CloudTrail never names, and the visible calls they are checked with.
# "service:x" means only roles trusted by that AWS service ever need it.
PARTNERS = {
    "s3:BypassGovernanceRetention": ("s3:DeleteObjectVersion", "s3:PutObjectRetention"),
    "s3:GetObjectVersionTorrent": ("s3:GetObjectTorrent",),
    "s3:GetAccountPublicAccessBlock": ("service:none",),
    "s3:PutAccountPublicAccessBlock": ("service:none",),
    "s3:PutAccessPointPublicAccessBlock": ("s3:CreateAccessPoint",),
    "s3:AllowVendedLogDeliveryForResource": ("logs:CreateDelivery",),
    "s3:InitiateReplication": ("service:batchoperations.s3.amazonaws.com",),
    "s3:PauseReplication": ("s3:PutReplicationConfiguration",),
    "sts:SetContext": ("sts:AssumeRole",),
    "ecs:AllowVendedLogDeliveryForResource": ("logs:CreateDelivery",),
    "lambda:PassNetworkConnector": ("lambda:CreateFunction", "lambda:UpdateFunctionConfiguration"),
    "lambda:PassCapacityProvider": ("lambda:CreateFunction", "lambda:UpdateFunctionConfiguration"),
    **{f"s3:{a}": ("service:s3.amazonaws.com",) for a in (
        "ReplicateObject", "ReplicateDelete", "ReplicateTags", "ReplicateObjectAnnotation",
        "ObjectOwnerOverrideToBucketOwner", "GetObjectVersionForReplication",
        "GetObjectVersionAnnotationForReplication")},
}
_RANDOM = re.compile(r"^(i|vol|snap|eni|sg|subnet|ami|vpc|lt|eipalloc)-[0-9a-f]{8,}$|^[0-9a-f-]{16,}$|\d{6,}")


@dataclass
class Settings:
    min_days: float = 90
    min_active_days: int = 3  # days an identity must have been at work before silence about the rest means something
    narrow_resources: bool = True
    max_resources: int = 10
    keep_unsure: bool = False  # keep what only a wildcard grants and no log can show, instead of asking about it
    keep_actions: list = field(default_factory=list)
    keep_principals: list = field(default_factory=list)
    last_accessed: dict = field(default_factory=dict)  # principal ARN -> services used, any call type
    sensitive: list = field(default_factory=list)
    forget_days: float = 400  # how long --history remembers a call
    admin_ports: dict = field(default_factory=dict)  # port -> name, beside the ones the rules know
    public_ports: list = field(default_factory=lambda: [80, 443])  # may be open to everyone
    sensitive_tags: dict = field(default_factory=dict)  # tag name -> values that mark data as sensitive

    keep_tags: dict = field(default_factory=dict)  # tag name -> values. An identity with such a tag is left alone
    accept: list = field(default_factory=list)  # what --guard may let through: what, until, why

    @staticmethod
    def now() -> date:
        return date.today()

    def shown(self) -> dict:
        """The settings that are not the usual ones, for the receipt."""
        plain = {f.name: getattr(self, f.name) for f in fields(self)}
        usual = {f.name: getattr(Settings(), f.name) for f in fields(self)}
        return json.loads(json.dumps({k: v for k, v in plain.items() if v != usual[k] and k != "last_accessed"}, default=str))

    def rules(self) -> dict:
        """What the Rego rules may look at, as input.config."""
        return {"admin_ports": {str(k): v for k, v in self.admin_ports.items()}, "public_ports": self.public_ports}


@dataclass
class Decision:
    action: str
    verdict: str
    reason: str
    count: int = 0
    last: str = ""


@dataclass(frozen=True)
class Edit:
    file: str
    start: int
    end: int
    text: str


@dataclass
class Change:
    """One policy before and after."""
    title: str
    file: str
    line: int
    principals: list
    before: list
    after: list
    edits: list
    decisions: list
    limit: int
    kind: str = "edit"  # edit, delete, replace-managed, harden, restore, rbac, grant, delete-grant, role
    cloud: str = "aws"  # aws, gcp, azure, kubernetes
    notes: list = field(default_factory=list)
    review: list = field(default_factory=list)  # reasons a person must look closely
    ruling: dict = field(default_factory=dict)  # what somebody decided about it, see decisions.py
    unread: list = field(default_factory=list)  # parts that decide about access and could not be read. They stay as they are
    scope: dict = field(default_factory=dict)  # the time the evidence covers, and on how many days each identity was at work
    proof: dict = field(default_factory=dict)
    blocked: str = ""
    source: object = None  # the Document, ManagedAttachment or Role this came from
    pairs: list = field(default_factory=list)  # (before, after) for each distinct instance
    broken: list = field(default_factory=list)  # logged requests the new policy would refuse
    replayed: int = 0
    backtest: dict = field(default_factory=dict)
    lives_in: str = ""  # Terraform address of the role that holds the permissions now
    ask: str = ""  # who may know
    chosen: bool = True  # False when the user left it out with --only or --skip

    def count(self, verdict: str) -> int:
        return len({d.action for d in self.decisions if d.verdict == verdict})

    def everywhere(self, side: int) -> list:
        """What it said before (0) or says after (1), in every place the code runs."""
        return list(dict.fromkeys(s for pair in self.pairs for s in pair[side])) or (self.after if side else self.before)

    @property
    def tier(self) -> str:
        return "blocked" if self.blocked else "review" if self.review else "verified"


@dataclass
class Skipped:
    title: str
    reason: str
    kind: str = "held"  # held, unused-principal, nothing-to-do
    cloud: str = "aws"
    text: str = ""  # something ready to paste


class Refiner:
    def __init__(self, project, usage, coverage, settings: Settings):
        self.p, self.usage, self.coverage, self.cfg = project, usage, coverage, settings
        self.by_principal = usage.by_principal()
        self.changes: list[Change] = []
        self.skipped: list[Skipped] = []
        self._symbols: dict = {}
        self._homes = {p.arn: project.resource(p.address)["module"].top for p in project.principals.values()} if len(
            {m.top for m in project.modules}) > 1 else {}
        self._copies = {(m.top, m.path, plain(m.address)): m for m in project.modules} if self._homes else {}
        self._unexplained: dict = {}
        self._profiles = {}
        for r in project.resources:
            if r["type"] == "aws_iam_instance_profile":
                role = project.named("role", r["values"].get("role"), r["module"])
                self._profiles[str(r["values"].get("name"))] = role.arn if role else None

    # ---- evidence ---------------------------------------------------------
    def members(self, arns) -> list[str]:
        """A group acts through its users."""
        out = set()
        for arn in arns:
            p = self.p.principals[arn]
            if p.kind == "group":
                out |= {u.arn for u in self.p.principals.values() if arn in u.groups}
            else:
                out.add(arn)
        return sorted(out)

    def translate(self, arn, source, target):
        """The same resource in another place the code runs: the bucket of test as the bucket of production."""
        if not self._homes or not arn or source.top is target.top:
            return arn
        source = self._copies.get((source.top, target.path, plain(target.address)))
        there = {text: name for name, text in self.symbols(target).items()}
        for name, text in self.symbols(source).items() if source else ():
            if text in there and (arn == name or arn.startswith((name + "/", name + ":"))):
                return there[text] + arn[len(name):]
        return arn

    def evidence(self, arns, module=None) -> dict[str, set]:
        out = defaultdict(set)
        for arn in arns:
            home = self._homes.get(arn) if module else None
            for action, res in self.by_principal.get(arn, {}).items():
                for r in res:
                    if r and r.startswith("instance-profile:"):
                        r = self._profiles.get(r.split(":", 1)[1])
                    if home and home is not module.top:
                        r = self.translate(r, home, module)
                    out[action].add(r)
        return out

    def unexplained(self, arns) -> set:
        """Actions that succeeded although no statement of these identities appears to allow them."""
        key = tuple(arns)
        if key not in self._unexplained:
            found = set()
            for arn in arns:
                p = self.p.principals[arn]
                held = [p, *(self.p.principals[g] for g in p.groups)]
                rules = [v for h in held for d in h.policies for row in d.of(h.arn) for v in row]
                rules += [s for m in self.p.managed if m.principal in {h.arn for h in held}
                          for s in parse_policy(catalog.managed_policies()[m.policy_arn])]
                for action, resources in self.evidence([arn]).items():
                    if not all(any(s.effect == "Allow" and s.matches(action, r) for s in rules) for r in resources):
                        found.add(action)
            self._unexplained[key] = found
        return self._unexplained[key]

    def _trusted_by(self, arns, service) -> bool:
        return any(service in as_list((s.get("Principal") or {}).get("Service"))
                   for a in arns for s in self.p.principals[a].trust
                   if isinstance(s.get("Principal"), dict))

    def judge(self, statement_values, arns, used: dict, by_author=True) -> list[Decision]:
        """Give every action these statements grant a verdict and the reason for it."""
        granted = sorted({a for v in statement_values for a in expand(v)})
        patterns = {p for v in statement_values for p in v.actions}
        # AWS wrote the managed policies, so a service listed there says nothing about intent.
        named = {p.split(":")[0].lower() for p in patterns if by_author and ":" in p and "*" not in p.split(":")[0]}
        resources = tuple({r for v in statement_values for r in v.resources}) or ("*",)
        busy = {a.split(":")[0] for a in used}
        unmapped = {s for a in arns for s in self.usage.unmapped.get(a, ())}
        data_blind = {a.split(":")[0] for a in granted if catalog.canonical(a)
                      and catalog.visibility(a)[0] == catalog.DATA_EVENT and not self.coverage.sees(a, resources)[0]}
        out = []
        for a in granted:
            svc = a.split(":")[0]
            if a in used and any(v.matches(a, r) for v in statement_values for r in used[a]):
                keys = [(p, a, r) for p in arns for r in self.by_principal.get(p, {}).get(a, ())]
                out.append(Decision(a, USED, "seen in the logs", sum(self.usage.seen[k] for k in keys),
                                    max((self.usage.last[k] for k in keys), default="")))
                continue
            if a in used and a in self.unexplained(arns):
                # The call worked, yet no statement seems to allow it on that resource. Either a
                # resource policy did, or this tool misread the resource. Do not bet on the first.
                out.append(Decision(a, BLIND, "it was used on a resource this tool could not match to any statement"))
                continue
            if any(match_action(k, a) for k in self.cfg.keep_actions):
                out.append(Decision(a, KEEP, "kept by your settings"))
                continue
            if catalog.canonical(a) is None:
                out.append(Decision(a, BLIND, "this action is not in the AWS list this tool ships with"))
                continue
            if svc in unmapped:
                out.append(Decision(a, BLIND, f"the logs hold {svc} calls this tool could not match to a permission"))
                continue
            seen, why = self.coverage.sees(a, resources)
            if seen:
                out.append(Decision(a, UNUSED, "the logs would show it, and it never appears"))
                continue
            tracked = [self.cfg.last_accessed.get(p) for p in arns]
            if all(t is not None for t in tracked) and not any(svc in t for t in tracked):
                out.append(Decision(a, UNUSED, f"AWS last-accessed data shows no {svc} call of any kind"))
                continue
            literal = any(a.lower() == q.lower() for q in patterns)
            if self.cfg.keep_unsure and not literal and svc in busy and \
                    (a in catalog.SILENT or a not in PARTNERS and catalog.visibility(a)[0] == catalog.NEVER):
                out.append(Decision(a, KEEP, "CloudTrail has no record type for it, and you asked to keep what is not sure"))
                continue
            if a in catalog.SILENT:
                if literal:
                    out.append(Decision(a, BLIND, "CloudTrail never records it, and it is used without other calls"))
                else:
                    out.append(Decision(a, ASSUMED, "nobody asked for it by name, only a wildcard grants it, and "
                                                    "CloudTrail has no record type for it"))
                continue
            if a in PARTNERS:
                idle = all((not self._trusted_by(arns, p[8:])) if p.startswith("service:") else
                           (p not in used and self.coverage.sees(p, resources)[0]) for p in PARTNERS[a])
                if idle:
                    out.append(Decision(a, UNUSED, "only checked together with calls that never happened"))
                    continue
            elif catalog.visibility(a)[0] == catalog.NEVER and not (literal and by_author) and svc not in busy \
                    and svc not in data_blind:
                out.append(Decision(a, UNUSED, f"only checked together with other {svc} calls, and there were none"))
                continue
            if catalog.visibility(a)[0] == catalog.NEVER and not literal:
                out.append(Decision(a, ASSUMED, "nobody asked for it by name, only a wildcard grants it, and "
                                                "CloudTrail has no record type for it"))
                continue
            if svc not in named and svc not in busy:
                out.append(Decision(a, ASSUMED, f"nobody asked for {svc} by name, and no {svc} activity was seen "
                                                f"({why})"))
                continue
            out.append(Decision(a, BLIND, why))
        return out

    # ---- resources --------------------------------------------------------
    def symbols(self, module) -> dict:
        if module not in self._symbols:
            self._symbols[module] = self.p.symbols(module)
        return self._symbols[module]

    def generalise(self, action: str, arns: set, known: dict) -> list[str] | None:
        """Turn the resources seen in the logs into patterns. None means keep the original."""
        if None in arns or "*" in arns or not arns:
            return None
        out = set()
        for arn in arns:
            hit = next((k for k in known if k == arn or touches(k, arn)), None)
            if hit:
                out.add(hit)
                continue
            head, _, rest = arn.partition(":::")
            if arn.startswith("arn:aws:s3") and "/" in rest:
                out.add(f"{head}:::{rest.split('/')[0]}/*")
                continue
            if ":log-group:" in arn:
                out.add(":".join(arn.split(":")[:7]) + ":*")
                continue
            if ":table/" in arn and "/index/" in arn:
                out.add(arn.split("/index/")[0] + "/index/*")
                continue
            base, sep, last = (arn.rpartition("/") if "/" in arn.split(":", 5)[-1] else arn.rpartition(":"))
            out.add(f"{base}{sep}*" if _RANDOM.search(last) else arn)
        return sorted(out) if len(out) <= self.cfg.max_resources else None

    def narrowed(self, action, statement: Statement, observed: set, known: dict) -> tuple:
        """Resources for one used action: never wider than the original statement."""
        if not self.cfg.narrow_resources or not statement.resources or not catalog.resource_patterns(action):
            return statement.resources
        observed = {r for r in observed if statement.matches_resource(r)}
        wanted = self.generalise(action, observed, known)
        if wanted is None:
            return statement.resources
        out = []
        for w in wanted:
            inside = [o for o in statement.resources if covers(o, w)]
            if inside:
                out.append(w)
            else:  # the original was tighter here, so keep the original entries that were used
                out += [o for o in statement.resources if any(touches(o, r) for r in observed)
                        and (covers(w, o) or match_resource(w, o))]
        out = list(dict.fromkeys(out))
        if not out or not all(any(touches(o, r) for o in out) for r in observed):
            return statement.resources
        return tuple(out)

    def groups(self, statement: Statement, decisions, used, known, same_everywhere=True) -> list[Statement]:
        """Rebuild one Allow statement as the fewest statements that grant only what is kept."""
        kept = [d for d in decisions if d.verdict in (USED, BLIND, KEEP)]
        if not kept:
            return []
        if len(kept) == len(decisions) and not any(d.verdict == USED for d in kept):
            return [statement]
        sets: dict[tuple, list] = {}
        for d in sorted(kept, key=lambda d: d.verdict != USED):
            res = statement.resources
            # A trail that records some buckets or tables only says nothing about use of the others.
            partial = catalog.canonical(d.action) and catalog.visibility(d.action)[0] == catalog.DATA_EVENT and \
                not self.coverage.sees(d.action, statement.resources)[0]
            if d.verdict == USED and same_everywhere and not partial:
                res = self.narrowed(d.action, statement, used[d.action], known)
            sets.setdefault(tuple(sorted(res)), []).append(d.action)
        merged: list[tuple[list, list]] = []
        for res, acts in sets.items():
            for m in merged:
                union = list(dict.fromkeys([*m[1], *res]))
                if acts[0].split(":")[0] == m[0][0].split(":")[0] and \
                        all(_same_reach(a, m[1], union) for a in m[0]) and \
                        all(_same_reach(a, res, union) for a in acts):
                    m[0].extend(acts)
                    m[1][:] = union
                    break
            else:
                merged.append((list(acts), list(res)))
        out = []
        for i, (acts, res) in enumerate(merged):
            order = [r for r in statement.resources if r in res]
            res = tuple(order + [r for r in res if r not in order])
            out.append(replace(statement, actions=_compress(statement, acts), not_actions=(), resources=res,
                               sid=statement.sid if i == 0 or not statement.sid else f"{statement.sid}{i + 1}"))
        return out

    # ---- whole documents --------------------------------------------------
    def run(self):
        for doc in self.p.documents.values():
            self._document(doc)
        same = defaultdict(list)
        for att in self.p.managed:
            same[att.block.file, att.block.start, plain(att.address)].append(att)
        for some in same.values():
            self._managed(some[0], some)
        return self

    def _there(self, statements, source, target) -> list:
        """Planned statements as they read in another place the code runs."""
        if source.top is target.top:
            return list(statements)
        return [replace(s, resources=tuple(self.translate(r, source, target) for r in s.resources)) for s in statements]

    def _gate(self, title, arns) -> str | None:
        """Reasons to leave a policy alone before looking at its statements."""
        for a in arns:
            p = self.p.principals[a]
            if any(re.fullmatch(k.replace("*", ".*"), n) for k in self.cfg.keep_principals for n in (p.name, a)):
                self.skipped.append(Skipped(title, f"{p.name} is on your keep list"))
                return "keep"
            if is_unknown(p.name):
                self.skipped.append(Skipped(title, f"the real name of {p.address} is only known to Terraform; "
                                                   "supply a state file"))
                return "unknown"
        if not any(self.by_principal.get(a) or self.usage.unmapped.get(a) for a in arns):
            who = ", ".join(self.p.principals[a].name for a in arns) or "nobody"
            why = (f"{who} made no call the logs could show. Confirm it is not an emergency or yearly identity, "
                   "then remove it by hand")
            self.skipped.append(Skipped(title, why, "unused-principal"))
            return "idle"
        return None

    def _document(self, doc):
        if doc.hold:
            self._by_hand(doc)
            return
        if not doc.principals:
            self.skipped.append(Skipped(doc.name, "it is not attached to anyone in this code"))
            return
        arns = self.members(doc.principals)
        if self._gate(doc.name, arns):
            return
        used, known = self.evidence(arns, doc.module), self.symbols(doc.module)
        text = self.p.texts[doc.file]
        before, after, decisions, plan, notes = [], [], [], [], []
        for st in doc.statements:
            first = st.values[0]
            before += list(dict.fromkeys(st.values))
            span = text[text.rfind("\n", 0, max(0, text.rfind("\n", 0, st.start))) + 1:st.end]
            hold = st.hold or ((first.sid or "").startswith(KEEP_SID) and f"its id starts with {KEEP_SID}") or (
                marks.active(span, self.cfg.now()) and st.kind != "json" and "it is marked trimguard:keep")
            if not hold and st.kind != "json" and (day := marks.ended(span, self.cfg.now())):
                notes.append(f"Statement {first.sid or st.index + 1} was protected until {day}, so it is judged again.")
            if first.effect != "Allow" or hold:
                if hold:
                    notes.append(f"Statement {first.sid or st.index + 1} was left alone: {hold}.")
                after += list(dict.fromkeys(st.values))
                plan.append([first] if st.kind == "json" else None)
                continue
            verdicts = self.judge(st.values, arns, used)
            decisions += verdicts
            same = len(set(st.values)) == 1
            new = self.groups(first, verdicts, used, known, same)
            plan.append(None if new == [first] and st.kind != "json" else new)
            if same:
                after += new
            else:
                after += [replace(v, actions=n.actions, not_actions=()) for v in dict.fromkeys(st.values) for n in new]
        if before == after:
            self.skipped.append(Skipped(doc.name, "nothing in it can be shown to be unused", "nothing-to-do"))
            return
        change = Change(doc.name, doc.file, text.count("\n", 0, doc.span[0]) + 1, arns, before, after, [],
                        decisions, doc.limit, notes=notes, source=doc)
        count = max(len(st.values) for st in doc.statements)
        for i in range(count):
            old = [st.values[min(i, len(st.values) - 1)] for st in doc.statements]
            home = doc.homes[i] if len(doc.homes) == count else doc.module
            new = []
            for st, planned in zip(doc.statements, plan):
                value = st.values[min(i, len(st.values) - 1)]
                if planned is None:
                    new.append(value)
                elif len(set(st.values)) == 1:
                    new += self._there(planned, doc.module, home)
                else:
                    new += [replace(value, actions=n.actions, not_actions=()) for n in planned]
            if (old, new) not in change.pairs:
                change.pairs.append((old, new))
        if after:  # a Deny statement is reason enough to keep the policy
            try:
                change.edits = write_document(self.p, doc, plan, known)
            except ValueError as err:
                change.blocked = str(err)
        else:
            change.kind = "delete"
            change.edits, change.blocked = self._delete(doc)
            change.after = []
            change.pairs = [(b, []) for b, _ in change.pairs]
        self._finish(change)

    def _by_hand(self, doc):
        """A policy this tool must not edit, but whose content it knows, still gets a smaller one to paste."""
        arns = self.members(doc.principals)
        rows = [v for st in doc.statements for v in dict.fromkeys(st.values)]
        known_all = rows and all(len(set(st.values)) == 1 for st in doc.statements) and \
            not any(is_unknown(a) for v in rows for a in v.actions) and not any(is_unknown(self.p.principals[a].name) for a in arns)
        after, why, text = [], doc.hold, ""
        if doc.strangers:
            why += ". What it needs is not known, so no smaller policy is offered"
        elif known_all and any(self.by_principal.get(a) for a in arns):
            used, known = self.evidence(arns, doc.module), self.symbols(doc.module)
            for v in rows:
                after += [v] if v.effect != "Allow" or (v.sid or "").startswith(KEEP_SID) else \
                    self.groups(v, self.judge([v], arns, used), used, known)
            if after == rows:
                why += ". Nothing in it can be shown to be unused"
            elif not after:
                why += ". The logs show no use of anything in it, so it may be possible to remove it"
            elif never_wider(rows, after)["proved"]:
                why += ". The logs support the smaller policy below. It is proved to allow nothing new"
                text = json.dumps({"Version": "2012-10-17", "Statement": [s.to_json() for s in after]}, indent=2)
        self.skipped.append(Skipped(doc.name, why, text=text))

    def _finish(self, change: Change):
        u = self.usage
        if u.days < self.cfg.min_days:
            change.review.append(waits.later(f"the logs cover {u.days:.0f} days, less than the {self.cfg.min_days:.0f} you "
                                             "asked for", waits.after(u.start, self.cfg.min_days)))
        if u.malformed:
            change.review.append(f"{u.malformed} log entries or files could not be read, so evidence may be missing")
        if u.nameless:
            change.review.append(f"{u.nameless} calls do not say which role or user made them")
        change.review += log_doubts(u, self.coverage)
        change.review += data_doubts(u, self.cfg.min_days, {
            catalog.visibility(d.action)[1] for d in change.decisions
            if d.verdict == UNUSED and catalog.canonical(d.action) and not d.reason.startswith("AWS last-accessed")
            and catalog.visibility(d.action)[0] == catalog.DATA_EVENT})
        assumed = {d.action for d in change.decisions if d.verdict == ASSUMED}
        busy = {d.action.split(":")[0] for d in change.decisions if d.verdict == USED}
        idle = {a for a in assumed if a.split(":")[0] not in busy}
        if idle:
            change.review.append(waits.give(f"{len(idle)} actions in {len({a.split(':')[0] for a in idle})} services were granted "
                                 "only by a wildcard and dropped because the service showed no activity, which these "
                                 "logs cannot fully prove. AWS last-accessed data would settle it",
                                 "AWS last-accessed data (--last-accessed)"))
        if assumed - idle:
            change.review.append(f"{len(assumed - idle)} permissions that CloudTrail has no record type for were "
                                 "granted only by a wildcard and dropped: " + ", ".join(sorted(assumed - idle)[:12])
                                 + (" ..." if len(assumed - idle) > 12 else "") + ". --keep-unsure keeps them")
        size = len(json.dumps({"Version": "2012-10-17", "Statement": [s.to_json() for s in change.after]},
                              separators=(",", ":")))
        if size > change.limit:
            change.blocked = f"the exact policy is {size} characters, over the AWS limit of {change.limit}"
        self.changes.append(change)

    def _delete(self, doc):
        """Nothing in the policy is used: remove the policy and what attaches it."""
        refs = set()
        for addr in doc.owners:
            r = next((r for r in self.p.resources if r["address"] == addr), None)
            if r is None:
                return [], "nothing in it is used, but it is written inside its role; remove it by hand"
            refs.add((r["type"], r["name"], r["module"].path))
        return self._cut(refs)

    def _cut(self, refs):
        """Edits that remove these resources and what attaches them, unless other code needs them."""
        edits = []
        for rtype, name, path in refs:
            mod = next(m for m in self.p.modules if m.path == path)
            targets = [mod.resources[(rtype, name)]]
            word = re.compile(rf"\b{re.escape(rtype)}\.{re.escape(name)}\b")
            for f in mod.files():
                for m in word.finditer(self.p.texts[f]):
                    holder = next((b for b in mod.resources.values()
                                   if b.file == f and b.start <= m.start() < b.end), None)
                    if holder is None or not holder.labels[0].endswith("_policy_attachment"):
                        return [], "nothing in it is used, but other code refers to it; remove it by hand"
                    if holder not in targets:
                        targets.append(holder)
            for b in targets:
                edits.append(_cut_block(self.p.texts[b.file], b))
        return edits, ""

    def _managed(self, att, some):
        title = f"{plain(att.address)} ({att.policy_arn.rsplit('/', 1)[-1]})"
        statements = parse_policy(catalog.managed_policies()[att.policy_arn])
        arns = self.members([a.principal for a in some])
        size = len({a for s in statements if s.effect == "Allow" for a in expand(s)})
        if self._gate(title, arns):
            return
        used, known = self.evidence(arns, att.module), self.symbols(att.module)
        after, decisions = [], []
        for s in statements:
            if s.effect != "Allow":
                after.append(s)
                continue
            verdicts = self.judge([s], arns, used, by_author=False)
            decisions += verdicts
            after += self.groups(replace(s, sid=""), verdicts, used, known)
        gone = [d for d in decisions if d.verdict in (UNUSED, ASSUMED)]
        if not any(catalog.level(d.action) in "PW" for d in gone if catalog.canonical(d.action)) or \
                (size < 50 and len(gone) < size / 2 and not any(severe(d.action) for d in gone)):
            self.skipped.append(Skipped(title, "this AWS managed policy is already close to what is used",
                                        "nothing-to-do"))
            return
        text = self.p.texts[att.block.file]
        change = Change(title, att.block.file, text.count("\n", 0, att.block.start) + 1, arns, statements, after, [],
                        decisions, POLICY_BY_KIND[self.p.principals[att.principal].kind], kind="replace-managed",
                        source=att)
        for a in some:
            pair = (statements, self._there(after, att.module, a.module))
            if pair not in change.pairs:
                change.pairs.append(pair)
        change.twins = some
        if not att.editable:
            change.blocked = "it is attached in a way that covers several identities; replace it by hand"
        elif not after:
            change.kind = "delete"
            change.edits, change.blocked = self._cut([(att.block.labels[0], att.block.labels[1], att.module.path)])
        else:
            kind = self.p.principals[att.principal].kind
            name = re.sub(r"[^\w+=,.@-]", "-", att.policy_arn.rsplit("/", 1)[-1])
            body = _hcl_policy(after, known)
            new = (f'resource "aws_iam_{kind}_policy" "{att.block.labels[1]}" {{\n'
                   f'  name = "least-privilege-{name}"\n  {kind} = {att.target_text}\n'
                   f"  policy = {body}\n}}")
            change.edits = [Edit(att.block.file, att.block.start, att.block.end, new)]
            change.notes.append("Terraform swaps the attachment for an inline policy. There can be a second or two "
                                "between the two steps, so apply it in a quiet moment.")
        self._finish(change)


QUIET_DAYS = 14
LONG = 100  # names in one statement before they are put together by their first word


def log_doubts(usage, coverage) -> list[str]:
    """Holes in the log itself, which no single permission shows."""
    out = []
    gap, last, back = usage.silence()
    if gap > QUIET_DAYS:
        out.append(f"the log holds nothing at all for {gap} days after {last}, until {back}. The trail may have been "
                   "off, or files may be missing")
    others = usage.regions - {coverage.home, "us-east-1"}  # global services report to us-east-1
    if coverage.home is not None and len(others) <= (0 if coverage.home else 1):
        out.append("the trail records one region only, so work in other regions would not show")
    if usage.looked_up and len(usage.regions) < 2:
        out.append("the event history is kept per region, and all of this comes from "
                   f"{min(usage.regions, default='an unknown one')}. Look up the other regions you use as well")
    return out


def data_doubts(usage, min_days: float, types) -> list[str]:
    """Trail settings say what is logged now. The log itself shows since when."""
    out = []
    for t in sorted(types):
        since = usage.shown_since.get(t)
        if since is None:
            out.append(f"the trail is set to log {t} data events, but this log holds none from anyone. Check that it "
                       "really does")
        elif usage.since(since) < min(min_days, usage.days * 0.9):
            out.append(f"{t} data events only appear from {since[:10]}, {usage.since(since):.0f} days before the end "
                       "of the log. Logging may have been switched on then")
    return out


POLICY_BY_KIND = {"role": 10240, "user": 2048, "group": 5120}


def _same_reach(action, own, union) -> bool:
    """Sharing the union of resources gives this action nothing new."""
    shapes = catalog.resource_patterns(action)

    def fits(r):
        if action.startswith("s3:") and ":::" in r:
            wants_object = any(":::" in s and "/*" in s for s in shapes)
            return ("/" in r.split(":::")[-1]) == wants_object
        return not shapes or any(match_resource(s, r) or covers(r, s) for s in shapes)
    return {r for r in union if fits(r)} <= set(own)


def _compress(statement: Statement, actions: list) -> tuple:
    """Keep the author's own patterns where everything they cover is kept."""
    left, out = set(actions), []
    for p in statement.actions:
        real = expand(Statement("Allow", (p,)))
        if real and set(real) <= left:
            out.append(p)
            left -= set(real)
    return tuple(out + _by_word(statement, left))


def _by_word(statement: Statement, actions: set) -> list:
    """Hundreds of names do not fit into a policy. ec2:Describe* stands for all of its kind when each one is kept and
    the original allowed the pattern itself, so it is never wider than what was there. If one of them goes, the
    next word is tried: ec2:DescribeVpc*."""
    if len(actions) <= LONG:
        return sorted(actions)
    wild = [p[:-1].lower() for p in statement.actions if p.endswith("*") and "*" not in p[:-1] and "?" not in p]

    def shorten(names, start):
        groups, out = defaultdict(set), []
        for a in names:
            word = re.match(r"[\w-]+:" if not start else r"[A-Z]*[a-z0-9]*|.", a[len(start):])
            groups[start + word[0] if word else a].add(a)
        for head, some in groups.items():
            if len(some) < 3 or head == start:
                out += some
            elif any(head.lower().startswith(w) for w in wild) and set(expand(Statement("Allow", (head + "*",)))) <= actions:
                out.append(head + "*")
            else:
                out += shorten(some, head)
        return out
    found = shorten(actions, "")
    heads = tuple(p[:-1] for p in found if p.endswith("*"))
    return sorted(p for p in found if p.endswith("*") or not p.startswith(heads))


# ---- writing -----------------------------------------------------------------
def _line_indent(text: str, pos: int) -> str:
    start = text.rfind("\n", 0, pos) + 1
    return re.match(r"[ \t]*", text[start:]).group()


def _cut_block(text: str, block) -> Edit:
    """Remove a block, the comment directly above it, and one blank line."""
    start = text.rfind("\n", 0, block.start) + 1
    while start > 0:
        prev = text.rfind("\n", 0, start - 1) + 1
        if not text[prev:start].lstrip().startswith(("#", "//")) or text[prev:start].lstrip().startswith("# ---"):
            break
        start = prev
    end = block.end
    while end < len(text) and text[end] in " \t":
        end += 1
    end += text[end:end + 1] == "\n"
    end += text[end:end + 1] == "\n"
    return Edit(block.file, start, end, "")


def _reference(value: str, known: dict, raw: dict) -> tuple[str, str] | None:
    """(expression, leftover text) naming an ARN through Terraform."""
    if value in known:
        return known[value], ""
    for arn, expr in known.items():
        if value.startswith(arn) and value[len(arn):len(arn) + 1] in ("/", ":"):
            return expr, value[len(arn):]
    return None


def _hcl_value(value: str, known: dict, raw: dict, ampersand=False) -> str:
    if value in raw:
        return raw[value]
    if is_unknown(value):
        raise ValueError(f"the resource {value} cannot be written back")
    ref = _reference(value, known, raw)
    if ref:
        return ref[0] if not ref[1] else '"${' + ref[0] + "}" + hcl.quote(ref[1])[1:]
    text = hcl.quote(value)
    return re.sub(r"\$\$\{([^}]*)\}", r"&{\1}", text) if ampersand else text


def _hcl_list(items: list[str], indent: str, always=False) -> str:
    if len(items) == 1:
        return f"[{items[0]}]" if always else items[0]
    return "[\n" + "".join(f"{indent}  {i},\n" for i in items) + f"{indent}]"


def _edit_list(text, node, keep_text: list[str], indent, always) -> str:
    """New text for a list. Lines that stay are left exactly as written, comments included."""
    if node.kind == "tup" and node.items:
        parts = [text[n.start:n.end] for n in node.items]
        lines_ok = len({text.count("\n", 0, n.start) for n in node.items}) == len(node.items) and \
            text.count("\n", node.start, node.items[0].start) > 0
        if lines_ok and set(keep_text) <= set(parts) and text.count("\n", node.items[-1].end, node.end) > 0:
            out, pos = [], node.start
            for n, src in zip(node.items, parts):
                if src in keep_text:
                    continue
                a = text.rfind("\n", 0, n.start) + 1
                b = text.find("\n", n.end) + 1
                out.append(text[pos:a])
                pos = b
            return "".join(out) + text[pos:node.end]
    return _hcl_list(keep_text, indent, always)


def _statement_text(text, st, new: Statement, known, first: bool) -> str:
    """The statement's own source with its actions and resources replaced."""
    if st.kind == "obj":
        nodes = {str(k.value): (k, v) for k, v in st.node.items}
        keys = {"Action": "Action", "NotAction": "NotAction", "Resource": "Resource", "Sid": "Sid"}
        always = False
    else:
        nodes = {k: (a, a.expr) for k, a in st.node.attrs.items()}
        keys = {"Action": "actions", "NotAction": "not_actions", "Resource": "resources", "Sid": "sid"}
        always = True
    edits = []
    indent = _line_indent(text, next(iter(nodes.values()))[0].start)
    old = st.values[0]
    acts = [hcl.quote(a) for a in new.actions]
    if keys["Action"] in nodes:
        if new.actions != old.actions:
            _, v = nodes[keys["Action"]]
            edits.append((v.start, v.end, _edit_list(text, v, acts, indent, always)))
    else:
        k, v = nodes[keys["NotAction"]]
        name = keys["Action"]
        edits.append((k.start, k.start + len(keys["NotAction"]), name))
        edits.append((v.start, v.end, _hcl_list(acts, indent, always)))
    if new.resources != old.resources and keys["Resource"] in nodes:
        _, v = nodes[keys["Resource"]]
        res = [_hcl_value(r, known, st.raw_resources, ampersand=always) for r in new.resources]
        edits.append((v.start, v.end, _edit_list(text, v, res, indent, always)))
    if new.sid != old.sid and keys["Sid"] in nodes:
        _, v = nodes[keys["Sid"]]
        edits.append((v.start, v.end, hcl.quote(new.sid)))
    out, pos = [], st.start
    for a, b, s in sorted(edits):
        out += [text[pos:a], s]
        pos = b
    return "".join(out) + text[pos:st.end]


def write_document(project, doc, plan: list, known: dict) -> list[Edit]:
    """Edits that turn the document into the planned statements. None in `plan` means untouched."""
    text = project.texts[doc.file]
    if doc.kind in ("heredoc", "jsonfile", "string"):
        return [_write_json(text, doc, plan, known)]
    edits = []
    for st, new in zip(doc.statements, plan):
        if new is None:
            continue
        indent = _line_indent(text, st.start)
        if new:
            pieces = [_statement_text(text, st, s, known, i == 0) for i, s in enumerate(new)]
            listed = doc.kind == "block" or doc.container.kind == "tup"
            if not listed and len(pieces) > 1:
                pieces = ["[" + ", ".join(pieces) + "]"]
            glue = f",\n{indent}" if doc.kind == "obj" else f"\n\n{indent}"
            edits.append(Edit(doc.file, st.start, st.end, glue.join(pieces)))
            continue
        # The whole statement goes, with its comma and the rest of its line.
        start, end = st.start, st.end
        tail = re.compile(r"[ \t]*,?[ \t]*").match(text, end).end()
        line = text.rfind("\n", 0, start) + 1
        if not text[line:start].strip() and text[tail:tail + 1] in ("\n", ""):
            start, end = line, tail + 1
            if text[end:end + 1] == "\n" and doc.kind == "block":
                end += 1
        else:
            end = tail
        edits.append(Edit(doc.file, start, end, ""))
    return edits


def add_statements(project, doc, new: list[Statement], known: dict, when: str) -> list[Edit]:
    """Edits that put statements after the last one, marked so that a later run leaves them alone."""
    text = project.texts[doc.file]
    if doc.kind in ("heredoc", "jsonfile", "string"):
        return [_write_json(text, doc, [None] * len(doc.statements), known, new)]
    last = max(doc.statements, key=lambda s: s.end)
    pad = _line_indent(text, last.start)
    mark = f"# {marks.given_back(when)}"
    if doc.kind == "block":
        return [Edit(doc.file, last.end, last.end, "".join(
            f"\n\n{pad}{mark}\n{pad}{_block_statement(s, known, pad)}" for s in new))]
    items = "".join(f",\n{pad}{mark}\n{pad}{_hcl_statement(s, known, pad)}" for s in new)
    if doc.container.kind == "tup":
        return [Edit(doc.file, last.end, last.end, items)]
    return [Edit(doc.file, last.start, last.start, "["), Edit(doc.file, last.end, last.end, items + "]")]


def _block_statement(s: Statement, known, pad) -> str:
    out = ["statement {"]
    for key, vals in (("actions", s.actions), ("resources", s.resources), ("not_resources", s.not_resources)):
        if vals:
            texts = [hcl.quote(v) if key == "actions" else _hcl_value(v, known, {}, ampersand=True) for v in vals]
            out.append(f"  {key} = {_hcl_list(texts, pad + '  ', always=True)}")
    for test, keys in (json.loads(s.condition) if s.condition else {}).items():
        for variable, values in keys.items():
            out += ["  condition {", f"    test = {hcl.quote(test)}", f"    variable = {hcl.quote(variable)}",
                    "    values = [" + ", ".join(_hcl_value(v, {}, {}, ampersand=True) for v in as_list(values)) + "]",
                    "  }"]
    return f"\n{pad}".join([*out, "}"])


def _write_json(text, doc, plan, known, extra=()) -> Edit:
    body = {k: v for k, v in doc.container.items() if k != "Statement"}
    statements = []

    def written(r):
        ref = _reference(r, known, {}) if doc.kind == "heredoc" else None
        literal = r.replace("${", "$${") if doc.kind == "heredoc" else r
        return "${" + ref[0] + "}" + ref[1] if ref else literal
    for st, new in zip(doc.statements, plan):
        old = st.values[0]
        for s in new if new is not None else [old]:
            raw = dict(st.node)
            if s.actions != old.actions:
                raw = {("Action" if k == "NotAction" else k): v for k, v in raw.items()}
                raw["Action"] = list(s.actions) if len(s.actions) > 1 else s.actions[0]
            if s.resources != old.resources:
                res = [st.raw_resources.get(r) or written(r) for r in s.resources]
                raw["Resource"] = res if len(res) > 1 else res[0]
            if s.sid != old.sid:
                raw["Sid"] = s.sid
            statements.append(raw)
    for s in extra:
        statements.append({**s.to_json(), **({"Resource": [written(r) for r in s.resources]} if s.resources else {})})
    body["Statement"] = statements
    if doc.kind == "string":
        return Edit(doc.file, *doc.span, hcl.quote(json.dumps(body)))
    dumped = json.dumps(body, indent=2, ensure_ascii=False)
    old_text = text[doc.span[0]:doc.span[1]]
    indent = re.match(r"\s*", old_text).group().rsplit("\n", 1)[-1]
    dumped = "\n".join(indent + line for line in dumped.split("\n"))
    return Edit(doc.file, *doc.span, dumped + ("\n" if old_text.endswith("\n") or doc.kind == "heredoc" else ""))


def _hcl_statement(s: Statement, known, pad: str) -> str:
    out = ["{\n"]
    if s.sid:
        out.append(f"{pad}  Sid = {hcl.quote(s.sid)}\n")
    out.append(f"{pad}  Effect = {hcl.quote(s.effect)}\n")
    for key, vals in (("Action", s.actions), ("NotAction", s.not_actions)):
        if vals:
            out.append(f"{pad}  {key} = {_hcl_list([hcl.quote(v) for v in vals], pad + '  ')}\n")
    for key, vals in (("Resource", s.resources), ("NotResource", s.not_resources)):
        if vals:
            out.append(f"{pad}  {key} = {_hcl_list([_hcl_value(v, known, {}) for v in vals], pad + '  ')}\n")
    if s.condition:
        cond = "\n".join((f"{pad}  " + x if i else x) for i, x in
                         enumerate(json.dumps(json.loads(s.condition), indent=2).split("\n")))
        out.append(f"{pad}  Condition = {cond.replace('${', '$${')}\n")
    return "".join(out) + pad + "}"


def _hcl_policy(statements, known) -> str:
    pad = " " * 6
    items = "".join(f"{pad}{_hcl_statement(s, known, pad)},\n" for s in statements)
    return 'jsonencode({\n    Version = "2012-10-17"\n    Statement = [\n' + items + "    ]\n  })"


def apply_edits(texts: dict[str, str], edits: list[Edit]) -> dict[str, str]:
    """New content of every edited file."""
    out = {}
    by_file = defaultdict(list)
    for e in {(e.file, e.start, e.end, e.text) for e in edits}:
        by_file[e[0]].append(e)
    for f, items in by_file.items():
        text, pos, parts = texts[f], 0, []
        for _, a, b, new in sorted(items, key=lambda x: (x[1], x[2])):
            if a < pos:
                raise ValueError(f"overlapping edits in {f}")
            parts += [text[pos:a], new]
            pos = b
        out[f] = "".join(parts) + text[pos:]
    return out
