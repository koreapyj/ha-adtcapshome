from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Callable
import logging
from typing import Any

import aiohttp

from .const import ALL_RECORDINGS, BASE_URL, CHANNEL, RECENT_RECORDINGS

_LOGGER = logging.getLogger(__name__)

REQUEST_TIMEOUT = aiohttp.ClientTimeout(total=30)
DOWNLOAD_TIMEOUT = aiohttp.ClientTimeout(total=300, sock_read=60)
DOWNLOAD_CHUNK = 1 << 18

SESSION_ERROR_CODES = frozenset({"WEB_SECU_INVALID_SESSION", "SYS00009", "NAT00011"})
LOGIN_TRANSIENT_ERROR_CODES = frozenset({"SYS00001", "SYS99999"})

DOORCAM_ACTIVITY_FILTER = "/##DOORVIEW_INVADER/##,/##DOORVIEW_RECORD/##,/##DOORVIEW_PROWL/##"

STREAM_NOT_READY_CODE = "0201"
STREAM_READY_TIMEOUT = 30.0
STREAM_POLL_INTERVAL = 0.5


class AdtError(Exception):
    pass


class AdtConnectionError(AdtError):
    pass


class AdtApiError(AdtError):
    def __init__(self, code: str | None, message: str | None) -> None:
        super().__init__(f"{code}: {message}" if code else str(message))
        self.code = code
        self.message = message


class AdtAuthError(AdtApiError):
    pass


class AdtCapsHomeClient:
    def __init__(
        self,
        session: aiohttp.ClientSession,
        token: str | None = None,
        on_token_update: Callable[[str], None] | None = None,
    ) -> None:
        self._session = session
        self._token = token
        self._on_token_update = on_token_update
        self._login_lock = asyncio.Lock()
        self._login_generation = 0
        self.user_info: dict[str, Any] = {}

    @property
    def token(self) -> str | None:
        return self._token

    @property
    def user_id(self) -> str | None:
        return self.user_info.get("user_id")

    @property
    def appsync_key(self) -> str | None:
        return self.user_info.get("appsync_key")

    async def _post(self, service: str, request: dict[str, Any]) -> dict[str, Any]:
        payload = {
            "common": {},
            "header": {"CHANNEL": CHANNEL},
            "body": {"request": request, "response": {}},
            "tail": {},
        }
        try:
            async with self._session.post(
                f"{BASE_URL}/transaction/{CHANNEL}.{service}",
                json=payload,
                headers={
                    "Accept": "application/json, text/javascript, */*",
                    "Referer": f"{BASE_URL}/home2/device/dash",
                },
                timeout=REQUEST_TIMEOUT,
            ) as resp:
                # Errors are delivered as JSON with either status 200 or 500.
                if resp.status not in (200, 500):
                    raise AdtConnectionError(f"{service}: HTTP {resp.status}")
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError) as err:
            raise AdtConnectionError(f"{service}: {err!r}") from err
        except ValueError as err:
            raise AdtConnectionError(f"{service}: response is not JSON") from err

        if not isinstance(data, dict):
            raise AdtConnectionError(f"{service}: unexpected response")
        header = data.get("header") or {}
        response = (data.get("body") or {}).get("response")

        if isinstance(response, dict) and response.get("errCode"):
            raise AdtApiError(str(response["errCode"]), response.get("errHelpMessage"))
        if header.get("RESULT_TYPE") == "ERROR":
            raise AdtApiError(None, header.get("RESULT_MSG"))
        if (data.get("common") or {}).get("FRAMEWORK_SUCCESS", "Y") != "Y":
            raise AdtApiError(None, f"{service}: request was not successful")
        if not isinstance(response, dict):
            raise AdtConnectionError(f"{service}: empty response body")
        return response

    async def _login_with(self, request: dict[str, Any]) -> dict[str, Any]:
        self._login_generation += 1
        try:
            response = await self._post("HomeLoginService", request)
        except AdtApiError as err:
            if err.code in LOGIN_TRANSIENT_ERROR_CODES:
                raise
            raise AdtAuthError(err.code, err.message) from err

        user_info = response.get("user_info")
        if not isinstance(user_info, dict):
            raise AdtAuthError(None, "Login did not return user information")
        self.user_info = user_info

        new_token = user_info.get("access_token")
        if new_token and new_token != self._token:
            self._token = new_token
            if self._on_token_update:
                self._on_token_update(new_token)
        return user_info

    async def async_login(self) -> dict[str, Any]:
        if not self._token:
            raise AdtAuthError(None, "No token available")
        return await self._login_with(
            {"login_type": "T", "auth_token": self._token, "app_uid": ""}
        )

    async def async_login_password(self, user_id: str, password: str) -> dict[str, Any]:
        return await self._login_with(
            {
                "login_type": "A",
                "auth_token": "",
                "cp_id": "",
                "os": "",
                "app_uid": "",
                "appVersion": "",
                "user_id": user_id.strip().lower(),
                "user_pw": password,
            }
        )

    async def async_request(
        self, service: str, request: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        generation = self._login_generation
        try:
            return await self._post(service, request or {})
        except AdtApiError as err:
            if err.code not in SESSION_ERROR_CODES:
                raise
            _LOGGER.debug("Session expired during %s, logging in again", service)

        async with self._login_lock:
            # Another task may have refreshed the session while we waited.
            if generation == self._login_generation:
                await self.async_login()
        try:
            return await self._post(service, request or {})
        except AdtApiError as err:
            if err.code in SESSION_ERROR_CODES:
                raise AdtAuthError(err.code, err.message) from err
            raise

    async def async_logout(self) -> None:
        try:
            await self._post("HomeLoginService/logout", {})
        except AdtError as err:
            _LOGGER.debug("Logout failed: %s", err)

    async def async_get_dashboard(self) -> dict[str, Any]:
        return await self.async_request("DashBoardService")

    async def async_set_partition_state(self, device_id: str, request_state: str) -> None:
        await self.async_request(
            "remoPartitionService/state",
            {"device_id": device_id, "request_state": request_state},
        )

    async def async_get_recordings(self, lines: int = RECENT_RECORDINGS) -> list[dict[str, Any]]:
        # The server ignores paging; `lines` alone decides how many come back.
        response = await self.async_request(
            "remoDoorcamService/getMainMovieListDynamo",
            {
                "isFirst": "false",
                "selActivityIdList": DOORCAM_ACTIVITY_FILTER,
                "dim": True,
                "lines": lines,
                "device_type": "DOORCAM",
            },
        )
        items = response.get("list")
        if not isinstance(items, list):
            return []
        return [i for i in items if isinstance(i, dict) and i.get("noti_id")]

    async def async_get_all_recordings(self) -> list[dict[str, Any]]:
        return await self.async_get_recordings(ALL_RECORDINGS)

    async def async_get_media_url(self, path: str, minutes: int = 24 * 60) -> str:
        response = await self.async_request(
            "remoDoorcamService/url2", {"path": path, "timeMinute": minutes}
        )
        url = response.get("url")
        if not url:
            raise AdtConnectionError("url2: no URL in response")
        return str(url)

    async def async_download(self, url: str) -> bytes:
        try:
            async with self._session.get(url, timeout=REQUEST_TIMEOUT) as resp:
                resp.raise_for_status()
                return await resp.read()
        except (aiohttp.ClientError, TimeoutError) as err:
            raise AdtConnectionError(f"download: {err!r}") from err

    async def async_iter_download(self, url: str) -> AsyncIterator[bytes]:
        try:
            async with self._session.get(url, timeout=DOWNLOAD_TIMEOUT) as resp:
                resp.raise_for_status()
                async for chunk in resp.content.iter_chunked(DOWNLOAD_CHUNK):
                    yield chunk
        except (aiohttp.ClientError, TimeoutError) as err:
            raise AdtConnectionError(f"download: {err!r}") from err

    async def async_get_live_stream_url(self, device_id: str) -> str:
        response = await self.async_request(
            "remoDoorcamService/stream_ondemand", {"device_id": device_id}
        )
        result = response.get("response") or {}
        if result.get("result") != "success":
            raise AdtApiError(result.get("error_code"), "Live stream request was refused")

        loop = asyncio.get_running_loop()
        deadline = loop.time() + STREAM_READY_TIMEOUT
        while True:
            response = await self.async_request(
                "remoDoorcamService/stream_start",
                {
                    "user_id": self.user_id,
                    "device_id": device_id,
                    "os": "android",
                    "live_yn": "Y",
                },
            )
            result = response.get("response") or {}
            if result.get("error_code") == STREAM_NOT_READY_CODE:
                if loop.time() >= deadline:
                    raise AdtConnectionError("Doorcam did not become ready in time")
                await asyncio.sleep(STREAM_POLL_INTERVAL)
                continue
            url = (response.get("documents") or {}).get("movie_stream")
            if result.get("result") != "success" or not url:
                raise AdtApiError(result.get("error_code"), "Live stream did not start")
            return str(url)
