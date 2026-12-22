import asyncio
import struct
import unittest
from collections import deque
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from audio.mixer import AudioMixer
from audio.pcm import SILENCE
from cogs.music import Music, VoiceChannelRequired
from cogs.music.dashboard import Controls, dashboard_embed, run_dashboard
from cogs.music.models import GuildPlayer, Track


def pcm(value):
    return struct.pack("<h", value) * 1920


def sample(frame):
    return struct.unpack_from("<h", frame)[0]


class VoiceTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.voice = Mock()
        self.voice.disconnect = AsyncMock()
        self.channel = SimpleNamespace(send=AsyncMock())
        self.member = SimpleNamespace(voice=SimpleNamespace(channel=self.voice.channel))
        self.mixer = AudioMixer()
        self.player = GuildPlayer(1, self.channel, deque(), voice=self.voice, mixer=self.mixer)
        self.player.current = Track("First", "url", 65, "user")
        self.addCleanup(self.mixer.cleanup)

    async def layer(self, frames, speech=False):
        source = Mock()
        source.read.side_effect = frames + [b""]
        layer = self.mixer.add(source, asyncio.get_running_loop(), speech=speech)
        async with asyncio.timeout(2):
            while not layer.exhausted.is_set():
                await asyncio.sleep(0.001)
        if not speech:
            self.player.current_layer = layer
        return layer

    async def test_drains_every_frame_and_pause_leaves_speech_playing(self):
        music = await self.layer([pcm(1000), pcm(2000)])
        speech = await self.layer([pcm(800)], speech=True)
        self.mixer.ducking = False
        self.mixer.speech_volume = 50
        self.player.pause(True)
        self.assertEqual(sample(self.mixer.read()), 400)
        self.assertEqual(self.mixer.read(), SILENCE)
        await asyncio.wait_for(speech.finished.wait(), 1)
        self.assertFalse(music.finished.is_set())
        self.assertEqual(music.played_frames, 0)
        self.player.pause(False)
        self.assertEqual(sample(self.mixer.read()), 700)
        self.assertEqual(sample(self.mixer.read()), 1400)
        self.mixer.read()
        await asyncio.wait_for(music.finished.wait(), 1)
        self.assertEqual(music.played_frames, 2)
        music.source.cleanup.assert_called_once()

    async def test_ducking_attack_hold_release(self):
        music = await self.layer([pcm(10000)] * 8)
        await self.layer([pcm(1000)] * 4, speech=True)
        levels = [sample(self.mixer.read()) - 1000 for _ in range(4)]
        self.assertTrue(all(a > b for a, b in zip(levels, levels[1:])))
        self.assertAlmostEqual(levels[-1], 2450, delta=1)
        restored = []
        for _ in range(36):
            music.frames.put_nowait(pcm(10000))
            restored.append(sample(self.mixer.read()))
        self.assertAlmostEqual(restored[5], levels[-1], delta=1)
        self.assertEqual(restored[-1], 7000)

    async def test_speed_change_uses_frames_and_previous_rate(self):
        layer = await self.layer([pcm(1)])
        layer.played_frames = 250
        self.player.start_position = 5
        self.player.speed = 1.5
        self.player.restart(speed=2)
        self.assertEqual(self.player.seek_position, 12.5)
        self.assertEqual(self.player.speed, 2)
        self.player.skip()
        self.assertFalse(self.player.restart_requested)
        self.assertEqual(self.player.seek_position, 0)

    async def test_panel_reused_and_closed(self):
        cog = Music(SimpleNamespace(embed_color=123))
        cog.players[1] = self.player
        await self.layer([pcm(1)])
        self.player.queue.append(Track("Next", "url", 33, "user"))
        panel = self.channel.send.return_value
        updated = asyncio.Event()
        panel.edit.side_effect = lambda **kwargs: updated.set()
        self.player.dashboard = asyncio.create_task(run_dashboard(self.player, 123))
        try:
            await asyncio.sleep(0)
            embed = self.channel.send.await_args.kwargs["embed"]
            self.assertIn("1:05", embed.description)
            self.assertIn("Next", embed.fields[0].value)
            self.player.pause(True)
            await asyncio.wait_for(updated.wait(), 3)
            self.channel.send.assert_awaited_once()
            self.assertIn("일시정지", panel.edit.await_args.kwargs["embed"].author.name)
        finally:
            await cog._close_session(self.player)
        self.assertIsNone(panel.edit.await_args.kwargs["view"])
        self.assertFalse(self.player.can_control(self.member))
        self.voice.disconnect.assert_awaited_once()
        self.assertFalse(cog.players)

    async def test_denies_remote_control_and_stale_enqueue(self):
        cog = Music(Mock())
        cog.players[1] = self.player
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1), author=self.member)
        controls = Controls(self.player, 123)
        interaction = SimpleNamespace(user=self.member, response=AsyncMock())
        self.assertTrue(await cog.cog_check(ctx))
        self.assertTrue(await controls.interaction_check(interaction))
        self.member.voice = None
        with self.assertRaises(VoiceChannelRequired):
            await cog.cog_check(ctx)
        self.assertFalse(await controls.interaction_check(interaction))
        self.assertTrue(interaction.response.send_message.await_args.kwargs["ephemeral"])
        with self.assertRaisesRegex(Exception, "음성 채널"):
            await cog._enqueue(self.player, self.player.current, self.member)
        self.assertFalse(self.player.queue)

    async def test_empty_channel_rechecked_before_disconnect(self):
        cog = Music(Mock())
        self.voice.channel.members = [SimpleNamespace(bot=False)]
        with patch("cogs.music.asyncio.sleep", new=AsyncMock()):
            await cog._leave_if_empty(self.player)
            self.voice.disconnect.assert_not_awaited()
            self.voice.channel.members = []
            await cog._leave_if_empty(self.player)
            self.voice.disconnect.assert_awaited_once()

    async def test_unknown_duration_and_session_volume(self):
        self.player.current.duration = None
        cog = Music(Mock())
        cog.players[1] = self.player
        ctx = SimpleNamespace(guild=SimpleNamespace(id=1), author=self.member, send=AsyncMock(), reply=AsyncMock())
        await Music.volume.callback(cog, ctx, 35, "TTS")
        await Music.volume.callback(cog, ctx, 110, "음악")
        embed = dashboard_embed(self.player, 123)
        self.assertIn("길이 알 수 없음", embed.description)
        self.assertIn("TTS 35%", embed.footer.text)
        self.assertIn("음악 70%", embed.footer.text)
