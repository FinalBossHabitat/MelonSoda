from __future__ import annotations

import os
import re
import time
from urllib.parse import parse_qs, urlsplit

import yt_dlp
from yt_dlp.networking.impersonate import ImpersonateTarget
from yt_dlp.utils import DownloadError

from .models import MAX_QUEUE, Track
from .providers import SC_SEARCH, YT_SEARCH, is_youtube, provider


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
    "skip_download": True,
    "socket_timeout": 10,
    "retries": 1,
    "extractor_retries": 1,
    "format": "bestaudio/best",
    "allowed_extractors": ["soundcloud.*", "youtube.*", "bandcamp.*", "audiomack.*"],
    "js_runtimes": {"deno": {}, "node": {}},
}


def _extract(query, *, playlist):
    site = provider(query)
    if not site and not query.startswith((SC_SEARCH, YT_SEARCH)):
        raise ValueError("지원하지 않는 음악 링크입니다.")
    options = dict(YDL_OPTIONS, playlistend=MAX_QUEUE if playlist else 1,
                   noplaylist=not playlist, extract_flat="in_playlist" if playlist else False)
    soundcloud = site == "SoundCloud" or query.startswith(SC_SEARCH)
    if soundcloud and SOUNDCLOUD_IMPERSONATE:
        options["impersonate"] = SOUNDCLOUD_IMPERSONATE
    with yt_dlp.YoutubeDL(options) as ydl:
        if soundcloud:
            _seed_soundcloud_client_id(ydl)
        try:
            return ydl.extract_info(query, download=False)
        except DownloadError as exc:
            transient = ("timed out", "temporary failure in name resolution", "connection reset",
                         "http error 502", "http error 503", "http error 504")
            if not is_youtube(query) or not any(error in str(exc).lower() for error in transient):
                raise
            # Retry once inside the caller's overall timeout. Never retry access restrictions.
            time.sleep(0.4)
            return ydl.extract_info(query, download=False)


def media_entries(query: str) -> list[dict]:
    result = _extract(query, playlist=True)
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


def track_from_info(info: dict, requester: str) -> Track | None:
    url = next((info.get(k) for k in ("webpage_url", "url", "original_url")
                if provider(info.get(k))), None)
    if not url:
        return None
    return Track(
        title=info.get("title") or "제목 없음",
        webpage_url=url,
        duration=int(info["duration"]) if info.get("duration") else None,
        requester=requester,
        artwork=info.get("thumbnail"),
        live=bool(info.get("is_live")),
    )


def extract_stream(url: str) -> dict:
    info = _extract(url, playlist=False)
    if info and info.get("entries"):
        info = next((entry for entry in info["entries"] if entry), None)
    if not info or not (info.get("url") or "").startswith(("http://", "https://")):
        raise RuntimeError("오디오 주소를 찾지 못했어요.")
    return info


def cache_stream(cache, url, info):
    """Keep signed streams briefly, with a margin before advertised expiry."""
    stream = info.get("url") or ""
    if not provider(url) or info.get("is_live") or not stream.startswith(("http://", "https://")):
        return
    if info.get("_type") in ("url", "url_transparent", "playlist") or url == stream:
        return
    ttl = 300
    for name, values in parse_qs(urlsplit(stream).query).items():
        if name.lower() in ("exp", "expire", "expires") and values[0].isdigit():
            ttl = min(ttl, int(values[0]) - time.time() - 30)
    if ttl > 0:
        keys = ("url", "webpage_url", "http_headers", "thumbnail", "protocol", "ext", "duration")
        cache.put(("stream", url), {k: info.get(k) for k in keys}, ttl)
