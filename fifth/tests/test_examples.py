"""The shell steps of the Google Cloud and Azure sample workflows, run for two weeks with stand-in tools."""
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
import test_azure
import test_gcp
import yaml
from conftest import azure_event, gcp_event

HERE = Path(__file__).parents[1]
VM = "Microsoft.Compute/virtualMachines/"
# Each stand-in serves files from $FAKE and keeps the state bucket in $FAKE/bucket.
GCLOUD = '''#!/bin/bash -e
case "$1 $2" in
  "storage rsync") from="${4/#gs:*/$FAKE/bucket}"; to="${5/#gs:*/$FAKE/bucket}"; mkdir -p "$to"; cp -r "$from/." "$to" ;;
  "logging read") cat "$FAKE/log.json" ;;
  "projects get-iam-policy") echo '{"bindings": [], "auditConfigs": []}' ;;
  "services list") echo '[{"name": "projects/1/services/compute.googleapis.com", "state": "ENABLED",
                           "config": {"name": "compute.googleapis.com"}}]' ;;
  "iam list-testable-permissions") echo '[{"name": "compute.instances.get", "customRolesSupportLevel": "SUPPORTED"}]' ;;
  *) echo "unknown: $*" >&2; exit 9 ;;
esac
'''
AZ = '''#!/bin/bash -e
case "$1 $2 $3" in
  "storage blob download-batch") mkdir -p "${@: -1}" "$FAKE/bucket"; cp -r "$FAKE/bucket/." "${@: -1}" ;;
  "storage blob upload-batch") cp -r "$SCRATCH/keep/." "$FAKE/bucket" ;;
  "monitor activity-log list") cat "$FAKE/log.json" ;;
  *) echo "unknown: $*" >&2; exit 9 ;;
esac
'''


def monday(name, folder, env):
    text = (HERE / f"examples/trimguard-{name}.yml").read_text()
    scratch = folder / "scratch"
    shutil.rmtree(scratch, ignore_errors=True)
    steps = [s for s in yaml.safe_load(text)["jobs"]["trim"]["steps"] if "run" in s and s["name"] != "Install"]
    for step in steps:
        # The plan and the pull request have their own tests; here --apply stands for a merge.
        run = re.sub(r'--open-pr "[^"]*" --base main', "--apply", step["run"]).replace(" --terraform-plan", "")
        run = re.sub(r"\$\{\{ vars\.(\w+) \}\}", lambda m: "shop-prod" if m[1] == "GCP_PROJECT" else m[1].lower(), run)
        done = subprocess.run(["bash", "-eo", "pipefail", "-c", run.replace("/tmp/tg", str(scratch))], cwd=folder,
                              env={**env, "SCRATCH": str(scratch)}, capture_output=True, text=True)
        assert not done.returncode, done.stdout + done.stderr


@pytest.mark.parametrize("name", ["gcp", "azure"])
def test_two_weeks(tmp_path, name):
    if not (shutil.which("opa") or os.environ.get("TRIMGUARD_OPA")):
        pytest.skip("needs the opa binary")
    tools, fake, infra = tmp_path / "bin", tmp_path / "fake", tmp_path / "infra"
    for d in (tools, fake, infra):
        d.mkdir()
    scripts = {"gcloud": GCLOUD, "az": AZ, "terraform": '#!/bin/bash\n[ "$2" = show ] && echo "{}" || true\n',
               "trimguard": f'#!/bin/bash\nPYTHONPATH="{HERE}" exec "{sys.executable}" -m trimguard "$@"\n'}
    for n, text in scripts.items():
        (tools / n).write_text(text)
        (tools / n).chmod(0o755)
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "FAKE": str(fake)}
    if name == "gcp":
        (infra / "main.tf").write_text(test_gcp.PROJECT + test_gcp.account("app", "roles/compute.admin"))
        log = [gcp_event("app", "compute.instances.start", day=d) for d in range(0, 121, 5)]
        late = gcp_event("app", "compute.instances.delete", day=125, granted=False)
        lost = '"compute.instances.delete"'
    else:
        (infra / "main.tf").write_text(test_azure.GROUP + test_azure.identity("app"))
        log = [azure_event("app", VM + "write", day=d) for d in range(0, 121, 5)]
        late, lost = azure_event("app", VM + "write", day=125), None
    (fake / "log.json").write_text(json.dumps(log))
    monday(name, tmp_path, env)
    after = (infra / "main.tf").read_text()
    assert "least_privilege" in after and (lost is None or lost not in after)
    assert list((fake / "bucket/reports").glob("*.json"))
    (fake / "log.json").write_text(json.dumps([late]))  # the older entries are gone; the history has them
    monday(name, tmp_path, env)
    final = (infra / "main.tf").read_text()
    if lost:
        assert lost in final and len(final.splitlines()) == len(after.splitlines()) + 1
    else:
        assert final == after


@pytest.mark.usefixtures("shop")
def test_the_pull_request_job_turns_red_and_says_why(tmp_path):
    from conftest import allow, role
    steps = yaml.safe_load((HERE / "examples/trimguard-guard.yml").read_text())["jobs"]["guard"]["steps"]
    script = next(s["run"] for s in steps if s.get("name") == "Compare").replace("/tmp/tg", str(tmp_path / "tg"))
    repo, tools = tmp_path / "repo", tmp_path / "bin"
    (repo / "infra").mkdir(parents=True)
    tools.mkdir()
    (tools / "trimguard").write_text(f'#!/bin/sh\nexec "{sys.executable}" -m trimguard "$@"\n')
    (tools / "trimguard").chmod(0o755)
    env = {**os.environ, "PATH": f"{tools}:{os.environ['PATH']}", "BASE": "main", "PYTHONPATH": str(HERE),
           "GITHUB_STEP_SUMMARY": str(tmp_path / "summary.md")}

    def save(text):
        (repo / "infra/main.tf").write_text(text)
        for a in (["add", "."], ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-qm", "x"]):
            subprocess.run(["git", *a], cwd=repo, check=True)
    subprocess.run(["git", "init", "-qb", "main"], cwd=repo, check=True)
    save(role(allow("s3:GetObject")))
    subprocess.run(["git", "checkout", "-qb", "work"], cwd=repo, check=True)
    for actions, code, says in (("*", 3, "every action"), ("s3:GetObject", 0, "grants nothing new")):
        save(role(allow(actions)) + f"# {actions}\n")
        done = subprocess.run(["bash", "-e", "-c", script], cwd=repo, env=env, capture_output=True, text=True)
        assert done.returncode == code, done.stderr
        assert says in (tmp_path / "summary.md").read_text()
