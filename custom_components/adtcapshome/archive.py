from __future__ import annotations

import asyncio
from collections.abc import Iterable
from datetime import datetime, timedelta
import logging
import os
from pathlib import Path, PurePosixPath
import re
import string
from typing import TYPE_CHECKING, Any

from homeassistant.core import HomeAssistant

from .api import AdtError

if TYPE_CHECKING:
    from .api import AdtCapsHomeClient

_LOGGER = logging.getLogger(__name__)

TEMPLATE_FIELDS = ("device_type", "device_id", "device_name", "status_type", "noti_id", "time")
PART_SUFFIX = ".part"
_UNSAFE = re.compile(r'[\\/:*?"<>|\x00-\x1f]')


class TemplateError(ValueError):
    pass


def recording_time(item: dict[str, Any]) -> datetime | None:
    try:
        return datetime.strptime(
            f"{item['log_date']} {str(item['log_time'])[:8]}", "%Y-%m-%d %H:%M:%S"
        )
    except (KeyError, ValueError):
        return None


def _safe(value: Any) -> str:
    text = _UNSAFE.sub("_", str(value or "")).strip().strip(".")
    return text or "unknown"


def _parse(template: str) -> list[tuple[str, str | None, str]]:
    try:
        parts = list(string.Formatter().parse(template))
    except ValueError as err:
        raise TemplateError(str(err)) from err
    result = []
    for literal, field, spec, conversion in parts:
        if field is not None:
            if field not in TEMPLATE_FIELDS or conversion:
                raise TemplateError(f"unknown field: {field}")
            if spec and field != "time":
                raise TemplateError(f"format not allowed for field: {field}")
            if "{" in (spec or ""):
                raise TemplateError("nested fields are not allowed")
        result.append((literal, field, spec or ""))
    return result


def render_template(template: str, item: dict[str, Any], device_name: str | None = None) -> PurePosixPath:
    when = recording_time(item)
    if when is None:
        raise TemplateError("recording has no usable time")
    values = {
        "device_type": _safe(item.get("device_type")),
        "device_id": _safe(item.get("device_id")),
        "device_name": _safe(device_name or item.get("user_device_name")),
        "status_type": _safe(item.get("status_type")),
        "noti_id": _safe(item.get("noti_id")),
    }
    out = []
    for literal, field, spec in _parse(template):
        out.append(literal)
        if field == "time":
            # A time format may contain "/" to create date folders.
            out.append(when.strftime(spec) if spec else when.strftime("%Y-%m-%d_%H-%M-%S"))
        elif field is not None:
            out.append(values[field])
    path = PurePosixPath("".join(out))
    if path.is_absolute() or not path.parts or any(p in ("..", ".") for p in path.parts):
        raise TemplateError("path must stay inside the archive folder")
    if "\\" in str(path) or "\x00" in str(path):
        raise TemplateError("path contains invalid characters")
    return path


def validate_template(template: str) -> None:
    sample = {
        "device_type": "DOORCAM",
        "device_id": "R10000000000",
        "status_type": "DOORVIEW_INVADER",
        "noti_id": "N_sample_0000000",
        "log_date": "2026-01-02",
        "log_time": "03:04:05",
    }
    render_template(template, sample, "Door")
    if "{time" not in template and "{noti_id" not in template:
        raise TemplateError("template must contain {time} or {noti_id}")


def template_regex(template: str) -> re.Pattern[str]:
    out = []
    for literal, field, spec in _parse(template):
        out.append(re.escape(literal))
        if field == "time":
            out.append(".+?" if spec else r"[^/]+?")
        elif field is not None:
            out.append(r"[^/]+?")
    return re.compile("".join(out))


class RecordingArchive:
    def __init__(
        self,
        hass: HomeAssistant,
        client: AdtCapsHomeClient,
        base_dir: str,
        template: str,
        retention_days: int = 0,
    ) -> None:
        self._hass = hass
        self._client = client
        self._base = Path(base_dir)
        self._template = template
        self._retention_days = retention_days
        self._lock = asyncio.Lock()
        self._base_missing_logged = False
        self._failed: set[str] = set()

    @property
    def base_dir(self) -> Path:
        return self._base

    def _target(self, item: dict[str, Any], device_name: str | None) -> Path | None:
        try:
            return self._base / render_template(self._template, item, device_name)
        except TemplateError as err:
            _LOGGER.debug("Cannot build archive path for %s: %s", item.get("noti_id"), err)
            return None

    def _base_ready(self) -> bool:
        # Never created here: a missing folder may be an unmounted network share.
        ready = self._base.is_dir() and os.access(self._base, os.W_OK)
        if not ready and not self._base_missing_logged:
            _LOGGER.warning(
                "Recording archive folder %s is missing or not writable; skipping archiving",
                self._base,
            )
        self._base_missing_logged = not ready
        return ready

    async def async_archive(
        self, item: dict[str, Any], device_name: str | None = None
    ) -> Path | None:
        async with self._lock:
            return await self._async_archive(item, device_name)

    async def _async_archive(self, item: dict[str, Any], device_name: str | None) -> Path | None:
        target = self._target(item, device_name)
        if target is None:
            return None

        def _prepare() -> str:
            if not self._base_ready():
                return "unavailable"
            if target.exists():
                return "exists"
            target.parent.mkdir(parents=True, exist_ok=True)
            return "download"

        state = await self._hass.async_add_executor_job(_prepare)
        if state == "exists":
            return target
        if state == "unavailable":
            return None

        part = target.with_name(target.name + PART_SUFFIX)
        noti_id = str(item.get("noti_id"))
        try:
            url = item.get("movie_path_url")
            try:
                if not url:
                    raise AdtError("no signed URL in list")
                await self._async_download(url, part)
            except AdtError:
                if not item.get("movie_path"):
                    raise
                url = await self._client.async_get_media_url(item["movie_path"])
                await self._async_download(url, part)
        except (AdtError, OSError) as err:
            if noti_id not in self._failed:
                _LOGGER.warning("Could not archive recording %s: %s", noti_id, err)
            else:
                _LOGGER.debug("Could not archive recording %s: %s", noti_id, err)
            self._failed.add(noti_id)
            await self._hass.async_add_executor_job(_unlink_quietly, part)
            return None

        when = recording_time(item)

        def _finish() -> None:
            if when is not None:
                stamp = when.timestamp()
                os.utime(part, (stamp, stamp))
            os.replace(part, target)

        try:
            await self._hass.async_add_executor_job(_finish)
        except OSError as err:
            _LOGGER.warning("Could not store recording %s: %s", noti_id, err)
            await self._hass.async_add_executor_job(_unlink_quietly, part)
            return None
        self._failed.discard(noti_id)
        _LOGGER.debug("Archived recording %s to %s", noti_id, target)
        return target

    async def _async_download(self, url: str, part: Path) -> None:
        handle = await self._hass.async_add_executor_job(part.open, "wb")
        size = 0
        try:
            async for chunk in self._client.async_iter_download(url):
                size += len(chunk)
                await self._hass.async_add_executor_job(handle.write, chunk)
        finally:
            await self._hass.async_add_executor_job(handle.close)
        if size == 0:
            raise AdtError("empty download")

    async def async_reconcile(
        self, items: Iterable[dict[str, Any]], device_names: dict[str, str] | None = None
    ) -> int:
        names = device_names or {}
        candidates = [
            (item, target)
            for item in items
            if (target := self._target(item, names.get(str(item.get("device_id"))))) is not None
        ]

        def _missing() -> list[dict[str, Any]] | None:
            if not self._base_ready():
                return None
            return [item for item, target in candidates if not target.exists()]

        missing = await self._hass.async_add_executor_job(_missing)
        if not missing:
            return 0
        added = 0
        # Oldest first, so an interruption leaves no gaps behind newer files.
        for item in reversed(missing):
            path = await self.async_archive(item, names.get(str(item.get("device_id"))))
            if path is not None:
                added += 1
        return added

    async def async_cleanup(self) -> int:
        if self._retention_days <= 0:
            return 0
        return await self._hass.async_add_executor_job(self._cleanup)

    def _cleanup(self) -> int:
        if not self._base_ready():
            return 0
        pattern = template_regex(self._template)
        cutoff = (datetime.now() - timedelta(days=self._retention_days)).timestamp()
        removed = 0
        emptied: set[Path] = set()
        for root, _dirs, files in os.walk(self._base):
            rel_root = Path(root).relative_to(self._base)
            for name in files:
                rel = (rel_root / name).as_posix()
                # Only files this template could have produced are ever deleted.
                if not pattern.fullmatch(rel):
                    continue
                full = Path(root) / name
                try:
                    if full.stat().st_mtime < cutoff:
                        full.unlink()
                        removed += 1
                        emptied.add(Path(root))
                except OSError as err:
                    _LOGGER.debug("Could not remove %s: %s", full, err)
        for folder in sorted(emptied, key=lambda p: len(p.parts), reverse=True):
            current = folder
            while current != self._base and self._base in current.parents:
                try:
                    current.rmdir()
                except OSError:
                    break
                current = current.parent
        if removed:
            _LOGGER.info("Removed %d archived recordings past retention", removed)
        return removed


def _unlink_quietly(path: Path) -> None:
    try:
        path.unlink()
    except OSError:
        pass
