import asyncio
import tempfile
import unittest
from collections import deque
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, Mock, patch

import discord

from audio.mixer import AudioMixer
from cogs.music import radio, playback
from cogs.music.models import GuildPlayer, Track
from cogs.recaps import Recaps, RecapView, report
from cogs.settings import Editor, SECTIONS, SettingsPanel, save_settings, validate_channel, volume_changes
from utils.monthly import KST, bounds, key, month_key, month_start, previous, record_event
from utils.storage import JsonStorage


class V2(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.store = JsonStorage(Path(tmp.name) / "guilds.json")
        self.guild = Mock(id=123, icon=None)
        self.guild.name = "Melon"
        self.user = Mock(id=456, guild=self.guild, display_name="User")
        self.user.guild_permissions.manage_guild = True
        self.bot = NS(storage=self.store, embed_color=123, get_cog=Mock(return_value=None))
        self.interaction = NS(guild=self.guild, guild_id=123, user=self.user,
                              response=AsyncMock(), edit_original_response=AsyncMock(), followup=AsyncMock())
        self.jan = datetime(2027, 1, 1, tzinfo=KST)
        self.player = GuildPlayer(123, AsyncMock(), deque(), voice=Mock(), mixer=AudioMixer())
        self.player.voice.channel.members = [NS(bot=False)]
        self.player.radio_seed = "https://soundcloud.com/artist/one"
        self.addCleanup(self.player.mixer.cleanup)

    async def test_rollover_and_personal_stats(self):
        self.assertEqual(month_start(datetime(2026, 12, 31, 15, tzinfo=timezone.utc)), self.jan)
        self.assertEqual(month_key(previous(self.jan)), "202612")
        self.assertEqual(bounds(self.jan), ("2026-12-31T15:00:00+00:00", "2027-01-31T15:00:00+00:00"))
        for month in (previous(previous(self.jan)), previous(self.jan), self.jan):
            await record_event(self.store, 123, 456, "race", speed=500, now=month)
        for title in ("A", "B", "B"):
            await record_event(self.store, 123, 456, "music", title=title, now=self.jan)
        await record_event(self.store, 123, None, "radio", title="hidden", now=self.jan)
        server = await self.store.record(key(123))
        self.assertEqual(set(server), {"202612", "202701"})
        self.assertEqual(server["202701"], {"race": 1, "best": 500, "music": 3, "radio": 1})
        member = (await self.store.record(key(123, 456)))["202701"]
        self.assertEqual(member["songs"], [["B", 2], ["A", 1]])
        self.assertNotIn("radio", member)
        self.assertFalse(await self.store.record(key(124, 456)))

    async def test_quote_access_and_month_range(self):
        for i, stamp in enumerate(("2026-12-31T14:30", "2026-12-31T15:00", "2027-01-31T15:00")):
            await self.store.save_quote(dict(guild_id=123, author_id=456, channel_id=9, message_id=i,
                                              created_at=stamp + ":00+00:00", content=f"secret{i}", reaction_count=4))
        perms = self.guild.get_channel_or_thread.return_value.permissions_for.return_value
        perms.view_channel = perms.read_message_history = True
        personal = str((await report(self.bot, self.guild, self.jan, self.user)).to_dict())
        self.assertIn("secret1", personal)
        self.assertNotIn("secret0", personal)
        self.assertNotIn("secret2", personal)
        self.assertNotIn("secret", str((await report(self.bot, self.guild, self.jan)).to_dict()))
        perms.read_message_history = False
        self.assertNotIn("secret", str((await report(self.bot, self.guild, self.jan, self.user)).to_dict()))

    async def test_monthly_publication_opt_in_and_restart(self):
        cog = Recaps(self.bot)
        channel = AsyncMock()
        self.guild.get_channel.return_value = channel
        await record_event(self.store, 123, 456, "music", title="secret", now=self.jan)
        await cog.publish_one(self.guild, self.jan)
        channel.send.assert_not_awaited()
        await self.store.update(123, recap_channel=8, recap_since="202701")
        await cog.publish_one(self.guild, previous(self.jan))
        channel.send.assert_not_awaited()
        await cog.publish_one(self.guild, self.jan)
        self.bot.storage = JsonStorage(self.store.path)
        await Recaps(self.bot).publish_one(self.guild, self.jan)
        channel.send.assert_awaited_once()
        self.assertNotIn("secret", str(channel.send.await_args.kwargs["embed"].to_dict()))

    async def test_private_views_and_all_settings_layouts(self):
        view = RecapView(self.bot, 456, False, False)
        self.assertTrue(await view.interaction_check(self.interaction))
        self.interaction.user.id = 789
        self.assertFalse(await view.interaction_check(self.interaction))
        self.user.id = 456
        for section in SECTIONS:
            panel = SettingsPanel(self.bot, 123, 456, {}, section, 10 if section == "log" else None)
            self.assertTrue(await panel.interaction_check(self.interaction))
            self.assertLessEqual(len(panel.to_components()), 5)
            self.assertTrue(panel.embed(self.user).title)
            if section in ("welcome", "voice", "leave"):
                self.assertTrue(Editor(panel).to_components())
        self.user.guild_permissions.manage_guild = False
        self.assertFalse(await panel.interaction_check(self.interaction))

    async def test_audio_defaults_and_stale_panel(self):
        panel = SettingsPanel(self.bot, 123, 456, {}, "voice")
        await self.store.update(123, radio_default=False)
        await panel.radio(self.interaction)
        self.interaction.followup.send.assert_awaited_once()
        self.assertFalse((await self.store.get(123))["radio_default"])
        settings = volume_changes(dict(music_volume="0", speech_volume="20", effect_volume="100", idle_seconds="60"))
        self.player.apply_defaults(dict(settings, radio_default=True, ducking_default=False))
        self.assertTrue(self.player.radio)
        self.assertEqual(self.player.idle_seconds, 60)
        self.assertFalse(self.player.mixer.ducking)
        self.assertEqual(self.player.mixer.music_volume, 0)
        with self.assertRaises(ValueError):
            volume_changes(dict(settings, speech_volume="101"))

    async def test_channel_checks_and_live_caches(self):
        channel = Mock(spec=discord.TextChannel)
        self.guild.get_channel.return_value = channel
        channel.permissions_for.side_effect = lambda who: NS(view_channel=who != self.guild.default_role,
                                                            send_messages=True, embed_links=True)
        self.assertIsNone(validate_channel(self.guild, self.user, 5, "log"))
        channel.permissions_for.side_effect = None
        self.assertTrue(validate_channel(self.guild, self.user, 5, "log"))
        log = NS(_cache={})
        tts = NS(_channel_cache={}, _muted_cache={})
        self.bot.get_cog = {"MessageLog": log, "TextToSpeech": tts}.get
        await save_settings(self.bot, 123, dict(log_channel=5, tts_channel=None, tts_muted_users=[2]))
        self.assertEqual(log._cache[123], 5)
        self.assertIsNone(tts._channel_cache[123])
        self.assertEqual(tts._muted_cache[123], {2})

    async def test_panel_save_and_disable_persist(self):
        channel = Mock(spec=discord.TextChannel)
        self.guild.get_channel.return_value = channel
        panel = SettingsPanel(self.bot, 123, 456, {}, "recap", pending=8)
        self.assertNotIn("recap_channel", await self.store.get(123))
        await panel.save(self.interaction)
        self.assertEqual((await self.store.get(123))["recap_channel"], 8)
        self.assertEqual((await self.store.get(123))["recap_since"], month_key(month_start()))
        updated = self.interaction.edit_original_response.await_args.kwargs["view"]
        self.assertIsNone(updated.pending)
        await updated.disable(self.interaction)
        self.assertIsNone((await self.store.get(123))["recap_channel"])

    async def test_recap_buttons_switch_month_and_scope(self):
        await record_event(self.store, 123, 456, "music", title="my song", now=previous(month_start()))
        view = RecapView(self.bot, 456, False, False)
        await view.period.callback(self.interaction)
        response = self.interaction.edit_original_response.await_args.kwargs
        self.assertNotIn("my song", str(response["embed"].to_dict()))
        await view.scope.callback(self.interaction)
        response = self.interaction.edit_original_response.await_args.kwargs
        self.assertIn("my song", str(response["embed"].to_dict()))

    async def test_radio_filters_recent_and_invalid_links(self):
        self.player.recent.append("https://soundcloud.com/artist/two")
        entries = [{"url": url, "title": "Title"} for url in (
            "https://other.org/a/b", self.player.radio_seed, self.player.recent[0] + "?a=b",
            "https://m.soundcloud.com/artist/three/")]
        with patch.object(radio.asyncio, "to_thread", new=AsyncMock(return_value=entries)) as fetch, \
                patch("cogs.music.playback.play_loop", new=AsyncMock()) as play:
            radio.set_radio(self.player, True)
            await self.player.radio_task
            await self.player.task
            self.assertEqual(fetch.await_args.args[1], self.player.radio_seed + "/recommended")
            play.assert_awaited_once()
            self.assertEqual(self.player.queue[0].webpage_url, "https://soundcloud.com/artist/three")
            self.assertTrue(self.player.queue[0].automatic)

    async def test_radio_manual_priority_and_quiz(self):
        with patch.object(radio.asyncio, "to_thread", new=AsyncMock(return_value=[
                {"url": "https://soundcloud.com/a/b", "title": "Test"}])):
            radio.set_radio(self.player, True)
            self.player.queue.append(Track("Request", "url", None, "member"))
            await self.player.radio_task
            self.assertEqual(len(self.player.queue), 1)
            self.player.queue.clear()
            self.player.quiz_task = Mock()
            radio.start_radio(self.player)
            self.assertIsNone(self.player.radio_task)
            self.player.quiz_task = None
            self.player.voice.channel.members = [NS(bot=True)]
            radio.start_radio(self.player)
            self.assertIsNone(self.player.radio_task)

    async def test_playback_counts_one_request_after_speed_restart_then_radio(self):
        p = self.player
        p.storage = self.store
        p.radio = True
        p.queue.append(Track("Request", p.radio_seed, 60, "Listener", requester_id=456))
        p.mixer = Mock()
        layers = []

        def consume(source, loop):
            layer = NS(finished=asyncio.Event(), stopped=asyncio.Event(), paused=False, played_frames=12)
            source.read()
            layers.append(layer)
            if len(layers) == 1:
                loop.call_soon(lambda: p.restart(speed=1.5))
            loop.call_soon(layer.finished.set)
            return layer

        p.mixer.add.side_effect = consume
        with patch.object(playback.asyncio, "to_thread", new=AsyncMock(return_value={"url": "https://example.com"})), \
                patch.object(playback, "stream_source") as stream, patch.object(playback, "start_radio") as launch:
            stream.return_value.read.return_value = bytes(3840)
            await playback.play_loop(p)
            await asyncio.gather(*p.writes)
            launch.assert_called_once_with(p)
            self.assertEqual(stream.call_count, 2)
            self.assertEqual(stream.call_args.args[2], 1.5)
        stats = (await self.store.record(key(123, 456)))[month_key(month_start())]
        self.assertEqual(stats["music"], 1)
        self.assertEqual(stats["songs"], [["Request", 1]])

    async def test_no_radio_after_switch_off_or_failed_search(self):
        with patch.object(radio.asyncio, "to_thread", new=AsyncMock(side_effect=TimeoutError)):
            radio.set_radio(self.player, True)
            with self.assertLogs(radio.log, level="WARNING"):
                await self.player.radio_task
            self.assertTrue(self.player.radio_status)
            self.assertFalse(self.player.queue)
            radio.set_radio(self.player, True)
            pending = self.player.radio_task
            radio.set_radio(self.player, False)
            await asyncio.gather(pending, return_exceptions=True)
            self.assertFalse(self.player.radio)
            self.assertIsNone(self.player.radio_task)
