import asyncio
import io
import os
import shutil
import socket
import subprocess
import tempfile
import unittest
from collections import deque
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord
import yt_dlp

from audio.mixer import AudioMixer, MixerLayer
from audio.pcm import FRAME_BYTES, SILENCE
from cogs.library import snapshot
from cogs.music import Music, playback, providers, views
from cogs.music.direct import AudioReader, open_audio
from cogs.music.models import GuildPlayer, MediaCache, Track
from cogs.music.soundcloud import YDL_OPTIONS, cache_stream, media_entries, track_from_info
from utils.storage import JsonStorage


class ProviderTests(unittest.TestCase):
    def test_routes_have_matching_installed_extractors(self):
        urls = {
            "https://www.youtube.com/watch?v=BaW_jenozKc": "YouTube",
            "https://music.youtube.com/watch?v=BaW_jenozKc": "YouTube Music",
            "https://youtu.be/BaW_jenozKc": "YouTube",
            "https://soundcloud.com/artist/song": "SoundCloud",
            "https://artist.bandcamp.com/album/record": "Bandcamp",
            "https://audiomack.com/artist/song/test": "Audiomack",
        }
        with yt_dlp.YoutubeDL(YDL_OPTIONS) as ydl:
            self.assertNotIn("Generic", ydl._ies)
            for url, platform in urls.items():
                kind, routed = providers.route(url)
                self.assertEqual(kind, "site")
                self.assertEqual(providers.provider(routed), platform)
                self.assertTrue(any(ie.suitable(url) for ie in ydl._ies.values()), url)
                track = track_from_info({"url": url}, "me")
                self.assertEqual(track.platform, platform)
                self.assertEqual(snapshot([track])[0]["url"], url)

    def test_video_links_keep_the_video_and_explicit_playlists_stay_intact(self):
        watch = "https://www.youtube.com/watch?v=WwA6hEuUJnE"
        for url in (watch, f"<{watch}>", watch + "&list=RD123&index=1",
                    "https://youtu.be/WwA6hEuUJnE?si=token", "https://youtube.com/shorts/WwA6hEuUJnE"):
            self.assertEqual(providers.route(url), ("site", watch))
        playlist = "https://www.youtube.com/playlist?list=PL123"
        self.assertEqual(providers.route(playlist), ("site", playlist))

    def test_youtube_retry_and_access_errors(self):
        url = "https://www.youtube.com/watch?v=WwA6hEuUJnE"
        with patch.object(yt_dlp, "YoutubeDL") as factory, patch("time.sleep"):
            extract = factory.return_value.__enter__.return_value.extract_info
            extract.side_effect = [yt_dlp.utils.DownloadError("HTTP Error 503"), {"webpage_url": url}]
            self.assertEqual(media_entries(url), [{"webpage_url": url}])
            self.assertEqual(extract.call_count, 2)
            extract.reset_mock()
            exc = yt_dlp.utils.DownloadError("Sign in to confirm you're not a bot https://private")
            extract.side_effect = exc
            with self.assertRaises(yt_dlp.utils.DownloadError):
                media_entries(url)
            extract.assert_called_once()
            self.assertIn("로그인", providers.youtube_failure(exc))
            self.assertNotIn("private", providers.youtube_failure(exc))
            self.assertIn("DNS", providers.youtube_failure(OSError("Temporary failure in name resolution")))
            self.assertIn("시간", providers.youtube_failure(TimeoutError()))

    @patch.dict(os.environ, MUSIC_SEARCH_PROVIDER="youtube")
    def test_search_override_and_metadata(self):
        self.assertEqual(providers.route("piano"), ("search", "ytsearch5:piano"))
        self.assertEqual(providers.route("sc: piano"), ("search", "scsearch5:piano"))
        with patch.object(providers, "_json", return_value={"title": "Title", "author_name": "Artist"}) as fetch:
            query = providers.match_query("https://open.spotify.com/intl-ko/track/" + "a" * 22 + "?si=test")
            self.assertEqual(query, "ytsearch5:Artist Title")
            self.assertNotIn("si=", fetch.call_args.args[2]["url"])
            fetch.return_value = {"results": [{"artistName": "Artist", "trackName": "Song"}]}
            query = providers.match_query("https://music.apple.com/kr/album/title/123?i=456")
            self.assertEqual(query, "ytsearch5:Artist Song")
            self.assertEqual(fetch.call_args.args[2], {"id": "456", "country": "kr"})
            with self.assertRaises(ValueError):
                providers.match_query("https://open.spotify.com/playlist/123")

    def test_direct_links_and_unsupported_hosts(self):
        for url in ("https://youtube.com.example.org/song", "http://example.org/t.mp3",
                    "file:///tmp/a.mp3", "https://user@youtube.com/a", "https://a.com:22/a.mp3",
                    "https://a.com\\@youtube.com/test", "radio:http://example.org/"):
            with self.assertRaises(ValueError, msg=url):
                providers.route(url)
        self.assertEqual(providers.route("radio:https://example.org/live")[0], "radio")
        self.assertEqual(providers.route("https://example.org/t.MP3?key=1")[0], "file")
        addresses = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 443))
                     for ip in ("127.0.0.1", "169.254.169.254", "10.1.1.1", "224.0.0.1")]
        with patch("socket.getaddrinfo", return_value=addresses), patch("socket.socket") as connect:
            with self.assertRaises(ValueError):
                open_audio("https://example.org/t.mp3")
            connect.assert_not_called()

    def test_stream_expiry_and_cache_bounds(self):
        cache = MediaCache()
        url = "https://soundcloud.com/artist/song"
        cache_stream(cache, url, {"url": "https://example.org/song?expire=1"})
        self.assertIsNone(cache.get(("stream", url)))
        cache_stream(cache, url, {"url": "https://example.org/song", "formats": [1]})
        self.assertNotIn("formats", cache.get(("stream", url)))
        for key in range(100):
            cache.put(key, key, 30)
        self.assertEqual(len(cache.entries), 64)
        self.assertIsNone(cache.get(0))
        cache.put("test", 2, -1)
        self.assertIsNone(cache.get("test"))

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg unavailable")
    def test_real_ffmpeg_reads_restricted_pipe(self):
        mp3 = subprocess.check_output([
            "ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=duration=0.3",
            "-f", "mp3", "pipe:1"], timeout=5)
        source = playback.stream_source({"reader": AudioReader(io.BytesIO(mp3))})
        self.addCleanup(source.cleanup)
        frames = list(iter(source.read, b""))
        self.assertGreater(len(frames), 10)
        self.assertTrue(any(map(any, frames)))


class PipelineTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.mixer = AudioMixer()
        self.mixer.music_volume = 100
        self.addCleanup(self.mixer.cleanup)
        self.player = GuildPlayer(1, NS(send=AsyncMock()), deque(), voice=Mock(), mixer=self.mixer)

    @patch.dict(os.environ, MUSIC_SEARCH_PROVIDER="soundcloud")
    async def test_personal_search_default_persists_and_resets(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        path = os.path.join(directory, "guilds.json")
        cog = Music(NS(storage=JsonStorage(path)))
        author = Mock(spec=discord.Member, id=2, display_name="A", voice=NS(channel=self.player.voice.channel))
        ctx = NS(guild=NS(id=1), author=author, send=AsyncMock(), reply=AsyncMock(), defer=AsyncMock(),
                 message=NS(attachments=[]), interaction=None, command=cog.search_site)
        await Music.search_site.callback(cog, ctx, "유튜브")
        self.assertIn("YouTube", ctx.send.await_args.args[0])
        cog = Music(NS(storage=JsonStorage(path)))
        cog.players[1] = self.player
        cog._ensure_voice = AsyncMock(return_value=True)
        ctx.command = cog.search_site
        self.assertTrue(await cog.cog_check(ctx))
        self.assertEqual(await cog._search_site("music_search_1_3"), "soundcloud")
        self.assertEqual(await cog._search_site("music_search_3_2"), "soundcloud")
        with patch.object(asyncio, "to_thread", new=AsyncMock(return_value=[])) as lookup:
            for text in ("piano", "sc: piano", "piano"):
                await Music.play.callback(cog, ctx, query=text)
            await Music.search_site.callback(cog, ctx, "reset")
            await Music.play.callback(cog, ctx, query="piano")
            self.assertEqual([call.args[1] for call in lookup.await_args_list],
                             ["ytsearch5:piano", "scsearch5:piano", "ytsearch5:piano", "scsearch5:piano"])

    async def test_search_cache_and_playlist(self):
        cog = Music(NS(storage=None))
        cog.players[1] = self.player
        cog._ensure_voice = AsyncMock(return_value=True)
        cog._enqueue = AsyncMock()
        author = Mock(spec=discord.Member, display_name="A", voice=NS(channel=self.player.voice.channel))
        ctx = NS(guild=NS(id=1), author=author, reply=AsyncMock(), defer=AsyncMock(),
                 message=NS(attachments=[]), interaction=None)
        entries = [{"title": str(n), "url": f"https://youtube.com/watch?v={n}"} for n in range(6)]
        with patch("cogs.music.asyncio.to_thread", new=AsyncMock(return_value=entries)) as extract:
            for _ in range(2):
                await Music.play.callback(cog, ctx, query="yt: piano")
            extract.assert_awaited_once()
            view = ctx.reply.await_args.kwargs["view"]
            self.assertEqual(len(view.children[0].options), 5)
            self.assertIn("YouTube", view.children[0].options[0].description)
            await Music.play.callback(cog, ctx, query="https://youtube.com/playlist?list=xyz")
            self.assertEqual(cog._enqueue.await_count, 6)

    async def test_refill_waits_for_cushion_and_drains_tail(self):
        layer = MixerLayer(Mock(), asyncio.get_running_loop(), asyncio.Event())
        self.mixer._layers.add(layer)
        frame = b"\x01" * FRAME_BYTES
        layer.frames.put(frame)
        self.assertEqual(self.mixer.read(), frame)
        self.assertEqual(self.mixer.read(), SILENCE)
        self.assertEqual(layer.underruns, 1)
        layer.frames.put(frame)
        self.assertEqual(self.mixer.read(), SILENCE)
        layer.exhausted.set()
        self.assertEqual(self.mixer.read(), frame)
        self.assertTrue(layer.stopped.is_set())

    async def test_preloaded_frames_follow_last_frame_without_overlap(self):
        self.player.queue.extend(Track(str(i), str(i), 1, "A", direct_audio=True) for i in (1, 2))

        def source(info, *args):
            value = int(info["url"])
            return Mock(read=Mock(side_effect=[bytes([value]) * FRAME_BYTES] * 3 + [b""]))

        create = self.enterContext(patch.object(playback, "stream_source", side_effect=source))
        async with asyncio.timeout(4):
            task = asyncio.create_task(playback.play_loop(self.player))
            while len(self.mixer._layers) < 2 or not all(l.exhausted.is_set() for l in self.mixer._layers):
                await asyncio.sleep(0.001)
            self.assertEqual(sum(l.paused for l in self.mixer._layers), 1)
            frames = []
            for _ in range(6):
                frames.append(self.mixer.read()[0])
                await asyncio.sleep(0.01)
            await task
            self.assertEqual(frames, [1, 1, 1, 2, 2, 2])
            self.assertEqual(create.call_count, 2)
            self.assertFalse(self.mixer._layers)

    async def test_shuffle_discards_stale_preload(self):
        self.player.queue.extend(Track(str(i), str(i), 1, "A", direct_audio=True) for i in (1, 2, 3))
        create = self.enterContext(patch.object(playback, "stream_source"))
        async with asyncio.timeout(4):
            create.side_effect = lambda *args: Mock(read=Mock(side_effect=[SILENCE, b""]))
            task = asyncio.create_task(playback.play_loop(self.player))
            while len(self.mixer._layers) < 2:
                await asyncio.sleep(0.001)
            old = next(l for l in self.mixer._layers if l.paused)
            self.player.queue.reverse()
            self.player.skip()
            while self.player.current.title != "3":
                await asyncio.sleep(0.001)
            self.assertTrue(old.stopped.is_set())
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
            self.assertFalse(self.mixer._layers)

    async def test_expired_stream_retries_fresh_once(self):
        url = "https://soundcloud.com/artist/title"
        self.player.queue.append(Track("Song", url, 5, "user"))
        cache_stream(self.player.media, url, {"url": "https://example.org/stale"})
        fetch = self.enterContext(patch.object(playback.asyncio, "to_thread",
                                               new=AsyncMock(return_value={"url": "https://example.org/new"})))
        create = self.enterContext(patch.object(playback, "stream_source"))
        create.side_effect = [Mock(read=Mock(return_value=b"")), Mock(read=Mock(side_effect=[SILENCE, b""]))]
        async with asyncio.timeout(3):
            task = asyncio.create_task(playback.play_loop(self.player))
            while not task.done():
                self.mixer.read()
                await asyncio.sleep(0.002)
            await task
        self.assertEqual(create.call_count, 2)
        fetch.assert_awaited_once_with(playback.extract_stream, url)
        self.player.text_channel.send.assert_not_awaited()

    async def test_radio_reconnects_only_once(self):
        track = Track("Station", "https://example.org/live", None, "me",
                      direct_audio=True, external=True, live=True)
        self.player.queue.append(track)
        fetch = self.enterContext(patch.object(playback.asyncio, "to_thread", new=AsyncMock()))
        create = self.enterContext(patch.object(playback, "stream_source"))
        create.side_effect = lambda *args: Mock(read=Mock(side_effect=[SILENCE, b""]))
        async with asyncio.timeout(3):
            task = asyncio.create_task(playback.play_loop(self.player))
            while not task.done():
                self.mixer.read()
                await asyncio.sleep(0.002)
            await task
        self.assertEqual(fetch.await_count, 2)
        self.assertFalse(self.player.queue)

    async def test_blocked_link_offers_requester_only_soundcloud_choices(self):
        cog = Music(NS(storage=None))
        cog.players[1] = self.player
        cog._ensure_voice = AsyncMock(return_value=True)
        cog._enqueue = AsyncMock()
        user = Mock(spec=discord.Member, id=5, display_name="A", voice=NS(channel=self.player.voice.channel))
        ctx = NS(guild=NS(id=1), author=user, reply=AsyncMock(), defer=AsyncMock(),
                 message=NS(attachments=[]), interaction=None)
        blocked = yt_dlp.utils.DownloadError("Sign in to confirm you’re not a bot")
        url = "https://www.youtube.com/watch?v=jLcXZpYdJkk"
        with patch.object(asyncio, "to_thread", new=AsyncMock(side_effect=blocked)), self.assertLogs(level="WARNING"):
            await Music.play.callback(cog, ctx, query=url)
        view = ctx.reply.await_args.kwargs["view"]
        self.assertEqual(view.children[1].url, url)
        interaction = NS(client=Mock(), user=NS(id=7), response=AsyncMock(), followup=AsyncMock())
        interaction.client.get_cog.return_value = cog
        await view.search.callback(interaction)
        interaction.response.send_message.assert_awaited_once()
        interaction.user = user
        entries = [{"title": "던질까 말까", "url": "https://soundcloud.com/user/song"}]
        with patch.object(asyncio, "to_thread", new=AsyncMock(side_effect=[
                "[트니트니] 던질까 말까!? 찌리찌리 원곡! l 유튜브 핫 동영상!", entries])) as fetch:
            await view.search.callback(interaction)
            self.assertEqual(fetch.await_args_list[0].args[1], "jLcXZpYdJkk")
            self.assertEqual(fetch.await_args_list[1].args[1], "scsearch5:던질까 말까")
        choices = interaction.followup.send.await_args.kwargs["view"]
        self.assertEqual(choices.children[0].results[0].platform, "SoundCloud")
        cog._enqueue.assert_not_awaited()
        self.assertIsNone(views.blocked_video_view(self.player, 5, url, TimeoutError()))

    async def test_challenged_preload_does_not_repeat_lookup(self):
        track = Track("Title", "https://www.youtube.com/watch?v=WwA6hEuUJnE", 30, "A", requester_id=5)
        self.player.queue.append(track)
        preload = playback._Preload(self.player)
        preload.track, preload.speed, preload.mixer = track, self.player.speed, self.mixer
        error = yt_dlp.utils.DownloadError("Sign in to confirm you’re not a bot")
        with patch.object(playback, "_resolve", new=AsyncMock(side_effect=error)) as resolve, self.assertLogs(level="WARNING"):
            preload.task = asyncio.create_task(preload._prepare())
            await playback._play_queue(self.player, preload)
            resolve.assert_awaited_once()
        view = self.player.text_channel.send.await_args.kwargs["view"]
        self.assertEqual(view.title, "Title")
        self.assertEqual(view.requester_id, 5)

    async def test_youtube_empty_audio_after_cache_refresh_offers_fallback(self):
        url = "https://www.youtube.com/watch?v=jLcXZpYdJkk"
        self.player.queue.append(Track("Song", url, 60, "listener", requester_id=7))
        cache_stream(self.player.media, url, {"url": "https://example.org/old"})
        fetch = self.enterContext(patch.object(asyncio, "to_thread",
                                               new=AsyncMock(return_value={"url": "https://example.org/new"})))
        create = self.enterContext(patch.object(playback, "stream_source"))
        create.side_effect = lambda *args: Mock(read=Mock(return_value=b""))
        with self.assertLogs(level="WARNING"):
            async with asyncio.timeout(3):
                task = asyncio.create_task(playback.play_loop(self.player))
                while not task.done():
                    self.mixer.read()
                    await asyncio.sleep(0.002)
                await task
        fetch.assert_awaited_once()
        self.assertEqual(create.call_count, 2)
        self.player.text_channel.send.assert_awaited_once()
        sent = self.player.text_channel.send.await_args
        self.assertIn("영상은 찾았지만", sent.args[0])
        self.assertEqual(sent.kwargs["view"].video_id, "jLcXZpYdJkk")
        self.assertEqual(sent.kwargs["view"].requester_id, 7)
