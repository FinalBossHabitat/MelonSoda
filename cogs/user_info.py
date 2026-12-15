"""서버 멤버 프로필과 📌 반응을 많이 받은 메시지를 보여준다."""

from __future__ import annotations

import discord
from discord.ext import commands

MESSAGES_PER_CHANNEL = 1_000
QUOTES_PER_PAGE = 10


def _quote_text(message: discord.Message, limit: int = 180) -> str:
    text = " ".join((message.content or "").split())
    if not text:
        if message.attachments:
            text = f"첨부 파일: {message.attachments[0].filename}"
        elif message.embeds:
            text = "임베드 메시지"
        else:
            text = "내용 없는 메시지"
    text = discord.utils.escape_markdown(text).replace("[", "(").replace("]", ")")
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


class UserInfoView(discord.ui.View):
    def __init__(self, pages: list[discord.Embed], owner_id: int) -> None:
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
        await interaction.response.edit_message(embed=self.pages[self.page], view=self)

    @discord.ui.button(label="1/1", style=discord.ButtonStyle.secondary, disabled=True)
    async def page_count(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        pass

    @discord.ui.button(label=">", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page += 1
        self._sync()
        await interaction.response.edit_message(embed=self.pages[self.page], view=self)


class UserInfo(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.command(name="유저", aliases=["사용자"])
    @commands.guild_only()
    @commands.cooldown(1, 30, commands.BucketType.user)
    async def user_info(self, ctx: commands.Context, *, member: discord.Member) -> None:
        guild = ctx.guild
        assert guild is not None

        profile = discord.Embed(title=f"{member.display_name}의 정보", color=self.bot.embed_color)
        profile.add_field(name="닉네임", value=member.display_name, inline=False)
        profile.add_field(name="계정 생성일", value=discord.utils.format_dt(member.created_at, "F"), inline=False)
        if member.joined_at:
            profile.add_field(name="서버 참가일", value=discord.utils.format_dt(member.joined_at, "F"), inline=False)
        profile.set_thumbnail(url=member.display_avatar.url)
        profile.set_footer(text=ctx.author.display_name, icon_url=ctx.author.display_avatar.url)

        quotes: list[tuple[int, discord.Message]] = []
        scanned_channels = 0
        for channel in guild.text_channels:
            perms = channel.permissions_for(guild.me)
            if not (perms.view_channel and perms.read_message_history):
                continue
            scanned_channels += 1
            try:
                async for message in channel.history(limit=MESSAGES_PER_CHANNEL):
                    if message.author.id != member.id:
                        continue
                    count = sum(
                        reaction.count
                        for reaction in message.reactions
                        if str(reaction.emoji) == "📌"
                    )
                    if count >= 2:
                        quotes.append((count, message))
            except (discord.Forbidden, discord.HTTPException):
                continue

        quotes.sort(key=lambda item: (-item[0], item[1].created_at))
        pages = [profile]
        for start in range(0, len(quotes), QUOTES_PER_PAGE):
            batch = quotes[start : start + QUOTES_PER_PAGE]
            embed = discord.Embed(
                title=f"{member.display_name}의 최신 어록",
                color=self.bot.embed_color,
            )
            for count, message in batch:
                embed.add_field(
                    name=f"📌 {count} · [메시지 바로가기]({message.jump_url})",
                    value=_quote_text(message),
                    inline=False,
                )
            embed.set_footer(text=f"{ctx.author.display_name} · 어록 {start + 1}–{start + len(batch)}개")
            pages.append(embed)

        if len(pages) == 1:
            empty = discord.Embed(
                title=f"{member.display_name}의 최신 어록",
                description=("📌 반응 2개 이상을 받은 메시지가 없어요." if scanned_channels else
                             "메시지 기록을 읽을 수 있는 채널이 없어 어록을 확인하지 못했어요."),
                color=self.bot.embed_color,
            )
            empty.set_footer(text=f"{ctx.author.display_name} · 어록 1/1")
            pages.append(empty)

        view = UserInfoView(pages, ctx.author.id)
        response = await ctx.reply(embed=pages[0], view=view, mention_author=False)
        view.message = response

        if ctx.channel.permissions_for(guild.me).manage_messages:
            try:
                await ctx.message.delete()
            except discord.HTTPException:
                pass


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(UserInfo(bot))
