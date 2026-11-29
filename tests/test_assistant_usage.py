from __future__ import annotations

from collections.abc import Iterable
from types import SimpleNamespace
from typing import Any

from freezegun.api import FrozenDateTimeFactory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.entity import Entity
from pytest_homeassistant_custom_component.common import MockConfigEntry, MockEntityPlatform

from custom_components.cameraui import sensor
from custom_components.cameraui.const import DOMAIN
from custom_components.cameraui.coordinator import CameraUiCoordinator
from custom_components.cameraui.sensor_manager import CameraUiSensorManager

from .helpers import FakeEventsClient, make_entry


class UsageClient(FakeEventsClient):
    def __init__(self, admin: bool = True, state: str | None = "ready") -> None:
        super().__init__()
        self.admin = admin
        self.state = state
        self.rows: list[dict[str, Any]] = []

    async def get_assistant_status(self) -> dict[str, Any] | None:
        return None if self.state is None else {"state": self.state}

    async def get_assistant_usage(self) -> list[dict[str, Any]]:
        return self.rows


def row(owner: str, month: str, model: str, prompt: int, completion: int, cost: float) -> dict[str, Any]:
    return {
        "userId": owner,
        "month": month,
        "provider": "anthropic",
        "model": model,
        "runs": 1,
        "promptTokens": prompt,
        "completionTokens": completion,
        "cachedTokens": 0,
        "reasoningTokens": 0,
        "costUsd": cost,
        "updatedAt": 0,
    }


async def setup(hass: HomeAssistant, client: UsageClient) -> tuple[MockConfigEntry, dict[str, Entity]]:
    entry = make_entry()
    entry.add_to_hass(hass)
    coordinator = CameraUiCoordinator(hass, entry, client)  # type: ignore[arg-type]
    coordinator.data = {}
    manager = CameraUiSensorManager(hass, coordinator)
    await manager.async_setup()
    entry.runtime_data = SimpleNamespace(coordinator=coordinator, sensor_manager=manager)

    platform = MockEntityPlatform(hass, domain="sensor", platform_name=DOMAIN)
    platform.config_entry = entry
    await platform.platform_data.async_load_translations()
    entities: dict[str, Entity] = {}

    def add(new: Iterable[Entity], update_before_add: bool = False) -> None:
        added = list(new)
        entities.update({str(entity.unique_id): entity for entity in added})
        hass.async_create_task(platform.async_add_entities(added))

    await sensor.async_setup_entry(hass, entry, add)
    await hass.async_block_till_done()
    return entry, entities


def state(hass: HomeAssistant, unique_id: str) -> Any:
    entity_id = er.async_get(hass).async_get_entity_id("sensor", DOMAIN, unique_id)
    assert entity_id
    current = hass.states.get(entity_id)
    assert current
    return current


async def test_the_server_device_shows_the_assistant_usage_of_this_month(
    hass: HomeAssistant, enable_custom_integrations: None, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to("2026-11-29 12:00:00+00:00")
    client = UsageClient()
    client.rows = [
        row("user1", "2026-11", "claude-sonnet-5-5", 12_000, 800, 0.032),
        row("user2", "2026-11", "claude-haiku-5-5", 3_000, 200, 0.0004),
        row("plugin:abc", "2026-11", "claude-haiku-5-5", 1_000, 100, 0.0002),
        row("user1", "2026-10", "claude-sonnet-5-5", 90_000, 9_000, 1.5),
    ]
    entry, entities = await setup(hass, client)

    cost = state(hass, f"{entry.entry_id}_assistant_cost")
    tokens = state(hass, f"{entry.entry_id}_assistant_tokens")
    assert float(cost.state) == 0.0326
    assert cost.attributes["unit_of_measurement"] == "USD"
    assert cost.attributes["friendly_name"] == "camera.ui Assistant cost this month"
    assert cost.attributes["last_reset"] == "2026-11-01T00:00:00+00:00"
    assert tokens.state == "17100"
    assert tokens.attributes["friendly_name"] == "camera.ui Assistant tokens this month"

    device = dr.async_get(hass).async_get(
        er.async_get(hass).async_get(cost.entity_id).device_id  # type: ignore[arg-type,union-attr]
    )
    assert device and (DOMAIN, f"server_{entry.entry_id}") in device.identifiers
    await entities[f"{entry.entry_id}_assistant_cost"].coordinator.async_shutdown()  # type: ignore[attr-defined]


async def test_a_reset_in_camera_ui_starts_a_new_cycle(
    hass: HomeAssistant, enable_custom_integrations: None, freezer: FrozenDateTimeFactory
) -> None:
    freezer.move_to("2026-11-29 12:00:00+00:00")
    client = UsageClient()
    client.rows = [row("user1", "2026-11", "claude-sonnet-5-5", 12_000, 800, 0.032)]
    entry, entities = await setup(hass, client)
    usage = entities[f"{entry.entry_id}_assistant_cost"].coordinator  # type: ignore[attr-defined]

    freezer.move_to("2026-11-29 13:00:00+00:00")
    client.rows = [row("user1", "2026-11", "claude-sonnet-5-5", 1_000, 50, 0.003)]
    await usage.async_refresh()
    await hass.async_block_till_done()
    assert (
        state(hass, f"{entry.entry_id}_assistant_cost").attributes["last_reset"]
        == "2026-11-29T13:00:00+00:00"
    )

    freezer.move_to("2026-11-29 13:05:00+00:00")
    client.rows = [row("user1", "2026-11", "claude-sonnet-5-5", 2_000, 100, 0.006)]
    await usage.async_refresh()
    await hass.async_block_till_done()
    assert (
        state(hass, f"{entry.entry_id}_assistant_cost").attributes["last_reset"]
        == "2026-11-29T13:00:00+00:00"
    )

    freezer.move_to("2026-12-01 00:03:00+00:00")
    await usage.async_refresh()
    await hass.async_block_till_done()
    cost = state(hass, f"{entry.entry_id}_assistant_cost")
    assert float(cost.state) == 0
    assert cost.attributes["last_reset"] == "2026-12-01T00:00:00+00:00"
    await usage.async_shutdown()


async def test_the_usage_sensors_start_disabled_while_the_assistant_is_off(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    entry, _ = await setup(hass, UsageClient(state="disabled"))

    registry = er.async_get(hass)
    entity_id = registry.async_get_entity_id("sensor", DOMAIN, f"{entry.entry_id}_assistant_cost")
    assert entity_id
    assert registry.async_get(entity_id).disabled_by is er.RegistryEntryDisabler.INTEGRATION  # type: ignore[union-attr]
    assert hass.states.get(entity_id) is None


async def test_no_usage_sensors_without_admin_rights_or_assistant(
    hass: HomeAssistant, enable_custom_integrations: None
) -> None:
    for client in (UsageClient(admin=False), UsageClient(state=None)):
        _, entities = await setup(hass, client)
        assert not any("assistant" in unique_id for unique_id in entities)
