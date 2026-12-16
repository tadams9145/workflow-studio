"""Exchange HTTP requests with real installed consumers, without listening on a port."""

import json
import os
import re
import shutil
import subprocess
from contextlib import nullcontext
from pathlib import Path
from threading import Timer
from unittest.mock import patch

from fastapi import BackgroundTasks

from .checks import canonical, check_effects, check_recovery, query
from .studio import REQUESTS

KIT = Path(__file__).resolve().parent
PYTHON = Path.cwd() / "consumer/bin/python"
GENERIC = "/api/submissions"


async def stopped_after_ack(_):
    """Simulate a server stopping before any post-response callback can do work."""


class Consumer:
    def __init__(self, lab, project, release):
        self.lab = lab
        self.release = release
        self.cell = lab.cell
        self.project = lab.directory / "project"
        self.project.mkdir()
        for name, text in project["files"].items():
            assert Path(name).name == name and name not in ("", ".", "..")
            with (self.project / name).open("x") as f:
                f.write(text)
        if self.cell.language == "python":
            self.command = [str(PYTHON), "-I", str(KIT / "consumer.py")]
        else:
            path = self.project / "consumer.mjs"
            assert not path.exists()
            shutil.copyfile(KIT / "consumer.mjs", path)
            self.command = ["node", "consumer.mjs"]
        self.posts = []
        self.calls = []
        # Older exports do not have this CLI option. Still exercise their actual route.
        worker = "worker.py" if self.cell.language == "python" else "worker.mjs"
        self.caller_option = "--caller" in project["files"][worker]
        self.submission = REQUESTS if self.cell.pricing else GENERIC

    def check_types(self):
        if self.cell.language == "python":
            assert self.invoke("types", "q01-types", {})["checked"]
        else:
            shutil.copyfile(KIT / "projection.mts", self.project / "projection.mts")
            subprocess.run(
                [
                    os.environ["Q01_TSC"],
                    "--strict",
                    "--noEmit",
                    "--target",
                    "es2022",
                    "--module",
                    "nodenext",
                    "projection.mts",
                ],
                cwd=self.project,
                check=True,
                timeout=30,
                capture_output=True,
            )

    def invoke(self, action, key, inputs, *, fault=None):
        self.db = self.project / f"{key}.sqlite"
        self.fault = fault
        self.injected = False
        self.lookup = None
        self.key = key
        self.inputs = inputs
        args = ["--origin", self.lab.origin, "--database", self.db.name]
        if self.lab.application:
            args.append("--application")
            if self.caller_option:
                args.extend(["--caller", "q01-application"])
        args.extend([action, "--key", key])
        if action == "submit":
            (self.project / "request.json").write_text(canonical(inputs))
            args.extend(["--input", "request.json"])
        config = {
            "code": self.lab.codes["requester"],
            "action": action,
            "args": args,
            "key": key,
            "origin": self.lab.origin,
            "application": self.lab.application,
            "inputs": inputs,
        }
        answer = None
        with subprocess.Popen(
            self.command,
            cwd=self.project,
            text=True,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
        ) as child:
            timer = Timer(30, child.kill)
            timer.start()
            try:
                message = config
                for _ in range(50):
                    child.stdin.write(canonical(message) + "\n")
                    child.stdin.flush()
                    line = child.stdout.readline(2**21)
                    if not line:
                        break
                    event = json.loads(line)
                    if "result" in event:
                        answer = event["result"]
                        break
                    message = self.exchange(event)
                else:
                    raise AssertionError("request_budget")
                status = child.wait(timeout=5)
            finally:
                timer.cancel()
                timer.join()
                if child.poll() is None:
                    child.kill()
                    child.wait(timeout=5)
        if fault:
            assert self.injected
        assert status == 0 and isinstance(answer, dict)
        if fault in ("malformed", "wrong-digest"):
            code = "invalid_response" if fault == "malformed" else "packet_digest_mismatch"
            assert answer == {"error": code, "outcome": "read_only"}
        return answer

    def recover_pending(self, key, inputs):
        """Recover the caller's exact pending reference before a run has been created."""
        offset = len(self.calls)
        answer = self.invoke("recover", key, inputs)
        assert ("GET", f"{self.submission}/by-key/{key}", 200) in self.calls[offset:]
        assert len(self.posts) == 1
        reference = self.ack["reference"]
        assert self.lookup == {
            "state": "being_admitted",
            "request_id": inputs["request_id"],
            "reference": reference,
            "workflow_id": self.release["workflow_id"],
            "release_id": self.release["id"],
            "release_digest": self.release["digest"],
        }
        assert answer["state"] == "being_admitted" and answer["request_key"] == key
        assert answer["reference"] == reference and answer.get("run_id") is None
        assert answer["effect_recorded"] is False
        check_recovery(self.db, key, None, reference)
        check_effects(self.db, None, None)

    def exchange(self, event):
        lab = self.lab
        assert self.fault != "lost" or not self.injected
        path, method = event["path"], event["method"]
        assert path.startswith("/api/") and method in ("GET", "POST")
        submitting = method == "POST" and path != "/api/session/identity"
        headers = {name.lower(): value for name, value in event["headers"].items()}
        if lab.application:
            assert headers.get("authorization") == f"Bearer {lab.codes['requester']}"
            assert "cookie" not in headers
        else:
            assert "authorization" not in headers
        if submitting:
            intent = query(
                self.db,
                "SELECT release_id, release_digest, inputs FROM intents WHERE request_key=?",
                (self.key,),
            )
            assert len(intent) == 1
            assert intent[0][:2] == (self.release["id"], self.release["digest"])
            assert canonical(json.loads(intent[0][2])) == canonical(self.inputs)
        # TestClient keeps cookies by default. The caller must supply its own every time.
        lab.http.cookies.clear()
        drop = self.fault == "lost" and submitting
        with (
            patch.object(BackgroundTasks, "__call__", stopped_after_ack) if drop else nullcontext()
        ):
            response = lab.http.request(
                method, path, content=event.get("body"), headers=headers, follow_redirects=False
            )
        self.calls.append((method, path, response.status_code))
        if method == "GET" and path == f"{self.submission}/by-key/{self.key}":
            self.lookup = response.json()
        if submitting and not self.cell.pricing and response.status_code == 202 and not drop:
            lab.work()
        if submitting:
            self.posts.append((path, response.status_code))
            assert path == self.submission and response.status_code == 202
            expected = {"release_id": self.release["id"]}
            if self.cell.pricing:
                expected.update(
                    workflow_id=self.release["workflow_id"], key=self.key, **self.inputs
                )
            else:
                expected.update(inputs=self.inputs, idempotency_key=self.key)
            assert canonical(json.loads(event["body"])) == canonical(expected)
            self.ack = response.json()
            if self.cell.pricing:
                assert self.ack["state"] == "being_admitted"
                assert re.fullmatch(r"adm-[0-9a-f]{32}", self.ack["reference"])
            if drop:
                assert not self.injected
                self.injected = True
                return {"timeout": True}
        text = response.text
        if self.fault == "malformed" and "/result?" in path:
            assert response.status_code == 200
            text = canonical(
                {
                    **response.json(),
                    "findings": [
                        {
                            "rule_version": "pricing-v2-guidelines@1/price.below-minimum",
                            "label": "source",
                            "extra": True,
                        }
                    ],
                }
            )
            self.injected = True
        if self.fault == "wrong-digest" and "/result?" in path:
            assert response.status_code == 200
            text = canonical({**response.json(), "packet_digest": "0" * 64})
            self.injected = True
        return {
            "status": response.status_code,
            "text": text,
            "headers": response.headers.multi_items(),
        }
