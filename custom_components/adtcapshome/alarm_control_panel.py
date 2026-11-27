from __future__ import annotations

from typing import Any

from homeassistant.components.alarm_control_panel import (
    AlarmControlPanelEntity,
    AlarmControlPanelEntityFeature,
    AlarmControlPanelState,
)
from homeassistant.core import CALLBACK_TYPE, HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_call_later

from .api import AdtError
from .const import PARTITION_ARMED, PARTITION_DISARMED, REQUEST_ARM, REQUEST_DISARM
from .coordinator import AdtConfigEntry, AdtCoordinator
from .entity import AdtEntity

PENDING_TIMEOUT = 30

STATE_MAP = {
    PARTITION_ARMED: AlarmControlPanelState.ARMED_AWAY,
    PARTITION_DISARMED: AlarmControlPanelState.DISARMED,
}


async def async_setup_entry(
    hass: HomeAssistant, entry: AdtConfigEntry, async_add_entities: AddConfigEntryEntitiesCallback
) -> None:
    coordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    @callback
    def _add_new() -> None:
        new = [key for key in coordinator.data.partitions if key not in known]
        known.update(new)
        async_add_entities(AdtAlarmPanel(coordinator, key) for key in new)

    _add_new()
    entry.async_on_unload(coordinator.async_add_listener(_add_new))


class AdtAlarmPanel(AdtEntity, AlarmControlPanelEntity):
    _attr_supported_features = AlarmControlPanelEntityFeature.ARM_AWAY
    _attr_code_arm_required = False
    _attr_code_format = None
    _attr_name = None

    def __init__(self, coordinator: AdtCoordinator, key: str) -> None:
        self._key = key
        super().__init__(coordinator, str(coordinator.data.partitions[key]["device_id"]), key)
        self._pending: AlarmControlPanelState | None = None
        self._pending_target: AlarmControlPanelState | None = None
        self._cancel_pending: CALLBACK_TYPE | None = None

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        self.async_on_remove(
            self.coordinator.async_add_command_failed_listener(self._handle_command_failed)
        )
        self.async_on_remove(self._clear_pending)

    @property
    def _partition(self) -> dict[str, Any] | None:
        return self.coordinator.data.partitions.get(self._key)

    @property
    def available(self) -> bool:
        return super().available and self._partition is not None

    @property
    def alarm_state(self) -> AlarmControlPanelState | None:
        if self._pending is not None:
            return self._pending
        partition = self._partition
        return STATE_MAP.get(partition.get("partition_status")) if partition else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        partition = self._partition
        return {"partition_name": partition.get("partition_name")} if partition else None

    @callback
    def _clear_pending(self, *_: Any) -> None:
        if self._cancel_pending:
            self._cancel_pending()
            self._cancel_pending = None
        self._pending = None
        self._pending_target = None

    @callback
    def _handle_command_failed(self) -> None:
        if self._pending is not None:
            self._clear_pending()
            self.async_write_ha_state()

    @callback
    def _handle_coordinator_update(self) -> None:
        partition = self._partition
        if (
            self._pending is not None
            and partition is not None
            and STATE_MAP.get(partition.get("partition_status")) == self._pending_target
        ):
            self._clear_pending()
        super()._handle_coordinator_update()

    async def _async_command(
        self,
        request_state: str,
        pending: AlarmControlPanelState,
        target: AlarmControlPanelState,
    ) -> None:
        try:
            await self.coordinator.client.async_set_partition_state(self._device_id, request_state)
        except AdtError as err:
            raise HomeAssistantError(f"ADT Caps Home refused the command: {err}") from err

        @callback
        def _timed_out(_now: Any) -> None:
            self._cancel_pending = None
            self._clear_pending()
            self.async_write_ha_state()
            self.hass.async_create_task(self.coordinator.async_request_refresh())

        self._clear_pending()
        self._pending = pending
        self._pending_target = target
        self._cancel_pending = async_call_later(self.hass, PENDING_TIMEOUT, _timed_out)
        self.async_write_ha_state()

    async def async_alarm_arm_away(self, code: str | None = None) -> None:
        await self._async_command(
            REQUEST_ARM, AlarmControlPanelState.ARMING, AlarmControlPanelState.ARMED_AWAY
        )

    async def async_alarm_disarm(self, code: str | None = None) -> None:
        await self._async_command(
            REQUEST_DISARM, AlarmControlPanelState.DISARMING, AlarmControlPanelState.DISARMED
        )
