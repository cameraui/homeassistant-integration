from __future__ import annotations

import logging
from datetime import timedelta
from typing import Any

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.update_coordinator import (
    CoordinatorEntity,
    DataUpdateCoordinator,
)

from .api import CameraUiApiError, CameraUiClient
from .const import CONF_ALLOW_UPDATES, DOMAIN
from .devices import SERVER_DEVICE_NAME, async_get_device, server_device

_LOGGER = logging.getLogger(__name__)

UPDATE_SCAN_INTERVAL = timedelta(hours=1)

# the entity sits on the "camera.ui" device, the dialog has to say what actually gets replaced
SERVER_UPDATE_NOTE = (
    "**This updates the camera.ui server itself, not just the Home Assistant integration.**\n\n"
)


class CameraUiUpdateCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    def __init__(self, hass: HomeAssistant, entry: Any, client: CameraUiClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            name=f"{DOMAIN}_updates",
            update_interval=UPDATE_SCAN_INTERVAL,
            config_entry=entry,
        )
        self.client = client

    async def _async_update_data(self) -> dict[str, Any]:
        info = await self.client.get_info()
        versions = await self.client.get_server_versions()
        latest = (versions.get("dist-tags") or {}).get("latest")

        plugins: dict[str, dict[str, Any]] = {}
        for plugin in await self.client.get_plugins():
            name = plugin.get("pluginName")
            installed = plugin.get("installedVersion")
            if not name or not installed or plugin.get("private"):
                continue
            state = await self.client.get_plugin_update(name) or {}
            plugins[name] = {
                "display_name": plugin.get("displayName") or name,
                "installed": installed,
                "latest": state.get("latestVersion") or installed,
            }

        return {
            "server": {
                "installed": info.get("installedVersion") or info.get("version"),
                "latest": latest or info.get("installedVersion"),
            },
            "plugins": plugins,
        }


async def async_setup_entry(hass: HomeAssistant, entry: Any, async_add_entities: AddEntitiesCallback) -> None:
    client = entry.runtime_data.coordinator.client
    coordinator = CameraUiUpdateCoordinator(hass, entry, client)
    await coordinator.async_config_entry_first_refresh()

    @callback
    def _server_changed() -> None:
        hass.async_create_task(coordinator.async_request_refresh())

    async def _refresh_installed_version() -> None:
        try:
            info = await client.get_info()
        except CameraUiApiError:
            return
        installed = info.get("installedVersion") or info.get("version")
        server = coordinator.data["server"]
        if installed and installed != server["installed"]:
            coordinator.async_set_updated_data(
                {**coordinator.data, "server": {**server, "installed": installed}}
            )

    @callback
    def _connection_changed(connected: bool) -> None:
        # a restarted server sends no update event and lists no plugins until they are loaded
        if connected:
            hass.async_create_task(_refresh_installed_version())

    client.add_update_callback(_server_changed)
    client.on_connection(_connection_changed)

    device = server_device(entry.entry_id)
    allow_install = entry.options.get(CONF_ALLOW_UPDATES, True)

    # the registry does not reliably pick up a changed name from device_info
    # on existing devices — rename explicitly (name_by_user still wins)
    if (
        existing := async_get_device(hass, (DOMAIN, f"server_{entry.entry_id}"), entry.entry_id)
    ) and existing.name != SERVER_DEVICE_NAME:
        dr.async_get(hass).async_update_device(existing.id, name=SERVER_DEVICE_NAME)

    entities: list[UpdateEntity] = [CameraUiServerUpdateEntity(coordinator, entry, device, allow_install)]
    known_plugins: set[str] = set()
    registry = er.async_get(hass)
    prefix = plugin_update_prefix(entry.entry_id)

    @callback
    def _drop_gone_plugins() -> None:
        # uninstalled plugins, also those removed while Home Assistant was down
        for entity in er.async_entries_for_config_entry(registry, entry.entry_id):
            name = entity.unique_id.removeprefix(prefix)
            if (
                entity.domain == "update"
                and name != entity.unique_id
                and name not in coordinator.data["plugins"]
            ):
                registry.async_remove(entity.entity_id)
                known_plugins.discard(name)

    @callback
    def _sync_plugin_entities() -> None:
        _drop_gone_plugins()
        fresh = [
            CameraUiPluginUpdateEntity(coordinator, entry, device, name, allow_install)
            for name in coordinator.data["plugins"]
            if name not in known_plugins
        ]
        known_plugins.update(coordinator.data["plugins"])
        if fresh:
            async_add_entities(fresh)

    known_plugins.update(coordinator.data["plugins"])
    entities.extend(
        CameraUiPluginUpdateEntity(coordinator, entry, device, name, allow_install) for name in known_plugins
    )
    async_add_entities(entities)
    _drop_gone_plugins()

    entry.async_on_unload(coordinator.async_add_listener(_sync_plugin_entities))


def plugin_update_prefix(entry_id: str) -> str:
    return f"{entry_id}_plugin_update_"


class CameraUiServerUpdateEntity(CoordinatorEntity[CameraUiUpdateCoordinator], UpdateEntity):
    _attr_has_entity_name = True
    _attr_title = "camera.ui server"
    # main entity of the device: display name is just the device name
    _attr_name = None

    def __init__(
        self, coordinator: CameraUiUpdateCoordinator, entry: Any, device: DeviceInfo, allow_install: bool
    ) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{entry.entry_id}_server_update"
        self._attr_device_info = device
        features = UpdateEntityFeature.RELEASE_NOTES
        if allow_install:
            features |= UpdateEntityFeature.INSTALL | UpdateEntityFeature.BACKUP
        self._attr_supported_features = features

    @property
    def installed_version(self) -> str | None:
        return self.coordinator.data["server"]["installed"]

    @property
    def latest_version(self) -> str | None:
        return self.coordinator.data["server"]["latest"]

    async def async_release_notes(self) -> str | None:
        version = self.latest_version
        if not version:
            return None
        changelog = await self.coordinator.client.get_server_changelog(version)
        return SERVER_UPDATE_NOTE + (changelog or "")

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        target = version or self.latest_version
        if not target:
            return
        self._attr_in_progress = True
        self.async_write_ha_state()
        try:
            if backup:
                try:
                    filename = await self.coordinator.client.create_backup()
                except CameraUiApiError as err:
                    raise HomeAssistantError(
                        f"Backup before the update failed, update not started: {err}"
                    ) from err
                _LOGGER.info("Backup %s written before updating camera.ui to %s", filename, target)
            try:
                await self.coordinator.client.update_server(target)
            except CameraUiApiError as err:
                raise HomeAssistantError(f"Update not started: {err}") from err
            # the update only stages the new version, the restart applies it
            await self.coordinator.client.restart_server()
        finally:
            self._attr_in_progress = False
            self.async_write_ha_state()
        await self.coordinator.async_request_refresh()


class CameraUiPluginUpdateEntity(CoordinatorEntity[CameraUiUpdateCoordinator], UpdateEntity):
    _attr_has_entity_name = True

    def __init__(
        self,
        coordinator: CameraUiUpdateCoordinator,
        entry: Any,
        device: DeviceInfo,
        plugin_name: str,
        allow_install: bool,
    ) -> None:
        super().__init__(coordinator)
        self._plugin_name = plugin_name
        self._attr_unique_id = f"{plugin_update_prefix(entry.entry_id)}{plugin_name}"
        self._attr_device_info = device
        features = UpdateEntityFeature.RELEASE_NOTES
        if allow_install:
            features |= UpdateEntityFeature.INSTALL
        self._attr_supported_features = features
        display = self._plugin.get("display_name", plugin_name)
        self._attr_title = display
        self._attr_name = display

    @property
    def _plugin(self) -> dict[str, Any]:
        return self.coordinator.data["plugins"].get(self._plugin_name, {})

    @property
    def available(self) -> bool:
        return super().available and self._plugin_name in self.coordinator.data["plugins"]

    @property
    def installed_version(self) -> str | None:
        return self._plugin.get("installed")

    @property
    def latest_version(self) -> str | None:
        return self._plugin.get("latest")

    async def async_release_notes(self) -> str | None:
        return await self.coordinator.client.get_plugin_changelog(self._plugin_name, self.latest_version)

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        target = version or self.latest_version
        if not target:
            return
        self._attr_in_progress = True
        self.async_write_ha_state()
        try:
            await self.coordinator.client.install_plugin(self._plugin_name, target)
        except CameraUiApiError as err:
            _LOGGER.warning("Plugin update for %s failed: %s", self._plugin_name, err)
            raise
        finally:
            self._attr_in_progress = False
            self.async_write_ha_state()
        await self.coordinator.async_request_refresh()
