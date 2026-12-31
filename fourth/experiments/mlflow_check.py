"""Run the registry link and the lineage file against the real tools:

    pip install mlflow-skinny sqlalchemy alembic openlineage-python jsonschema
    python experiments/mlflow_check.py

It prints what happened and fails if anything is not as docs/CONNECT.md says.
"""

import json
import os
import sys
import tempfile
import threading
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

os.environ.setdefault("MLFLOW_DISABLE_TELEMETRY", "true")
import mlflow  # noqa: E402
from mlflow import MlflowClient  # noqa: E402

from consenttrace import lineage  # noqa: E402
from consenttrace.client import ConsentCheck  # noqa: E402
from consenttrace.mlflow_link import RegistryLink  # noqa: E402
from consenttrace.scenario import Run  # noqa: E402
from consenttrace.server import make_server  # noqa: E402

SPEC = "https://raw.githubusercontent.com/OpenLineage/OpenLineage/main/spec/OpenLineage.json"


def registry(folder, run, url):
    client = MlflowClient(tracking_uri=f"sqlite:///{folder}/mlflow.db")
    check = ConsentCheck(url, run.connect_system("trainer", trains=True)["key"])
    ids = [c for c in run.providers[0].consent_ids(True) if run.manager.history(c)[-1]["permission"]["maxUses"] is None][:80]
    file = Path(folder) / "risk.bin"
    file.write_bytes(b"weights")
    client.create_registered_model("risk")
    link = RegistryLink(check, client)

    def add():
        version = client.create_model_version("risk", source=file.as_uri(), run_id=None)
        link.attach("risk", version.version, check.register("risk", check.clear(ids)[1], file))
        client.set_registered_model_alias("risk", "champion", version.version)
        return version.version

    first = add()
    assert link.sync() == {f"risk/{first}": "current"}
    assert client.get_model_version_by_alias("risk", "champion").version == first
    run.withdraw([ids.pop(0)])
    assert link.sync() == {f"risk/{first}": "stop"}
    try:
        client.get_model_version_by_alias("risk", "champion")
        raise SystemExit("the alias still points to the model")
    except mlflow.exceptions.MlflowException as error:
        print("after a withdrawal, models:/risk@champion answers:", str(error).splitlines()[0])
    print("tags:", {k: v for k, v in client.get_model_version("risk", first).tags.items() if "checked" not in k})
    client.get_model_version("risk", first)
    print("by its number the version can still be read, as documented")
    second = add()
    assert link.sync() == {f"risk/{first}": "stop", f"risk/{second}": "current"}
    print("trained again and attached: the alias points to version", client.get_model_version_by_alias("risk", "champion").version)


def catalogue(run):
    import jsonschema
    from openlineage.client.event_v2 import RunEvent
    with urllib.request.urlopen(SPEC) as reply:
        spec = json.loads(reply.read())
    found = lineage.events(run)
    rules = jsonschema.Draft202012Validator({"$ref": "#/$defs/RunEvent", "$defs": spec["$defs"]},
                                            format_checker=jsonschema.FormatChecker())
    for event in found:
        rules.validate(event)
    print(f"{len(found)} events fit {spec['$id']} ({RunEvent.__module__} is installed)")


def main():
    print("mlflow", mlflow.__version__)
    with tempfile.TemporaryDirectory() as folder:
        run = Run(folder, "health")
        run.set_up(600, {"training": {"shards": 2, "rounds": 6}, "privacy": {"epsilonCap": 6.0}})
        run.coordinator.train()
        run.coordinator.synthesise()
        run.coordinator.release()
        server, url = make_server({"health": run}, 0)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        try:
            registry(folder, run, url.split("/#")[0])
            catalogue(run)
        finally:
            server.shutdown()
            server.server_close()
            run.close()


if __name__ == "__main__":
    main()
