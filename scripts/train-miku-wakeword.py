#!/usr/bin/env python3
"""Helper to verify & tune 'miku' wake-word detection using Kokoro/espeak synthetic speech."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "brain"))

from miku_brain.config import load_config
from miku_brain.tts_kokoro import KokoroTTSEngine
from miku_brain.wakeword import WakeWordManager


async def benchmark_phrases(config_path: str | None) -> int:
    cfg = load_config(config_path)
    wake = WakeWordManager(cfg)
    tts = KokoroTTSEngine(cfg)

    print(f"Wake Engine: {wake.active_engine} ({wake.status_detail})")
    print(f"TTS Engine:  {tts.active_engine} ({tts.status_detail})")

    if wake.active_engine == "disabled":
        print("Error: Ejecuta `miku-brain download-models` primero.")
        return 1

    tests = [
        ("miku", "ef_dora", "es", True),
        ("oye miku", "ef_dora", "es", True),
        ("hola miku, qué hora es", "ef_dora", "es", True),
        ("miku", "em_alex", "es", True),
        ("oye miku, dime el clima", "em_alex", "es", True),
        ("buenos días, cómo está el clima hoy", "ef_dora", "es", False),
        ("pon música clásica en la sala por favor", "em_alex", "es", False),
        ("qué temperatura hace afuera ahora mismo", "ef_dora", "es", False),
    ]

    passed = 0
    for phrase, voice, lang, expected in tests:
        synth = await tts.synthesize(phrase, voice=voice, lang=lang, target_sample_rate=16000)
        session = wake.create_session()
        # Pad brief silence before & after utterance so streaming transducer flushes
        pad_pre = b"\x00" * (16000 * 2 * 2 // 10)
        pad_post = b"\x00" * (16000 * 2 * 6 // 10)
        padded = pad_pre + synth.pcm16 + pad_post
        detected = False
        kw = ""
        for i in range(0, len(padded), 2560):
            ev = session.process_pcm16(padded[i : i + 2560], sample_rate=16000)
            if ev.detected:
                detected = True
                kw = ev.keyword
                break
        ok = detected == expected
        passed += int(ok)
        mark = "PASS" if ok else "MISS"
        print(
            f"  [{mark}] '{phrase}' ({voice}) -> detected={detected} (kw='{kw}', expected={expected})"
        )

    print(f"\nResultado: {passed}/{len(tests)} frases correctas.")
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description="Prueba y calibra la palabra de activación 'miku'")
    parser.add_argument("-c", "--config", default=None)
    args = parser.parse_args()
    raise SystemExit(asyncio.run(benchmark_phrases(args.config)))


if __name__ == "__main__":
    main()
