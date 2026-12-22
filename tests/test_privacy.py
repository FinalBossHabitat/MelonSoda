import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import discord

from cogs.user_info import QuoteView, QuotePages, can_read_quote
from utils.storage import JsonStorage, create_storage


class PrivacyTests(unittest.IsolatedAsyncioTestCase):
    async def test_quotes_private_and_rechecked(self):
        member = Mock(id=1, display_name="User")
        channel = Mock()
        member.guild.get_channel_or_thread.return_value = channel
        perms = channel.permissions_for.return_value
        perms.view_channel = perms.read_message_history = True
        bot = Mock(embed_color=123)
        quotes = [dict(channel_id=4, message_id=i, content="secret", reaction_count=2) for i in range(12)]
        bot.storage.get_quotes = AsyncMock(return_value=quotes)
        view = QuoteView(bot, member, 1)
        interaction = SimpleNamespace(user=member, response=AsyncMock(), edit_original_response=AsyncMock())
        await view.open_quotes.callback(interaction)
        interaction.response.defer.assert_awaited_once_with(ephemeral=True, thinking=True)
        response = interaction.edit_original_response.await_args.kwargs
        self.assertIn("secret", response["embed"].description)
        self.assertIsInstance(response["view"], QuotePages)
        perms.read_message_history = False
        await response["view"].next.callback(interaction)
        embed = interaction.response.edit_message.await_args.kwargs["embed"]
        self.assertNotIn("secret", embed.description)
        self.assertNotIn("discord.com", embed.description)
        perms.read_message_history = True
        perms.view_channel = False
        self.assertFalse(can_read_quote(member, 4))
        member.guild.get_channel_or_thread.return_value = None
        self.assertFalse(can_read_quote(member, 4))

    async def test_private_thread_fails_closed(self):
        member = Mock()
        thread = Mock(spec=discord.Thread)
        thread.is_private.return_value = True
        thread.permissions_for.return_value.manage_threads = False
        member.guild.get_channel_or_thread.return_value = thread
        self.assertFalse(can_read_quote(member, 1))

    async def test_json_preserves_corruption_and_previous_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "guilds.json"
            store = JsonStorage(path)
            await store.update(1, channel=1)
            await store.update(1, channel=2)
            self.assertEqual(json.loads(path.with_suffix(".bak").read_text())["1"]["channel"], 1)
            for name in ("quotes.json", "guilds.json"):
                file = path.with_name(name)
                file.write_text("{")
                with self.assertRaisesRegex(ValueError, name):
                    JsonStorage(path)
                self.assertEqual(file.read_text(), "{")
                file.write_text("{}")

    async def test_database_compatibility(self):
        with patch.dict("os.environ", {"MONGODB_URI": "uri"}, clear=True), patch("utils.storage.MongoStorage") as mongo:
            create_storage()
            mongo.assert_called_with("uri", "frenchtoast")
            with patch.dict("os.environ", {"MONGODB_DATABASE": "custom"}):
                create_storage()
                mongo.assert_called_with("uri", "custom")
