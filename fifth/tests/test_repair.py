"""Repairs of misconfigurations: any rule, any place, and never a silent side effect."""
import json

import pytest
import yaml
from conftest import event

from trimguard import cli, opa

pytestmark = pytest.mark.usefixtures("shop")  # skips without opa
BUCKETS = '''resource "aws_s3_bucket" "loop" {
  for_each = toset(["one", "two"])
  bucket   = "acme-${each.key}"
}
resource "aws_s3_bucket" "counted" {
  count  = 2
  bucket = "acme-${count.index}"
}
'''
TRAIL = {"AdvancedEventSelectors": [{"FieldSelectors": [{"Field": "eventCategory", "Equals": ["Data"]},
                                                        {"Field": "resources.type", "Equals": ["AWS::S3::Object"]}]}]}


@pytest.fixture
def fix(tmp_path):
    """fix(files, *args) -> (report, new text of every file)"""
    def go(files, *args, log=()):
        for name, text in files.items():
            (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
            (tmp_path / name).write_text(text)
        (tmp_path / "log.json").write_text(json.dumps({"Records": list(log)}))
        where = [x for d, flag in (("tf", "--terraform"), ("k8s", "--k8s")) if (tmp_path / d).is_dir()
                 for x in (flag, str(tmp_path / d))]
        if "--terraform" in where:
            where += ["--cloudtrail", str(tmp_path / "log.json")]
        assert cli.main([*where, "--out", str(tmp_path / "out"), "--apply", *args]) == 0
        return json.loads((tmp_path / "out/report.json").read_text()), {n: (tmp_path / n).read_text() for n in files}
    return go


SAMPLES = {  # rule: a resource that breaks it
    "S3_PUBLIC_ACL": ("aws_s3_bucket_acl", 'acl = "public-read"'),
    "RDS_PUBLIC": ("aws_db_instance", "publicly_accessible = true\n  storage_encrypted = true"),
    "LAMBDA_URL_NO_AUTH": ("aws_lambda_function_url", 'authorization_type = "NONE"'),
    "EC2_IMDSV1": ("aws_instance", 'ami = "x"'),
    "GCP_BUCKET_ACL": ("google_storage_bucket", 'name = "b"\n  public_access_prevention = "enforced"'),
    "GCP_BUCKET_PUBLIC_POSSIBLE": ("google_storage_bucket", 'name = "b"\n  uniform_bucket_level_access = true'),
    "GCP_GKE_LEGACY_ABAC": ("google_container_cluster", "enable_legacy_abac = true"),
    "AZ_BLOB_PUBLIC": ("azurerm_storage_container", 'container_access_type = "blob"'),
    "AZ_STORAGE_PUBLIC_POSSIBLE": ("azurerm_storage_account", "shared_access_key_enabled = false"),
    "AZ_STORAGE_SHARED_KEY": ("azurerm_storage_account", "allow_nested_items_to_be_public = false"),
    "AZ_VAULT_NO_PURGE_PROTECTION": ("azurerm_key_vault", 'name = "v"'),
    "AZ_APP_HTTP": ("azurerm_linux_web_app", "site_config {}"),
    "AZ_AKS_LOCAL_ACCOUNTS": ("azurerm_kubernetes_cluster", 'name = "k"'),
}


def test_every_repair_belongs_to_a_rule_and_is_tried_here():
    known = opa.evaluate("data.trimguard.misconfig.repairs", {})
    assert {r for r in known if not r.startswith("K8S_")} == set(SAMPLES)


@pytest.mark.parametrize("rule", SAMPLES)
def test_a_repair_ends_the_finding(fix, rule):
    kind, body = SAMPLES[rule]
    tf = {"tf/main.tf": f'resource "{kind}" "x" {{\n  # mine\n  {body}\n}}\n'}
    data, after = fix(tf)
    assert after == tf and [f["repair"] for f in data["findings"] if f["id"] == rule] == [True]  # nothing without --fix
    data, after = fix(tf, "--fix", rule)
    (c,) = data["changes"]
    assert not c["blocked"] and c["tier"] == "review" and "# mine" in after["tf/main.tf"]
    assert [f["fixed"] for f in data["findings"] if f["id"] == rule] == [True]
    data, _ = fix(after)
    assert rule not in {f["id"] for f in data["findings"]}


@pytest.mark.parametrize("body,why", [
    ('ami = "x"\n  dynamic "metadata_options" {\n    for_each = [1]\n    content {\n      http_tokens = "optional"\n    }\n  }',
     "generated"),
    ('ami = "x"\n  metadata_options {\n    http_tokens = var.t\n  }', "set by var.t")])
def test_a_setting_that_comes_from_elsewhere_is_left_for_a_person(fix, body, why):
    tf = {"tf/main.tf": f'variable "t" {{\n  default = "optional"\n}}\nresource "aws_instance" "x" {{\n  {body}\n}}\n'}
    data, after = fix(tf, "--fix", "all")
    assert after == tf and any(why in s["reason"] for s in data["skipped"])


def test_a_repair_in_a_module_is_one_edit_for_every_copy(fix):
    data, after = fix({"tf/main.tf": 'module "a" {\n  source = "./m"\n}\nmodule "b" {\n  source = "./m"\n}\n',
                       "tf/m/m.tf": 'resource "aws_lambda_function_url" "u" {\n  authorization_type = "NONE"\n}\n'}, "--fix", "all")
    assert len(data["changes"]) == 1 and '"AWS_IAM"' in after["tf/m/m.tf"] and all(f["fixed"] for f in data["findings"])


OWN = '''package trimguard.misconfig
import rego.v1
findings contains finding(r, "QUEUE_PLAIN", "medium", "Queue is not encrypted", "Turn it on") if {
	some r in input.resources
	r.type == "aws_sqs_queue"
	not r.values.sqs_managed_sse_enabled == true
}
repairs["QUEUE_PLAIN"] := repair({"sqs_managed_sse_enabled": %s}, "nothing known")
'''


@pytest.mark.parametrize("value,works", [("true", True), ("false", False)])
def test_a_rule_of_your_own_is_repaired_the_same_way(fix, tmp_path, value, works):
    (tmp_path / "own").mkdir()
    (tmp_path / "own/q.rego").write_text(OWN % value)
    data, after = fix({"tf/main.tf": 'resource "aws_sqs_queue" "q" {\n  name = "q"\n}\n'}, "--policy-dir",
                      str(tmp_path / "own"), "--fix", "QUEUE_PLAIN")
    (c,) = data["changes"]
    assert bool(c["blocked"]) != works and ("sqs_managed_sse_enabled = true" in after["tf/main.tf"]) == works


def test_unknown_rule_names_are_refused(tmp_path, fix, capsys):
    (tmp_path / "tf").mkdir()
    (tmp_path / "tf/main.tf").write_text("")
    (tmp_path / "log.json").write_text('{"Records": []}')
    assert cli.main(["--terraform", str(tmp_path / "tf"), "--cloudtrail", str(tmp_path / "log.json"), "--fix", "NOPE",
                     "--out", str(tmp_path / "out")]) != 0
    assert "NOPE" in capsys.readouterr().err


POD = '''apiVersion: v1
kind: List
items:
- apiVersion: apps/v1
  kind: Deployment
  metadata:
    name: a
  spec:
    template:
      spec:
        initContainers:
        - image: a:1  # first
          name: init
        containers:
        - name: web
          image: a:1
          securityContext: &same
            capabilities:
              drop: ["ALL"]
        - name: side
          image: b:1
          securityContext: *same
- apiVersion: v1
  kind: Pod
  metadata:
    name: root
  spec:
    containers:
    - name: only
      image: c:1
      securityContext:
        privileged: true
        runAsUser: 0
'''


def test_containers_are_repaired_where_they_stand(fix):
    data, after = fix({"k8s/a.yaml": POD}, "--fix", "all")
    assert not any(c["blocked"] for c in data["changes"]) and "# first" in after["k8s/a.yaml"]
    deployment, pod = yaml.safe_load(after["k8s/a.yaml"])["items"]
    spec = deployment["spec"]["template"]["spec"]
    for c in spec["containers"] + spec["initContainers"]:
        assert c["securityContext"]["runAsNonRoot"] and c["securityContext"]["allowPrivilegeEscalation"] is False
    only = pod["spec"]["containers"][0]["securityContext"]
    assert only == {"privileged": False, "allowPrivilegeEscalation": False, "runAsUser": 0}
    left = {f["id"] for f in data["findings"] if not f["fixed"]}
    assert left == {"K8S_TOLD_TO_BE_ROOT"}  # which user the image needs is for a person to say


@pytest.mark.parametrize("who", ["ANONYMOUS_PRINCIPAL", "anonymous", None])
def test_buckets_made_in_a_loop_need_proof_for_each_one(fix, tmp_path, who):
    (tmp_path / "trail.json").write_text(json.dumps(TRAIL))
    names = ["acme-one", "acme-two", "acme-0", "acme-1"]
    log = [event("app", "s3", "GetObject", {"bucketName": b, "key": "k"}, day=d) for b in names for d in range(0, 121, 3)]
    if who:
        log.append({**log[-1], "eventID": "x", "userIdentity": {"type": "AWSAccount", "principalId": "", "accountId": who}})
    data, after = fix({"tf/main.tf": BUCKETS}, "--trail", str(tmp_path / "trail.json"), log=log)
    text = after["tf/main.tf"]
    assert "for_each                = aws_s3_bucket.loop" in text
    assert ("length(aws_s3_bucket.counted)" in text) == (who is None)
    assert any("anonymous reads" in s["reason"] for s in data["skipped"]) == bool(who)
    data, _ = fix(after, "--trail", str(tmp_path / "trail.json"), log=log)
    assert len([f for f in data["findings"] if f["id"] == "S3_NO_PUBLIC_ACCESS_BLOCK"]) == (2 if who else 0)


def test_ports_come_from_the_settings(fix, tmp_path):
    tf = {"tf/main.tf": '''resource "aws_security_group" "g" {
  ingress {
    from_port   = 8443
    to_port     = 8443
    protocol    = "tcp"
    cidr_blocks = ["0.0.0.0/0"]
  }
}
'''}
    ids = lambda *a: {f["id"] for f in fix(tf, *a)[0]["findings"]}
    assert ids() == {"SG_PORT_OPEN"}
    (tmp_path / "c.yaml").write_text("public_ports: [443, 8443]")
    assert ids("--config", str(tmp_path / "c.yaml")) == set()
    (tmp_path / "c.yaml").write_text("admin_ports: {8443: Our console}")
    data, _ = fix(tf, "--config", str(tmp_path / "c.yaml"))
    assert ["Our console" in f["title"] and f["severity"] for f in data["findings"]] == ["high"]
