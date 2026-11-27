from __future__ import annotations

import asyncio
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import timedelta
import logging
import time
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.debounce import Debouncer
from homeassistant.helpers.event import async_track_time_interval
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed

from .api import AdtAuthError, AdtCapsHomeClient, AdtError
from .appsync import AppSyncSubscriber
from .archive import RecordingArchive
from .const import (
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    DOORCAM_EVENT_TYPES,
    EVENT_RECORDING_SAVED,
    STATUS_COMMAND_FAILED,
    STATUS_REFRESH,
    STATUS_SAVE_COMPLETE,
)

_LOGGER = logging.getLogger(__name__)

EVENT_REFRESH_DELAY = 0.5
ALL_RECORDINGS_CACHE_SECONDS = 60
CLEANUP_INTERVAL = timedelta(hours=24)

type AdtConfigEntry = ConfigEntry[AdtRuntimeData]
type DoorcamEventListener = Callable[[str, dict[str, Any]], None]


@dataclass
class AdtRuntimeData:
    client: AdtCapsHomeClient
    coordinator: AdtCoordinator


@dataclass
class AdtData:
    devices: dict[str, dict[str, Any]] = field(default_factory=dict)
    partitions: dict[str, dict[str, Any]] = field(default_factory=dict)
    sensors: dict[str, dict[str, Any]] = field(default_factory=dict)
    recordings: list[dict[str, Any]] = field(default_factory=list)
    space_ids: frozenset[str] = frozenset()

    def latest_recording(self, device_id: str) -> dict[str, Any] | None:
        for item in self.recordings:
            if item.get("device_id") == device_id:
                return item
        return None


def partition_key(partition: dict[str, Any]) -> str:
    return f"{partition['device_id']}_partition_{partition['partition_id']}"


def sensor_key(sensor: dict[str, Any]) -> str:
    return f"{sensor['device_id']}_zone_{sensor['zone_index']}"


def parse_dashboard(response: dict[str, Any]) -> AdtData:
    data = AdtData()
    spaces = set()
    for space in response.get("space") or []:
        if not isinstance(space, dict):
            continue
        if space.get("space_id") is not None:
            spaces.add(str(space["space_id"]))
        for device in space.get("deviceList") or []:
            if isinstance(device, dict) and device.get("device_id"):
                data.devices[str(device["device_id"])] = device
        for partition in space.get("partition") or []:
            if (
                isinstance(partition, dict)
                and partition.get("device_id")
                and partition.get("partition_id") is not None
            ):
                data.partitions[partition_key(partition)] = partition
        for sensor in space.get("sensor") or []:
            if (
                isinstance(sensor, dict)
                and sensor.get("device_id")
                and sensor.get("zone_index") is not None
            ):
                data.sensors[sensor_key(sensor)] = sensor
    data.space_ids = frozenset(spaces)
    return data


class AdtCoordinator(DataUpdateCoordinator[AdtData]):
    config_entry: AdtConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: AdtConfigEntry,
        client: AdtCapsHomeClient,
        subscriber_session: Any,
        archive: RecordingArchive | None,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(
                seconds=entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
            ),
            request_refresh_debouncer=Debouncer(
                hass, _LOGGER, cooldown=EVENT_REFRESH_DELAY, immediate=False
            ),
        )
        self.client = client
        self.archive = archive
        self.subscriber = AppSyncSubscriber(
            subscriber_session, self._async_get_appsync_key, self._handle_event, self._handle_connected
        )
        self._doorcam_listeners: dict[str, list[DoorcamEventListener]] = {}
        self._command_failed_listeners: list[CALLBACK_TYPE] = []
        self._all_recordings: list[dict[str, Any]] = []
        self._all_recordings_at = 0.0
        self._reconcile_task: asyncio.Task[None] | None = None
        self._full_reconcile_pending = True
        self._unsub_cleanup: CALLBACK_TYPE | None = None


    async def async_start(self) -> None:
        self.subscriber.start(self.data.space_ids)
        if self.archive is not None:
            self._unsub_cleanup = async_track_time_interval(
                self.hass, self._async_cleanup, CLEANUP_INTERVAL
            )
            self.config_entry.async_create_background_task(
                self.hass, self.archive.async_cleanup(), "adtcapshome-archive-cleanup"
            )

    async def async_stop(self) -> None:
        if self._unsub_cleanup:
            self._unsub_cleanup()
            self._unsub_cleanup = None
        await self.subscriber.stop()

    async def _async_cleanup(self, _now: Any) -> None:
        if self.archive is not None:
            await self.archive.async_cleanup()


    async def _async_update_data(self) -> AdtData:
        try:
            if not self.client.user_info:
                await self.client.async_login()
            dashboard = await self.client.async_get_dashboard()
            data = parse_dashboard(dashboard)
            try:
                data.recordings = await self.client.async_get_recordings()
            except AdtAuthError:
                raise
            except AdtError as err:
                _LOGGER.debug("Could not read recordings: %s", err)
                data.recordings = self.data.recordings if self.data else []
        except AdtAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except AdtError as err:
            raise UpdateFailed(str(err)) from err

        if self.data is not None:
            self.subscriber.start(data.space_ids)
        self._schedule_reconcile(data)
        return data

    def device_names(self, data: AdtData | None = None) -> dict[str, str]:
        source = data or self.data
        if source is None:
            return {}
        return {
            device_id: str(device.get("user_device_name") or device.get("device_name") or device_id)
            for device_id, device in source.devices.items()
        }


    async def async_get_all_recordings(self) -> list[dict[str, Any]]:
        if time.monotonic() - self._all_recordings_at > ALL_RECORDINGS_CACHE_SECONDS or not (
            self._all_recordings
        ):
            self._all_recordings = await self.client.async_get_all_recordings()
            self._all_recordings_at = time.monotonic()
        return self._all_recordings

    def _schedule_reconcile(self, data: AdtData) -> None:
        if self.archive is None:
            return
        if self._reconcile_task and not self._reconcile_task.done():
            return
        full = self._full_reconcile_pending
        self._full_reconcile_pending = False
        self._reconcile_task = self.config_entry.async_create_background_task(
            self.hass, self._async_reconcile(data, full), "adtcapshome-archive-reconcile"
        )

    async def _async_reconcile(self, data: AdtData, full: bool) -> None:
        assert self.archive is not None
        items = data.recordings
        if full:
            try:
                items = await self.async_get_all_recordings()
            except AdtError as err:
                _LOGGER.debug("Could not read the full recording list: %s", err)
                self._full_reconcile_pending = True
        await self.archive.async_reconcile(items, self.device_names(data))


    async def _async_get_appsync_key(self, refresh: bool) -> str | None:
        if refresh or not self.client.appsync_key:
            try:
                await self.client.async_login()
            except AdtError as err:
                _LOGGER.debug("Could not refresh the event subscription key: %s", err)
                return None
        return self.client.appsync_key

    @callback
    def _handle_connected(self) -> None:
        self._full_reconcile_pending = True
        self.hass.async_create_task(self.async_request_refresh())

    @callback
    def _handle_event(self, event: dict[str, Any]) -> None:
        status = str(event.get("status_type") or "")
        _LOGGER.debug("Event %s for %s", status, event.get("device_id"))

        if status in STATUS_COMMAND_FAILED:
            for listener in list(self._command_failed_listeners):
                listener()
        if status in STATUS_REFRESH:
            self.hass.async_create_task(self.async_request_refresh())
        elif status in DOORCAM_EVENT_TYPES:
            self._fire_doorcam_event(
                str(event.get("device_id")),
                DOORCAM_EVENT_TYPES[status],
                {
                    "status_type": status,
                    "noti_id": event.get("noti_id"),
                    "time": event.get("creation_time"),
                },
            )
        elif status == STATUS_SAVE_COMPLETE:
            self.config_entry.async_create_background_task(
                self.hass, self._async_handle_saved(event), "adtcapshome-recording-saved"
            )

    async def _async_handle_saved(self, event: dict[str, Any]) -> None:
        device_id = str(event.get("device_id"))
        noti_id = event.get("noti_id")
        try:
            recordings = await self.client.async_get_recordings()
        except AdtError as err:
            _LOGGER.debug("Could not read recordings after an event: %s", err)
            recordings = []
        self._all_recordings_at = 0.0
        item = next((r for r in recordings if r.get("noti_id") == noti_id), None)

        if recordings and self.data is not None:
            self.data.recordings = recordings
            self.async_update_listeners()

        attributes: dict[str, Any] = {
            "status_type": item.get("status_type") if item else None,
            "noti_id": noti_id,
            "time": f"{item.get('log_date')} {item.get('log_time')}" if item else None,
            "video_url": item.get("movie_path_url") if item else None,
            # SAVE_COMPLETE carries the signed thumbnail URL in status_value.
            "thumbnail_url": (item.get("thumb_path_url") if item else None)
            or event.get("status_value"),
            "file_path": None,
        }
        if item and self.archive is not None:
            path = await self.archive.async_archive(item, self.device_names().get(device_id))
            attributes["file_path"] = str(path) if path else None
        self._fire_doorcam_event(device_id, EVENT_RECORDING_SAVED, attributes)

    def _fire_doorcam_event(self, device_id: str, event_type: str, attributes: dict[str, Any]) -> None:
        for listener in list(self._doorcam_listeners.get(device_id, [])):
            listener(event_type, attributes)

    @callback
    def async_add_doorcam_listener(
        self, device_id: str, listener: DoorcamEventListener
    ) -> CALLBACK_TYPE:
        listeners = self._doorcam_listeners.setdefault(device_id, [])
        listeners.append(listener)
        return lambda: listeners.remove(listener)

    @callback
    def async_add_command_failed_listener(self, listener: CALLBACK_TYPE) -> CALLBACK_TYPE:
        self._command_failed_listeners.append(listener)
        return lambda: self._command_failed_listeners.remove(listener)
