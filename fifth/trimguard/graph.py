"""Graph of who can become whom, from the internet to administrator or sensitive data."""
from __future__ import annotations

import networkx as nx

from . import azure, catalog, gcp
from .iam import allows, as_list, parse_policy
from .k8s import CLUSTER_ADMIN, Access, pod_labels, pod_spec, rule_allows

AWS_ADMIN, K8S_ADMIN, INTERNET = "AWS administrator", "Cluster administrator", "Internet"
CLOUDS = {"gcp": gcp, "azure": azure}
ADMINS = (AWS_ADMIN, K8S_ADMIN, gcp.ADMIN, azure.ADMIN)
SENSITIVE_TAGS = {"sensitivity", "dataclass", "classification", "data-classification", "data_classification"}
SENSITIVE_VALUES = {"high", "sensitive", "confidential", "restricted", "pii", "secret"}

# Passing a role to a service and getting code to run as it.
# After Rhino Security Labs' list and pathfinding.cloud.
PASS_ROLE = [
    ("lambda.amazonaws.com", ["lambda:CreateFunction"],
     ["lambda:InvokeFunction", "lambda:AddPermission", "lambda:CreateEventSourceMapping"]),
    ("ec2.amazonaws.com", ["ec2:RunInstances"], []),
    ("cloudformation.amazonaws.com", ["cloudformation:CreateStack"], []),
    ("glue.amazonaws.com", ["glue:CreateDevEndpoint"], []),
    ("glue.amazonaws.com", ["glue:CreateJob", "glue:StartJobRun"], []),
    ("sagemaker.amazonaws.com", ["sagemaker:CreateNotebookInstance", "sagemaker:CreatePresignedNotebookInstanceUrl"],
     []),
    ("ecs-tasks.amazonaws.com", ["ecs:RegisterTaskDefinition", "ecs:RunTask"], []),
    ("codebuild.amazonaws.com", ["codebuild:CreateProject", "codebuild:StartBuild"], []),
    ("datapipeline.amazonaws.com", ["datapipeline:CreatePipeline", "datapipeline:PutPipelineDefinition"], []),
]
OWN_POLICY = {"role": ["iam:AttachRolePolicy", "iam:PutRolePolicy"], "user": ["iam:AttachUserPolicy",
                                                                              "iam:PutUserPolicy"],
              "group": ["iam:AttachGroupPolicy", "iam:PutGroupPolicy"]}
READS = {"aws_s3_bucket": (["s3:GetObject"], "/any"), "aws_dynamodb_table": (["dynamodb:GetItem", "dynamodb:Scan",
                                                                              "dynamodb:Query"], ""),
         "aws_secretsmanager_secret": (["secretsmanager:GetSecretValue"], ""),
         "aws_ssm_parameter": (["ssm:GetParameter"], "")}


def aws_node(arn: str) -> str:
    kind, _, name = arn.split(":", 5)[-1].partition("/")
    return f"IAM {kind} {name.rsplit('/', 1)[-1]}"


def sa_node(ns: str, name: str) -> str:
    return f"ServiceAccount {ns}/{name}"


class View:
    """What each identity may do, before or after the proposed changes."""

    def __init__(self, project, cluster, changes=(), models=()):
        self.project, self.cluster, self.models, self.changes = project, cluster, models, changes
        swap = {id(c.source): c for c in changes if not c.blocked and c.source is not None}
        self.statements: dict[str, list] = {}
        self.rules: dict[int, list] = {}
        if project:
            for arn, p in project.principals.items():
                out = []
                for doc in p.policies:
                    c = swap.get(id(doc))
                    out += c.after if c else [v for s in doc.statements for v in s.values]
                self.statements[arn] = list(dict.fromkeys(out))
            for att in project.managed:
                c = swap.get(id(att))
                self.statements[att.principal] += c.after if c else \
                    parse_policy(catalog.managed_policies()[att.policy_arn])
            for arn, p in project.principals.items():
                for g in p.groups:
                    self.statements[arn] = self.statements[arn] + self.statements[g]
        self.swap = swap

    def can(self, arn: str, action: str, resource: str | None) -> bool:
        p = self.project.principals[arn]
        return allows(self.statements[arn], action, resource) and \
            (p.boundary is None or allows(p.boundary, action, resource))

    def role_rules(self, role_obj, binding, name):
        c = self.swap.get(id(role_obj)) or self.swap.get(id(binding))
        if c:
            return c.after
        if role_obj is None:
            return CLUSTER_ADMIN if name == "cluster-admin" else []
        return role_obj.raw.get("rules") or []


def _trusts(role, who: str, account: str, service: str = "") -> bool:
    for s in role.trust:
        if s.get("Effect", "Allow") != "Allow":
            continue
        pr = s.get("Principal")
        if pr == "*" or pr == ["*"]:
            return True
        if isinstance(pr, dict):
            aws = [str(x) for x in as_list(pr.get("AWS"))]
            if service and service in as_list(pr.get("Service")):
                return True
            if who and ("*" in aws or who in aws or account in aws or f"arn:aws:iam::{account}:root" in aws):
                return True
    return False


def build(access: View, sensitive=()) -> nx.DiGraph:
    g = nx.DiGraph()
    if access.project:
        _aws(g, access, sensitive)
        _mark(g, "aws")
    if access.cluster:
        _k8s(g, access)
        _mark(g, "kubernetes")
    for model in access.models:
        CLOUDS[model.cloud].edges(g, model, access.changes, _edge, sensitive, INTERNET)
        _mark(g, model.cloud)
    return g


def _mark(g, cloud: str):
    """Remember which cloud drew the new nodes and edges."""
    for _, _, d in g.edges(data=True):
        d.setdefault("cloud", cloud)


def _edge(g, a, b, why):
    if a != b and not g.has_edge(a, b):
        g.add_edge(a, b, why=why)


def _aws(g, access, sensitive):
    p = access.project
    acct = p.account
    roles = [x for x in p.principals.values() if x.kind == "role"]
    users = [x for x in p.principals.values() if x.kind == "user"]
    by_type = {}
    for r in p.resources:
        by_type.setdefault(r["type"], []).append(r)
    lambdas = [(r, str(r["values"].get("role"))) for r in by_type.get("aws_lambda_function", [])]
    profiles = {str(r["values"].get("name")): p.by_name.get(("role", str(r["values"].get("role"))))
                for r in by_type.get("aws_iam_instance_profile", [])}
    data = []
    for t, (acts, suffix) in READS.items():
        for r in by_type.get(t, []):
            v = r["values"]
            tagged = any(str(k).lower() in SENSITIVE_TAGS and str(x).lower() in SENSITIVE_VALUES
                         for k, x in (v.get("tags") or {}).items()) if isinstance(v.get("tags"), dict) else False
            if tagged or t == "aws_secretsmanager_secret" or v.get("arn") in sensitive:
                data.append((f"Sensitive data {v.get('bucket') or v.get('name') or r['address']}", acts,
                             str(v.get("arn")).replace("??????", "AbCdEf") + suffix))
    for x in p.principals.values():
        if x.kind == "group":
            continue
        me = aws_node(x.arn)
        g.add_node(me, kind="identity")
        can = lambda a, r, _arn=x.arn: access.can(_arn, a, r)
        anyone = f"arn:aws:iam::{acct}:user/someone-new"
        if can("iam:AttachUserPolicy", anyone) or can("iam:PutUserPolicy", anyone):
            _edge(g, me, AWS_ADMIN, "can give any user any permission")
        for a in OWN_POLICY[x.kind]:
            if can(a, x.arn):
                _edge(g, me, AWS_ADMIN, f"{a} on itself")
        for doc in x.policies:
            for arn in [k for k, d in p.policy_docs.items() if d is doc]:
                if can("iam:CreatePolicyVersion", arn):
                    _edge(g, me, AWS_ADMIN, "iam:CreatePolicyVersion on its own policy")
        if can("iam:PassRole", None):
            for service, need, either in PASS_ROLE:
                if all(can(a, None) for a in need) and (not either or any(can(a, None) for a in either)):
                    for r in roles:
                        if can("iam:PassRole", r.arn) and _trusts(r, "", acct, service):
                            _edge(g, me, aws_node(r.arn), f"iam:PassRole with {need[0]}")
        for r in roles:
            if r is not x and can("sts:AssumeRole", r.arn):
                if _trusts(r, x.arn, acct):
                    _edge(g, me, aws_node(r.arn), "sts:AssumeRole")
                elif can("iam:UpdateAssumeRolePolicy", r.arn):
                    _edge(g, me, aws_node(r.arn), "rewrites the role's trust policy")
        for u in users:
            for a in ("iam:CreateAccessKey", "iam:CreateLoginProfile", "iam:UpdateLoginProfile"):
                if u is not x and can(a, u.arn):
                    _edge(g, me, aws_node(u.arn), a)
        for fn, role in lambdas:
            if role in p.principals and role != x.arn and \
                    can("lambda:UpdateFunctionCode", str(fn["values"].get("arn"))):
                _edge(g, me, aws_node(role), f"rewrites the code of {fn['values'].get('function_name')}")
        for label, acts, arn in data:
            a = next((a for a in acts if can(a, arn)), None)
            if a:
                g.add_node(label, kind="data")
                _edge(g, me, label, a)
    for fn, role in lambdas:
        node = f"Lambda {fn['values'].get('function_name')}"
        g.add_node(node, kind="workload")
        if role in p.principals:
            _edge(g, node, aws_node(role), "runs as")
        name = str(fn["values"].get("function_name"))
        for url in by_type.get("aws_lambda_function_url", []):
            if name in str(url["values"].get("function_name")) and url["values"].get("authorization_type") == "NONE":
                _edge(g, INTERNET, node, "public function URL")
        for perm in by_type.get("aws_lambda_permission", []):
            if name in str(perm["values"].get("function_name")) and \
                    str(perm["values"].get("principal")).startswith(("apigateway", "elasticloadbalancing")):
                _edge(g, INTERNET, node, "public API")
    for ec2 in by_type.get("aws_instance", []):
        node = f"EC2 {ec2['name']}"
        g.add_node(node, kind="workload")
        role = profiles.get(str(ec2["values"].get("iam_instance_profile")))
        if role:
            _edge(g, node, aws_node(role.arn), "runs as")
        if ec2["values"].get("associate_public_ip_address") is True:
            _edge(g, INTERNET, node, "public IP address")
    for task in by_type.get("aws_ecs_task_definition", []):
        role = str(task["values"].get("task_role_arn"))
        if role in p.principals:
            _edge(g, f"ECS task {task['name']}", aws_node(role), "runs as")
    for assoc in by_type.get("aws_eks_pod_identity_association", []):
        v = assoc["values"]
        if str(v.get("role_arn")) in p.principals:
            _edge(g, sa_node(v.get("namespace"), v.get("service_account")), aws_node(str(v["role_arn"])),
                  "pod identity")


def _k8s(g, access):
    c = access.cluster
    accounts = {(o.namespace, o.name): o for o in c.of("ServiceAccount")}
    runs_as = {}
    for w in [o for o in c.objects if o.kind in {"Deployment", "StatefulSet", "DaemonSet", "ReplicaSet", "Job",
                                                 "CronJob", "Pod"}]:
        node = f"{w.kind} {w.namespace}/{w.name}"
        spec = pod_spec(w)
        sa = (w.namespace, spec.get("serviceAccountName") or "default")
        g.add_node(node, kind="workload")
        runs_as[node] = sa
        if spec.get("automountServiceAccountToken") is not False:
            _edge(g, node, sa_node(*sa), "runs as")
        labels = pod_labels(w)
        public = {o.name for o in c.of("Service") if o.namespace == w.namespace
                  and (sel := (o.raw.get("spec") or {}).get("selector")) and sel.items() <= labels.items()}
        for s in c.of("Service"):
            if s.namespace == w.namespace and s.name in public and \
                    (s.raw.get("spec") or {}).get("type") in ("LoadBalancer", "NodePort"):
                _edge(g, INTERNET, node, f"public service {s.name}")
        for i in c.of("Ingress"):
            if i.namespace == w.namespace and any(f'"name": "{n}"' in str(i.raw).replace("'", '"') for n in public):
                _edge(g, INTERNET, node, f"ingress {i.name}")
    for (ns, name), o in accounts.items():
        g.add_node(sa_node(ns, name), kind="identity")
        arn = ((o.raw.get("metadata") or {}).get("annotations") or {}).get("eks.amazonaws.com/role-arn")
        if arn:
            target = arn
            if access.project and arn not in access.project.principals:
                hit = access.project.by_name.get(("role", arn.rsplit("/", 1)[-1]))
                target = hit.arn if hit else arn
            _edge(g, sa_node(ns, name), aws_node(target), "IAM role for service account")
    for b, role, rname, subjects, scope in c.grants():
        rules = access.role_rules(role, b, rname)

        def can(verb, group, res, rules=rules):
            return any(rule_allows(r, Access("", frozenset(), verb, group, res, "", "")) for r in rules)
        rbac = "rbac.authorization.k8s.io"
        for kind, user in subjects:
            me = sa_node(*user.split(":")[2:4]) if user.startswith("system:serviceaccount:") else f"{kind} {user}"
            g.add_node(me, kind="identity")
            wide = scope is None
            if wide:
                if can("*", "*", "*") or (can("create", "", "secrets") and can("delete", "apps", "deployments")
                                          and can("escalate", rbac, "clusterroles")):
                    _edge(g, me, K8S_ADMIN, "holds every permission")
                elif can("escalate", rbac, "clusterroles") and (can("update", rbac, "clusterroles")
                                                                or can("patch", rbac, "clusterroles")):
                    _edge(g, me, K8S_ADMIN, "can escalate cluster roles")
                elif can("bind", rbac, "clusterroles") and can("create", rbac, "clusterrolebindings"):
                    _edge(g, me, K8S_ADMIN, "can bind itself to cluster-admin")
                elif can("impersonate", "", "users") or can("impersonate", "", "groups"):
                    _edge(g, me, K8S_ADMIN, "can impersonate anyone")
                elif can("get", "", "nodes/proxy") or can("create", "", "nodes/proxy"):
                    _edge(g, me, K8S_ADMIN, "reaches every kubelet through nodes/proxy")
                elif can("create", "admissionregistration.k8s.io", "mutatingwebhookconfigurations"):
                    _edge(g, me, K8S_ADMIN, "can install a mutating webhook")
            for other in accounts:
                if scope in (None, other[0]):
                    if any(can("create", *t) for t in (("", "pods"), ("apps", "deployments"), ("batch", "jobs"))):
                        _edge(g, me, sa_node(*other), "can start a pod as it")
                    elif can("create", "", "serviceaccounts/token"):
                        _edge(g, me, sa_node(*other), "can mint its token")
            if can("create", "", "pods/exec") or can("get", "", "pods/exec"):
                for w, sa in runs_as.items():
                    if scope in (None, sa[0]):
                        _edge(g, me, w, "can open a shell in it")
            if can("list", "", "secrets") or can("watch", "", "secrets"):
                label = f"All Secrets in {scope or 'the cluster'}"
                g.add_node(label, kind="data")
                _edge(g, me, label, "list secrets")


def attack_paths(g: nx.DiGraph) -> list[dict]:
    """Shortest route from every starting point to every goal."""
    goals = [n for n, d in g.nodes(data=True) if d.get("kind") == "data" or n in ADMINS]
    out = []
    for goal in goals:
        paths = nx.single_source_shortest_path(g.reverse(copy=False), goal)
        for start, back in paths.items():
            kind = g.nodes[start].get("kind")
            if start == goal or not (start == INTERNET or kind in ("identity", "workload")):
                continue
            path = back[::-1]
            out.append({"start": start, "goal": goal, "internet": start == INTERNET,
                        "admin": goal in ADMINS,
                        "clouds": sorted({g.edges[a, b]["cloud"] for a, b in zip(path, path[1:])}),
                        "steps": [{"from": a, "to": b, "how": g.edges[a, b]["why"]} for a, b in zip(path, path[1:])]})
    out.sort(key=lambda p: (not p["internet"], not p["admin"], len(p["steps"]), p["start"], p["goal"]))
    return out
