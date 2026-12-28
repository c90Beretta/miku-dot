"""CLI for Miku-Satellite: run, test-leds, test-audio."""

from __future__ import annotations

import argparse
import asyncio
import logging

from .audio import AudioEngine
from .client import MikuSatelliteClient
from .config import load_satellite_config
from .led_ring import LedRingController


def cmd_run(args: argparse.Namespace) -> int:
    logging.basicConfig(
        level=logging.DEBUG if args.debug else logging.INFO,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    cfg = load_satellite_config(args.config)
    if args.server:
        cfg.brain_servers = args.server
    if args.id:
        cfg.satellite_id = args.id
    if args.led_backend:
        cfg.led_ring.backend = args.led_backend
    if args.audio_backend:
        cfg.audio.backend = args.audio_backend

    client = MikuSatelliteClient(cfg)
    try:
        asyncio.run(client.run())
    except KeyboardInterrupt:
        pass
    return 0


def cmd_test_leds(args: argparse.Namespace) -> int:
    cfg = load_satellite_config(args.config)
    if args.led_backend:
        cfg.led_ring.backend = args.led_backend

    async def _demo() -> None:
        leds = LedRingController(cfg.led_ring)
        print(f"Backend LED activo: {leds.backend.name}")
        await leds.start()
        try:
            for st in ("boot", "wake", "listening", "thinking", "speaking", "muted", "idle"):
                print(f"\nEstado -> {st}")
                leds.set_state(st)
                await asyncio.sleep(args.duration)
        finally:
            await leds.stop()

    asyncio.run(_demo())
    return 0


def cmd_test_audio(args: argparse.Namespace) -> int:
    cfg = load_satellite_config(args.config)
    engine = AudioEngine(cfg.audio)

    async def _demo() -> None:
        print("Reproduciendo chime de arranque Miku...")
        await engine.play_chime("boot")
        await asyncio.sleep(0.3)
        print("Reproduciendo chime de wake word...")
        await engine.play_chime("wake")
        await engine.close()

    asyncio.run(_demo())
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(
        prog="miku-satellite",
        description="Cliente ligero Alpine Linux / Simulador para Echo Dot Gen-3",
    )
    parser.add_argument("-c", "--config", default=None, help="Ruta a satellite.yaml")
    sub = parser.add_subparsers(dest="command", required=True)

    p_run = sub.add_parser("run", help="Inicia el demonio satélite y conecta a Miku-Brain")
    p_run.add_argument("-s", "--server", nargs="+", help="URL(s) WebSocket de Miku-Brain")
    p_run.add_argument("--id", help="Identificador único del Echo Dot")
    p_run.add_argument("--led-backend", choices=["auto", "is31fl3236_i2c", "sysfs", "terminal", "none"])
    p_run.add_argument("--audio-backend", choices=["alsa", "null"])
    p_run.add_argument("--debug", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_led = sub.add_parser("test-leds", help="Recorre animaciones en el anillo de 12 LEDs RGB")
    p_led.add_argument("--led-backend", choices=["auto", "is31fl3236_i2c", "sysfs", "terminal", "none"])
    p_led.add_argument("--duration", type=float, default=1.2)
    p_led.set_defaults(func=cmd_test_leds)

    p_aud = sub.add_parser("test-audio", help="Prueba los chimes y salida ALSA")
    p_aud.set_defaults(func=cmd_test_audio)

    args = parser.parse_args()
    raise SystemExit(args.func(args))


if __name__ == "__main__":
    main()
