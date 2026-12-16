"""Unpack the dependency-free SDK for a disposable consumer without running npm."""

import json
import tarfile
from pathlib import Path, PurePosixPath


def install_typescript_tarball(tarball: Path, directory: Path, version: str) -> Path:
    """Validate all archive members before creating an isolated node_modules package."""
    payloads: dict[str, bytes] = {}
    try:
        with tarfile.open(tarball, "r:gz") as archive:
            size = 0
            for index, member in enumerate(archive):
                path = PurePosixPath(member.name)
                size += member.size
                if (
                    index >= 1000
                    or size > 8 * 1024 * 1024
                    or not path.parts
                    or path.parts[0] != "package"
                    or ".." in path.parts
                    or path.as_posix() != member.name.rstrip("/")
                    or not (member.isfile() or member.isdir())
                ):
                    raise ValueError("Invalid local SDK archive layout.")
                if member.isdir():
                    continue
                relative = "/".join(path.parts[1:])
                if not relative or relative in payloads:
                    raise ValueError("Invalid local SDK archive layout.")
                source = archive.extractfile(member)
                assert source is not None
                payloads[relative] = source.read()
    except tarfile.TarError:
        raise ValueError("Invalid local SDK archive.") from None
    try:
        metadata = json.loads(payloads["package.json"])
        valid = (
            metadata["name"] == "@workflow-studio/client"
            and metadata["version"] == version
            and not metadata.get("dependencies")
            and not metadata.get("optionalDependencies")
            and not metadata.get("peerDependencies")
        )
    except (KeyError, ValueError, TypeError):
        valid = False
    if not valid:
        raise ValueError("Expected the matching dependency-free local SDK package.")
    package = directory / "node_modules/@workflow-studio/client"
    package.mkdir(parents=True, exist_ok=False)
    for relative, data in payloads.items():
        target = package / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        with target.open("xb") as stream:
            stream.write(data)
    return package
