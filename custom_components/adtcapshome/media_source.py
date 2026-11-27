from __future__ import annotations

from typing import Any

from homeassistant.components.media_player import BrowseError, MediaClass
from homeassistant.components.media_source import (
    BrowseMediaSource,
    MediaSource,
    MediaSourceItem,
    PlayMedia,
    Unresolvable,
)
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant

from .api import AdtError
from .const import DOMAIN
from .coordinator import AdtConfigEntry, AdtCoordinator

MIME_TYPE = "video/mp4"


async def async_get_media_source(hass: HomeAssistant) -> AdtMediaSource:
    return AdtMediaSource(hass)


class AdtMediaSource(MediaSource):
    name = "ADT Caps Home"

    def __init__(self, hass: HomeAssistant) -> None:
        super().__init__(DOMAIN)
        self.hass = hass

    def _entries(self) -> list[AdtConfigEntry]:
        return [
            entry
            for entry in self.hass.config_entries.async_entries(DOMAIN)
            if entry.state is ConfigEntryState.LOADED
        ]

    def _coordinator(self, entry_id: str) -> AdtCoordinator:
        for entry in self._entries():
            if entry.entry_id == entry_id:
                return entry.runtime_data.coordinator
        raise BrowseError("ADT Caps Home account is not loaded")

    async def _recordings(self, coordinator: AdtCoordinator) -> list[dict[str, Any]]:
        try:
            return await coordinator.async_get_all_recordings()
        except AdtError as err:
            raise BrowseError(f"Could not read recordings: {err}") from err

    async def async_resolve_media(self, item: MediaSourceItem) -> PlayMedia:
        parts = (item.identifier or "").split("/")
        if len(parts) != 4:
            raise Unresolvable("Not a recording")
        entry_id, _device_id, _date, noti_id = parts
        try:
            coordinator = self._coordinator(entry_id)
            recordings = await self._recordings(coordinator)
        except BrowseError as err:
            raise Unresolvable(str(err)) from err
        clip = next((r for r in recordings if r.get("noti_id") == noti_id), None)
        if clip is None:
            raise Unresolvable("Recording is no longer on the server")
        url = clip.get("movie_path_url")
        if not url and clip.get("movie_path"):
            try:
                url = await coordinator.client.async_get_media_url(clip["movie_path"])
            except AdtError as err:
                raise Unresolvable(str(err)) from err
        if not url:
            raise Unresolvable("Recording has no video")
        return PlayMedia(url, MIME_TYPE)

    async def async_browse_media(self, item: MediaSourceItem) -> BrowseMediaSource:
        parts = [p for p in (item.identifier or "").split("/") if p]
        entries = self._entries()
        if not parts:
            if len(entries) == 1:
                parts = [entries[0].entry_id]
            else:
                return self._folder(
                    None,
                    self.name,
                    [self._folder(e.entry_id, e.title) for e in entries],
                )

        coordinator = self._coordinator(parts[0])
        recordings = await self._recordings(coordinator)
        names = coordinator.device_names()

        if len(parts) == 1:
            device_ids = dict.fromkeys(str(r.get("device_id")) for r in recordings)
            return self._folder(
                parts[0],
                self.name,
                [
                    self._folder(f"{parts[0]}/{device_id}", names.get(device_id, device_id))
                    for device_id in device_ids
                ],
            )

        device_id = parts[1]
        clips = [r for r in recordings if str(r.get("device_id")) == device_id]
        if len(parts) == 2:
            dates = dict.fromkeys(str(r.get("log_date")) for r in clips)
            return self._folder(
                "/".join(parts),
                names.get(device_id, device_id),
                [self._folder(f"{parts[0]}/{device_id}/{date}", date) for date in dates],
            )

        date = parts[2]
        return self._folder(
            "/".join(parts[:3]),
            f"{names.get(device_id, device_id)} {date}",
            [
                BrowseMediaSource(
                    domain=DOMAIN,
                    identifier=f"{parts[0]}/{device_id}/{date}/{clip['noti_id']}",
                    media_class=MediaClass.VIDEO,
                    media_content_type=MIME_TYPE,
                    title=" ".join(
                        str(v) for v in (clip.get("log_time"), clip.get("statusName")) if v
                    ),
                    can_play=True,
                    can_expand=False,
                    thumbnail=clip.get("thumb_path_url"),
                )
                for clip in clips
                if str(clip.get("log_date")) == date
            ],
        )

    def _folder(
        self, identifier: str | None, title: str, children: list[BrowseMediaSource] | None = None
    ) -> BrowseMediaSource:
        return BrowseMediaSource(
            domain=DOMAIN,
            identifier=identifier,
            media_class=MediaClass.DIRECTORY,
            media_content_type="",
            title=title,
            can_play=False,
            can_expand=True,
            children=children,
            children_media_class=MediaClass.VIDEO if children is not None else None,
        )
