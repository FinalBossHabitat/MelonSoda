from __future__ import annotations

import asyncio
import logging
import re
import shlex
from urllib.parse import urlparse

import discord
from yt_dlp.utils import DownloadError

from utils.monthly import record_event
from .models import GuildPlayer
from .radio import permalink, start_radio
from .soundcloud import extract_stream, has_soundcloud_client_id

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


def stream_source(info: dict, start_position=0, speed=1.0, *, limit=None):
    headers = info.get("http_headers") or {}
    header_text = "".join(f"{key}: {value}\r\n" for key, value in headers.items())
    before_options = "-nostdin -loglevel warning -reconnect 1 -reconnect_streamed 1 -reconnect_delay_max 5"
    if start_position > 0:
        before_options += f" -ss {start_position:.2f}"
    if header_text:
        before_options += f" -headers {shlex.quote(header_text)}"
    audio_options = "-vn"
    if speed != 1.0:
        audio_options += f" -filter:a atempo={speed:g}"
    if limit:
        audio_options += f" -t {limit}"
    return discord.FFmpegPCMAudio(
        info["url"],
        before_options=before_options,
        options=audio_options,
        stderr=_FFmpegLogSink(),
    )


async def play_loop(player: GuildPlayer) -> None:
    while player.queue and player.voice and player.voice.is_connected():
        track = player.queue.popleft()
        player.current = track
        resume = player.resuming
        player.resuming = False
        completed = False
        counted = resume
        player.skipped = False
        player.restart_requested = False
        player.start_position = start_position = player.seek_position
        player.seek_position = 0
        player.changed.set()
        try:
            info = {"url": track.webpage_url, "http_headers": {}} if track.direct_audio else await asyncio.to_thread(extract_stream, track.webpage_url)
            if player.skipped:
                continue
            if track.automatic and not resume and (player.queue or not player.radio or player.quiz_task):
                continue
            track.artwork = track.artwork or info.get("thumbnail")
            stream_host = urlparse(info["url"]).hostname or "unknown"
            log.info(
                "음원 스트림 추출 완료 guild=%s title=%r host=%s protocol=%s ext=%s",
                player.guild_id,
                track.title,
                stream_host,
                info.get("protocol", "unknown"),
                info.get("ext", "unknown"),
            )
            if player.mixer is None:
                raise RuntimeError("오디오 믹서가 준비되지 않았어요.")
            ffmpeg_source = stream_source(info, start_position, player.speed)
            source = _AudioFrameProbe(ffmpeg_source)
            loop = asyncio.get_running_loop()
            player.current_layer = player.mixer.add(source, loop)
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
            await done.wait()
            if source.frames == 0 and not player.skipped and not player.restart_requested:
                raise RuntimeError("오디오 스트림에서 프레임을 받지 못했어요.")
        except asyncio.CancelledError:
            raise
        except DownloadError as exc:
            log.warning(
                "SoundCloud 직접 재생 실패 guild=%s client_id_configured=%s: %s",
                player.guild_id,
                has_soundcloud_client_id(),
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
            completed = True
            if not track.direct_audio:
                url = permalink(info.get("webpage_url") or track.webpage_url)
                if url:
                    player.radio_seed = url
                    if not resume:
                        player.recent.append(url)
            if player.restart_requested:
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
