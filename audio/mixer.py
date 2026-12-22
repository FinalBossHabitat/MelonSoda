"""Mix concurrent PCM sources into the single stream Discord accepts."""

from __future__ import annotations

import asyncio
import audioop
import logging
import queue
import threading
import time
from dataclasses import dataclass, field

import discord

from .pcm import SILENCE, mix_frames

log = logging.getLogger(__name__)


@dataclass(eq=False)
class MixerLayer:
    source: discord.AudioSource
    loop: asyncio.AbstractEventLoop
    finished: asyncio.Event
    frames: queue.Queue[bytes] = field(default_factory=lambda: queue.Queue(maxsize=12))
    stopped: threading.Event = field(default_factory=threading.Event)
    worker: threading.Thread | None = None
    exhausted: threading.Event = field(default_factory=threading.Event)
    paused: bool = False
    speech: bool = False
    effect: bool = False
    played_frames: int = 0
    first_mix: float | None = None
    underruns: int = 0
    refilling: bool = False
    _cleanup_lock: threading.Lock = field(default_factory=threading.Lock)
    _cleaned: bool = False

    def start(self) -> None:
        self.worker = threading.Thread(target=self._pump, name="audio-layer", daemon=True)
        self.worker.start()

    def _pump(self) -> None:
        try:
            while not self.stopped.is_set():
                frame = self.source.read()
                if not frame:
                    break
                while not self.stopped.is_set():
                    try:
                        self.frames.put(frame, timeout=0.1)
                        break
                    except queue.Full:
                        continue
        except Exception:
            log.exception("오디오 레이어 읽기 실패")
        finally:
            # EOF only means decoding ended. The reader still owns buffered PCM.
            self.exhausted.set()
            self._cleanup()

    def _cleanup(self) -> None:
        with self._cleanup_lock:
            if self._cleaned:
                return
            self._cleaned = True
        try:
            self.source.cleanup()
        except Exception:
            log.exception("오디오 레이어 정리 실패")

    def stop(self) -> None:
        self.stopped.set()
        self.loop.call_soon_threadsafe(self.finished.set)
        self._cleanup()


class AudioMixer(discord.AudioSource):
    """Non-blocking layer mixer. Each layer is read on its own worker thread."""

    def __init__(self) -> None:
        self._layers: set[MixerLayer] = set()
        self._lock = threading.Lock()
        self._closed = False
        self.music_volume = 70
        self.speech_volume = 100
        self.effect_volume = 60
        self.ducking = True
        self._gain = 1.0
        self._hold = 0

    def add(self, source: discord.AudioSource, loop: asyncio.AbstractEventLoop, *,
            speech: bool = False, effect: bool = False, paused: bool = False) -> MixerLayer:
        layer = MixerLayer(source=source, loop=loop, finished=asyncio.Event(), speech=speech, effect=effect, paused=paused)
        with self._lock:
            if self._closed:
                source.cleanup()
                raise RuntimeError("오디오 믹서가 종료됐어요.")
            self._layers.add(layer)
        layer.start()
        return layer

    def remove(self, layer: MixerLayer) -> None:
        with self._lock:
            self._layers.discard(layer)
        layer.stop()

    def read(self) -> bytes:
        with self._lock:
            layers = tuple(self._layers)
        if not layers:
            self._hold = 0
            self._gain = 1.0
            return SILENCE

        ready = []
        finished = []
        speaking = False
        for layer in layers:
            if layer.paused or layer.stopped.is_set():
                continue
            if layer.refilling:
                # Repeated stalls earn a larger cushion, up to 200 ms.
                target = min(10, 2 + layer.underruns)
                if not layer.exhausted.is_set() and layer.frames.qsize() < target:
                    continue
                layer.refilling = False
            try:
                frame = layer.frames.get_nowait()
            except queue.Empty:
                if layer.exhausted.is_set() and layer.frames.empty():
                    finished.append(layer)
                elif layer.played_frames and not (layer.speech or layer.effect):
                    layer.underruns += 1
                    layer.refilling = True
                continue
            if not layer.played_frames:
                layer.first_mix = time.monotonic()
            layer.played_frames += 1
            ready.append((layer, frame))
            # Release the next track on the last frame, saving a silent tick.
            if not layer.effect and layer.exhausted.is_set() and layer.frames.empty():
                finished.append(layer)
            if layer.speech and self.speech_volume and audioop.rms(frame, 2) > 80:
                speaking = True

        # Finish only after sampling every layer. The event loop may immediately
        # unpause the next source when it receives the completion event.
        for layer in finished:
            self.remove(layer)

        # 80 ms attack, 200 ms hold, 500 ms release at 20 ms per frame.
        self._hold = 10 if speaking else max(0, self._hold - 1)
        if self.ducking and self._hold:
            self._gain = max(0.35, self._gain - 0.1625)
        else:
            self._gain = min(1.0, self._gain + 0.026)
        frames = []
        for layer, frame in ready:
            if layer.effect:
                gain = self.effect_volume
            elif layer.speech:
                gain = self.speech_volume
            else:
                gain = self.music_volume * self._gain
            frames.append(frame if gain == 100 else audioop.mul(frame, 2, gain / 100))
        return mix_frames(*frames) if frames else SILENCE

    def is_opus(self) -> bool:
        return False

    def cleanup(self) -> None:
        with self._lock:
            self._closed = True
            layers = tuple(self._layers)
            self._layers.clear()
        for layer in layers:
            layer.stop()
