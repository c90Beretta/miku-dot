"""Resilient WebSocket satellite client with Laptop <-> Desktop PC failover."""

from __future__ import annotations

import asyncio
import json
import logging
import time
from typing import Any

import websockets

from .audio import AudioEngine, pcm16_rms_fast, set_alsa_volume
from .buttons import ButtonListener
from .config import SatelliteConfig
from .led_ring import LedRingController

logger = logging.getLogger("miku_satellite.client")


class MikuSatelliteClient:
    """Connects an Echo Dot Gen-3 (or desktop simulator) to Miku-Brain."""

    def __init__(self, config: SatelliteConfig) -> None:
        self.cfg = config
        self.leds = LedRingController(config.led_ring)
        self.audio = AudioEngine(config.audio)
        self.buttons = ButtonListener(config.buttons, self._on_button_event)
        self._ws: Any = None
        self._running = False
        self._muted = False
        self._server_idx = 0

    def _next_ws_url(self) -> str:
        base = self.cfg.brain_servers[self._server_idx % len(self.cfg.brain_servers)].rstrip("/")
        self._server_idx += 1
        return f"{base}/ws/satellite/{self.cfg.satellite_id}"

    async def _send_json(self, payload: dict[str, Any]) -> None:
        if self._ws is not None:
            try:
                await self._ws.send(json.dumps(payload, ensure_ascii=False))
            except Exception:
                pass

    async def _on_button_event(self, button: str, pressed: bool) -> None:
        logger.info("Physical button: %s (%s)", button, "down" if pressed else "up")
        if pressed and button == "mute":
            self._muted = not self._muted
            self.leds.set_state("muted" if self._muted else "idle")
        await self._send_json({"type": "button", "button": button, "pressed": pressed})

    async def run(self) -> None:
        self._running = True
        await self.leds.start()
        self.leds.set_state("boot")
        await self.buttons.start()
        await self.audio.start_capture()
        await self.audio.play_chime("boot")

        try:
            while self._running:
                url = self._next_ws_url()
                logger.info("Connecting to Miku-Brain at %s ...", url)
                try:
                    async with websockets.connect(
                        url,
                        ping_interval=20,
                        ping_timeout=20,
                        max_size=4 * 1024 * 1024,
                    ) as ws:
                        self._ws = ws
                        logger.info("Connected to %s", url)
                        await self._send_hello()
                        await self._run_session_loops(ws)
                except asyncio.CancelledError:
                    break
                except Exception as exc:
                    logger.warning("Connection to %s lost/failed: %s", url, exc)
                    self._ws = None
                    self.leds.set_state("error")
                    await asyncio.sleep(self.cfg.reconnect_delay_seconds)
        finally:
            await self.close()

    async def _send_hello(self) -> None:
        caps = ["speaker"]
        if self.leds.backend.name != "none":
            caps.append(f"led_ring:{self.leds.backend.name}")
        if self.cfg.buttons.backend != "disabled":
            caps.append("buttons")
        await self._send_json(
            {
                "type": "hello",
                "satellite_id": self.cfg.satellite_id,
                "hardware": self.cfg.hardware,
                "os": self.cfg.os_name,
                "sample_rate": self.cfg.audio.sample_rate,
                "channels": self.cfg.audio.channels,
                "led_count": self.cfg.led_ring.led_count,
                "capabilities": caps,
            }
        )

    async def _run_session_loops(self, ws: Any) -> None:
        sender = asyncio.create_task(self._audio_uplink_loop(ws))
        heartbeat = asyncio.create_task(self._heartbeat_loop(ws))
        receiver = asyncio.create_task(self._downlink_loop(ws))

        done, pending = await asyncio.wait(
            {sender, heartbeat, receiver},
            return_when=asyncio.FIRST_COMPLETED,
        )
        for task in pending:
            task.cancel()
        for task in done:
            exc = task.exception()
            if exc and not isinstance(exc, asyncio.CancelledError):
                raise exc

    async def _audio_uplink_loop(self, ws: Any) -> None:
        gate = self.cfg.audio.local_rms_gate
        while self._running:
            chunk = await self.audio.read_chunk()
            if chunk is None:
                await asyncio.sleep(0.05)
                continue
            if self._muted:
                continue
            if self.cfg.audio.mute_mic_while_speaking and self.audio.is_speaking:
                continue
            if gate > 0 and pcm16_rms_fast(chunk) < gate:
                continue
            await ws.send(chunk)

    async def _heartbeat_loop(self, ws: Any) -> None:
        while self._running:
            await asyncio.sleep(self.cfg.heartbeat_interval_seconds)
            await ws.send(json.dumps({"type": "ping", "ts": time.time()}))

    async def _downlink_loop(self, ws: Any) -> None:
        async for message in ws:
            if isinstance(message, bytes):
                await self.audio.write_playback_chunk(message)
                continue
            try:
                data = json.loads(message)
            except json.JSONDecodeError:
                continue

            mtype = data.get("type", "")
            if mtype == "state":
                state = str(data.get("state", "idle"))
                self.leds.set_state(state)
                if state == "wake":
                    await self.audio.play_chime("wake")
            elif mtype == "tts_start":
                sr = int(data.get("sample_rate", 24000))
                await self.audio.start_playback_stream(sr)
            elif mtype == "tts_end":
                interrupted = bool(data.get("interrupted", False))
                await self.audio.finish_playback_stream(interrupted=interrupted)
            elif mtype == "volume":
                level = int(data.get("level", 75))
                set_alsa_volume(level)
                self.leds.flash_volume(level)
            elif mtype == "transcript":
                role = data.get("role", "")
                text = data.get("text", "")
                logger.info("[%s] %s", role.upper(), text)

    async def close(self) -> None:
        self._running = False
        await self.buttons.stop()
        await self.audio.close()
        await self.leds.stop()
