from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchDeviceClass, SwitchEntity
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from . import CameraUiConfigEntry
from .api import CameraUiApiError
from .coordinator import CameraUiCoordinator
from .entity import (
    CameraUiEntity,
    CameraUiSensorEntity,
    CameraUiSensorSetting,
    async_setup_sensor_platform,
    async_setup_sensor_settings,
)
from .sensor_manager import CameraUiSensorManager
from .sensor_map import sensor_semantics

PARALLEL_UPDATES = 1


async def async_setup_entry(
    hass: HomeAssistant, entry: CameraUiConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    if await coordinator.client.is_admin():
        # servers before privacy mode send no privacy field
        async_add_entities(
            CameraUiPrivacySwitch(coordinator, camera_id)
            for camera_id, camera in coordinator.data.items()
            if "privacy" in camera
        )
    async_setup_sensor_platform(hass, entry, async_add_entities, Platform.SWITCH, CameraUiSwitch)
    async_setup_sensor_settings(hass, entry, async_add_entities, toggle_entities)


def toggle_entities(manager: CameraUiSensorManager, sensor: dict[str, Any]) -> list[CameraUiToggle]:
    return [CameraUiToggle(manager, sensor, name) for name in sensor_semantics(sensor).get("toggles", [])]


class CameraUiPrivacySwitch(CameraUiEntity, SwitchEntity):
    _attr_translation_key = "privacy"

    def __init__(self, coordinator: CameraUiCoordinator, camera_id: str) -> None:
        super().__init__(coordinator, camera_id)
        self._attr_unique_id = f"{camera_id}_privacy"

    @property
    def is_on(self) -> bool:
        return self.privacy_enabled

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set_privacy(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set_privacy(False)

    async def _set_privacy(self, enabled: bool) -> None:
        try:
            camera = await self.coordinator.client.set_privacy(self.camera_data["name"], enabled)
        except CameraUiApiError as err:
            raise HomeAssistantError(f"Privacy mode not changed: {err}") from err
        self.coordinator.async_set_updated_data({**self.coordinator.data, self._camera_id: camera})


class CameraUiSwitch(CameraUiSensorEntity, SwitchEntity):
    @property
    def device_class(self) -> SwitchDeviceClass | None:
        device_class = self._semantics.get("deviceClass")
        return SwitchDeviceClass(device_class) if device_class else None

    @property
    def is_on(self) -> bool:
        return bool(self._properties.get(self._semantics.get("stateProperty", "")))

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_command(self._semantics["commandProperty"], True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_command(self._semantics["commandProperty"], False)


class CameraUiToggle(CameraUiSensorSetting, SwitchEntity):
    @property
    def available(self) -> bool:
        return super().available and self._property in self._semantics.get("toggles", [])

    @property
    def is_on(self) -> bool:
        return bool(self._value)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.async_command(self._property, True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.async_command(self._property, False)
