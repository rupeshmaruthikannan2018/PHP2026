"""Several clouds in one run, the choice between them, repeatable output, and advice that cannot decide."""
import json
import os
import random
import re
import shutil
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest
import test_azure
import test_gcp
from conftest import azure_event, gcp_event

from trimguard import advice, azure, exam
from trimguard.kin import near

VM = "Microsoft.Compute/virtualMachines/write"
AWS = '''
resource "aws_iam_role" "web" {
  name               = "web"
  assume_role_policy = jsonencode({ Version = "2012-10-17", Statement = [] })
}
resource "aws_iam_role_policy" "web" {
  name = "web"
  role = aws_iam_role.web.id
  policy = jsonencode({ Version = "2012-10-17", Statement = [
    { Effect = "Allow", Action = ["sqs:CreateQueue", "sqs:DeleteQueue"], Resource = "*" } ] })
}
'''


def aws_event(day):
    from conftest import stamp
    return {"eventTime": stamp(day), "eventSource": "sqs.amazonaws.com", "eventName": "CreateQueue", "eventID": str(day),
            "awsRegion": "eu-west-1", "recipientAccountId": "123456789012", "requestParameters": {"queueName": "a"},
            "userIdentity": {"type": "AssumedRole", "arn": "arn:aws:sts::123456789012:assumed-role/web/x",
                             "sessionContext": {"sessionIssuer": {"arn": "arn:aws:iam::123456789012:role/web"}}}}


@pytest.fixture
def mixed(tmp_path):
    if not (shutil.which("opa") or os.environ.get("TRIMGUARD_OPA")):
        pytest.skip("needs the opa binary")
    tf, logs = tmp_path / "tf", tmp_path / "logs"
    tf.mkdir(), logs.mkdir()
    (tf / "gcp.tf").write_text(test_gcp.PROJECT + test_gcp.account("builder", "roles/editor"))
    (tf / "azure.tf").write_text(test_azure.GROUP + test_azure.identity("app"))
    (tf / "aws.tf").write_text(AWS)
    days = range(0, 121, 4)
    (logs / "one.json").write_text(json.dumps([gcp_event("builder", "compute.instances.create", day=d) for d in days]))
    (logs / "two.log").write_text("\n".join(json.dumps(azure_event("app", VM, day=d)) for d in days))
    (logs / "three.json").write_text(json.dumps({"Records": [aws_event(d) for d in days]}))
    return tmp_path


def trim(where, *args, out="out", seed="0", **env):
    done = subprocess.run([sys.executable, "-m", "trimguard", "--terraform", where / "tf", "--logs", where / "logs",
                           "--out", where / out, *args], capture_output=True, text=True,
                          cwd=Path(__file__).parents[1], env={**os.environ, "PYTHONHASHSEED": seed, **env})
    return done


def files(where, out="out"):
    """What was written. The page repeats the command that was typed, so that is blanked."""
    found = {p.name: p.read_bytes() for p in sorted((where / out).iterdir()) if p.name != "timing.json"}
    return found | {"report.html": re.sub(rb'"command": "[^"]*"', b"", found["report.html"])}


def test_one_run_covers_every_cloud(mixed):
    done = trim(mixed)
    assert done.returncode == 0, done.stderr
    data = json.loads((mixed / "out/report.json").read_text())
    assert {c["cloud"] for c in data["changes"] if not c["blocked"]} == {"aws", "gcp", "azure"}
    assert set(data["stats"]["clouds"]) >= {"aws", "gcp", "azure"}


@pytest.mark.parametrize("choice,clouds", [("gcp", {"gcp"}), ("google", {"gcp"}), ("Azure,aws", {"azure", "aws"}),
                                           ("all", {"aws", "gcp", "azure"})])
def test_the_choice_of_cloud_is_obeyed(mixed, choice, clouds):
    done = trim(mixed, "--cloud", choice)
    assert done.returncode == 0, done.stderr
    data = json.loads((mixed / "out/report.json").read_text())
    assert {x["cloud"] for x in data["changes"] + data["skipped"]} == clouds
    patch = (mixed / "out/changes.patch").read_text()
    for name, file in (("gcp", "gcp.tf"), ("azure", "azure.tf"), ("aws", "aws.tf")):
        assert (file in patch) == (name in clouds)


def test_a_choice_that_does_not_exist_is_refused(mixed):
    done = trim(mixed, "--cloud", "oracle")
    assert done.returncode and "oracle" in done.stderr and "azure" in done.stderr


def test_same_input_same_bytes(mixed):
    """Different hash seeds, log order, file names and worker counts must not move one byte."""
    assert trim(mixed, seed="1").returncode == 0
    first = files(mixed)
    order = random.Random(4)
    for f in (mixed / "logs").iterdir():
        text = f.read_text()
        try:
            doc = json.loads(text)
            rows = doc["Records"] if isinstance(doc, dict) else doc
            order.shuffle(rows)
            f.write_text(json.dumps(doc))
        except ValueError:
            rows = text.splitlines()
            order.shuffle(rows)
            f.write_text("\n".join(rows))
    (mixed / "logs/one.json").rename(mixed / "logs/zz.json")
    assert trim(mixed, "--workers", "1", out="again", seed="77").returncode == 0
    second = files(mixed, "again")
    assert first.keys() == second.keys()
    assert [n for n in first if first[n] != second[n]] == ["receipt.json"]  # it names the exact log files
    a, b = (json.loads(x["receipt.json"]) for x in (first, second))
    assert a["made_from"].pop("logs") != b["made_from"].pop("logs") and a == b


def right_answers():
    return {frozenset(near(used, removed)): right for _, used, removed, right in exam.cases(exam.JOBS, exam.SEED)}


class Model(BaseHTTPRequestHandler):
    """Answers the exam well when `passes`, and everything else with `said`."""
    said, asked, keys, passes, exam = "", [], [], True, None

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        text, said = body["messages"][1]["content"], Model.said
        Model.keys.append(self.headers.get("Authorization"))
        listed = re.findall(r"^\d+\. (.+)$", text, re.M)
        right = Model.exam.get(frozenset(listed))
        if right is None:
            Model.asked.append(text)
        else:
            picks = [i for i, p in enumerate(listed, 1) if (p in right) == Model.passes]
            said = json.dumps({"needed": picks[:8]})
        text = json.dumps({"choices": [{"message": {"content": said}}]}).encode()
        self.send_response(200)
        self.end_headers()
        self.wfile.write(text)

    def log_message(self, *a):
        pass


@pytest.fixture
def model():
    server = HTTPServer(("127.0.0.1", 0), Model)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    Model.asked, Model.keys, Model.passes, Model.exam = [], [], True, Model.exam or right_answers()
    yield f"http://127.0.0.1:{server.server_port}/v1"
    server.shutdown()


GOOD = '{"needed": []}'
BAD = '{"needed": [999], "summary": "It is safe to merge."}'


def test_advice_changes_nothing_but_the_advice(mixed, model):
    assert trim(mixed, out="without").returncode == 0
    a = files(mixed, "without")
    a.pop("report.html")
    for said in (GOOD, BAD):
        Model.said = said
        done = trim(mixed, "--advice", model, "--advice-model", "m", out="with")
        assert done.returncode == 0, done.stderr
        b = files(mixed, "with")
        given = json.loads(b.pop("advice.json"))
        page = b.pop("report.html").decode()
        assert a == b, said
        assert len(given["items"]) == (2 if said == GOOD else 0) and given["dropped"] == (0 if said == GOOD else 2), said
        assert "safe to merge" not in page


def test_a_model_that_fails_the_exam_is_not_heard(mixed, model):
    Model.said, Model.passes = '{"needed": [1]}', False
    done = trim(mixed, "--advice", model, "--advice-model", "m")
    given = json.loads((mixed / "out/advice.json").read_text())
    assert done.returncode == 0 and "failed its exam" in done.stderr
    assert not given["items"] and not given["exam"]["passed"] and given["exam"]["right"] == 0 and not Model.asked


def test_only_permission_names_are_sent(mixed, model):
    Model.said = GOOD
    trim(mixed, "--advice", model, "--advice-model", "m", "--cloud", "gcp", TRIMGUARD_AI_KEY="k")
    assert set(Model.keys) == {"Bearer k"}
    sent = "".join(Model.asked)
    assert "builder" not in sent and "shop-prod" not in sent and "compute.instances.create" in sent
    lines = [x.split(". ")[-1] for x in sent.splitlines() if x and not x.startswith(("USED", "REMOVED"))]
    assert all(advice._NAME.fullmatch(x) for x in lines)


def test_a_model_that_is_down_costs_only_the_advice(mixed):
    done = trim(mixed, "--advice", "http://127.0.0.1:9/v1", "--advice-model", "m")
    assert done.returncode == 0 and "1 questions failed" in done.stdout + done.stderr
    assert (mixed / "out/changes.patch").exists()


@pytest.mark.parametrize("url", ["file:///etc/passwd", "http://example.com/v1"])
def test_addresses_that_are_refused(url):
    with pytest.raises(ValueError):
        advice.ask({"changes": []}, url, "m", key="secret")


@pytest.mark.parametrize("tf,rules", [
    ('resource "google_storage_bucket" "b" {\n name = "b"\n}', {"GCP_BUCKET_ACL", "GCP_BUCKET_PUBLIC_POSSIBLE"}),
    ('resource "google_storage_bucket" "b" {\n name = "b"\n uniform_bucket_level_access = true\n '
     'public_access_prevention = "enforced"\n}', set()),
    ('resource "google_storage_bucket_iam_member" "b" {\n bucket = "b"\n role = "roles/storage.objectViewer"\n '
     'member = "allUsers"\n}', {"GCP_PUBLIC_GRANT"}),
    ('resource "google_compute_firewall" "f" {\n source_ranges = ["0.0.0.0/0"]\n allow {\n  protocol = "tcp"\n  '
     'ports = ["20-25"]\n }\n}', {"GCP_FIREWALL_ADMIN_PORT"}),
    ('resource "google_compute_firewall" "f" {\n source_ranges = ["0.0.0.0/0"]\n allow {\n  protocol = "tcp"\n  '
     'ports = ["443"]\n }\n}', set()),
    ('resource "azurerm_storage_container" "c" {\n container_access_type = "blob"\n}', {"AZ_BLOB_PUBLIC"}),
    ('resource "azurerm_network_security_group" "n" {\n security_rule {\n  direction = "Inbound"\n  access = "Allow"\n  '
     'source_address_prefix = "*"\n  destination_port_range = "3389"\n }\n}', {"AZ_NSG_ADMIN_PORT"}),
    ('resource "azurerm_network_security_rule" "n" {\n direction = "Inbound"\n access = "Allow"\n '
     'source_address_prefix = "Internet"\n destination_port_ranges = ["22", "80"]\n}', {"AZ_NSG_ADMIN_PORT"}),
    ('resource "azurerm_key_vault" "k" {\n name = "k"\n purge_protection_enabled = true\n}', set())])
def test_misconfigurations(tmp_path, tf, rules):
    (tmp_path / "main.tf").write_text(tf)
    (tmp_path / "logs").mkdir()
    from trimguard.engine import Inputs, run
    r = run(Inputs(terraform=tmp_path))
    assert {f["id"] for f in r.findings if f["id"].startswith(("GCP_", "AZ_"))} == rules


def _sweep(model, roles):
    """Shrink every role a cloud ships to a third of itself. The patterns written must mean exactly that set."""
    wrong = []
    for role in roles:
        names = model.names(role)
        kept = tuple(frozenset(n for i, n in enumerate(sorted(p)) if i % 3 == 0) for p in names)
        after = model.shrink(role, kept)
        role = type(role)(role.key, role.title, after)
        if model.names(role) != kept:
            wrong.append(role.title)
    return wrong


def test_every_azure_role_shrinks_to_exactly_what_is_kept():
    model = azure.AzureModel.__new__(azure.AzureModel)
    roles = {id(r): r for r in azure._builtin().values() if not r.hold}.values()
    assert len(roles) > 400 and _sweep(model, roles) == []
