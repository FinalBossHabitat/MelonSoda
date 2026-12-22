import asyncio
import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from cogs.music.models import GuildPlayer, Track
from cogs.music.playback import play_loop


class PlaybackTests(unittest.IsolatedAsyncioTestCase):
    async def test_attachment_playback_and_cleanup(self):
        track = Track("Test", "https://example.org/audio", 65, "listener", direct_audio=True)
        channel = SimpleNamespace(send=AsyncMock())
        player = GuildPlayer(1, channel, deque([track]), voice=Mock(), mixer=Mock())
        layer = SimpleNamespace(finished=asyncio.Event())

        def consume(source, loop):
            source.read()
            layer.finished.set()
            return layer

        player.mixer.add.side_effect = consume
        with patch("cogs.music.playback.discord.FFmpegPCMAudio") as ffmpeg:
            ffmpeg.return_value.read.return_value = bytes(3840)
            await play_loop(player)
            self.assertEqual(ffmpeg.call_args.args[0], track.webpage_url)

        channel.send.assert_not_awaited()
        self.assertTrue(player.changed.is_set())
        player.mixer.remove.assert_called_once_with(layer)
        self.assertIsNone(player.current)
        self.assertIsNone(player.current_layer)
        self.assertFalse(player.queue)
