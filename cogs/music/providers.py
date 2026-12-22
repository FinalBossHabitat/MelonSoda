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


def search_query(text):
    prefix, separator, rest = text.partition(":")
    site = os.getenv("MUSIC_SEARCH_PROVIDER", "soundcloud").lower()
    if prefix.lower() in ("yt", "sc") and separator:
        site = prefix.lower()
        text = rest.strip()
    if not text:
        raise ValueError("검색어를 입력해 주세요.")
    return (YT_SEARCH if site in ("youtube", "yt") else SC_SEARCH) + text


def route(text):
    """Return a lookup kind and its validated argument."""
    text = text.strip()
    radio = text.lower().startswith("radio:")
    url = text[6:].strip() if radio else text
    if not radio and "://" not in url:
        return "search", search_query(text)
    host = hostname(url)
    if not host:
        raise ValueError("링크 주소와 포트를 확인해 주세요.")
    if not radio and provider(url):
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


def match_query(url):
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
    return search_query(text)
