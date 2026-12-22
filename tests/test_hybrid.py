import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import discord
from discord.ext import commands
from discord.ext.commands.view import StringView

from utils.command_embed import delete_command


class HybridTests(unittest.IsolatedAsyncioTestCase):
    async def test_registration(self):
        async with commands.Bot(command_prefix="ㅁ", intents=discord.Intents.none(), help_command=None) as bot:
            for cog in ("general", "gif", "music", "library", "user_info", "hanyeong", "games", "welcome",
                        "logging_cog", "moderation", "rolemenu", "tts", "settings", "recaps"):
                await bot.load_extension(f"cogs.{cog}")

            tree = {cmd.name: cmd.to_dict(bot.tree) for cmd in bot.tree.get_commands()}
            self.assertEqual(set(tree), {cmd.name for cmd in bot.commands if not cmd.name.startswith("tts")} | {"tts"})
            self.assertEqual({opt["name"] for opt in tree["tts"]["options"]},
                             {"on", "off", "skip", "speed", "settings", "mute", "unmute", "voice", "dictionary"})
            self.assertFalse(tree["목록"]["dm_permission"])
            site = tree["검색사이트"]["options"][0]
            self.assertFalse(site.get("required", False))
            self.assertEqual([choice["value"] for choice in site["choices"]], ["youtube", "soundcloud", "reset"])
            self.assertEqual(int(tree["역할메뉴"]["default_member_permissions"]), discord.Permissions(manage_roles=True).value)
            self.assertIs(bot.get_command("gif"), bot.get_command("움짤"))
            for name, option in (("움짤", "image"), ("거울", "image"), ("재생", "audio")):
                options = {v["name"]: v for v in tree[name]["options"]}
                self.assertEqual(options[option]["type"], discord.AppCommandOptionType.attachment.value)
                self.assertFalse(options[option].get("required", False))

            for name, key in (("움짤", "args"), ("재생", "query")):
                for attachments in ([], [object()]):
                    ctx = SimpleNamespace(interaction=None, message=SimpleNamespace(attachments=attachments),
                                          view=StringView("two words"))
                    await bot.get_command(name)._parse_arguments(ctx)
                    self.assertEqual(ctx.kwargs[key], "two words")
                    self.assertIs(ctx.args[-1], attachments[0] if attachments else None)

    async def test_only_delete_prefix_message_with_permission(self):
        ctx = Mock()
        ctx.message.delete = AsyncMock()
        await delete_command(ctx)
        ctx.channel.permissions_for.assert_not_called()
        ctx.interaction = None
        ctx.channel.permissions_for.return_value.manage_messages = False
        await delete_command(ctx)
        ctx.message.delete.assert_not_awaited()
        ctx.channel.permissions_for.return_value.manage_messages = True
        await delete_command(ctx)
        ctx.message.delete.assert_awaited_once()

    async def test_slash_help_is_private(self):
        from cogs.general import General

        bot = SimpleNamespace(command_prefix="ㅁ", embed_color=0, user=None)
        ctx = Mock()
        ctx.send = AsyncMock()
        await General.help.callback(General(bot), ctx)
        self.assertTrue(ctx.send.await_args.kwargs["ephemeral"])
        ctx.channel.permissions_for.assert_not_called()
