from __future__ import annotations

import ssl
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from http.cookies import SimpleCookie
from types import SimpleNamespace

import aiohttp
import pytest
from aiohttp import hdrs, web
from aiohttp.typedefs import Handler, Middleware
from homeassistant.components.frontend import DATA_PANELS
from homeassistant.components.http import KEY_AUTHENTICATED, KEY_HASS, KEY_HASS_USER
from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import HomeAssistant
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.cameraui import async_migrate_entry, panel, panel_session, views
from custom_components.cameraui.const import (
    CARD_ACCESS_ALL,
    CONF_CARD_ACCESS,
    CONF_PROXY_SECRET,
    CONF_TOKEN,
    CONF_VIEWER_TOKEN,
    DOMAIN,
)
from custom_components.cameraui.panel_session import PANEL_COOKIE, PANEL_SESSION_TTL, PanelSessions

from .helpers import TOKEN, serve

VIEWER_TOKEN = "cui_VIEWER_TOKEN"
OPEN_TO_ALL = {CONF_CARD_ACCESS: CARD_ACCESS_ALL, CONF_VIEWER_TOKEN: VIEWER_TOKEN}


def signed_in(user: SimpleNamespace | None) -> Middleware:
    @web.middleware
    async def middleware(request: web.Request, handler: Handler) -> web.StreamResponse:
        request[KEY_AUTHENTICATED] = user is not None
        if user is not None:
            request[KEY_HASS_USER] = user
        return await handler(request)

    return middleware


@dataclass
class Rig:
    base: str
    entry: MockConfigEntry
    browser: aiohttp.ClientSession
    seen: list[dict[str, str]]

    def proxy(self, path: str) -> str:
        return f"{self.base}/api/cameraui/proxy/{self.entry.entry_id}/{path}"

    def session(self) -> str:
        return f"{self.base}/api/cameraui/session/{self.entry.entry_id}"


@asynccontextmanager
async def home_assistant(
    hass: HomeAssistant,
    server_tls: ssl.SSLContext,
    monkeypatch: pytest.MonkeyPatch,
    user: SimpleNamespace | None,
    options: dict[str, str] | None = None,
) -> AsyncIterator[Rig]:
    seen: list[dict[str, str]] = []

    async def echo(request: web.Request) -> web.Response:
        seen.append(dict(request.headers))
        return web.Response(text="ok")

    up = web.Application()
    up.router.add_get("/api/echo", echo)
    up_runner, up_port = await serve(up, server_tls)

    entry = MockConfigEntry(
        domain=DOMAIN,
        data={CONF_HOST: "127.0.0.1", CONF_PORT: up_port, CONF_TOKEN: TOKEN},
        options=options or {},
    )
    entry.add_to_hass(hass)
    entry.mock_state(hass, ConfigEntryState.LOADED)
    entry.runtime_data = SimpleNamespace(panel_sessions=PanelSessions())

    upstream_session = aiohttp.ClientSession(connector=aiohttp.TCPConnector(ssl=False))
    monkeypatch.setattr(views, "async_get_clientsession", lambda hass, verify_ssl=True: upstream_session)

    app = web.Application(middlewares=[signed_in(user)])
    app[KEY_HASS] = hass
    views.CameraUiPanelSessionView().register(hass, app, app.router)
    views.CameraUiProxyView().register(hass, app, app.router)
    runner, port = await serve(app)
    try:
        async with aiohttp.ClientSession(cookie_jar=aiohttp.CookieJar(unsafe=True)) as browser:
            yield Rig(f"http://127.0.0.1:{port}", entry, browser, seen)
    finally:
        await runner.cleanup()
        await up_runner.cleanup()
        await upstream_session.close()


async def test_proxy_turns_away_requests_without_a_session(
    hass: HomeAssistant, socket_enabled: None, server_tls: ssl.SSLContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with home_assistant(hass, server_tls, monkeypatch, user=None) as rig:
        sessions = rig.entry.runtime_data.panel_sessions
        clock = [time.monotonic()]
        monkeypatch.setattr(panel_session, "time", SimpleNamespace(monotonic=lambda: clock[0]))
        lapsed = sessions.create(admin=True)
        clock[0] += PANEL_SESSION_TTL + 1
        valid = sessions.create(admin=True)

        for cookie in (None, "guessed", lapsed):
            headers = {hdrs.COOKIE: f"{PANEL_COOKIE}={cookie}"} if cookie else {}
            async with rig.browser.get(rig.proxy("api/echo"), headers=headers) as res:
                assert res.status == 403
        async with rig.browser.get(
            rig.proxy("api/echo"), headers={hdrs.COOKIE: f"{PANEL_COOKIE}={valid}"}
        ) as res:
            assert res.status == 200

    assert [headers[hdrs.AUTHORIZATION] for headers in rig.seen] == [f"Bearer {TOKEN}"]


async def test_session_cookie_is_scoped_to_the_proxy(
    hass: HomeAssistant, socket_enabled: None, server_tls: ssl.SSLContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = SimpleNamespace(is_admin=True)
    async with (
        home_assistant(hass, server_tls, monkeypatch, user=admin) as rig,
        rig.browser.post(rig.session()) as res,
    ):
        assert res.status == 204
        assert res.headers[hdrs.CACHE_CONTROL] == "no-store"
        cookie = SimpleCookie(res.headers[hdrs.SET_COOKIE])[PANEL_COOKIE]

    assert cookie["httponly"]
    assert cookie["samesite"] == "Strict"
    assert cookie["path"] == f"/api/cameraui/proxy/{rig.entry.entry_id}/"
    assert cookie["max-age"] == str(PANEL_SESSION_TTL)
    assert rig.entry.runtime_data.panel_sessions.find(cookie.value)


@pytest.mark.parametrize(
    ("user", "options", "status"),
    [
        (None, OPEN_TO_ALL, 401),
        (SimpleNamespace(is_admin=False), {}, 403),
        (SimpleNamespace(is_admin=False), {CONF_CARD_ACCESS: CARD_ACCESS_ALL}, 403),
        (SimpleNamespace(is_admin=False), {CONF_VIEWER_TOKEN: VIEWER_TOKEN}, 403),
    ],
)
async def test_users_get_a_session_only_when_the_panel_is_open_to_them(
    hass: HomeAssistant,
    socket_enabled: None,
    server_tls: ssl.SSLContext,
    monkeypatch: pytest.MonkeyPatch,
    user: SimpleNamespace | None,
    options: dict[str, str],
    status: int,
) -> None:
    async with (
        home_assistant(hass, server_tls, monkeypatch, user=user, options=options) as rig,
        rig.browser.post(rig.session()) as res,
    ):
        assert res.status == status
        assert hdrs.SET_COOKIE not in res.headers


@pytest.mark.parametrize(("admin", "token"), [(True, TOKEN), (False, VIEWER_TOKEN)])
async def test_proxy_uses_the_token_of_the_session(
    hass: HomeAssistant,
    socket_enabled: None,
    server_tls: ssl.SSLContext,
    monkeypatch: pytest.MonkeyPatch,
    admin: bool,
    token: str,
) -> None:
    user = SimpleNamespace(is_admin=admin)
    async with home_assistant(hass, server_tls, monkeypatch, user=user, options=OPEN_TO_ALL) as rig:
        async with rig.browser.post(rig.session()) as res:
            assert res.status == 204
        async with rig.browser.get(rig.proxy("api/echo")) as res:
            assert res.status == 200

    assert rig.seen[0][hdrs.AUTHORIZATION] == f"Bearer {token}"


@pytest.mark.parametrize(
    ("options", "require_admin"),
    [({}, True), ({CONF_CARD_ACCESS: CARD_ACCESS_ALL}, True), (OPEN_TO_ALL, False)],
)
async def test_panel_is_shown_to_everyone_only_with_a_viewer_token(
    hass: HomeAssistant, options: dict[str, str], require_admin: bool
) -> None:
    entry = MockConfigEntry(domain=DOMAIN, data={CONF_TOKEN: TOKEN}, options=options)
    entry.add_to_hass(hass)

    panel.async_register_panel(hass, entry)

    assert hass.data[DATA_PANELS][f"cameraui-{entry.entry_id}"].require_admin is require_admin


async def test_panel_cookie_stays_in_home_assistant(
    hass: HomeAssistant, socket_enabled: None, server_tls: ssl.SSLContext, monkeypatch: pytest.MonkeyPatch
) -> None:
    async with home_assistant(hass, server_tls, monkeypatch, user=None) as rig:
        token = rig.entry.runtime_data.panel_sessions.create(admin=True)
        headers = {hdrs.COOKIE: f"theme=dark; {PANEL_COOKIE}={token}"}
        async with rig.browser.get(rig.proxy("api/echo"), headers=headers) as res:
            assert res.status == 200

    assert rig.seen[0][hdrs.COOKIE] == "theme=dark"


def test_unload_ends_every_session() -> None:
    sessions = PanelSessions()
    token = sessions.create(admin=True)
    sessions.clear()
    assert sessions.find(token) is None


async def test_migration_drops_the_path_secret(hass: HomeAssistant) -> None:
    entry = MockConfigEntry(
        domain=DOMAIN,
        version=1,
        minor_version=1,
        data={CONF_HOST: "127.0.0.1", CONF_PORT: 3443, CONF_TOKEN: TOKEN, CONF_PROXY_SECRET: "path-secret"},
    )
    entry.add_to_hass(hass)

    assert await async_migrate_entry(hass, entry)
    assert entry.data == {CONF_HOST: "127.0.0.1", CONF_PORT: 3443, CONF_TOKEN: TOKEN}
    assert entry.minor_version == 2
