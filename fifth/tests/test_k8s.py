import json
import os
import shutil

import pytest
import yaml

from trimguard import k8s
from trimguard.engine import Inputs, run

if not (shutil.which("opa") or os.environ.get("TRIMGUARD_OPA")):
    pytest.skip("needs the opa binary", allow_module_level=True)

HEAD = '''apiVersion: v1
kind: ServiceAccount
metadata: {name: app, namespace: ns}
---
'''


def manifest(rules, kind="Role", ref=None):
    ns = "  namespace: ns\n" if kind == "Role" else ""
    role = "" if ref else f"""apiVersion: rbac.authorization.k8s.io/v1
kind: {kind}
metadata:
  name: app
{ns}rules:
{rules}
# after the rules
---
"""
    return HEAD + role + f"""apiVersion: rbac.authorization.k8s.io/v1
kind: {kind}Binding
metadata:
  name: app  # name
{ns}subjects:
  - {{kind: ServiceAccount, name: app, namespace: ns}}
roleRef: {{apiGroup: rbac.authorization.k8s.io, kind: {kind}, name: {ref or 'app'}}}
"""


def call(verb, resource, name="", group="", ns="ns", day=1, code=200, user="system:serviceaccount:ns:app", **extra):
    res, _, sub = resource.partition("/")
    return {"kind": "Event", "stage": "ResponseComplete", "verb": verb, "user": {"username": user, "groups": []},
            "objectRef": {"resource": res, "subresource": sub, "namespace": ns, "name": name, "apiGroup": group},
            "responseStatus": {"code": code}, "requestReceivedTimestamp": f"2026-{8 + day // 30:02}-{day % 30 + 1:02}"
                                                                          "T00:00:00Z", **extra}


def go(tmp_path, text, calls, policy="rules: [{level: Metadata}]"):
    d = tmp_path / "k"
    d.mkdir(exist_ok=True)
    (d / "a.yaml").write_text(text)
    ends = [call("get", "pods", user="someone", day=x) for x in (0, 119)]
    (tmp_path / "audit.log").write_text("\n".join(json.dumps(c) for c in calls + ends))
    pol = None
    if policy:
        pol = tmp_path / "policy.yaml"
        pol.write_text(policy)
    r = run(Inputs(manifests=d, k8s_audit=tmp_path / "audit.log", audit_policy=pol))
    new = r.files.get(str((d / "a.yaml").resolve()), text)
    roles = [d for d in yaml.safe_load_all(new) if d["kind"] in ("Role", "ClusterRole")]
    return r, new, [x for d in roles for x in d["rules"]]


RULE = '  - apiGroups: [""]\n    resources: ["pods", "secrets"]\n    verbs: ["get", "list", "delete"]'


def test_unused_verbs_go_and_comments_stay(tmp_path):
    r, new, rules = go(tmp_path, manifest(RULE), [call("get", "pods", "x"), call("get", "secrets", "db")])
    assert rules == [{"apiGroups": [""], "resources": ["secrets"], "resourceNames": ["db"], "verbs": ["get"]},
                     {"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}]
    assert "# after the rules" in new and r.changes[0].tier == "verified" and r.changes[0].proof["proved"]


def test_list_keeps_watch_when_it_was_granted(tmp_path):
    rule = RULE.replace('"delete"', '"watch"')
    _, _, rules = go(tmp_path, manifest(rule), [call("list", "pods")])
    assert rules == [{"apiGroups": [""], "resources": ["pods"], "verbs": ["list", "watch"]}]


def test_refused_requests_are_not_needs(tmp_path):
    _, _, rules = go(tmp_path, manifest(RULE), [call("get", "pods"), call("delete", "pods", code=403)])
    assert rules[0]["verbs"] == ["get"]


def test_no_audit_policy_means_review(tmp_path):
    r, _, _ = go(tmp_path, manifest(RULE), [call("get", "pods")], policy=None)
    assert r.changes[0].tier == "review"


HIDE = 'rules:\n- level: None\n  resources: [{group: "", resources: ["secrets"]}]\n- level: Metadata'


def test_unaudited_resources_are_kept(tmp_path):
    _, _, rules = go(tmp_path, manifest(RULE), [call("get", "pods")], policy=HIDE)
    assert {"apiGroups": [""], "resources": ["secrets"], "verbs": ["delete", "get", "list"]} in rules


def test_unaudited_resources_are_kept_under_a_wildcard_too(tmp_path):
    """Regression, found on the real API server."""
    wild = '  - apiGroups: ["*"]\n    resources: ["*"]\n    verbs: ["*"]'
    r, _, rules = go(tmp_path, manifest(wild, "ClusterRole"), [call("get", "pods")], policy=HIDE)
    assert {"apiGroups": [""], "resources": ["secrets"], "verbs": ["*"]} in rules
    assert {"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]} in rules
    assert "nodes/proxy" in r.changes[0].review[0]


def test_cluster_admin_binding_gets_its_own_role(tmp_path):
    r, new, rules = go(tmp_path, manifest("", "ClusterRole", ref="cluster-admin"), [call("get", "pods")])
    assert rules == [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}]
    assert "app-least-privilege  # name" in new and "must be deleted" in r.changes[0].review[0]
    assert sum(p["admin"] for p in r.paths_before) and not sum(p["admin"] for p in r.paths_after)


def test_calls_in_another_namespace_do_not_count(tmp_path):
    r, _, _ = go(tmp_path, manifest(RULE), [call("get", "pods", ns="elsewhere")])
    assert not r.files and r.skipped[0].kind == "unused-principal"


def test_impersonated_calls_belong_to_the_target(tmp_path):
    c = call("get", "pods", user="admin")
    c["impersonatedUser"] = {"username": "system:serviceaccount:ns:app"}
    _, _, rules = go(tmp_path, manifest(RULE), [c])
    assert rules == [{"apiGroups": [""], "resources": ["pods"], "verbs": ["get"]}]


def test_odd_files_are_reported(tmp_path):
    d = tmp_path / "x"
    d.mkdir()
    (d / "helm.yaml").write_text("a: {{ .Values.x }}")
    (d / "bad.yaml").write_text("a: [")
    (d / "other.yaml").write_text("just text")
    c = k8s.Cluster(d)
    assert len(c.notes) == 2 and not c.objects


@pytest.mark.parametrize("kind,ref", [("Role", None), ("ClusterRole", "cluster-admin")])
def test_a_refused_request_comes_back(tmp_path, kind, ref):
    from trimguard.cli import main
    src, log = tmp_path / "k8s", tmp_path / "audit.jsonl"
    src.mkdir()
    file = src / "app.yaml"
    file.write_text(manifest('  - apiGroups: ["", "apps"]\n    resources: ["pods", "secrets", "deployments"]\n'
                             '    verbs: ["get", "delete"]', kind, ref))
    days = [call("get", "pods", "p", day=d) for d in range(0, 121, 5)]

    def go(calls, *args, out="one"):
        log.write_text("\n".join(map(json.dumps, calls)))
        assert main(["--k8s", str(src), "--k8s-audit", str(log), "--out", str(tmp_path / out), "--apply", *args]) == 0
        return file.read_text()
    trimmed = go(days)
    assert "delete" not in trimmed
    no = {"code": 403, "day": 125, "annotations": {"authorization.k8s.io/decision": "forbid"}}
    after = [call("delete", "secrets", "old", **no), call("create", "nodes", **no) if not ref else call("get", "pods", **no),
             call("delete", "deployments", group="apps", user="system:serviceaccount:ns:stranger", **no)]
    back = go(days + after, "--restore", str(tmp_path / "one/report.json"), out="two")
    rules = [r for d in yaml.safe_load_all(back) if d["kind"] == kind for r in d["rules"]]
    assert {"apiGroups": [""], "resources": ["secrets"], "verbs": ["delete"], "resourceNames": ["old"]} in rules
    assert "nodes" not in back and "deployments" not in back
    (change,) = json.loads((tmp_path / "two/report.json").read_text())["changes"]
    assert change["tier"] == "review" and change["proof"]["proved"] and change["replayed"] == 1
    # Asking again changes nothing, and neither does the next clean-up.
    assert go(days + after, "--restore", str(tmp_path / "one/report.json"), out="three") == back
    if not ref:
        assert go(days + after, out="four") == back
