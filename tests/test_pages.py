import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock

import discord

from cogs.general import General
from cogs.music.models import GuildPlayer, Track
from cogs.music.views import queue_pages
from utils.command_embed import send_pages


class PageTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.ctx = SimpleNamespace(
            author=SimpleNamespace(id=1, display_name="user", display_avatar=SimpleNamespace(url="")),
            guild=None, interaction=None,
            send=AsyncMock(),
        )
        self.player = GuildPlayer(1, self.ctx, deque(), current=Track("Playing", "", 90, "user"))

    async def test_current_only(self):
        pages = queue_pages(self.player, discord.Color.green())
        await send_pages(self.ctx, pages)
        self.ctx.send.assert_awaited_once_with(embed=pages[0], ephemeral=False)
        self.assertIn("Playing (1:30)", pages[0].description)
        self.assertEqual(pages[0].footer.text, "user")

    async def test_full_queue(self):
        for number in range(1, 51):
            self.player.queue.append(Track(f"Song {number}\n" + "🎶" * 500, "", None, "*" * 32))
        pages = queue_pages(self.player, discord.Color.green())
        self.player.queue.clear()
        self.assertEqual(len(pages), 5)
        for index, page in enumerate(pages):
            self.assertLessEqual(len(page.description.encode("utf-16-le")) // 2, 4096)
            header, *tracks = page.description.splitlines()
            self.assertIn("Playing", header)
            self.assertEqual(len(tracks), 10)
            for number, line in enumerate(tracks, index * 10 + 1):
                self.assertTrue(line.startswith(f"{number}. Song {number} "))

    async def test_navigation(self):
        pages = [discord.Embed(title=str(i)) for i in range(2)]
        await send_pages(self.ctx, pages)
        view = self.ctx.send.await_args.kwargs["view"]
        interaction = SimpleNamespace(user=SimpleNamespace(id=2), response=AsyncMock())
        self.assertFalse(await view.interaction_check(interaction))
        interaction.user = self.ctx.author
        self.assertTrue(await view.interaction_check(interaction))
        self.assertTrue(view.previous.disabled)
        await view.next.callback(interaction)
        interaction.response.edit_message.assert_awaited_once_with(embed=pages[1], view=view)
        self.assertTrue(view.next.disabled)
        self.assertEqual(view.page_count.label, "2/2")
        await view.previous.callback(interaction)
        self.assertEqual(view.page_count.label, "1/2")
        await view.on_timeout()
        self.ctx.send.return_value.edit.assert_awaited_once_with(view=None)

    async def test_help_categories(self):
        bot = SimpleNamespace(command_prefix="ㅁ", embed_color=discord.Color.green(), user=None)
        await General.help.callback(General(bot), self.ctx)
        view = self.ctx.send.await_args.kwargs["view"]
        self.assertEqual(view.page_count.label, "1/5")
        self.assertIn("음악·TTS", view.pages[2].title)
        self.assertIn("ㅁ목록", view.pages[2].fields[0].value)
