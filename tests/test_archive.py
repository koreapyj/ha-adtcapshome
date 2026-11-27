from __future__ import annotations

from collections.abc import AsyncIterator, Callable
import os
from pathlib import Path, PurePosixPath
import time
from typing import Any

import pytest

from custom_components.adtcapshome.api import AdtConnectionError
from custom_components.adtcapshome.archive import (
    RecordingArchive,
    TemplateError,
    render_template,
    validate_template,
)
from custom_components.adtcapshome.const import DEFAULT_ARCHIVE_TEMPLATE

DEVICE_ID = "R10000000001"


class FakeHass:
    async def async_add_executor_job(self, func: Callable[..., Any], *args: Any) -> Any:
        return func(*args)


class FakeClient:
    def __init__(self) -> None:
        self.downloads: list[str] = []
        self.break_midway = False

    async def async_iter_download(self, url: str) -> AsyncIterator[bytes]:
        self.downloads.append(url)
        yield b"video-"
        if self.break_midway:
            raise AdtConnectionError("dropped")
        yield url.encode()

    async def async_get_media_url(self, path: str, minutes: int = 1440) -> str:
        return f"https://fresh.example/{path}"


def recording(noti_id: str, date: str, clock: str) -> dict[str, Any]:
    return {
        "noti_id": noti_id,
        "device_id": DEVICE_ID,
        "device_type": "DOORCAM",
        "status_type": "DOORVIEW_INVADER",
        "log_date": date,
        "log_time": clock,
        "movie_path_url": f"https://cdn.example/{noti_id}.mp4",
    }


def archive(base: Path, template: str, retention: int = 0) -> tuple[RecordingArchive, FakeClient]:
    client = FakeClient()
    return RecordingArchive(FakeHass(), client, str(base), template, retention), client  # type: ignore[arg-type]


def test_default_template_layout() -> None:
    assert render_template(DEFAULT_ARCHIVE_TEMPLATE, recording("N1", "2026-11-28", "05:18:37")) == (
        PurePosixPath(f"DOORCAM/{DEVICE_ID}/2026/11/28/{DEVICE_ID}_2026-11-28_05-18-37.mp4")
    )


def test_field_values_cannot_add_path_components() -> None:
    item = recording("../../etc", "2026-11-28", "05:18:37")
    assert render_template("{device_name}/{noti_id}.mp4", item, "a/b\\c") == PurePosixPath(
        "a_b_c/_.._etc.mp4"
    )


@pytest.mark.parametrize(
    "template",
    [
        "../{time}.mp4",
        "/abs/{time}.mp4",
        "{time:../%Y}.mp4",
        "a/../../{time}.mp4",
        "{unknown}/{time}.mp4",
        "{time.__class__}.mp4",
        "{device_id!r}{time}.mp4",
        "{time",
        "fixed.mp4",
        "",
    ],
)
def test_unsafe_templates_are_rejected(template: str) -> None:
    with pytest.raises(TemplateError):
        validate_template(template)


async def test_downloads_once_and_leaves_no_partial_file(tmp_path: Path) -> None:
    store, client = archive(tmp_path, "{noti_id}.mp4")
    item = recording("N1", "2026-11-28", "05:18:37")

    client.break_midway = True
    assert await store.async_archive(item) is None
    assert list(tmp_path.iterdir()) == []

    client.break_midway = False
    path = await store.async_archive(item)
    assert path == tmp_path / "N1.mp4"
    assert path.read_bytes() == b"video-https://cdn.example/N1.mp4"
    assert await store.async_archive(item) == path
    assert len(client.downloads) == 2


async def test_missing_base_folder_is_never_created(tmp_path: Path) -> None:
    base = tmp_path / "unmounted"
    store, client = archive(base, "{noti_id}.mp4")
    item = recording("N1", "2026-11-28", "05:18:37")
    assert await store.async_reconcile([item]) == 0
    assert not base.exists()
    assert client.downloads == []

    base.mkdir()
    assert await store.async_reconcile([item]) == 1


async def test_cleanup_only_deletes_old_files_matching_the_template(tmp_path: Path) -> None:
    store, _ = archive(tmp_path, DEFAULT_ARCHIVE_TEMPLATE, retention=7)
    old = time.time() - 30 * 86400

    def make(rel: str, mtime: float | None) -> Path:
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x")
        if mtime:
            os.utime(path, (mtime, mtime))
        return path

    expired = make(f"DOORCAM/{DEVICE_ID}/2026/10/01/{DEVICE_ID}_2026-10-01_01-02-03.mp4", old)
    fresh = make(f"DOORCAM/{DEVICE_ID}/2026/11/28/{DEVICE_ID}_2026-11-28_01-02-03.mp4", None)
    unrelated = make("Movies/holiday.mp4", old)
    other_ext = make(f"DOORCAM/{DEVICE_ID}/2026/10/02/notes.txt", old)

    assert await store.async_cleanup() == 1
    assert not expired.exists()
    assert not expired.parent.exists()
    assert fresh.exists() and unrelated.exists() and other_ext.exists()
