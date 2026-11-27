from __future__ import annotations

from typing import Any

from homeassistant.components.event import EventDeviceClass, EventEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import DEVICE_TYPE_DOORCAM, DOORCAM_EVENT_TYPES, EVENT_RECORDING_SAVED
from .coordinator import AdtConfigEntry, AdtCoordinator
from .entity import AdtEntity


def doorcam_ids(coordinator: AdtCoordinator) -> list[str]:
    return [
        device_id
        for device_id, device in coordinator.data.devices.items()
        if device.get("device_type") == DEVICE_TYPE_DOORCAM
    ]


async def async_setup_entry(
    hass: HomeAssistant, entry: AdtConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    async_add_entities(AdtDoorcamEvent(coordinator, device_id) for device_id in doorcam_ids(coordinator))


class AdtDoorcamEvent(AdtEntity, EventEntity):
    _attr_translation_key = "doorcam"
    _attr_device_class = EventDeviceClass.MOTION
    _attr_event_types = [*DOORCAM_EVENT_TYPES.values(), EVENT_RECORDING_SAVED]

    def __init__(self, coordinator: AdtCoordinator, device_id: str) -> None:
        super().__init__(coordinator, device_id, f"{device_id}_event")

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_doorcam_listener(self._device_id, self._handle_event)
        )

    @callback
    def _handle_event(self, event_type: str, attributes: dict[str, Any]) -> None:
        self._trigger_event(event_type, attributes)
        self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        self.async_write_ha_state()
