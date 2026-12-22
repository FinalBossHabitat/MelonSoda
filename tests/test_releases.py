import asyncio
import base64
import shutil
import subprocess
import tempfile
import unittest
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch


from audio.mixer import AudioMixer
from cogs.games import Games, WordLobby
from cogs.library import ClipSource, Library, encode_clip, playlist_key
from cogs.music.models import Track
from cogs.quiz import QuizView, play_quiz
from cogs import tts as tts_module
from cogs.tts import TextToSpeech, pronounce
from utils.achievements import award, earned, profile_card
from utils.storage import JsonStorage, MongoStorage


class Releases(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "guilds.json"
        self.store = JsonStorage(self.path)
        self.guild = SimpleNamespace(id=1, name="테스트")
        self.member = SimpleNamespace(id=2, display_name="회원", guild=self.guild, mention="<@2>",
                                      display_avatar=SimpleNamespace(url="https://example.com/img"),
                                      guild_permissions=SimpleNamespace(manage_guild=False))
        self.ctx = SimpleNamespace(guild=self.guild, author=self.member, defer=AsyncMock(), send=AsyncMock())
        self.player = Mock(queue=deque(), quiz_task=None)
        self.music = Mock(players={1: self.player}, _ensure_voice=AsyncMock(return_value=True), _enqueue=AsyncMock())
        self.music._player.return_value = self.player
        self.bot = SimpleNamespace(storage=self.store, embed_color=1, command_prefix="ㅁ",
                                   get_cog=lambda _: self.music)
        self.library = Library(self.bot)

    async def test_playlist_roundtrip(self):
        self.player.current = Track("One", "https://soundcloud.com/a/b", 10, "A")
        self.player.queue.extend([Track("two", "https://soundcloud.com/a/c", None, "B"),
                                  Track("file", "https://example.com/signed", None, "B", True)])
        run = Library.playlist.callback
        await run(self.library, self.ctx, "저장", "퇴근")
        key = playlist_key(1, 2)
        fresh = JsonStorage(self.path)
        lists = await fresh.record(key)
        self.assertEqual([t["title"] for t in lists["퇴근"]], ["One", "two"])
        self.assertEqual(await fresh.record(playlist_key(1, 3)), {})
        await run(self.library, self.ctx, "재생", "퇴근")
        self.assertEqual(self.music._enqueue.await_count, 2)
        self.assertEqual(self.music._enqueue.await_args.args[1].requester, "회원")
        await run(self.library, self.ctx, "제거", "퇴근", 2)
        self.assertEqual(len((await fresh.record(key))["퇴근"]), 1)
        await run(self.library, self.ctx, "삭제", "퇴근")
        self.assertFalse(await fresh.record(key))

    async def test_playlist_no_remote_save_or_partial_enqueue(self):
        self.player.current = Track("one", "https://soundcloud.com/a/b", None, "A")
        self.player.can_control.return_value = False
        await Library.playlist.callback(self.library, self.ctx, "추가")
        self.assertFalse(await self.store.record(playlist_key(1, 2)))
        self.player.can_control.return_value = True
        await Library.playlist.callback(self.library, self.ctx, "추가")
        self.player.queue.extend([self.player.current] * 50)
        await Library.playlist.callback(self.library, self.ctx, "재생")
        self.music._enqueue.assert_not_called()

    async def test_board_permissions_and_limit(self):
        async with self.store.edit_record("sounds_1") as board:
            board["ding"] = {"owner": 3, "clip": "123"}
        await Library.soundboard.callback(self.library, self.ctx, "삭제", "ding")
        self.assertIn("ding", await self.store.record("sounds_1"))
        self.member.guild_permissions.manage_guild = True
        await Library.soundboard.callback(self.library, self.ctx, "삭제", "ding")
        self.assertFalse(await self.store.record("sounds_1"))
        attachment = Mock(size=2097153, read=AsyncMock())
        await Library.soundboard.callback(self.library, self.ctx, "등록", "ding", attachment)
        attachment.read.assert_not_called()

    @unittest.skipUnless(shutil.which("ffmpeg"), "FFmpeg unavailable")
    async def test_clip_real_ffmpeg_and_independent_volume(self):
        raw = subprocess.check_output(["ffmpeg", "-v", "error", "-f", "lavfi",
                                       "-i", "sine=duration=6", "-f", "wav", "pipe:1"])
        clip = base64.b64decode(encode_clip(raw))
        self.assertLess(len(clip), 48000)
        source = ClipSource(base64.b64encode(clip))
        mixer = AudioMixer()
        self.addCleanup(mixer.cleanup)
        mixer.music_volume = 0
        layer = mixer.add(source, asyncio.get_running_loop(), effect=True)
        audible = 0
        async with asyncio.timeout(8):
            while not layer.finished.is_set():
                audible += any(mixer.read())
                await asyncio.sleep(0.001)
        self.assertEqual(layer.played_frames, 250)
        self.assertGreater(audible, 235)

    async def test_personal_voice_and_dictionary_restart(self):
        cog = TextToSpeech(self.bot)
        await cog._change(1, 2, voice="인준", pitch=-4)
        await cog._change(1, 2, rate=14)
        await cog._change(1, 2, entry=("a.", "에이"))
        await cog._change(1, 2, entry=("a.b", "비"))
        prefs = (await JsonStorage(self.path).get(1))["tts_users"]["2"]
        self.assertEqual((prefs["voice"], prefs["pitch"], prefs["rate"]), ("인준", -4, 14))
        self.assertEqual(pronounce("a.b a. a!", dict(prefs["words"])), "비 에이 a!")
        await cog._change(1, 2, entry=("a.", ""))
        self.assertNotIn("a.", dict((await cog._user_settings(1))["2"]["words"]))
        self.assertNotIn("2", await cog._user_settings(2))

    async def test_quiz_first_correct_only_and_one_attempt(self):
        choices = [{"title": t} for t in ("A", "B", "C")]
        view = QuizView(self.player, choices, 1)
        interaction = SimpleNamespace(user=self.member, response=AsyncMock())
        await view.children[0].callback(interaction)
        await view.children[1].callback(interaction)
        self.assertIsNone(view.winner)
        self.player.can_control.return_value = False
        interaction.user = SimpleNamespace(id=3)
        await view.children[1].callback(interaction)
        self.assertIsNone(view.winner)
        self.player.can_control.return_value = True
        await view.children[1].callback(interaction)
        interaction.user = SimpleNamespace(id=4)
        await view.children[1].callback(interaction)
        self.assertEqual(view.winner, 3)

    async def test_quiz_stream_cleanup_and_award(self):
        self.ctx.bot = self.bot
        self.player.current = None
        panel = AsyncMock()
        async def answer_prompt(content, view):
            interaction = SimpleNamespace(user=self.member, response=AsyncMock())
            await view.children[view.answer].callback(interaction)
            return panel

        self.ctx.send.side_effect = answer_prompt
        layer = self.player.mixer.add.return_value
        layer.played_frames = 1
        choices = [{"title": t, "url": "https://soundcloud.com/a/" + t} for t in "ABC"]
        with patch("cogs.quiz.asyncio.to_thread", new=AsyncMock(return_value={"url": "example"})), \
                patch("cogs.quiz.stream_source") as stream:
            await play_quiz(self.ctx, self.player, choices)
            stream.assert_called_once_with({"url": "example"}, limit=15)
        self.player.mixer.remove.assert_called_once_with(layer)
        self.assertIsNone(panel.edit.await_args.kwargs["view"])
        self.assertEqual((await self.store.record("stats_1_2"))["quiz"], 1)

    async def test_preferences_reach_synthesis(self):
        cog = TextToSpeech(self.bot)
        await cog._change(1, 2, voice="인준", pitch=-4, rate=30, entry=("AI", "에이아이"))
        cog._channel_cache[1] = 42
        cog._muted_cache[1] = set()
        self.player.mixer = AudioMixer()
        self.addCleanup(self.player.mixer.cleanup)
        message = SimpleNamespace(guild=self.guild, author=self.member, channel=SimpleNamespace(id=42))

        async def stream():
            yield {"type": "audio", "data": b"audio"}

        layer = Mock(finished=asyncio.Event(), first_mix=None)
        layer.exhausted.is_set.return_value = False
        layer.finished.set()
        with patch("cogs.tts.edge_tts.Communicate") as synth, patch.object(tts_module, "_StreamingPCMAudio"), \
                patch("cogs.tts.asyncio.to_thread", new=AsyncMock()), \
                patch.object(self.player.mixer, "add", return_value=layer):
            synth.return_value.stream.return_value = stream()
            await cog._synthesize_and_play(message, self.player, "AI")
            self.assertEqual(synth.call_args.args, ("에이아이", "ko-KR-InJoonNeural"))
            self.assertEqual(synth.call_args.kwargs["pitch"], "-4Hz")
            self.assertEqual(synth.call_args.kwargs["rate"], "+30%")

    async def test_race_and_timeout(self):
        games = Games.__new__(Games)
        games.bot = self.bot
        games.word_games = {}
        games.sentences = ["테스트"]
        view = WordLobby(games, 42, 2, "타자대결")
        view.message = AsyncMock()
        view.players.append(3)
        channel = SimpleNamespace(id=42)
        await games._start_race(channel, view)
        game = games.word_games[42]
        msg = SimpleNamespace(author=self.member, channel=channel, guild=self.guild, content="테스트\u200b")
        await games._race_input(msg, game)
        self.assertIn(42, games.word_games)
        msg.content = "테스트"
        await asyncio.gather(games._race_input(msg, game), games._race_input(msg, game))
        self.assertEqual((await self.store.record("stats_1_2"))["race"], 1)
        self.assertNotIn(42, games.word_games)
        games.word_games[42] = game
        with patch("cogs.games.asyncio.sleep", new=AsyncMock()):
            await games._race_timeout(42, game)
        self.assertNotIn(42, games.word_games)

    async def test_tournament_rounds_and_draw(self):
        games = Games.__new__(Games)
        games.bot = self.bot
        games.word_games = {}
        games._refresh_word_embed = AsyncMock()
        games._start_word_game = AsyncMock()
        channel = SimpleNamespace(guild=self.guild)
        for winners in [(2, 3, None), (2, 3, 2)]:
            view = WordLobby(games, 42, 2, "끝말대회")
            view.players.append(3)
            for n, uid in enumerate(winners, 1):
                view.round = n
                game = {"view": view, "winner": uid}
                games.word_games[42] = game
                with patch("cogs.games.asyncio.sleep", new=AsyncMock()):
                    await games._finish_word(channel, 42, game)
            if winners[-1] is None:
                self.assertIn("무승부", game["status"])
                self.assertFalse(await self.store.record("stats_1_2"))
        self.assertEqual((await self.store.record("stats_1_2"))["cup"], 1)
        self.assertEqual(games._start_word_game.await_count, 4)

    async def test_three_rounds_through_turn_expiry(self):
        games = Games.__new__(Games)
        games.bot = self.bot
        games.word_games = {}
        games.starter_words = ["기차"]
        games.words_by_first = {"차": ["차표"]}
        channel = SimpleNamespace(guild=self.guild, id=42, send=AsyncMock())
        view = WordLobby(games, 42, 2, "끝말대회")
        view.players.append(3)
        view.message = AsyncMock()
        sleep = asyncio.sleep

        async def fast_clock(delay):
            await sleep(10 if delay >= 180 else 0)

        with patch("cogs.games.asyncio.sleep", new=fast_clock):
            await games._start_word_game(channel, view)
            async with asyncio.timeout(2):
                while games.word_games:
                    await sleep(0.005)
        self.assertEqual(channel.send.await_count, 3)
        self.assertEqual(view.scores, {3: 2, 2: 1})
        self.assertEqual((await self.store.record("stats_1_3"))["cup"], 1)

    async def test_lobby_timeout_releases_game(self):
        games = Games.__new__(Games)
        games.bot = self.bot
        games.word_games = {}
        games.typing_games = {}
        games.sentences = ["테스트"]
        self.ctx.channel = SimpleNamespace(id=42)
        self.ctx.reply = AsyncMock()
        await games._lobby(self.ctx, "타자대결")
        view = games.word_games[42]["view"]
        await view.on_timeout()
        self.assertNotIn(42, games.word_games)

    async def test_badges_persist_once_and_card(self):
        self.assertEqual(len(await award(self.bot, 1, 2, "practice", 420)), 2)
        self.assertEqual(await award(self.bot, 1, 2, "practice", 230), [])
        await asyncio.gather(*(award(self.bot, 1, 2, "quiz") for _ in range(10)))
        stats = await JsonStorage(self.path).record("stats_1_2")
        self.assertEqual(stats["wins"], 10)
        self.assertEqual(stats["best"], 420)
        self.assertIn("👑 10승", earned(stats))
        self.assertIn("420", profile_card(self.member, stats, 1).description)

    async def test_mongo_record_layout(self):
        store = MongoStorage.__new__(MongoStorage)
        store._records = AsyncMock()
        store._records.find_one.return_value = {"_id": "a", "data": {"wins": 2}}
        self.assertEqual(await store.record("a"), {"wins": 2})
        await store._replace_record("a", {"wins": 3})
        store._records.replace_one.assert_awaited_once_with(
            {"_id": "a"}, {"_id": "a", "data": {"wins": 3}}, upsert=True)
