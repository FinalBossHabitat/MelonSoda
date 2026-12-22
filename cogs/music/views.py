from __future__ import annotations

import asyncio
import re
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

import discord
from discord.ext import commands

from .models import GuildPlayer, Track, format_duration
from .providers import EmptyAudioStream, SC_SEARCH, SEARCH_RESULTS, YT_SEARCH, is_youtube, youtube_blocked, youtube_title
from .soundcloud import media_entries, track_from_info

if TYPE_CHECKING:
    from . import Music


def _queue_text(value: str, limit: int) -> str:
    text = discord.utils.escape_markdown(" ".join(value.split()), ignore_links=False)
    return text if len(text) <= limit else text[:limit - 1] + "…"


def queue_pages(player: GuildPlayer, color: discord.Color) -> list[discord.Embed]:
    """Snapshot the queue so page numbers stay stable while playback advances."""
    tracks = list(player.queue)
    header = []
    if current := player.current:
        header.append(
            f"▶️ **지금 재생 중** · {_queue_text(current.title, 100)} "
            f"({format_duration(current.duration)}) · {player.speed:g}배"
        )

    pages = []
    page_size = 10
    for start in range(0, max(1, len(tracks)), page_size):
        lines = header.copy()
        for index, track in enumerate(tracks[start:start + page_size], start + 1):
            lines.append(
                f"{index}. {_queue_text(track.title, 100)} · {track.platform} "
                f"({format_duration(track.duration)}) · {_queue_text(track.requester, 40)}"
            )
        pages.append(discord.Embed(
            title=f"🎶 재생 목록 · 대기 {len(tracks)}곡",
            description="\n".join(lines),
            color=color,
        ))
    return pages


class SearchSelect(discord.ui.Select):
    def __init__(self, cog: "Music", player: GuildPlayer, requester: discord.Member, results: list[Track]):
        self.cog = cog
        self.player = player
        self.requester = requester
        self.results = results
        options = [
            discord.SelectOption(
                label=track.title[:100],
                description=f"{format_duration(track.duration)} · {track.platform}"[:100],
                value=str(index),
            )
            for index, track in enumerate(results)
        ]
        super().__init__(placeholder="재생할 곡을 선택하세요", options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.requester.id:
            await interaction.response.send_message("검색한 사람만 곡을 선택할 수 있어요.", ephemeral=True)
            return
        track = self.results[int(self.values[0])]
        track.requester = self.requester.display_name
        try:
            await self.cog._enqueue(self.player, track, interaction.user)
        except commands.CommandError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.edit_message(content=f"✅ **{discord.utils.escape_mentions(track.title[:160])}** 을(를) 재생 목록에 추가했어요.", view=None)


class SearchView(discord.ui.View):
    def __init__(self, cog: "Music", player: GuildPlayer, requester: discord.Member, results: list[Track]):
        super().__init__(timeout=60)
        self.add_item(SearchSelect(cog, player, requester, results))

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True


def blocked_video_view(player, requester_id, query, exc, title=None):
    if not requester_id or not is_youtube(query):
        return None
    if not (youtube_blocked(exc) or isinstance(exc, EmptyAudioStream)):
        return None
    video_id = None
    if query.startswith(YT_SEARCH):
        title = query.removeprefix(YT_SEARCH)
    else:
        parts = urlsplit(query)
        candidate = parts.path.strip("/") if parts.hostname == "youtu.be" else parse_qs(parts.query).get("v", [""])[0]
        if re.fullmatch(r"[A-Za-z0-9_-]{11}", candidate):
            video_id = candidate
    if not title and not video_id:
        return None
    return SoundCloudFallback(player, requester_id, title, video_id)


def _song_terms(title):
    # Remove channel labels and trailing video descriptions from long titles.
    plain = re.sub(r"^\s*\[[^\]]+\]\s*", "", title)
    short = re.split(r"\s+[|｜]\s+|[!?]+\s+", plain, maxsplit=1)[0].strip()
    return (short if len(short) >= 3 else title)[:160]


class SoundCloudFallback(discord.ui.View):
    """Let the requester choose an alternative without changing their default."""

    def __init__(self, player, requester_id, title, video_id):
        super().__init__(timeout=120)
        self.player = player
        self.requester_id = requester_id
        self.title = title
        self.video_id = video_id
        if video_id:
            self.add_item(discord.ui.Button(label="YouTube에서 열기",
                                            url=f"https://www.youtube.com/watch?v={video_id}"))

    @discord.ui.button(label="SoundCloud에서 검색", style=discord.ButtonStyle.primary)
    async def search(self, interaction, button):
        user = interaction.user
        if user.id != self.requester_id or not self.player.can_control(user):
            await interaction.response.send_message("같은 음성 채널에 있는 신청자만 검색할 수 있어요.", ephemeral=True)
            return
        cog = interaction.client.get_cog("Music")
        if not cog or cog.players.get(self.player.guild_id) is not self.player:
            await interaction.response.send_message("음성 연결이 종료됐어요.", ephemeral=True)
            return
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            async with asyncio.timeout(25):
                title = self.title or await asyncio.to_thread(youtube_title, self.video_id)
                terms = _song_terms(title)
                entries = await asyncio.to_thread(media_entries, SC_SEARCH + terms) if terms else []
            tracks = [track for entry in entries if (track := track_from_info(entry, user.display_name))
                      and track.platform == "SoundCloud"]
        except Exception:
            await interaction.followup.send("검색에 실패했어요. `/재생`에 `sc: 곡명`을 입력해 주세요.", ephemeral=True)
            return
        if not tracks:
            await interaction.followup.send("일치하는 곡이 없어요. `/재생`에 `sc: 곡명`을 입력해 주세요.", ephemeral=True)
            return
        await interaction.followup.send(
            f"SoundCloud에서 **{_queue_text(terms, 100)}** 검색 결과예요. 재생할 버전을 선택하세요.",
            view=SearchView(cog, self.player, user, tracks[:SEARCH_RESULTS]), ephemeral=True,
            allowed_mentions=discord.AllowedMentions.none())
