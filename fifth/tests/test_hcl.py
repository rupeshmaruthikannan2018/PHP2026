import pytest

from trimguard import hcl
from trimguard.tfmodel import Project

TRICKY = '''/* block
comment */ locals {
  a = "x ${upper("y}")} z" // }
  b = { "k" : [1, 2,], c = true }
  c = [for s in ["{", "}"] : s if s != "}"]
  d = var.x ? "a" : "b"
  e = <<-EOT
    { not json ${local.a} }
  EOT
  f = aws_x.y[0].z["k"].w
  g = "$${literal}"
  h = -1.5e3
  i = !true || (1 + 2) * 3 > 4
  j = provider::aws::arn_parse("x")
  k = aws_x.y[*].id
  l = "%{ if true }yes%{ else }no%{ endif }"
}
resource "a" "b" { x = 1 }
resource "a" "c" {}
'''


def test_tricky_syntax():
    root = hcl.parse(TRICKY)
    assert [b.type for b in root.blocks] == ["locals", "resource", "resource"]
    assert list(root.blocks[0].attrs) == list("abcdefghijkl")
    for a in root.blocks[0].attrs.values():
        assert TRICKY[a.start:a.end].startswith(a.name)
    assert root.blocks[0].attrs["g"].expr.value == "${literal}"


@pytest.mark.parametrize("bad", ['a = "x', "a = [1, 2", "a {", "}", "a = <<E\nx", "a = {", "/* x", "a = "])
def test_broken_files_are_refused(bad):
    with pytest.raises(hcl.HclError):
        hcl.parse(bad, "f.tf")


def test_deep_nesting_does_not_crash_the_process():
    with pytest.raises((hcl.HclError, RecursionError)):
        hcl.parse("a = " + "[" * 100000)


@pytest.mark.parametrize("text", ['a"b', "a\\b", "${x}", "%{x}", "a\nb", "é"])
def test_quote_round_trip(text):
    assert hcl.parse(f"a = {hcl.quote(text)}").attrs["a"].expr.value == text


def test_values_cross_modules_and_loops(tmp_path):
    (tmp_path / "m").mkdir()
    (tmp_path / "main.tf").write_text('''
variable "env" { default = "dev" }
locals { names = { x = "one", y = "two" } }
module "m" {
  source   = "./m"
  for_each = local.names
  name     = "${var.env}-${each.value}"
}
''')
    (tmp_path / "terraform.tfvars").write_text('env = "prod"')
    (tmp_path / "m" / "main.tf").write_text('variable "name" {}\nresource "aws_sqs_queue" "q" {\n name = var.name\n}')
    p = Project(tmp_path, account="1")
    assert {r["address"]: r["values"]["arn"] for r in p.resources} == {
        'module.m["x"].aws_sqs_queue.q': "arn:aws:sqs:us-east-1:1:prod-one",
        'module.m["y"].aws_sqs_queue.q': "arn:aws:sqs:us-east-1:1:prod-two"}


def test_references_in_a_circle_end(tmp_path):
    (tmp_path / "main.tf").write_text(
        'locals {\n a = local.b\n b = local.a\n}\nresource "aws_sqs_queue" "q" {\n name = local.a\n}')
    assert Project(tmp_path).resources
