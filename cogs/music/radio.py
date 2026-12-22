"""A single cancelable recommendation lookup after the manual queue drains."""
from __future__ import annotations

import asyncio
import logging
import re
from urllib.parse import urlsplit

from .soundcloud import soundcloud_entries, track_from_info

log = logging.getLogger(__name__)


def permalink(url):
    parts = urlsplit(url)
    if (parts.scheme in ("https", "http") and parts.hostname in ("soundcloud.com", "www.soundcloud.com", "m.soundcloud.com")
            and re.fullmatch(r"/[\w-]+/[\w-]+/?", parts.path)):
        return "https://soundcloud.com" + parts.path.rstrip("/")
    return None


def idle(player):
    return (player.radio and not player.closing and not player.quiz_task and not player.current
            and not player.queue and player.voice and player.voice.is_connected()
            and any(not member.bot for member in player.voice.channel.members))


def start_radio(player):
    if not player.radio_seed or not idle(player) or player.radio_task:
        return
    player.radio_status = "추천 곡을 찾고 있어요…"
    player.radio_task = asyncio.create_task(_recommend(player))
    player.changed.set()


async def _recommend(player):
    from .playback import play_loop

    try:
        entries = await asyncio.wait_for(
            asyncio.to_thread(soundcloud_entries, player.radio_seed + "/recommended"), 15)
        if not idle(player):
            player.radio_status = ""
            return
        for entry in entries:
            track = track_from_info(entry, "📻 MelonSoda")
            if not track:
                continue
            url = permalink(track.webpage_url)
            if not url or url == player.radio_seed or url in player.recent:
                continue
            track.webpage_url = url
            track.automatic = True
            player.queue.append(track)
            player.radio_status = ""
            player.task = asyncio.create_task(play_loop(player))
            return
        player.radio_status = "새 추천 곡이 없어요. /재생으로 다른 곡을 신청하세요."
    except Exception as exc:
        log.warning("라디오 추천 실패 guild=%s error=%s", player.guild_id, type(exc).__name__)
        player.radio_status = "추천을 불러오지 못했어요. /재생으로 다시 시작하세요."
    finally:
        if player.radio_task is asyncio.current_task():
            player.radio_task = None
            player.changed.set()


def cancel_lookup(player):
    if player.radio_task:
        player.radio_task.cancel()
        player.radio_task = None
    player.radio_status = ""


def set_radio(player, enabled):
    player.radio = enabled
    cancel_lookup(player)
    if enabled:
        start_radio(player)
    player.changed.set()
    return "📻 라디오를 켰어요. SoundCloud 곡이 끝나면 추천 곡을 이어서 재생해요." if enabled else "📻 라디오를 껐어요."
