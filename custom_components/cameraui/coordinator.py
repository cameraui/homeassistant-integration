from __future__ import annotations

import logging
from datetime import timedelta
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import CameraUiApiError, CameraUiAuthError, CameraUiClient
from .const import DOMAIN, EVENT_CAMERAUI, SIGNAL_ACTIVITY, SIGNAL_DETECTION, signal_connection

if TYPE_CHECKING:
    from . import CameraUiConfigEntry

_LOGGER = logging.getLogger(__name__)

UPDATE_INTERVAL = timedelta(seconds=60)
NO_ACTIVITY: dict[str, Any] = {"motion": False, "objects": [], "attributes": []}


class CameraUiCoordinator(DataUpdateCoordinator[dict[str, dict[str, Any]]]):
    config_entry: CameraUiConfigEntry

    def __init__(self, hass: HomeAssistant, entry: CameraUiConfigEntry, client: CameraUiClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
            config_entry=entry,
        )
        self.client = client
        self._detections: dict[str, dict[str, Any]] = {}
        self._activity: dict[str, dict[str, Any]] = {}
        self._server_reports_active = False
        self._server_reports_activity = False
        client.on_detection(self._handle_detection)
        client.on_activity(self._handle_activity)
        client.on_subscribed(self._handle_subscribed)
        client.on_connection(self._handle_connection)

    @property
    def reports_activity(self) -> bool:
        return self._server_reports_activity

    def activity(self, camera_id: str) -> dict[str, Any]:
        return self._activity.get(camera_id, NO_ACTIVITY)

    async def _async_update_data(self) -> dict[str, dict[str, Any]]:
        try:
            cameras = await self.client.get_cameras()
        except CameraUiAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except CameraUiApiError as err:
            raise UpdateFailed(str(err)) from err

        data = {camera["_id"]: camera for camera in cameras}
        self._remove_stale_devices(data)
        return data

    @callback
    def _remove_stale_devices(self, cameras: dict[str, dict[str, Any]]) -> None:
        registry = dr.async_get(self.hass)
        entry_id = self.config_entry.entry_id
        for device in dr.async_entries_for_config_entry(registry, entry_id):
            camera_id = next(
                (ident for domain, ident in device.identifiers if domain == DOMAIN),
                None,
            )
            # sensor_* devices belong to the sensor manager, server_* is the hub
            if camera_id and not camera_id.startswith(("sensor_", "server_")) and camera_id not in cameras:
                _LOGGER.debug("Removing device for deleted camera %s", camera_id)
                registry.async_remove_device(device.id)

    def _handle_detection(self, message: dict[str, Any]) -> None:
        event = message.get("event", {})
        camera_id = event.get("cameraId")
        if not camera_id:
            return

        msg_type = message.get("type")
        state = self._detections.get(camera_id)
        if state and state["event"].get("id") != event.get("id"):
            # the end of the tracked event fell into a socket outage
            self._end_detection(state)
            state = None
        if state is None:
            state = self._detections[camera_id] = {"labels": set(), "attributes": {}}
        elif msg_type == "start":
            # the server replays the start of an event that is still running
            msg_type = "update"

        state["event"] = event
        labels_grew = False
        attrs_grew = False
        for label in message.get("labels", []):
            if label not in state["labels"]:
                state["labels"].add(label)
                labels_grew = True
        for attribute in message.get("attributes", []):
            key = (attribute.get("type"), attribute.get("label"))
            if key[1] and key not in state["attributes"]:
                state["attributes"][key] = attribute
                attrs_grew = True

        labels = sorted(state["labels"])
        attributes = list(state["attributes"].values())

        if msg_type == "end":
            self._detections.pop(camera_id, None)

        # object-label sensors read the accumulated set (sticky during the event); on end it clears, so they fall back to off
        message["labels"] = [] if msg_type == "end" else labels
        message["attributes"] = [] if msg_type == "end" else attributes
        async_dispatcher_send(self.hass, f"{SIGNAL_DETECTION}_{camera_id}", message)

        if msg_type == "start":
            self._fire_event(camera_id, "start", event, labels, attributes)
        elif msg_type == "end":
            self._fire_event(camera_id, "end", event, labels, attributes)
        elif attrs_grew:
            # a face/plate/classifier result was recognized, fire so those automations trigger promptly
            self._fire_event(camera_id, "recognized", event, labels, attributes)
        elif labels_grew:
            # a new object class appeared mid-event (objects also have their own binary sensors)
            self._fire_event(camera_id, "object", event, labels, attributes)

    def _fire_event(
        self,
        camera_id: str,
        state: str,
        event: dict[str, Any],
        labels: list[str],
        attributes: list[dict[str, Any]],
    ) -> None:
        camera = self.data.get(camera_id, {})
        faces = [a["label"] for a in attributes if a.get("type") == "face"]
        plates = [a["label"] for a in attributes if a.get("type") == "license_plate"]
        classifications = [a["label"] for a in attributes if a.get("type") not in ("face", "license_plate")]
        self.hass.bus.async_fire(
            EVENT_CAMERAUI,
            {
                "camera_id": camera_id,
                "camera_name": camera.get("name"),
                "state": state,
                "detection_types": event.get("types", []),
                "event_id": event.get("id"),
                "labels": labels,
                "faces": faces,
                "plates": plates,
                "classifications": classifications,
                "attributes": attributes,
            },
        )

    def _handle_connection(self, connected: bool) -> None:
        # a server without the active list never reports an end that falls into the outage
        if not connected and not self._server_reports_active:
            for state in list(self._detections.values()):
                self._end_detection(state)
        async_dispatcher_send(self.hass, signal_connection(self.config_entry.entry_id), connected)

    def _handle_subscribed(
        self, active: list[str] | None, activity: dict[str, dict[str, Any]] | None
    ) -> None:
        self._server_reports_active = active is not None
        running = set(active or ())
        for camera_id, state in list(self._detections.items()):
            if camera_id not in running:
                self._end_detection(state)

        self._server_reports_activity = activity is not None
        reported = activity or {}
        for camera_id in set(self._activity) | set(reported):
            self._set_activity(camera_id, reported.get(camera_id, NO_ACTIVITY))

    def _handle_activity(self, message: dict[str, Any]) -> None:
        camera_id = message.get("cameraId")
        if camera_id:
            self._set_activity(camera_id, message)

    def _set_activity(self, camera_id: str, message: dict[str, Any]) -> None:
        activity = {
            "motion": bool(message.get("motion")),
            "objects": list(message.get("objects", [])),
            "attributes": list(message.get("attributes", [])),
        }
        if activity == NO_ACTIVITY:
            self._activity.pop(camera_id, None)
        else:
            self._activity[camera_id] = activity
        async_dispatcher_send(self.hass, f"{SIGNAL_ACTIVITY}_{camera_id}", activity)

    def _end_detection(self, state: dict[str, Any]) -> None:
        self._handle_detection({"type": "end", "event": {**state["event"], "state": "ended"}})
