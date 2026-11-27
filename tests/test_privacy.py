from __future__ import annotations

from collections.abc import Iterable
from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.components.camera import CameraEntityFeature
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from pytest_homeassistant_custom_component.common import MockEntityPlatform

from custom_components.cameraui import switch
from custom_components.cameraui.api import CameraUiApiError
from custom_components.cameraui.camera import CameraUiCamera
from custom_components.cameraui.const import DOMAIN
from custom_components.cameraui.coordinator import CameraUiCoordinator
from custom_components.cameraui.sensor_manager import CameraUiSensorManager

from .helpers import FakeEventsClient, make_entry


class PrivacyClient(FakeEventsClient):
    def __init__(self, admin: bool) -> None:
        super().__init__()
        self.admin = admin
        self.patches: list[tuple[str, bool]] = []
        self.refuse = False

    async def set_privacy(self, camera_name: str, enabled: bool) -> dict[str, Any]:
        if self.refuse:
            raise CameraUiApiError("Request to /cameras/Front returned 500", status=500)
        self.patches.append((camera_name, enabled))
        return camera("cam1", "Front", enabled=enabled)

    async def get_rtsp_sources(self, camera_name: str) -> list[dict[str, Any]]:
        return [{"role": "high-resolution", "url": f"rtsp://127.0.0.1:2001/{camera_name}"}]


def camera(camera_id: str, name: str, enabled: bool = False) -> dict[str, Any]:
    return {"_id": camera_id, "name": name, "privacy": {"enabled": enabled, "pauseRecording": False}}


async def setup(
    hass: HomeAssistant, client: PrivacyClient, *cameras: dict[str, Any]
) -> tuple[CameraUiCoordinator, dict[str, Entity]]:
    entry = make_entry()
    entry.add_to_hass(hass)
    coordinator = CameraUiCoordinator(hass, entry, client)  # type: ignore[arg-type]
    coordinator.data = {item["_id"]: item for item in cameras}
    manager = CameraUiSensorManager(hass, coordinator)
    await manager.async_setup()
    entry.runtime_data = SimpleNamespace(coordinator=coordinator, sensor_manager=manager)

    platform = MockEntityPlatform(hass, domain="switch", platform_name=DOMAIN)
    platform.config_entry = entry
    await platform.platform_data.async_load_translations()
    entities: dict[str, Entity] = {}

    def add(new: Iterable[Entity], update_before_add: bool = False) -> None:
        added = list(new)
        entities.update({str(entity.unique_id): entity for entity in added})
        hass.async_create_task(platform.async_add_entities(added))

    await switch.async_setup_entry(hass, entry, add)
    await hass.async_block_till_done()
    return coordinator, entities


def state(hass: HomeAssistant, unique_id: str) -> Any:
    entity_id = er.async_get(hass).async_get_entity_id("switch", DOMAIN, unique_id)
    assert entity_id
    current = hass.states.get(entity_id)
    assert current
    return current


async def test_privacy_mode_is_a_switch_that_follows_the_camera(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    client = PrivacyClient(admin=True)
    old_server = {"_id": "cam2", "name": "Back"}
    coordinator, entities = await setup(hass, client, camera("cam1", "Front"), old_server)

    assert list(entities) == ["cam1_privacy"]
    assert state(hass, "cam1_privacy").state == "off"
    assert state(hass, "cam1_privacy").attributes["friendly_name"] == "Front Privacy mode"

    coordinator.async_set_updated_data({**coordinator.data, "cam1": camera("cam1", "Front", enabled=True)})
    await hass.async_block_till_done()
    assert state(hass, "cam1_privacy").state == "on"

    await entities["cam1_privacy"].async_turn_off()  # type: ignore[attr-defined]
    await hass.async_block_till_done()
    assert client.patches == [("Front", False)]
    assert state(hass, "cam1_privacy").state == "off"
    await coordinator.async_shutdown()


async def test_a_refused_privacy_change_shows_why(hass: HomeAssistant) -> None:
    client = PrivacyClient(admin=True)
    coordinator, entities = await setup(hass, client, camera("cam1", "Front"))
    client.refuse = True

    with pytest.raises(HomeAssistantError, match="returned 500"):
        await entities["cam1_privacy"].async_turn_on()  # type: ignore[attr-defined]

    assert state(hass, "cam1_privacy").state == "off"
    await coordinator.async_shutdown()


async def test_only_an_admin_account_gets_the_privacy_switch(hass: HomeAssistant) -> None:
    _, entities = await setup(hass, PrivacyClient(admin=False), camera("cam1", "Front"))

    assert entities == {}
    assert er.async_get(hass).async_get_entity_id("switch", DOMAIN, "cam1_privacy") is None


class PreloadedStream:
    def __init__(self) -> None:
        self.dynamic_stream_settings = SimpleNamespace(preload_stream=True)
        self.stopped_while_preloading: bool | None = None

    async def stop(self) -> None:
        self.stopped_while_preloading = self.dynamic_stream_settings.preload_stream


async def test_privacy_mode_ends_a_preloaded_stream(hass: HomeAssistant) -> None:
    coordinator, _ = await setup(hass, PrivacyClient(admin=True), camera("cam1", "Front"))
    entity = CameraUiCamera(coordinator, "cam1")
    entity.hass = hass
    entity.async_write_ha_state = lambda: None  # type: ignore[method-assign]
    stream = PreloadedStream()
    entity.stream = stream  # type: ignore[assignment]

    entity._handle_coordinator_update()
    assert entity.stream is stream
    assert await entity.stream_source() == "rtsp://127.0.0.1:2001/Front"

    coordinator.data = {"cam1": camera("cam1", "Front", enabled=True)}
    entity._handle_coordinator_update()
    await hass.async_block_till_done()

    assert entity.stream is None
    assert stream.stopped_while_preloading is False
    assert await entity.stream_source() is None
    assert await entity.async_create_stream() is None
    await coordinator.async_shutdown()


async def test_a_disabled_camera_gives_no_stream(hass: HomeAssistant) -> None:
    coordinator, _ = await setup(
        hass, PrivacyClient(admin=True), {**camera("cam1", "Front"), "disabled": True}
    )
    entity = CameraUiCamera(coordinator, "cam1")

    assert entity.supported_features == CameraEntityFeature(0)
    assert await entity.stream_source() is None
    await coordinator.async_shutdown()
