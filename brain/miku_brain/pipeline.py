"""Full-duplex voice pipeline state machine per connected Echo Dot satellite."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from .config import BrainConfig
from .llm import LLMClient, SentenceAccumulator
from .media.manager import MediaManager
from .protocol import PipelineState, SatelliteInfo, make_state_msg
from .skills.router import SkillRouter
from .stt import STTEngine
from .tts_kokoro import KokoroTTSEngine
from .vad import UtteranceEndpointDetector, pcm16_normalized_level
from .wakeword import WakeWordManager

logger = logging.getLogger("miku_brain.pipeline")

SendJsonFn = Callable[[dict[str, Any]], Awaitable[None]]
SendBytesFn = Callable[[bytes], Awaitable[None]]
BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]


class SatelliteSession:
    """Manages audio ingestion, wake word, VAD, STT, streaming LLM, and Kokoro TTS for one Dot."""

    def __init__(
        self,
        satellite_id: str,
        config: BrainConfig,
        wake_manager: WakeWordManager,
        stt: STTEngine,
        llm: LLMClient,
        tts: KokoroTTSEngine,
        send_json: SendJsonFn,
        send_bytes: SendBytesFn,
        broadcast: BroadcastFn,
        media: MediaManager | None = None,
        skills: SkillRouter | None = None,
    ) -> None:
        self.cfg = config
        self.info = SatelliteInfo(
            satellite_id=satellite_id,
            connected_at=time.time(),
            last_seen=time.time(),
        )
        self._wake = wake_manager.create_session()
        self._vad = UtteranceEndpointDetector(config.vad)
        self._stt = stt
        self._llm = llm
        self._tts = tts
        self._media = media
        self._skills = skills
        self._send_json = send_json
        self._send_bytes = send_bytes
        self._broadcast = broadcast

        self._active_task: asyncio.Task[None] | None = None
        self._last_rms_broadcast: float = 0.0
        self._closed: bool = False

    async def set_state(self, state: PipelineState, detail: str = "") -> None:
        self.info.state = state
        msg = make_state_msg(state, detail)
        if not self._closed:
            try:
                await self._send_json(msg)
            except Exception:
                pass
        await self._broadcast(
            {
                "type": "satellite_state",
                "satellite_id": self.info.satellite_id,
                **msg,
            }
        )

    async def handle_hello(self, payload: dict[str, Any]) -> None:
        self.info.hardware = str(payload.get("hardware", self.info.hardware))
        self.info.os = str(payload.get("os", self.info.os))
        self.info.sample_rate = int(payload.get("sample_rate", self.info.sample_rate))
        self.info.channels = int(payload.get("channels", self.info.channels))
        self.info.led_count = int(payload.get("led_count", self.info.led_count))
        caps = payload.get("capabilities")
        if isinstance(caps, list):
            self.info.capabilities = [str(c) for c in caps]
        self.info.last_seen = time.time()
        await self.set_state(PipelineState.IDLE, "Listo — di 'Miku'")
        await self._broadcast({"type": "satellite_connected", "satellite": self.info.model_dump()})

    async def handle_control(self, payload: dict[str, Any]) -> None:
        self.info.last_seen = time.time()
        msg_type = payload.get("type", "")

        if msg_type == "hello":
            await self.handle_hello(payload)
        elif msg_type == "ping":
            await self._send_json({"type": "pong", "ts": payload.get("ts", time.time())})
        elif msg_type == "wake_local":
            keyword = str(payload.get("keyword", self.cfg.wakeword.keyword))
            await self.trigger_wake(keyword=keyword, source="local_satellite")
        elif msg_type == "button":
            await self._handle_button(
                str(payload.get("button", "")), bool(payload.get("pressed", True))
            )
        elif msg_type == "interrupt":
            await self.interrupt()
        elif msg_type == "text_prompt":
            text = str(payload.get("text", "")).strip()
            if text:
                await self.submit_text_prompt(text)

    async def _handle_button(self, button: str, pressed: bool) -> None:
        if not pressed:
            return
        if button == "action":
            if self.info.state in (PipelineState.SPEAKING, PipelineState.THINKING):
                await self.interrupt()
            elif not self.info.muted:
                await self.trigger_wake(keyword="button", source="action_button")
        elif button == "mute":
            self.info.muted = not self.info.muted
            if self.info.muted:
                await self.interrupt(to_state=PipelineState.MUTED)
            else:
                await self.set_state(PipelineState.IDLE, "Micrófono reactivado")
        elif button == "vol_up":
            await self.set_volume(min(100, self.info.volume + 10))
        elif button == "vol_down":
            await self.set_volume(max(0, self.info.volume - 10))

    async def set_volume(self, level: int) -> None:
        self.info.volume = max(0, min(100, int(level)))
        await self._send_json({"type": "volume", "level": self.info.volume})
        await self._broadcast(
            {
                "type": "satellite_volume",
                "satellite_id": self.info.satellite_id,
                "level": self.info.volume,
            }
        )

    async def trigger_wake(self, keyword: str = "miku", source: str = "wakeword") -> None:
        if self.info.muted:
            return
        if self.info.state in (PipelineState.THINKING, PipelineState.SPEAKING):
            await self.interrupt()

        self.info.wake_count += 1
        logger.info("[%s] Wake triggered (%s via %s)", self.info.satellite_id, keyword, source)
        if self._media is not None:
            await self._media.duck_for_voice()
        await self.set_state(PipelineState.WAKE, f"Activado: {keyword}")
        self._vad.start_listening()
        await self.set_state(PipelineState.LISTENING, "Escuchando...")

    async def interrupt(self, to_state: PipelineState = PipelineState.IDLE) -> None:
        if self._active_task and not self._active_task.done():
            self._active_task.cancel()
            try:
                await self._active_task
            except asyncio.CancelledError:
                pass
            except Exception:
                pass
        self._active_task = None
        self._vad.reset()
        self._wake.reset()
        if not self._closed:
            try:
                await self._send_json({"type": "tts_end", "interrupted": True})
            except Exception:
                pass
        await self.set_state(to_state, "Interrumpido" if to_state == PipelineState.IDLE else "Silenciado")

    async def handle_audio_chunk(self, pcm_bytes: bytes) -> None:
        self.info.last_seen = time.time()
        if self.info.muted or not pcm_bytes:
            return

        # Broadcast throttled audio level for the UI ring visualizer (~15 Hz)
        level = pcm16_normalized_level(pcm_bytes)
        self.info.last_rms = level
        now = time.monotonic()
        if now - self._last_rms_broadcast >= 0.065:
            self._last_rms_broadcast = now
            await self._broadcast(
                {
                    "type": "audio_level",
                    "satellite_id": self.info.satellite_id,
                    "level": round(level, 3),
                }
            )

        if self.info.state == PipelineState.IDLE:
            self._vad.feed_ambient(pcm_bytes)
            event = self._wake.process_pcm16(pcm_bytes, sample_rate=self.info.sample_rate)
            if event.detected:
                await self.trigger_wake(keyword=event.keyword, source=event.engine)
            return

        if self.info.state == PipelineState.LISTENING:
            vad_res = self._vad.feed_listening(pcm_bytes)
            if vad_res.utterance_complete:
                if vad_res.speech_detected and vad_res.audio_bytes:
                    self._launch_turn(self._process_utterance_audio(vad_res.audio_bytes))
                else:
                    if self._media is not None:
                        await self._media.unduck_after_voice()
                    await self.set_state(PipelineState.IDLE, "Sin voz detectada")

    async def submit_text_prompt(self, text: str) -> None:
        """Bypass STT and run LLM -> Kokoro TTS directly (ideal for web testing/automation)."""
        if self._active_task and not self._active_task.done():
            await self.interrupt()
        self._launch_turn(self._respond_to_text(text))

    def _launch_turn(self, coro) -> None:
        self._active_task = asyncio.create_task(self._run_guarded(coro))

    async def _run_guarded(self, coro) -> None:
        try:
            await coro
        except asyncio.CancelledError:
            logger.debug("[%s] Pipeline turn cancelled", self.info.satellite_id)
            raise
        except Exception as exc:
            logger.exception("[%s] Pipeline error: %s", self.info.satellite_id, exc)
            await self.set_state(PipelineState.ERROR, str(exc)[:180])
            await asyncio.sleep(2.5)
            if not self._closed and not self.info.muted:
                await self.set_state(PipelineState.IDLE, "Listo — di 'Miku'")

    async def _process_utterance_audio(self, pcm_bytes: bytes) -> None:
        await self.set_state(PipelineState.THINKING, "Transcribiendo voz...")
        text = await self._stt.transcribe(pcm_bytes, sample_rate=self.info.sample_rate)
        if not text:
            await self.set_state(PipelineState.IDLE, "No entendí nada, di 'Miku' de nuevo")
            return
        await self._respond_to_text(text)

    async def _respond_to_text(self, user_text: str) -> None:
        t0 = time.perf_counter()
        await self._emit_transcript("user", user_text, final=True)
        target_sr = self.cfg.tts.output_sample_rate
        keep_paused = False

        # 1. Check built-in smart-speaker skills first (time, weather, music, playlists, jam, volume)
        skill_res = None
        if self._skills is not None:
            skill_res = await self._skills.try_handle(
                user_text, satellite_id=self.info.satellite_id
            )

        if skill_res is not None and skill_res.handled:
            keep_paused = skill_res.keep_music_paused
            await self.set_state(PipelineState.SPEAKING, f"Skill: {skill_res.intent}")
            await self._speak_sentence(skill_res.spoken, target_sr)
            await self._emit_transcript("assistant", skill_res.spoken, final=True)
            await self._send_json({"type": "tts_end", "interrupted": False})
            elapsed_ms = int((time.perf_counter() - t0) * 1000)
            logger.info(
                "[%s] Skill '%s' complete in %dms",
                self.info.satellite_id,
                skill_res.intent,
                elapsed_ms,
            )
            self._wake.reset()
            if self._media is not None and not keep_paused:
                await self._media.unduck_after_voice()
            await self.set_state(PipelineState.IDLE, f"Listo ({elapsed_ms} ms)")
            return

        # 2. Fall back to the user's configured AI server (Laptop or Desktop PC)
        await self.set_state(
            PipelineState.THINKING,
            f"Consultando {self.cfg.llm.get_active_profile().label}...",
        )

        accumulator = SentenceAccumulator()
        full_chunks: list[str] = []
        started_speaking = False

        async for token in self._llm.stream_reply(self.info.satellite_id, user_text):
            full_chunks.append(token)
            sentences = accumulator.push(token)
            for sentence in sentences:
                if not started_speaking:
                    started_speaking = True
                    await self.set_state(PipelineState.SPEAKING, "Respondiendo con Kokoro...")
                await self._speak_sentence(sentence, target_sr)

        tail = accumulator.flush()
        if tail:
            if not started_speaking:
                started_speaking = True
                await self.set_state(PipelineState.SPEAKING, "Respondiendo con Kokoro...")
            await self._speak_sentence(tail, target_sr)

        full_reply = "".join(full_chunks).strip()
        if full_reply:
            await self._emit_transcript("assistant", full_reply, final=True)

        if started_speaking:
            await self._send_json({"type": "tts_end", "interrupted": False})

        elapsed_ms = int((time.perf_counter() - t0) * 1000)
        logger.info("[%s] Turn complete in %dms", self.info.satellite_id, elapsed_ms)
        self._wake.reset()
        if self._media is not None and not keep_paused:
            await self._media.unduck_after_voice()
        await self.set_state(PipelineState.IDLE, f"Listo ({elapsed_ms} ms)")

    async def _speak_sentence(self, sentence: str, target_sr: int) -> None:
        synth = await self._tts.synthesize(sentence, target_sample_rate=target_sr)
        if not synth.pcm16:
            return
        await self._send_json(
            {
                "type": "tts_start",
                "sample_rate": synth.sample_rate,
                "channels": 1,
                "format": "pcm_s16le",
                "voice": synth.voice,
                "engine": synth.engine,
                "sentence": sentence,
            }
        )
        # Stream in 4096-byte chunks so playback starts smoothly without blocking WS loop
        chunk_size = 4096
        pcm = synth.pcm16
        for i in range(0, len(pcm), chunk_size):
            await self._send_bytes(pcm[i : i + chunk_size])
            await asyncio.sleep(0)

    async def _emit_transcript(self, role: str, text: str, final: bool = True) -> None:
        msg = {
            "type": "transcript",
            "satellite_id": self.info.satellite_id,
            "role": role,
            "text": text,
            "final": final,
            "ts": time.time(),
        }
        if not self._closed:
            try:
                await self._send_json(msg)
            except Exception:
                pass
        await self._broadcast(msg)

    async def close(self) -> None:
        self._closed = True
        if self._active_task and not self._active_task.done():
            self._active_task.cancel()
        await self._broadcast(
            {"type": "satellite_disconnected", "satellite_id": self.info.satellite_id}
        )
