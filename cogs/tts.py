"""Edge TTS layered over the guild's shared music audio mixer."""

from __future__ import annotations

import asyncio
import logging
import queue
import threading
import re
import unicodedata

import discord
import edge_tts
from discord import app_commands
from discord.ext import commands

from cogs.audio_mixer import AudioMixer, MixerLayer
from cogs.music import Music

log = logging.getLogger(__name__)
MAX_TEXT_LENGTH = 280
DEFAULT_RATE = 25
MIN_RATE = -50
MAX_RATE = 100
DEFAULT_VOICE = "ko-KR-SunHiNeural"
DEFAULT_VOICE_LABEL = "선희"
CUSTOM_EMOJI_RE = re.compile(r"<a?:([A-Za-z0-9_]+):\d+>")
MAX_QUEUED_TTS_CHUNKS = 8


class _StreamingPCMAudio(discord.FFmpegPCMAudio):
    """Decode incrementally supplied MP3 bytes from FFmpeg's stdin pipe."""

    def __init__(self) -> None:
        # Bound compressed audio held in memory if Edge TTS outpaces FFmpeg.
        self._chunks: queue.Queue[bytes | None] = queue.Queue(maxsize=MAX_QUEUED_TTS_CHUNKS)
        self._input = _QueuedMP3Input(self._chunks)
        self._input_finished = threading.Event()
        self._cleanup_lock = threading.Lock()
        self._cleaned = False
        super().__init__(self._input, before_options="-nostdin -loglevel error", pipe=True)
        if self._process.stdin is None:
            self.cleanup()
            raise RuntimeError("FFmpeg 입력 파이프를 열지 못했어요.")

    def write(self, data: bytes) -> None:
        # Called off the event loop; timed puts let cleanup interrupt a blocked
        # producer instead of leaving a thread behind after cancellation.
        while not self._input_finished.is_set():
            try:
                self._chunks.put(data, timeout=0.1)
                return
            except queue.Full:
                continue

    def finish_input(self) -> None:
        if self._input_finished.is_set():
            return
        self._input_finished.set()
        # Preserve queued audio on normal completion, then close FFmpeg stdin.
        self._chunks.put(None)

    def _abort_input(self) -> None:
        self._input_finished.set()
        # On cancellation/error, discard pending audio and wake the reader.
        while True:
            try:
                self._chunks.get_nowait()
            except queue.Empty:
                break
        try:
            self._chunks.put_nowait(None)
        except queue.Full:
            pass

    def cleanup(self) -> None:
        with self._cleanup_lock:
            if self._cleaned:
                return
            self._cleaned = True
            self._abort_input()
            super().cleanup()


class _QueuedMP3Input:
    """File-like input consumed by discord.py's FFmpeg stdin writer thread."""

    def __init__(self, chunks: queue.Queue[bytes | None]) -> None:
        self._chunks = chunks

    def read(self, _size: int = -1) -> bytes:
        chunk = self._chunks.get()
        return chunk or b""


class TextToSpeech(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self._channel_cache: dict[int, int | None] = {}
        self._user_cache: dict[int, dict[str, dict[str, object]]] = {}
        self._locks: dict[int, asyncio.Lock] = {}
        # Avoid overwhelming the TTS endpoint across guilds.
        # The Render free instance has a 512 MB memory limit.
        self._synthesis_semaphore = asyncio.Semaphore(1)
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

    async def cog_load(self) -> None:
        self.bot.tree.add_command(self.slash_group)

    async def _slash_tts_on(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None or interaction.channel is None:
            await interaction.response.send_message("이 명령어는 서버에서만 쓸 수 있어요.", ephemeral=True)
            return
        self._channel_cache[interaction.guild.id] = interaction.channel.id
        await self.bot.storage.update(interaction.guild.id, tts_channel=interaction.channel.id)
        await interaction.response.send_message(f"🔊 {interaction.channel.mention} 채팅을 음성 채널에서 읽을게요.")

    async def _slash_tts_off(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("이 명령어는 서버에서만 쓸 수 있어요.", ephemeral=True)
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
        users = await self._user_settings(interaction.guild.id)
        lock = self._locks.setdefault(interaction.guild.id, asyncio.Lock())
        async with lock:
            prefs = dict(users.get(str(interaction.user.id), {}))
            prefs["rate"] = rate
            users[str(interaction.user.id)] = prefs
            await self.bot.storage.update(interaction.guild.id, tts_users=users)
        await interaction.response.send_message(f"⏩ TTS 말하기 속도를 **{rate:+d}%**로 설정했어요.", ephemeral=True)

    async def _slash_tts_settings(self, interaction: discord.Interaction) -> None:
        if interaction.guild is None:
            await interaction.response.send_message("이 명령어는 서버에서만 쓸 수 있어요.", ephemeral=True)
            return
        users = await self._user_settings(interaction.guild.id)
        prefs = users.get(str(interaction.user.id), {})
        rate = int(prefs.get("rate", DEFAULT_RATE))
        channel_id = await self._channel_id(interaction.guild.id)
        channel = interaction.guild.get_channel(channel_id) if channel_id else None
        await interaction.response.send_message(
            f"채널 TTS: {channel.mention if channel else '꺼짐'}\n목소리: 기본 · 속도 **{rate:+d}%**",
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

    async def _muted_users(self, guild_id: int) -> set[int]:
        if guild_id not in self._muted_cache:
            settings = await self.bot.storage.get(guild_id)
            raw = settings.get("tts_muted_users", [])
            try:
                self._muted_cache[guild_id] = {int(user_id) for user_id in raw}
            except (TypeError, ValueError):
                self._muted_cache[guild_id] = set()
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
            settings = await self.bot.storage.get(guild_id)
            self._channel_cache[guild_id] = settings.get("tts_channel")
        return self._channel_cache[guild_id]

    async def _user_settings(self, guild_id: int) -> dict[str, dict[str, object]]:
        if guild_id not in self._user_cache:
            settings = await self.bot.storage.get(guild_id)
            raw = settings.get("tts_users", {})
            self._user_cache[guild_id] = raw if isinstance(raw, dict) else {}
        return self._user_cache[guild_id]

    async def _get_music_player(self, guild_id: int):
        music = self.bot.get_cog("Music")
        if not isinstance(music, Music):
            return None
        return music.players.get(guild_id)

    @commands.command(name="tts")
    @commands.guild_only()
    async def tts_toggle(self, ctx: commands.Context, action: str = "") -> None:
        if action not in {"켜기", "끄기"}:
            await ctx.reply("사용법: `ㅍtts 켜기` 또는 `ㅍtts 끄기`", mention_author=False)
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
        layer = self._active_layers.get(guild.id)
        if layer:
            task = self._active_tasks.get(guild.id)
            if task and task is not asyncio.current_task():
                task.cancel()
            player = await self._get_music_player(guild.id)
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
                "설정: `ㅍtts속도 15`",
                mention_author=False,
            )
            return
        if not MIN_RATE <= rate <= MAX_RATE:
            await ctx.reply(f"말하기 속도는 {MIN_RATE}부터 +{MAX_RATE}까지 설정할 수 있어요.", mention_author=False)
            return
        users = await self._user_settings(ctx.guild.id)
        lock = self._locks.setdefault(ctx.guild.id, asyncio.Lock())
        async with lock:
            prefs = dict(users.get(str(ctx.author.id), {}))
            prefs["rate"] = rate
            users[str(ctx.author.id)] = prefs
            await self.bot.storage.update(ctx.guild.id, tts_users=users)
        await ctx.reply(f"⏩ TTS 말하기 속도를 **{rate:+d}%**로 설정했어요.", mention_author=False)

    @commands.command(name="tts설정")
    @commands.guild_only()
    async def show_settings(self, ctx: commands.Context) -> None:
        users = await self._user_settings(ctx.guild.id)
        prefs = users.get(str(ctx.author.id), {})
        rate = int(prefs.get("rate", DEFAULT_RATE))
        channel_id = await self._channel_id(ctx.guild.id)
        channel = ctx.guild.get_channel(channel_id) if channel_id else None
        await ctx.reply(
            f"채널 TTS: {channel.mention if channel else '꺼짐'}\n목소리: 기본 · 속도 **{rate:+d}%**",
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
        task = asyncio.create_task(self._synthesize_and_play(message, player, content))
        self._tasks.add(task)
        task.add_done_callback(self._tasks.discard)

    async def _synthesize_and_play(self, message: discord.Message, player, text: str) -> None:
        guild_id = message.guild.id
        try:
            users = await self._user_settings(message.guild.id)
            voice = DEFAULT_VOICE
            prefs = users.get(str(message.author.id), {})
            rate_value = max(MIN_RATE, min(MAX_RATE, int(prefs.get("rate", DEFAULT_RATE))))
            if not player.voice or not player.voice.is_connected() or not isinstance(player.mixer, AudioMixer):
                return
            loop = asyncio.get_running_loop()
            source = None
            total_bytes = 0
            guild_lock = self._guild_locks.setdefault(message.guild.id, asyncio.Lock())
            async with guild_lock:
                self._active_tasks[guild_id] = asyncio.current_task()
                async with self._synthesis_semaphore:
                    communicate = edge_tts.Communicate(
                        text,
                        voice,
                        rate=f"{rate_value:+d}%",
                        max_retries=1,
                        retry_delay=0.2,
                    )
                    async for chunk in communicate.stream():
                        if chunk["type"] != "audio":
                            continue
                        if source is None:
                            source = _StreamingPCMAudio()
                            layer = player.mixer.add(source, loop)
                            self._active_layers[message.guild.id] = layer
                            if not player.voice.is_playing() and not player.voice.is_paused():
                                player.voice.play(player.mixer)
                        await asyncio.to_thread(source.write, chunk["data"])
                        total_bytes += len(chunk["data"])
                if source is None:
                    log.warning("Edge TTS가 오디오를 반환하지 않았어요 guild=%s", message.guild.id)
                    return
                await asyncio.to_thread(source.finish_input)
                await layer.finished.wait()
                if self._active_layers.get(message.guild.id) is layer:
                    self._active_layers.pop(message.guild.id, None)
            log.info(
                "Edge TTS 스트리밍 완료 guild=%s user=%s bytes=%d voice_playing=%s",
                message.guild.id,
                message.author.id,
                total_bytes,
                player.voice.is_playing(),
            )
        except asyncio.CancelledError:
            if "source" in locals() and source is not None:
                source.cleanup()
            raise
        except Exception as exc:
            if "source" in locals() and source is not None:
                source.cleanup()
            # Avoid a traceback for every transient websocket close while
            # retaining the failure type and configured voice for diagnosis.
            log.warning(
                "Edge TTS 생성/믹서 입력 실패 guild=%s user=%s voice=%s error=%s detail=%s",
                message.guild.id,
                message.author.id,
                voice if "voice" in locals() else "unknown",
                type(exc).__name__,
                str(exc),
                exc_info=log.isEnabledFor(logging.DEBUG),
            )
        finally:
            layer = locals().get("layer")
            if layer is not None and isinstance(player.mixer, AudioMixer):
                player.mixer.remove(layer)
            if self._active_layers.get(guild_id) is locals().get("layer"):
                self._active_layers.pop(guild_id, None)
            if self._active_tasks.get(guild_id) is asyncio.current_task():
                self._active_tasks.pop(guild_id, None)

    async def cog_unload(self) -> None:
        self.bot.tree.remove_command(self.slash_group.name, type=self.slash_group.type)
        for task in self._tasks:
            task.cancel()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(TextToSpeech(bot))
