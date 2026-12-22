"""Private monthly reports and opt-in, aggregate-only server posts."""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Literal

import discord
from discord.ext import commands, tasks

from utils.monthly import KST, bounds, key, month_key, month_start, previous
from .user_info import can_read_quote, _quote_text

log = logging.getLogger(__name__)


def recap_embed(guild, start, stats, color, viewer=None):
    personal = viewer is not None
    label = viewer.display_name if personal else guild.name
    embed = discord.Embed(title=f"{label}의 {start.year}년 {start.month}월", color=color)
    embed.set_author(name="🍈 MelonSoda  ·  월간 리캡")
    icon = viewer.display_avatar if personal else guild.icon
    if icon:
        embed.set_thumbnail(url=icon.url)
    if not stats:
        embed.description = "아직 기록이 없어요. 음악을 신청하거나 게임에 참여해 보세요."
    else:
        plays = stats.get("music", 0)
        radio = stats.get("radio", 0)
        games = [("타자대결", "race"), ("음악퀴즈", "quiz"), ("끝말잇기", "word"), ("끝말대회", "cup")]
        wins = sum(stats.get(field, 0) for _, field in games)
        embed.description = f"🎵 **{plays + radio:,}곡**  ·  🏆 **{wins:,}승**  ·  ⚡ 최고 **{stats.get('best', 0):,}타/분**"
        music = f"신청 곡 {plays:,}회"
        if personal:
            for i, (title, count) in enumerate(stats.get("songs", [])[:3], 1):
                music += f"\n`{i:02}`  {discord.utils.escape_markdown(title)}  ·  {count}회"
        else:
            music += f"  ·  라디오 {radio:,}회"
        embed.add_field(name="🎧 음악", value=music, inline=False)
        board = "  ·  ".join(f"{name} {stats.get(field, 0)}승" for name, field in games)
        embed.add_field(name="🎮 게임", value=board, inline=False)
        embed.add_field(name="⌨️ 정확도 100%", value=f"{stats.get('practice', 0) + stats.get('race', 0):,}회")
    embed.set_footer(text="한국 시간 기준  ·  /리캡에서 이번 달과 지난달을 확인하세요.")
    return embed


async def report(bot, guild, start, viewer=None):
    months = await bot.storage.record(key(guild.id, viewer.id if viewer else None))
    stats = months.get(month_key(start), {})
    embed = recap_embed(guild, start, stats, bot.embed_color, viewer)
    if viewer:
        quotes = await bot.storage.monthly_quotes(guild.id, viewer.id, *bounds(start))
        for quote in quotes:
            if can_read_quote(viewer, quote["channel_id"]):
                text = _quote_text(quote.get("content", ""), quote.get("attachment_name"), quote.get("has_embed", False))
                url = f"https://discord.com/channels/{guild.id}/{quote['channel_id']}/{quote['message_id']}"
                embed.add_field(name=f"📌 내 인기 어록  ·  {quote['reaction_count']}개",
                                value=f"{text}\n[원본 메시지]({url})", inline=False)
                break
    return embed


class RecapView(discord.ui.View):
    def __init__(self, bot, owner_id, personal, last):
        super().__init__(timeout=180)
        self.bot, self.owner_id = bot, owner_id
        self.personal, self.last = personal, last
        self.sync()

    def sync(self):
        self.scope.label = "서버 리캡 보기" if self.personal else "내 리캡 보기"
        self.period.label = "이번 달 보기" if self.last else "지난달 보기"

    async def interaction_check(self, interaction):
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message("직접 /리캡을 사용해 주세요.", ephemeral=True)
        return False

    async def render(self, guild, member):
        start = month_start()
        return await report(self.bot, guild, previous(start) if self.last else start, member if self.personal else None)

    async def refresh(self, interaction):
        self.sync()
        await interaction.response.defer()
        embed = await self.render(interaction.guild, interaction.user)
        await interaction.edit_original_response(embed=embed, view=self)

    @discord.ui.button(label="서버 리캡 보기", style=discord.ButtonStyle.success)
    async def scope(self, interaction, button):
        self.personal = not self.personal
        await self.refresh(interaction)

    @discord.ui.button(label="지난달 보기")
    async def period(self, interaction, button):
        self.last = not self.last
        await self.refresh(interaction)


class Recaps(commands.Cog):
    def __init__(self, bot):
        self.bot = bot

    async def cog_load(self):
        self.publish.start()

    async def cog_unload(self):
        self.publish.cancel()

    @commands.hybrid_command(name="리캡", aliases=["recap"], description="나와 서버의 월간 음악·게임 기록을 확인해요")
    @commands.guild_only()
    async def recap(self, ctx, scope: Literal["개인", "서버"] = "개인", period: Literal["이번달", "지난달"] = "이번달"):
        personal, last = scope == "개인", period == "지난달"
        if not ctx.interaction:
            # Prefix responses cannot be ephemeral. A private button click can.
            view = discord.ui.View(timeout=180)
            launch = discord.ui.Button(label="🍈 나만 보는 리캡 열기", style=discord.ButtonStyle.success)

            async def open_report(interaction):
                await interaction.response.defer(thinking=True, ephemeral=True)
                controls = RecapView(self.bot, interaction.user.id, personal, last)
                embed = await controls.render(interaction.guild, interaction.user)
                await interaction.edit_original_response(embed=embed, view=controls)

            launch.callback = open_report
            view.add_item(launch)
            await ctx.send(view=view)
            return
        await ctx.defer(ephemeral=True)
        view = RecapView(self.bot, ctx.author.id, personal, last)
        await ctx.send(embed=await view.render(ctx.guild, ctx.author), view=view, ephemeral=True)

    @tasks.loop(hours=1)
    async def publish(self):
        now = datetime.now(KST)
        if now.day == 1 and now.hour < 9:
            return
        for guild in list(self.bot.guilds):
            try:
                await self.publish_one(guild, previous(month_start(now)))
            except Exception as exc:
                log.warning("월간 리캡 게시 실패 guild=%s error=%s", guild.id, type(exc).__name__)

    @publish.before_loop
    async def ready(self):
        await self.bot.wait_until_ready()

    async def publish_one(self, guild, start):
        conf = await self.bot.storage.get(guild.id)
        month = month_key(start)
        if (not conf.get("recap_channel") or conf.get("recap_since", "") > month
                or conf.get("recap_sent", "") >= month):
            return
        channel = guild.get_channel(conf["recap_channel"])
        if not channel:
            return
        stats = (await self.bot.storage.record(key(guild.id))).get(month)
        if stats:
            embed = recap_embed(guild, start, stats, self.bot.embed_color)
            await channel.send(embed=embed, allowed_mentions=discord.AllowedMentions.none())
        await self.bot.storage.update(guild.id, recap_sent=month)


async def setup(bot):
    await bot.add_cog(Recaps(bot))
