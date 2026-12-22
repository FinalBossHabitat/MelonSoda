from __future__ import annotations

import asyncio
import logging
import re
import shlex
import time

import discord
from yt_dlp.utils import DownloadError

from utils.monthly import record_event
from .models import GuildPlayer
from .radio import permalink, start_radio
from .soundcloud import extract_stream, cache_stream
from .direct import open_audio
from .providers import EmptyAudioStream, is_youtube, youtube_blocked, youtube_failure
from .views import blocked_video_view

log = logging.getLogger(__name__)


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

    def read(self) -> bytes:
        frame = self.source.read()
        if frame:
            self.frames += 1
        return frame

    def is_opus(self) -> bool:
        return self.source.is_opus()

    def cleanup(self) -> None:
        self.source.cleanup()


class _MusicPCM(discord.FFmpegPCMAudio):
    def cleanup(self):
        # discord.py can drop the pipe handles when FFmpeg has already exited.
        process = getattr(self, "_process", None)
        try:
            super().cleanup()
        finally:
            if process:
                for pipe in (process.stdout, process.stderr, process.stdin):
                    if pipe and not pipe.closed:
                        try:
                            pipe.close()
                        except BrokenPipeError:
                            pass


def stream_source(info: dict, start_position=0, speed=1.0, *, limit=None):
    headers = info.get("http_headers") or {}
    header_text = "".join(f"{key}: {value}\r\n" for key, value in headers.items())
    reader = info.get("reader")
    before_options = "-nostdin -loglevel warning -threads 1"
    if reader:
        before_options += " -protocol_whitelist pipe,fd -format_whitelist mp3,aac,ogg,wav,flac,mov,m4a,mp4,3gp,3g2,mj2"
        before_options += " -probesize 32768 -analyzeduration 300000"
    else:
        before_options += " -rw_timeout 15000000 -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
        before_options += " -reconnect_on_network_error 1 -reconnect_on_http_error 5xx"
    if start_position > 0 and not reader:
        before_options += f" -ss {start_position:.2f}"
    if header_text:
        before_options += f" -headers {shlex.quote(header_text)}"
    audio_options = "-vn -sn -dn"
    if reader and start_position > 0:
        audio_options += f" -ss {start_position:.2f}"
    if speed != 1.0:
        audio_options += f" -filter:a atempo={speed:g}"
    if limit:
        audio_options += f" -t {limit}"
    return _MusicPCM(
        reader or info["url"], pipe=bool(reader),
        before_options=before_options,
        options=audio_options,
        stderr=_FFmpegLogSink(),
    )


async def _resolve(player, track):
    if track.external:
        reader = await asyncio.wait_for(asyncio.to_thread(open_audio, track.webpage_url), 20)
        return {"reader": reader, "is_live": track.live}, False
    if track.direct_audio:
        return {"url": track.webpage_url}, False
    info = player.media.get(("stream", track.webpage_url))
    if info:
        return info, True
    info = await asyncio.wait_for(asyncio.to_thread(extract_stream, track.webpage_url), 25)
    cache_stream(player.media, track.webpage_url, info)
    return info, False


class _Preload:
    """Own at most one silent, bounded layer until the next queue pop."""

    def __init__(self, player):
        self.player = player
        self.task = self.track = self.layer = None

    async def _prepare(self):
        player = self.player
        try:
            self.info, self.cached = await _resolve(player, self.track)
            if self.info.get("is_live") or player.mixer is not self.mixer:
                return
            self.source = _AudioFrameProbe(stream_source(self.info, 0, self.speed))
            self.layer = self.mixer.add(self.source, asyncio.get_running_loop(), paused=True)
        except Exception as exc:
            if is_youtube(self.track.webpage_url) and isinstance(exc, DownloadError) and youtube_blocked(exc):
                # Do not repeat an already challenged request on queue handoff.
                return exc
            log.debug("Music preload failed guild=%s error=%s", player.guild_id, type(exc).__name__)

    def discard(self):
        if self.task and not self.task.done():
            self.task.cancel()
        if self.layer:
            self.mixer.remove(self.layer)
        self.task = self.track = self.layer = None

    async def watch(self, done):
        player = self.player
        current = player.current
        if not current.duration or current.live:
            await done.wait()
            return
        while not done.is_set():
            remaining = (current.duration - player.position) / player.speed
            if remaining <= 12 and not player.current_layer.paused:
                candidate = player.queue[0] if player.queue else None
                if player.repeat == "track" or (player.repeat == "queue" and not candidate):
                    candidate = current
                if candidate is not self.track:
                    self.discard()
                    if candidate and not candidate.live and not candidate.external:
                        self.track, self.speed, self.mixer = candidate, player.speed, player.mixer
                        self.task = asyncio.create_task(self._prepare())
            try:
                await asyncio.wait_for(done.wait(), max(0.5, min(5, remaining - 12)))
            except TimeoutError:
                pass

    async def take(self, track, start):
        if (self.track is track and not start and self.speed == self.player.speed
                and self.mixer is self.player.mixer):
            blocked = await self.task
            if blocked and not self.player.skipped:
                self.discard()
                raise blocked
            if (self.layer and not self.layer.stopped.is_set() and not self.player.skipped
                    and self.mixer is self.player.mixer):
                layer = self.layer
                self.layer = self.track = self.task = None
                layer.paused = False
                return self.info, self.cached, self.source, layer
        self.discard()
        return None


async def play_loop(player: GuildPlayer) -> None:
    preload = _Preload(player)
    try:
        await _play_queue(player, preload)
    finally:
        preload.discard()


async def _play_queue(player, preload):
    reconnecting = None
    while player.queue and player.voice and player.voice.is_connected():
        track = player.queue.popleft()
        player.current = track
        retry_live = reconnecting is track
        reconnecting = None
        resume = player.resuming
        player.resuming = False
        completed = False
        counted = resume
        player.skipped = False
        player.restart_requested = False
        player.start_position = start_position = player.seek_position
        player.seek_position = 0
        player.changed.set()
        started = time.monotonic()
        try:
            prepared = await preload.take(track, start_position)
            if player.skipped:
                continue
            if prepared:
                info, cached, source, player.current_layer = prepared
            else:
                info, cached = await _resolve(player, track)
                if player.skipped or (track.automatic and not resume and (
                        player.queue or not player.radio or player.quiz_task)):
                    if reader := info.get("reader"):
                        reader.close()
                    continue
                if player.mixer is None:
                    raise RuntimeError("오디오 믹서가 준비되지 않았어요.")
                speed = 1.0 if info.get("is_live") else player.speed
                source = _AudioFrameProbe(stream_source(info, start_position, speed))
                player.current_layer = player.mixer.add(source, asyncio.get_running_loop())
            track.artwork = track.artwork or info.get("thumbnail")
            track.live = bool(info.get("is_live", track.live))
            if track.live:
                track.duration = None
            elif not track.duration and info.get("duration"):
                track.duration = int(info["duration"])
            done = player.current_layer.finished
            player.changed.set()
            log.info(
                "Discord 음성 재생 시작 guild=%s title=%r channel=%s",
                player.guild_id,
                track.title,
                getattr(player.voice.channel, "id", "unknown"),
            )
            if player.storage and not resume:
                # Count actual playback, excluding failed loads and seek/speed restarts.
                while not done.is_set() and not player.current_layer.played_frames:
                    await asyncio.sleep(0.05)
                if player.current_layer.played_frames:
                    # Storage latency must not delay a skip or queue transition.
                    counted = True
                    write = asyncio.create_task(record_event(
                        player.storage, player.guild_id, track.requester_id,
                        "radio" if track.automatic else "music",
                        title=None if track.direct_audio else track.title,
                    ))
                    player.writes.add(write)
                    write.add_done_callback(player.writes.discard)
            await preload.watch(done)
            layer = player.current_layer
            if getattr(layer, "first_mix", None) is not None:
                log.debug("Music guild=%s platform=%s cache=%s preload=%s first_mix_ms=%.1f underruns=%d",
                          player.guild_id, track.platform, cached, bool(prepared),
                          (layer.first_mix - started) * 1000, layer.underruns)
            if source.frames == 0 and not player.skipped and not player.restart_requested:
                player.media.discard(("stream", track.webpage_url))
                if cached:
                    player.queue.appendleft(track)
                    player.seek_position, player.resuming = start_position, resume
                    continue
                raise EmptyAudioStream("오디오 스트림에서 프레임을 받지 못했어요.")
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            log.warning("음악 재생 실패 guild=%s platform=%s error=%s",
                        player.guild_id, track.platform, type(exc).__name__)
            if isinstance(exc, DownloadError) and "DRM" in str(exc):
                reason = "DRM 보호 곡이에요."
            elif is_youtube(track.webpage_url) and isinstance(exc, EmptyAudioStream):
                reason = "YouTube 영상은 찾았지만 오디오를 재생할 수 없어요."
            elif is_youtube(track.webpage_url) and isinstance(exc, (DownloadError, TimeoutError)):
                reason = youtube_failure(exc)
            else:
                reason = "주소나 공개 상태를 확인해 주세요."
            view = blocked_video_view(player, track.requester_id, track.webpage_url, exc, track.title)
            try:
                await player.text_channel.send(
                    f"⚠️ **{discord.utils.escape_mentions(track.title[:160])}** ({track.platform}) 재생 실패. {reason}",
                    view=view)
            except discord.HTTPException:
                pass
        else:
            completed = True
            if not track.direct_audio:
                url = permalink(info.get("webpage_url") or track.webpage_url)
                if url:
                    player.radio_seed = url
                    if not resume:
                        player.recent.append(url)
            if track.live and track.external and not (retry_live or player.skipped):
                # A station can disconnect without sending an HTTP error.
                # Retry once, preserving the single play count.
                reconnecting = track
                player.resuming = counted
                player.queue.appendleft(track)
            elif player.restart_requested:
                player.resuming = counted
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
            player.restart_requested = False
            player.changed.set()
        if completed and not player.queue:
            start_radio(player)
