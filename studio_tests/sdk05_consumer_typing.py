"""Static regression for existing SDK dictionary fields. Check with strict mypy."""

from typing import Any, assert_type

from workflow_studio_sdk import AsyncClient, Client


def sync_consumer(client: Client, workflow_id: str, bundle_json: str) -> None:
    release = client.publish(workflow_id, 1)
    assert_type(release["created_at"], str)
    assert_type(release["material"], dict[str, Any])
    for run in client.history():
        assert_type(run["version"], int)
        assert_type(run["created_at"], str)
        assert_type(run["reason"], dict[str, str] | None)
    preview = client.preview_import(bundle_json)
    assert_type(preview["tests"], list[dict[str, Any]])
    for operation in client.catalog():
        assert_type(operation["request_schema"], dict[str, Any])
        assert_type(operation["response_schema"], dict[str, Any])
        assert_type(operation["endpoint"], str)


async def async_consumer(client: AsyncClient, workflow_id: str, bundle_json: str) -> None:
    release = await client.publish(workflow_id, 1)
    assert_type(release["created_at"], str)
    assert_type(release["material"], dict[str, Any])
    for run in await client.history():
        assert_type(run["version"], int)
        assert_type(run["created_at"], str)
        assert_type(run["reason"], dict[str, str] | None)
    preview = await client.preview_import(bundle_json)
    assert_type(preview["tests"], list[dict[str, Any]])
    for operation in await client.catalog():
        assert_type(operation["request_schema"], dict[str, Any])
        assert_type(operation["response_schema"], dict[str, Any])
        assert_type(operation["endpoint"], str)
