"""서버별 SoundCloud 직접 재생."""

from __future__ import annotations

import asyncio
import logging
import os
import re
import shlex
import time
from collections import deque
from dataclasses import dataclass
from urllib.parse import urlparse

import discord
import yt_dlp
from yt_dlp.networking.impersonate import ImpersonateTarget
from discord.ext import commands
from utils.command_embed import delete_command, set_command_footer
from cogs.audio_mixer import AudioMixer, MixerLayer

log = logging.getLogger(__name__)
MAX_QUEUE = 50
SEARCH_RESULTS = 5


def _soundcloud_impersonate_target() -> ImpersonateTarget | None:
    """Choose the newest Chrome fingerprint supported by the installed curl-cffi."""
    with yt_dlp.YoutubeDL({"quiet": True, "no_warnings": True}) as ydl:
        available = ydl._get_available_impersonate_targets()
    chrome_targets = [
        target
        for target, _handler in available
        if target.client == "chrome" and target.os in ("windows", "macos") and target.version
    ]
    if not chrome_targets:
        return None
    return max(chrome_targets, key=lambda target: float(target.version))


SOUNDCLOUD_IMPERSONATE = _soundcloud_impersonate_target()
YDL_OPTIONS = {
    "quiet": True,
    "no_warnings": True,
    "extract_flat": "in_playlist",
    "skip_download": True,
    **({"impersonate": SOUNDCLOUD_IMPERSONATE} if SOUNDCLOUD_IMPERSONATE else {}),
}


@dataclass
class Track:
    title: str
    webpage_url: str
    duration: int | None
    requester: str
    direct_audio: bool = False


@dataclass
class GuildPlayer:
    guild_id: int
    text_channel: discord.abc.Messageable
    queue: deque[Track]
    voice: discord.VoiceClient | None = None
    current: Track | None = None
    repeat: str = "off"
    speed: float = 1.0
    task: asyncio.Task | None = None
    done: asyncio.Event | None = None
    skipped: bool = False
    playback_error: str | None = None
    restart_requested: bool = False
    seek_position: float = 0.0
    started_at: float | None = None
    elapsed_before_pause: float = 0.0
    mixer: AudioMixer | None = None
    current_layer: MixerLayer | None = None


def _format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "길이 알 수 없음"
    return f"{seconds // 60}:{seconds % 60:02d}"


def _soundcloud_entries(query: str) -> list[dict]:
    with yt_dlp.YoutubeDL(YDL_OPTIONS) as ydl:
        _seed_soundcloud_client_id(ydl)
        result = ydl.extract_info(query, download=False)
    if not result:
        return []
    if result.get("entries") is not None:
        return [entry for entry in result["entries"] if entry][:MAX_QUEUE]
    return [result]


def _seed_soundcloud_client_id(ydl: yt_dlp.YoutubeDL) -> None:
    """Seed yt-dlp's SoundCloud cache to avoid fetching the WAF-blocked homepage."""
    client_id = os.getenv("SOUNDCLOUD_CLIENT_ID", "").strip()
    if client_id and re.fullmatch(r"[0-9a-zA-Z]{32}", client_id):
        ydl.cache.store("soundcloud", "client_id", client_id)


def _has_soundcloud_client_id() -> bool:
    return bool(re.fullmatch(r"[0-9a-zA-Z]{32}", os.getenv("SOUNDCLOUD_CLIENT_ID", "").strip()))


class _FFmpegLogSink:
    """Forward FFmpeg warnings without leaking signed stream URLs into logs."""

    def __init__(self) -> None:
        self._buffer = bytearray()

    def write(self, chunk: bytes) -> int:
        self._buffer.extend(chunk)
        while b"\n" in self._buffer:
            line, _, remainder = self._buffer.partition(b"\n")
            self._buffer = bytearray(remainder)
            self._log_line(line)
        return len(chunk)

    def _log_line(self, line: bytes) -> None:
        message = line.decode("utf-8", errors="replace").strip()
        if message:
            message = re.sub(r"https?://\S+", "<stream-url>", message)
            log.warning("FFmpeg: %s", message[:500])


class _AudioFrameProbe(discord.AudioSource):
    """Count PCM audio frames without retaining or logging audio data."""

    def __init__(self, source: discord.AudioSource) -> None:
        self.source = source
        self.frames = 0
        self.nonempty_frames = 0

    def read(self) -> bytes:
        frame = self.source.read()
        if frame:
            self.frames += 1
            self.nonempty_frames += 1
        return frame

    def is_opus(self) -> bool:
        return self.source.is_opus()

    def cleanup(self) -> None:
        self.source.cleanup()


def _track_from_info(info: dict, requester: str) -> Track | None:
    url = info.get("webpage_url") or info.get("original_url") or info.get("url")
    if not url:
        return None
    return Track(
        title=info.get("title") or "제목 없음",
        webpage_url=url,
        duration=int(info["duration"]) if info.get("duration") else None,
        requester=requester,
    )


def _extract_stream(url: str) -> dict:
    with yt_dlp.YoutubeDL({
        "quiet": True,
        "no_warnings": True,
        "skip_download": True,
        "format": "bestaudio/best",
        **({"impersonate": SOUNDCLOUD_IMPERSONATE} if SOUNDCLOUD_IMPERSONATE else {}),
    }) as ydl:
        _seed_soundcloud_client_id(ydl)
        info = ydl.extract_info(url, download=False)
    if info and info.get("entries"):
        info = next((entry for entry in info["entries"] if entry), None)
    if not info or not info.get("url"):
        raise RuntimeError("SoundCloud 오디오 주소를 찾지 못했어요.")
    return info


class SearchSelect(discord.ui.Select):
    def __init__(self, cog: "Music", player: GuildPlayer, requester: discord.Member, results: list[Track]):
        self.cog = cog
        self.player = player
        self.requester = requester
        self.results = results
        options = [
            discord.SelectOption(
                label=track.title[:100],
                description=f"{_format_duration(track.duration)} · SoundCloud"[:100],
                value=str(index),
            )
            for index, track in enumerate(results)
        ]
        super().__init__(placeholder="재생할 곡을 선택하세요", options=options)

    async def callback(self, interaction: discord.Interaction) -> None:
        if interaction.user.id != self.requester.id:
            await interaction.response.send_message("검색한 사람만 곡을 선택할 수 있어요.", ephemeral=True)
            return
        track = self.results[int(self.values[0])]
        track.requester = self.requester.display_name
        try:
            await self.cog._enqueue(self.player, track)
        except commands.CommandError as exc:
            await interaction.response.send_message(str(exc), ephemeral=True)
            return
        await interaction.response.edit_message(content=f"✅ **{track.title}** 을(를) 재생 목록에 추가했어요.", view=None)


class SearchView(discord.ui.View):
    def __init__(self, cog: "Music", player: GuildPlayer, requester: discord.Member, results: list[Track]):
        super().__init__(timeout=60)
        self.add_item(SearchSelect(cog, player, requester, results))

    async def on_timeout(self) -> None:
        for item in self.children:
            item.disabled = True


class Music(commands.Cog):
    def __init__(self, bot: commands.Bot) -> None:
        self.bot = bot
        self.players: dict[int, GuildPlayer] = {}

    def _player(self, ctx: commands.Context) -> GuildPlayer:
        player = self.players.get(ctx.guild.id)
        if player is None:
            player = GuildPlayer(ctx.guild.id, ctx.channel, deque())
            self.players[ctx.guild.id] = player
        else:
            player.text_channel = ctx.channel
        return player

    async def _ensure_voice(self, ctx: commands.Context, player: GuildPlayer) -> bool:
        if not isinstance(ctx.author, discord.Member) or not ctx.author.voice or not ctx.author.voice.channel:
            await ctx.reply("먼저 음성 채널에 들어가 주세요.", mention_author=False)
            return False
        target = ctx.author.voice.channel
        previous_voice = player.voice
        try:
            voice = ctx.voice_client
            if voice and voice.is_connected():
                if voice.channel != target:
                    await voice.move_to(target)
            else:
                voice = await target.connect()
        except (discord.ClientException, asyncio.TimeoutError):
            log.exception("Discord 음성 연결 실패 guild=%s channel=%s", ctx.guild.id, target.id)
            await ctx.reply("음성 채널에 연결하지 못했어요. 봇의 음성 권한을 확인하고 다시 시도해 주세요.", mention_author=False)
            return False
        player.voice = voice
        if player.mixer is None or previous_voice is not voice:
            if player.mixer:
                player.mixer.cleanup()
            player.mixer = AudioMixer()
            voice.play(player.mixer)
        elif not voice.is_playing() and not voice.is_paused():
            voice.play(player.mixer)
        log.info(
            "Discord 음성 연결 완료 guild=%s channel=%s",
            ctx.guild.id,
            target.id,
        )
        return True

    async def _enqueue(self, player: GuildPlayer, track: Track) -> None:
        if len(player.queue) >= MAX_QUEUE:
            raise commands.CommandError(f"재생 목록은 최대 {MAX_QUEUE}곡까지 추가할 수 있어요.")
        player.queue.append(track)
        if player.task is None or player.task.done():
            player.task = asyncio.create_task(self._play_loop(player))

    async def _play_loop(self, player: GuildPlayer) -> None:
        while player.queue and player.voice and player.voice.is_connected():
            track = player.queue.popleft()
            player.current = track
            player.skipped = False
            player.restart_requested = False
            player.playback_error = None
            start_position = player.seek_position
            player.seek_position = 0
            player.elapsed_before_pause = 0
            player.done = asyncio.Event()
            try:
                info = {"url": track.webpage_url, "http_headers": {}} if track.direct_audio else await asyncio.to_thread(_extract_stream, track.webpage_url)
                stream_host = urlparse(info["url"]).hostname or "unknown"
                log.info(
                    "음원 스트림 추출 완료 guild=%s title=%r host=%s protocol=%s ext=%s",
                    player.guild_id,
                    track.title,
                    stream_host,
                    info.get("protocol", "unknown"),
                    info.get("ext", "unknown"),
                )
                headers = info.get("http_headers") or {}
                header_text = "".join(f"{key}: {value}\r\n" for key, value in headers.items())
                before_options = "-nostdin -loglevel warning -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
                if start_position > 0:
                    before_options += f" -ss {start_position:.2f}"
                if header_text:
                    before_options += f" -headers {shlex.quote(header_text)}"
                audio_filters = ["volume=0.7"]
                if player.speed != 1.0:
                    audio_filters.append(f"atempo={player.speed:g}")
                audio_options = f"-vn -filter:a {','.join(audio_filters)}"
                ffmpeg_source = discord.FFmpegPCMAudio(
                    info["url"],
                    before_options=before_options,
                    options=audio_options,
                    stderr=_FFmpegLogSink(),
                )
                if player.mixer is None:
                    raise RuntimeError("오디오 믹서가 준비되지 않았어요.")
                source = _AudioFrameProbe(ffmpeg_source)
                loop = asyncio.get_running_loop()
                player.current_layer = player.mixer.add(source, loop)
                done = player.current_layer.finished
                player.done = done
                player.started_at = time.monotonic()
                log.info(
                    "Discord 음성 재생 시작 guild=%s title=%r channel=%s",
                    player.guild_id,
                    track.title,
                    getattr(player.voice.channel, "id", "unknown"),
                )
                await player.text_channel.send(
                    f"🎵 재생 중: **{track.title}** · {_format_duration(track.duration)} · {track.requester}"
                )
                while not done.is_set():
                    try:
                        await asyncio.wait_for(done.wait(), timeout=10)
                    except asyncio.TimeoutError:
                        voice = player.voice
                        log.info(
                            "Discord 음성 재생 상태 guild=%s title=%r audio_frames=%d "
                            "nonempty_frames=%d connected=%s playing=%s paused=%s",
                            player.guild_id,
                            track.title,
                            source.frames,
                            source.nonempty_frames,
                            bool(voice and voice.is_connected()),
                            bool(voice and voice.is_playing()),
                            bool(voice and voice.is_paused()),
                        )
                if source.frames == 0 and not player.skipped and not player.restart_requested:
                    raise RuntimeError("오디오 스트림에서 프레임을 받지 못했어요.")
                if player.playback_error:
                    raise RuntimeError(player.playback_error)
            except asyncio.CancelledError:
                raise
            except yt_dlp.utils.DownloadError as exc:
                log.warning(
                    "SoundCloud 직접 재생 실패 guild=%s client_id_configured=%s: %s",
                    player.guild_id,
                    _has_soundcloud_client_id(),
                    exc,
                )
                if "This video is DRM protected" in str(exc):
                    message = (
                        f"⛔ **{track.title}**은(는) SoundCloud에서 DRM 보호 중이라 재생할 수 없어요. "
                        "검색 결과에서 다른 곡을 선택해 주세요."
                    )
                else:
                    message = (
                        f"⚠️ **{track.title}**의 SoundCloud 정보를 가져오지 못했어요. "
                        "client ID가 거부됐거나 SoundCloud가 서버 요청을 차단했을 수 있어요. "
                        "운영자는 SOUNDCLOUD_CLIENT_ID를 최신 값으로 확인해 주세요."
                    )
                try:
                    await player.text_channel.send(message)
                except discord.HTTPException:
                    pass
            except Exception:
                log.exception("SoundCloud 직접 재생 실패 guild=%s", player.guild_id)
                try:
                    await player.text_channel.send(
                        f"⚠️ **{track.title}** 재생에 실패해 다음 곡으로 넘어갈게요. "
                        "SoundCloud에서 재생할 수 없는 트랙일 수 있어요."
                    )
                except discord.HTTPException:
                    pass
            else:
                if player.restart_requested:
                    player.queue.appendleft(track)
                elif not player.skipped:
                    if player.repeat == "track":
                        player.queue.appendleft(track)
                    elif player.repeat == "queue":
                        player.queue.append(track)
            finally:
                if player.current_layer and player.mixer:
                    player.mixer.remove(player.current_layer)
                    player.current_layer = None
                player.current = None
                player.done = None
                player.started_at = None
                player.playback_error = None
                if player.restart_requested:
                    player.restart_requested = False
                    player.seek_position = start_position + player.elapsed_before_pause
                    player.elapsed_before_pause = 0
        if not player.queue:
            player.current = None

    @commands.command(name="입장", aliases=["참가", "join"])
    @commands.guild_only()
    async def join(self, ctx: commands.Context):
        player = self._player(ctx)
        if await self._ensure_voice(ctx, player):
            await ctx.reply(f"🔊 {player.voice.channel.mention}에 입장했어요.", mention_author=False)

    @commands.command(name="재생", aliases=["play"])
    @commands.guild_only()
    async def play(self, ctx: commands.Context, *, query: str = ""):
        log.info(
            "음악 재생 명령 수신 guild=%s user=%s query=%r",
            ctx.guild.id if ctx.guild else "unknown",
            ctx.author.id,
            query[:160],
        )
        if not isinstance(ctx.author, discord.Member) or not ctx.author.voice:
            await ctx.reply("먼저 음성 채널에 들어가 주세요.", mention_author=False)
            return
        audio_attachment = next((attachment for attachment in ctx.message.attachments
                                 if (attachment.content_type or "").startswith("audio/")
                                 or (attachment.filename.rsplit(".", 1)[-1].lower() in {"mp3", "m4a", "aac", "ogg", "oga", "opus", "wav", "flac", "wma"})), None)
        if audio_attachment:
            player = self._player(ctx)
            if not await self._ensure_voice(ctx, player):
                return
            try:
                await self._enqueue(player, Track(
                    title=audio_attachment.filename,
                    webpage_url=audio_attachment.url,
                    duration=None,
                    requester=ctx.author.display_name,
                    direct_audio=True,
                ))
            except commands.CommandError as exc:
                await ctx.reply(str(exc), mention_author=False)
                return
            await ctx.reply(f"✅ **{audio_attachment.filename}**을(를) 재생 목록에 추가했어요.", mention_author=False)
            return
        if not query.strip():
            await ctx.reply("검색어, SoundCloud 링크 또는 음악 파일을 첨부해 주세요.", mention_author=False)
            return
        if query.startswith(("http://", "https://")):
            host = (urlparse(query).hostname or "").lower()
            if host != "soundcloud.com" and not host.endswith(".soundcloud.com"):
                await ctx.reply("현재는 SoundCloud 링크만 지원해요.", mention_author=False)
                return
            search = query
        else:
            search = f"scsearch{SEARCH_RESULTS}:{query}"

        player = self._player(ctx)
        if not await self._ensure_voice(ctx, player):
            return
        try:
            entries = await asyncio.to_thread(_soundcloud_entries, search)
            results = [track for info in entries if (track := _track_from_info(info, ctx.author.display_name))]
        except yt_dlp.utils.DownloadError as exc:
            # SoundCloud may reject datacenter IPs before search starts. Keep
            # yt-dlp's full traceback out of routine logs; it includes a long
            # networking stack and does not help recover from a 403.
            log.warning("SoundCloud 검색 실패 guild=%s: %s", ctx.guild.id, exc)
            if not _has_soundcloud_client_id():
                message = "SoundCloud 검색이 서버에서 차단됐어요. 운영자가 SOUNDCLOUD_CLIENT_ID를 설정해야 해요."
            else:
                message = "SoundCloud가 검색 요청을 거부했어요. 잠시 후 다시 시도해 주세요."
            await ctx.reply(message, mention_author=False)
            return
        except Exception:
            log.exception("SoundCloud 처리 실패 guild=%s", ctx.guild.id)
            await ctx.reply("SoundCloud에서 곡을 찾지 못했어요. 검색어나 링크를 확인해 주세요.", mention_author=False)
            return
        if not results:
            await ctx.reply("검색 결과가 없어요. 다른 검색어나 SoundCloud 링크로 시도해 주세요.", mention_author=False)
            return
        if query.startswith(("http://", "https://")):
            available_slots = MAX_QUEUE - len(player.queue)
            if available_slots <= 0:
                await ctx.reply(f"재생 목록은 최대 {MAX_QUEUE}곡까지 추가할 수 있어요.", mention_author=False)
                return
            added = results[:available_slots]
            for track in added:
                await self._enqueue(player, track)
            if len(added) == 1:
                message = f"✅ **{added[0].title}** 을(를) 재생 목록에 추가했어요."
            else:
                message = f"✅ SoundCloud 목록에서 {len(added)}곡을 재생 목록에 추가했어요."
            await ctx.reply(message, mention_author=False)
            return
        await ctx.reply("검색 결과에서 곡을 골라 주세요.", view=SearchView(self, player, ctx.author, results[:SEARCH_RESULTS]), mention_author=False)

    @commands.command(name="일시정지", aliases=["pause"])
    @commands.guild_only()
    async def pause(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if player and player.voice and player.current and player.voice.is_playing():
            if player.started_at is not None:
                player.elapsed_before_pause += time.monotonic() - player.started_at
                player.started_at = None
            player.voice.pause()
            await ctx.reply("⏸️ 일시정지했어요.", mention_author=False)
        else:
            await ctx.reply("재생 중인 곡이 없어요.", mention_author=False)

    @commands.command(name="계속", aliases=["resume", "재개"])
    @commands.guild_only()
    async def resume(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if player and player.voice and player.voice.is_paused():
            player.started_at = time.monotonic()
            player.voice.resume()
            await ctx.reply("▶️ 재생을 이어갈게요.", mention_author=False)
        else:
            await ctx.reply("일시정지된 곡이 없어요.", mention_author=False)

    @commands.command(name="배속", aliases=["speed"])
    @commands.guild_only()
    async def speed(self, ctx: commands.Context, rate: float):
        if not 0.5 <= rate <= 2.0:
            await ctx.reply("배속은 0.5부터 2.0까지 설정할 수 있어요.", mention_author=False)
            return
        player = self.players.get(ctx.guild.id)
        if not player or not player.current or not player.voice or not player.voice.is_playing():
            await ctx.reply("재생 중인 곡이 없어요.", mention_author=False)
            return
        if player.started_at is not None:
            player.elapsed_before_pause += time.monotonic() - player.started_at
        player.started_at = None
        player.speed = rate
        player.restart_requested = True
        if player.current_layer and player.mixer:
            player.mixer.remove(player.current_layer)
        await ctx.reply(f"⏩ 배속을 {rate:g}배로 설정했어요.", mention_author=False)

    @commands.command(name="스킵", aliases=["skip"])
    @commands.guild_only()
    async def skip(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if player and player.current and player.voice:
            player.skipped = True
            player.restart_requested = False
            player.seek_position = 0
            if player.current_layer and player.mixer:
                player.mixer.remove(player.current_layer)
            await ctx.reply("⏭️ 다음 곡으로 넘어갈게요.", mention_author=False)
        else:
            await ctx.reply("스킵할 곡이 없어요.", mention_author=False)

    @commands.command(name="반복", aliases=["repeat"])
    @commands.guild_only()
    async def repeat(self, ctx: commands.Context, mode: str = "목록"):
        modes = {"끄기": "off", "곡": "track", "목록": "queue", "off": "off", "track": "track", "queue": "queue"}
        player = self.players.get(ctx.guild.id)
        if not player:
            await ctx.reply("음악 재생 목록이 없어요.", mention_author=False)
            return
        if mode.lower() not in modes:
            await ctx.reply("사용법: `ㅍ반복 끄기|곡|목록`", mention_author=False)
            return
        player.repeat = modes[mode.lower()]
        label = {"off": "끔", "track": "곡 반복", "queue": "목록 반복"}[player.repeat]
        await ctx.reply(f"🔁 반복 모드: **{label}**", mention_author=False)

    @commands.command(name="목록", aliases=["queue", "재생목록"])
    @commands.guild_only()
    async def queue(self, ctx: commands.Context):
        player = self.players.get(ctx.guild.id)
        if not player or (not player.current and not player.queue):
            await ctx.reply("재생 목록이 비어 있어요.", mention_author=False)
            return
        lines = []
        if player.current:
            lines.append(f"▶️ **지금 재생 중** · {player.current.title} ({_format_duration(player.current.duration)}) · {player.speed:g}배")
        for index, track in enumerate(list(player.queue)[:15], start=1):
            lines.append(f"{index}. {track.title} ({_format_duration(track.duration)}) · {track.requester}")
        remaining = len(player.queue) - 15
        if remaining > 0:
            lines.append(f"외 {remaining}곡")
        embed = discord.Embed(title="🎶 재생 목록", description="\n".join(lines), color=self.bot.embed_color)
        set_command_footer(embed, ctx.author)
        await ctx.send(embed=embed)
        await delete_command(ctx)

    @commands.command(name="퇴장", aliases=["stop"])
    @commands.guild_only()
    async def leave(self, ctx: commands.Context):
        player = self.players.pop(ctx.guild.id, None)
        if player:
            player.queue.clear()
            if player.task and not player.task.done():
                player.task.cancel()
            if player.mixer:
                player.mixer.cleanup()
        if not ctx.voice_client:
            await ctx.reply("음성 채널에 참가해 있지 않아요.", mention_author=False)
            return
        await ctx.voice_client.disconnect(force=True)
        await ctx.reply("👋 음성 채널에서 나왔어요.", mention_author=False)

    async def cog_unload(self) -> None:
        for player in self.players.values():
            if player.task and not player.task.done():
                player.task.cancel()
            if player.mixer:
                player.mixer.cleanup()


async def setup(bot: commands.Bot) -> None:
    await bot.add_cog(Music(bot))
