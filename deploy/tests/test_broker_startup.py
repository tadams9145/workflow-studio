"""The broker container's start (06-SPECS.md section 4.3; lane 7D's packages/workflow-studio-server/src/workflow_studio_server/broker/service.py).

The broker is the studio image started with another command. These tests tie the template to
that module's own source and run its own parser and its own `build()` locally, with synthetic
settings and no network, so the command in the template cannot drift from what the module
accepts. Nothing here starts a server, and nothing here proves the service works hosted.
"""

from __future__ import annotations

import json
import re

import pytest

from deploy.tests.paper_lane_support import PLATFORM, ROOT, declared, read, strip_comments

BROKER_APP = PLATFORM / "modules" / "broker-app.bicep"
STUDIO_APP = PLATFORM / "modules" / "studio-app.bicep"
APPLICATIONS = PLATFORM / "applications.bicep"
SERVICE = (
    ROOT / "packages/workflow-studio-server/src/workflow_studio_server" / "broker" / "service.py"
)
PROFILES = ROOT / "packages/workflow-studio-server/src/workflow_studio_server" / "profiles.py"
NAMES = PLATFORM / "setting-names.json"


def broker_container() -> str:
    app = declared(strip_comments(read(BROKER_APP)), "Microsoft.App/containerApps")
    assert len(app) == 1
    return app[0].body


def bicep_list(body: str, key: str) -> list[str]:
    """The quoted items of `key: [ ... ]`, and `string(port)` read as the port, in order."""
    match = re.search(rf"\b{key}: \[(.*?)\]", body, re.DOTALL)
    assert match, f"no {key} in the broker container"
    return [
        quoted or computed
        for quoted, computed in re.findall(r"'([^']*)'|(string\(port\))", match.group(1))
    ]


def port_default() -> str:
    return re.search(r"^param port int = (\d+)$", read(BROKER_APP), re.MULTILINE).group(1)


def rendered_argv() -> list[str]:
    body = broker_container()
    return [
        port_default() if item == "string(port)" else item
        for item in bicep_list(body, "command") + bicep_list(body, "args")
    ]


# ---- The command is the module's documented one ---------------------------------------------------


def test_the_service_documents_the_command_the_template_uses_and_the_host_it_needs():
    text = read(SERVICE)
    assert "python -m workflow_studio_server.broker.service --host 0.0.0.0 --port 8080" in text
    assert 'parser.add_argument("--host", default="127.0.0.1")' in text, (
        "unreachable from an ingress unless told otherwise"
    )


def test_the_broker_container_runs_that_module_with_the_all_interfaces_host_and_its_own_port():
    assert rendered_argv() == [
        "python",
        "-m",
        "workflow_studio_server.broker.service",
        "--host",
        "0.0.0.0",
        "--port",
        "8080",
    ]


def test_the_command_names_the_module_in_one_place_and_the_image_default_is_never_left_to_run():
    body = broker_container()
    assert "command: [" in body and "args: [" in body, (
        "both: the image's CMD is the studio's, and must not be what runs"
    )
    assert strip_comments(read(BROKER_APP)).count("workflow_studio_server.broker.service") == 1, (
        "named once, so lane 7A's rename is one edit"
    )


def test_the_arguments_hold_no_secret_no_identifier_and_no_address_but_all_interfaces():
    for item in rendered_argv():
        assert item in {
            "python",
            "-m",
            "workflow_studio_server.broker.service",
            "--host",
            "0.0.0.0",
            "--port",
            "8080",
        }, item


def test_studio_keeps_its_own_default_command():
    body = declared(strip_comments(read(STUDIO_APP)), "Microsoft.App/containerApps")[0].body
    assert not re.search(r"\bcommand:|\bargs:", body), "the studio container runs the image's CMD"


# ---- Port, probes and stop period agree with the module -------------------------------------------------


def test_the_port_and_the_health_path_are_the_modules():
    service = read(SERVICE)
    assert re.search(r"^PORT = (\d+)$", service, re.MULTILINE).group(1) == port_default()
    health = re.search(r'^HEALTH_PATH = "([^"]+)"$', service, re.MULTILINE).group(1)
    template = read(BROKER_APP)
    assert (
        re.search(r"^param livenessPath string = '(.+)'$", template, re.MULTILINE).group(1)
        == health
    )
    assert (
        re.search(r"^param readinessPath string = '(.+)'$", template, re.MULTILINE).group(1)
        == health + "?probe=ready"
    )


def test_liveness_is_the_plain_path_and_the_startup_and_readiness_probes_ask_the_ready_probe():
    """Readiness covers the broker's validated configuration and its constructed adapters. It
    does not cover whether a source can be reached, which stays a question of each call."""
    body = broker_container()
    probes = {
        match.group(1): match.group(2)
        for match in re.finditer(r"type: '(\w+)', httpGet: \{ path: (\w+), port: port \}", body)
    }
    assert probes == {
        "Startup": "readinessPath",
        "Liveness": "livenessPath",
        "Readiness": "readinessPath",
    }
    assert "Host" not in body, "the broker checks no host, so its probes send no header"


def test_the_broker_probe_paths_are_two_and_the_query_is_the_ready_probe_and_nothing_else():
    template = read(BROKER_APP)
    paths = re.findall(
        r"^param (?:liveness|readiness)Path string = '([^']+)'$", template, re.MULTILINE
    )
    assert paths == ["/healthz", "/healthz?probe=ready"]
    assert "?probe=ready" in strip_comments(template)
    assert len(re.findall(r"\?probe=\w+", strip_comments(template))) == 1


def test_the_notes_say_what_readiness_covers_and_what_it_does_not_and_when_it_is_the_same_as_liveness():
    template = read(BROKER_APP)
    for needed in (
        "validated configuration",
        "constructed adapters",
        "source",
        "each call",
        "same commit",
    ):
        assert needed in template, needed
    readme = read(ROOT / "pipelines" / "README.md")
    assert (
        "The broker's readiness" in readme and "each call" in readme and "ignores a query" in readme
    )
    assert "calls no source" in readme, "and says that the ready probe reaches no source"


def test_the_stop_period_outlasts_the_servers_own_graceful_shutdown():
    waited = int(re.search(r"timeout_graceful_shutdown=(\d+)", read(SERVICE)).group(1))
    given = int(
        re.search(
            r"^param terminationGracePeriodSeconds int = (\d+)$", read(BROKER_APP), re.MULTILINE
        ).group(1)
    )
    assert given > waited


# ---- The settings the template sets are the ones the module reads ---------------------------------------------


def names() -> dict[str, str]:
    return json.loads(read(NAMES))["names"]


def broker_settings_set_by_the_template() -> set[str]:
    text = strip_comments(read(APPLICATIONS))
    block = re.search(
        r"^var brokerSettings = concat\(\[(.*?)^\], modelGatewaySettings",
        text,
        re.MULTILINE | re.DOTALL,
    ).group(1)
    return {names()[key] for key in re.findall(r"name: settingNames\.(\w+)", block)}


def test_every_setting_the_module_insists_on_is_set_by_the_template():
    required = set(re.findall(r'_required\(environ, "(BROKER_[A-Z_]+)"\)', read(SERVICE)))
    assert required == {"BROKER_ENTRA_TENANT_ID", "BROKER_AUDIENCE", "BROKER_ALLOWED_CALLER"}
    profile = re.findall(
        r'(?:read_profile\(environ, |environ\.get\()"(BROKER_[A-Z_]+)"', read(PROFILES)
    )
    assert {"BROKER_PROFILE", "BROKER_MODEL_ADAPTER"} <= set(profile)
    assert (
        required | {"BROKER_PROFILE", "BROKER_MODEL_ADAPTER"}
        <= broker_settings_set_by_the_template()
    )


def test_the_template_sets_no_studio_setting_on_the_broker_and_the_old_model_name_is_nowhere():
    for name in broker_settings_set_by_the_template():
        assert name.startswith("BROKER_") or name in {
            "AZURE_CLIENT_ID",
            "APPLICATIONINSIGHTS_CONNECTION_STRING",
        }, name
    assert "STUDIO_MODEL_ADAPTER" not in read(APPLICATIONS) + read(NAMES), (
        "the module refuses the old name outright"
    )


# ---- The module's own parser and build(), run locally with synthetic settings -------------------------------------


def synthetic_environment(profile: str, adapter: str) -> dict[str, str]:
    values = {
        "BROKER_PROFILE": profile,
        "BROKER_MODEL_ADAPTER": adapter,
        "BROKER_ENTRA_TENANT_ID": "tenant-synthetic",
        "BROKER_AUDIENCE": "audience-synthetic",
        "BROKER_ALLOWED_CALLER": "caller-synthetic",
    }
    assert set(values) <= broker_settings_set_by_the_template()
    return values


@pytest.fixture
def service(monkeypatch):
    for name in list(__import__("os").environ):
        if name.startswith(("BROKER_", "STUDIO_")):
            monkeypatch.delenv(name)
    from workflow_studio_server.broker import service as module

    return module


def test_the_rendered_arguments_are_accepted_by_the_modules_own_parser_and_a_missing_setting_fails_closed(
    service, capsys
):
    """argparse would exit with a usage error if the template's arguments were wrong. With the
    arguments right and no settings, the module refuses by its own named code and starts nothing."""
    arguments = rendered_argv()[3:]
    assert service.main(arguments) == 2
    assert "broker_setting_invalid" in capsys.readouterr().err


def test_a_wrong_argument_is_a_usage_error_so_the_test_above_can_tell_the_two_apart(service):
    with pytest.raises(SystemExit):
        service.main(["--host", "0.0.0.0", "--port", "eight"])


@pytest.mark.parametrize(
    ("profile", "adapter"), [("production", "none"), ("development", "scripted")]
)
def test_the_settings_the_template_sets_are_accepted_by_the_modules_own_build(
    service, monkeypatch, profile, adapter
):
    environment = synthetic_environment(profile, adapter)
    broker, app = service.build(environment)
    assert broker is not None and app is not None


def test_production_refuses_the_scripted_model_so_no_production_file_may_set_it(service):
    with pytest.raises(service.SettingError):
        service.build(synthetic_environment("production", "scripted"))
    for environment in ("test", "production"):
        parameters = json.loads(read(PLATFORM / "parameters" / f"{environment}.json"))
        assert parameters["applications"]["modelAdapter"] != "scripted"


def test_a_configured_broker_answers_liveness_and_the_ready_probe_with_200_and_refuses_a_call_with_no_token(
    service,
):
    """The service answers liveness itself and the ready probe itself, as the template asks: a
    built, valid broker is ready, and a probe the template never asks for is refused."""
    from fastapi.testclient import TestClient

    _, app = service.build(synthetic_environment("production", "none"))
    client = TestClient(app)
    assert client.get("/healthz").status_code == 200
    assert client.get("/healthz?probe=ready").status_code == 200
    assert client.get("/healthz?probe=other").status_code == 404
    assert client.post("/invoke").status_code == 401, (
        "a call with no token is refused, never served"
    )


# ---- The pricing source the service builds from the settings the template sets -------------------------------------
# Lane 7D builds `BROKER_SOURCE_PRICING_*` into a source (`contract_source`): the contract adapter
# at an https address, or the synthetic fixture in development, and nothing else. These tests use
# each environment's own parameter file, the service's own code, a synthetic mock behind an
# in-process transport and no network. They show what the settings do, not what a deployment does.

SOURCE_NAME = "pricing"
PLACEHOLDER_ADDRESS = "https://pricing-source.invalid"


class Counting:
    """A source behind an injected transport that records every request that reaches it. With
    nothing behind it, any request is a failed connection, so a source that was reached shows."""

    def __init__(self, inner=None):
        self.requests: list[str] = []
        self.inner = inner

    def __call__(self, request):
        import httpx

        self.requests.append(request.url.path)
        if self.inner is None:
            raise httpx.ConnectError("unreachable", request=request)
        return self.inner(request)

    @property
    def transport(self):
        import httpx

        return httpx.MockTransport(self)


# What development and test declare once the mock source exists and is switched on (06-SPECS.md
# section 7): the contract adapter at the mock's address, synthetic data, and nothing else.
SWITCHED_ON = [{"name": "pricing", "adapter": "http-contract", "data": "synthetic"}]


def environment_for(environment: str, sources=None) -> tuple[str, dict[str, str]]:
    """The broker's own settings as the template renders them for one environment: its profile
    and model from the parameter file, the three it insists on, and each source's adapter,
    data mark and, for the contract adapter, an address, named as applications.bicep names them.
    `sources` stands in for the file's own, to show an environment as it will be once the mock
    source is switched on."""
    applications = json.loads(read(PLATFORM / "parameters" / f"{environment}.json"))["applications"]
    prefix = names()["sourcePrefix"]
    env = synthetic_environment(applications["profile"], applications["modelAdapter"])
    for source in applications["sources"] if sources is None else sources:
        upper = source["name"].upper()
        env[f"{prefix}{upper}_ADAPTER"] = source["adapter"]
        env[f"{prefix}{upper}_DATA"] = source["data"]
        if source["adapter"] == "http-contract":
            env[f"{prefix}{upper}_URL"] = PLACEHOLDER_ADDRESS
    return applications["profile"], env


def test_the_template_names_each_sources_settings_the_way_this_test_does():
    text = strip_comments(read(APPLICATIONS))
    for suffix in ("ADAPTER", "DATA", "URL"):
        assert "'${settingNames.sourcePrefix}${toUpper(source.name)}_" + suffix + "'" in text, (
            suffix
        )
    assert names()["sourcePrefix"] == "BROKER_SOURCE_"
    # An address only for the contract adapter, which is the only one that reads one: the fixture
    # is refused an address (06-SPECS.md section 1; packages/workflow-studio-server/src/workflow_studio_server/broker/service.py).
    block = re.search(
        r"^var sourceSettings = .*?\] : \[\]\)\)\)$", text, re.MULTILINE | re.DOTALL
    ).group(0)
    assert "source.adapter == 'http-contract' ? [" in block and block.index("_URL'") > block.index(
        "source.adapter == 'http-contract'"
    )
    assert (
        block.index("_ADAPTER'")
        < block.index("_DATA'")
        < block.index("source.adapter == 'http-contract'")
    )


@pytest.mark.parametrize("environment", ["development", "test"])
def test_development_and_test_declare_no_source_today_so_the_broker_has_none_and_reads_fail_closed(
    service, environment
):
    """Until the mock source's own image exists there is nothing for them to read. That is a
    broker with no source, which answers every real read `unavailable`, and not one pointed at a
    source that is not there, which would report ready and fail the same reads."""
    _, env = environment_for(environment)
    assert not [name for name in env if name.startswith("BROKER_SOURCE_")]
    broker, _ = service.build(env)
    assert broker.contract_source is None
    answer = broker.invoke(read_call())
    assert (answer.status, answer.reason_code) == ("unavailable", "source_unavailable")


def test_the_same_file_with_the_source_relabelled_synthetic_would_start_which_is_why_the_pipeline_refuses_it(
    service,
):
    """The service trusts the data mark on the configured source. The production pipeline
    refuses a synthetic mark through `check-sources` (see test_pipeline_support.py)."""
    _, env = environment_for(
        "production", [{"name": "pricing", "adapter": "http-contract", "data": "synthetic"}]
    )
    broker, _ = service.build(env)
    assert broker.contract_source is not None and broker.contract_source.synthetic is True


@pytest.mark.parametrize("environment", ["development", "test"])
def test_once_the_mock_is_switched_on_development_and_test_build_the_contract_source_at_its_address(
    service, environment
):
    from workflow_studio_server.broker.source_http import HttpContractSource

    _, env = environment_for(environment, SWITCHED_ON)
    counted = Counting()
    broker, _ = service.build(env, source_transport=counted.transport)
    source = broker.contract_source
    assert isinstance(source, HttpContractSource) and source.name == SOURCE_NAME
    assert source.synthetic is True and source.endpoint == PLACEHOLDER_ADDRESS
    assert counted.requests == [], "building the service calls no source"


def test_production_live_source_refuses_start_without_a_credential_provider(service):
    profile, env = environment_for("production")
    counted = Counting()
    assert profile == "production"
    assert env["BROKER_SOURCE_PRICING_ADAPTER"] == "http-contract"
    assert env["BROKER_SOURCE_PRICING_DATA"] == "live"
    assert env["BROKER_SOURCE_PRICING_URL"] == PLACEHOLDER_ADDRESS
    with pytest.raises(service.SettingError, match="has no provider for either") as refused:
        service.build(env, source_transport=counted.transport)
    message = str(refused.value)
    assert "BROKER_SOURCE_PRICING_DATA" in message and "client credentials" in message
    assert "synthetic" not in message and PLACEHOLDER_ADDRESS not in message
    assert counted.requests == [], "refusing startup calls no source"


def test_the_fixture_cannot_run_in_the_image_that_is_promoted_so_a_fixture_source_stops_the_broker_at_start(
    service, monkeypatch
):
    """06-SPECS.md section 7 has development use the fixture until the mock image exists. The
    promoted image is the production target, which leaves the synthetic generator out, and the same
    digest is deployed to development. So the service refuses the fixture there, at start."""
    exclusions = read(ROOT / "scripts" / "prepare_hosted_dependencies.py")
    for left_out in (
        "workflow_studio_server/mock_source",
        "workflow_studio_synthetic",
        "workflow_studio_server/pricing_v2/fixture_source.py",
    ):
        assert f'"{left_out}"' in exclusions, left_out

    def physically_absent():
        raise ModuleNotFoundError("the production image holds no synthetic generator")

    monkeypatch.setattr("workflow_studio_server.pricing_v2.real.mock_source", physically_absent)
    _, env = environment_for(
        "development", [{"name": "pricing", "adapter": "fixture", "data": "synthetic"}]
    )
    with pytest.raises(service.SettingError) as stopped:
        service.build(env)
    assert "holds no fixture source" in str(stopped.value)


def test_live_data_is_declared_in_production_and_nowhere_else():
    live = [
        environment
        for environment in ("development", "test", "production")
        if any(
            s["data"] == "live"
            for s in json.loads(read(PLATFORM / "parameters" / f"{environment}.json"))[
                "applications"
            ]["sources"]
        )
    ]
    assert live == ["production"]


def read_call(run_kind: str = "real"):
    """A pricing read of one synthetic request, as the broker's one route receives it."""
    from workflow_studio_server.contracts import digest
    from workflow_studio_server.interfaces.broker import Binding, BrokerCall, CallLimits
    from workflow_studio_server.pricing_v2.broker import source_operation
    from workflow_studio_synthetic.cases import build_corpus

    inputs = {"request_id": build_corpus().cases[0].request.acr_id}
    binding = Binding("lab", "run", "admission", "call", 1, digest(inputs), run_kind)
    return BrokerCall(source_operation("request"), inputs, binding, CallLimits(20, 1 << 20, 0))


@pytest.mark.parametrize("environment", ["development", "test"])
def test_once_the_mock_is_on_a_real_read_is_answered_by_it_and_marked_synthetic(
    service, environment
):
    from workflow_studio_server.mock_source import SyntheticPricingSource

    _, env = environment_for(environment, SWITCHED_ON)
    counted = Counting(SyntheticPricingSource())
    broker, _ = service.build(env, source_transport=counted.transport)
    assert counted.requests == []
    answer = broker.invoke(read_call())
    assert answer.status == "ok", answer
    assert answer.observation.answered_by.data == "synthetic"
    assert counted.requests == ["/v1/request"], "one read, one request, no other"


@pytest.mark.parametrize("path", ["/healthz", "/healthz?probe=ready"])
def test_liveness_and_readiness_reach_no_source_even_when_the_source_is_down(service, path):
    from fastapi.testclient import TestClient

    _, env = environment_for("test", SWITCHED_ON)
    counted = Counting()
    broker, app = service.build(env, source_transport=counted.transport)
    assert broker.contract_source is not None, "a source is configured, and is down"
    with TestClient(app) as client:
        assert client.get(path).status_code == 200
    assert counted.requests == [], "no source is called to answer a probe"


def test_a_source_that_is_down_is_unavailable_on_the_call_and_readiness_is_unaffected(service):
    from fastapi.testclient import TestClient

    _, env = environment_for("test", SWITCHED_ON)
    counted = Counting()
    broker, app = service.build(env, source_transport=counted.transport)
    answer = broker.invoke(read_call())
    assert len(counted.requests) == 2, (
        "one attempt and the one more that 06-SPECS.md 4.2 rule 5 allows"
    )
    assert (answer.status, answer.reason_code, answer.output) == (
        "unavailable",
        "source_unavailable",
        None,
    )
    with TestClient(app) as client:
        assert client.get("/healthz?probe=ready").status_code == 200, (
            "a source that is down is never a reason to withhold readiness"
        )


def test_without_a_source_configured_there_is_none_and_a_real_read_fails_closed(service):
    env = synthetic_environment("production", "none")
    broker, _ = service.build(env)
    assert broker.contract_source is None
    answer = broker.invoke(read_call())
    assert (answer.status, answer.reason_code, answer.output) == (
        "unavailable",
        "source_unavailable",
        None,
    )


@pytest.mark.parametrize(
    ("label", "profile", "extra"),
    [
        (
            "an address with no adapter",
            "production",
            {"BROKER_SOURCE_PRICING_URL": PLACEHOLDER_ADDRESS},
        ),
        ("a data mark with no adapter", "production", {"BROKER_SOURCE_PRICING_DATA": "live"}),
        (
            "a source this build does not register",
            "production",
            {"BROKER_SOURCE_SALES_ADAPTER": "http-contract"},
        ),
        (
            "the fixture with an address",
            "development",
            {
                "BROKER_SOURCE_PRICING_ADAPTER": "fixture",
                "BROKER_SOURCE_PRICING_URL": PLACEHOLDER_ADDRESS,
            },
        ),
        (
            "the fixture marked live",
            "development",
            {"BROKER_SOURCE_PRICING_ADAPTER": "fixture", "BROKER_SOURCE_PRICING_DATA": "live"},
        ),
        (
            "the fixture in production",
            "production",
            {"BROKER_SOURCE_PRICING_ADAPTER": "fixture", "BROKER_SOURCE_PRICING_DATA": "synthetic"},
        ),
        (
            "a live contract source while this build has no credential for one",
            "production",
            {
                "BROKER_SOURCE_PRICING_ADAPTER": "http-contract",
                "BROKER_SOURCE_PRICING_URL": PLACEHOLDER_ADDRESS,
                "BROKER_SOURCE_PRICING_DATA": "live",
            },
        ),
        (
            "a live source in development",
            "development",
            {
                "BROKER_SOURCE_PRICING_ADAPTER": "http-contract",
                "BROKER_SOURCE_PRICING_URL": PLACEHOLDER_ADDRESS,
                "BROKER_SOURCE_PRICING_DATA": "live",
            },
        ),
        (
            "a contract source over plain http",
            "production",
            {
                "BROKER_SOURCE_PRICING_ADAPTER": "http-contract",
                "BROKER_SOURCE_PRICING_URL": "http://pricing-source.invalid",
                "BROKER_SOURCE_PRICING_DATA": "synthetic",
            },
        ),
        (
            "a contract source with no data mark",
            "production",
            {
                "BROKER_SOURCE_PRICING_ADAPTER": "http-contract",
                "BROKER_SOURCE_PRICING_URL": PLACEHOLDER_ADDRESS,
            },
        ),
        ("an adapter that does not exist", "production", {"BROKER_SOURCE_PRICING_ADAPTER": "ftp"}),
    ],
)
def test_a_combination_of_source_settings_the_template_must_never_produce_stops_the_service_at_start(
    service, label, profile, extra
):
    model = "scripted" if profile == "development" else "none"
    env = {**synthetic_environment(profile, model), **extra}
    with pytest.raises(service.SettingError):
        service.build(env)


def test_the_brokers_model_and_profile_come_from_the_environments_switches_never_from_a_literal():
    text = strip_comments(read(APPLICATIONS))
    assert "{ name: settingNames.modelAdapter, value: modelAdapter }" in text
    assert "{ name: settingNames.brokerProfile, value: profile }" in text
    block = re.search(
        r"^var brokerSettings = concat\(\[(.*?)^\], modelGatewaySettings",
        text,
        re.MULTILINE | re.DOTALL,
    ).group(1)
    assert "'scripted'" not in block and "'fixture'" not in block
