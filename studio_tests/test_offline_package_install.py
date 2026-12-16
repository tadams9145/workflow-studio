"""The final acceptance installer only reads a validated local tarball."""

import io
import json
import tarfile

import pytest

from scripts.offline_packages import install_typescript_tarball


def archive(tmp_path, extra=None, metadata=None):
    target = tmp_path / "client.tgz"
    with tarfile.open(target, "w:gz") as output:
        entries = {
            "package/package.json": json.dumps(
                metadata or {"name": "@workflow-studio/client", "version": "0.5.0"}
            ).encode(),
            "package/dist/index.js": b"export class Client {}",
        }
        if extra:
            entries.update(extra)
        for name, content in entries.items():
            item = tarfile.TarInfo(name)
            item.size = len(content)
            output.addfile(item, io.BytesIO(content))
    return target


def test_install_reads_exact_package_without_registry_or_process(tmp_path):
    local = archive(tmp_path)
    result = install_typescript_tarball(local, tmp_path / "consumer", "0.5.0")
    assert (result / "dist/index.js").read_bytes() == b"export class Client {}"
    with pytest.raises(FileExistsError):
        install_typescript_tarball(local, tmp_path / "consumer", "0.5.0")


@pytest.mark.parametrize("name", ["package/../../outside", "/package/escape", "other/index.js"])
def test_invalid_paths_are_refused_before_install(tmp_path, name):
    local = archive(tmp_path, {name: b"unsafe"})
    with pytest.raises(ValueError):
        install_typescript_tarball(local, tmp_path / "consumer", "0.5.0")
    assert not (tmp_path / "consumer").exists()


def test_dependency_resolution_is_not_attempted(tmp_path):
    local = archive(
        tmp_path,
        metadata={
            "name": "@workflow-studio/client",
            "version": "0.5.0",
            "dependencies": {"remote": "1.0.0"},
        },
    )
    with pytest.raises(ValueError):
        install_typescript_tarball(local, tmp_path / "consumer", "0.5.0")
    assert not (tmp_path / "consumer").exists()


def test_link_is_refused_before_install(tmp_path):
    local = tmp_path / "link.tgz"
    with tarfile.open(local, "w:gz") as output:
        item = tarfile.TarInfo("package/link")
        item.type = tarfile.SYMTYPE
        item.linkname = "../../outside"
        output.addfile(item)
    with pytest.raises(ValueError):
        install_typescript_tarball(local, tmp_path / "consumer", "0.5.0")
    assert not (tmp_path / "consumer").exists()
