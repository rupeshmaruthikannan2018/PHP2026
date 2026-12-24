"""Input that lies, breaks or tries to escape."""
import http.server
import json
import subprocess
import threading

import pytest
from conftest import ACCOUNT, allow, event, policy_change, role

from trimguard import pr, report
from trimguard.refine import Edit, apply_edits

GET = {"bucketName": "data", "key": "a"}
TWO = role(allow(["s3:GetObject", "s3:PutObject"], '"arn:aws:s3:::data/*"'))


def test_broken_log_entries_lower_trust(shop):
    result, _ = shop(TWO, [event("app", "s3", "GetObject", GET), "nonsense", {"userIdentity": 5}])
    assert "could not be read" in policy_change(result).review[0]


def test_a_log_cannot_inject_terraform(shop):
    evil = 'x"\n}\nresource "aws_iam_user" "evil" {}\n#${file("/etc/passwd")}'
    tf = role(allow(["dynamodb:GetItem", "dynamodb:PutItem"]))
    result, new = shop(tf, [event("app", "dynamodb", "GetItem", {"tableName": evil})])
    assert not [c for c in result.changes if c.blocked]
    from trimguard import hcl
    assert [b.labels[0] for b in hcl.parse(new).blocks] == ["aws_iam_role", "aws_iam_role_policy"]
    assert '$${file(' in new


def test_a_log_wildcard_cannot_widen_a_policy(shop):
    tf = role(allow(["dynamodb:GetItem", "dynamodb:PutItem"], f'"arn:aws:dynamodb:us-east-1:{ACCOUNT}:table/a"'))
    result, new = shop(tf, [event("app", "dynamodb", "GetItem", {"tableName": "*"})])
    assert policy_change(result).proof["proved"] and "table/a" in new and "table/*" not in new


def test_report_escapes_markup(shop):
    tf = TWO.replace('Effect   = "Allow"', 'Sid = "</script><script>alert(1)</script>"\n        Effect   = "Allow"')
    result, _ = shop(tf, [event("app", "s3", "GetObject", {**GET, "key": "</script><img src=x>"})])
    page = report.html(report.data(result, result.root, ""))
    assert page.count("</script>") == 1 and "<img" not in page


def test_pull_request_text_cannot_break_out():
    assert pr._code("a`\n# b") == "`a''# b`"
    assert pr._plain("[x](http://y) @team <b>") == r"\[x\](http://y) \@team \<b\>"


def test_overlapping_edits_are_refused():
    with pytest.raises(ValueError):
        apply_edits({"f": "abcdef"}, [Edit("f", 0, 3, "x"), Edit("f", 2, 4, "y")])


def test_wrong_write_is_caught(shop, monkeypatch):
    """If the writer ever produced a different policy than planned, nothing may ship."""
    from trimguard import refine
    real = refine.write_document
    monkeypatch.setattr(refine, "write_document", lambda *a: [
        Edit(e.file, e.start, e.end, e.text.replace("s3:GetObject", "s3:*")) for e in real(*a)])
    result, _ = shop(TWO, [event("app", "s3", "GetObject", GET)])
    assert "not say what was planned" in policy_change(result).blocked and not result.files


def test_wider_plan_is_caught(shop, monkeypatch):
    from trimguard import refine
    monkeypatch.setattr(refine, "_compress", lambda s, a: ("s3:*",))
    result, _ = shop(TWO, [event("app", "s3", "GetObject", GET)])
    assert "not proved" in policy_change(result).blocked and not result.files


def test_replay_catches_a_lost_permission(shop, monkeypatch):
    from trimguard import refine
    monkeypatch.setattr(refine, "_compress", lambda s, a: ("s3:PutObject",))
    result, _ = shop(TWO, [event("app", "s3", "GetObject", GET)])
    assert "would now be refused" in policy_change(result).blocked


def test_custom_rule_can_block(shop, tmp_path):
    d = tmp_path / "rules"
    d.mkdir()
    (d / "mine.rego").write_text('package trimguard.gates\nimport rego.v1\ndeny contains msg if {\n some c in '
                                 'input.changes\n msg := {"change": c.title, "message": "change freeze"}\n}')
    result, _ = shop(TWO, [event("app", "s3", "GetObject", GET)], policy_dirs=[d])
    assert policy_change(result).blocked == "change freeze"


class FakeGitHub(http.server.BaseHTTPRequestHandler):
    calls, pulls = [], []

    def _reply(self, code, data):
        self.send_response(code)
        self.end_headers()
        self.wfile.write(json.dumps(data).encode())

    def do_GET(self):
        self._reply(200, self.pulls)

    def _write(self):
        data = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.calls.append((self.command, self.path, data, self.headers["Authorization"]))
        pull = {"number": 7, "html_url": "https://github.test/pr/7"}
        self.pulls[:] = [pull]
        self._reply(201, pull)

    do_POST = do_PATCH = _write

    def log_message(self, *a):
        pass


def git(cwd, *args):
    return subprocess.run(["git", "-C", str(cwd), "-c", "user.name=t", "-c", "user.email=t@example.com", *args],
                          check=True, capture_output=True, text=True).stdout


def test_pull_request_end_to_end(shop, tmp_path, monkeypatch):
    for k in ("GIT_AUTHOR_NAME", "GIT_COMMITTER_NAME"):
        monkeypatch.setenv(k, "t")
    for k in ("GIT_AUTHOR_EMAIL", "GIT_COMMITTER_EMAIL"):
        monkeypatch.setenv(k, "t@example.com")
    src, bare = tmp_path / "tf", tmp_path / "remote.git"
    src.mkdir()
    (src / "main.tf").write_text(TWO)
    subprocess.run(["git", "init", "-q", "--bare", str(bare)], check=True)
    git(src, "init", "-q", "-b", "main")
    git(src, "add", ".")
    git(src, "commit", "-qm", "x")
    git(src, "remote", "add", "origin", str(bare))
    git(src, "push", "-q", "origin", "main")
    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeGitHub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    monkeypatch.setenv("GITHUB_API_URL", f"http://127.0.0.1:{server.server_port}")
    try:
        result, new = shop(TWO, [event("app", "s3", "GetObject", GET)])
        for _ in range(2):  # the second run refreshes the same pull request
            assert pr.open_pull_request(result, "o/r", "token", "main") == "https://github.test/pr/7"
    finally:
        server.shutdown()
    assert [c[0] for c in FakeGitHub.calls] == ["POST", "PATCH"] and FakeGitHub.calls[0][2]["draft"]
    assert git(bare, "show", f"{pr.BRANCH}:main.tf") == new
    assert (src / "main.tf").read_text() == TWO and git(src, "status", "--porcelain") == ""
    (src / "main.tf").write_text(TWO + "\n# local edit\n")
    result, _ = shop(TWO + "\n# local edit\n", [event("app", "s3", "GetObject", GET)])
    with pytest.raises(RuntimeError, match="differs"):
        pr.push_branch(result, "main")
