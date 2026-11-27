from __future__ import annotations

import pytest
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.cameraui.const import (
    CARD_ACCESS_ADMINS,
    CARD_ACCESS_ALL,
    CLIP_QUALITY_LOW,
    CONF_ALLOW_UPDATES,
    CONF_CARD_ACCESS,
    CONF_CLIP_QUALITY,
    CONF_TOKEN,
    DOMAIN,
)

from .helpers import TOKEN

OPTIONS = {
    CONF_CARD_ACCESS: CARD_ACCESS_ADMINS,
    CONF_CLIP_QUALITY: CLIP_QUALITY_LOW,
    CONF_ALLOW_UPDATES: True,
}


@pytest.mark.parametrize(("card_access", "reloads"), [(CARD_ACCESS_ALL, 1), (CARD_ACCESS_ADMINS, 0)])
async def test_saved_options_reload_the_entry_once_when_they_changed(
    hass: HomeAssistant,
    enable_custom_integrations: None,
    monkeypatch: pytest.MonkeyPatch,
    card_access: str,
    reloads: int,
) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "127.0.0.1", CONF_PORT: 443, CONF_TOKEN: TOKEN},
        options=OPTIONS,
    )
    entry.add_to_hass(hass)
    # the flow only needs the integration, not the frontend it depends on
    hass.config.components.update({"frontend", "http", "lovelace", "media_source"})
    scheduled: list[str] = []
    monkeypatch.setattr(hass.config_entries, "async_schedule_reload", scheduled.append)

    flow = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        flow["flow_id"], {**OPTIONS, CONF_CARD_ACCESS: card_access}
    )

    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert entry.options[CONF_CARD_ACCESS] == card_access
    assert scheduled == [entry.entry_id] * reloads
