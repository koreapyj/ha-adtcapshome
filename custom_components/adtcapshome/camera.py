from __future__ import annotations

import logging
import time

from homeassistant.components.camera import Camera, CameraEntityFeature
from homeassistant.components.stream import HLS_PROVIDER, Stream
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import AdtError
from .coordinator import AdtConfigEntry, AdtCoordinator
from .entity import AdtEntity
from .event import doorcam_ids

_LOGGER = logging.getLogger(__name__)

# A stream address is only good for the request that issued it.
SOURCE_REUSE_SECONDS = 10
SOURCE_RETRY_SECONDS = 30
# The battery doorcam sleeps once the RTSP connection closes, so release it
# sooner than the stream component's default of 30 s after the last request.
HLS_IDLE_TIMEOUT = 10


async def async_setup_entry(
    hass: HomeAssistant, entry: AdtConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(AdtDoorcamCamera(coordinator, device_id) for device_id in doorcam_ids(coordinator))


class AdtDoorcamCamera(AdtEntity, Camera):
    _attr_name = None
    _attr_supported_features = CameraEntityFeature.STREAM

    def __init__(self, coordinator: AdtCoordinator, device_id: str) -> None:
        AdtEntity.__init__(self, coordinator, device_id, f"{device_id}_camera")
        Camera.__init__(self)
        self._thumb_id: str | None = None
        self._thumb: bytes | None = None
        self._source_at = 0.0
        self._refreshing = False

    async def stream_source(self) -> str | None:
        try:
            source = await self.coordinator.client.async_get_live_stream_url(self._device_id)
        except AdtError as err:
            raise HomeAssistantError(f"Could not start the doorcam live stream: {err}") from err
        self._source_at = time.monotonic()
        return source

    async def async_create_stream(self) -> Stream | None:
        stream = self.stream
        if (
            stream is not None
            and not stream.outputs()
            and time.monotonic() - self._source_at > SOURCE_REUSE_SECONDS
        ):
            # Nobody is watching, so the worker is stopped; it picks this up on start.
            stream.source = await self.stream_source()
        stream = await super().async_create_stream()
        if stream is not None:
            stream.set_update_callback(self._handle_stream_update)
            # Whoever asked for the stream adds this provider next; creating it
            # here first is the only way to choose its idle timeout.
            stream.add_provider(HLS_PROVIDER, timeout=HLS_IDLE_TIMEOUT)
        return stream

    @callback
    def _handle_stream_update(self) -> None:
        self.async_write_ha_state()
        stream = self.stream
        if (
            stream is None
            or stream.available
            or self._refreshing
            or not stream.outputs()
            or time.monotonic() - self._source_at < SOURCE_RETRY_SECONDS
        ):
            return
        self._refreshing = True
        self.hass.async_create_task(self._async_refresh_source(stream))

    async def _async_refresh_source(self, stream: Stream) -> None:
        try:
            source = await self.stream_source()
        except HomeAssistantError as err:
            _LOGGER.debug("Could not renew the live stream address: %s", err)
            self._source_at = time.monotonic()
        else:
            if source and stream.outputs():
                stream.update_source(source)
        finally:
            self._refreshing = False

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        item = self.coordinator.data.latest_recording(self._device_id)
        if not item:
            return None
        if item.get("noti_id") == self._thumb_id and self._thumb is not None:
            return self._thumb
        client = self.coordinator.client
        try:
            url = item.get("thumb_path_url")
            if not url and item.get("thumb_path"):
                url = await client.async_get_media_url(item["thumb_path"])
            if not url:
                return None
            self._thumb = await client.async_download(url)
        except AdtError:
            return None
        self._thumb_id = item.get("noti_id")
        return self._thumb
