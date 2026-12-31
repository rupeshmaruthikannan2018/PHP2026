"""Random Terraform expressions: does the reader in trimguard say the same as Terraform itself?

    python lab/expressions.py [--seed 1] [--count 400] --work DIR

A wrong value would mean judging a policy that is not the one Terraform writes. "I do not know" is a fair answer and is
counted, a different value is a failure.
"""
import argparse
import json
import os
import random
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from trimguard.tfmodel import Project, is_unknown  # noqa: E402

HEAD = '''variable "on" { default = true }
variable "none" { default = null }
variable "names" { default = ["web", "Api", "jobs-1", ""] }
variable "nums" { default = [3, 1, 2.5, -4] }
variable "m" { default = { a = "x", b = "y", c = "x" } }
variable "objs" { default = [{ name = "p", tags = ["u", "v"] }, { name = "q", tags = [] }] }
'''


class Maker:
    """Expressions that are correct Terraform more often than not. Wrong ones are left out of the comparison."""

    def __init__(self, seed):
        self.r = random.Random(seed)

    def pick(self, *some):
        return self.r.choice(some)

    def text(self, d):
        if d <= 0:
            return self.pick('"s3:Get*"', '"arn:aws:s3:::b/k"', '"a,b,c"', '" pad "', "var.names[1]", "var.m.a", "var.m[\"b\"]",
                             "var.objs[0].name", '""', '"x-${var.names[0]}"', '"été"')
        t, n = lambda: self.text(d - 1), lambda: self.num(d - 1)
        return self.pick(
            lambda: f"upper({t()})", lambda: f"lower({t()})", lambda: f"title({t()})", lambda: f"trimspace({t()})",
            lambda: f'"pre-${{{t()}}}-${{{n()}}}"', lambda: f'replace({t()}, "a", {t()})', lambda: f'replace({t()}, "/[a-c]+/", "_")',
            lambda: f'join("-", {self.list(d - 1)})', lambda: f"({self.flag(d - 1)} ? {t()} : {t()})",
            lambda: f'format("%s/%s", {t()}, {t()})', lambda: f'format("%03d", {self.r.randrange(99)})',
            lambda: f"substr({t()}, 0, {self.r.randrange(4)})", lambda: f'trimprefix({t()}, "x-")', lambda: f'trimsuffix({t()}, "b")',
            lambda: f"element({self.list(d - 1)}, {self.r.randrange(5)})", lambda: f'lookup(var.m, "{self.pick("a", "z")}", {t()})',
            lambda: f"coalesce(var.none, {t()})", lambda: f"try(var.objs[7].name, {t()})", lambda: f"jsonencode({self.any(d - 1)})",
            lambda: f'"%{{ if {self.flag(d - 1)} }}yes%{{ else }}no%{{ endif }}"',
            lambda: f"tostring({n()})", lambda: f"basename({t()})", lambda: f"dirname({t()})", lambda: f"base64encode({t()})",
            lambda: f"strrev({t()})", lambda: f"sha256({t()})", lambda: f'trim({t()}, "xa")',
            lambda: f"md5({t()})", lambda: f'chomp("{self.pick("a", "b")}\\n")', lambda: f'indent(2, {t()})', lambda: f"urlencode({t()})",
            lambda: f'cidrsubnet("10.{self.r.randrange(9)}.0.0/16", {self.r.randrange(1, 9)}, 1)',
            lambda: f'cidrhost("10.0.0.0/{self.r.randrange(8, 28)}", {self.r.randrange(1, 9)})')()

    def num(self, d):
        if d <= 0:
            return self.pick("0", "1", "7", "2.5", "var.nums[0]", "-3", "10")
        n = lambda: self.num(d - 1)
        return self.pick(
            lambda: f"({n()} + {n()})", lambda: f"({n()} - {n()})", lambda: f"({n()} * {n()})", lambda: f"({n()} / 4)",
            lambda: f"(7 % {self.r.randrange(1, 5)})", lambda: f"length({self.list(d - 1)})", lambda: f"length({self.text(d - 1)})",
            lambda: f"max({n()}, {n()})", lambda: f"min({n()}, {n()})", lambda: f"floor({n()})", lambda: f"ceil({n()})",
            lambda: f"abs({n()})", lambda: f'tonumber("{self.r.randrange(50)}")', lambda: "sum(var.nums)",
            lambda: f"({self.flag(d - 1)} ? {n()} : {n()})")()

    def flag(self, d):
        if d <= 0:
            return self.pick("true", "false", "var.on", "var.none == null")
        return self.pick(
            lambda: f"({self.num(d - 1)} > {self.num(d - 1)})", lambda: f"({self.text(d - 1)} == {self.text(d - 1)})",
            lambda: f"({self.flag(d - 1)} && {self.flag(d - 1)})", lambda: f"({self.flag(d - 1)} || {self.flag(d - 1)})",
            lambda: f"!{self.flag(d - 1)}", lambda: f"contains({self.list(d - 1)}, {self.text(d - 1)})",
            lambda: f'startswith({self.text(d - 1)}, "x")', lambda: f'endswith({self.text(d - 1)}, "b")',
            lambda: f"({self.list(d - 1)} == {self.list(d - 1)})", lambda: "can(var.objs[0].name)", lambda: "can(var.objs[9].name)",
            lambda: f'alltrue([{self.flag(d - 1)}, true])', lambda: f"anytrue([{self.flag(d - 1)}, false])")()

    def list(self, d):
        """A list of strings."""
        if d <= 0:
            return self.pick("var.names", "keys(var.m)", "values(var.m)", "var.objs[*].name", '["a", "b"]', "[]", '["b", "a", "b"]')
        x, t = lambda: self.list(d - 1), lambda: self.text(d - 1)
        return self.pick(
            lambda: f"concat({x()}, {x()})", lambda: f"distinct({x()})", lambda: f"compact({x()})", lambda: f"sort({x()})",
            lambda: f"reverse({x()})", lambda: f"[for s in {x()} : upper(s)]", lambda: f'[for i, s in {x()} : "${{i}}-${{s}}" if s != ""]',
            lambda: f'[for k, v in {self.map(d - 1)} : "${{k}}=${{v}}"]', lambda: f'split(",", {t()})',
            lambda: f'formatlist("%s:%s", "svc", {x()})', lambda: f"tolist(toset({x()}))", lambda: f"[{t()}, {t()}]",
            lambda: "flatten([for o in var.objs : [for g in o.tags : \"${o.name}/${g}\"]])", lambda: f"setunion({x()}, {x()})",
            lambda: f"setsubtract({x()}, {x()})", lambda: f"({self.flag(d - 1)} ? {x()} : {x()})", lambda: f"slice({x()}, 0, 1)",
            lambda: f"setintersection({x()}, {x()})", lambda: f"[for p in setproduct({x()}, {x()}) : join(\"+\", p)]",
            lambda: f"try({x()}, [])", lambda: f"tolist({x()})", lambda: f'regexall("[a-z]+", {t()})',
            lambda: f"[for c in chunklist({x()}, 2) : join(\"\", c)]", lambda: f"keys(transpose({{ a = {x()} }}))",
            lambda: "matchkeys(values(var.m), keys(var.m), [\"a\", \"c\"])", lambda: "cidrsubnets(\"10.0.0.0/8\", 8, 4, 8)")()

    def map(self, d):
        if d <= 0:
            return self.pick("var.m", "{}", '{ k = "v" }', '{ "a b" = "1", a = "2" }')
        return self.pick(
            lambda: f"merge({self.map(d - 1)}, {self.map(d - 1)})", lambda: f"{{ for s in {self.list(d - 1)} : s => upper(s)... }}",
            lambda: f"{{ for k, v in {self.map(d - 1)} : v => k... }}", lambda: f"zipmap([\"a\", \"b\"], [{self.text(d - 1)}, \"z\"])",
            lambda: f"{{ for i, s in distinct({self.list(d - 1)}) : s => i }}", lambda: f"{{ (var.names[0]) = {self.text(d - 1)} }}",
            lambda: "{ for o in var.objs : o.name => length(o.tags) if length(o.tags) > 0 }")()

    def any(self, d):
        return self.pick(self.text, self.num, self.flag, self.list, self.map)(d)


def same(a, b) -> bool:
    if isinstance(a, bool) or isinstance(b, bool):
        return a is b
    if isinstance(a, (int, float)) and isinstance(b, (int, float)):
        return abs(a - b) < 1e-9
    if isinstance(a, dict) and isinstance(b, dict):
        return a.keys() == b.keys() and all(same(a[k], b[k]) for k in a)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        return len(a) == len(b) and all(map(same, a, b))
    return a == b


def unsure(v) -> bool:
    if isinstance(v, dict):
        return any(unsure(x) or unsure(k) for k, x in v.items())
    return any(map(unsure, v)) if isinstance(v, (list, tuple)) else v is None or is_unknown(v)


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--count", type=int, default=400)
    p.add_argument("--work", type=Path, required=True)
    p.add_argument("--save", type=Path, help="keep what Terraform answered, for the tests")
    args = p.parse_args()
    make = Maker(args.seed)
    exprs = [make.any(make.r.choice([1, 2, 3])) for _ in range(args.count)]
    args.work.mkdir(parents=True, exist_ok=True)
    tool = os.environ.get("TRIMGUARD_TERRAFORM", "terraform")
    # `can` turns a mistake in one expression into null. Mistakes found before that are dropped and it tries again.
    while True:
        body = "".join(f'output "o{i}" {{\n  value = can({x}) ? jsonencode({x}) : "BAD"\n}}\n' for i, x in enumerate(exprs) if x)
        (args.work / "main.tf").write_text(HEAD + body)
        plan = subprocess.run([tool, "plan", "-json", "-out=p"], cwd=args.work, capture_output=True, text=True)
        if plan.returncode == 0:
            break
        said = [json.loads(line) for line in plan.stdout.splitlines() if '"error"' in line]
        lines = (HEAD + body).split("\n")
        bad = set()
        for s in said:
            at = ((s.get("diagnostic") or {}).get("range") or {}).get("start", {}).get("line")
            while at and not lines[at - 1].startswith("output"):
                at -= 1
            if at:
                bad.add(int(lines[at - 1].split('"')[1][1:]))
        if not bad:
            raise SystemExit(plan.stdout[-3000:] + plan.stderr[-2000:])
        for i in bad:
            exprs[i] = None
    shown = json.loads(subprocess.run([tool, "show", "-json", "p"], cwd=args.work, capture_output=True, text=True, check=True).stdout)
    truth = {k: v["value"] for k, v in shown["planned_values"]["outputs"].items()}
    (args.work / "main.tf").write_text(HEAD + "".join(f'output "o{i}" {{\n  value = {x}\n}}\n' for i, x in enumerate(exprs) if x))
    ours = Project(args.work).main
    if args.save:
        kept = {x: json.loads(truth[f"o{i}"]) for i, x in enumerate(exprs) if x and truth[f"o{i}"] != "BAD"}
        args.save.write_text(json.dumps({"variables": HEAD, "expressions": kept}, indent=0, ensure_ascii=False) + "\n", encoding="utf-8")
    right = blind = 0
    wrong = []
    for i, x in enumerate(exprs):
        if not x or truth[f"o{i}"] == "BAD" or re.search(r"(?<![\w-])-0(?![\d.])|--0", truth[f"o{i}"]):  # Terraform has a minus zero
            continue
        want, got = json.loads(truth[f"o{i}"]), ours.output(f"o{i}")
        if same(want, got):
            right += 1
        elif unsure(got):
            blind += 1
        else:
            wrong.append((x, want, got))
    for x, want, got in wrong[:15]:
        print(f"WRONG  {x}\n   Terraform: {json.dumps(want)[:300]}\n   trimguard: {json.dumps(got, default=str)[:300]}")
    print(f"{right} the same, {blind} not known, {len(wrong)} wrong, of {right + blind + len(wrong)} valid expressions")
    print("FAIL" if wrong else "PASS")
    return bool(wrong)


if __name__ == "__main__":
    sys.exit(main())
