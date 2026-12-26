"""The first minutes with the program: no reading of the manual should be needed."""
import json
import re
import shlex
from pathlib import Path

import pytest

from trimguard import cli, start

pytestmark = pytest.mark.usefixtures("shop")  # skips without opa


@pytest.fixture
def demo(tmp_path, monkeypatch, capsys):
    monkeypatch.chdir(tmp_path)

    def go(*args, code=0):
        assert cli.main(list(args)) == code
        return capsys.readouterr()
    return go


def files(folder):
    return {p: p.read_bytes() for p in Path(folder).rglob("*") if p.is_file()}


def test_no_arguments_shows_where_to_start(demo):
    said = demo(code=2).err
    assert "--demo" in said and "--logs-help" in said and "--apply" in said


def test_the_example_runs_and_every_command_it_prints_works(demo):
    said = demo("--demo").err
    for kind in ("Terraform code", "Kubernetes YAML", "access logs", "trail settings", "audit policy"):
        assert kind in said
    data = json.loads(Path("trimguard-out/report.json").read_text())
    assert '"command": "trimguard trimguard-demo"' in Path("trimguard-out/report.html").read_text()
    assert {c["cloud"] for c in data["changes"]} == set(cli.CLOUDS)
    commands = [c for c in re.findall(r"^ {7}trimguard (.+)$", said, re.M) if "--undo" not in c]
    assert len(commands) == 3
    before = files("trimguard-demo")
    for c in commands:
        demo(*c.split())
        if "--apply" in c:
            assert files("trimguard-demo") != before
            demo("--undo", "trimguard-out")
        assert files("trimguard-demo") == before


def test_printed_commands_survive_a_folder_with_spaces(demo):
    demo("--demo")
    Path("trimguard-demo").rename("my code")
    before = files("my code")
    said = demo("my code", "--out", "my report", "--only", "3", "--apply").err
    assert files("my code") != before
    demo(*shlex.split(re.search(r"^ {7}trimguard (--undo .+)$", said, re.M)[1]))
    assert files("my code") == before


def test_only_the_chosen_changes_are_made(demo):
    demo("--demo")
    names = {c["number"]: c["title"] for c in json.loads(Path("trimguard-out/report.json").read_text())["changes"]}
    demo("trimguard-demo", "--only", "2-3", "--skip", names[2])
    after = json.loads(Path("trimguard-out/report.json").read_text())["changes"]
    assert [c["number"] for c in after if not c["blocked"]] == [3] and {c["number"]: c["title"] for c in after} == names
    assert not any(c["chosen"] for c in after if c["blocked"])
    assert "99" in demo("trimguard-demo", "--only", "99", code=1).err


def test_undo_does_not_overwrite_later_work(demo):
    demo("--demo")
    demo("trimguard-demo", "--only", "deployer", "--apply")
    file = Path("trimguard-demo/infra/iam.tf")
    file.write_text(file.read_text() + "# mine\n")
    assert "iam.tf was edited" in demo("--undo", "trimguard-out", code=1).err and file.read_text().endswith("# mine\n")
    assert "no --apply" in demo("--undo", "trimguard-demo", code=1).err


def test_giving_back_works_from_the_same_two_folders(demo):
    """--restore reads the report folder as it is, with the memory of --apply in it."""
    demo("--demo")
    demo("trimguard-demo", "--verified-only", "--apply")
    said = demo("trimguard-demo", "--restore", "trimguard-out", "--out", "back").err
    assert "back/pull-request.md" in said


def test_the_example_never_replaces_a_folder_of_yours(demo):
    Path("trimguard-demo").mkdir()
    Path("trimguard-demo/x").write_text("mine")
    demo("--demo", code=1)
    assert Path("trimguard-demo/x").read_text() == "mine"


def test_files_are_told_apart_by_content(tmp_path):
    for name, text in {
            "infra/main.tf": 'module "m" {\n  source = "../shared/m"\n}\n', "shared/m/x.tf": "", "infra/.terraform/y/z.tf": "",
            "apps/a.yml": "apiVersion: v1\nkind: Pod\n", ".github/workflows/ci.yml": "on: push\n",
            "chart/t.yaml": "kind: {{ .X }}\napiVersion: v1\n",
            "stuff/one.json": '{"eventSource": "x"}', "stuff/package.json": '{"name": "x"}', "stuff/list.json": "[1]", "bad.json": "{",
            "t.json": '{"EventSelectors": []}',
            "s.json": '{"format_version": "1.0", "values": {}}', "trimguard.yaml": "min_days: 30\n"}.items():
        (tmp_path / name).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / name).write_text(text)
    found = start.look([tmp_path])
    assert {k: v.relative_to(tmp_path).as_posix() for k, v in found.items() if k != "logs"} == {
        "terraform": "infra", "k8s": "apps", "trail": "t.json", "state": "s.json", "config": "trimguard.yaml"}
    assert [p.name for p in found["logs"]] == ["one.json"]
    (tmp_path / "other").mkdir()
    (tmp_path / "other/main.tf").write_text("")
    with pytest.raises(ValueError, match="2 separate Terraform projects"):
        start.look([tmp_path])


def test_a_missing_program_is_one_command_away(demo, monkeypatch, tmp_path):
    monkeypatch.delenv("TRIMGUARD_OPA", raising=False)
    monkeypatch.setenv("PATH", "")
    monkeypatch.setenv("TRIMGUARD_TOOLS", str(tmp_path / "tools"))
    assert "trimguard --setup" in demo("--demo", code=1).err and not Path("trimguard-demo").exists()

    class Answer:
        def __enter__(self): return self
        def __exit__(self, *_): return False
        def read(self): return b"not the published file"
    monkeypatch.setattr(start.urllib.request, "urlopen", lambda *a, **k: Answer())
    assert "thrown away" in demo("--setup", code=1).err and not (tmp_path / "tools").exists()


def test_numbers():
    assert start.numbers("1, 4-6,#8,web,") == {"1", "4", "5", "6", "8", "web"}
