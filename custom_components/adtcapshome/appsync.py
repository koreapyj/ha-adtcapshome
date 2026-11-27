from __future__ import annotations

import asyncio
import base64
from collections.abc import Awaitable, Callable, Iterable
import json
import logging
from typing import Any
import uuid

import aiohttp

from .const import APPSYNC_HOST

_LOGGER = logging.getLogger(__name__)

REALTIME_URL = f"wss://{APPSYNC_HOST.replace('appsync-api', 'appsync-realtime-api')}/graphql"
SUBSCRIPTION = """subscription OnCreateBackendMainevent($space_id: String) {
  onCreateBACKEND_MAINEVENT(space_id: $space_id) {
    __typename noti_id space_id category creation_time creator device_id device_type
    fail_type log_create_type log_notice_yn partition_id ref_command_id security_type
    status_type status_value zone_index zone_no ttl
  }
}"""
EVENT_FIELD = "onCreateBACKEND_MAINEVENT"

DEFAULT_KEEPALIVE_TIMEOUT = 300.0
HANDSHAKE_TIMEOUT = 30.0
BACKOFF_MIN = 5.0
BACKOFF_MAX = 300.0


class AppSyncHandshakeError(Exception):
    pass


class AppSyncSubscriber:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        get_api_key: Callable[[bool], Awaitable[str | None]],
        on_event: Callable[[dict[str, Any]], None],
        on_connected: Callable[[], None] | None = None,
    ) -> None:
        self._session = session
        self._get_api_key = get_api_key
        self._on_event = on_event
        self._on_connected = on_connected
        self._space_ids: frozenset[str] = frozenset()
        self._task: asyncio.Task[None] | None = None
        self._ws: aiohttp.ClientWebSocketResponse | None = None
        self.connected = False

    def start(self, space_ids: Iterable[str]) -> None:
        spaces = frozenset(str(s) for s in space_ids)
        if self._task and not self._task.done() and spaces == self._space_ids:
            return
        self._space_ids = spaces
        if self._task and not self._task.done():
            # Dropping the socket makes the loop reconnect with the new set.
            if self._ws is not None:
                asyncio.create_task(self._ws.close())  # noqa: RUF006
            return
        if spaces:
            self._task = asyncio.create_task(self._run(), name="adtcapshome-appsync")

    async def stop(self) -> None:
        task, self._task = self._task, None
        if task is None:
            return
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        self.connected = False

    async def _run(self) -> None:
        backoff = BACKOFF_MIN
        refresh_key = False
        while True:
            try:
                key = await self._get_api_key(refresh_key)
                if not key:
                    raise AppSyncHandshakeError("no AppSync key available")
                await self._listen(key)
                backoff = BACKOFF_MIN
                refresh_key = False
            except asyncio.CancelledError:
                raise
            except AppSyncHandshakeError as err:
                _LOGGER.warning("Event subscription was refused: %s", err)
                refresh_key = True
            except (aiohttp.ClientError, TimeoutError, OSError, ValueError) as err:
                _LOGGER.debug("Event subscription dropped: %r", err)
            except Exception:
                _LOGGER.exception("Unexpected error in the event subscription")
            finally:
                self._ws = None
                self.connected = False
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, BACKOFF_MAX)

    async def _listen(self, key: str) -> None:
        auth = {"host": APPSYNC_HOST, "x-api-key": key}
        header = base64.b64encode(json.dumps(auth).encode()).decode()
        spaces = self._space_ids
        pending = {str(uuid.uuid4()): space for space in spaces}
        keepalive = DEFAULT_KEEPALIVE_TIMEOUT
        acked = False

        async with self._session.ws_connect(
            REALTIME_URL,
            params={"header": header, "payload": "e30="},
            protocols=("graphql-ws",),
            heartbeat=None,
        ) as ws:
            self._ws = ws
            await ws.send_json({"type": "connection_init"})
            while True:
                timeout = keepalive if acked and not pending else HANDSHAKE_TIMEOUT
                msg = await ws.receive(timeout=timeout)
                if msg.type is not aiohttp.WSMsgType.TEXT:
                    if spaces != self._space_ids:
                        return
                    raise aiohttp.ClientConnectionError(f"websocket closed ({msg.type.name})")
                frame = json.loads(msg.data)
                kind = frame.get("type")
                payload = frame.get("payload") or {}

                if kind == "ka":
                    continue
                if kind == "connection_ack":
                    acked = True
                    timeout_ms = payload.get("connectionTimeoutMs")
                    if isinstance(timeout_ms, (int, float)) and timeout_ms > 0:
                        keepalive = timeout_ms / 1000
                    for sub_id, space in pending.items():
                        await ws.send_json(
                            {
                                "id": sub_id,
                                "type": "start",
                                "payload": {
                                    "data": json.dumps(
                                        {"query": SUBSCRIPTION, "variables": {"space_id": space}}
                                    ),
                                    "extensions": {"authorization": auth},
                                },
                            }
                        )
                elif kind == "start_ack":
                    pending.pop(frame.get("id"), None)
                    if not pending:
                        self.connected = True
                        _LOGGER.debug("Event subscription established")
                        if self._on_connected:
                            self._on_connected()
                elif kind == "data":
                    event = (payload.get("data") or {}).get(EVENT_FIELD)
                    if isinstance(event, dict):
                        try:
                            self._on_event(event)
                        except Exception:
                            _LOGGER.exception("Error while handling an event")
                elif kind in ("connection_error", "error"):
                    raise AppSyncHandshakeError(json.dumps(payload)[:300])
                elif kind == "complete":
                    raise aiohttp.ClientConnectionError("subscription completed by server")
