"""Helpers for embeds sent in response to prefix commands."""

from __future__ import annotations

import discord
from discord.ext import commands


def set_command_footer(embed: discord.Embed, author: discord.abc.User) -> discord.Embed:
    embed.set_footer(text=author.display_name, icon_url=author.display_avatar.url)
    return embed


def set_command_footers(embeds: list[discord.Embed], author: discord.abc.User) -> None:
    for embed in embeds:
        set_command_footer(embed, author)


async def delete_command(ctx: commands.Context) -> None:
    if ctx.interaction is None and ctx.guild and ctx.channel.permissions_for(ctx.guild.me).manage_messages:
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass


class EmbedPager(discord.ui.View):
    def __init__(self, pages: list[discord.Embed], owner_id: int) -> None:
        super().__init__(timeout=180)
        self.pages = pages
        self.owner_id = owner_id
        self.page = 0
        self.message: discord.Message | None = None
        self._sync_buttons()

    def _sync_buttons(self) -> None:
        self.previous.disabled = self.page == 0
        self.next.disabled = self.page == len(self.pages) - 1
        self.page_count.label = f"{self.page + 1}/{len(self.pages)}"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id != self.owner_id:
            await interaction.response.send_message("명령어를 사용한 사람만 페이지를 넘길 수 있어요.", ephemeral=True)
            return False
        return True

    async def on_timeout(self) -> None:
        if self.message:
            try:
                await self.message.edit(view=None)
            except discord.HTTPException:
                pass

    @discord.ui.button(label="이전", style=discord.ButtonStyle.secondary)
    async def previous(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = max(0, self.page - 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.pages[self.page], view=self)

    @discord.ui.button(label="…", style=discord.ButtonStyle.secondary, disabled=True)
    async def page_count(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        pass

    @discord.ui.button(label="다음", style=discord.ButtonStyle.secondary)
    async def next(self, interaction: discord.Interaction, button: discord.ui.Button) -> None:
        self.page = min(len(self.pages) - 1, self.page + 1)
        self._sync_buttons()
        await interaction.response.edit_message(embed=self.pages[self.page], view=self)


async def send_pages(ctx: commands.Context, pages: list[discord.Embed], *, private: bool = False) -> None:
    set_command_footers(pages, ctx.author)
    if len(pages) == 1:
        await ctx.send(embed=pages[0], ephemeral=private)
    else:
        view = EmbedPager(pages, ctx.author.id)
        view.message = await ctx.send(embed=pages[0], ephemeral=private, view=view)
    await delete_command(ctx)
