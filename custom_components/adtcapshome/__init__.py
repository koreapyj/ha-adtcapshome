from __future__ import annotations

import logging
from pathlib import Path

from homeassistant.const import CONF_TOKEN, Platform
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.aiohttp_client import async_create_clientsession, async_get_clientsession

from .api import AdtCapsHomeClient
from .archive import RecordingArchive, TemplateError, validate_template
from .const import (
    CONF_ARCHIVE_ENABLED,
    CONF_ARCHIVE_MEDIA_DIR,
    CONF_ARCHIVE_RETENTION_DAYS,
    CONF_ARCHIVE_SUBPATH,
    CONF_ARCHIVE_TEMPLATE,
    DEFAULT_ARCHIVE_RETENTION_DAYS,
    DEFAULT_ARCHIVE_TEMPLATE,
)
from .coordinator import AdtConfigEntry, AdtCoordinator, AdtRuntimeData

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [
    Platform.ALARM_CONTROL_PANEL,
    Platform.BINARY_SENSOR,
    Platform.CAMERA,
    Platform.EVENT,
    Platform.IMAGE,
]


def resolve_archive_dir(hass: HomeAssistant, media_dir: str | None, subpath: str | None) -> Path | None:
    root = hass.config.media_dirs.get(media_dir or "")
    if not root:
        return None
    parts = [p for p in (subpath or "").replace("\\", "/").split("/") if p]
    if any(p in ("..", ".") for p in parts):
        return None
    return Path(root).joinpath(*parts)


def _build_archive(
    hass: HomeAssistant, entry: AdtConfigEntry, client: AdtCapsHomeClient
) -> RecordingArchive | None:
    options = entry.options
    if not options.get(CONF_ARCHIVE_ENABLED):
        return None
    base = resolve_archive_dir(
        hass, options.get(CONF_ARCHIVE_MEDIA_DIR), options.get(CONF_ARCHIVE_SUBPATH)
    )
    template = options.get(CONF_ARCHIVE_TEMPLATE) or DEFAULT_ARCHIVE_TEMPLATE
    try:
        validate_template(template)
    except TemplateError as err:
        _LOGGER.error("Recording archive is disabled, invalid path template: %s", err)
        return None
    if base is None:
        _LOGGER.error("Recording archive is disabled, the media folder is not available")
        return None
    return RecordingArchive(
        hass,
        client,
        str(base),
        template,
        int(options.get(CONF_ARCHIVE_RETENTION_DAYS, DEFAULT_ARCHIVE_RETENTION_DAYS)),
    )


async def async_setup_entry(hass: HomeAssistant, entry: AdtConfigEntry) -> bool:
    @callback
    def _token_updated(token: str) -> None:
        hass.config_entries.async_update_entry(entry, data={**entry.data, CONF_TOKEN: token})

    # The API keeps the login in cookies, so it needs a session of its own.
    client = AdtCapsHomeClient(
        async_create_clientsession(hass), entry.data[CONF_TOKEN], _token_updated
    )
    coordinator = AdtCoordinator(
        hass, entry, client, async_get_clientsession(hass), _build_archive(hass, entry, client)
    )
    await coordinator.async_config_entry_first_refresh()

    entry.runtime_data = AdtRuntimeData(client=client, coordinator=coordinator)
    await coordinator.async_start()
    entry.async_on_unload(coordinator.async_stop)

    options = dict(entry.options)

    async def _async_options_updated(hass: HomeAssistant, entry: AdtConfigEntry) -> None:
        # Token refreshes also land here; only a change of options needs a reload.
        if dict(entry.options) != options:
            await hass.config_entries.async_reload(entry.entry_id)

    entry.async_on_unload(entry.add_update_listener(_async_options_updated))

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)
    return True


async def async_unload_entry(hass: HomeAssistant, entry: AdtConfigEntry) -> bool:
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
