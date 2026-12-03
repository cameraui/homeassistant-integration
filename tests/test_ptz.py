from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.cameraui.const import DOMAIN
from custom_components.cameraui.coordinator import CameraUiCoordinator
from custom_components.cameraui.ptz import SERVICE_PTZ, async_setup_ptz_service
from custom_components.cameraui.sensor_manager import CameraUiSensorManager

from .helpers import FakeEventsClient, make_entry


def ptz(sensor_id: str, plugin_id: str) -> dict[str, Any]:
    return {
        "id": sensor_id,
        "pluginId": plugin_id,
        "type": "ptz",
        "name": sensor_id,
        "displayName": sensor_id,
        "shortName": sensor_id,
        "connected": True,
        "exposed": True,
        "assignedCameraIds": ["cam1"],
        "properties": {},
    }


async def setup_chosen(hass: HomeAssistant, slot: dict[str, Any] | None) -> tuple[FakeEventsClient, str]:
    entry = make_entry()
    entry.add_to_hass(hass)
    client = FakeEventsClient()
    client.sensors = {item["id"]: item for item in (ptz("ptz_onvif", "onvif"), ptz("ptz_ha", "ha"))}
    coordinator = CameraUiCoordinator(hass, entry, client)  # type: ignore[arg-type]
    assignments = {"ptz": slot} if slot else {}
    coordinator.data = {"cam1": {"_id": "cam1", "name": "Front", "assignments": assignments}}
    manager = CameraUiSensorManager(hass, coordinator)
    await manager.async_setup()
    entry.runtime_data = SimpleNamespace(coordinator=coordinator, sensor_manager=manager)
    camera = er.async_get(hass).async_get_or_create("camera", DOMAIN, "cam1", config_entry=entry)
    async_setup_ptz_service(hass)
    return client, camera.entity_id


async def test_ptz_service_commands_the_ptz_sensor_of_a_targeted_camera(hass: HomeAssistant) -> None:
    entry = make_entry()
    entry.add_to_hass(hass)
    commands: list[tuple[str, str, Any]] = []

    class Manager:
        def chosen_sensor(self, camera_id: str, sensor_type: str) -> dict[str, Any] | None:
            return {"id": f"ptz_{camera_id}"} if sensor_type == "ptz" else None

        async def async_command(self, sensor_id: str, prop: str, value: Any) -> None:
            commands.append((sensor_id, prop, value))

    entry.runtime_data = SimpleNamespace(sensor_manager=Manager())
    camera = er.async_get(hass).async_get_or_create("camera", DOMAIN, "cam1", config_entry=entry)
    async_setup_ptz_service(hass)

    await hass.services.async_call(
        DOMAIN, SERVICE_PTZ, {"entity_id": camera.entity_id, "action": "home"}, blocking=True
    )
    assert commands == [("ptz_cam1", "home", True)]


async def test_ptz_service_without_a_ptz_camera_is_rejected(hass: HomeAssistant) -> None:
    async_setup_ptz_service(hass)
    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, SERVICE_PTZ, {"entity_id": "camera.nothing", "action": "stop"}, blocking=True
        )


async def test_ptz_service_steers_the_ptz_the_camera_uses(hass: HomeAssistant) -> None:
    client, entity_id = await setup_chosen(hass, {"id": "ha", "name": "Home Assistant", "sensorId": "ptz_ha"})

    await hass.services.async_call(
        DOMAIN, SERVICE_PTZ, {"entity_id": entity_id, "action": "home"}, blocking=True
    )

    assert client.commands == [("ptz_ha", "home", True)]


async def test_ptz_service_refuses_a_camera_without_a_chosen_ptz(hass: HomeAssistant) -> None:
    client, entity_id = await setup_chosen(hass, None)

    with pytest.raises(ServiceValidationError):
        await hass.services.async_call(
            DOMAIN, SERVICE_PTZ, {"entity_id": entity_id, "action": "home"}, blocking=True
        )
    assert client.commands == []


async def test_ptz_service_takes_the_ptz_of_the_named_plugin_from_an_older_server(
    hass: HomeAssistant,
) -> None:
    client, entity_id = await setup_chosen(hass, {"id": "onvif", "name": "ONVIF"})

    await hass.services.async_call(
        DOMAIN, SERVICE_PTZ, {"entity_id": entity_id, "action": "home"}, blocking=True
    )

    assert client.commands == [("ptz_onvif", "home", True)]
