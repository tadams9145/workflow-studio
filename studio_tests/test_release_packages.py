"""Release qualification uses the bytes from the successful gate, including the dev option."""

import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from scripts import build_sdk, gate_support

ROOT = Path(__file__).resolve().parents[1]
CLIENT = ROOT / "packages/workflow-studio-client"
COMMIT = "a" * 40
SOURCE = json.loads((CLIENT / "package.json").read_text())
VERSION = SOURCE["version"]
TAG = f"refs/tags/v{VERSION}"
FEED = "https://pkgs.dev.azure.com/sample/tools/_packaging/studio/npm/registry/"
COLLECTION = FEED.partition("tools/_packaging/")[0].replace("://pkgs.", "://", 1)


def test_release_packs_only_a_staged_client_and_refuses_publish_hooks():
    assert SOURCE["private"] is True and "publishConfig" not in SOURCE
    staged = build_sdk.release_manifest(SOURCE)
    assert not staged.get("private")
    assert staged["publishConfig"] == {
        "registry": "https://private-feed.invalid/",
        "access": "restricted",
    }
    assert staged["exports"]["."] == {"types": "./dist/index.d.ts", "import": "./dist/index.js"}
    assert SOURCE == json.loads((CLIENT / "package.json").read_text())
    for change in (
        {"private": False},
        {"name": "other"},
        {"scripts": {"prepare": "anything"}},
        {"publishConfig": {"registry": "https://other.invalid/"}},
        {"dependencies": {"other": "1"}},
    ):
        with pytest.raises(ValueError):
            build_sdk.release_manifest(SOURCE | change)


def test_tag_does_not_rebuild_or_publish_a_directory_or_the_synthetic_wheel():
    text = (ROOT / "pipelines/release-stages.yml").read_text().split("stage: PublishPackages")[1]
    assert "refs/tags/v" in text
    for command in ("uv build", "npm pack", "build_sdk.py", "cd packages/", "dist/*.whl"):
        assert command not in text
    order = [
        "download: current",
        "scripts.release_packages stage",
        "cosign sign-blob",
        "scripts.release_packages verify",
        "TwineAuthenticate@1",
        "npmAuthenticate@0",
        "scripts.release_packages verify --feed",
        "scripts.release_packages publish",
        "Package distribution passed via the private feed",
        "scripts.release_packages verify\n",
        "PublishPipelineArtifact@1",
    ]
    cursor = 0
    for part in order:
        cursor = text.index(part, cursor) + len(part)
    # Verify the real argument lists and selected packages below via the pipeline helper.
    assert "twine upload" not in text and "npm publish" not in text
    assert "PYPIRC_PATH: $(PYPIRC_PATH)" in text
    assert "NPM_CONFIG_USERCONFIG:" in text
    assert "$(System.JobAttempt)" in text
    assert "file fallback" in text and "private feed" in text


@pytest.mark.parametrize(
    "url",
    [
        FEED.replace("https:", "http:"),
        FEED.replace("/sample/", "/wrong/"),
        FEED.replace("/tools/", "/other/"),
        FEED.replace("/studio/", "/another/"),
        FEED.replace("pkgs.dev.azure.com", "pkgs.dev.azure.com.example.org"),
        FEED + "?override",
        FEED + "\nextra=config",
        "https://registry.npmjs.org/",
        "",
    ],
    # The release gate retains JUnit case names. Identify the scenario without
    # copying a repository URL or an entire configuration line into the report.
    ids=[
        "http",
        "wrong-organization",
        "wrong-project",
        "wrong-feed",
        "wrong-host",
        "query",
        "extra-config",
        "public-registry",
        "empty",
    ],
)
def test_only_the_configured_azure_feed_in_this_organization_is_accepted(url):
    from scripts.release_packages import check_feed

    check_feed(COLLECTION, "tools/studio", FEED)
    check_feed(COLLECTION, "studio", FEED.replace("/tools/", "/"))
    with pytest.raises(ValueError):
        check_feed(COLLECTION, "tools/studio", url)


@pytest.fixture
def staged(tmp_path, monkeypatch, request):
    from scripts import release_packages as release

    monkeypatch.delenv("STUDIO_PACKAGE_FEED", raising=False)
    monkeypatch.setenv("SYSTEM_COLLECTIONURI", COLLECTION)
    monkeypatch.setenv("NPM_FEED_URL", FEED)
    if getattr(request, "param", None) == "feed":
        monkeypatch.setenv("STUDIO_PACKAGE_FEED", "tools/studio")
    for key, value in {
        "BUILD_SOURCEVERSION": COMMIT,
        "BUILD_SOURCEBRANCH": TAG,
        "BUILD_BUILDID": "123",
        "BUILD_DEFINITIONNAME": "synthetic test",
    }.items():
        monkeypatch.setenv(key, value)
    gate = tmp_path / "gate"
    packages = gate / "packages"
    packages.mkdir(parents=True)
    (gate / "gate-exit").write_text("0\n")
    (gate / "commit.txt").write_text(COMMIT + "\n")
    for name in release.archive_names(VERSION):
        (packages / name).write_text("synthetic " + name)
    hashes = release.digests(packages, VERSION)
    (packages / "SHA256SUMS").write_text(release.checksums(hashes))
    (packages / "qualification.json").write_text(json.dumps(release.qualification(hashes)))
    gate_support.write_receipt(gate, gate / gate_support.RECEIPT)
    (gate / gate_support.CERTIFICATE).write_text(
        json.dumps({"receipt": gate_support._digest(gate / gate_support.RECEIPT), "cleared": True})
    )
    dist = tmp_path / "dist"
    release.stage(gate, dist)
    keys = tmp_path / "keys"
    keys.mkdir()
    keys.joinpath("first.pub").write_text("old fixture")
    keys.joinpath("second.pub").write_text("current fixture")
    # Stub only the external signer and verifier. No signing material is used.
    signed = (dist / "provenance.json").read_bytes()
    bundle = dist / "provenance.sigstore.json"
    bundle.write_bytes(hashlib.sha256(signed).digest())
    calls = []

    def cosign(args, **kwargs):
        calls.append(args)
        assert args[:2] == ["cosign", "verify-blob"]
        assert kwargs["timeout"] > 0
        ok = (
            Path(args[args.index("--key") + 1]).name == "second.pub"
            and Path(args[args.index("--bundle") + 1]).read_bytes()
            == hashlib.sha256(signed).digest()
            and Path(args[-1]).read_bytes() == signed
        )
        return SimpleNamespace(returncode=0 if ok else 1)

    monkeypatch.setattr(release.subprocess, "run", cosign)
    return release, gate, dist, keys, calls


def test_signing_binds_every_qualified_archive_and_the_dev_only_role(staged):
    release, gate, dist, keys, calls = staged
    release.verify(dist, keys)
    assert len(calls) == 2
    record = json.loads((dist / "provenance.json").read_bytes())
    assert record["commit"] == COMMIT and record["build"] == "123"
    assert {row["name"] for row in record["subjects"]} == {
        *release.archive_names(VERSION),
        "SHA256SUMS",
        "qualification.json",
    }
    report = json.loads((dist / "qualification.json").read_bytes())
    assert report["development_only"] == [f"workflow_studio_synthetic-{VERSION}-py3-none-any.whl"]
    assert report["sha256"] == release.digests(gate / "packages", VERSION)
    assert len(report["sha256"]) == 4
    for key in keys.iterdir():
        key.unlink()
    with pytest.raises(ValueError):
        release.verify(dist, keys)


@pytest.mark.parametrize(
    "change",
    [
        "wheel",
        "tarball",
        "extra",
        "missing",
        "symlink",
        "sums",
        "receipt",
        "record",
        "bundle",
        "run",
    ],
)
def test_tampering_after_signing_stops_distribution(staged, change, monkeypatch):
    release, gate, dist, keys, _ = staged
    wheel = next(dist.glob("*.whl"))
    if change == "missing":
        wheel.unlink()
    elif change == "symlink":
        wheel.unlink()
        wheel.symlink_to(gate / "packages" / wheel.name)
    elif change == "run":
        monkeypatch.setenv("BUILD_BUILDID", "124")
    else:
        target = {
            "wheel": wheel,
            "tarball": next(dist.glob("*.tgz")),
            "extra": dist / "extra.whl",
            "sums": dist / "SHA256SUMS",
            "receipt": dist / "qualification.json",
            "record": dist / "provenance.json",
            "bundle": dist / "provenance.sigstore.json",
        }[change]
        target.write_bytes(b"changed")
    with pytest.raises((ValueError, OSError)):
        release.verify(dist, keys)


def test_rewriting_the_record_and_checksums_cannot_replace_a_signature(staged):
    release, _, dist, keys, calls = staged
    next(dist.glob("*.tgz")).write_bytes(b"changed")
    hashes = release.digests(dist, VERSION)
    (dist / "SHA256SUMS").write_text(release.checksums(hashes))
    (dist / "qualification.json").write_text(json.dumps(release.qualification(hashes)))
    (dist / "provenance.json").write_bytes(release.provenance_bytes(dist, VERSION))
    with pytest.raises(ValueError, match="signature"):
        release.verify(dist, keys)
    assert calls


@pytest.mark.parametrize("change", ["exit", "copy", "commit", "tag", "extra", "unsigned"])
def test_stage_refuses_missing_or_mismatched_gate_evidence(staged, change, monkeypatch):
    release, gate, dist, _, _ = staged
    if change == "commit":
        monkeypatch.setenv("BUILD_SOURCEVERSION", "b" * 40)
    elif change == "tag":
        monkeypatch.setenv("BUILD_SOURCEBRANCH", "refs/tags/v99.0.0")
    elif change == "unsigned":
        (gate / gate_support.CERTIFICATE).unlink()
    elif change == "copy":
        next((gate / "packages").glob("*.whl")).write_bytes(b"altered")
    else:
        if change == "extra":
            (gate / "packages/another.tgz").write_bytes(b"extra")
        else:
            (gate / "gate-exit").write_text("1\n")
        gate_support.write_receipt(gate, gate / gate_support.RECEIPT)
        (gate / gate_support.CERTIFICATE).write_text(
            json.dumps(
                {"receipt": gate_support._digest(gate / gate_support.RECEIPT), "cleared": True}
            )
        )
    with pytest.raises((ValueError, OSError)):
        release.stage(gate, dist.with_name("other"))


@pytest.mark.parametrize("alias", ["pypi", "tools/testpypi"])
def test_twine_public_repository_aliases_cannot_be_feed_names(alias):
    from scripts.release_packages import check_feed

    project, slash, name = alias.rpartition("/")
    url = f"https://pkgs.dev.azure.com/sample/{project}{slash}_packaging/{name}/npm/registry/"
    with pytest.raises(ValueError):
        check_feed(COLLECTION, alias, url)


def test_the_signed_record_distinguishes_feed_from_file_fallback(staged, monkeypatch):
    release, _, dist, keys, _ = staged
    signed = json.loads((dist / "provenance.json").read_bytes())
    assert signed["intended_distribution"] == "file-fallback"
    monkeypatch.setenv("STUDIO_PACKAGE_FEED", "tools/studio")
    requested = json.loads(release.provenance_bytes(dist, VERSION))
    assert requested["intended_distribution"] == "private-feed"
    with pytest.raises(ValueError):
        release.verify(dist, keys)


@pytest.mark.parametrize("staged", ["feed"], indirect=True)
@pytest.mark.parametrize(
    "collection,feed,url",
    [
        (COLLECTION, "tools/elsewhere", FEED.replace("/studio/", "/elsewhere/")),
        (COLLECTION, "another/studio", FEED.replace("/tools/", "/another/")),
        (COLLECTION, "studio", FEED.replace("/tools/", "/")),
        (COLLECTION.replace("sample", "other"), "tools/studio", FEED.replace("sample", "other")),
        (COLLECTION, "tools/studio", FEED.replace("studio/", "other/")),
    ],
    ids=["feed", "project", "organization-wide", "organization", "registry-path"],
)
def test_signature_binds_the_exact_private_feed(staged, monkeypatch, collection, feed, url):
    release, _, dist, keys, _ = staged
    release.verify(dist, keys)
    signed = json.loads((dist / release.RECORD).read_bytes())
    assert signed["intended_distribution"] == "private-feed"
    assert len(signed["feed_sha256"]) == 64
    assert FEED not in json.dumps(signed)
    monkeypatch.setenv("SYSTEM_COLLECTIONURI", collection)
    monkeypatch.setenv("STUDIO_PACKAGE_FEED", feed)
    monkeypatch.setenv("NPM_FEED_URL", url)
    with pytest.raises(ValueError):
        release.verify(dist, keys)


class PrivateFeedDouble:
    """The real publication code with a synthetic Twine session and stub command runner."""

    def __init__(self, release, dist, keys, tmp_path, monkeypatch):
        from scripts import release_feed

        self.release, self.dist, self.keys = release, dist, keys
        self.sdk, self.server, self.development, self.npm = release.archive_names(VERSION)
        self.allowed = [self.sdk, self.server, self.npm]
        self.upload = FEED.replace("npm/registry/", "pypi/upload/")
        self.registry = self.scope = FEED
        self.remote = {}
        self.writes = []
        self.reads = []
        self.fail = None
        self.lost = None
        self.tamper_after = None
        self.changed = None
        self.hidden = None
        self.unavailable = None
        self.client_download_error = None
        self.client_metadata = None
        self.closed = 0
        self.feed_dir = tmp_path / "isolated"
        self.feed_dir.mkdir()
        self.config = self.feed_dir / "synthetic-twine"
        for name, value in {
            "PYPIRC_PATH": str(self.config),
            "FEED_DIR": str(self.feed_dir),
            "NPM_CONFIG_USERCONFIG": str(self.feed_dir / ".npmrc"),
            "TWINE_REPOSITORY_URL": "https://elsewhere.invalid/",
            "npm_config_registry": "https://elsewhere.invalid/",
        }.items():
            monkeypatch.setenv(name, value)
        self.cosign = release.subprocess.run
        monkeypatch.setattr(release.subprocess, "run", self.command)
        monkeypatch.setattr(release_feed, "_twine_settings", self.settings)

    def publish(self):
        return self.release.publish(self.dist, self.keys)

    def settings(self, repository_name, config_file):
        assert repository_name == "studio" and Path(config_file) == self.config
        repository = SimpleNamespace(session=SimpleNamespace(get=self.get), close=self.close)
        return SimpleNamespace(
            repository_config={"repository": self.upload},
            create_repository=lambda: repository,
        )

    def close(self):
        self.closed += 1

    def get(self, url, **kwargs):
        base = FEED.replace("npm/registry/", "pypi/")
        assert url.startswith(base)
        assert kwargs["timeout"] > 0 and kwargs["stream"] is True
        if url.startswith(base + "simple/"):
            project = url.rstrip("/").split("/")[-1]
            name = f"{project.replace('-', '_')}-{VERSION}-py3-none-any.whl"
            assert name in self.allowed[:2]
            self.reads.append(name)
            if self.unavailable == name:
                return self.response(503)
            if name not in self.remote:
                return self.response(404)
            link = f"../../download/{project}/{VERSION}/{name}#sha256=unused"
            return self.response(200, f'<a href="{link}">{name}</a>'.encode())
        name = url.split("/")[-1]
        assert url.startswith(base + "download/") and name in self.allowed[:2]
        return self.response(200, self.remote[name])

    def response(self, status, content=b""):
        return SimpleNamespace(
            status_code=status,
            iter_content=lambda size: [content[:1], content[1:]],
            close=lambda: None,
        )

    def command(self, args, **kwargs):
        if args[0] == "cosign":
            return self.cosign(args, **kwargs)
        assert kwargs["timeout"] > 0
        assert "TWINE_REPOSITORY_URL" not in kwargs["env"]
        assert "npm_config_registry" not in kwargs["env"]
        if args[0] == "npm":
            assert kwargs["env"]["NPM_CONFIG_USERCONFIG"] == str(self.feed_dir / ".npmrc")
            if args[1:3] == ["config", "get"]:
                value = {"registry": self.registry, "@workflow-studio:registry": self.scope}[
                    args[3]
                ]
                return SimpleNamespace(returncode=0, stdout=value.encode() + b"\n")
            assert args[args.index("--registry") + 1] == FEED
            assert "--ignore-scripts" in args
            if args[1] == "view":
                assert args[2:4] == [f"@workflow-studio/client@{VERSION}", "version"]
                assert "--json" in args and "--cache" in args
                if self.client_metadata is not None:
                    return SimpleNamespace(returncode=0, stdout=self.client_metadata)
                if self.unavailable == self.npm:
                    return SimpleNamespace(returncode=1, stdout=b'{"error":{"code":"E403"}}')
                if self.npm not in self.remote:
                    return SimpleNamespace(returncode=1, stdout=b'{"error":{"code":"E404"}}')
                return SimpleNamespace(returncode=0, stdout=json.dumps(VERSION).encode())
            if args[1] == "pack":
                assert f"@workflow-studio/client@{VERSION}" in args
                self.reads.append(self.npm)
                if self.client_download_error:
                    return SimpleNamespace(returncode=1, stdout=self.client_download_error)
                if self.unavailable == self.npm:
                    return SimpleNamespace(returncode=1, stdout=b'{"error":{"code":"E403"}}')
                if self.npm not in self.remote:
                    return SimpleNamespace(returncode=1, stdout=b'{"error":{"code":"E404"}}')
                target = Path(args[args.index("--pack-destination") + 1])
                (target / self.npm).write_bytes(self.remote[self.npm])
                return SimpleNamespace(returncode=0)
            assert args[1] == "publish" and args[args.index("--access") + 1] == "restricted"
            path = Path(args[2])
            assert path.name == self.npm
        else:
            assert args[1:4] == ["-m", "twine", "upload"]
            assert args[args.index("--repository") + 1] == "studio"
            assert Path(args[args.index("--config-file") + 1]) == self.config
            assert "--skip-existing" not in args
            path = Path(args[-1])
            assert path.name in self.allowed[:2]
        assert path == self.dist / path.name and path.name not in self.remote
        self.writes.append(path.name)
        if path.name == self.fail:
            raise RuntimeError("lost upload")
        if path.name != self.hidden:
            self.remote[path.name] = b"altered" if self.changed == path.name else path.read_bytes()
        if self.lost == path.name:
            return SimpleNamespace(returncode=1)
        if self.tamper_after == path.name:
            (self.dist / self.npm).write_bytes(b"changed after verification")
        return SimpleNamespace(returncode=0)


@pytest.fixture
def feed(staged, tmp_path, monkeypatch):
    release, _, dist, keys, _ = staged
    return PrivateFeedDouble(release, dist, keys, tmp_path, monkeypatch)


@pytest.mark.parametrize("staged", ["feed"], indirect=True)
@pytest.mark.parametrize("endpoint", ["upload", "scope", "registry"])
def test_effective_twine_and_npm_endpoints_must_both_match_before_publication(feed, endpoint):
    setattr(feed, endpoint, getattr(feed, endpoint).replace("/studio/", "/another/"))
    with pytest.raises(ValueError):
        feed.publish()
    assert not feed.writes and not feed.reads


@pytest.mark.parametrize("staged", ["feed"], indirect=True)
@pytest.mark.parametrize("failed", ["server", "npm"])
def test_partial_publication_resumes_only_missing_signed_bytes(feed, failed):
    feed.fail = getattr(feed, failed)
    with pytest.raises(RuntimeError, match="lost upload"):
        feed.publish()
    assert feed.writes[-1] == feed.fail
    assert feed.remote
    feed.writes.clear()
    feed.fail = None
    remaining = [name for name in feed.allowed if name not in feed.remote]
    feed.publish()
    assert feed.writes == remaining
    assert feed.remote == {name: (feed.dist / name).read_bytes() for name in feed.allowed}
    assert feed.reads[-3:] == feed.allowed
    feed.writes.clear()
    feed.publish()
    assert not feed.writes and feed.closed == 3


@pytest.mark.parametrize("staged", ["feed"], indirect=True)
@pytest.mark.parametrize("package", ["sdk", "server", "npm"])
@pytest.mark.parametrize("problem", ["conflict", "unavailable", "changed", "hidden"])
def test_feed_pass_requires_readback_of_all_signed_bytes(feed, package, problem):
    name = getattr(feed, package)
    if problem == "conflict":
        feed.remote[name] = b"conflicting previously published package"
    else:
        setattr(feed, problem, name)
    with pytest.raises(ValueError):
        feed.publish()
    if problem in {"conflict", "unavailable"}:
        assert not feed.writes
    else:
        assert feed.writes == feed.allowed[: feed.allowed.index(name) + 1]
    assert feed.development not in feed.writes
    assert feed.closed == 1


@pytest.mark.parametrize("staged", ["feed"], indirect=True)
@pytest.mark.parametrize("code", ["E404", "ETARGET", "E503"])
def test_listed_client_with_missing_download_never_triggers_publication(feed, code):
    feed.remote[feed.npm] = (feed.dist / feed.npm).read_bytes()
    feed.client_download_error = json.dumps({"error": {"code": code}}).encode()
    with pytest.raises(ValueError, match="tarball"):
        feed.publish()
    assert feed.reads == feed.allowed and not feed.writes


@pytest.mark.parametrize("staged", ["feed"], indirect=True)
@pytest.mark.parametrize("metadata", [b"{}", b"invalid", b'"0.0.0"'])
def test_unconfirmed_client_metadata_stops_before_uploading_any_package(feed, metadata):
    feed.client_metadata = metadata
    with pytest.raises(ValueError, match="client"):
        feed.publish()
    assert not feed.writes


def test_signed_file_fallback_cannot_attempt_a_feed_upload(staged):
    release, _, dist, keys, _ = staged
    with pytest.raises(ValueError):
        release.publish(dist, keys)


@pytest.mark.parametrize("staged", ["feed"], indirect=True)
def test_lost_final_acknowledgement_retries_as_a_read_only_check_and_returns_exact_receipt(feed):
    feed.lost = feed.npm
    with pytest.raises(ValueError):
        feed.publish()
    assert feed.writes == feed.allowed
    feed.writes.clear()
    receipt = feed.publish()
    signed = json.loads((feed.dist / "provenance.json").read_text())
    assert receipt == {
        "format": "studio.feed-verification/1",
        "status": "verified",
        "build": "123",
        "feed_sha256": signed["feed_sha256"],
        "sha256": {
            subject["name"]: subject["sha256"]
            for subject in signed["subjects"]
            if subject["name"] in feed.allowed
        },
    }
    assert not feed.writes
    assert feed.development not in json.dumps(receipt)


@pytest.mark.parametrize("staged", ["feed"], indirect=True)
def test_changed_local_bytes_between_publications_stop_the_job(feed):
    feed.tamper_after = feed.sdk
    with pytest.raises(ValueError):
        feed.publish()
    assert feed.writes == [feed.sdk]


@pytest.mark.parametrize("staged", ["feed"], indirect=True)
def test_a_symlink_cannot_substitute_for_the_staged_package_directory(feed, tmp_path):
    other = tmp_path / "substitute"
    other.symlink_to(feed.dist, target_is_directory=True)
    with pytest.raises(ValueError):
        feed.release.publish(other, feed.keys)
    assert not feed.writes and not feed.reads


@pytest.mark.parametrize("staged", ["feed"], indirect=True)
def test_discovery_refuses_a_download_from_another_feed(feed, monkeypatch):
    feed.remote[feed.sdk] = (feed.dist / feed.sdk).read_bytes()

    def redirected(url, **_kwargs):
        link = f"https://other.invalid/pypi/download/{feed.sdk}"
        return feed.response(200, f'<a href="{link}">same file name</a>'.encode())

    monkeypatch.setattr(feed, "get", redirected)
    with pytest.raises(ValueError, match="verify the wheel"):
        feed.publish()
    assert not feed.writes
