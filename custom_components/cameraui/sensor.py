from __future__ import annotations

import logging
from collections.abc import Callable
from datetime import datetime, timedelta
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import EntityCategory, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.dispatcher import async_dispatcher_connect
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity, DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from . import CameraUiConfigEntry
from .api import CameraUiApiError, CameraUiAuthError, CameraUiClient
from .const import DOMAIN, SIGNAL_DETECTION
from .coordinator import CameraUiCoordinator
from .devices import server_device
from .entity import (
    CameraUiEntity,
    CameraUiSensorEntity,
    CameraUiSensorSetting,
    async_setup_detection_entities,
    async_setup_sensor_platform,
    async_setup_sensor_settings,
)
from .sensor_manager import CameraUiSensorManager
from .sensor_map import sensor_semantics

_LOGGER = logging.getLogger(__name__)

PARALLEL_UPDATES = 0

USAGE_SCAN_INTERVAL = timedelta(minutes=5)

# camera.ui detector type -> entity key / translation_key
DETECTION_VALUE_SENSORS = [
    ("face", "face"),
    ("licensePlate", "license_plate"),
    ("classifier", "classification"),
]

ASSISTANT_USAGE_SENSORS = (
    SensorEntityDescription(
        key="cost",
        translation_key="assistant_cost",
        device_class=SensorDeviceClass.MONETARY,
        native_unit_of_measurement="USD",
        state_class=SensorStateClass.TOTAL,
        suggested_display_precision=2,
    ),
    SensorEntityDescription(
        key="tokens",
        translation_key="assistant_tokens",
        native_unit_of_measurement="tokens",
        state_class=SensorStateClass.TOTAL,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant, entry: CameraUiConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_setup_sensor_platform(hass, entry, async_add_entities, Platform.SENSOR, CameraUiMeasurement)
    async_setup_sensor_settings(hass, entry, async_add_entities, reading_entities)

    def make_factory(kind: str) -> Callable[[str], list[CameraUiDetectionValueSensor]]:
        def factory(camera_id: str) -> list[CameraUiDetectionValueSensor]:
            return [CameraUiDetectionValueSensor(coordinator, camera_id, kind)]

        return factory

    for sensor_type, kind in DETECTION_VALUE_SENSORS:
        async_setup_detection_entities(hass, entry, async_add_entities, sensor_type, make_factory(kind))

    if await coordinator.client.is_admin():
        await async_setup_assistant_usage(hass, entry, async_add_entities)


async def async_setup_assistant_usage(
    hass: HomeAssistant, entry: CameraUiConfigEntry, async_add_entities: AddEntitiesCallback
) -> None:
    client = entry.runtime_data.coordinator.client
    status = await client.get_assistant_status()
    if status is None:
        return
    usage = CameraUiAssistantUsageCoordinator(hass, entry, client)
    await usage.async_refresh()
    enabled = status.get("state") != "disabled"
    async_add_entities(
        CameraUiAssistantUsage(usage, entry.entry_id, description, enabled)
        for description in ASSISTANT_USAGE_SENSORS
    )


def reading_entities(manager: CameraUiSensorManager, sensor: dict[str, Any]) -> list[CameraUiReading]:
    return [
        CameraUiReading(manager, sensor, reading) for reading in sensor_semantics(sensor).get("readings", [])
    ]


def sensor_device_class(raw: str | None) -> SensorDeviceClass | None:
    try:
        return SensorDeviceClass(raw) if raw else None
    except ValueError:
        return None


class CameraUiMeasurement(CameraUiSensorEntity, SensorEntity):
    @property
    def device_class(self) -> SensorDeviceClass | None:
        return sensor_device_class(self._semantics.get("deviceClass"))

    @property
    def translation_key(self) -> str | None:
        # a level names its states, they are translated under the property
        return self._semantics.get("stateProperty") if self._is_level else None

    @property
    def state_class(self) -> SensorStateClass | None:
        return None if self._is_level else SensorStateClass.MEASUREMENT

    @property
    def options(self) -> list[str] | None:
        return (
            [str(value) for value in self._semantics.get("states", {}).values()] if self._is_level else None
        )

    @property
    def native_unit_of_measurement(self) -> str | None:
        return self._semantics.get("unit")

    @property
    def entity_category(self) -> EntityCategory | None:
        return EntityCategory.DIAGNOSTIC if self._semantics.get("diagnostic") else None

    @property
    def native_value(self) -> float | str | None:
        value = self._properties.get(self._semantics.get("stateProperty", ""))
        if self._is_level:
            return value if isinstance(value, str) and value else None
        return value if isinstance(value, (int, float)) else None

    @property
    def _is_level(self) -> bool:
        return self.device_class is SensorDeviceClass.ENUM


class CameraUiReading(CameraUiSensorSetting, SensorEntity):
    _attr_state_class = SensorStateClass.MEASUREMENT

    def __init__(
        self, manager: CameraUiSensorManager, sensor: dict[str, Any], reading: dict[str, Any]
    ) -> None:
        super().__init__(manager, sensor, reading["property"])
        self._attr_device_class = sensor_device_class(reading.get("deviceClass"))
        self._attr_native_unit_of_measurement = reading.get("unit")

    @property
    def name(self) -> str | None:
        # HA names a reading after its device class, like MQTT discovery does
        return self._device_class_name if self.device_class else super().name

    @property
    def available(self) -> bool:
        readings = self._semantics.get("readings", [])
        return super().available and any(reading["property"] == self._property for reading in readings)

    @property
    def native_value(self) -> float | None:
        value = self._value
        return value if isinstance(value, (int, float)) else None


class CameraUiDetectionValueSensor(CameraUiEntity, SensorEntity):
    def __init__(self, coordinator: CameraUiCoordinator, camera_id: str, kind: str) -> None:
        super().__init__(coordinator, camera_id)
        self._kind = kind
        self._attr_unique_id = f"{camera_id}_{kind}"
        self._attr_translation_key = kind
        self._detections: list[dict[str, Any]] = []

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            async_dispatcher_connect(
                self.hass, f"{SIGNAL_DETECTION}_{self._camera_id}", self._handle_detection
            )
        )

    def _matches(self, attribute_type: str | None) -> bool:
        if self._kind == "face":
            return attribute_type == "face"
        if self._kind == "license_plate":
            return attribute_type == "license_plate"
        return attribute_type not in ("face", "license_plate")

    @callback
    def _handle_detection(self, message: dict[str, Any]) -> None:
        self._detections = [a for a in message.get("attributes", []) if self._matches(a.get("type"))]
        self.async_write_ha_state()

    @property
    def native_value(self) -> str | None:
        return ", ".join(a["label"] for a in self._detections) or None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {"detections": self._detections}


class CameraUiAssistantUsageCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, entry: CameraUiConfigEntry, client: CameraUiClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_assistant_usage",
            update_interval=USAGE_SCAN_INTERVAL,
            config_entry=entry,
        )
        self.client = client

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            rows = await self.client.get_assistant_usage()
        except CameraUiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except CameraUiApiError as err:
            raise UpdateFailed(str(err)) from err

        # camera.ui counts per calendar month in UTC
        month_start = dt_util.utcnow().replace(day=1, hour=0, minute=0, second=0, microsecond=0)
        month = month_start.strftime("%Y-%m")
        current = [row for row in rows if row["month"] == month]
        tokens = sum(row["promptTokens"] + row["completionTokens"] for row in current)
        since = max(month_start, self.data["since"]) if self.data else month_start
        if self.data and since == self.data["since"] and tokens < self.data["tokens"]:
            # the usage was reset in camera.ui
            since = dt_util.utcnow()
        return {
            "since": since,
            "cost": round(sum(row["costUsd"] for row in current), 6),
            "tokens": tokens,
        }


class CameraUiAssistantUsage(CoordinatorEntity[CameraUiAssistantUsageCoordinator], SensorEntity):
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: CameraUiAssistantUsageCoordinator,
        entry_id: str,
        description: SensorEntityDescription,
        enabled: bool,
    ) -> None:
        super().__init__(coordinator)
        self.entity_description = description
        self._attr_unique_id = f"{entry_id}_assistant_{description.key}"
        self._attr_device_info = server_device(entry_id)
        self._attr_entity_registry_enabled_default = enabled

    @property
    def native_value(self) -> float:
        return self.coordinator.data[self.entity_description.key]

    @property
    def last_reset(self) -> datetime:
        return self.coordinator.data["since"]
