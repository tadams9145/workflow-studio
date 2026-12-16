"""Run one generated Python command. Replace only the socket boundary with pipe I/O."""

import contextlib
import http.client
import io
import json
import runpy
import sys
from pathlib import Path
from typing import get_args, get_origin, get_type_hints
from unittest.mock import patch

from workflow_studio_sdk import Client, StudioRequestError, transports


def check_types():
    from workflow import WorkflowInput, WorkflowOutput

    assert WorkflowInput.__required_keys__ == {"request_id"}
    assert get_type_hints(WorkflowInput) == {"request_id": str}
    fields = get_type_hints(WorkflowOutput)
    assert (
        set(fields)
        == WorkflowOutput.__required_keys__
        == {"request_id", "resubmission", "route", "approval_level", "findings", "packet_digest"}
    )
    assert fields["request_id"] is str and fields["resubmission"] is int
    assert fields["packet_digest"] is str and get_origin(fields["findings"]) is list
    assert set(get_args(fields["route"])) == {
        "standard-review",
        "senior-review",
        "return-to-preparer",
    }
    assert set(get_args(fields["approval_level"])) == {"standard", "senior"}
    (finding,) = get_args(fields["findings"])
    nested = get_type_hints(finding)
    assert finding.__required_keys__ == set(nested) == {"rule_version", "label"}
    assert nested["rule_version"] is str and set(get_args(nested["label"])) == {
        "source",
        "AI-assisted",
    }
    return {"checked": True}


class Connection:
    sock = None

    def __init__(self, host, port, **_):
        assert host in ("studio.example.test", "127.0.0.1")

    def connect(self):
        pass

    def close(self):
        pass

    def request(self, method, path, *, body, headers):
        print(
            json.dumps(
                {
                    "method": method,
                    "path": path,
                    "headers": headers,
                    "body": body.decode() if body else None,
                }
            ),
            file=sys.__stdout__,
            flush=True,
        )

    def getresponse(self):
        response = json.loads(sys.__stdin__.readline())
        if response.get("timeout"):
            raise TimeoutError("Synthetic loss after commit")
        data = io.BytesIO(response["text"].encode())
        data.status = response["status"]
        data.getheaders = lambda: response["headers"]
        return data


def run(config):
    from workflow import bind

    if config["action"] == "types":
        return check_types()
    code, origin = config["code"], config["origin"]
    if config["action"] in ("public", "eligibility"):
        app = config["application"]
        with Client.application(origin, lambda: code) if app else Client.loopback(origin) as client:
            if not app:
                client.sign_in_fixture(code)
            workflow = bind(client)
            answer = workflow.check_release()
            if config["action"] == "eligibility":
                return {"eligibility": answer}
            request_id = config["inputs"]["request_id"]
            recovered = workflow.recover(config["key"], request_id)
            assert recovered is not None
            reopened = workflow.reopen(recovered.reference, request_id)
            return {
                "eligibility": answer,
                "reference": recovered.reference,
                "status": reopened.status(),
                "result": reopened.result(),
            }
    # Exercise the CLI, including the profile choice and its own Store open/close.
    sys.argv = ["worker.py", *config["args"]]
    sys.stdin = io.StringIO(code + "\n")
    if config["action"] == "consume":
        # Invoke the same CLI entry point and inspect its typed refusal before the
        # top-level error printer maps both SDK errors and local crashes to exit 1.
        from worker import main

        try:
            return main()
        except StudioRequestError as error:
            return {"error": error.code, "outcome": error.outcome}
    with contextlib.redirect_stdout(io.StringIO()) as output:
        runpy.run_path("worker.py", run_name="__main__")
    return json.loads(output.getvalue())


if __name__ == "__main__":
    assert Path(transports.__file__).is_relative_to(sys.prefix)
    sys.path.insert(0, str(Path.cwd()))
    with (
        patch.object(transports, "_LoopbackConnection", Connection),
        patch.object(http.client, "HTTPSConnection", Connection),
    ):
        print(json.dumps({"result": run(json.loads(sys.stdin.readline()))}), flush=True)
