"""Kokoro-82M ONNX Text-to-Speech engine with streaming sentence synthesis and fallbacks."""

from __future__ import annotations

import asyncio
import io
import logging
import shutil
import subprocess
import wave
from dataclasses import dataclass

import httpx
import numpy as np

from .config import BrainConfig

logger = logging.getLogger("miku_brain.tts")


KOKORO_VOICE_CATALOG: list[dict[str, str]] = [
    {"id": "ef_dora", "label": "Dora (Español - Femenina)", "lang": "es"},
    {"id": "em_alex", "label": "Alex (Español - Masculina)", "lang": "es"},
    {"id": "em_santa", "label": "Santa (Español - Grave)", "lang": "es"},
    {"id": "af_heart", "label": "Heart (English US - Female)", "lang": "en-us"},
    {"id": "af_bella", "label": "Bella (English US - Female)", "lang": "en-us"},
    {"id": "af_sky", "label": "Sky (English US - Female)", "lang": "en-us"},
    {"id": "af_nova", "label": "Nova (English US - Female)", "lang": "en-us"},
    {"id": "am_adam", "label": "Adam (English US - Male)", "lang": "en-us"},
    {"id": "bf_emma", "label": "Emma (English UK - Female)", "lang": "en-gb"},
    {"id": "jf_alpha", "label": "Alpha (日本語 - Female)", "lang": "ja"},
    {"id": "jm_kumo", "label": "Kumo (日本語 - Male)", "lang": "ja"},
]


def resample_float32(samples: np.ndarray, src_rate: int, dst_rate: int) -> np.ndarray:
    """Fast linear resampler for mono float32 waveforms."""
    if src_rate == dst_rate or samples.size == 0:
        return samples
    dst_len = max(1, int(round(samples.size * dst_rate / src_rate)))
    x_old = np.linspace(0.0, 1.0, samples.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, dst_len, endpoint=False)
    return np.interp(x_new, x_old, samples).astype(np.float32)


def float32_to_pcm16(samples: np.ndarray) -> bytes:
    clipped = np.clip(samples, -1.0, 1.0)
    return (clipped * 32767.0).astype(np.int16).tobytes()


def pcm16_to_wav(pcm_bytes: bytes, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm_bytes)
    return buf.getvalue()


def infer_lang_from_voice(voice: str, fallback: str = "es") -> str:
    prefix = voice[:2].lower() if len(voice) >= 2 else ""
    mapping = {
        "ef": "es",
        "em": "es",
        "af": "en-us",
        "am": "en-us",
        "bf": "en-gb",
        "bm": "en-gb",
        "jf": "ja",
        "jm": "ja",
        "ff": "fr-fr",
        "if": "it",
        "im": "it",
        "pf": "pt-br",
        "pm": "pt-br",
    }
    return mapping.get(prefix, fallback)


@dataclass
class SynthesisResult:
    pcm16: bytes
    sample_rate: int
    engine: str
    voice: str


class KokoroTTSEngine:
    """Manages Kokoro-82M ONNX local TTS, Kokoro-FastAPI remote TTS, and espeak fallback."""

    def __init__(self, config: BrainConfig) -> None:
        self.cfg = config
        self._kokoro = None
        self.active_engine: str = "none"
        self.status_detail: str = "Not initialized"
        self._load()

    def _load(self) -> None:
        want = self.cfg.tts.engine
        if want in ("auto", "kokoro_onnx"):
            if self._try_load_kokoro_onnx():
                return

        if want == "kokoro_fastapi":
            self.active_engine = "kokoro_fastapi"
            self.status_detail = f"Kokoro-FastAPI remote ({self.cfg.tts.kokoro_fastapi_url})"
            return

        if want in ("auto", "espeak") and shutil.which("espeak-ng"):
            self.active_engine = "espeak"
            self.status_detail = (
                "Fallback espeak-ng active (run `miku-brain download-models` for Kokoro-82M ONNX)"
            )
            logger.warning(self.status_detail)
            return

        self.active_engine = "none"
        self.status_detail = "No TTS engine available"
        logger.error(self.status_detail)

    def _try_load_kokoro_onnx(self) -> bool:
        model_path = self.cfg.resolve_path(self.cfg.tts.model_path)
        voices_path = self.cfg.resolve_path(self.cfg.tts.voices_path)
        if not model_path.exists() or not voices_path.exists():
            logger.info("Kokoro ONNX files not found at %s / %s", model_path, voices_path)
            return False
        try:
            from kokoro_onnx import Kokoro

            self._kokoro = Kokoro(str(model_path), str(voices_path))
            self.active_engine = "kokoro_onnx"
            self.status_detail = f"Kokoro-82M ONNX ({model_path.name}, voice={self.cfg.tts.voice})"
            logger.info(self.status_detail)
            return True
        except Exception as exc:
            logger.exception("Failed loading Kokoro ONNX: %s", exc)
            return False

    def reload(self) -> None:
        self._kokoro = None
        self._load()

    def list_voices(self) -> list[dict[str, str]]:
        if self._kokoro is not None:
            try:
                loaded_voices = set(self._kokoro.get_voices())
                catalog_ids = {v["id"] for v in KOKORO_VOICE_CATALOG}
                result = [v for v in KOKORO_VOICE_CATALOG if v["id"] in loaded_voices]
                for vid in sorted(loaded_voices - catalog_ids):
                    result.append(
                        {"id": vid, "label": vid, "lang": infer_lang_from_voice(vid, "en-us")}
                    )
                if result:
                    return result
            except Exception:
                pass
        return list(KOKORO_VOICE_CATALOG)

    async def synthesize(
        self,
        text: str,
        voice: str | None = None,
        speed: float | None = None,
        lang: str | None = None,
        target_sample_rate: int | None = None,
    ) -> SynthesisResult:
        cleaned = text.strip()
        if not cleaned:
            sr = target_sample_rate or self.cfg.tts.output_sample_rate
            return SynthesisResult(b"", sr, self.active_engine, voice or self.cfg.tts.voice)

        chosen_voice = voice or self.cfg.tts.voice
        chosen_speed = speed if speed is not None else self.cfg.tts.speed
        chosen_lang = lang or infer_lang_from_voice(chosen_voice, self.cfg.tts.lang)
        desired_sr = target_sample_rate or self.cfg.tts.output_sample_rate

        if self.active_engine == "kokoro_onnx" and self._kokoro is not None:
            return await asyncio.to_thread(
                self._synthesize_kokoro_sync,
                cleaned,
                chosen_voice,
                chosen_speed,
                chosen_lang,
                desired_sr,
            )

        if self.active_engine == "kokoro_fastapi":
            return await self._synthesize_kokoro_fastapi(
                cleaned, chosen_voice, chosen_speed, desired_sr
            )

        if self.active_engine == "espeak":
            return await asyncio.to_thread(
                self._synthesize_espeak_sync, cleaned, chosen_lang, desired_sr
            )

        raise RuntimeError(
            "No TTS engine loaded. Run `miku-brain download-models` to install Kokoro ONNX."
        )

    def _synthesize_kokoro_sync(
        self,
        text: str,
        voice: str,
        speed: float,
        lang: str,
        target_sr: int,
    ) -> SynthesisResult:
        try:
            # Avoid kokoro-onnx 0.7.0 pauses.py ValueError on very short phrases (<300ms)
            samples, src_sr = self._kokoro.create(
                text,
                voice=voice,
                speed=float(speed),
                lang=lang,
                sentence_pause=0.0,
                clause_pause=0.0,
            )
        except TypeError:
            samples, src_sr = self._kokoro.create(
                text,
                voice=voice,
                speed=float(speed),
                lang=lang,
            )
        samples = np.asarray(samples, dtype=np.float32)
        if src_sr != target_sr:
            samples = resample_float32(samples, src_sr, target_sr)
            out_sr = target_sr
        else:
            out_sr = src_sr
        return SynthesisResult(
            pcm16=float32_to_pcm16(samples),
            sample_rate=out_sr,
            engine="kokoro_onnx",
            voice=voice,
        )

    async def _synthesize_kokoro_fastapi(
        self,
        text: str,
        voice: str,
        speed: float,
        target_sr: int,
    ) -> SynthesisResult:
        url = f"{self.cfg.tts.kokoro_fastapi_url.rstrip('/')}/v1/audio/speech"
        payload = {
            "model": "kokoro",
            "input": text,
            "voice": voice,
            "speed": float(speed),
            "response_format": "wav",
        }
        async with httpx.AsyncClient(timeout=30.0) as client:
            resp = await client.post(url, json=payload)
            resp.raise_for_status()
            wav_bytes = resp.content

        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            src_sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if src_sr != target_sr:
            samples = resample_float32(samples, src_sr, target_sr)
            out_sr = target_sr
        else:
            out_sr = src_sr
        return SynthesisResult(
            pcm16=float32_to_pcm16(samples),
            sample_rate=out_sr,
            engine="kokoro_fastapi",
            voice=voice,
        )

    def _synthesize_espeak_sync(self, text: str, lang: str, target_sr: int) -> SynthesisResult:
        espeak_lang = "es" if lang.startswith("es") else "en"
        proc = subprocess.run(
            ["espeak-ng", "-v", espeak_lang, "--stdout", text],
            check=True,
            capture_output=True,
        )
        with wave.open(io.BytesIO(proc.stdout), "rb") as wf:
            src_sr = wf.getframerate()
            raw = wf.readframes(wf.getnframes())
        samples = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768.0
        if src_sr != target_sr:
            samples = resample_float32(samples, src_sr, target_sr)
            out_sr = target_sr
        else:
            out_sr = src_sr
        return SynthesisResult(
            pcm16=float32_to_pcm16(samples),
            sample_rate=out_sr,
            engine="espeak",
            voice=f"espeak:{espeak_lang}",
        )
