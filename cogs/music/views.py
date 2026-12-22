from __future__ import annotations

from typing import TYPE_CHECKING

import discord
from discord.ext import commands

from .models import GuildPlayer, Track, format_duration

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
        await interaction.response.edit_message(content=f"✅ **{track.title}** 을(를) 재생 목록에 추가했어요.", view=None)


class SearchView(discord.ui.View):
    def __init__(self, cog: "Music", player: GuildPlayer, requester: discord.Member, results: list[Track]):
        super().__init__(timeout=60)
        self.add_item(SearchSelect(cog, player, requester, results))

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True
