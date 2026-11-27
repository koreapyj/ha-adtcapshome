from __future__ import annotations

from typing import Any

from homeassistant.components.diagnostics import async_redact_data
from homeassistant.const import CONF_TOKEN
from homeassistant.core import HomeAssistant

from .const import CONF_USER_ID
from .coordinator import AdtConfigEntry

TO_REDACT = {
    CONF_TOKEN,
    CONF_USER_ID,
    "user_id",
    "contract_no",
    "device_sn",
    "device_sn_zigbee",
    "account",
    "device_key",
    "ipcamera_id",
    "ipcamera_password",
    "ipcamera_uuid",
    "movie_path",
    "movie_path_url",
    "thumb_path",
    "thumb_path_url",
    "noti_id",
    "space_id",
}


async def async_get_config_entry_diagnostics(
    hass: HomeAssistant, entry: AdtConfigEntry
) -> dict[str, Any]:
    coordinator = entry.runtime_data.coordinator
    data = coordinator.data
    return {
        "entry": async_redact_data(
            {"data": dict(entry.data), "options": dict(entry.options)}, TO_REDACT
        ),
        "push_connected": coordinator.subscriber.connected,
        "archive_enabled": coordinator.archive is not None,
        "space_count": len(data.space_ids),
        "devices": async_redact_data(list(data.devices.values()), TO_REDACT),
        "partitions": async_redact_data(list(data.partitions.values()), TO_REDACT),
        "sensors": async_redact_data(list(data.sensors.values()), TO_REDACT),
        "recordings": async_redact_data(data.recordings[:5], TO_REDACT),
    }
