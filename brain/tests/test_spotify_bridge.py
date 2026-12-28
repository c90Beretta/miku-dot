"""Tests for keyless Spotify Desktop Bridge (Spicetify WebSocket RPC + MPRIS helpers)."""

from __future__ import annotations

import asyncio
import json
import socket
from pathlib import Path

import httpx
import pytest
import uvicorn
import websockets
from miku_brain.config import BrainConfig, MediaConfig, STTConfig, TTSConfig, WakeWordConfig
from miku_brain.media.spotify_bridge import mpris_trackid_to_uri, normalize_spotify_uri
from miku_brain.server import create_app


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def test_spotify_uri_and_mpris_trackid_normalization():
    assert (
        normalize_spotify_uri("https://open.spotify.com/intl-es/album/4m2880jivSbbyEGAKfITCa?si=abc")
        == "spotify:album:4m2880jivSbbyEGAKfITCa"
    )
    assert (
        normalize_spotify_uri("https://open.spotify.com/track/69kOkLUCkxIZYexIgSG8rq")
        == "spotify:track:69kOkLUCkxIZYexIgSG8rq"
    )
    assert (
        normalize_spotify_uri("spotify:playlist:37i9dQZF1DXcBWIGoYBM5M")
        == "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M"
    )
    assert normalize_spotify_uri("just a song name") is None

    assert (
        mpris_trackid_to_uri("/com/spotify/track/69kOkLUCkxIZYexIgSG8rq")
        == "spotify:track:69kOkLUCkxIZYexIgSG8rq"
    )


@pytest.mark.asyncio
async def test_spicetify_websocket_rpc_search_album_and_play_without_api_key(tmp_path: Path):
    cfg = BrainConfig(
        wakeword=WakeWordConfig(engine="disabled"),
        stt=STTConfig(engine="mock"),
        tts=TTSConfig(engine="espeak"),
        media=MediaConfig(
            backend="auto",
            music_dir=str(tmp_path / "Music"),
            data_file=str(tmp_path / "media_store.json"),
            spotify_access_token="",  # Strictly NO Spotify Web API key!
        ),
        base_dir=tmp_path,
    )
    app = create_app(cfg)
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    srv_task = asyncio.create_task(server.serve())

    try:
        # Wait for uvicorn server startup
        for _ in range(40):
            if server.started:
                break
            await asyncio.sleep(0.05)
        assert server.started

        rpc_log: list[str] = []
        ws_url = f"ws://127.0.0.1:{port}/ws/spotify-bridge"

        async with websockets.connect(ws_url) as ws:
            await ws.send(json.dumps({"type": "hello", "client": "spicetify", "version": "2.40"}))
            await ws.send(
                json.dumps(
                    {
                        "type": "player_state",
                        "is_playing": True,
                        "volume": 80,
                        "track": {
                            "title": "Instant Crush",
                            "artist": "Daft Punk",
                            "album": "Random Access Memories",
                            "uri": "spotify:track:2cGxRwrMyEAp8dEbuZaVv6",
                            "duration_sec": 337,
                        },
                    }
                )
            )

            async def responder() -> None:
                async for raw in ws:
                    msg = json.loads(raw)
                    if msg.get("type") != "rpc":
                        continue
                    cmd = msg["cmd"]
                    rpc_log.append(cmd)
                    if cmd == "search":
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "rpc_result",
                                    "id": msg["id"],
                                    "ok": True,
                                    "items": [
                                        {
                                            "title": "Random Access Memories",
                                            "artist": "Daft Punk",
                                            "album": "Random Access Memories",
                                            "uri": "spotify:album:4m2880jivSbbyEGAKfITCa",
                                            "duration_sec": 0,
                                        }
                                    ],
                                }
                            )
                        )
                    elif cmd == "play_uri":
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "rpc_result",
                                    "id": msg["id"],
                                    "ok": True,
                                    "uri": msg["params"]["uri"],
                                }
                            )
                        )
                    elif cmd == "list_playlists":
                        await ws.send(
                            json.dumps(
                                {
                                    "type": "rpc_result",
                                    "id": msg["id"],
                                    "ok": True,
                                    "items": [
                                        {
                                            "id": "pl1",
                                            "name": "Mis Favoritas Spotify",
                                            "uri": "spotify:playlist:37i9dQZF1DXcBWIGoYBM5M",
                                            "tracks_total": 42,
                                        }
                                    ],
                                }
                            )
                        )

            resp_task = asyncio.create_task(responder())
            try:
                async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{port}", timeout=5.0) as http:
                    # 1. Play full album directly via keyless Spicetify bridge
                    r_alb = await http.post(
                        "/api/media/play",
                        json={"query": "Random Access Memories", "album": True},
                    )
                    assert r_alb.status_code == 200
                    body = r_alb.json()
                    assert body["ok"] is True
                    assert body["track"]["uri"] == "spotify:album:4m2880jivSbbyEGAKfITCa"

                    # 2. Play real Spotify playlist by name via Spicetify bridge
                    r_pl = await http.post(
                        "/api/playlists/Mis Favoritas Spotify/play",
                        json={"shuffle": True},
                    )
                    assert r_pl.status_code == 200
                    assert r_pl.json()["ok"] is True
                    assert "Spotify" in r_pl.json()["spoken"]
            finally:
                resp_task.cancel()
                try:
                    await resp_task
                except asyncio.CancelledError:
                    pass

        assert "search" in rpc_log
        assert "play_uri" in rpc_log
        assert "list_playlists" in rpc_log

        await asyncio.sleep(0.05)
        assert app.state.runtime.media.spotify.spicetify_connected is False
    finally:
        server.should_exit = True
        await srv_task
