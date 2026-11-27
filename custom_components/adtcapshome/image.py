from __future__ import annotations

from datetime import datetime
from typing import Any

from homeassistant.components.image import ImageEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.util import dt as dt_util

from .api import AdtError
from .archive import recording_time
from .coordinator import AdtConfigEntry, AdtCoordinator
from .entity import AdtEntity
from .event import doorcam_ids


async def async_setup_entry(
    hass: HomeAssistant, entry: AdtConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(
        AdtDoorcamImage(hass, coordinator, device_id) for device_id in doorcam_ids(coordinator)
    )


def recording_datetime(item: dict[str, Any]) -> datetime | None:
    # The service reports wall-clock time without a zone.
    when = recording_time(item)
    return when.replace(tzinfo=dt_util.DEFAULT_TIME_ZONE) if when else None


class AdtDoorcamImage(AdtEntity, ImageEntity):
    _attr_translation_key = "last_event"
    _attr_content_type = "image/jpeg"

    def __init__(self, hass: HomeAssistant, coordinator: AdtCoordinator, device_id: str) -> None:
        AdtEntity.__init__(self, coordinator, device_id, f"{device_id}_image")
        ImageEntity.__init__(self, hass)
        self._noti_id: str | None = None
        self._cached: bytes | None = None
        self._sync()

    def _sync(self) -> None:
        item = self.coordinator.data.latest_recording(self._device_id)
        noti_id = item.get("noti_id") if item else None
        if noti_id != self._noti_id:
            self._noti_id = noti_id
            self._cached = None
            self._attr_image_last_updated = (
                (recording_datetime(item) or dt_util.utcnow()) if item else None
            )

    @callback
    def _handle_coordinator_update(self) -> None:
        self._sync()
        super()._handle_coordinator_update()

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        item = self.coordinator.data.latest_recording(self._device_id)
        if not item:
            return None
        return {
            "status_type": item.get("status_type"),
            "status_name": item.get("statusName"),
            "noti_id": item.get("noti_id"),
        }

    async def async_image(self) -> bytes | None:
        if self._cached is not None:
            return self._cached
        item = self.coordinator.data.latest_recording(self._device_id)
        if not item:
            return None
        client = self.coordinator.client
        try:
            url = item.get("thumb_path_url")
            if not url and item.get("thumb_path"):
                url = await client.async_get_media_url(item["thumb_path"])
            if not url:
                return None
            self._cached = await client.async_download(url)
        except AdtError:
            return None
        return self._cached
