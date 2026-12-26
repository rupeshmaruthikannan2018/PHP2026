"""Terraform code that has to be worked out first. What is right was answered by Terraform itself (lab/expressions.py)."""
import json
from pathlib import Path

import pytest
from conftest import event, role

from trimguard import cli
from trimguard.iam import parse_policy
from trimguard.tfmodel import Project, is_unknown
from trimguard.tfverify import _norm

SAMPLES = Path(__file__).parent / "samples"


def same(a, b):
    if isinstance(a, float) or isinstance(b, float):
        return type(a) is not bool and type(b) is not bool and abs(a - b) < 1e-9
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(same, a, b))
    return a == b and isinstance(a, bool) == isinstance(b, bool)


def unsure(v):
    if isinstance(v, dict):
        return any(map(unsure, v.values()))
    return any(map(unsure, v)) if isinstance(v, list) else v is None or is_unknown(v)


@pytest.mark.parametrize("name,known", [("by_hand", 0.95), ("expressions", 0.93)])
def test_expressions_say_what_terraform_says(tmp_path, name, known):
    data = json.loads((SAMPLES / f"{name}.json").read_text(encoding="utf-8"))
    exprs = data["expressions"]
    (tmp_path / "main.tf").write_text(data["variables"] + "".join(
        f'output "o{i}" {{\n  value = {x}\n}}\n' for i, x in enumerate(exprs)), encoding="utf-8")
    main = Project(tmp_path).main
    got = {x: main.output(f"o{i}") for i, x in enumerate(exprs)}
    assert {x: v for x, v in got.items() if not same(v, exprs[x]) and not unsure(v)} == {}
    assert sum(same(v, exprs[x]) for x, v in got.items()) >= known * len(exprs)


def test_computed_policies_are_the_ones_terraform_plans():
    planned = json.loads((SAMPLES / "computed/planned.json").read_text())
    project = Project(SAMPLES / "computed")
    seen = set()
    for doc in project.documents.values():
        for i, owner in enumerate(doc.owners):
            if owner in planned:
                mine = [s.values[min(i, len(s.values) - 1)] for s in doc.statements]
                assert _norm(mine) == _norm(parse_policy(planned[owner])), owner
                seen.add(owner)
    assert seen == set(planned)


def test_the_type_of_a_variable_changes_its_value(tmp_path):
    (tmp_path / "main.tf").write_text('''
variable "x" {
  type = map(object({
    a = string
    b = optional(bool, false)
    c = optional(set(string), ["z", "y"])
    d = optional(object({ e = optional(number, 4) }), {})
  }))
  default = { one = { a = 5, extra = 1 }, two = { a = "q", b = "true", c = ["k", "k", "j"], d = { e = "7" } } }
}
variable "s" {
  type    = set(string)
  default = ["b", "a", "b"]
}
output "x" { value = var.x }
output "s" { value = [for i, v in var.s : "${i}${v}"] }
''')
    main = Project(tmp_path).main
    assert main.output("s") == ["aa", "bb"]
    assert main.output("x") == {"one": {"a": "5", "b": False, "c": ["y", "z"], "d": {"e": 4}},
                                "two": {"a": "q", "b": True, "c": ["j", "k"], "d": {"e": 7}}}


JSON_FORM = {"resource": {
    "aws_iam_role": {"app": {"name": "app", "assume_role_policy": json.dumps(
        {"Statement": [{"Effect": "Allow", "Action": "sts:AssumeRole", "Principal": {"Service": "ec2.amazonaws.com"}}]})}},
    "aws_iam_role_policy": {"p": {"name": "p", "role": "${aws_iam_role.app.id}", "policy":
                                  '${jsonencode({Statement = [{Effect = "Allow", Action = "ec2:*", Resource = "*"}]})}'}}}}


def go(tmp_path, *extra):
    calls = [event("app", "ec2", "CreateVolume", day=d) for d in range(0, 121, 5)]
    (tmp_path / "log.json").write_text(json.dumps({"Records": calls}))
    assert cli.main(["--terraform", str(tmp_path / "tf"), "--cloudtrail", str(tmp_path / "log.json"), "--out",
                     str(tmp_path / "out"), *extra]) == 0
    return json.loads((tmp_path / "out/report.json").read_text())


def test_json_form_is_judged_and_gives_a_proven_policy_to_paste(tmp_path, shop):
    (tmp_path / "tf").mkdir()
    (tmp_path / "tf/main.tf.json").write_text(json.dumps(JSON_FORM))
    data = go(tmp_path)
    assert not data["changes"]
    held = next(s for s in data["skipped"] if s["text"])
    assert "CreateVolume" in held["text"] and "ec2:*" not in held["text"] and "JSON form" in held["reason"]
    squeeze = lambda s: "".join(s.split())
    assert squeeze(held["text"]) in squeeze((tmp_path / "out/pull-request.md").read_text())


def test_a_policy_in_a_quoted_string_is_edited_in_json_form_and_never_cut_out(tmp_path, shop):
    form = json.loads(json.dumps(JSON_FORM))
    form["resource"]["aws_iam_role_policy"]["p"]["policy"] = json.dumps(
        {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "ec2:*", "Resource": "*"}]})
    form["resource"]["aws_iam_role_policy"]["gone"] = {"name": "gone", "role": "${aws_iam_role.app.id}", "policy": json.dumps(
        {"Version": "2012-10-17", "Statement": [{"Effect": "Allow", "Action": "sns:CreateTopic", "Resource": "*"}]})}
    (tmp_path / "tf").mkdir()
    (tmp_path / "tf/main.tf.json").write_text(json.dumps(form, indent=2))
    data = go(tmp_path, "--apply")
    after = json.loads((tmp_path / "tf/main.tf.json").read_text())["resource"]["aws_iam_role_policy"]
    assert "ec2:CreateVolume" in after["p"]["policy"] and "ec2:*" not in after["p"]["policy"]
    assert all(c["blocked"] for c in data["changes"] if c["kind"] == "delete") and "gone" in after


def test_opentofu_files_are_read_and_win_over_the_tf_file_of_the_same_name(tmp_path, shop):
    (tmp_path / "tf").mkdir()
    (tmp_path / "tf/main.tf").write_text(role('{ Effect = "Allow", Action = "*", Resource = "*" }'))
    (tmp_path / "tf/main.tofu").write_text(role('{ Effect = "Allow", Action = "ec2:*", Resource = "*" }'))
    (c,) = go(tmp_path)["changes"]
    assert c["file"].endswith("main.tofu") and [s["Action"] for s in c["originals"][0]] in (["ec2:*"], [["ec2:*"]])


@pytest.mark.parametrize("expr,right", [
    ('try(var.o.zz, "d")', "d"), ('try(upper(var.o.zz), "d")', "d"), ('try(var.n.x, var.l[9], "d")', "d"), ("can(var.o.zz)", False),
    # What cannot be told is no failure: Terraform may well use it, so the fallback would be a guess.
    ('try(aws_s3_bucket.b.hosted_zone_id, "d")', None), ("try(local.b.hosted_zone_id, [])", None), ("can(regex(\"a\", var.gone))", None),
    # A set wins over [...], but a value of type list wins over a set.
    ('false ? toset(["q"]) : ["b", "a", "b"]', ["a", "b"]), ('false ? toset(["q"]) : var.l', None), ('true ? toset(["q"]) : var.l', None),
])
def test_a_guess_is_never_given_as_a_value(tmp_path, expr, right):
    (tmp_path / "main.tf").write_text('variable "gone" {}\nvariable "n" { default = null }\nvariable "o" { default = { a = "x" } }\n'
                                      'variable "l" {\n  type = list(string)\n  default = ["b", "a", "b"]\n}\n'
                                      'resource "aws_s3_bucket" "b" { bucket = "b" }\nlocals { b = aws_s3_bucket.b }\n'
                                      f'output "x" {{\n  value = {expr}\n}}\n')
    got = Project(tmp_path).main.output("x")
    assert is_unknown(got) if right is None else got == right
