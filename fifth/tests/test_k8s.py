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
    calls = [call("get", r, n, day=d) for d in range(0, 119, 20) for r, n in (("pods", "x"), ("secrets", "db"))]
    r, new, rules = go(tmp_path, manifest(RULE), calls)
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


@pytest.mark.parametrize("kind,ref", [("Role", None), ("ClusterRole", "cluster-admin")])
def test_objects_in_a_list_are_trimmed_too(tmp_path, kind, ref):
    """What `kubectl get -o yaml` prints is one List."""
    from trimguard.cli import main
    docs = manifest('  - apiGroups: [""]\n    resources: ["pods", "secrets"]\n    verbs: ["get", "delete"]', kind, ref).split("---\n")
    items = "".join("- " + d.strip().replace("\n", "\n  ") + "\n" for d in docs if d.strip())
    (tmp_path / "k8s").mkdir()
    file = tmp_path / "k8s/all.yaml"
    file.write_text("apiVersion: v1\nkind: List\nitems:\n" + items)
    (tmp_path / "a.jsonl").write_text("\n".join(json.dumps(call("get", "pods", "p", day=d)) for d in range(0, 121, 5)))
    assert main(["--k8s", str(tmp_path / "k8s"), "--k8s-audit", str(tmp_path / "a.jsonl"), "--out", str(tmp_path / "out"),
                 "--apply"]) == 0
    (c,) = json.loads((tmp_path / "out/report.json").read_text())["changes"]
    assert not c["blocked"] and c["proof"]["proved"]
    after = yaml.safe_load(file.read_text())["items"]
    (role,) = [d for d in after if d["kind"] == kind]
    assert [(r["resources"], r["verbs"]) for r in role["rules"]] == [(["pods"], ["get"])]
    assert next(d for d in after if d["kind"] == kind + "Binding")["roleRef"]["name"] == role["metadata"]["name"]


# ---- what an audit policy leaves out ---------------------------------------------
WILD = '  - apiGroups: ["*"]\n    resources: ["*"]\n    verbs: ["*"]'
ALL = "{level: Metadata}"


@pytest.mark.parametrize("rules,verb,res,group", [
    ("{level: Metadata, resources: [{group: '', resources: [pods]}]}", "get", "secrets", ""),  # nothing fits: not logged
    ("{level: None, verbs: [list]}, " + ALL, "list", "configmaps", ""),
    ("{level: Metadata, namespaces: [other]}, {level: None, resources: [{group: apps}]}, " + ALL, "patch", "deployments", "apps"),
    ("{level: Metadata, resources: [{group: '', resources: [configmaps], resourceNames: [x]}]}, "
     "{level: None, resources: [{group: '', resources: [configmaps]}]}, " + ALL, "update", "configmaps", ""),
    ("{level: None, resources: [{group: '', resources: ['pods/*']}]}, " + ALL, "create", "pods/exec", ""),
    ("{level: None, resources: [{group: apps, resources: ['*/scale']}]}, " + ALL, "update", "deployments/scale", "apps"),
    ("{level: Metadata, omitStages: [ResponseComplete], resources: [{group: '', resources: [secrets]}]}, " + ALL, "get", "secrets", "")])
@pytest.mark.parametrize("wild", [True, False])
def test_calls_the_policy_does_not_log_stay_allowed(tmp_path, rules, verb, res, group, wild):
    text = WILD if wild else f'  - apiGroups: ["{group}"]\n    resources: ["{res}"]\n    verbs: ["{verb}", "delete"]\n' \
                             '  - apiGroups: [""]\n    resources: [pods]\n    verbs: [get]'
    _, _, after = go(tmp_path, manifest(text), [call("get", "pods", "x", day=d) for d in (1, 60)], f"rules: [{rules}]")
    wanted = k8s.Access("u", frozenset(), verb, group, res, "ns", "z")
    assert any(k8s.rule_allows(r, wanted) for r in after), after


def test_permissions_checked_inside_another_request_are_not_called_unused(tmp_path):
    rule = '  - apiGroups: ["rbac.authorization.k8s.io"]\n    resources: [roles]\n    verbs: [create, delete, escalate]'
    r, _, after = go(tmp_path, manifest(rule), [call("create", "roles", group="rbac.authorization.k8s.io")])
    assert after[0]["verbs"] == ["create", "escalate"] and "hand out" in " ".join(r.changes[0].review)


def test_acting_as_an_account_needs_that_account(tmp_path):
    rule = '  - apiGroups: [""]\n    resources: [users, groups, serviceaccounts]\n    verbs: [impersonate]'
    who = {"username": "system:serviceaccount:ns:other", "groups": ["system:serviceaccounts", "system:serviceaccounts:ns",
                                                                   "system:authenticated"]}
    _, _, after = go(tmp_path, manifest(rule), [call("get", "pods", impersonatedUser=who)])
    assert [r["resources"] for r in after] == [["serviceaccounts"]]


def test_a_group_may_have_members_the_policy_treats_differently(tmp_path):
    text = manifest('  - apiGroups: [""]\n    resources: [pods]\n    verbs: [get, delete]')
    text = text.replace("{kind: ServiceAccount, name: app, namespace: ns}", "{kind: Group, name: ops, apiGroup: rbac.authorization.k8s.io}")
    used = call("get", "pods", user="kim")
    used["user"]["groups"] = ["ops"]
    r, _, after = go(tmp_path, text, [used], "rules: [{level: None, users: [lee]}, {level: Metadata}]")
    assert after[0]["verbs"] == ["get", "delete"] and not r.changes


@pytest.mark.parametrize("rules", ["{level: None, namespaces: [other]}, " + ALL, ALL])
def test_a_second_run_changes_nothing(tmp_path, rules):
    calls = [call("get", "pods", "x", day=d) for d in (1, 60)]
    r, once, _ = go(tmp_path, manifest(WILD), calls, f"rules: [{rules}]")
    assert bool(r.changes) == (rules == ALL)  # where nothing can be taken away, nothing is offered
    _, twice, _ = go(tmp_path, once, calls, f"rules: [{rules}]")
    assert twice == once


def test_a_marked_rule_is_left_alone(tmp_path):
    kept = '  # trimguard:keep yearly clean-up\n  - apiGroups: [""]\n    resources: [jobs]\n    verbs: [delete]'
    _, new, after = go(tmp_path, manifest(RULE + "\n" + kept), [call("get", "pods", "x")])
    assert kept in new and after[-1]["verbs"] == ["delete"] and "secrets" not in new
