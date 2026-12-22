from __future__ import annotations

import os
import re

import yt_dlp
from yt_dlp.networking.impersonate import ImpersonateTarget

from .models import MAX_QUEUE, Track


def _soundcloud_impersonate_target() -> ImpersonateTarget | None:
    """Choose the newest Chrome fingerprint supported by the installed curl-cffi."""
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
        available = ydl._get_available_impersonate_targets()
    chrome_targets = [
        target
        for target, _handler in available
        if target.client == "chrome" and target.os in ("windows", "macos") and target.version
    ]
    if not chrome_targets:
        return None
    return max(chrome_targets, key=lambda target: float(target.version))


SOUNDCLOUD_IMPERSONATE = _soundcloud_impersonate_target()
YDL_OPTIONS = {
    "quiet": True,
    "no_warnings": True,
    "extract_flat": "in_playlist",
    "skip_download": True,
    **({"impersonate": SOUNDCLOUD_IMPERSONATE} if SOUNDCLOUD_IMPERSONATE else {}),
}


def soundcloud_entries(query: str) -> list[dict]:
    with yt_dlp.YoutubeDL({**YDL_OPTIONS, "playlistend": MAX_QUEUE, "socket_timeout": 10}) as ydl:
        _seed_soundcloud_client_id(ydl)
        result = ydl.extract_info(query, download=False)
    if not result:
        return []
    if result.get("entries") is not None:
        return [entry for entry in result["entries"] if entry][:MAX_QUEUE]
    return [result]


def _seed_soundcloud_client_id(ydl: yt_dlp.YoutubeDL) -> None:
    """Seed yt-dlp's SoundCloud cache to avoid fetching the WAF-blocked homepage."""
    client_id = os.getenv("SOUNDCLOUD_CLIENT_ID", "").strip()
    if client_id and re.fullmatch(r"[0-9a-zA-Z]{32}", client_id):
        ydl.cache.store("soundcloud", "client_id", client_id)


def has_soundcloud_client_id() -> bool:
    return bool(re.fullmatch(r"[0-9a-zA-Z]{32}", os.getenv("SOUNDCLOUD_CLIENT_ID", "").strip()))


def track_from_info(info: dict, requester: str) -> Track | None:
    url = info.get("webpage_url") or info.get("original_url") or info.get("url")
    if not url:
        return None
    return Track(
        title=info.get("title") or "제목 없음",
        webpage_url=url,
        duration=int(info["duration"]) if info.get("duration") else None,
        requester=requester,
        artwork=info.get("thumbnail"),
    )


def extract_stream(url: str) -> dict:
    with yt_dlp.YoutubeDL({
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "format": "bestaudio/best",
        **({"impersonate": SOUNDCLOUD_IMPERSONATE} if SOUNDCLOUD_IMPERSONATE else {}),
    }) as ydl:
        _seed_soundcloud_client_id(ydl)
        info = ydl.extract_info(url, download=False)
    if info and info.get("entries"):
        info = next((entry for entry in info["entries"] if entry), None)
    if not info or not info.get("url"):
        raise RuntimeError("SoundCloud 오디오 주소를 찾지 못했어요.")
    return info
