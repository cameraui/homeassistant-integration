from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import Callable
from typing import Any
from urllib.parse import quote

import aiohttp
import socketio

_LOGGER = logging.getLogger(__name__)

EVENTS_SHUTDOWN_TIMEOUT = 5


class CameraUiApiError(Exception):
    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


class CameraUiAuthError(CameraUiApiError):
    pass


class CameraUiClient:
    def __init__(self, host: str, port: int, token: str, session: aiohttp.ClientSession) -> None:
        self._host = host
        self._port = port
        self._token = token
        self._session = session
        self._sio: socketio.AsyncClient | None = None
        self._detection_callbacks: list[Callable[[dict[str, Any]], None]] = []
        self._connection_callbacks: list[Callable[[bool], None]] = []
        self._subscribed_callbacks: list[Callable[[list[str] | None, dict[str, list[str]] | None], None]] = []
        self._objects_callbacks: list[Callable[[dict[str, Any]], None]] = []
        self._sensor_callbacks: list[Callable[[dict[str, Any]], None]] = []
        self._update_callbacks: list[Callable[[], None]] = []

    @property
    def base_url(self) -> str:
        return f"https://{self._host}:{self._port}"

    @property
    def events_connected(self) -> bool:
        return bool(self._sio and self._sio.connected)

    async def _request(self, method: str, path: str, **kwargs: Any) -> aiohttp.ClientResponse:
        headers = kwargs.pop("headers", {})
        headers["Authorization"] = f"Bearer {self._token}"
        try:
            response = await self._session.request(
                method, f"{self.base_url}/api{path}", headers=headers, ssl=False, **kwargs
            )
        except (aiohttp.ClientError, RuntimeError) as err:
            # RuntimeError: the shared session is already closed while HA shuts down
            raise CameraUiApiError(f"Request to {path} failed: {err}") from err
        if response.status in (401, 403):
            raise CameraUiAuthError(f"Authentication failed ({response.status})", status=response.status)
        if response.status >= 400:
            raise CameraUiApiError(await _error_message(response, path), status=response.status)
        return response

    # servers older than the cards bundle answer 404 here, the integration then skips the resource;
    # the returned tag changes with every build so Lovelace refetches the bundle
    async def cards_bundle_tag(self) -> str | None:
        try:
            response = await self._session.head(f"{self.base_url}/ha/cameraui-cards.js", ssl=False)
        except aiohttp.ClientError:
            return None
        if response.status != 200:
            return None
        return bundle_tag(response.headers)

    async def get_info(self) -> dict[str, Any]:
        try:
            response = await self._session.get(f"{self.base_url}/api/", ssl=False)
        except aiohttp.ClientError as err:
            raise CameraUiApiError(f"Cannot reach server: {err}") from err
        if response.status >= 400:
            raise CameraUiApiError(f"Server info returned {response.status}")
        return await response.json()

    async def get_me(self) -> dict[str, Any]:
        response = await self._request("GET", "/auth/me")
        return await response.json()

    async def is_admin(self) -> bool:
        try:
            me = await self.get_me()
        except CameraUiApiError:
            return False
        return me.get("role") in ("admin", "master")

    async def validate(self) -> dict[str, Any]:
        info = await self.get_info()
        await self.get_cameras()
        return info

    async def get_cameras(self) -> list[dict[str, Any]]:
        response = await self._request("GET", "/cameras", params={"pageSize": "-1"})
        data = await response.json()
        return data.get("result", [])

    async def get_snapshot(self, camera_name: str, force_new: bool = False) -> bytes:
        params = {"forceNew": "true"} if force_new else None
        response = await self._request(
            "GET", f"/cameras/{quote(camera_name, safe='')}/snapshot", params=params
        )
        return await response.read()

    async def get_rtsp_sources(self, camera_name: str) -> list[dict[str, Any]]:
        response = await self._request("GET", f"/cameras/{quote(camera_name, safe='')}/rtsp")
        data = await response.json()
        return data.get("sources", [])

    async def set_privacy(self, camera_name: str, enabled: bool) -> dict[str, Any]:
        response = await self._request(
            "PATCH", f"/cameras/{quote(camera_name, safe='')}", json={"privacy": {"enabled": enabled}}
        )
        return await response.json()

    async def get_server_versions(self) -> dict[str, Any]:
        response = await self._request("GET", "/server/version")
        return await response.json()

    async def get_server_changelog(self, version: str) -> str | None:
        try:
            response = await self._request("GET", "/server/changelog", params={"version": version})
        except CameraUiAuthError:
            raise
        except CameraUiApiError:
            return None
        return await response.text()

    async def update_server(self, version: str) -> None:
        await self._request(
            "POST",
            "/server/update",
            json={"version": version},
            timeout=aiohttp.ClientTimeout(total=1800),
        )

    async def restart_server(self) -> None:
        await self._request("PUT", "/server/restart")

    # writes into the scheduled-backup folder, the server answers 500 on a failed run and 409 while one runs
    async def create_backup(self) -> str | None:
        response = await self._request(
            "POST",
            "/backup/scheduler/run",
            timeout=aiohttp.ClientTimeout(total=1800),
        )
        result = await response.json()
        return result.get("filename")

    async def get_plugins(self) -> list[dict[str, Any]]:
        response = await self._request("GET", "/plugins", params={"pageSize": "-1"})
        data = await response.json()
        return data.get("result", [])

    async def get_plugin_update(self, plugin_name: str) -> dict[str, Any] | None:
        try:
            response = await self._request("GET", f"/plugins/{plugin_name}/update")
        except CameraUiAuthError:
            raise
        except CameraUiApiError:
            return None
        return await response.json()

    async def get_plugin_changelog(self, plugin_name: str, version: str | None = None) -> str | None:
        params = {"pluginversion": version} if version else None
        try:
            response = await self._request("GET", f"/plugins/{plugin_name}/changelog", params=params)
        except CameraUiAuthError:
            raise
        except CameraUiApiError:
            return None
        return await response.text()

    async def install_plugin(self, plugin_name: str, version: str) -> None:
        # installs run through the server's queue, the request waits its turn
        await self._request(
            "POST",
            "/plugins",
            json={"pluginname": plugin_name, "pluginversion": version},
            timeout=aiohttp.ClientTimeout(total=1800),
        )

    async def get_assistant_status(self) -> dict[str, Any] | None:
        try:
            response = await self._request("GET", "/assistant/status")
        except CameraUiAuthError:
            raise
        except CameraUiApiError:
            return None
        return await response.json()

    async def get_assistant_usage(self) -> list[dict[str, Any]]:
        response = await self._request("GET", "/assistant/usage/all")
        return await response.json()

    async def get_sensors(self) -> list[dict[str, Any]]:
        response = await self._request("GET", "/sensors")
        data = await response.json()
        return data.get("sensors", [])

    async def get_sensor(self, sensor_id: str) -> dict[str, Any] | None:
        try:
            response = await self._request("GET", f"/sensors/{sensor_id}")
        except CameraUiAuthError:
            raise
        except CameraUiApiError:
            return None
        return await response.json()

    async def command_sensor(self, sensor_id: str, property_name: str, value: Any) -> None:
        await self._request(
            "POST",
            f"/sensors/{sensor_id}/command",
            json={"property": property_name, "value": value},
        )

    def on_detection(self, callback: Callable[[dict[str, Any]], None]) -> None:
        self._detection_callbacks.append(callback)

    def on_connection(self, callback: Callable[[bool], None]) -> None:
        self._connection_callbacks.append(callback)

    # active: cameras with a running detection, objects: labels tracked per camera, each None from servers that do not report them
    def on_subscribed(
        self, callback: Callable[[list[str] | None, dict[str, list[str]] | None], None]
    ) -> None:
        self._subscribed_callbacks.append(callback)

    def on_objects(self, callback: Callable[[dict[str, Any]], None]) -> None:
        self._objects_callbacks.append(callback)

    def on_sensor(self, callback: Callable[[dict[str, Any]], None]) -> None:
        self._sensor_callbacks.append(callback)

    def add_update_callback(self, callback: Callable[[], None]) -> None:
        self._update_callbacks.append(callback)

    async def connect_events(self) -> None:
        if self._sio:
            return

        # /server is admin-only and a rejected namespace fails the whole connect, so only admins join it
        namespaces = ["/events"]
        if await self.is_admin():
            namespaces.append("/server")

        sio = socketio.AsyncClient(http_session=self._session, reconnection=True, reconnection_delay=5)
        self._sio = sio

        # connected only after the ack, else a detection that ended in the outage shows on for a moment
        def subscribed(ack: Any = None) -> None:
            active = ack.get("active") if isinstance(ack, dict) else None
            objects = ack.get("objects") if isinstance(ack, dict) else None
            for listener in self._subscribed_callbacks:
                listener(
                    active if isinstance(active, list) else None,
                    objects if isinstance(objects, dict) else None,
                )
            for callback in self._connection_callbacks:
                callback(True)

        @sio.event(namespace="/events")
        async def connect() -> None:
            await sio.emit("subscribe", {"cameraIds": "all"}, namespace="/events", callback=subscribed)

        @sio.event(namespace="/events")
        async def disconnect() -> None:
            for callback in self._connection_callbacks:
                callback(False)

        @sio.on("detection", namespace="/events")
        async def detection(message: dict[str, Any]) -> None:
            for callback in self._detection_callbacks:
                callback(message)

        @sio.on("objects", namespace="/events")
        async def objects(message: dict[str, Any]) -> None:
            for callback in self._objects_callbacks:
                callback(message)

        @sio.on("sensor", namespace="/events")
        async def sensor(message: dict[str, Any]) -> None:
            for callback in self._sensor_callbacks:
                callback(message)

        # the server re-checks npm right after an install and after its own 10 minute interval
        @sio.on("plugin-updates", namespace="/server")
        @sio.on("server-updates", namespace="/server")
        async def updates_changed(_message: Any) -> None:
            for callback in self._update_callbacks:
                callback()

        try:
            await sio.connect(
                self.base_url,
                socketio_path="/api/socket.io",
                namespaces=namespaces,
                auth={"token": f"Bearer {self._token}"},
                transports=["websocket"],
            )
        except socketio.exceptions.ConnectionError as err:
            self._sio = None
            raise CameraUiApiError(f"Event socket connection failed: {err}") from err

    async def disconnect_events(self) -> None:
        sio, self._sio = self._sio, None
        if not sio:
            return
        # disconnect() alone leaves a running reconnect loop alive
        sio.reconnection = False
        try:
            # shutdown() waits out a reconnect dial, which a mute host holds for 30 s
            async with asyncio.timeout(EVENTS_SHUTDOWN_TIMEOUT):
                await sio.shutdown()
        except TimeoutError:
            # cancelling the dial skips the reconnect loop's own cleanup
            with contextlib.suppress(ValueError):
                socketio.base_client.reconnecting_clients.remove(sio)
        # a reconnect attempt that was already dialing can still land, or stop halfway
        if sio.connected or sio.eio.state == "connected":
            await sio.disconnect()


def bundle_tag(headers: Any) -> str:
    raw = headers.get("ETag") or headers.get("Last-Modified") or ""
    tag = "".join(ch for ch in raw if ch.isalnum())[-12:]
    return tag or "0"


async def _error_message(response: aiohttp.ClientResponse, path: str) -> str:
    message = f"Request to {path} returned {response.status}"
    with contextlib.suppress(aiohttp.ClientError, ValueError):
        body = await response.json(content_type=None)
        if isinstance(body, dict) and isinstance(body.get("message"), str) and body["message"]:
            return f"{message}: {body['message']}"
    return message
