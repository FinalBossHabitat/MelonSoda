"""서버 멤버 프로필과 📌 반응을 많이 받은 메시지를 보여준다."""

from __future__ import annotations

import logging

import discord
from discord.ext import commands
from utils.command_embed import delete_command, set_command_footers

QUOTES_PER_PAGE = 10
QUOTES_PER_USER = 100
log = logging.getLogger("frenchtoast.user_info")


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


class UserInfoView(discord.ui.View):
    def __init__(self, pages: list[tuple[discord.Embed | None, str | None]], owner_id: int) -> None:
        super().__init__(timeout=180)
        self.pages = pages
        self.owner_id = owner_id
        self.page = 0
        self.message: discord.Message | None = None
        self._sync()

    def _sync(self) -> None:
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page == len(self.pages) - 1
        self.page_count.label = f"{self.page + 1}/{len(self.pages)}"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("이 페이지를 요청한 사람만 넘길 수 있어요.", ephemeral=True)
            return False
        return True

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="<", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page -= 1
        self._sync()
        await interaction.response.edit_message(embed=self.pages[self.page][0], content=self.pages[self.page][1], view=self)

    @discord.ui.button(label="1/1", style=discord.ButtonStyle.secondary, disabled=True)
    async def page_count(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        pass

    @discord.ui.button(label=">", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page += 1
        self._sync()
        await interaction.response.edit_message(embed=self.pages[self.page][0], content=self.pages[self.page][1], view=self)


class UserInfo(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.command(name="유저", aliases=["사용자"])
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
        profile.set_thumbnail(url=member.display_avatar.url)
        set_command_footers([profile], ctx.author)

        # Quotes are indexed as reactions arrive, so this lookup is quick.
        response = await ctx.send(embed=profile)
        await delete_command(ctx)

        try:
            quotes = await self.bot.storage.get_quotes(guild.id, member.id, QUOTES_PER_USER)
        except Exception:
            log.exception("어록 조회 실패 guild=%s member=%s", guild.id, member.id)
            await response.edit(content="⚠️ 어록 저장소에 연결할 수 없어 정보를 불러오지 못했어요.", embed=profile)
            return
        pages: list[tuple[discord.Embed | None, str | None]] = [(profile, None)]
        for start in range(0, len(quotes), QUOTES_PER_PAGE):
            batch = quotes[start : start + QUOTES_PER_PAGE]
            lines: list[str] = []
            for quote in batch:
                jump_url = (
                    f"https://discord.com/channels/{guild.id}/{quote['channel_id']}/{quote['message_id']}"
                )
                message_text = _quote_text(
                    quote.get("content", ""),
                    quote.get("attachment_name"),
                    quote.get("has_embed", False),
                    limit=180,
                )
                lines.append(f"📌 **{quote['reaction_count']}** · {message_text}\n원본 메시지 - {jump_url}")
            quote_embed = discord.Embed(
                title=f"{member.display_name}의 최신 어록",
                description="\n\n".join(lines),
                color=self.bot.embed_color,
            )
            pages.append((quote_embed, None))

        if len(pages) == 1:
            pages.append((discord.Embed(
                title=f"{member.display_name}의 최신 어록",
                description="저장된 어록이 없어요.",
                color=self.bot.embed_color,
            ), None))

        set_command_footers([page[0] for page in pages if page[0] is not None], ctx.author)
        view = UserInfoView(pages, ctx.author.id)
        await response.edit(embed=pages[0][0], content=pages[0][1], view=view)
        view.message = response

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
