"""Unit and integration tests for Miku-Brain core components and WebSocket voice pipeline."""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from pathlib import Path

import numpy as np
from fastapi.testclient import TestClient
from miku_brain.config import BrainConfig, LLMConfig, STTConfig, TTSConfig, VADConfig, WakeWordConfig
from miku_brain.llm import SentenceAccumulator, clean_text_for_speech
from miku_brain.server import create_app
from miku_brain.tts_kokoro import SynthesisResult, infer_lang_from_voice, resample_float32
from miku_brain.vad import UtteranceEndpointDetector, pcm16_normalized_level, pcm16_rms
from miku_brain.wakeword import SPIECE_UNDERLINE, build_sherpa_keywords_file, encode_phrase_to_bpe_tokens


def _tone_pcm16(amplitude: int, duration_ms: int, sample_rate: int = 16000) -> bytes:
    n = int(sample_rate * duration_ms / 1000)
    t = np.arange(n, dtype=np.float32) / sample_rate
    wave = (np.sin(2.0 * np.pi * 440.0 * t) * amplitude).astype(np.int16)
    return wave.tobytes()


def test_vad_detects_speech_and_silence_endpoint():
    vad = UtteranceEndpointDetector(
        VADConfig(
            sample_rate=16000,
            silence_duration_ms=320,
            min_speech_ms=160,
            energy_threshold=400.0,
            dynamic_noise_floor=False,
        )
    )
    silence = b"\x00" * (16000 * 2 * 80 // 1000)  # 80ms
    speech = _tone_pcm16(5000, 80)

    vad.feed_ambient(silence)
    vad.start_listening()

    # 3 speech chunks (240ms >= 160ms min_speech_ms)
    for _ in range(3):
        res = vad.feed_listening(speech)
        assert res.speech_detected is True
        assert res.utterance_complete is False

    # 4 silence chunks (320ms >= silence_duration_ms) -> utterance completes
    final = None
    for _ in range(4):
        final = vad.feed_listening(silence)
    assert final is not None
    assert final.utterance_complete is True
    assert final.speech_detected is True
    assert final.reason == "silence_timeout"
    assert len(final.audio_bytes) > len(speech) * 3


def test_pcm_level_helpers():
    quiet = b"\x00" * 1024
    loud = _tone_pcm16(8000, 80)
    assert pcm16_rms(quiet) == 0.0
    assert pcm16_normalized_level(quiet) == 0.0
    assert pcm16_rms(loud) > 4000.0
    assert 0.5 < pcm16_normalized_level(loud) <= 1.0


def test_sentence_accumulator_and_markdown_cleaning():
    raw = "Hola **Miku**! Mira [este enlace](https://example.com) y `codigo`."
    assert clean_text_for_speech(raw) == "Hola Miku! Mira este enlace y codigo."

    acc = SentenceAccumulator(min_chars=10)
    out: list[str] = []
    for tok in ["¡Hola! ", "Soy **Miku**, ", "tu asistente ", "de voz. ", "¿Cómo ", "estás hoy?"]:
        out.extend(acc.push(tok))
    tail = acc.flush()
    if tail:
        out.append(tail)
    assert len(out) >= 2
    assert any("Miku" in s and "**" not in s for s in out)
    assert any("estás hoy" in s for s in out)


def test_bpe_wakeword_encoding(tmp_path: Path):
    tokens_txt = tmp_path / "tokens.txt"
    tokens_txt.write_text(
        f"<blk> 0\n{SPIECE_UNDERLINE}MI 1\nKU 2\n{SPIECE_UNDERLINE}HEY 3\nK 4\nU 5\n",
        encoding="utf-8",
    )
    out_kw = tmp_path / "keywords.txt"
    build_sherpa_keywords_file(
        phrases=["MIKU", "HEY MIKU"],
        tokens_path=tokens_txt,
        out_path=out_kw,
        boosting_score=1.8,
        threshold=0.25,
        canonical_label="MIKU",
    )
    lines = out_kw.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    assert lines[0].startswith(f"{SPIECE_UNDERLINE}MI KU :1.80 #0.25 @MIKU")
    assert lines[1].startswith(f"{SPIECE_UNDERLINE}HEY {SPIECE_UNDERLINE}MI KU")

    vocab = {f"{SPIECE_UNDERLINE}MI", "KU"}
    assert encode_phrase_to_bpe_tokens("miku!", vocab) == [f"{SPIECE_UNDERLINE}MI", "KU"]


def test_tts_resampling_and_language_inference():
    assert infer_lang_from_voice("ef_dora") == "es"
    assert infer_lang_from_voice("em_alex") == "es"
    assert infer_lang_from_voice("af_heart") == "en-us"
    assert infer_lang_from_voice("jf_alpha") == "ja"

    src = np.linspace(-1.0, 1.0, 2400, dtype=np.float32)
    dst = resample_float32(src, 24000, 16000)
    assert dst.size == 1600
    assert dst.dtype == np.float32


def test_websocket_end_to_end_pipeline_and_rest_api(tmp_path: Path):
    cfg = BrainConfig(
        wakeword=WakeWordConfig(engine="disabled"),
        stt=STTConfig(engine="mock"),
        llm=LLMConfig(active_profile="laptop_ollama"),
        tts=TTSConfig(engine="espeak"),
        base_dir=tmp_path,
    )
    app = create_app(cfg)
    runtime = app.state.runtime

    # Patch LLM & TTS with deterministic fast stubs so this test runs offline in < 0.5s
    async def fake_stream_reply(session_id: str, user_text: str, profile=None) -> AsyncIterator[str]:
        yield "Hola, soy Miku. "
        await asyncio.sleep(0.01)
        yield f"Escuché: {user_text}."

    async def fake_synthesize(
        text: str, voice=None, speed=None, lang=None, target_sample_rate=None
    ) -> SynthesisResult:
        sr = target_sample_rate or 24000
        return SynthesisResult(
            pcm16=_tone_pcm16(1200, 50, sample_rate=sr),
            sample_rate=sr,
            engine="kokoro_mock",
            voice=voice or "ef_dora",
        )

    runtime.llm.stream_reply = fake_stream_reply
    runtime.tts.synthesize = fake_synthesize

    client = TestClient(app)

    # REST health & config patching
    r = client.get("/api/health")
    assert r.status_code == 200
    assert r.json()["ok"] is True

    r_cfg = client.patch(
        "/api/config",
        json={"active_llm_profile": "desktop_gpu", "tts_voice": "em_alex", "tts_speed": 1.1},
    )
    assert r_cfg.status_code == 200
    snap = r_cfg.json()
    assert snap["engines"]["llm"]["active_profile"] == "desktop_gpu"
    assert snap["engines"]["tts"]["voice"] == "em_alex"

    # TTS preview endpoint returns valid WAV
    r_wav = client.post("/api/tts/preview", json={"text": "Hola Miku"})
    assert r_wav.status_code == 200
    assert r_wav.content[:4] == b"RIFF"

    # WebSocket full satellite handshake -> text prompt -> streaming Kokoro PCM frames -> tts_end
    with client.websocket_connect("/ws/satellite/dot-test-1") as ws:
        ws.send_text(
            json.dumps(
                {
                    "type": "hello",
                    "satellite_id": "dot-test-1",
                    "hardware": "echo-dot-gen3-donut",
                    "os": "alpine-linux",
                    "sample_rate": 16000,
                }
            )
        )
        hello_state = json.loads(ws.receive_text())
        assert hello_state["type"] == "state"
        assert hello_state["state"] == "idle"

        ws.send_text(json.dumps({"type": "text_prompt", "text": "prueba de sistema"}))

        seen_states: list[str] = []
        seen_tts_start = 0
        seen_pcm_bytes = 0
        seen_assistant_transcript = ""
        seen_tts_end = False

        for _ in range(40):
            msg = ws.receive()
            if msg.get("bytes") is not None:
                seen_pcm_bytes += len(msg["bytes"])
            elif msg.get("text") is not None:
                data = json.loads(msg["text"])
                if data["type"] == "state":
                    seen_states.append(data["state"])
                    if data["state"] == "idle" and seen_tts_end:
                        break
                elif data["type"] == "tts_start":
                    seen_tts_start += 1
                elif data["type"] == "tts_end":
                    seen_tts_end = True
                elif data["type"] == "transcript" and data["role"] == "assistant":
                    seen_assistant_transcript = data["text"]

        assert "thinking" in seen_states
        assert "speaking" in seen_states
        assert seen_tts_start >= 1
        assert seen_pcm_bytes > 0
        assert seen_tts_end is True
        assert "prueba de sistema" in seen_assistant_transcript
