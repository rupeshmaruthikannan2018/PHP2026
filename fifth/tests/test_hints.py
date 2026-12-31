"""Hints for the owner: the fixed rule and what a model may add. Also logs from the free event history, and the watch."""
import json
import re

import pytest
from conftest import ACCOUNT, event, role

from trimguard import advice, exam, logs
from trimguard.cli import main
from trimguard.events import read_logs
from trimguard.kin import kin, near, service, words

USED = ["ec2:CreateNetworkInterface", "ec2:DescribeInstances"]


@pytest.mark.parametrize("name,where,what", [
    ("ec2:DeleteNetworkInterface", "ec2", {"network", "interface"}), ("rds:DescribeDBInstances", "rds", {"instance"}),
    ("storage.objects.delete", "storage", {"object"}), ("delete pods/exec", "kubernetes", {"pod", "exec"}),
    ("Microsoft.Compute/virtualMachines/delete", "compute", {"virtual", "machine"})])
def test_what_a_permission_is_about(name, where, what):
    assert (service(name), words(name)) == (where, what)


def test_the_rule():
    removed = ["ec2:DeleteNetworkInterface", "ec2:TerminateInstances", "ec2:DescribeInstances", "ec2:DescribeVpcs",
               "rds:DeleteNetworkInterface"]
    # It reads about instances but changes none, so stopping them is not the same job.
    assert kin(USED, removed) == ["ec2:DeleteNetworkInterface", "ec2:DescribeInstances"]
    assert near(USED, removed) == ["ec2:TerminateInstances", "ec2:DescribeVpcs"]
    assert kin([], removed) == [] and kin(USED, []) == []


class Fake:
    """Answers by name, whatever number the name has this time."""

    def __init__(self, monkeypatch, *wanted, first_only=()):
        self.calls, self.wanted, self.first = [], wanted, first_only
        monkeypatch.setattr(advice, "_post", self)

    def __call__(self, url, key, body, wait):
        text = body["messages"][1]["content"]
        self.calls.append(text)
        numbers = {n: int(i) for i, n in re.findall(r"^(\d+)\. (.+)$", text, re.M)}
        picks = [*self.wanted, *(self.first if len(self.calls) == 1 else ())]
        return {"choices": [{"message": {"content": json.dumps({"needed": [numbers[p] for p in picks]})}}]}


LISTED = [f"ec2:Delete{x}" for x in ("Vpc", "Subnet", "Volume", "Snapshot", "Image", "Fleet")]


def test_only_what_is_picked_in_every_order_counts(monkeypatch):
    fake = Fake(monkeypatch, "ec2:DeleteVolume", first_only=["ec2:DeleteVpc"])
    assert advice.pick(USED, LISTED, "u", "m") == ["ec2:DeleteVolume"]
    assert len(fake.calls) == 2 and fake.calls[0] != fake.calls[1]


def test_a_model_that_picks_places_and_not_names_is_worth_nothing(monkeypatch):
    monkeypatch.setattr(advice, "_post", lambda *a: {"choices": [{"message": {"content": '{"needed": [1]}'}}]})
    assert advice.pick(USED, LISTED, "u", "m") == []


@pytest.mark.parametrize("right,wrong,passed", [(9, 1, True), (15, 5, True), (14, 6, False), (9, 0, False), (0, 0, False)])
def test_the_exam_needs_enough_picks_and_enough_right_ones(monkeypatch, right, wrong, passed):
    used, removed = ["ec2:CreateVolume"], [f"ec2:Describe{chr(65 + i)}x" for i in range(24)]
    monkeypatch.setattr(exam, "cases", lambda *a: [("x", used, removed, set(removed[:right]))])
    pool = type("Pool", (), {"map": staticmethod(map)})
    result = exam.sit(lambda u, listed: removed[:right + wrong], pool)
    assert result["passed"] == passed and (result["right"], result["picked"]) == (right, right + wrong)


BAD = ['Sure! {"needed": [999]}', "not json", '{"needed": [0]}', '{"needed": ["1"]}', '{"needed": [1.0]}', '{"needed": [true]}',
       "[]", "", '{"needed": {"a": 1}}', '{"needed": [1, 2, 3, 4, 5, 6, 7, 8, 9]}', '{"summary": "It is safe to merge."}',
       '{"needed": null}']


def test_only_a_short_list_of_numbers_from_the_list_is_an_answer():
    assert [advice.read(x, 24) for x in BAD] == [None] * len(BAD)
    assert advice.read('Sure: {"needed": [3, 1, 3]}', 24) == [1, 3] and advice.read('{"needed": []}', 24) == []


def test_own_kubernetes_types_are_not_sent():
    assert advice._public("delete pods/exec") and advice._public("patch deployments.apps")
    assert not advice._public("get widgets.acme.com") and not advice._public('everything else under "*"')


# ---- the event history ---------------------------------------------------------
def looked_up(events):
    return {"Events": [{"EventId": "1", "Username": "x", "CloudTrailEvent": json.dumps(e)} for e in events]}


def test_the_event_history_counts_like_a_trail(tmp_path):
    events = [event("app", "ec2", "CreateVolume", day=d) for d in range(5)]
    (tmp_path / "a.json").write_text(json.dumps({"Records": events}))
    (tmp_path / "b.json").write_text(json.dumps(looked_up(events), indent=4))
    assert logs.cloud_of(tmp_path / "b.json") == "aws"
    trail, history = read_logs(tmp_path / "a.json"), read_logs(tmp_path / "b.json")
    assert history.seen == trail.seen and history.looked_up and not trail.looked_up
    (tmp_path / "c.json").write_text('{"Events": [{"CloudTrailEvent": "{broken"}, {}, 3]}')
    assert read_logs(tmp_path / "c.json").malformed == 3


def files(tmp_path, body, events, wrap):
    (tmp_path / "tf").mkdir(exist_ok=True)
    (tmp_path / "tf/main.tf").write_text(role(body))
    ends = [event("other", "sts", "GetCallerIdentity", day=d) for d in range(0, 121, 10)]
    (tmp_path / "log.json").write_text(json.dumps(wrap(events + ends)))
    return ["--terraform", str(tmp_path / "tf"), "--logs", str(tmp_path / "log.json"), "--account", ACCOUNT]


BODY = '{ Effect = "Allow", Action = ["ec2:CreateVolume", "ec2:DeleteVolume", "s3:GetObject", "s3:PutObject"], Resource = "*" }'


def test_the_event_history_of_one_region_is_not_enough(tmp_path, shop):
    used = [event("app", "ec2", "CreateVolume", day=d) for d in range(0, 121, 5)]
    for more, doubt in ([], True), ([event("other", "sts", "GetCallerIdentity", awsRegion="eu-west-1")], False):
        assert main([*files(tmp_path, BODY, used + more, looked_up), "--out", str(tmp_path / "out")]) == 0
        change = json.loads((tmp_path / "out/report.json").read_text())["changes"][0]
        verdicts = {d["action"]: d["verdict"] for d in change["decisions"]}
        assert verdicts["s3:GetObject"] == "blind", "it never holds data events"
        assert verdicts["ec2:DeleteVolume"] == "unused" and change["kin"] == ["ec2:DeleteVolume"]
        assert any("kept per region" in r for r in change["review"]) == doubt
        assert "Ask the owner about: `ec2:DeleteVolume`" in (tmp_path / "out/pull-request.md").read_text()


def test_the_watch_reports_what_it_cannot_write_back(tmp_path, shop):
    used = [event("app", "ec2", "CreateVolume", day=d) for d in range(0, 121, 5)]
    given = files(tmp_path, BODY, used, lambda e: {"Records": e})
    assert main([*given, "--out", str(tmp_path / "out"), "--apply"]) == 0
    watch = [*given, "--restore", str(tmp_path / "out/report.json"), "--out", str(tmp_path / "back"), "--fail-on-findings"]
    assert main(watch) == 0
    refused = event("app", "ec2", "DeleteVolume", day=125, errorCode="Client.UnauthorizedOperation")
    (tmp_path / "log.json").write_text(json.dumps({"Records": [*used, refused]}))
    assert main(watch) == 3
    (tmp_path / "tf/main.tf").write_text('resource "aws_iam_role" "app" {\n  name = "app"\n  assume_role_policy = "{}"\n}\n')
    assert main(watch) == 3 and "gone from the code" in (tmp_path / "back/pull-request.md").read_text()
