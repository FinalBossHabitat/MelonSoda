"""Edge TTS layered over the guild's shared music audio mixer."""

from __future__ import annotations

import asyncio
import logging
import re
import subprocess
import threading
import time
import unicodedata
from collections import Counter, OrderedDict
from contextlib import aclosing
from typing import Literal

import aiohttp
import discord
import edge_tts
from discord import app_commands
from discord.ext import commands

from audio.pcm import FRAME_BYTES
from audio.mixer import AudioMixer, MixerLayer
from cogs.music import Music

log = logging.getLogger(__name__)
MAX_TEXT_LENGTH = 280
DEFAULT_RATE = 25
MIN_RATE = -50
MAX_RATE = 100
DEFAULT_VOICE = "ko-KR-SunHiNeural"
DEFAULT_VOICE_LABEL = "선희"
VOICES = {"선희": DEFAULT_VOICE, "인준": "ko-KR-InJoonNeural"}


def pronounce(text, dictionary):
    if not dictionary:
        return text
    pattern = "|".join(re.escape(word) for word in sorted(dictionary, key=len, reverse=True))
    return re.sub(pattern, lambda match: dictionary[match.group()], text)[:MAX_TEXT_LENGTH]


def describe_voice(prefs):
    return (f"목소리 **{prefs.get('voice', DEFAULT_VOICE_LABEL)}** · 높이 **{prefs.get('pitch', 0):+d}Hz**"
            f" · 속도 **{prefs.get('rate', DEFAULT_RATE):+d}%** · 발음 {len(prefs.get('words', {}))}개")


MAX_PENDING = 20
CACHE_ENTRIES = 32
CACHE_FRAMES = 100  # Two seconds per phrase, under 12 MiB of cached PCM total.
CACHE_TTL = 300
PREFETCH_BYTES = 64 * 1024
CUSTOM_EMOJI_RE = re.compile(r"<a?:([A-Za-z0-9_]+):\d+>")


class _CachedAudio(discord.AudioSource):
    def __init__(self, frames):
        self._frames = iter(frames)

    def read(self):
        return next(self._frames, b"")


class _StreamingPCMAudio(discord.AudioSource):
    """Decode Edge's known MP3 stream as soon as the first packets arrive."""

    def __init__(self) -> None:
        self.frames: list[bytes] | None = []
        self._closed = threading.Event()
        self._cleanup_lock = threading.Lock()
        self._process = subprocess.Popen(
            [
                "ffmpeg", "-nostdin", "-loglevel", "error",
                "-threads", "1", "-f", "mp3", "-probesize", "32", "-analyzeduration", "1", "-i", "pipe:0",
                "-f", "s16le", "-ar", "48000", "-ac", "2", "-flush_packets", "1", "pipe:1",
            ],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def write(self, data: bytes) -> None:
        # Called off the event loop. Pipe capacity bounds pending input. Flush even
        # tiny chunks so short utterances don't sit in Python's buffered writer.
        if self._closed.is_set():
            return
        pipe = self._process.stdin
        pipe.write(data)
        pipe.flush()

    def finish_input(self) -> None:
        if not self._closed.is_set():
            self._process.stdin.close()

    def read(self) -> bytes:
        if self._closed.is_set():
            return b""
        frame = self._process.stdout.read(FRAME_BYTES)
        if not frame:
            self._process.wait()
            return b""
        frame = frame.ljust(FRAME_BYTES, b"\0")
        if self.frames is not None:
            if len(self.frames) < CACHE_FRAMES:
                self.frames.append(frame)
            else:
                self.frames = None
        return frame

    def completed_frames(self):
        if self.frames and self._process.returncode == 0:
            return tuple(self.frames)
        return ()

    def cleanup(self) -> None:
        process = getattr(self, "_process", None)
        if process is None:
            return
        with self._cleanup_lock:
            if self._closed.is_set():
                return
            self._closed.set()
        # Kill before closing either buffered pipe to wake any blocked reader
        # or writer, including when the mixer drops a layer mid-utterance.
        if process.poll() is None:
            process.kill()
        process.wait()
        try:
            process.stdin.close()
        except BrokenPipeError:
            pass
        process.stdout.close()


class TextToSpeech(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._channel_cache: dict[int, int | None] = {}
        self._user_cache: dict[int, dict[str, dict[str, object]]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        # Allow two servers to synthesize concurrently. Each server has just
        # one stream in flight, which can prepare audio during the previous tail.
        self._synthesis_semaphore = asyncio.Semaphore(2)
        self._cache_locks: dict[int, asyncio.Lock] = {}
        self._connector = None
        self._pending = Counter()
        self._phrases = OrderedDict()
        self._tasks: set[asyncio.Task] = set()
        self._guild_locks: dict[int, asyncio.Lock] = {}
        self._active_layers: dict[int, MixerLayer] = {}
        self._active_tasks: dict[int, asyncio.Task] = {}
        self._muted_cache: dict[int, set[int]] = {}
        self.slash_group = app_commands.Group(name="tts", description="채팅 TTS 설정과 재생 제어")
        self.slash_group.add_command(app_commands.Command(name="on", description="현재 채널에서 TTS 켜기", callback=self._slash_tts_on))
        self.slash_group.add_command(app_commands.Command(name="off", description="현재 채널에서 TTS 끄기", callback=self._slash_tts_off))
        self.slash_group.add_command(app_commands.Command(name="skip", description="현재 TTS 건너뛰기", callback=self._slash_tts_skip))
        self.slash_group.add_command(app_commands.Command(name="speed", description="내 TTS 속도 설정", callback=self._slash_tts_speed))
        self.slash_group.add_command(app_commands.Command(name="settings", description="내 TTS 설정 확인", callback=self._slash_tts_settings))
        self.slash_group.add_command(app_commands.Command(name="mute", description="사용자의 TTS 읽기 뮤트", callback=self._slash_tts_mute))
        self.slash_group.add_command(app_commands.Command(name="unmute", description="사용자의 TTS 읽기 뮤트 해제", callback=self._slash_tts_unmute))

        self.slash_group.add_command(app_commands.Command(name="voice", description="내 목소리와 높이 설정", callback=self._voice))
        self.slash_group.add_command(app_commands.Command(name="dictionary", description="내 발음 등록·삭제·목록", callback=self._dictionary))

    async def _change(self, guild_id, user_id, **changes):
        async with self._locks.setdefault(guild_id, asyncio.Lock()):
            users = await self._user_settings(guild_id)
            prefs = dict(users.get(str(user_id), {}))
            if "entry" in changes:
                word, reading = changes.pop("entry")
                words = dict(prefs.get("words", {}))
                if not word:
                    return "\n".join(f"{k} → {v}" for k, v in words.items()) or "등록한 발음이 없어요."
                if len(word.encode("utf-16-le")) > 40 or len(reading.encode("utf-16-le")) > 60:
                    return "단어는 20자, 발음은 30자까지 가능해요."
                if reading:
                    if word not in words and len(words) >= 20:
                        return "발음은 20개까지 등록할 수 있어요."
                    words[word] = reading
                elif words.pop(word, None) is None:
                    return "등록되지 않은 단어예요."
                prefs["words"] = list(words.items())
            prefs.update(changes)
            updated = {**users, str(user_id): prefs}
            await self.bot.storage.update(guild_id, tts_users=updated)
            self._user_cache[guild_id] = updated
            return describe_voice(prefs)

    async def _voice(self, interaction: discord.Interaction, voice: Literal["선희", "인준"],
                     pitch: app_commands.Range[int, -30, 30] = 0):
        if not interaction.guild:
            await interaction.response.send_message("서버에서 사용해 주세요.", ephemeral=True)
            return
        reply = await self._change(interaction.guild.id, interaction.user.id, voice=voice, pitch=pitch)
        await interaction.response.send_message(reply, ephemeral=True)

    @app_commands.describe(word="비우면 목록 표시", reading="단어만 입력하면 해당 발음 삭제")
    async def _dictionary(self, interaction: discord.Interaction, word: str = "", reading: str = ""):
        if not interaction.guild:
            await interaction.response.send_message("서버에서 사용해 주세요.", ephemeral=True)
            return
        reply = await self._change(interaction.guild.id, interaction.user.id, entry=(word.strip(), reading.strip()))
        await interaction.response.send_message(reply, ephemeral=True)

    @commands.command(name="tts목소리")
    @commands.guild_only()
    async def voice_command(self, ctx, voice: str, pitch: int = 0):
        if voice not in VOICES or not -30 <= pitch <= 30:
            await ctx.send("사용법: `ㅁtts목소리 선희|인준 [-30~30]`")
            return
        await ctx.send(await self._change(ctx.guild.id, ctx.author.id, voice=voice, pitch=pitch))

    @commands.command(name="tts발음")
    @commands.guild_only()
    async def dictionary_command(self, ctx, word: str, *, reading: str = ""):
        await ctx.send(await self._change(ctx.guild.id, ctx.author.id, entry=(word.strip(), reading.strip())))

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self.slash_group)
        self._connector = aiohttp.TCPConnector(ttl_dns_cache=60)

    async def _can_toggle(self, guild, member) -> bool:
        player = await self._get_music_player(guild.id)
        return not player or not player.voice or not player.voice.is_connected() or player.can_control(member)

    async def _slash_tts_on(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or interaction.channel is None:
            await interaction.response.send_message("이 명령어는 서버에서만 쓸 수 있어요.", ephemeral=True)
            return
        if not await self._can_toggle(interaction.guild, interaction.user):
            await interaction.response.send_message("봇과 같은 음성 채널에 들어가 주세요.", ephemeral=True)
            return
        self._channel_cache[interaction.guild.id] = interaction.channel.id
        await self.bot.storage.update(interaction.guild.id, tts_channel=interaction.channel.id)
        await interaction.response.send_message(f"🔊 {interaction.channel.mention} 채팅을 음성 채널에서 읽을게요.")

    async def _slash_tts_off(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("이 명령어는 서버에서만 쓸 수 있어요.", ephemeral=True)
            return
        if not await self._can_toggle(interaction.guild, interaction.user):
            await interaction.response.send_message("봇과 같은 음성 채널에 들어가 주세요.", ephemeral=True)
            return
        self._channel_cache[interaction.guild.id] = None
        await self.bot.storage.update(interaction.guild.id, tts_channel=None)
        await interaction.response.send_message("🔇 채팅 TTS를 껐어요.")

    async def _slash_tts_skip(self, interaction: discord.Interaction) -> None:
        await self._skip_tts(interaction.guild, interaction)

    async def _slash_tts_speed(self, interaction: discord.Interaction, rate: app_commands.Range[int, MIN_RATE, MAX_RATE]) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("이 명령어는 서버에서만 쓸 수 있어요.", ephemeral=True)
            return
        await self._change(interaction.guild.id, interaction.user.id, rate=rate)
        await interaction.response.send_message(f"⏩ TTS 말하기 속도를 **{rate:+d}%**로 설정했어요.", ephemeral=True)

    async def _slash_tts_settings(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("이 명령어는 서버에서만 쓸 수 있어요.", ephemeral=True)
            return
        users = await self._user_settings(interaction.guild.id)
        prefs = users.get(str(interaction.user.id), {})
        channel_id = await self._channel_id(interaction.guild.id)
        channel = interaction.guild.get_channel(channel_id) if channel_id else None
        await interaction.response.send_message(
            f"채널 TTS: {channel.mention if channel else '꺼짐'}\n{describe_voice(prefs)}",
            ephemeral=True,
        )

    async def _slash_tts_mute(self, interaction: discord.Interaction, member: discord.Member) -> None:
        await self._slash_set_muted(interaction, member, True)

    async def _slash_tts_unmute(self, interaction: discord.Interaction, member: discord.Member) -> None:
        await self._slash_set_muted(interaction, member, False)

    async def _slash_set_muted(self, interaction: discord.Interaction, member: discord.Member, muted_now: bool) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("이 명령어는 서버에서만 쓸 수 있어요.", ephemeral=True)
            return
        if not isinstance(interaction.user, discord.Member) or not interaction.user.guild_permissions.manage_guild:
            await interaction.response.send_message("❌ 이 명령어는 서버 관리 권한이 필요해요.", ephemeral=True)
            return
        muted = await self._muted_users(interaction.guild.id)
        if muted_now:
            muted.add(member.id)
            message = f"🔇 {member.display_name}님의 채팅은 TTS로 읽지 않을게요."
        else:
            muted.discard(member.id)
            message = f"🔊 {member.display_name}님의 TTS 뮤트를 해제했어요."
        await self.bot.storage.update(interaction.guild.id, tts_muted_users=sorted(muted))
        await interaction.response.send_message(message, ephemeral=True)

    async def _load_settings(self, guild_id: int) -> None:
        # One read for channel, mute list and preferences, even on a cold start.
        async with self._cache_locks.setdefault(guild_id, asyncio.Lock()):
            if guild_id in self._channel_cache and guild_id in self._user_cache and guild_id in self._muted_cache:
                return
            settings = await self.bot.storage.get(guild_id)
            users = settings.get("tts_users", {})
            self._user_cache.setdefault(guild_id, users if isinstance(users, dict) else {})
            self._channel_cache.setdefault(guild_id, settings.get("tts_channel"))
            try:
                muted = {int(uid) for uid in settings.get("tts_muted_users", [])}
            except (TypeError, ValueError):
                muted = set()
            self._muted_cache.setdefault(guild_id, muted)

    async def _muted_users(self, guild_id: int) -> set[int]:
        if guild_id not in self._muted_cache:
            await self._load_settings(guild_id)
        return self._muted_cache[guild_id]

    @staticmethod
    def _spoken_text(text: str) -> str:
        text = CUSTOM_EMOJI_RE.sub(lambda match: f" {match.group(1)} ", text)
        chars = []
        for char in text:
            if unicodedata.category(char) in {"So", "Sk"}:
                name = unicodedata.name(char, "")
                if name:
                    chars.append(f" {name.replace('_', ' ').lower()} ")
                    continue
            chars.append(char)
        return " ".join("".join(chars).split())

    async def _channel_id(self, guild_id: int) -> int | None:
        if guild_id not in self._channel_cache:
            await self._load_settings(guild_id)
        return self._channel_cache[guild_id]

    async def _user_settings(self, guild_id: int) -> dict[str, dict[str, object]]:
        if guild_id not in self._user_cache:
            await self._load_settings(guild_id)
        return self._user_cache[guild_id]

    async def _get_music_player(self, guild_id: int):
        music = self.bot.get_cog("Music")
        if not isinstance(music, Music):
            return None
        return music.players.get(guild_id)

    @commands.command(name="tts")
    @commands.guild_only()
    async def tts_toggle(self, ctx: commands.Context, action: str = "") -> None:
        if not await self._can_toggle(ctx.guild, ctx.author):
            await ctx.reply("봇과 같은 음성 채널에 들어가 주세요.", mention_author=False)
            return
        if action not in {"켜기", "끄기"}:
            await ctx.reply("사용법: `ㅁtts 켜기` 또는 `ㅁtts 끄기`", mention_author=False)
            return
        if action == "켜기":
            self._channel_cache[ctx.guild.id] = ctx.channel.id
            await self.bot.storage.update(ctx.guild.id, tts_channel=ctx.channel.id)
            await ctx.reply(f"🔊 {ctx.channel.mention} 채팅을 음성 채널에서 읽을게요.", mention_author=False)
        else:
            self._channel_cache[ctx.guild.id] = None
            await self.bot.storage.update(ctx.guild.id, tts_channel=None)
            await ctx.reply("🔇 채팅 TTS를 껐어요.", mention_author=False)

    @commands.command(name="tts스킵", aliases=["tt스킵", "ttskip"])
    @commands.guild_only()
    async def skip_tts(self, ctx: commands.Context) -> None:
        await self._skip_tts(ctx.guild, ctx)

    async def _skip_tts(self, guild: discord.Guild | None, responder) -> None:
        if guild is None:
            if isinstance(responder, discord.Interaction):
                await responder.response.send_message("이 명령어는 서버에서만 쓸 수 있어요.", ephemeral=True)
            else:
                await responder.reply("이 명령어는 서버에서만 쓸 수 있어요.", mention_author=False)
            return
        actor = responder.user if isinstance(responder, discord.Interaction) else responder.author
        player = await self._get_music_player(guild.id)
        if player and not player.can_control(actor):
            message = "봇과 같은 음성 채널에 들어가 주세요."
            if isinstance(responder, discord.Interaction):
                await responder.response.send_message(message, ephemeral=True)
            else:
                await responder.reply(message, mention_author=False)
            return
        layer = self._active_layers.get(guild.id)
        if layer:
            task = self._active_tasks.get(guild.id)
            if task and task is not asyncio.current_task():
                task.cancel()
            if player and isinstance(player.mixer, AudioMixer):
                player.mixer.remove(layer)
            self._active_layers.pop(guild.id, None)
            if isinstance(responder, discord.Interaction):
                await responder.response.send_message("⏭️ 현재 TTS를 건너뛰었어요.", ephemeral=True)
            else:
                await responder.reply("⏭️ 현재 TTS를 건너뛰었어요.", mention_author=False)
        else:
            if isinstance(responder, discord.Interaction):
                await responder.response.send_message("건너뛸 TTS가 없어요.", ephemeral=True)
            else:
                await responder.reply("건너뛸 TTS가 없어요.", mention_author=False)

    @commands.command(name="tts뮤트")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def mute_tts_user(self, ctx: commands.Context, member: discord.Member) -> None:
        muted = await self._muted_users(ctx.guild.id)
        muted.add(member.id)
        await self.bot.storage.update(ctx.guild.id, tts_muted_users=sorted(muted))
        await ctx.reply(f"🔇 {member.display_name}님의 채팅은 TTS로 읽지 않을게요.", mention_author=False)

    @commands.command(name="tts뮤트해제", aliases=["tt언뮤트"])
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def unmute_tts_user(self, ctx: commands.Context, member: discord.Member) -> None:
        muted = await self._muted_users(ctx.guild.id)
        muted.discard(member.id)
        await self.bot.storage.update(ctx.guild.id, tts_muted_users=sorted(muted))
        await ctx.reply(f"🔊 {member.display_name}님의 TTS 뮤트를 해제했어요.", mention_author=False)

    @commands.command(name="tts속도")
    @commands.guild_only()
    async def set_rate(self, ctx: commands.Context, rate: int | None = None) -> None:
        if rate is None:
            users = await self._user_settings(ctx.guild.id)
            prefs = users.get(str(ctx.author.id), {})
            current = int(prefs.get("rate", DEFAULT_RATE))
            await ctx.reply(
                f"현재 말하기 속도는 **{current:+d}%**예요. 설정 범위: {MIN_RATE:+d}%~{MAX_RATE:+d}%\n"
                "설정: `ㅁtts속도 15`",
                mention_author=False,
            )
            return
        if not MIN_RATE <= rate <= MAX_RATE:
            await ctx.reply(f"말하기 속도는 {MIN_RATE}부터 +{MAX_RATE}까지 설정할 수 있어요.", mention_author=False)
            return
        await self._change(ctx.guild.id, ctx.author.id, rate=rate)
        await ctx.reply(f"⏩ TTS 말하기 속도를 **{rate:+d}%**로 설정했어요.", mention_author=False)

    @commands.command(name="tts설정")
    @commands.guild_only()
    async def show_settings(self, ctx: commands.Context) -> None:
        users = await self._user_settings(ctx.guild.id)
        prefs = users.get(str(ctx.author.id), {})
        channel_id = await self._channel_id(ctx.guild.id)
        channel = ctx.guild.get_channel(channel_id) if channel_id else None
        await ctx.reply(
            f"채널 TTS: {channel.mention if channel else '꺼짐'}\n{describe_voice(prefs)}",
            mention_author=False,
        )

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None or message.author.bot or not message.content.strip():
            return
        if message.content.startswith(str(self.bot.command_prefix)):
            return
        try:
            channel_id = await self._channel_id(message.guild.id)
        except Exception:
            log.exception("TTS 설정을 읽지 못했어요 guild=%s", message.guild.id)
            return
        if channel_id != message.channel.id:
            return
        if message.author.id in await self._muted_users(message.guild.id):
            return

        player = await self._get_music_player(message.guild.id)
        if not player or not player.voice or not player.voice.is_connected() or not isinstance(player.mixer, AudioMixer):
            return
        member = message.guild.get_member(message.author.id)
        if not member or not member.voice or member.voice.channel != player.voice.channel:
            return

        content = message.content.strip()
        if len(content) > MAX_TEXT_LENGTH:
            content = content[:MAX_TEXT_LENGTH]
        content = content.replace("@everyone", "everyone").replace("@here", "here")
        content = self._spoken_text(content)
        guild_id = message.guild.id
        if self._pending[guild_id] >= MAX_PENDING:
            log.debug("TTS queue full guild=%s", guild_id)
            return
        task = asyncio.create_task(self._synthesize_and_play(message, player, content))
        self._pending[guild_id] += 1
        task.add_done_callback(lambda _: self._release_slot(guild_id))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    def _release_slot(self, guild_id):
        self._pending[guild_id] -= 1
        if not self._pending[guild_id]:
            del self._pending[guild_id]

    def _cached_frames(self, key):
        entry = self._phrases.get(key)
        if entry:
            self._phrases.move_to_end(key)
            return entry[1]
        return None

    def _remember(self, key, frames):
        if key in self._phrases:
            self._phrases.pop(key)[0].cancel()
        elif len(self._phrases) >= CACHE_ENTRIES:
            _, (expiry, _) = self._phrases.popitem(last=False)
            expiry.cancel()
        expiry = asyncio.get_running_loop().call_later(CACHE_TTL, self._phrases.pop, key, None)
        self._phrases[key] = (expiry, frames)

    async def _eligible(self, message, player, mixer):
        guild_id = message.guild.id
        return (player.mixer is mixer and player.can_control(message.author)
                and await self._channel_id(guild_id) == message.channel.id
                and message.author.id not in await self._muted_users(guild_id))

    async def _audio_chunks(self, communicate, previous, message, player, mixer):
        """Buffer at most one following utterance while the mixer drains."""
        pending = bytearray()
        async with self._synthesis_semaphore:
            if not await self._eligible(message, player, mixer):
                return
            async with aclosing(communicate.stream()) as stream:
                async for chunk in stream:
                    if chunk["type"] != "audio" or not chunk["data"]:
                        continue
                    data = chunk["data"]
                    if (previous and not previous.finished.is_set()
                            and len(pending) + len(data) <= PREFETCH_BYTES):
                        pending.extend(data)
                        continue
                    if pending:
                        yield bytes(pending)
                        pending.clear()
                    yield data
        # A fully prefetched message never occupies a synthesis slot while
        # waiting its turn to play.
        if pending:
            yield bytes(pending)

    async def _synthesize_and_play(self, message: discord.Message, player, text: str) -> None:
        guild_id = message.guild.id
        mixer = player.mixer
        if not isinstance(mixer, AudioMixer):
            return
        started = time.monotonic()
        source = layer = None
        try:
            # Once all input is decoded or in the pipe, let the next request
            # begin while the mixer finishes playing the current utterance.
            async with self._guild_locks.setdefault(guild_id, asyncio.Lock()):
                acquired = time.monotonic()
                if not await self._eligible(message, player, mixer):
                    return
                users = await self._user_settings(guild_id)
                prefs = users.get(str(message.author.id), {})
                voice = VOICES.get(prefs.get("voice"), DEFAULT_VOICE)
                text = pronounce(text, dict(prefs.get("words", {})))
                pitch = max(-30, min(30, int(prefs.get("pitch", 0))))
                rate = max(MIN_RATE, min(MAX_RATE, int(prefs.get("rate", DEFAULT_RATE))))
                previous = self._active_layers.get(guild_id)
                key = (guild_id, text, voice, rate, pitch)
                frames = self._cached_frames(key)
                loop = asyncio.get_running_loop()

                async def start_playback():
                    nonlocal layer
                    if previous:
                        await previous.finished.wait()
                    if not await self._eligible(message, player, mixer):
                        return False
                    layer = mixer.add(source, loop, speech=True)
                    self._active_layers[guild_id] = layer
                    self._active_tasks[guild_id] = asyncio.current_task()
                    if not player.voice.is_playing() and not player.voice.is_paused():
                        player.voice.play(mixer)
                    return True

                if frames:
                    source = _CachedAudio(frames)
                    if not await start_playback():
                        return
                else:
                    communicate = edge_tts.Communicate(
                        text, voice, rate=f"{rate:+d}%", pitch=f"{pitch:+d}Hz",
                        max_retries=1, retry_delay=0.2, connector=self._connector,
                    )
                    chunks = self._audio_chunks(communicate, previous, message, player, mixer)
                    async with aclosing(chunks):
                        async for data in chunks:
                            if layer is None:
                                source = _StreamingPCMAudio()
                                # Prime the decoder while the prior layer drains.
                                # Keep this write small until a reader is attached.
                                if previous and not previous.finished.is_set():
                                    await asyncio.to_thread(source.write, data[:1152])
                                    data = data[1152:]
                                if not await start_playback():
                                    return
                            if data:
                                await asyncio.to_thread(source.write, data)
                    if layer is None:
                        return
                    await asyncio.to_thread(source.finish_input)
            await layer.finished.wait()
            if not frames and layer.exhausted.is_set():
                decoded = source.completed_frames()
                if decoded and len(decoded) == layer.played_frames:
                    self._remember(key, decoded)
            if layer.first_mix is not None:
                log.debug("TTS guild=%s cache=%s queue_ms=%.1f first_mix_ms=%.1f",
                          guild_id, bool(frames), (acquired - started) * 1000,
                          (layer.first_mix - started) * 1000)
        except Exception as exc:
            log.warning("TTS 생성 또는 재생 실패 guild=%s error=%s", guild_id, type(exc).__name__,
                        exc_info=log.isEnabledFor(logging.DEBUG))
        finally:
            if layer is not None:
                mixer.remove(layer)
            elif source is not None:
                source.cleanup()
            if self._active_layers.get(guild_id) is layer:
                self._active_layers.pop(guild_id, None)
            if self._active_tasks.get(guild_id) is asyncio.current_task():
                self._active_tasks.pop(guild_id, None)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.slash_group.name)
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        for expiry, _ in self._phrases.values():
            expiry.cancel()
        self._phrases.clear()
        if self._connector is not None:
            await self._connector.close()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TextToSpeech(bot))
