"""Mix 20 ms frames of 48 kHz stereo signed 16-bit PCM."""

import array

FRAME_BYTES = 3840
SILENCE = bytes(FRAME_BYTES)


def mix_python(*frames: bytes) -> bytes:
    if not frames:
        return SILENCE
    samples = [array.array("h", frame[:FRAME_BYTES].ljust(FRAME_BYTES, b"\0")) for frame in frames]
    mixed = samples[0] if len(samples) == 1 else list(map(sum, zip(*samples)))
    peak = max(abs(min(mixed)), max(mixed))
    if peak > 30000:
        gain = 30000 / peak
        mixed = [int(value * gain) for value in mixed]
    elif len(samples) == 1:
        return samples[0].tobytes()
    return array.array("h", mixed).tobytes()


try:
    from ._pcm import mix_frames
except ImportError:
    mix_frames = mix_python
