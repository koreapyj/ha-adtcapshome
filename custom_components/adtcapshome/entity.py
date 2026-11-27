from __future__ import annotations

from typing import Any

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DEVICE_CONNECTED, DOMAIN, MANUFACTURER
from .coordinator import AdtCoordinator


class AdtEntity(CoordinatorEntity[AdtCoordinator]):
    _attr_has_entity_name = True

    def __init__(self, coordinator: AdtCoordinator, device_id: str, key: str) -> None:
        super().__init__(coordinator)
        self._device_id = device_id
        self._attr_unique_id = key
        device = self._device or {}
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, device_id)},
            manufacturer=MANUFACTURER,
            name=device.get("user_device_name") or device.get("device_name") or device_id,
            model=device.get("model_no") or device.get("device_model_id"),
            serial_number=device.get("device_sn"),
        )

    @property
    def _device(self) -> dict[str, Any] | None:
        return self.coordinator.data.devices.get(self._device_id)

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        device = self._device
        if device is None or device.get("mas_connection") is None:
            return True
        return device["mas_connection"] == DEVICE_CONNECTED
