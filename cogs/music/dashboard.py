"""One editable controller per voice session, independent of the playback task."""

from __future__ import annotations

import asyncio
import logging
import random
from itertools import islice

import discord

from utils.command_embed import EmbedPager
from .models import GuildPlayer, format_duration
from .radio import set_radio
from .views import _queue_text, queue_pages

log = logging.getLogger(__name__)
REPEAT = {"off": "끔", "track": "한 곡", "queue": "목록"}
SAME_CHANNEL = "봇과 같은 음성 채널에 들어가 주세요."


def dashboard_embed(player: GuildPlayer, color: int) -> discord.Embed:
    track = player.current
    mixer = player.mixer
    layer = player.current_layer
    status = "대기 중"
    if track:
        status = "준비 중" if not layer else "일시정지" if layer.paused else "재생 중"
    embed = discord.Embed(color=color)
    embed.set_author(name=f"🍈 MelonSoda  ·  {status}")
    if track:
        embed.title = _queue_text(track.title, 160)
        if track.artwork and track.artwork.startswith("https://"):
            embed.set_thumbnail(url=track.artwork)
        elapsed = int(player.position)
        bar = ""
        if track.duration:
            elapsed = min(elapsed, track.duration)
            pos = int(16 * elapsed / track.duration)
            bar = "━" * pos + "●" + "─" * (16 - pos) + "  "
        duration = "LIVE" if track.live else format_duration(track.duration)
        embed.description = (
            f"{track.platform}  ·  신청  ·  {_queue_text(track.requester, 48)}\n\n"
            f"`{bar}{format_duration(elapsed)} / {duration}`"
        )
    else:
        embed.description = player.radio_status or "다음 곡을 `/재생`으로 신청해 주세요."
    if player.queue:
        upcoming = [
            f"`{i:02}`  {_queue_text(t.title, 72)}  ·  {format_duration(t.duration)}"
            for i, t in enumerate(islice(player.queue, 3), 1)
        ]
        embed.add_field(name=f"다음 곡  ·  {len(player.queue)}곡 대기", value="\n".join(upcoming))
    if mixer:
        embed.set_footer(text=(
            f"음악 {mixer.music_volume}%  ·  TTS {mixer.speech_volume}%  ·  효과음 {mixer.effect_volume}%  ·  "
            f"{1 if track and track.live else player.speed:g}배  ·  반복 {REPEAT[player.repeat]}  ·  자동 조절 {'켬' if mixer.ducking else '끔'}"
        ))
    return embed


class Controls(discord.ui.View):
    def __init__(self, player: GuildPlayer, color: int):
        super().__init__(timeout=None)
        self.player = player
        self.color = color

    def sync(self):
        layer = self.player.current_layer
        self.radio.label = "라디오 켬" if self.player.radio else "라디오 끔"
        self.radio.style = discord.ButtonStyle.success if self.player.radio else discord.ButtonStyle.secondary
        self.toggle.label = "계속" if layer and layer.paused else "일시정지"
        self.toggle.disabled = not layer
        self.back.disabled = self.forward.disabled = not layer or layer.paused
        self.skip.disabled = not self.player.current
        self.shuffle.disabled = len(self.player.queue) < 2

    async def interaction_check(self, interaction):
        if self.player.can_control(interaction.user):
            return True
        await interaction.response.send_message(SAME_CHANNEL, ephemeral=True)
        return False

    async def refresh(self, interaction):
        self.player.changed.set()
        await interaction.response.defer()

    @discord.ui.button(label="−10초", row=0)
    async def back(self, interaction, button):
        self.player.restart(offset=-10)
        await self.refresh(interaction)

    @discord.ui.button(label="일시정지", style=discord.ButtonStyle.success, row=0)
    async def toggle(self, interaction, button):
        layer = self.player.current_layer
        if layer:
            self.player.pause(not layer.paused)
        await self.refresh(interaction)

    @discord.ui.button(label="+10초", row=0)
    async def forward(self, interaction, button):
        self.player.restart(offset=10)
        await self.refresh(interaction)

    @discord.ui.button(label="스킵", emoji="⏭️", row=0)
    async def skip(self, interaction, button):
        self.player.skip()
        await self.refresh(interaction)

    @discord.ui.button(label="목록", row=0)
    async def queue(self, interaction, button):
        pages = queue_pages(self.player, self.color)
        if len(pages) > 1:
            view = EmbedPager(pages, interaction.user.id)
            await interaction.response.send_message(embed=pages[0], view=view, ephemeral=True)
        else:
            await interaction.response.send_message(embed=pages[0], ephemeral=True)

    @discord.ui.button(label="음악 −", row=1)
    async def quieter(self, interaction, button):
        mixer = self.player.mixer
        mixer.music_volume = max(0, mixer.music_volume - 10)
        await self.refresh(interaction)

    @discord.ui.button(label="음악 +", row=1)
    async def louder(self, interaction, button):
        mixer = self.player.mixer
        mixer.music_volume = min(100, mixer.music_volume + 10)
        await self.refresh(interaction)

    @discord.ui.button(label="반복", emoji="🔁", row=1)
    async def repeat(self, interaction, button):
        self.player.repeat = {"off": "track", "track": "queue", "queue": "off"}[self.player.repeat]
        await self.refresh(interaction)

    @discord.ui.button(label="섞기", emoji="🔀", row=1)
    async def shuffle(self, interaction, button):
        random.shuffle(self.player.queue)
        await self.refresh(interaction)

    @discord.ui.button(label="자동 조절", row=1)
    async def duck(self, interaction, button):
        mixer = self.player.mixer
        mixer.ducking = not mixer.ducking
        await self.refresh(interaction)

    @discord.ui.button(label="라디오", emoji="📻", row=2)
    async def radio(self, interaction, button):
        set_radio(self.player, not self.player.radio)
        await self.refresh(interaction)


async def run_dashboard(player: GuildPlayer, color: int):
    controls = Controls(player, color)
    try:
        while not player.closing:
            player.changed.clear()
            controls.sync()
            embed = dashboard_embed(player, color)
            try:
                if player.panel is None:
                    player.panel = await player.text_channel.send(embed=embed, view=controls)
                else:
                    await player.panel.edit(embed=embed, view=controls)
            except discord.NotFound:
                if player.panel:
                    player.panel = None
                    player.changed.set()
            except discord.HTTPException as exc:
                log.warning("재생 패널 갱신 실패 guild=%s status=%s", player.guild_id, exc.status)
            # Coalesce rapid clicks and avoid polling an idle or paused player.
            await asyncio.sleep(1)
            layer = player.current_layer
            try:
                await asyncio.wait_for(player.changed.wait(), 9 if layer and not layer.paused else None)
            except asyncio.TimeoutError:
                pass
    finally:
        controls.stop()
