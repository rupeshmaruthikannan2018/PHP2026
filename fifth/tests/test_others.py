"""Other tools beside this one, and code that Helm or Kustomize makes."""
import json
import shutil
import stat

import pytest
from conftest import ACCOUNT, azure_event, gcp_event
from test_azure import GROUP, VM, custom, identity
from test_doubt import APP, READ, STEADY, asks, only, work
from test_gcp import PROJECT, account
from test_k8s import call, manifest

from trimguard import others
from trimguard.engine import Inputs, run
from trimguard.refine import Settings

ROLE = f"arn:aws:iam::{ACCOUNT}:role/app"


def finding(kind="UnusedPermission", who=ROLE, status="ACTIVE", actions=(), service="ec2"):
    details = {"unusedPermissionDetails": {"serviceNamespace": service, "actions": [
        {"action": a, **({"lastAccessed": when} if when else {})} for a, when in actions]}} if kind == "UnusedPermission" else {
        "unusedIamRoleDetails": {}}
    return {"id": "x", "findingType": kind, "resource": who, "resourceType": "AWS::IAM::Role", "resourceOwnerAccount": who.split(":")[4],
            "status": status, "analyzedAt": "2026-11-20T08:00:00+00:00", "findingDetails": [details]}


@pytest.fixture
def told(shop, tmp_path):
    def go(*docs, **kw):
        paths = []
        for i, d in enumerate(docs):
            paths.append(tmp_path / f"e{i}.json")
            paths[-1].write_text(json.dumps(d))
        return shop(APP, work(), evidence=paths, **kw)[0]
    return go


def test_access_analyzer(told):
    c = only(told(finding(actions=[("RunInstances", ""), ("TerminateInstances", "")])))
    assert c.tier == "verified" and any("also calls 2 of the 2 removed" in n for n in c.notes)
    asks(only(told({"findings": [finding(actions=[("DescribeInstances", "")])]})), "calls ec2:DescribeInstances of app unused")
    asks(only(told(finding(actions=[("RunInstances", "2026-10-01T00:00:00Z")]))), "saw app use ec2:RunInstances")
    asks(only(told(finding("UnusedIAMRole"))), "unused altogether")
    whole = finding()
    whole["findingDetails"] = [{"unusedPermissionDetails": {"serviceNamespace": "ec2"}}]
    asks(only(told(whole)), "calls ec2:DescribeInstances of app unused")


def test_findings_that_do_not_count(told):
    r = told(finding(status="RESOLVED", actions=[("DescribeInstances", "")]),
             finding(who="arn:aws:iam::999999999999:role/app", actions=[("DescribeInstances", "")]))
    assert only(r).tier == "verified" and any("1 findings of Access Analyzer are about identities" in n for n in r.notes)


def recommendation(role="roles/compute.admin", add=None, project="shop-prod"):
    op = lambda word, which: {"action": word, "path": "/iamPolicy/bindings/*/members/*",
                              "resource": f"//cloudresourcemanager.googleapis.com/projects/{project}",
                              "pathFilters": {"/iamPolicy/bindings/*/role": which, "/iamPolicy/bindings/*/members/*":
                                              "serviceAccount:b@shop-prod.iam.gserviceaccount.com"}}
    return [{"name": "projects/1/x", "lastRefreshTime": "2026-11-20T00:00:00Z", "stateInfo": {"state": "ACTIVE"},
             "content": {"operationGroups": [{"operations": [op("remove", role), *([op("add", add)] if add else [])]}]}}]


def test_google_recommender(cloud):
    tf = PROJECT + account("b", "roles/compute.admin")
    go = lambda doc: cloud("gcp", tf, [gcp_event("b", "compute.instances.create", day=d) for d in STEADY], evidence=[doc])[0]
    asks(go(recommendation()).changes[0], "to take roles/compute.admin away altogether")
    asks(go(recommendation(add="roles/compute.viewer")).changes[0], "would not allow compute.instances.create")
    c = go(recommendation(add="roles/compute.instanceAdmin.v1")).changes[0]
    assert c.tier == "verified" and any("also wants this role gone" in n for n in c.notes)
    r = go(recommendation(project="other"))
    assert r.changes[0].tier == "verified" and any("1 recommendations are about grants" in n for n in r.notes)


def test_azure_assignments(cloud):
    tf = GROUP + custom(VM + "write", VM + "delete") + identity("app", "azurerm_role_definition.r.role_definition_resource_id")
    calls = [azure_event("app", VM + "write", day=d) for d in STEADY]
    row = {"principalId": "x", "roleDefinitionId": "/y", "roleDefinitionName": "r", "scope": "/z"}
    assert cloud("azure", tf, calls, evidence=[[row]])[0].changes[0].tier == "verified"
    asks(cloud("azure", tf, calls, evidence=[[row, row]])[0].changes[0], "gives this role 2 times, and this code only 1")


AUTOPILOT = {"Policies": [{"Policy": {"Id": "IamPolicyAutopilot", "Version": "2012-10-17", "Statement": [  # as version 0.5.0 prints it
    {"Effect": "Allow", "Action": ["ec2:TerminateInstances"], "Resource": ["arn:aws:ec2:*:*:instance/*"]}]}, "PolicyType": "Identity"}]}


@pytest.mark.parametrize("text", [
    json.dumps(AUTOPILOT), json.dumps(AUTOPILOT["Policies"][0]["Policy"]), "# yearly job\nec2:TerminateInstances  # shut down\n",
    json.dumps({"generatedPolicyResult": {"generatedPolicies": [
        {"policy": json.dumps(AUTOPILOT["Policies"][0]["Policy"])}]}}),
    '["ec2:Term*"]'])
def test_what_a_program_needs_can_stop_a_removal(shop, text):
    asks(only(shop(APP, work(), needs={"app": others.needs(text)})[0]), "is said to need ec2:TerminateInstances")


def test_needs_never_remove_and_name_what_is_unknown(shop):
    r, _ = shop(APP, work(), needs={"app": ["ec2:DescribeInstances"], "ghost": ["x:y"]})
    assert only(r).tier == "verified" and any("Nothing is changed for ghost" in n for n in r.notes)


# ---- the AWS policy simulator ----
FAKE = '''#!/usr/bin/env python3
import json, sys
ask = json.loads(sys.argv[sys.argv.index("--cli-input-json") + 1])
said = [s["Action"] for s in json.loads(ask["PolicyInputList"][0])["Statement"]]
acts = [a for x in said for a in ([x] if isinstance(x, str) else x)]
if %r in sys.argv[0]: sys.exit("AccessDenied")
ok = lambda a: a in acts and not (len(acts) == 1 and %r)
print(json.dumps({"EvaluationResults": [{"EvalActionName": a, "EvalResourceName": ask["ResourceArns"][0],
    "EvalDecision": "allowed" if ok(a) else "implicitDeny"} for a in ask["ActionNames"]]}))
'''


def test_aws_check(shop, tmp_path, monkeypatch):
    aws = tmp_path / "bin" / "aws"
    aws.parent.mkdir()

    def fake(refuse, disagree):
        aws.write_text(FAKE % ("bin" if refuse else "nowhere", disagree))
        aws.chmod(aws.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", str(aws.parent), prepend=":")
    fake(False, False)
    c = only(shop(APP, work(), aws_check=True)[0])
    assert c.tier == "verified" and any("simulator agrees: 1 logged" in n for n in c.notes)
    fake(False, True)
    assert "simulator says that ec2:DescribeInstances" in only(shop(APP, work(), aws_check=True)[0]).blocked
    fake(True, False)
    with pytest.raises(RuntimeError, match="refused: AccessDenied"):
        shop(APP, work(), aws_check=True)


# ---- tags, and what runs as an identity ----
def test_a_tag_keeps_an_identity(shop, cloud):
    tf = APP.replace('name               = "app"', 'name               = "app"\n  tags = { TrimGuard = "exempt" }')
    r, _ = shop(tf, work(), settings=Settings(keep_tags={"trimguard": "exempt"}))
    assert not r.changes and any("keep list" in s.reason for s in r.skipped)
    assert only(shop(tf, work())[0]).tier == "verified"
    tf = (GROUP + identity("app")).replace('location            = "westeurope"',
                                           'location = "westeurope"\n  tags = { trimguard = "exempt" }')
    calls = [azure_event("app", VM + "write", day=d) for d in STEADY]
    assert not cloud("azure", tf, calls, settings=Settings(keep_tags={"trimguard": ["exempt"]}))[0].changes
    assert cloud("azure", tf, calls)[0].changes


def test_what_runs_as_it(shop):
    tf = APP + '''
resource "aws_lambda_function" "f" {
  function_name = "f"
  role          = aws_iam_role.app.arn
}
resource "aws_iam_instance_profile" "p" {
  name = "p"
  role = aws_iam_role.app.name
}
resource "aws_instance" "web" {
  iam_instance_profile = aws_iam_instance_profile.p.name
}
'''
    assert only(shop(tf, work())[0]).scope["runs"] == ["aws_instance.web", "aws_lambda_function.f"]


# ---- Helm and Kustomize ----
def cluster(tmp_path, **kw):
    (tmp_path / "audit.log").write_text("\n".join(json.dumps(call("get", "pods", day=d)) for d in STEADY))
    (tmp_path / "policy.yaml").write_text("rules: [{level: Metadata}]")
    return run(Inputs(manifests=tmp_path / "k", k8s_audit=tmp_path / "audit.log", audit_policy=tmp_path / "policy.yaml", **kw))


@pytest.mark.skipif(not shutil.which("helm"), reason="needs helm")
def test_a_helm_chart_is_judged_but_not_edited(tmp_path):
    chart = tmp_path / "k" / "chart"
    (chart / "templates").mkdir(parents=True)
    (chart / "Chart.yaml").write_text("apiVersion: v2\nname: app\nversion: 1.0.0\n")
    (chart / "values.yaml").write_text("verbs: [get]\n")
    (tmp_path / "prod.yaml").write_text("verbs: [get, delete]\n")
    (chart / "templates" / "a.yaml").write_text(
        manifest("  - {apiGroups: [''], resources: [pods], verbs: {{ toJson .Values.verbs }}}").replace(
            "namespace: ns", "namespace: {{ .Release.Namespace }}"))
    assert any("--render" in n for n in cluster(tmp_path).notes)
    r = cluster(tmp_path, render=True, values=[tmp_path / "prod.yaml"], namespace="ns")
    [s] = [s for s in r.skipped if s.title == "Role/ns/app"]
    assert not r.changes and not r.files and "chart/Chart.yaml makes it" in s.reason and "proved" in s.reason
    assert "- get" in s.text and "delete" not in s.text
    with pytest.raises(ValueError, match="The Helm chart chart"):
        (chart / "templates" / "a.yaml").write_text("{{ fail \"no\" }}")
        cluster(tmp_path, render=True)


@pytest.mark.skipif(not shutil.which("kubectl"), reason="needs kubectl")
def test_kustomize(tmp_path):
    base, prod = tmp_path / "k" / "base", tmp_path / "k" / "prod"
    base.mkdir(parents=True)
    prod.mkdir()
    (base / "a.yaml").write_text(manifest(READ))
    (base / "kustomization.yaml").write_text("resources: [a.yaml]\n")
    (prod / "kustomization.yaml").write_text("resources: [../base]\nnamePrefix: prod-\n")
    calls = [call("get", "pods", day=d, user="system:serviceaccount:ns:prod-app") for d in STEADY]
    cluster(tmp_path)
    (tmp_path / "audit.log").write_text("\n".join(map(json.dumps, calls)))
    r = run(Inputs(manifests=tmp_path / "k", k8s_audit=tmp_path / "audit.log", audit_policy=tmp_path / "policy.yaml", render=True))
    assert [s.title for s in r.skipped] == ["Role/ns/prod-app"] and "prod/kustomization.yaml makes it" in r.skipped[0].reason
    (tmp_path / "k" / "test").mkdir()
    (tmp_path / "k" / "test" / "kustomization.yaml").write_text(
        "resources: [../base]\nnamePrefix: prod-\npatches:\n- patch: |-\n    - {op: replace, path: /rules/0/verbs, value: [get]}\n"
        "  target: {kind: Role}\n")
    with pytest.raises(ValueError, match="made more than once"):
        cluster(tmp_path, render=True)


