"""A proven cause in one file, checked by somebody who has nothing else."""
import json
import zipfile

import pytest

from faultline import Settings, Store, bundle, diagnose, isolation, record
from faultline.cli import main
from tests.test_program import desk, program, scripted  # noqa: F401
from tests.toy import Walker, harness

needs_linux = pytest.mark.skipif(bool(isolation.missing()), reason="this machine cannot keep programs apart")


def proven(agent, task="Add the prices.", model=None):
    model = model or scripted(0.6)
    for seed in range(20):
        run = record(agent, task, model, seed=seed)
        if not run.passed:
            found = diagnose(agent, run, model, Settings(workers=8))
            if found.confirmed:
                return run, found, model
    raise AssertionError("nothing proven")


@needs_linux
def test_a_failure_travels_with_everything_it_needs(desk, tmp_path, capsys):
    agent = program(desk)
    agent_file = desk / "agent.py"  # so that it does not depend on this checkout
    agent_file.write_text(open(agent.command[1]).read())
    agent.command[1] = "agent.py"
    run, found, model = proven(agent)
    path = tmp_path / "failure.zip"
    assert bundle.write(path, run, found, agent) == {}
    for name in list(desk.iterdir()):
        name.unlink()  # the receiver has none of this
    result = bundle.verify(path)
    assert result["holds"] and result["fails_again"] and result["passes_with_fix"] and result["step"] == 3
    assert bundle.verify(path, model=model)["measured"]["confirmed"]
    assert main(["verify", str(path)]) == 0
    assert "The claim holds." in capsys.readouterr().out
    with zipfile.ZipFile(path) as box:
        assert {"README.md", "bundle.json", "packages.txt", "files/agent.py", "files/a.txt"} <= set(box.namelist())
        assert "faultline verify failure.zip" in box.read("README.md").decode()

    # A bundle that claims something else is found out.
    with zipfile.ZipFile(path) as box, zipfile.ZipFile(tmp_path / "false.zip", "w") as out:
        for name in box.namelist():
            data = box.read(name)
            out.writestr(name, b"30\n" if name == "files/b.txt" else data)
    changed = bundle.verify(tmp_path / "false.zip")
    assert not changed["holds"] and changed["problem"]


@needs_linux
def test_private_data_is_not_bundled_by_accident(desk, tmp_path):
    (desk / "notes.txt").write_text("ask asha@example.com\n")
    run, found, _ = proven(program(desk))
    with pytest.raises(bundle.Leaks, match="1 x email"):
        bundle.write(tmp_path / "x.zip", run, found, program(desk))
    assert not (tmp_path / "x.zip").exists()
    assert bundle.write(tmp_path / "x.zip", run, found, program(desk), private=True) == {"email": 1}


def test_an_agent_in_python_is_named_by_the_receiver(tmp_path, capsys):
    model = Walker()
    run = record(harness, {"length": 6}, Walker(at={2: 1.0}))
    found = diagnose(harness, run, model)
    store = Store(tmp_path / "x.db")
    store.add(run)
    store.save_diagnosis(found)
    path = str(tmp_path / "x.zip")
    args = ["--harness", "tests.toy:harness"]
    assert main(["bundle", run.id, "--db", store.path, "--out", path, *args]) == 0
    capsys.readouterr()
    assert main(["verify", path, "--json", *args]) == 0
    assert json.loads(capsys.readouterr().out)["holds"] is True
    with pytest.raises(ValueError, match="give it with --harness"):
        bundle.verify(path)
    with pytest.raises(SystemExit, match="no proven cause"):
        main(["bundle", "nothing", "--db", store.path, *args])


def test_a_bundle_cannot_write_elsewhere(tmp_path):
    with zipfile.ZipFile(tmp_path / "bad.zip", "w") as box:
        box.writestr("../../outside.txt", "x")
    with pytest.raises(ValueError, match="outside its own folder"):
        bundle.verify(tmp_path / "bad.zip")
    assert not (tmp_path.parent / "outside.txt").exists()
