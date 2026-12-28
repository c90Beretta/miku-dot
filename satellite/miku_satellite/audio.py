"""Low-latency ALSA audio capture & playback + pure-Python Miku synth chimes."""

from __future__ import annotations

import asyncio
import logging
import math
import shutil
import struct
import subprocess

from .config import AudioConfig

logger = logging.getLogger("miku_satellite.audio")


def generate_chime_pcm16(
    notes_hz: list[tuple[float, float]],
    sample_rate: int = 16000,
    gain: float = 0.25,
) -> bytes:
    """Synthesize a crisp musical chime in pure Python PCM16 (no external WAV files needed)."""
    out = bytearray()
    for freq, dur_s in notes_hz:
        n_samples = int(sample_rate * dur_s)
        fade = max(1, int(sample_rate * 0.015))
        for i in range(n_samples):
            env = 1.0
            if i < fade:
                env = i / fade
            elif i > n_samples - fade:
                env = (n_samples - i) / fade
            # Warm fundamental + subtle 2nd harmonic
            t = i / sample_rate
            val = (
                0.82 * math.sin(2.0 * math.pi * freq * t)
                + 0.18 * math.sin(2.0 * math.pi * (freq * 2.0) * t)
            )
            sample = int(max(-32767, min(32767, val * env * gain * 32767)))
            out.extend(struct.pack("<h", sample))
    return bytes(out)


def pcm16_rms_fast(pcm_bytes: bytes) -> float:
    """Zero-numpy RMS calculation for lightweight ARM/Alpine execution."""
    count = len(pcm_bytes) // 2
    if count == 0:
        return 0.0
    # Sample every 4th sample for ultra-low CPU usage on Cortex-A35
    total = 0.0
    n = 0
    for offset in range(0, count * 2, 8):
        (val,) = struct.unpack_from("<h", pcm_bytes, offset)
        total += val * val
        n += 1
    return math.sqrt(total / max(1, n))


def set_alsa_volume(percent: int) -> None:
    """Adjust ALSA speaker mixer volume if `amixer` is present."""
    if not shutil.which("amixer"):
        return
    clamped = max(0, min(100, int(percent)))
    for control in ("Master", "PCM", "Speaker", "DAC"):
        proc = subprocess.run(
            ["amixer", "sset", control, f"{clamped}%"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
        if proc.returncode == 0:
            return


class AudioEngine:
    """Manages ALSA microphone capture (`arecord`) and streaming playback (`aplay`)."""

    def __init__(self, config: AudioConfig) -> None:
        self.cfg = config
        self._rec_proc: asyncio.subprocess.Process | None = None
        self._play_proc: asyncio.subprocess.Process | None = None
        self._play_sr: int = 24000
        self._play_lock = asyncio.Lock()
        self.is_speaking: bool = False
        self._wake_chime = generate_chime_pcm16([(587.33, 0.075), (880.0, 0.11)], 16000, 0.22)
        self._boot_chime = generate_chime_pcm16(
            [(523.25, 0.07), (659.25, 0.07), (783.99, 0.12)], 16000, 0.20
        )

    @property
    def chunk_bytes(self) -> int:
        samples = int(self.cfg.sample_rate * (self.cfg.chunk_ms / 1000.0))
        return samples * 2 * self.cfg.channels

    async def start_capture(self) -> bool:
        if self.cfg.backend == "null":
            return True
        if not shutil.which("arecord"):
            logger.warning("`arecord` not found; running in audio-capture disabled mode.")
            return False

        cmd = [
            "arecord",
            "-q",
            "-D",
            self.cfg.capture_device,
            "-f",
            "S16_LE",
            "-r",
            str(self.cfg.sample_rate),
            "-c",
            str(self.cfg.channels),
            "-t",
            "raw",
        ]
        self._rec_proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        logger.info(
            "ALSA capture started (%s @ %dHz)", self.cfg.capture_device, self.cfg.sample_rate
        )
        return True

    async def read_chunk(self) -> bytes | None:
        if self.cfg.backend == "null":
            await asyncio.sleep(self.cfg.chunk_ms / 1000.0)
            return b"\x00" * self.chunk_bytes
        if self._rec_proc is None or self._rec_proc.stdout is None:
            await asyncio.sleep(0.1)
            return None
        try:
            data = await self._rec_proc.stdout.readexactly(self.chunk_bytes)
            return data
        except asyncio.IncompleteReadError:
            return None

    async def start_playback_stream(self, sample_rate: int) -> None:
        async with self._play_lock:
            self.is_speaking = True
            if self.cfg.backend == "null" or not shutil.which("aplay"):
                return
            if self._play_proc is not None and self._play_proc.returncode is None:
                if self._play_sr == sample_rate:
                    return
                await self._close_player_unlocked()

            self._play_sr = sample_rate
            cmd = [
                "aplay",
                "-q",
                "-D",
                self.cfg.playback_device,
                "-f",
                "S16_LE",
                "-r",
                str(sample_rate),
                "-c",
                "1",
                "-t",
                "raw",
            ]
            self._play_proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdin=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL,
            )

    async def write_playback_chunk(self, pcm_bytes: bytes) -> None:
        async with self._play_lock:
            if self._play_proc is None or self._play_proc.stdin is None:
                return
            try:
                self._play_proc.stdin.write(pcm_bytes)
                await self._play_proc.stdin.drain()
            except Exception:
                await self._close_player_unlocked()

    async def finish_playback_stream(self, interrupted: bool = False) -> None:
        async with self._play_lock:
            await self._close_player_unlocked(kill=interrupted)
            self.is_speaking = False

    async def _close_player_unlocked(self, kill: bool = False) -> None:
        proc = self._play_proc
        self._play_proc = None
        if proc is None:
            return
        try:
            if kill:
                proc.kill()
            elif proc.stdin is not None:
                proc.stdin.close()
                await proc.stdin.wait_closed()
            await asyncio.wait_for(proc.wait(), timeout=3.0)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass

    async def play_chime(self, kind: str = "wake") -> None:
        if not self.cfg.play_wake_chime or self.cfg.backend == "null":
            return
        pcm = self._wake_chime if kind == "wake" else self._boot_chime
        await self.start_playback_stream(16000)
        await self.write_playback_chunk(pcm)
        await self.finish_playback_stream(interrupted=False)

    async def close(self) -> None:
        await self.finish_playback_stream(interrupted=True)
        if self._rec_proc is not None:
            try:
                self._rec_proc.kill()
                await self._rec_proc.wait()
            except Exception:
                pass
            self._rec_proc = None
