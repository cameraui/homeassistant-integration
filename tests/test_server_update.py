from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from pytest_homeassistant_custom_component.common import MockEntityPlatform

from custom_components.cameraui.api import CameraUiApiError, CameraUiClient
from custom_components.cameraui.const import DOMAIN
from custom_components.cameraui.update import (
    CameraUiServerUpdateEntity,
    async_setup_entry,
    plugin_update_prefix,
)

from .helpers import make_entry

LEFT_BEHIND = "winpc would no longer connect to camera.ui 2.4.0. Update them first or confirm the update."


class Response:
    def __init__(self, status: int, body: Any) -> None:
        self.status = status
        self._body = body

    async def json(self, content_type: str | None = None) -> Any:
        if isinstance(self._body, Exception):
            raise self._body
        return self._body


class PluginsClient:
    def __init__(self, plugins: list[str], installed: str = "2.6.0") -> None:
        self.plugins = plugins
        self.installed = installed
        self.changed: list[Any] = []
        self.connection: list[Any] = []

    async def get_info(self) -> dict[str, Any]:
        return {"installedVersion": self.installed}

    async def get_server_versions(self) -> dict[str, Any]:
        return {"dist-tags": {"latest": "2.6.0"}}

    async def get_plugins(self) -> list[dict[str, Any]]:
        return [{"pluginName": name, "installedVersion": "1.0.0"} for name in self.plugins]

    async def get_plugin_update(self, name: str) -> dict[str, Any]:
        return {}

    def add_update_callback(self, callback: Any) -> None:
        self.changed.append(callback)

    def on_connection(self, callback: Any) -> None:
        self.connection.append(callback)


class Session:
    def __init__(self, response: Response) -> None:
        self.response = response

    async def request(self, method: str, url: str, **kwargs: Any) -> Response:
        return self.response


async def test_a_refused_request_carries_the_reason_of_the_server() -> None:
    session: Any = Session(Response(409, {"statusCode": 409, "message": LEFT_BEHIND}))
    client = CameraUiClient("cameraui.local", 443, "token", session)

    with pytest.raises(CameraUiApiError) as caught:
        await client.update_server("2.4.0")

    assert caught.value.status == 409
    assert str(caught.value) == f"Request to /server/update returned 409: {LEFT_BEHIND}"


async def test_a_refused_request_without_a_json_body_keeps_the_status() -> None:
    session: Any = Session(Response(502, ValueError("not json")))
    client = CameraUiClient("cameraui.local", 443, "token", session)

    with pytest.raises(CameraUiApiError, match=r"^Request to /server/update returned 502$"):
        await client.update_server("2.4.0")


async def test_a_server_update_the_server_refuses_shows_why_and_does_not_restart() -> None:
    restarts: list[bool] = []

    class Client:
        async def update_server(self, version: str) -> None:
            raise CameraUiApiError(f"Request to /server/update returned 409: {LEFT_BEHIND}", status=409)

        async def restart_server(self) -> None:
            restarts.append(True)

    coordinator = SimpleNamespace(client=Client(), data={"server": {"installed": "2.3.0", "latest": "2.4.0"}})
    entity = CameraUiServerUpdateEntity(coordinator, SimpleNamespace(entry_id="e1"), {}, allow_install=True)  # type: ignore[arg-type]
    entity.async_write_ha_state = lambda: None  # type: ignore[method-assign]

    with pytest.raises(HomeAssistantError, match=LEFT_BEHIND):
        await entity.async_install("2.4.0", backup=False)

    assert restarts == []
    assert entity.in_progress is False


# the coordinator's refresh debouncer outlives the test
@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_an_uninstalled_plugin_takes_its_update_entity_along(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    client = PluginsClient(["onvif", "reolink"])
    entry.runtime_data = SimpleNamespace(coordinator=SimpleNamespace(client=client))
    registry = er.async_get(hass)
    prefix = plugin_update_prefix(entry.entry_id)
    # uninstalled while Home Assistant was down
    registry.async_get_or_create("update", DOMAIN, f"{prefix}aqara", config_entry=entry)

    def plugins() -> set[str]:
        entities = er.async_entries_for_config_entry(registry, entry.entry_id)
        return {
            entity.unique_id.removeprefix(prefix)
            for entity in entities
            if entity.unique_id.startswith(prefix)
        }

    platform = MockEntityPlatform(hass, domain="update", platform_name=DOMAIN)
    platform.config_entry = entry
    await async_setup_entry(hass, entry, platform._async_schedule_add_entities_for_entry)
    await hass.async_block_till_done()
    reolink = registry.async_get_entity_id("update", DOMAIN, f"{prefix}reolink")

    assert plugins() == {"onvif", "reolink"}

    client.plugins = ["onvif"]
    client.changed[0]()
    await hass.async_block_till_done()

    assert plugins() == {"onvif"}
    assert reolink is not None
    assert hass.states.get(reolink) is None


@pytest.mark.parametrize("expected_lingering_timers", [True])
async def test_a_server_updated_elsewhere_drops_its_update_on_reconnect(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.SETUP_IN_PROGRESS)
    client = PluginsClient(["onvif"], installed="2.5.0")
    entry.runtime_data = SimpleNamespace(coordinator=SimpleNamespace(client=client))
    registry = er.async_get(hass)

    platform = MockEntityPlatform(hass, domain="update", platform_name=DOMAIN)
    platform.config_entry = entry
    await async_setup_entry(hass, entry, platform._async_schedule_add_entities_for_entry)
    await hass.async_block_till_done()
    server = registry.async_get_entity_id("update", DOMAIN, f"{entry.entry_id}_server_update")
    onvif = registry.async_get_entity_id("update", DOMAIN, f"{plugin_update_prefix(entry.entry_id)}onvif")
    assert server is not None
    assert hass.states.get(server).state == "on"  # type: ignore[union-attr]

    # restarted on 2.6.0 from the camera.ui interface, plugins not loaded yet
    client.installed = "2.6.0"
    client.plugins = []
    for callback in client.connection:
        callback(True)
    await hass.async_block_till_done()

    assert hass.states.get(server).state == "off"  # type: ignore[union-attr]
    assert onvif is not None
    assert registry.async_get(onvif) is not None
