"""채널의 고정 메시지를 링크 목록으로 모으고 고정을 해제한다."""

from __future__ import annotations

import discord
from discord.ext import commands


def _message_label(message: discord.Message) -> str:
    text = " ".join((message.content or "").split())
    if text:
        text = text[:100].replace("[", "(").replace("]", ")")
    elif message.attachments:
        text = f"첨부 파일: {message.attachments[0].filename}"
    elif message.embeds:
        text = "임베드 메시지"
    else:
        text = "내용 없는 메시지"
    author = discord.utils.escape_markdown(message.author.display_name)
    # Keep message content outside the link label. Custom emoji markup such as
    # <:zara:...> can confuse Discord's Markdown link parser when nested there.
    label = discord.utils.escape_markdown(text)
    return f"• [메시지 바로가기]({message.jump_url}) — {label} · {author}"


def _chunks(lines: list[str], limit: int = 1850) -> list[str]:
    chunks: list[str] = []
    current = "📌 **고정 메시지 모음**"
    for line in lines:
        if len(current) + len(line) + 1 > limit:
            chunks.append(current)
            current = "📌 **고정 메시지 모음 (계속)**"
        current += "\n" + line
    if current:
        chunks.append(current)
    return chunks


class PinArchiveView(discord.ui.View):
    def __init__(self, cog: "Pins", ctx: commands.Context) -> None:
        super().__init__(timeout=60)
        self.cog = cog
        self.ctx = ctx
        self.message: discord.Message | None = None

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.ctx.author.id:
            await interaction.response.send_message("이 작업을 시작한 사람만 선택할 수 있어요.", ephemeral=True)
            return False
        return True

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(content="⌛ 시간이 지나 작업을 취소했어요.", view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="모으기만", style=discord.ButtonStyle.primary)
    async def archive_only(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="⏳ 고정 메시지를 모으고 있어요…", view=None)
        await self.cog.archive(self.ctx, unpin=False)

    @discord.ui.button(label="모으고 기존 고정 해제", style=discord.ButtonStyle.danger)
    async def archive_and_unpin(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="⏳ 고정 메시지를 모으고 있어요…", view=None)
        await self.cog.archive(self.ctx, unpin=True)

    @discord.ui.button(label="취소", style=discord.ButtonStyle.secondary)
    async def cancel(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.stop()
        await interaction.response.edit_message(content="작업을 취소했어요.", view=None)


class Pins(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot

    @commands.command(name="고정압축", aliases=["고정모음"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_messages=True)
    @commands.bot_has_guild_permissions(manage_messages=True, send_messages=True, read_message_history=True)
    async def pin_archive(self, ctx: commands.Context) -> None:
        pins = await ctx.channel.pins()
        if not pins:
            await ctx.reply("이 채널에는 압축할 고정 메시지가 없어요.", mention_author=False)
            return
        view = PinArchiveView(self, ctx)
        view.message = await ctx.reply(
            "고정 메시지 링크 모음을 보낼 방법을 선택하세요.",
            view=view,
            mention_author=False,
        )

    async def archive(self, ctx: commands.Context, *, unpin: bool) -> None:
        try:
            pins = await ctx.channel.pins()
            if not pins:
                await ctx.send("압축할 고정 메시지가 남아 있지 않아요.")
                return

            lines = [_message_label(message) for message in pins]
            # 모든 목록 메시지를 먼저 게시한다. 게시가 실패하면 원본 고정은 유지된다.
            for chunk in _chunks(lines):
                await ctx.send(
                    chunk,
                    allowed_mentions=discord.AllowedMentions.none(),
                    suppress_embeds=True,
                )

            if not unpin:
                await ctx.send("✅ 링크 모음을 게시했어요. 기존 고정 메시지는 그대로 유지했어요.")
                return

            failed: list[str] = []
            for message in pins:
                try:
                    await message.unpin(reason=f"고정 압축: {ctx.author} ({ctx.author.id})")
                except (discord.Forbidden, discord.NotFound, discord.HTTPException):
                    failed.append(message.jump_url)

            result = "✅ 링크 모음을 게시하고 고정 해제를 마쳤어요."
            if failed:
                result += "\n⚠️ 일부 메시지는 고정을 해제하지 못했어요: " + " ".join(failed[:10])
            await ctx.send(result, allowed_mentions=discord.AllowedMentions.none())
        except discord.Forbidden:
            await ctx.send("❌ 채널 메시지를 읽거나 게시할 권한이 부족해 작업을 완료하지 못했어요.")
        except discord.HTTPException:
            await ctx.send("⚠️ Discord 요청이 실패했어요. 고정 해제는 요약 게시가 모두 성공한 뒤에만 진행돼요.")


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Pins(bot))
