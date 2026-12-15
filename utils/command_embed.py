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
    if ctx.guild and ctx.channel.permissions_for(ctx.guild.me).manage_messages:
        try:
            await ctx.message.delete()
        except discord.HTTPException:
            pass
