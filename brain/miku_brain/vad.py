"""Adaptive Voice Activity Detection (VAD) and utterance endpointing."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass

import numpy as np

from .config import VADConfig


def pcm16_rms(pcm_bytes: bytes) -> float:
    """Compute RMS amplitude (0..32768) of int16 mono PCM bytes."""
    if not pcm_bytes:
        return 0.0
    arr = np.frombuffer(pcm_bytes, dtype=np.int16)
    if arr.size == 0:
        return 0.0
    return float(np.sqrt(np.mean(arr.astype(np.float32) ** 2)))


def pcm16_normalized_level(pcm_bytes: bytes) -> float:
    """Return a 0.0..1.0 smoothed visual level suitable for LED/UI meters."""
    rms = pcm16_rms(pcm_bytes)
    if rms <= 20.0:
        return 0.0
    # Log-ish curve so normal speech sits nicely in 0.25..0.9
    return float(min(1.0, (rms / 6500.0) ** 0.65))


@dataclass
class VADResult:
    speech_detected: bool
    utterance_complete: bool
    rms: float
    audio_bytes: bytes = b""
    reason: str = ""


class UtteranceEndpointDetector:
    """Buffers 16kHz PCM16 frames after wake word and detects end of speech."""

    def __init__(self, config: VADConfig) -> None:
        self.cfg = config
        self.noise_floor: float = max(80.0, config.energy_threshold * 0.45)
        self._pre_roll: deque[bytes] = deque(maxlen=6)
        self._buffer: bytearray = bytearray()
        self._speech_ms: float = 0.0
        self._silence_ms: float = 0.0
        self._total_ms: float = 0.0
        self._started_speaking: bool = False

    def reset(self) -> None:
        self._buffer.clear()
        self._speech_ms = 0.0
        self._silence_ms = 0.0
        self._total_ms = 0.0
        self._started_speaking = False

    def feed_ambient(self, pcm_bytes: bytes) -> float:
        """Update noise floor and pre-roll ring buffer while IDLE."""
        rms = pcm16_rms(pcm_bytes)
        self._pre_roll.append(pcm_bytes)
        if self.cfg.dynamic_noise_floor and rms < self.cfg.energy_threshold * 1.5:
            # Slow EMA to adapt to fans / room AC
            self.noise_floor = 0.96 * self.noise_floor + 0.04 * max(rms, 40.0)
        return rms

    def start_listening(self) -> None:
        """Enter LISTENING mode, prepending brief pre-roll audio."""
        self.reset()
        for chunk in self._pre_roll:
            self._buffer.extend(chunk)

    @property
    def effective_threshold(self) -> float:
        if not self.cfg.dynamic_noise_floor:
            return self.cfg.energy_threshold
        return max(self.cfg.energy_threshold, self.noise_floor * 2.1)

    def feed_listening(self, pcm_bytes: bytes) -> VADResult:
        """Process a PCM chunk during LISTENING mode."""
        if not pcm_bytes:
            return VADResult(False, False, 0.0)

        samples = len(pcm_bytes) // 2
        chunk_ms = (samples / self.cfg.sample_rate) * 1000.0
        rms = pcm16_rms(pcm_bytes)
        self._buffer.extend(pcm_bytes)
        self._total_ms += chunk_ms

        is_speech = rms >= self.effective_threshold
        if is_speech:
            self._speech_ms += chunk_ms
            self._silence_ms = 0.0
            if self._speech_ms >= self.cfg.min_speech_ms:
                self._started_speaking = True
        else:
            self._silence_ms += chunk_ms

        # Complete if user spoke and paused long enough
        if self._started_speaking and self._silence_ms >= self.cfg.silence_duration_ms:
            data = bytes(self._buffer)
            self.reset()
            return VADResult(
                speech_detected=True,
                utterance_complete=True,
                rms=rms,
                audio_bytes=data,
                reason="silence_timeout",
            )

        # Complete if user never spoke within 4.5s after wake word
        if not self._started_speaking and self._total_ms >= 4500.0:
            self.reset()
            return VADResult(
                speech_detected=False,
                utterance_complete=True,
                rms=rms,
                audio_bytes=b"",
                reason="no_speech_timeout",
            )

        # Safety cap on maximum utterance duration
        if self._total_ms >= self.cfg.max_utterance_seconds * 1000.0:
            data = bytes(self._buffer) if self._started_speaking else b""
            had_speech = self._started_speaking
            self.reset()
            return VADResult(
                speech_detected=had_speech,
                utterance_complete=True,
                rms=rms,
                audio_bytes=data,
                reason="max_duration",
            )

        return VADResult(
            speech_detected=is_speech,
            utterance_complete=False,
            rms=rms,
        )
