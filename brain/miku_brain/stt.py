"""Speech-to-Text (STT) engine supporting local faster-whisper and OpenAI-compatible APIs."""

from __future__ import annotations

import asyncio
import io
import logging
import wave

import httpx
import numpy as np

from .config import STTConfig

logger = logging.getLogger("miku_brain.stt")


def pcm16_to_wav_bytes(pcm_bytes: bytes, sample_rate: int = 16000, channels: int = 1) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(channels)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


class STTEngine:
    """Async STT wrapper with lazy model initialization."""

    def __init__(self, config: STTConfig) -> None:
        self.cfg = config
        self._whisper_model = None
        self.active_engine = config.engine
        self.status_detail = f"Configured ({config.engine}: {config.model})"

    def _ensure_whisper(self):
        if self._whisper_model is not None:
            return self._whisper_model
        from faster_whisper import WhisperModel

        device = self.cfg.device
        compute_type = self.cfg.compute_type
        if device == "auto":
            device = "cpu"
        logger.info(
            "Loading faster-whisper model '%s' on %s (%s)...",
            self.cfg.model,
            device,
            compute_type,
        )
        self._whisper_model = WhisperModel(
            self.cfg.model,
            device=device,
            compute_type=compute_type,
        )
        self.status_detail = f"faster-whisper ({self.cfg.model} / {compute_type})"
        return self._whisper_model

    async def transcribe(self, pcm_bytes: bytes, sample_rate: int = 16000) -> str:
        if not pcm_bytes:
            return ""

        if self.cfg.engine == "mock":
            return "Hola Miku, esto es una prueba de voz."

        if self.cfg.engine == "openai_api":
            return await self._transcribe_openai_api(pcm_bytes, sample_rate)

        return await asyncio.to_thread(self._transcribe_whisper_sync, pcm_bytes, sample_rate)

    def _transcribe_whisper_sync(self, pcm_bytes: bytes, sample_rate: int) -> str:
        model = self._ensure_whisper()
        audio_i16 = np.frombuffer(pcm_bytes, dtype=np.int16)
        audio_f32 = audio_i16.astype(np.float32) / 32768.0
        if sample_rate != 16000 and audio_f32.size > 0:
            new_len = int(round(audio_f32.size * 16000 / sample_rate))
            x_old = np.linspace(0.0, 1.0, audio_f32.size, endpoint=False)
            x_new = np.linspace(0.0, 1.0, new_len, endpoint=False)
            audio_f32 = np.interp(x_new, x_old, audio_f32).astype(np.float32)

        lang = None if self.cfg.language in ("", "auto") else self.cfg.language
        segments, _info = model.transcribe(
            audio_f32,
            language=lang,
            beam_size=1,
            vad_filter=True,
            condition_on_previous_text=False,
        )
        text = " ".join(seg.text.strip() for seg in segments).strip()
        return text

    async def _transcribe_openai_api(self, pcm_bytes: bytes, sample_rate: int) -> str:
        wav_bytes = pcm16_to_wav_bytes(pcm_bytes, sample_rate=sample_rate)
        url = f"{self.cfg.api_base_url.rstrip('/')}/audio/transcriptions"
        headers = {"Authorization": f"Bearer {self.cfg.api_key}"}
        data = {"model": self.cfg.model}
        if self.cfg.language and self.cfg.language != "auto":
            data["language"] = self.cfg.language
        files = {"file": ("utterance.wav", wav_bytes, "audio/wav")}
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, headers=headers, data=data, files=files)
            resp.raise_for_status()
            payload = resp.json()
            return str(payload.get("text", "")).strip()
