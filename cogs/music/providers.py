"""Route user input before it reaches a media extractor."""
from __future__ import annotations

import http.client
import json
import os
import re
from urllib.parse import parse_qs, urlencode, urlsplit

SEARCH_RESULTS = 5
YT_SEARCH = f"ytsearch{SEARCH_RESULTS}:"
SC_SEARCH = f"scsearch{SEARCH_RESULTS}:"
SITES = {
    "soundcloud.com": "SoundCloud",
    "youtube.com": "YouTube",
    "youtu.be": "YouTube",
    "bandcamp.com": "Bandcamp",
    "audiomack.com": "Audiomack",
}
MEDIA = (".mp3", ".aac", ".ogg", ".opus", ".wav", ".flac", ".m4a")


def hostname(url):
    if not url or "\\" in url or any(c.isspace() or ord(c) < 32 for c in url):
        return ""
    try:
        parts = urlsplit(url)
        if (parts.scheme in ("http", "https") and parts.username is None
                and parts.port in (None, 443 if parts.scheme == "https" else 80)
                and re.fullmatch(r"[a-z0-9.-]+", parts.hostname or "")):
            return parts.hostname
    except ValueError:
        pass
    return ""


def provider(url):
    host = hostname(url)
    if host == "music.youtube.com":
        return "YouTube Music"
    for domain, name in SITES.items():
        if host == domain or host.endswith("." + domain):
            return name
    return None


def default_site():
    return "youtube" if os.getenv("MUSIC_SEARCH_PROVIDER", "").strip().lower() in ("youtube", "yt") else "soundcloud"


def search_query(text, site=None):
    prefix, separator, rest = text.partition(":")
    site = site or default_site()
    if prefix.lower() in ("yt", "sc") and separator:
        site = prefix.lower()
        text = rest.strip()
    if not text:
        raise ValueError("검색어를 입력해 주세요.")
    return (YT_SEARCH if site in ("youtube", "yt") else SC_SEARCH) + text


def route(text, site=None):
    """Return a lookup kind and its validated argument."""
    text = text.strip()
    if text.startswith("<") and text.endswith(">") and "://" in text:
        text = text[1:-1]
    radio = text.lower().startswith("radio:")
    url = text[6:].strip() if radio else text
    if not radio and "://" not in url:
        return "search", search_query(text, site)
    host = hostname(url)
    if not host:
        raise ValueError("링크 주소와 포트를 확인해 주세요.")
    if not radio and provider(url):
        # Shared videos often carry an unrelated playlist or mix parameter.
        # Keep explicit /playlist links intact.
        if provider(url) in ("YouTube", "YouTube Music"):
            parts = urlsplit(url)
            path = parts.path.strip("/")
            video = ""
            if host == "youtu.be":
                video = path
            elif path == "watch":
                video = parse_qs(parts.query).get("v", [""])[0]
            elif path.startswith(("shorts/", "embed/", "live/")):
                video = path.split("/", 1)[1]
            if re.fullmatch(r"[A-Za-z0-9_-]{11}", video):
                domain = "music.youtube.com" if host == "music.youtube.com" else "www.youtube.com"
                url = f"https://{domain}/watch?v={video}"
        return "site", url
    if not radio and host in ("open.spotify.com", "music.apple.com"):
        return "match", url
    if url.startswith("https://") and (radio or urlsplit(url).path.lower().endswith(MEDIA)):
        return ("radio" if radio else "file"), url
    raise ValueError("지원하는 음악 사이트나 HTTPS 오디오 파일 링크를 사용해 주세요.")


def _json(host, path, params):
    conn = http.client.HTTPSConnection(host, timeout=8)
    try:
        conn.request("GET", path + "?" + urlencode(params))
        reply = conn.getresponse()
        if reply.status != 200:
            raise ValueError("곡 정보를 가져올 수 없어요.")
        return json.loads(reply.read(256 * 1024))
    finally:
        conn.close()


def match_query(url, site=None):
    parts = urlsplit(url)
    if parts.hostname == "open.spotify.com":
        match = re.fullmatch(r"/(?:intl-[a-z-]+/)?track/([a-zA-Z0-9]{22})/?", parts.path)
        if not match:
            raise ValueError("Spotify 개별 곡 링크를 사용해 주세요.")
        data = _json("open.spotify.com", "/oembed", {"url": "https://open.spotify.com/track/" + match[1]})
        text = f"{data.get('author_name', '')} {data.get('title', '')}".strip()
    else:
        match = re.fullmatch(r"/([a-z]{2})/(song|album)/(?:[^/]+/)?([0-9]+)/?", parts.path)
        if not match:
            raise ValueError("Apple Music 개별 곡 링크를 사용해 주세요.")
        ident = match[3] if match[2] == "song" else parse_qs(parts.query).get("i", [""])[0]
        if not re.fullmatch("[0-9]+", ident):
            raise ValueError("Apple Music 개별 곡 링크를 사용해 주세요.")
        data = _json("itunes.apple.com", "/lookup", {"id": ident, "country": match[1]})
        text = next((f"{item['artistName']} {item['trackName']}" for item in data.get("results", [])
                     if item.get("trackName") and item.get("artistName")), "")
    if not text:
        raise ValueError("곡 정보를 확인할 수 없어요.")
    return search_query(text, site)


def is_youtube(query):
    return bool(query and (query.startswith(YT_SEARCH) or provider(query) in ("YouTube", "YouTube Music")))


class EmptyAudioStream(RuntimeError):
    """The stream opened in FFmpeg produced no PCM frames."""


def youtube_blocked(exc):
    message = str(exc).lower()
    return any(term in message for term in ("sign in", "not a bot", "http error 403", "http error 429"))


def youtube_title(video_id):
    if not re.fullmatch(r"[A-Za-z0-9_-]{11}", video_id):
        raise ValueError("Invalid video ID")
    data = _json("www.youtube.com", "/oembed", {
        "url": f"https://www.youtube.com/watch?v={video_id}", "format": "json",
    })
    return (data.get("title") or "").strip()


def youtube_failure(exc):
    """Report the cause without exposing request URLs, cookies or raw errors."""
    message = str(exc).lower()
    if isinstance(exc, TimeoutError) or "timed out" in message:
        return "YouTube 응답 시간이 초과됐어요. 잠시 후 다시 시도해 주세요."
    if "name resolution" in message or "getaddrinfo" in message:
        return "봇 서버에서 YouTube 주소를 확인하지 못했어요. 서버의 DNS 연결을 확인해 주세요."
    if "private video" in message or "video unavailable" in message or "not available in your country" in message:
        return "현재 봇 서버에서 볼 수 없는 YouTube 영상이에요. 공개 상태와 지역 제한을 확인해 주세요."
    if "not a bot" in message:
        return "YouTube가 봇 서버에 로그인 인증을 요구해 재생할 수 없어요."
    if youtube_blocked(exc):
        return "YouTube가 봇 서버의 요청을 제한하거나 로그인을 요구했어요."
    if "format" in message or "javascript" in message:
        return "YouTube에서 재생 가능한 음원을 받지 못했어요. 운영자는 yt-dlp와 Deno 설치를 확인해 주세요."
    return "YouTube에서 정보를 불러오지 못했어요. 잠시 후 다시 시도하거나 다른 공개 영상을 선택해 주세요."
