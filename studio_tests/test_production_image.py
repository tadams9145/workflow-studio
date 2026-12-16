"""The production image check rejects shipped payloads, including earlier layers."""

import hashlib
import io
import json
import tarfile
import zipfile

import pytest

from scripts.check_production_image import ImageCheckError, check_layers, image_findings


def _tar(files):
    data = io.BytesIO()
    with tarfile.open(fileobj=data, mode="w") as archive:
        for name, content in files.items():
            member = tarfile.TarInfo(name)
            member.size = len(content)
            archive.addfile(member, io.BytesIO(content))
    data.seek(0)
    return data


def test_image_findings_detect_installed_source_bytecode_and_launcher():
    files = {
        "opt/venv/lib/python3.12/site-packages/workflow_studio_server/demo_identities.py": b"fixture",
        "opt/venv/lib/python3.12/site-packages/workflow_studio_sdk/__pycache__/cli.cpython-312.pyc": b"x",
        "opt/venv/bin/workflow-studio": b"x",
        "usr/lib/python3.12/http/server.py": b"legitimate runtime",
    }
    found = image_findings(_tar(files), set())
    assert {name for name in files if not name.startswith("usr/")} == set(found)


def test_renamed_bytes_and_files_inside_wheels_are_detected():
    content = b"private synthetic fixture implementation"
    fingerprints = {(len(content), hashlib.sha256(content).digest())}
    wheel = io.BytesIO()
    with zipfile.ZipFile(wheel, mode="w") as zip_file:
        zip_file.writestr("workflow_studio_synthetic/cases/corpus.py", "generated fixture")
    found = image_findings(
        _tar({"app/whatever.dat": content, "tmp/cache.whl": wheel.getvalue()}), fingerprints
    )
    assert set(found) == {
        "app/whatever.dat",
        "tmp/cache.whl!workflow_studio_synthetic/cases/corpus.py",
    }


def test_a_whiteout_does_not_clear_payload_from_a_shipped_layer(tmp_path):
    path = "opt/venv/workflow_studio_server/demo_identities.py"
    first = _tar({path: b"fixture"}).getvalue()
    second = _tar({"opt/venv/workflow_studio_server/.wh.demo_identities.py": b""}).getvalue()
    diff_ids = ["sha256:" + hashlib.sha256(layer).hexdigest() for layer in (first, second)]
    config = json.dumps({"rootfs": {"diff_ids": diff_ids}}).encode()
    image_id = "sha256:" + hashlib.sha256(config).hexdigest()
    saved = tmp_path / "image.tar"
    saved.write_bytes(
        _tar(
            {
                "manifest.json": b'[{"Config":"config.json","Layers":["a.tar","b.tar"]}]',
                "config.json": config,
                "a.tar": first,
                "b.tar": second,
            }
        ).getvalue()
    )

    with pytest.raises(ImageCheckError, match="Shipped layer 1 contains 1 prohibited"):
        check_layers(saved, image_id, set())
