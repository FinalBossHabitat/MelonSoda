"""서버 멤버 프로필과 📌 반응을 많이 받은 메시지를 보여준다."""

from __future__ import annotations

import logging

import discord
from discord.ext import commands
from utils.achievements import profile_card
from utils.command_embed import delete_command, set_command_footer

QUOTES_PER_PAGE = 10
QUOTES_PER_USER = 100
log = logging.getLogger("melonsoda.user_info")


def _quote_text(content: str, attachment_name: str | None, has_embed: bool, limit: int = 180) -> str:
    text = " ".join((content or "").split())
    if not text:
        if attachment_name:
            text = f"첨부 파일: {attachment_name}"
        elif has_embed:
            text = "임베드 메시지"
        else:
            text = "내용 없는 메시지"
    text = discord.utils.escape_markdown(text).replace("[", "(").replace("]", ")")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def can_read_quote(member: discord.Member, channel_id: int) -> bool:
    channel = member.guild.get_channel_or_thread(channel_id)
    if channel is None:
        return False
    permissions = channel.permissions_for(member)
    if not (permissions.view_channel and permissions.read_message_history):
        return False
    if isinstance(channel, discord.Thread) and channel.is_private():
        # Private thread membership is not reliably cached.
        return permissions.manage_threads
    return True


class QuoteView(discord.ui.View):
    """Keep the public profile separate from every private quote response."""

    def __init__(self, bot, member, owner_id):
        super().__init__(timeout=180)
        self.bot = bot
        self.member = member
        self.owner_id = owner_id

    async def interaction_check(self, interaction):
        if interaction.user.id == self.owner_id:
            return True
        await interaction.response.send_message("직접 /유저 명령을 사용해 주세요.", ephemeral=True)
        return False

    @discord.ui.button(label="내가 볼 수 있는 어록", emoji="📌")
    async def open_quotes(self, interaction, button):
        await interaction.response.defer(ephemeral=True, thinking=True)
        try:
            quotes = await self.bot.storage.get_quotes(self.member.guild.id, self.member.id, QUOTES_PER_USER)
        except Exception:
            log.exception("어록 조회 실패 guild=%s", self.member.guild.id)
            await interaction.edit_original_response(content="어록을 불러오지 못했어요.")
            return
        pager = QuotePages(self.member, quotes, self.bot.embed_color)
        embed = pager.render(interaction.user)
        await interaction.edit_original_response(embed=embed, view=pager if pager.total > 1 else None)


class QuotePages(discord.ui.View):
    def __init__(self, member, quotes, color):
        super().__init__(timeout=180)
        self.member, self.quotes, self.color = member, quotes, color
        self.page = 0

    def render(self, viewer):
        visible = [q for q in self.quotes if can_read_quote(viewer, q["channel_id"])]
        self.total = max(1, (len(visible) + QUOTES_PER_PAGE - 1) // QUOTES_PER_PAGE)
        self.page = max(0, min(self.page, self.total - 1))
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page == self.total - 1
        start = self.page * QUOTES_PER_PAGE
        lines = []
        for quote in visible[start:start + QUOTES_PER_PAGE]:
            url = f"https://discord.com/channels/{viewer.guild.id}/{quote['channel_id']}/{quote['message_id']}"
            text = _quote_text(quote.get("content", ""), quote.get("attachment_name"), quote.get("has_embed", False))
            lines.append(f"📌 **{quote['reaction_count']}** · {text}\n[원본 메시지]({url})")
        return discord.Embed(
            title=f"{self.member.display_name}의 인기 어록 · {self.page + 1}/{self.total}",
            description="\n\n".join(lines) or "볼 수 있는 어록이 없어요.",
            color=self.color,
        )

    @discord.ui.button(label="이전")
    async def previous(self, interaction, button):
        self.page -= 1
        await interaction.response.edit_message(embed=self.render(interaction.user), view=self)

    @discord.ui.button(label="다음")
    async def next(self, interaction, button):
        self.page += 1
        await interaction.response.edit_message(embed=self.render(interaction.user), view=self)


class UserInfo(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.hybrid_command(name="프로필", aliases=["profile"], description="서버별 게임 전적과 업적 카드를 확인해요")
    @commands.guild_only()
    async def profile(self, ctx: commands.Context, member: discord.Member | None = None):
        member = member or ctx.author
        stats = await self.bot.storage.record(f"stats_{ctx.guild.id}_{member.id}")
        await ctx.send(embed=profile_card(member, stats, self.bot.embed_color))

    @commands.hybrid_command(name="유저", description="멤버의 프로필과 어록을 확인해요", aliases=["사용자"])
    @discord.app_commands.describe(member="멤버를 생략하면 내 프로필을 표시해요")
    @commands.guild_only()
    @commands.cooldown(1, 30, commands.BucketType.user)
    async def user_info(self, ctx: commands.Context, *, member: discord.Member | None = None) -> None:
        guild = ctx.guild
        assert guild is not None
        member = member or ctx.author

        profile = discord.Embed(title=f"{member.display_name}의 정보", color=self.bot.embed_color)
        profile.add_field(name="닉네임", value=member.nick or f"{member.name}", inline=False)
        profile.add_field(name="계정 생성일", value=discord.utils.format_dt(member.created_at, "F"), inline=False)
        if member.joined_at:
            profile.add_field(name="서버 참가일", value=discord.utils.format_dt(member.joined_at, "F"), inline=False)
        profile.add_field(name="게임 카드", value="`/프로필`에서 전적과 업적을 확인하세요.", inline=False)
        profile.set_thumbnail(url=member.display_avatar.url)
        set_command_footer(profile, ctx.author)
        await ctx.send(embed=profile, view=QuoteView(self.bot, member, ctx.author.id))
        await delete_command(ctx)

    async def _sync_quote(self, guild_id: int, channel_id: int, message_id: int) -> None:
        try:
            channel = self.bot.get_channel(channel_id)
            if channel is None:
                channel = await self.bot.fetch_channel(channel_id)
            message = await channel.fetch_message(message_id)
            pin_count = sum(r.count for r in message.reactions if str(r.emoji) == "📌")
            if pin_count < 2:
                await self.bot.storage.delete_quote(message_id)
                return
            await self.bot.storage.save_quote({
                "message_id": message.id,
                "guild_id": guild_id,
                "channel_id": channel_id,
                "author_id": message.author.id,
                "content": message.content or "",
                "attachment_name": message.attachments[0].filename if message.attachments else None,
                "has_embed": bool(message.embeds),
                "reaction_count": pin_count,
                "created_at": message.created_at.isoformat(),
            })
        except discord.NotFound:
            await self.bot.storage.delete_quote(message_id)
        except (discord.Forbidden, discord.HTTPException):
            log.warning("어록 메시지 조회 실패 guild=%s channel=%s message=%s", guild_id, channel_id, message_id)
        except Exception:
            log.exception("어록 저장 실패 guild=%s channel=%s message=%s", guild_id, channel_id, message_id)

    @commands.Cog.listener()
    async def on_raw_reaction_add(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id and str(payload.emoji) == "📌":
            await self._sync_quote(payload.guild_id, payload.channel_id, payload.message_id)

    @commands.Cog.listener()
    async def on_raw_reaction_remove(self, payload: discord.RawReactionActionEvent) -> None:
        if payload.guild_id and str(payload.emoji) == "📌":
            await self._sync_quote(payload.guild_id, payload.channel_id, payload.message_id)

    @commands.Cog.listener()
    async def on_raw_message_delete(self, payload: discord.RawMessageDeleteEvent) -> None:
        if payload.guild_id:
            await self.bot.storage.delete_quote(payload.message_id)

    @commands.Cog.listener()
    async def on_raw_bulk_message_delete(self, payload: discord.RawBulkMessageDeleteEvent) -> None:
        for message_id in payload.message_ids:
            await self.bot.storage.delete_quote(message_id)


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(UserInfo(bot))
