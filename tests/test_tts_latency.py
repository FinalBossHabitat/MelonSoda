import asyncio
import shutil
import subprocess
import threading
import unittest
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

from audio.mixer import AudioMixer
from audio.pcm import FRAME_BYTES
from cogs import tts


@unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg unavailable")
class StreamingTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Match Edge TTS's 24 kHz, 48 kbps mono MP3 without contacting Edge.
        cls.mp3 = subprocess.check_output([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=720:duration=1",
            "-ac", "1", "-ar", "24000", "-b:a", "48k", "-write_xing", "0",
            "-id3v2_version", "0", "-f", "mp3", "pipe:1",
        ], timeout=5)

    def test_audio_before_end_of_input_and_intact_tail(self):
        source = tts._StreamingPCMAudio()
        self.addCleanup(source.cleanup)
        started = threading.Event()
        frames = []

        def consume():
            while frame := source.read():
                frames.append(frame)
                if any(frame):
                    started.set()

        reader = threading.Thread(target=consume, daemon=True)
        reader.start()
        source.write(self.mp3[:1152])
        self.assertTrue(started.wait(3), "decoder waited for remaining MP3 bytes")
        source.write(self.mp3[1152:])
        source.finish_input()
        reader.join(3)
        self.assertFalse(reader.is_alive())
        self.assertTrue(all(len(frame) == FRAME_BYTES for frame in frames))
        full = subprocess.check_output([
            "ffmpeg", "-v", "error", "-f", "mp3", "-i", "pipe:0",
            "-f", "s16le", "-ar", "48000", "-ac", "2", "pipe:1",
        ], input=self.mp3, timeout=5)
        self.assertEqual(b"".join(frames), full.ljust(len(frames) * FRAME_BYTES, b"\0"))

    def test_cancel_unblocks_backpressured_writer(self):
        source = tts._StreamingPCMAudio()
        self.addCleanup(source.cleanup)
        started = threading.Event()

        def write():
            started.set()
            try:
                source.write(self.mp3 * 200)
            except (BrokenPipeError, ValueError):
                pass

        writer = threading.Thread(target=write, daemon=True)
        writer.start()
        self.assertTrue(started.wait(1))
        source.cleanup()
        writer.join(3)
        self.assertFalse(writer.is_alive())
        self.assertIsNotNone(source._process.poll())


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.storage = Mock(get=AsyncMock(return_value={
            "tts_channel": 7, "tts_muted_users": [99], "tts_users": {"2": {"rate": 18}},
        }))
        self.cog = tts.TextToSpeech(NS(storage=self.storage))
        self.player = Mock(mixer=AudioMixer())
        self.addCleanup(self.player.mixer.cleanup)
        self.msg = NS(guild=NS(id=1), author=NS(id=2), channel=NS(id=7))

    async def test_one_read_on_cold_start(self):
        channel, muted, users = await asyncio.gather(
            self.cog._channel_id(1), self.cog._muted_users(1), self.cog._user_settings(1))
        self.assertEqual((channel, muted, users), (7, {99}, {"2": {"rate": 18}}))
        self.storage.get.assert_awaited_once_with(1)

    async def test_next_request_starts_before_previous_playback_ends(self):
        self.layers = []
        prepared = []
        ready = asyncio.Event()

        def add(source, loop, speech):
            layer = Mock(finished=asyncio.Event(), first_mix=None)
            layer.exhausted.is_set.return_value = False
            self.layers.append(layer)
            return layer

        def communicate(text, *args, **kwargs):
            async def stream():
                prepared.append(text)
                yield {"type": "audio", "data": text.encode()}
                if len(prepared) == 2:
                    ready.set()
            return NS(stream=stream)

        async def inline(fn, *args):
            return fn(*args)

        with patch.object(tts.edge_tts, "Communicate", side_effect=communicate), \
                patch.object(tts, "_StreamingPCMAudio"), patch.object(tts.asyncio, "to_thread", inline), \
                patch.object(self.player.mixer, "add", side_effect=add):
            async with asyncio.timeout(3):
                tasks = [asyncio.create_task(self.cog._synthesize_and_play(self.msg, self.player, text))
                         for text in ("first", "second", "third")]
                await ready.wait()
                self.assertEqual(prepared, ["first", "second"])
                self.assertEqual(len(self.layers), 1)
                self.assertIs(self.cog._active_tasks[1], tasks[0])
                self.layers[0].finished.set()
                await tasks[0]
                while len(prepared) < 3:
                    await asyncio.sleep(0)
                self.assertEqual(len(self.layers), 2)
                # A mute after prefetch takes effect before that audio can play.
                self.cog._muted_cache[1].add(2)
                self.layers[1].finished.set()
                await asyncio.gather(*tasks)
                self.assertEqual(len(self.layers), 2)
                self.assertFalse(self.cog._active_layers)
                self.assertFalse(self.cog._active_tasks)

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg unavailable")
    async def test_replay_skips_network_and_decoder_and_preserves_pcm(self):
        mp3 = subprocess.check_output([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=0.25",
            "-ar", "24000", "-b:a", "48k", "-f", "mp3", "pipe:1",
        ], timeout=5)

        async def stream():
            yield {"type": "audio", "data": mp3}

        async def play():
            task = asyncio.create_task(self.cog._synthesize_and_play(self.msg, self.player, "안녕"))
            audio = []
            async with asyncio.timeout(3):
                while not task.done():
                    layer = self.cog._active_layers.get(1)
                    before = layer.played_frames if layer else 0
                    frame = self.player.mixer.read()
                    if layer and layer.played_frames > before:
                        audio.append(frame)
                    await asyncio.sleep(0.001)
                await task
            return audio

        with patch.object(tts.edge_tts, "Communicate", side_effect=lambda *a, **kw: NS(stream=stream)) as synth, \
                self.assertLogs(tts.log, level="DEBUG") as logs:
            first = await play()
            self.assertTrue(any(map(any, first)))
            with patch.object(tts, "_StreamingPCMAudio") as decoder:
                self.assertEqual(await play(), first)
                decoder.assert_not_called()
            self.assertEqual(synth.call_count, 1)
            self.cog._user_cache[1]["2"]["rate"] += 1
            await play()
            self.assertEqual(synth.call_count, 2)
        self.assertTrue(any("cache=True" in line and "first_mix_ms=" in line for line in logs.output))

    async def test_cache_eviction_expiry_and_connector_shutdown(self):
        self.cog.bot.tree = Mock()
        await self.cog.cog_load()
        self.addAsyncCleanup(self.cog._connector.close)
        with patch.object(tts, "CACHE_ENTRIES", 2), patch.object(tts, "CACHE_TTL", 0.02):
            for key in (1, 2):
                self.cog._remember(key, (b"pcm",))
            self.assertTrue(self.cog._cached_frames(1))
            self.cog._remember(3, (b"pcm",))
            self.assertIsNone(self.cog._cached_frames(2))
            await asyncio.sleep(0.04)
            self.assertFalse(self.cog._phrases)
        await self.cog.cog_unload()
        self.assertTrue(self.cog._connector.closed)

    async def test_burst_is_bounded_and_cancellation_releases_slots(self):
        self.cog.bot.command_prefix = "!"
        self.msg.content = "hello"
        self.msg.author.bot = False
        self.msg.guild.get_member = Mock(return_value=NS(voice=self.player.voice))
        self.cog._get_music_player = AsyncMock(return_value=self.player)
        with patch.object(tts, "MAX_PENDING", 2):
            for _ in range(5):
                await self.cog.on_message(self.msg)
            self.assertEqual(len(self.cog._tasks), 2)
            for task in self.cog._tasks:
                task.cancel()
            await asyncio.gather(*self.cog._tasks, return_exceptions=True)
            self.assertFalse(self.cog._pending)

    async def test_skip_cached_audio_preserves_next_message(self):
        for text in ("first", "second"):
            key = (1, text, tts.DEFAULT_VOICE, 18, 0)
            self.cog._remember(key, (bytes([len(text)]) * FRAME_BYTES,))
        self.cog._get_music_player = AsyncMock(return_value=self.player)
        responder = NS(author=self.msg.author, reply=AsyncMock())
        async with asyncio.timeout(3):
            first, second = [
                asyncio.create_task(self.cog._synthesize_and_play(self.msg, self.player, text))
                for text in ("first", "second")
            ]
            while 1 not in self.cog._active_layers:
                await asyncio.sleep(0)
            await self.cog._skip_tts(self.msg.guild, responder)
            with self.assertRaises(asyncio.CancelledError):
                await first
            while not second.done():
                frame = self.player.mixer.read()
                if any(frame):
                    self.assertEqual(frame, b"\x06" * FRAME_BYTES)
                    break
                await asyncio.sleep(0.001)
            else:
                self.fail("second message never played")
            while not second.done():
                self.player.mixer.read()
                await asyncio.sleep(0.001)
            await second
        self.assertFalse(self.cog._active_layers)
