from __future__ import annotations

from typing import Any

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import SENSOR_OPEN_PREFIX
from .coordinator import AdtConfigEntry, AdtCoordinator
from .entity import AdtEntity


async def async_setup_entry(
    hass: HomeAssistant, entry: AdtConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    @callback
    def _add_new() -> None:
        new = [key for key in coordinator.data.sensors if key not in known]
        known.update(new)
        async_add_entities(AdtZoneSensor(coordinator, key) for key in new)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))


class AdtZoneSensor(AdtEntity, BinarySensorEntity):
    def __init__(self, coordinator: AdtCoordinator, key: str) -> None:
        self._key = key
        zone = coordinator.data.sensors[key]
        super().__init__(coordinator, str(zone["device_id"]), key)
        self._attr_name = zone.get("zone_name") or zone.get("zone_name_ori") or None
        self._attr_device_class = (
            BinarySensorDeviceClass.DOOR
            if zone.get("zone_usage") == "DOOR"
            else BinarySensorDeviceClass.OPENING
        )

    @property
    def _zone(self) -> dict[str, Any] | None:
        return self.coordinator.data.sensors.get(self._key)

    @property
    def available(self) -> bool:
        return super().available and self._zone is not None

    @property
    def is_on(self) -> bool | None:
        zone = self._zone
        status = zone.get("zone_status") if zone else None
        return str(status).startswith(SENSOR_OPEN_PREFIX) if status else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        zone = self._zone
        if not zone:
            return None
        return {"zone_type": zone.get("zone_type"), "zone_status": zone.get("zone_status")}
