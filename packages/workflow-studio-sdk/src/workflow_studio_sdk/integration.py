"""Export a worker project from an immutable release."""

import json
from importlib.resources import files
from pathlib import Path

from .codegen import TypeLanguage, _client_source
from .release_contract import ReleaseContract
from .result_examples import result_examples

_TEMPLATES = {
    "python": {
        "worker.py": "worker.py.txt",
        "store.py": "store.py.txt",
        "events.py": "events.py.txt",
        "test_worker.py": "test_worker.py.txt",
        "requirements.txt": "requirements.txt",
        "BACKEND.md": "BACKEND.md",
    },
    "typescript": {
        "worker.mjs": "worker.mjs",
        "store.mjs": "store.mjs",
        "events.mjs": "events.mjs",
        "worker.test.mjs": "worker.test.mjs",
        "check-release.mjs": "check-release.mjs",
        "package.json": "package.json",
        "BACKEND.md": "BACKEND.md",
    },
}
# The pricing review refuses a stale source, so its Python project makes each request fresh.
_PRICING_WORKFLOW_ID = "finance-acr-demo-v1"


def _pretty_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=True, indent=2, sort_keys=True, allow_nan=False) + "\n"


def generate_integration_project(
    contract: ReleaseContract, language: TypeLanguage, *, application: bool = False
) -> dict[str, str]:
    """Return all project files as a flat path-to-text mapping."""
    if language not in _TEMPLATES:
        raise ValueError("Choose python or typescript.")
    from . import __version__, capabilities

    contract = ReleaseContract.load(contract.dumps())
    capability = capabilities.for_release(contract)
    capability.require_target(language, application=application)
    pricing = capability.admission_mode == "pricing"
    python = language == "python"
    root = files("workflow_studio_sdk").joinpath("templates", "integration")
    source = root.joinpath(language)
    material = contract.release.material
    extension = "py" if python else "ts"
    project = {
        f"workflow.{extension}": _client_source(contract, language, capability),
        "release-contract.json": contract.dumps(),
        "consumer-lock.json": _pretty_json(contract.manifest(__version__)),
    }
    templates = _TEMPLATES[language].copy()
    worker = "worker.py" if python else "worker.mjs"
    readme = "APPLICATION.md" if application else "README.md"
    example = material.spec.example_input
    if pricing:
        # Use the reviewed synthetic fixture from the certified descriptor. A draft's
        # example may contain a submitted source identifier and is not a test oracle.
        if material.certified_type is None:
            raise ValueError("A certified pricing release is required.")
        example = material.certified_type.templates()[0].example_input
        from .pricing_result import SavedResult

        result = SavedResult(
            request_id=example["request_id"],
            resubmission=0,
            route="standard-review",
            approval_level="standard",
            findings=[],
            packet_digest="a" * 64,
        )
        project["example-result.json"] = _pretty_json(result.model_dump(mode="json"))
        templates.pop("events.py" if python else "events.mjs")
        templates[worker] = "pricing_v2_worker.py.txt" if python else "pricing-worker.mjs"
        templates["test_worker.py" if python else "worker.test.mjs"] = (
            "pricing_v2_test_worker.py.txt" if python else "pricing-worker.test.mjs"
        )
        if not application:
            readme = "PRICING.md"
    else:
        project["example-result.json"] = _pretty_json(result_examples(capability.result_fields))
        if python and not application and contract.release.workflow_id == _PRICING_WORKFLOW_ID:
            templates["pricing_request.py"] = "pricing_request.py.txt"
    if application:
        templates["call.py" if python else "call.mjs"] = "call.py.txt" if python else "call.mjs"
        templates["BACKEND.md"] = "APPLICATION.md"

    project["example-input.json"] = _pretty_json(example)
    string_inputs = [
        field.name for field in material.spec.inputs if isinstance(example.get(field.name), str)
    ]
    id_field = next((name for name in string_inputs if name.endswith("_id")), None)
    if id_field is None:
        id_field = string_inputs[0] if string_inputs else "record_id"
    requires_review = any(node.kind == "review" for node in material.spec.nodes)
    for name, template in templates.items():
        content = source.joinpath(template).read_text(encoding="utf-8")
        if name == worker:
            cli = "worker_cli.py.txt" if python else "worker-cli.mjs"
            separator = "\n\n\n" if python else "\n\n"
            content = (
                content.rstrip()
                + separator
                + source.joinpath(cli).read_text(encoding="utf-8").lstrip()
            )
            content = content.replace(
                "REVIEW_REQUIRED_BY_RELEASE",
                str(requires_review) if python else str(requires_review).lower(),
            ).replace(
                "DEFAULT_APPLICATION_PROFILE",
                str(application) if python else str(application).lower(),
            )
        if name == "BACKEND.md" and python and not application:
            submit = (
                "python pricing_request.py --origin http://127.0.0.1:8788 "
                "--database worker.sqlite --key quote-001"
                if "pricing_request.py" in templates
                else "python worker.py --origin http://127.0.0.1:8788 "
                "--database worker.sqlite submit --key quote-001 --input example-input.json"
            )
            content = content.replace("@SUBMIT_COMMAND@", submit)
        project[name] = content.replace("@SDK_VERSION@", __version__).replace(
            "@ID_FIELD@", id_field
        )
    if application and python:
        project["requirements.txt"] = f"workflow-studio-sdk=={__version__}\n"
    for name, template in (
        ("README.md", readme),
        ("store.sql", "store.sql"),
        (".gitignore", "gitignore.txt"),
    ):
        project[name] = root.joinpath("common", template).read_text(encoding="utf-8")
    if not pricing:
        project["README.md"] += root.joinpath("common", "RESULTS.md").read_text(encoding="utf-8")
    if "pricing_request.py" in project:
        project["README.md"] += source.joinpath("PRICING.md").read_text(encoding="utf-8")
    if pricing and application:
        project["README.md"] += root.joinpath("common", "PRICING.md").read_text(encoding="utf-8")
    return project


def write_integration_project(
    contract: ReleaseContract,
    language: TypeLanguage,
    destination: Path,
    *,
    application: bool = False,
) -> dict[str, str]:
    """Write the generated files to a new or empty destination."""
    project = generate_integration_project(contract, language, application=application)
    created_directory = False
    try:
        destination.mkdir()
        created_directory = True
    except FileExistsError:
        if destination.is_symlink() or not destination.is_dir() or any(destination.iterdir()):
            raise

    created: list[Path] = []
    try:
        for name, content in project.items():
            path = destination / name
            with path.open("x", encoding="utf-8", newline="\n") as stream:
                created.append(path)
                stream.write(content)
    except OSError:
        for path in created:
            path.unlink(missing_ok=True)
        if created_directory and not any(destination.iterdir()):
            destination.rmdir()
        raise
    return project
