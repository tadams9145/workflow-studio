"""Real SQLite Studio instances with synthetic local sessions or signed application tokens."""

import secrets
from contextlib import ExitStack
from inspect import signature
from io import BytesIO
from pathlib import Path
from time import monotonic

import workflow_studio_server
from fastapi.testclient import TestClient
from workflow_studio_sdk import Client, ReleaseContract, WorkflowBundle
from workflow_studio_sdk.consumer_lock import check_consumer_lock, load_consumer_lock
from workflow_studio_sdk.person_sign_in import PersonTransport
from workflow_studio_server import demo_identities, governance, hosted, versions
from workflow_studio_server.api import create_app
from workflow_studio_server.entra_token import parse_key_set
from workflow_studio_server.pricing_v2 import real
from workflow_studio_server.row_auth import disposable_store_key
from workflow_studio_server.runtime import Studio
from workflow_studio_server.worker import Writer

from .checks import canonical

TEAM = "lab"
PUBLIC = "https://studio.example.test"
LOCAL = "http://127.0.0.1:8788"
PRICING = "/api/pricing-review/v2"
REQUESTS = f"{PRICING}/requests"


def ok(response):
    assert response.is_success, response.status_code
    return response.json()


def post_bundle(client, bundle):
    if bundle["version"] == 2:
        return client.post("/api/logic/import", json={"document": bundle})
    return client.post("/api/imports", json={"document": canonical(bundle)})


def new_identity(bundle, flow):
    """Rebuild the digest after changing only the destination workflow ID."""
    content = bundle.content
    return WorkflowBundle.build(
        content.workflow.model_copy(update={"id": flow}),
        content.operations,
        content.tests,
        certified_type=content.certified_type,
        cases=content.cases,
    )


def refused_edit(client, flow, owner):
    path = f"/api/workflows/{flow}"
    draft = ok(client.get(path))
    assert draft["spec"]["id"] == flow and draft["authoring_surface"] == owner
    spec = {**draft["spec"], "name": "Synthetic edit in a different editor"}
    save = f"/api/logic/workflows/{flow}" if spec["schema_version"] == 4 else path
    edit = client.put(save, json={"spec": spec, "revision": draft["revision"]})
    assert edit.status_code == 409 and edit.json()["code"] == "authoring_surface_mismatch"
    return draft


class Lab:
    """An isolated workspace per matrix cell. A restart retains only the database and keys."""

    def __init__(self, directory, cell):
        self.directory = directory
        self.cell = cell
        self.stack = ExitStack()
        self.key = disposable_store_key()
        self.application = cell.profile == "application"
        self.origin = PUBLIC if self.application else LOCAL
        self.ids = {name: name for name in demo_identities.PERMISSIONS}
        self.ids["other"] = "developer"
        self.codes = {name: secrets.token_urlsafe(32) for name in self.ids}
        if self.application:
            from studio_tests import entra_fixtures as fx

            self.ids = {
                "analyst": fx.ANALYST,
                "developer": fx.NOBODY,
                "release-owner": fx.OWNER,
                "reviewer": fx.REVIEWER,
                "requester": fx.CALLER_APP,
                "other": fx.SMOKE_APP,
            }
            self.codes = {
                name: fx.person(
                    oid,
                    name.title().replace("-", ""),
                    azp=fx.CALLER_APP if name == "developer" else fx.API,
                )
                if name not in ("requester", "other")
                else fx.application(oid, "WorkflowCaller")
                for name, oid in self.ids.items()
            }
            self.config = hosted.load_config(
                {
                    "STUDIO_SIGN_IN_MODE": "entra-token",
                    "STUDIO_LISTEN_HOST": "127.0.0.1",
                    "STUDIO_PORT": "8000",
                    "STUDIO_PUBLIC_BASE_URL": PUBLIC,
                    "STUDIO_ENTRA_TENANT_ID": fx.TENANT,
                    "STUDIO_ENTRA_API_AUDIENCE": fx.API,
                    "STUDIO_ENTRA_API_SCOPE": fx.SCOPE,
                    "STUDIO_ENTRA_SPA_CLIENT_ID": fx.API,
                }
            )
            self.keys = parse_key_set(fx.key_set(fx.key_pair()))

    def __enter__(self):
        try:
            self.start()
            if self.application:
                self.register()
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *exc):
        self.stack.close()

    def start(self):
        self.service = Studio(
            self.directory / "studio.sqlite",
            key_provider=self.key,
            fixtures=not self.application,
        )
        self.stack.callback(self.service.close)
        if self.application:
            self.app = hosted.create_hosted_app(
                self.config,
                self.service,
                ui_directory=Path(workflow_studio_server.__file__).parent / "ui",
                worker=False,
                signing_keys=lambda: self.keys,
                attachment_broker=real.attachment_broker(real.mock_source()),
            )
        else:
            demo_identities.seed_demo(self.service, TEAM)
            self.app = create_app(
                self.service,
                fixture_access={
                    self.codes[name]: (TEAM, subject) for name, subject in self.ids.items()
                },
            )
        self.clients = {}
        self.http = self.stack.enter_context(TestClient(self.app, base_url=self.origin))
        self.writer = Writer(self.service)
        self.stack.callback(self.writer.release)

    def restart(self):
        self.stack.close()
        self.start()

    def work(self):
        # A generic step may go idle while a pricing job is still in flight. Wait for the
        # installed writer to finish and reap that job, without issuing any HTTP traffic.
        slot = getattr(self.writer, "pricing", None)
        deadline = monotonic() + 15
        for _ in range(30):
            if slot is not None:
                self.writer.wake.clear()
            if self.writer.step():
                continue
            if slot is None or slot.available(monotonic()):
                return
            remaining = deadline - monotonic()
            if remaining <= 0:
                break
            self.writer.wake.wait(min(remaining, 0.5))
        raise AssertionError("worker_budget")

    def as_role(self, role):
        if role not in self.clients:
            client = TestClient(self.app, base_url=self.origin)
            self.stack.callback(client.close)
            if role == "analyst":
                client.headers["x-studio-authoring-surface"] = "canvas"
            if self.application:
                client.headers["Authorization"] = f"Bearer {self.codes[role]}"
            else:
                # The loopback page issues an anonymous canvas session before sign-in.
                # Older packages lack the surface argument. Their missing ownership is
                # reported independently so the application route is exercised as well.
                mint = self.app.state.sessions.mint
                if role == "analyst" and "surface" in signature(mint).parameters:
                    token, _ = mint(surface="canvas")
                    client.cookies.set("studio_session", token, domain="127.0.0.1")
                client.headers["x-studio-csrf"] = ok(client.get("/api/session"))["csrf"]
                signed = ok(
                    client.post("/api/session/identity", json={"access_code": self.codes[role]})
                )
                client.headers["x-studio-csrf"] = signed["csrf"]
            self.clients[role] = client
        return self.clients[role]

    def verified_authors(self):
        def surface(flow):
            draft = self.service.get("draft", flow, TEAM, required=False)
            return draft.get("authoring_surface") if draft else None

        return surface("q01-analyst") == "canvas" and (
            not self.cell.pricing or surface("q01-developer") == "python"
        )

    def cross_surface_refusals(self):
        """Use valid edits and complete bundles so an unrelated denial cannot pass."""
        refusals = []
        targets = [("q01-analyst", "developer", "python", "canvas")]
        if self.cell.pricing:
            targets.append(("q01-developer", "analyst", "canvas", "python"))
        for flow, role, editor, owner in targets:
            client = self.as_role(role)
            path = f"/api/workflows/{flow}"
            draft = refused_edit(client, flow, owner)
            refusals.append(f"{editor}-edit")
            bundle = ok(client.get(f"{path}/bundle"))
            assert bundle["content"]["workflow"]["id"] == flow
            imported = post_bundle(client, bundle)
            assert imported.status_code == 409 and imported.json()["code"] == "workflow_exists"
            refusals.append(f"{editor}-import")
            assert ok(client.get(path)) == draft
            if flow == "q01-analyst":
                self.fresh_imports(bundle)
                assert ok(client.get(path)) == draft
        return refusals

    def fresh_imports(self, document):
        """Import from Builder into Python and back, under two unused IDs."""
        source = WorkflowBundle.model_validate(document)
        python_id, canvas_id = "q01-import-python", "q01-import-canvas"
        for flow in (python_id, canvas_id):
            assert self.service.get("draft", flow, TEAM, required=False) is None
        with self.developer() as developer:
            python = developer.import_bundle(new_identity(source, python_id))
            bundle = new_identity(developer.export_bundle(python_id), canvas_id)
        response = post_bundle(self.as_role("analyst"), bundle.model_dump(mode="json"))
        assert response.status_code == 201
        for flow, imported, editor, role, other in (
            (python_id, python, "python", "developer", "analyst"),
            (canvas_id, ok(response), "canvas", "analyst", "developer"),
        ):
            assert imported["revision"] == 1 and imported["authoring_surface"] == editor
            assert imported["spec"] == {**document["content"]["workflow"], "id": flow}
            assert self.service.get("draft", flow, TEAM) == imported
            assert refused_edit(self.as_role(other), flow, editor) == imported
            assert self.service.get("draft", flow, TEAM) == imported
            assert self.service.get("draft_governance", flow, TEAM) == {
                "authors": [self.ids[role]],
                "revision": 1,
            }

    def register(self):
        owner = self.as_role("release-owner")
        for record in ok(owner.get("/api/catalog")):
            if record["status"] == "draft":
                ok(owner.post(f"/api/operations/{record['operation']['id']}/approve"))
        for rule in ok(owner.get("/api/logic/approvals")):
            if rule["status"] != "approved":
                ok(
                    owner.post(
                        f"/api/logic/definitions/{rule['logic_id']}/versions/{rule['version']}/approval",
                        json={"digest": rule["digest"]},
                    )
                )
        for role in ("requester", "other"):
            ok(
                owner.put(
                    f"/api/access/applications/{self.ids[role]}",
                    json={"display_name": f"Synthetic {role}", "workflow_ids": ["q01-analyst"]},
                )
            )
        if self.cell.pricing:
            for role in ("requester", "other", "reviewer"):
                ok(
                    owner.put(
                        f"/api/access/scope-grants/pricing-review/{self.ids[role]}",
                        json={"values": ["SYN-MERCURY"]},
                    )
                )

    def activate(self, release, panel, role):
        owner = self.as_role("release-owner")
        path = f"/api/releases/{release['id']}"
        results = panel["run"]["results"]
        assert panel["ready"] and len(panel["cases"]) == len(results) >= 3
        assert all(row["passed"] and not row["failures"] for row in results)
        assert {row["actual_outcome"] for row in results} == {"approved", "returned"}
        assert panel["confirmation"]["confirmed_by"] == self.ids[role]
        assert self.as_role(role).post(f"{path}/activate").status_code == 403
        assert owner.get(f"{path}/integration").status_code == 409
        evidence = ok(owner.get(f"{path}/evidence"))
        assert evidence["release_digest"] == release["digest"]
        for part in ("cases", "run", "confirmation", "summary"):
            assert canonical(evidence[part]) == canonical(panel[part])
        ok(owner.post(f"{path}/activate"))
        state = governance.state(self.service, TEAM, release["id"])
        assert state["status"] == "active" and state["changed_by"] == self.ids["release-owner"]
        assert state["authors"] == [self.ids[role]] and state["publisher"] == self.ids[role]
        replay = versions.activation_cases(self.service, TEAM, release["id"])
        assert replay["release_digest"] == release["digest"] and replay["rerun"]
        assert replay["ran_by"] == self.ids["release-owner"]
        assert replay["total"] == replay["passed"] == len(results)
        assert ok(owner.get(f"{path}/evidence")) == evidence
        return {**release, "cases": len(results), "evidence": evidence}

    def examples(self, cases):
        if not self.cell.pricing:
            return cases
        # Choose the analyst's panel before executing it. The document discrepancy needs
        # extraction. None of the original fixtures or their expected answers are changed.
        names = ["eligible-standard", "below-minimum-senior", "open-change-returned"]
        if "extract" in self.cell.optional:
            names.append("document-price-differs")
        by_name = {case["name"]: case for case in cases}
        return [by_name[name] for name in names]

    def analyst_release(self):
        author = self.as_role("analyst")
        cell = self.cell
        draft = ok(
            author.post(
                f"/api/workflow-types/{cell.kind}/workflows",
                params={"version": cell.version},
                json={"id": "q01-analyst", "name": "Synthetic review", "optional": cell.optional},
            )
        )
        return self.qualify_analyst(draft)

    def successor(self):
        author = self.as_role("analyst")
        before = ok(author.get("/api/workflows/q01-analyst"))
        draft = ok(
            author.put(
                "/api/logic/workflows/q01-analyst",
                json={
                    "revision": before["revision"],
                    "spec": {**before["spec"], "name": "Synthetic successor"},
                },
            )
        )
        return self.qualify_analyst(draft)

    def qualify_analyst(self, draft):
        author = self.as_role("analyst")
        revision = draft["revision"]
        path = "/api/workflows/q01-analyst"
        examples = ok(author.get(f"{path}/cases", params={"revision": revision}))["cases"]
        checked = ok(
            author.post(
                f"{path}/cases/test", json={"revision": revision, "cases": self.examples(examples)}
            )
        )
        confirmed = ok(
            author.post(
                f"{path}/cases/confirm",
                json={
                    "revision": revision,
                    "results_digest": checked["run"]["results_digest"],
                    "summary_digest": checked["summary"]["digest"],
                },
            )
        )
        release = ok(author.post(f"{path}/publish", json={"revision": revision}))
        return self.activate(release, confirmed, "analyst")

    def developer(self):
        if not self.application:
            return Client(self.as_role("developer"))
        transport = PersonTransport(PUBLIC, self.codes["developer"])
        self.stack.callback(transport.close)

        # Leave person-mode request and session validation intact. Only replace urllib I/O.
        def send(request, *, timeout):
            assert request.full_url.startswith(PUBLIC + "/api/") and timeout > 0
            response = self.http.request(
                request.method,
                request.full_url,
                content=request.data,
                headers=dict(request.header_items()),
                follow_redirects=False,
            )
            stream = BytesIO(response.content)
            stream.code = response.status_code
            return stream

        transport._http.open = send
        return Client(transport)

    def equivalent(self, release):
        flow = "q01-developer"
        with self.developer() as developer:
            draft = developer.create_from_type(
                self.cell.kind,
                flow,
                "Synthetic review",
                version=self.cell.version,
                optional=list(self.cell.optional),
            )
            rev = draft["revision"]
            panel = developer.read_cases(flow, rev)
            tested = developer.run_cases(flow, rev, self.examples(panel.cases))
            confirmed = developer.confirm_cases(flow, tested)
            other = self.activate(
                developer.submit_for_activation(flow, rev),
                confirmed.model_dump(mode="json"),
                "developer",
            )
            assert release["id"] != other["id"] and release["digest"] != other["digest"]
            assert release["workflow_id"] != other["workflow_id"]
            evidence = developer.read_release_evidence(other["id"])
            assert evidence.release_digest == other["digest"]
            # Keep both identities intact. Compare the actual results, schema and definition
            # independently of who published, where it was stored or when the cases ran.
            for part in ("cases", "summary"):
                assert canonical(other["evidence"][part]) == canonical(release["evidence"][part])
            keys = ("name", "action", "expected", "observed", "actual_outcome", "status", "steps")

            def behavior(item):
                return [{k: row[k] for k in keys} for row in item["evidence"]["run"]["results"]]

            assert behavior(release) == behavior(other)

            def spec(item):
                model = developer.get_release_contract(item["id"]).release.material.spec
                assert model.id == item["workflow_id"]
                return model.model_dump(mode="json", exclude={"id"})

            assert spec(release) == spec(other)
            return other["digest"]

    def author(self):
        release = self.analyst_release()
        if self.cell.pricing:
            release["equivalent_digest"] = self.equivalent(release)
        return release

    def export(self, release, cell):
        project = ok(
            self.as_role("analyst").get(
                f"/api/releases/{release['id']}/integration",
                params={"language": cell.language, "profile": cell.profile},
            )
        )
        files = project["files"]
        lock = load_consumer_lock(files["consumer-lock.json"])
        contract = ReleaseContract.load(files["release-contract.json"])
        assert lock == project["manifest"]
        check_consumer_lock(lock, contract, generator_version=workflow_studio_server.__version__)
        assert lock["release_id"] == release["id"] and lock["release_digest"] == release["digest"]
        pin = contract.release.material.spec.certified_type
        assert (pin.id, pin.version) == (cell.kind, cell.version)
        assert all(code not in text for text in files.values() for code in self.codes.values())
        return project
