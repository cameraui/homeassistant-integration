from __future__ import annotations

import re
from collections.abc import Callable, Sequence
from enum import IntFlag
from functools import partial
from typing import TYPE_CHECKING, Any

from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity import Entity
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import (
    DOMAIN,
    signal_connection,
    signal_sensor_assigned,
    signal_sensor_new,
    signal_sensor_remove,
    signal_sensor_semantics,
    signal_sensor_update,
)
from .coordinator import CameraUiCoordinator
from .devices import async_get_device, async_remove_device_if_empty, async_set_via_device
from .sensor_manager import CameraUiSensorManager
from .sensor_map import sensor_platform

if TYPE_CHECKING:
    from . import CameraUiConfigEntry

DEVICE_FIELDS = ("name", "manufacturer", "model", "sw_version", "serial_number")
TEMPERATURE_PROPERTIES = (
    "temperature_unit",
    "current_temperature",
    "target_temperature",
    "target_temperature_low",
    "target_temperature_high",
)


def suggested_area(room: str | None) -> str | None:
    # Default collects whatever has no room of its own, it is no place in the home
    return room if room and room != "Default" else None


class CameraUiEntity(CoordinatorEntity[CameraUiCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: CameraUiCoordinator, camera_id: str) -> None:
        super().__init__(coordinator)
        self._camera_id = camera_id
        self._connected = True
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, camera_id)},
            name=self.camera_data.get("name", camera_id),
            manufacturer="camera.ui",
            configuration_url=coordinator.client.base_url,
            suggested_area=suggested_area(self.camera_data.get("room")),
        )

    @property
    def camera_data(self) -> dict[str, Any]:
        return self.coordinator.data.get(self._camera_id, {})

    @property
    def privacy_enabled(self) -> bool:
        return bool(self.camera_data.get("privacy", {}).get("enabled"))

    @property
    def available(self) -> bool:
        return super().available and self._connected and self._camera_id in self.coordinator.data

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal_connection(self.coordinator.config_entry.entry_id), self._handle_connection
            )
        )

    @callback
    def _handle_connection(self, connected: bool) -> None:
        self._connected = connected
        self.async_write_ha_state()


class CameraUiSensorEntity(Entity):
    _attr_has_entity_name = True
    _attr_should_poll = False
    _block = ""

    def __init__(self, manager: CameraUiSensorManager, sensor: dict[str, Any]) -> None:
        self._manager = manager
        self._sensor_id = sensor["id"]
        self._connected = True
        self._attr_unique_id = self._sensor_id

        assigned = sensor.get("assignedCameraIds", [])
        # camera hardware sits on the camera device
        self._camera_id: str | None = (
            assigned[0] if sensor.get("assignmentLocked") and len(assigned) == 1 else None
        )
        self._attr_device_info = DeviceInfo(**self._device_fields(sensor))

    @property
    def _sensor(self) -> dict[str, Any] | None:
        return self._manager.get_sensor(self._sensor_id)

    @property
    def name(self) -> str | None:
        # None takes the device name, live so a rename in the UI lands on the existing entity
        sensor = self._sensor
        if not sensor:
            return None
        if self._camera_id:
            return sensor.get("displayName") or None
        if sensor.get("device") and not sensor.get("primary"):
            return sensor.get("shortName") or sensor.get("displayName") or None
        return None

    @property
    def icon(self) -> str | None:
        return self._semantics.get("icon")

    @property
    def _semantics(self) -> dict[str, Any]:
        sensor = self._sensor
        return (sensor.get("semantics") or {}) if sensor else {}

    @property
    def _properties(self) -> dict[str, Any]:
        sensor = self._sensor
        return sensor.get("properties", {}) if sensor else {}

    @property
    def _state(self) -> Any:
        return self._properties.get(self._semantics.get("stateProperty", ""))

    @property
    def available(self) -> bool:
        sensor = self._sensor
        return (
            self._connected
            and sensor is not None
            and sensor.get("connected", True)
            and sensor.get("sourceState") not in ("unavailable", "removed")
        )

    async def async_added_to_hass(self) -> None:
        self.async_on_remove(
            async_dispatcher_connect(self.hass, signal_sensor_update(self._sensor_id), self._handle_update)
        )
        self.async_on_remove(
            async_dispatcher_connect(self.hass, signal_sensor_remove(self._sensor_id), self._handle_remove)
        )
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, signal_connection(self._manager.entry_id), self._handle_connection
            )
        )

    @callback
    def _handle_update(self) -> None:
        if not self._camera_id:
            self._sync_device()
        self.async_write_ha_state()

    def _device_fields(self, sensor: dict[str, Any]) -> dict[str, Any]:
        if self._camera_id:
            return {"identifiers": {(DOMAIN, self._camera_id)}, "manufacturer": "camera.ui"}
        if device := sensor.get("device"):
            return {
                "identifiers": {(DOMAIN, f"device_{device['id']}")},
                "name": device.get("name"),
                "manufacturer": device.get("manufacturer") or "camera.ui",
                "model": device.get("model") or sensor.get("pluginName"),
                "sw_version": device.get("firmware"),
                "serial_number": device.get("serialNumber"),
                "suggested_area": suggested_area(sensor.get("room")),
            }
        fields = {
            "identifiers": {(DOMAIN, f"sensor_{self._sensor_id}")},
            "name": sensor.get("displayName") or sensor.get("name"),
            "manufacturer": "camera.ui",
            "model": sensor.get("pluginName"),
            "suggested_area": suggested_area(sensor.get("room")),
        }
        # linked below the camera when there is exactly one
        assigned = sensor.get("assignedCameraIds", [])
        if len(assigned) == 1:
            async_set_via_device(self._manager.hass, fields, (DOMAIN, assigned[0]), self._manager.entry_id)
        return fields

    @callback
    def _sync_device(self) -> None:
        sensor = self._sensor
        entry = self.registry_entry
        if not sensor or not entry:
            return
        fields = self._device_fields(sensor)
        device = async_get_device(self.hass, next(iter(fields["identifiers"])), self._manager.entry_id)
        if device is None or device.id != entry.device_id:
            self._move_to_device(fields, entry.device_id)
            return
        changes = {
            key: fields[key] for key in DEVICE_FIELDS if key in fields and getattr(device, key) != fields[key]
        }
        if changes:
            dr.async_get(self.hass).async_update_device(device.id, **changes)

    @callback
    def _move_to_device(self, fields: dict[str, Any], previous_device_id: str | None) -> None:
        device = dr.async_get(self.hass).async_get_or_create(config_entry_id=self._manager.entry_id, **fields)
        er.async_get(self.hass).async_update_entity(self.entity_id, device_id=device.id)
        if previous_device_id:
            async_remove_device_if_empty(self.hass, previous_device_id)

    @callback
    def _handle_connection(self, connected: bool) -> None:
        self._connected = connected
        self.async_write_ha_state()

    async def _handle_remove(self) -> None:
        # drop from the registry too, else HA keeps it as an unavailable ghost
        registry = er.async_get(self.hass)
        if self.entity_id and registry.async_get(self.entity_id):
            registry.async_remove(self.entity_id)
        else:
            await self.async_remove(force_remove=True)

    def _is(self, name: str) -> bool:
        expected = self._semantics.get("states", {}).get(name)
        return expected is not None and self._state == expected

    def _spec(self, property_name: str) -> dict[str, Any]:
        specs = (self._sensor or {}).get("propertySpecs") or {}
        return specs.get(property_name) or {}

    @property
    def _parts(self) -> dict[str, str]:
        parts: dict[str, str] = self._semantics.get(self._block) or {}
        return parts

    def _read(self, part: str) -> Any:
        property_name = self._parts.get(part)
        return self._properties.get(property_name) if property_name else None

    def _part_spec(self, part: str) -> dict[str, Any]:
        return self._spec(self._parts.get(part, ""))

    async def async_command(self, property_name: str, value: Any) -> None:
        await self._manager.async_command(self._sensor_id, property_name, value)


class CameraUiOpenCloseEntity(CameraUiSensorEntity):
    @property
    def is_closed(self) -> bool | None:
        return None if self._state is None else self._is("closed")

    @property
    def is_opening(self) -> bool:
        return self._is("opening")

    @property
    def is_closing(self) -> bool:
        return self._is("closing")


class CameraUiCommandEntity(CameraUiSensorEntity):
    @property
    def _commands(self) -> dict[str, str]:
        return self._semantics.get("commands") or {}

    def _command_features[F: IntFlag](self, features: dict[str, F], base: F) -> F:
        for command, feature in features.items():
            if command in self._commands:
                base |= feature
        return base

    async def _send(self, command: str) -> None:
        await self.async_command(self._semantics["commandProperty"], self._commands[command])


class CameraUiSensorSetting(CameraUiSensorEntity):
    def __init__(self, manager: CameraUiSensorManager, sensor: dict[str, Any], property_name: str) -> None:
        super().__init__(manager, sensor)
        self._property = property_name
        self._attr_unique_id = f"{self._sensor_id}_{property_name}"

    @property
    def name(self) -> str | None:
        base = super().name
        label = re.sub(r"(?<!^)(?=[A-Z])", " ", self._property).capitalize()
        return f"{base} {label}" if base else label

    @property
    def icon(self) -> str | None:
        return None

    @property
    def entity_category(self) -> EntityCategory | None:
        return EntityCategory.CONFIG if self._property in self._semantics.get("configuration", []) else None

    @property
    def _value(self) -> Any:
        return self._properties.get(self._property)


def choice_value(choices: list[dict[str, Any]], label: str, kind: str) -> Any:
    # HA's services take any string here and do not check it against the offered list
    value = next((choice["value"] for choice in choices if choice["label"] == label), None)
    if value is None:
        available = ", ".join(choice["label"] for choice in choices)
        raise ServiceValidationError(f"Unknown {kind} {label}, available: {available}")
    return value


def add_legacy_temperature_properties(cls: type[Entity], base: type[Entity]) -> None:
    # Home Assistant before 2026.11 reads the temperatures without the native_ prefix
    if hasattr(base, "native_current_temperature"):
        return
    for name in TEMPERATURE_PROPERTIES:
        if (prop := vars(cls).get(f"native_{name}")) is not None:
            setattr(cls, name, prop)


def async_setup_sensor_platform(
    hass: HomeAssistant,
    entry: CameraUiConfigEntry,
    async_add_entities: AddEntitiesCallback,
    platform: Platform,
    factory: Callable[[CameraUiSensorManager, dict[str, Any]], CameraUiSensorEntity],
) -> None:
    manager = entry.runtime_data.sensor_manager

    @callback
    def add_sensor(sensor: dict[str, Any]) -> None:
        if sensor_platform(sensor) is platform:
            async_add_entities([factory(manager, sensor)])

    for sensor in manager.sensors_for_platform(platform):
        add_sensor(sensor)

    entry.async_on_unload(async_dispatcher_connect(hass, signal_sensor_new(entry.entry_id), add_sensor))


def async_setup_sensor_settings(
    hass: HomeAssistant,
    entry: CameraUiConfigEntry,
    async_add_entities: AddEntitiesCallback,
    factory: Callable[[CameraUiSensorManager, dict[str, Any]], Sequence[CameraUiSensorSetting]],
) -> None:
    manager = entry.runtime_data.sensor_manager
    created: set[str] = set()

    # a setting can show up after its sensor, when the plugin reports what the device has
    @callback
    def add_for(sensor: dict[str, Any]) -> None:
        entities = [entity for entity in factory(manager, sensor) if entity.unique_id not in created]
        for entity in entities:
            unique_id = str(entity.unique_id)
            created.add(unique_id)
            entity.async_on_remove(partial(created.discard, unique_id))
        if entities:
            async_add_entities(entities)

    for sensor in manager.sensors:
        add_for(sensor)

    entry.async_on_unload(async_dispatcher_connect(hass, signal_sensor_new(entry.entry_id), add_for))
    entry.async_on_unload(async_dispatcher_connect(hass, signal_sensor_semantics(entry.entry_id), add_for))


def async_setup_detection_entities(
    hass: HomeAssistant,
    entry: CameraUiConfigEntry,
    async_add_entities: AddEntitiesCallback,
    sensor_type: str,
    factory: Callable[[str], Sequence[Entity]],
) -> None:
    manager = entry.runtime_data.sensor_manager
    coordinator = entry.runtime_data.coordinator
    created: set[str] = set()

    @callback
    def add_for(camera_id: str) -> None:
        if camera_id in created or camera_id not in coordinator.data:
            return
        created.add(camera_id)
        async_add_entities(factory(camera_id))

    for camera_id in manager.cameras_with_sensor_type(sensor_type):
        add_for(camera_id)

    @callback
    def on_new(sensor: dict[str, Any]) -> None:
        if sensor.get("type") == sensor_type:
            for camera_id in sensor.get("assignedCameraIds", []):
                add_for(camera_id)

    entry.async_on_unload(async_dispatcher_connect(hass, signal_sensor_new(entry.entry_id), on_new))
    entry.async_on_unload(async_dispatcher_connect(hass, signal_sensor_assigned(entry.entry_id), on_new))
