from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass, field

import discord

from utils.storage import GuildStorage
from audio.mixer import AudioMixer, MixerLayer

MAX_QUEUE = 50


@dataclass
class Track:
    title: str
    webpage_url: str
    duration: int | None
    requester: str
    direct_audio: bool = False
    artwork: str | None = None
    requester_id: int | None = None
    automatic: bool = False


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
    skipped: bool = False
    restart_requested: bool = False
    seek_position: float = 0.0
    start_position: float = 0.0
    mixer: AudioMixer | None = None
    current_layer: MixerLayer | None = None
    connect_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    changed: asyncio.Event = field(default_factory=asyncio.Event)
    dashboard: asyncio.Task | None = None
    panel: discord.Message | None = None
    quiz_task: asyncio.Task | None = None
    idle_task: asyncio.Task | None = None
    closing: bool = False
    storage: GuildStorage | None = None
    radio: bool = False
    radio_seed: str | None = None
    radio_status: str = ""
    radio_task: asyncio.Task | None = None
    recent: deque[str] = field(default_factory=lambda: deque(maxlen=30))
    idle_seconds: int = 120
    resuming: bool = False
    writes: set[asyncio.Task] = field(default_factory=set)

    def apply_defaults(self, settings):
        self.radio = settings.get("radio_default", False)
        self.idle_seconds = settings.get("idle_seconds", 120)
        self.mixer.ducking = settings.get("ducking_default", True)
        for name in ("music_volume", "speech_volume", "effect_volume"):
            if name in settings:
                setattr(self.mixer, name, settings[name])

    def can_control(self, member: discord.Member) -> bool:
        return bool(not self.closing and self.voice and self.voice.is_connected()
                    and getattr(member, "voice", None) and member.voice.channel == self.voice.channel)

    @property
    def position(self) -> float:
        if self.restart_requested:
            return self.seek_position
        frames = self.current_layer.played_frames if self.current_layer else 0
        return self.start_position + frames * 0.02 * self.speed

    def pause(self, paused: bool) -> str:
        layer = self.current_layer
        if not layer or layer.stopped.is_set():
            return "재생 중인 곡이 없어요."
        layer.paused = paused
        self.changed.set()
        return "⏸️ 음악을 일시정지했어요." if paused else "▶️ 음악을 이어갈게요."

    def restart(self, *, speed: float | None = None, offset: int = 0) -> str:
        layer = self.current_layer
        if not layer or layer.stopped.is_set() or not self.mixer or not self.current:
            return "재생 중인 곡이 없어요."
        if layer.paused:
            return "음악을 다시 재생한 뒤 시도해 주세요."
        self.seek_position = max(0, self.position + offset)
        if self.current.duration:
            self.seek_position = min(self.seek_position, self.current.duration - 1)
        if speed is not None:
            self.speed = speed
        self.restart_requested = True
        self.mixer.remove(layer)
        self.changed.set()
        if speed is not None:
            return f"⏩ 배속을 {speed:g}배로 설정했어요."
        return f"⏩ {format_duration(int(self.seek_position))} 위치로 이동해요."

    def skip(self) -> str:
        if not self.current or self.skipped:
            return "스킵할 곡이 없어요."
        self.skipped = True
        self.restart_requested = False
        self.seek_position = 0
        if self.current_layer and self.mixer:
            self.mixer.remove(self.current_layer)
        self.changed.set()
        return "⏭️ 다음 곡으로 넘어갈게요."


def format_duration(seconds: int | None) -> str:
    if seconds is None:
        return "길이 알 수 없음"
    return f"{seconds // 60}:{seconds % 60:02d}"
