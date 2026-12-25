"""Files as people really have them: Windows line endings, PowerShell output, kinds of Terraform files that are not read."""
import json
import subprocess
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from threading import Thread

import pytest
from conftest import ACCOUNT, event, role

from trimguard import net, textfile
from trimguard.cli import main

BODY = '{ Effect = "Allow", Action = ["ec2:CreateVolume", "ec2:DeleteVolume"], Resource = "*" }'
USED = [event("app", "ec2", "CreateVolume", day=d) for d in range(0, 121, 5)]
ENDS = [event("other", "sts", "GetCallerIdentity", day=d) for d in range(0, 121, 10)]


@pytest.fixture
def go(tmp_path, shop):  # shop skips when opa is missing
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "tf").mkdir()

    def run(tf, *args, log=None, out="out"):
        (tmp_path / "tf/main.tf").write_bytes(tf)
        (tmp_path / "log.json").write_bytes(log or json.dumps({"Records": USED + ENDS}).encode())
        assert main(["--terraform", str(tmp_path / "tf"), "--logs", str(tmp_path / "log.json"), "--account", ACCOUNT,
                     "--out", str(tmp_path / out), *args]) == 0
        return json.loads((tmp_path / out / "report.json").read_text())
    return run


@pytest.mark.parametrize("mark", [b"", b"\xef\xbb\xbf"])
def test_windows_line_endings_survive(tmp_path, go, mark):
    raw = mark + role(BODY).replace("\n", "\r\n").encode().replace(b"  })\r\n", b"  })\n", 1)  # one line is different
    go(raw)
    check = subprocess.run(["git", "-c", "core.autocrlf=false", "apply", "out/changes.patch"], cwd=tmp_path, capture_output=True)
    assert check.returncode == 0, check.stderr
    patched = (tmp_path / "tf/main.tf").read_bytes()
    go(raw, "--apply")
    assert (tmp_path / "tf/main.tf").read_bytes() == patched
    old, new = raw.split(b"\n"), patched.split(b"\n")
    assert len(old) == len(new) and sum(a != b for a, b in zip(old, new)) == 1 and b"DeleteVolume" not in patched


def test_the_last_line_may_lack_an_ending(tmp_path, go):
    go(role(BODY).rstrip("\n").encode())
    assert subprocess.run(["git", "apply", "--check", "out/changes.patch"], cwd=tmp_path).returncode == 0
    path = tmp_path / "x"
    path.write_bytes(b"a\r\nb")
    textfile.write(path, "a\nc")
    assert path.read_bytes() == b"a\r\nc"


def test_logs_saved_by_powershell(go):
    assert go(role(BODY).encode(), log=json.dumps({"Records": USED + ENDS}).encode("utf-16"))["stats"]["events"] == len(USED + ENDS)


def test_files_that_are_not_read_are_named(tmp_path, go):
    (tmp_path / "tf").mkdir(exist_ok=True)
    (tmp_path / "tf/more.tf.json").write_text("{}")
    (tmp_path / "tf/more.tofu").write_text("")
    notes = " ".join(go(role(BODY).encode())["notes"])
    assert "more.tf.json" in notes and "more.tofu" in notes
    (tmp_path / "tf/main_override.tf").write_text('resource "aws_iam_role_policy" "app" {\n  policy = "{}"\n}\n')
    data = go(role(BODY).encode())
    assert not data["changes"] and "main_override.tf changes it" in " ".join(data["notes"])


@pytest.mark.parametrize("why,back", [
    ("with an explicit deny in a service control policy", False),
    ("because no permissions boundary allows the ec2:DeleteVolume action", False),
    ("because no service control policy allows the ec2:DeleteVolume action", False),
    ("because no identity-based policy allows the ec2:DeleteVolume action", True)])
def test_only_what_the_policy_caused_is_given_back(tmp_path, go, why, back):
    go(role(BODY).encode(), "--apply")
    said = f"User: x is not authorized to perform: ec2:DeleteVolume on resource: arn:aws:ec2:us-east-1:{ACCOUNT}:volume/v {why}"
    log = {"Records": [*USED, event("app", "ec2", "DeleteVolume", day=125, errorCode="AccessDenied", errorMessage=said)]}
    now = (tmp_path / "tf/main.tf").read_bytes()
    data = go(now, "--restore", str(tmp_path / "out/report.json"), out="back", log=json.dumps(log).encode())
    assert bool(data["changes"]) == back


def test_a_key_does_not_follow_a_redirect():
    seen = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            seen.append(self.path)
            self.send_response(302 if self.path != "/there" else 200)
            self.send_header("Location", "/there" if self.path == "/here" else f"http://localhost:{port}/there")
            self.end_headers()

        def log_message(self, *a):
            pass
    server = HTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_port
    Thread(target=server.serve_forever, daemon=True).start()
    ask = lambda path: net.urlopen(urllib.request.Request(f"http://127.0.0.1:{port}{path}", headers={"Authorization": "k"}), 5)
    assert ask("/here").status == 200 and seen == ["/here", "/there"]
    with pytest.raises(urllib.error.HTTPError):
        ask("/away")
    assert seen[-1] == "/away"
    server.shutdown()


def test_a_repair_in_json_survives_the_next_run(tmp_path, go):
    """JSON has no comments, so the statement id carries the mark."""
    policy = json.dumps({"Statement": [{"Effect": "Allow", "Action": ["ec2:CreateVolume", "ec2:DeleteVolume"], "Resource": "*"}]})
    tf = role(BODY).split('resource "aws_iam_role_policy"')[0] + \
        f'resource "aws_iam_role_policy" "p" {{\n  role = aws_iam_role.app.id\n  policy = <<-EOT\n{policy}\n  EOT\n}}\n'
    file = tmp_path / "tf/main.tf"
    go(tf.encode(), "--apply")
    assert "DeleteVolume" not in file.read_text()
    log = json.dumps({"Records": [*USED, event("app", "ec2", "DeleteVolume", day=125, errorCode="Client.UnauthorizedOperation")]})
    go(file.read_bytes(), "--restore", str(tmp_path / "out/report.json"), "--apply", out="back", log=log.encode())
    repaired = file.read_text()
    assert '"TrimguardKeep1"' in repaired and "DeleteVolume" in repaired
    go(repaired.encode(), "--apply", log=log.encode())
    assert file.read_text() == repaired


def test_a_wrong_folder_is_not_a_clean_result(tmp_path, capsys):
    (tmp_path / "a/infra").mkdir(parents=True)
    file = tmp_path / "a/infra/main.tf"
    file.write_text("")
    assert main(["--terraform", str(tmp_path / "a")]) == 2 and "Did you mean" in capsys.readouterr().err
    assert main(["--terraform", str(file)]) == 2 and "is a file" in capsys.readouterr().err
    assert main(["--k8s", str(tmp_path / "a")]) == 2 and "holds no .yaml or .yml" in capsys.readouterr().err
