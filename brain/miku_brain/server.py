"""FastAPI + WebSocket server and Control Center host for Miku-Brain."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Any

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles

from . import __version__
from .config import BrainConfig, LLMProfile, load_config
from .llm import LLMClient
from .media.manager import MediaManager
from .pipeline import SatelliteSession
from .protocol import (
    ConfigPatchRequest,
    JamAddRequest,
    JamJoinRequest,
    JamStartRequest,
    JamVoteRequest,
    LLMTestRequest,
    MediaPlayRequest,
    PlaylistCreateRequest,
    PlaylistPlayRequest,
    PlaylistTrackRequest,
    PromptRequest,
    TTSPreviewRequest,
    VolumeRequest,
)
from .skills.router import SkillRouter
from .skills.time_weather import fetch_weather, get_current_time_info
from .stt import STTEngine
from .tts_kokoro import KokoroTTSEngine, pcm16_to_wav
from .wakeword import WakeWordManager

logger = logging.getLogger("miku_brain.server")


class BrainRuntime:
    """Holds shared engines, active Echo Dot satellite sessions, and Web UI monitors."""

    def __init__(self, config: BrainConfig) -> None:
        self.cfg = config
        self.wake_manager = WakeWordManager(config)
        self.stt = STTEngine(config.stt)
        self.llm = LLMClient(config.llm)
        self.tts = KokoroTTSEngine(config)
        self.satellites: dict[str, SatelliteSession] = {}
        self.monitors: set[WebSocket] = set()
        self.recent_transcripts: list[dict[str, Any]] = []
        self.media = MediaManager(
            config,
            broadcast=self.broadcast_monitor,
            on_volume_sync=self.sync_satellites_volume,
        )
        self.skills = SkillRouter(config, self.media, self.llm)

    async def sync_satellites_volume(self, level: int) -> None:
        for sat in list(self.satellites.values()):
            await sat.set_volume(level)

    async def broadcast_monitor(self, payload: dict[str, Any]) -> None:
        if payload.get("type") == "transcript":
            self.recent_transcripts.append(payload)
            if len(self.recent_transcripts) > 60:
                self.recent_transcripts = self.recent_transcripts[-60:]

        dead: list[WebSocket] = []
        raw = json.dumps(payload, ensure_ascii=False)
        for ws in list(self.monitors):
            try:
                await ws.send_text(raw)
            except Exception:
                dead.append(ws)
        for ws in dead:
            self.monitors.discard(ws)

    def snapshot_status(self) -> dict[str, Any]:
        active_profile = self.cfg.llm.get_active_profile()
        return {
            "version": __version__,
            "engines": {
                "wakeword": {
                    "active": self.wake_manager.active_engine,
                    "keyword": self.cfg.wakeword.keyword,
                    "threshold": self.wake_manager.threshold,
                    "detail": self.wake_manager.status_detail,
                },
                "stt": {
                    "active": self.stt.active_engine,
                    "model": self.cfg.stt.model,
                    "language": self.cfg.stt.language,
                    "detail": self.stt.status_detail,
                },
                "tts": {
                    "active": self.tts.active_engine,
                    "voice": self.cfg.tts.voice,
                    "lang": self.cfg.tts.lang,
                    "speed": self.cfg.tts.speed,
                    "detail": self.tts.status_detail,
                    "voices": self.tts.list_voices(),
                },
                "llm": {
                    "active_profile": self.cfg.llm.active_profile,
                    "profile": active_profile.model_dump(),
                    "profiles": {k: v.model_dump() for k, v in self.cfg.llm.profiles.items()},
                    "system_prompt": self.cfg.llm.system_prompt,
                },
            },
            "weather": self.cfg.weather.model_dump(),
            "media": self.media.snapshot(),
            "satellites": [s.info.model_dump() for s in self.satellites.values()],
            "transcripts": self.recent_transcripts[-30:],
        }


def create_app(config: BrainConfig | None = None) -> FastAPI:
    cfg = config or load_config()
    runtime = BrainRuntime(cfg)

    app = FastAPI(title="Miku-Dot Brain", version=__version__)
    app.state.runtime = runtime

    app.add_middleware(
        CORSMiddleware,
        allow_origins=cfg.server.cors_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # ---- REST API ----

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        return {
            "ok": True,
            "version": __version__,
            "satellites_connected": len(runtime.satellites),
            "tts_engine": runtime.tts.active_engine,
            "wakeword_engine": runtime.wake_manager.active_engine,
        }

    @app.get("/api/status")
    async def status() -> dict[str, Any]:
        return runtime.snapshot_status()

    @app.patch("/api/config")
    async def patch_config(patch: ConfigPatchRequest) -> dict[str, Any]:
        if patch.upsert_llm_profile is not None:
            p = patch.upsert_llm_profile
            runtime.cfg.llm.profiles[p.id] = LLMProfile(
                label=p.label,
                base_url=p.base_url,
                model=p.model,
                api_key=p.api_key,
            )
            runtime.cfg.llm.active_profile = p.id

        if patch.active_llm_profile is not None:
            if patch.active_llm_profile not in runtime.cfg.llm.profiles:
                raise HTTPException(status_code=404, detail="LLM profile not found")
            runtime.cfg.llm.active_profile = patch.active_llm_profile

        if patch.system_prompt is not None:
            runtime.cfg.llm.system_prompt = patch.system_prompt

        if patch.tts_voice is not None:
            runtime.cfg.tts.voice = patch.tts_voice
        if patch.tts_lang is not None:
            runtime.cfg.tts.lang = patch.tts_lang
        if patch.tts_speed is not None:
            runtime.cfg.tts.speed = patch.tts_speed
        if patch.stt_language is not None:
            runtime.cfg.stt.language = patch.stt_language
        if patch.wakeword_threshold is not None:
            runtime.wake_manager.update_threshold(patch.wakeword_threshold)
        if patch.weather_default_city is not None:
            runtime.cfg.weather.default_city = patch.weather_default_city.strip()

        snapshot = runtime.snapshot_status()
        await runtime.broadcast_monitor({"type": "config_updated", "status": snapshot})
        return snapshot

    @app.post("/api/llm/test")
    async def test_llm(req: LLMTestRequest) -> dict[str, Any]:
        if req.base_url:
            prof = LLMProfile(
                label="Custom Test",
                base_url=req.base_url,
                model=req.model or "default",
                api_key=req.api_key or "local",
            )
        elif req.profile_id and req.profile_id in runtime.cfg.llm.profiles:
            prof = runtime.cfg.llm.profiles[req.profile_id]
        else:
            prof = runtime.cfg.llm.get_active_profile()
        return await runtime.llm.test_connection(prof)

    @app.post("/api/tts/preview")
    async def tts_preview(req: TTSPreviewRequest) -> Response:
        try:
            synth = await runtime.tts.synthesize(
                req.text,
                voice=req.voice,
                speed=req.speed,
                lang=req.lang,
            )
        except Exception as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        wav_bytes = pcm16_to_wav(synth.pcm16, synth.sample_rate)
        return Response(
            content=wav_bytes,
            media_type="audio/wav",
            headers={
                "X-Miku-TTS-Engine": synth.engine,
                "X-Miku-TTS-Voice": synth.voice,
            },
        )

    @app.post("/api/satellites/{satellite_id}/prompt")
    async def send_prompt(satellite_id: str, req: PromptRequest) -> dict[str, Any]:
        session = runtime.satellites.get(satellite_id)
        if not session:
            raise HTTPException(status_code=404, detail=f"Satellite '{satellite_id}' not connected")
        await session.submit_text_prompt(req.text)
        return {"ok": True, "satellite_id": satellite_id, "text": req.text}

    @app.post("/api/satellites/{satellite_id}/wake")
    async def trigger_wake(satellite_id: str) -> dict[str, Any]:
        session = runtime.satellites.get(satellite_id)
        if not session:
            raise HTTPException(status_code=404, detail=f"Satellite '{satellite_id}' not connected")
        await session.trigger_wake(keyword="miku", source="dashboard")
        return {"ok": True}

    @app.post("/api/satellites/{satellite_id}/interrupt")
    async def interrupt_satellite(satellite_id: str) -> dict[str, Any]:
        session = runtime.satellites.get(satellite_id)
        if not session:
            raise HTTPException(status_code=404, detail=f"Satellite '{satellite_id}' not connected")
        await session.interrupt()
        return {"ok": True}

    @app.post("/api/satellites/{satellite_id}/volume")
    async def set_volume(satellite_id: str, req: VolumeRequest) -> dict[str, Any]:
        session = runtime.satellites.get(satellite_id)
        if not session:
            raise HTTPException(status_code=404, detail=f"Satellite '{satellite_id}' not connected")
        await session.set_volume(req.level)
        return {"ok": True, "volume": session.info.volume}

    @app.delete("/api/satellites/{satellite_id}/history")
    async def clear_history(satellite_id: str) -> dict[str, Any]:
        runtime.llm.clear_history(satellite_id)
        return {"ok": True, "satellite_id": satellite_id}

    # ---- Smart-Speaker Skills: Time, Weather, Media, Albums, Playlists & Jam ----

    @app.get("/api/skills/time")
    async def skill_time() -> dict[str, Any]:
        return get_current_time_info(runtime.cfg.weather.timezone)

    @app.get("/api/skills/weather")
    async def skill_weather(city: str | None = None) -> dict[str, Any]:
        return await fetch_weather(city, runtime.cfg.weather)

    @app.get("/api/media/status")
    async def media_status() -> dict[str, Any]:
        await runtime.media.now_playing()
        return runtime.media.snapshot()

    @app.post("/api/media/play")
    async def media_play(req: MediaPlayRequest) -> dict[str, Any]:
        if req.album:
            return await runtime.media.play_album(req.query, added_by=req.added_by)
        return await runtime.media.play_query(req.query, added_by=req.added_by)

    @app.post("/api/media/pause")
    async def media_pause() -> dict[str, Any]:
        return await runtime.media.pause()

    @app.post("/api/media/resume")
    async def media_resume() -> dict[str, Any]:
        return await runtime.media.resume()

    @app.post("/api/media/stop")
    async def media_stop() -> dict[str, Any]:
        return await runtime.media.stop()

    @app.post("/api/media/next")
    async def media_next() -> dict[str, Any]:
        return await runtime.media.next_track()

    @app.post("/api/media/previous")
    async def media_previous() -> dict[str, Any]:
        return await runtime.media.previous_track()

    @app.post("/api/media/volume")
    async def media_volume(req: VolumeRequest) -> dict[str, Any]:
        return await runtime.media.set_volume(level=req.level)

    @app.get("/api/playlists")
    async def playlists_list() -> dict[str, Any]:
        return {"playlists": runtime.media.list_playlists()}

    @app.post("/api/playlists")
    async def playlists_create(req: PlaylistCreateRequest) -> dict[str, Any]:
        return await runtime.media.create_playlist(req.name, req.description)

    @app.delete("/api/playlists/{name}")
    async def playlists_delete(name: str) -> dict[str, Any]:
        return await runtime.media.delete_playlist(name)

    @app.post("/api/playlists/{name}/tracks")
    async def playlists_add_track(name: str, req: PlaylistTrackRequest) -> dict[str, Any]:
        return await runtime.media.add_to_playlist(name, track_query=req.query)

    @app.delete("/api/playlists/{name}/tracks/{track_id}")
    async def playlists_remove_track(name: str, track_id: str) -> dict[str, Any]:
        return await runtime.media.remove_from_playlist(name, track_id)

    @app.post("/api/playlists/{name}/play")
    async def playlists_play(name: str, req: PlaylistPlayRequest | None = None) -> dict[str, Any]:
        shuffle = req.shuffle if req else False
        return await runtime.media.play_playlist(name, shuffle=shuffle)

    @app.get("/api/jam")
    async def jam_status() -> dict[str, Any]:
        return {"jam": runtime.media.jam.model_dump() if runtime.media.jam else None, "media": runtime.media.snapshot()}

    @app.post("/api/jam/start")
    async def jam_start(req: JamStartRequest) -> dict[str, Any]:
        return await runtime.media.start_jam(theme=req.theme, host=req.host, llm_client=runtime.llm)

    @app.post("/api/jam/join")
    async def jam_join(req: JamJoinRequest) -> dict[str, Any]:
        return await runtime.media.join_jam(req.participant)

    @app.post("/api/jam/tracks")
    async def jam_add_track(req: JamAddRequest) -> dict[str, Any]:
        return await runtime.media.jam_add_track(req.query, added_by=req.added_by)

    @app.post("/api/jam/vote")
    async def jam_vote(req: JamVoteRequest) -> dict[str, Any]:
        return await runtime.media.jam_vote_track(req.track_id, voter=req.voter)

    @app.post("/api/jam/stop")
    async def jam_stop() -> dict[str, Any]:
        return await runtime.media.stop_jam()

    # ---- WebSocket: Echo Dot / LocalDot / Desktop Satellite ----

    @app.websocket("/ws/satellite/{satellite_id}")
    async def ws_satellite(websocket: WebSocket, satellite_id: str) -> None:
        await websocket.accept()
        logger.info("Satellite connected: %s", satellite_id)

        async def send_json(payload: dict[str, Any]) -> None:
            await websocket.send_text(json.dumps(payload, ensure_ascii=False))

        async def send_bytes(data: bytes) -> None:
            await websocket.send_bytes(data)

        # If a previous stale connection exists with same ID, close cleanly
        old = runtime.satellites.get(satellite_id)
        if old is not None:
            await old.close()

        session = SatelliteSession(
            satellite_id=satellite_id,
            config=runtime.cfg,
            wake_manager=runtime.wake_manager,
            stt=runtime.stt,
            llm=runtime.llm,
            tts=runtime.tts,
            send_json=send_json,
            send_bytes=send_bytes,
            broadcast=runtime.broadcast_monitor,
            media=runtime.media,
            skills=runtime.skills,
        )
        runtime.satellites[satellite_id] = session
        await runtime.broadcast_monitor(
            {"type": "satellite_connected", "satellite": session.info.model_dump()}
        )

        try:
            while True:
                message = await websocket.receive()
                if message["type"] == "websocket.disconnect":
                    break
                if message.get("bytes") is not None:
                    await session.handle_audio_chunk(message["bytes"])
                elif message.get("text") is not None:
                    try:
                        payload = json.loads(message["text"])
                    except json.JSONDecodeError:
                        continue
                    if isinstance(payload, dict):
                        await session.handle_control(payload)
        except WebSocketDisconnect:
            pass
        except Exception as exc:
            logger.warning("Satellite %s disconnected with error: %s", satellite_id, exc)
        finally:
            if runtime.satellites.get(satellite_id) is session:
                del runtime.satellites[satellite_id]
            await session.close()
            logger.info("Satellite disconnected: %s", satellite_id)

    # ---- WebSocket: Keyless Spicetify Bridge (Spotify Desktop -> Miku-Brain) ----

    @app.websocket("/ws/spotify-bridge")
    async def ws_spotify_bridge(websocket: WebSocket) -> None:
        await websocket.accept()
        await runtime.media.spotify.attach_spicetify(websocket)
        await runtime.broadcast_monitor({"type": "media_updated", "media": runtime.media.snapshot()})
        try:
            while True:
                raw = await websocket.receive_text()
                try:
                    payload = json.loads(raw)
                except json.JSONDecodeError:
                    continue
                if not isinstance(payload, dict):
                    continue
                pushed = runtime.media.spotify.handle_incoming_message(payload)
                if pushed is not None:
                    # Live Now Playing push from Spotify Desktop
                    tr_data = pushed.get("track")
                    if isinstance(tr_data, dict) and tr_data.get("title"):
                        from .media.models import Track

                        runtime.media.current_track = Track(
                            title=str(tr_data.get("title", "")),
                            artist=str(tr_data.get("artist", "Spotify")),
                            album=str(tr_data.get("album", "")),
                            duration_sec=int(tr_data.get("duration_sec", 0)),
                            source="spotify",
                            uri=str(tr_data.get("uri", "")),
                            thumbnail=str(tr_data.get("thumbnail", "")),
                            added_by="Spotify",
                        )
                        runtime.media.state = "playing" if pushed.get("is_playing") else "paused"
                        runtime.media.active_backend = "spotify:spicetify"
                    await runtime.broadcast_monitor(
                        {"type": "media_updated", "media": runtime.media.snapshot()}
                    )
        except WebSocketDisconnect:
            pass
        finally:
            await runtime.media.spotify.detach_spicetify(websocket)
            await runtime.broadcast_monitor({"type": "media_updated", "media": runtime.media.snapshot()})

    # ---- WebSocket: Control Center Live Monitor ----

    @app.websocket("/ws/monitor")
    async def ws_monitor(websocket: WebSocket) -> None:
        await websocket.accept()
        runtime.monitors.add(websocket)
        try:
            await websocket.send_text(
                json.dumps({"type": "snapshot", "status": runtime.snapshot_status()}, ensure_ascii=False)
            )
            while True:
                await websocket.receive_text()
        except WebSocketDisconnect:
            pass
        finally:
            runtime.monitors.discard(websocket)

    # ---- Static Web Control Center ----

    web_dir = Path(__file__).resolve().parent.parent / "web"
    if web_dir.exists():
        app.mount("/static", StaticFiles(directory=str(web_dir)), name="static")

        @app.get("/")
        async def index() -> FileResponse:
            return FileResponse(str(web_dir / "index.html"))

        @app.get("/jam")
        async def jam_room() -> FileResponse:
            return FileResponse(str(web_dir / "jam.html"))

    return app
