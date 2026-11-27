from __future__ import annotations

import hmac
import secrets
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING

from .const import CARD_ACCESS_ADMINS, CARD_ACCESS_ALL, CONF_CARD_ACCESS, CONF_VIEWER_TOKEN

if TYPE_CHECKING:
    from homeassistant.config_entries import ConfigEntry

PANEL_COOKIE = "cameraui_panel"
PANEL_SESSION_TTL = 15 * 60  # seconds, SESSION_TTL_MS in panel.js
PANEL_PROXY_PREFIX = "/api/cameraui/proxy"


@dataclass(frozen=True)
class PanelSession:
    expires: float
    admin: bool


class PanelSessions:
    def __init__(self) -> None:
        self._sessions: dict[str, PanelSession] = {}

    def create(self, admin: bool) -> str:
        now = time.monotonic()
        self._sessions = {
            token: session for token, session in self._sessions.items() if session.expires > now
        }
        token = secrets.token_urlsafe(32)
        self._sessions[token] = PanelSession(now + PANEL_SESSION_TTL, admin)
        return token

    def find(self, token: str | None) -> PanelSession | None:
        if not token:
            return None
        now = time.monotonic()
        found = None
        for stored, session in self._sessions.items():
            if hmac.compare_digest(stored.encode(), token.encode()) and session.expires > now:
                found = session
        return found

    def clear(self) -> None:
        self._sessions.clear()


def panel_proxy_base(entry_id: str) -> str:
    return f"{PANEL_PROXY_PREFIX}/{entry_id}/"


def panel_open_to_all(entry: ConfigEntry) -> bool:
    # without a viewer token everyone would get the integration token, an admin account in camera.ui
    access = entry.options.get(CONF_CARD_ACCESS, CARD_ACCESS_ADMINS)
    return access == CARD_ACCESS_ALL and bool(entry.options.get(CONF_VIEWER_TOKEN))
