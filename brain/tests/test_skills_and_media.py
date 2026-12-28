"""Unit and integration tests for smart-speaker skills: time, weather, music, albums, playlists, volume, and Jam."""

from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from miku_brain.config import BrainConfig, MediaConfig, STTConfig, TTSConfig, WakeWordConfig
from miku_brain.llm import LLMClient
from miku_brain.media.manager import MediaManager
from miku_brain.media.models import Track
from miku_brain.server import create_app
from miku_brain.skills.router import SkillRouter
from miku_brain.skills.time_weather import get_current_time_info


def _make_config(tmp_path: Path) -> BrainConfig:
    return BrainConfig(
        wakeword=WakeWordConfig(engine="disabled"),
        stt=STTConfig(engine="mock"),
        tts=TTSConfig(engine="espeak"),
        media=MediaConfig(
            backend="auto",
            music_dir=str(tmp_path / "Music"),
            data_file=str(tmp_path / "media_store.json"),
            default_volume=60,
        ),
        base_dir=tmp_path,
    )


def test_time_and_date_spanish():
    info = get_current_time_info("auto")
    assert info["spoken_time"].startswith("Son ")
    assert info["spoken_date"].startswith("Hoy es ")
    assert ":" in info["time_24"]


@pytest.mark.asyncio
async def test_voice_router_covers_all_smart_speaker_intents(tmp_path: Path):
    cfg = _make_config(tmp_path)
    synced_volumes: list[int] = []

    async def on_vol(v: int) -> None:
        synced_volumes.append(v)

    media = MediaManager(cfg, on_volume_sync=on_vol)

    # Stub track search so tests never require network or external players
    async def fake_search(query: str, limit: int = 5, album_mode: bool = False, added_by: str = "Miku"):
        if album_mode:
            return [
                Track(title=f"Track {i} ({query})", artist="Daft Punk", album=query, source="queue", uri="", added_by=added_by)
                for i in range(1, 5)
            ]
        return [
            Track(title=query.title(), artist="Hatsune Miku", album="Singles", source="queue", uri="", added_by=added_by)
        ]

    media.search_tracks = fake_search  # type: ignore[method-assign]
    llm = LLMClient(cfg.llm)
    router = SkillRouter(cfg, media, llm)

    # 1. Time & Date
    r_time = await router.try_handle("Oye Miku, ¿qué hora es?")
    assert r_time and r_time.intent == "time"
    r_date = await router.try_handle("Miku qué día es hoy")
    assert r_date and r_date.intent == "date"

    # 2. Volume control
    r_vol = await router.try_handle("Miku pon el volumen al 45%")
    assert r_vol and r_vol.intent == "volume_set"
    assert media.volume == 45
    assert synced_volumes[-1] == 45

    r_up = await router.try_handle("sube el volumen")
    assert r_up and r_up.intent == "volume_up"
    assert media.volume == 60

    r_down = await router.try_handle("baja el volumen")
    assert r_down and r_down.intent == "volume_down"
    assert media.volume == 45

    # 3. Play song & Now Playing
    r_play = await router.try_handle("Miku pon World is Mine")
    assert r_play and r_play.intent == "play_song"
    assert media.state == "playing"

    r_np = await router.try_handle("¿qué canción está sonando?")
    assert r_np and r_np.intent == "now_playing"
    assert "World Is Mine" in r_np.spoken

    # 4. Pause / Resume / Stop
    r_pause = await router.try_handle("pausa la música")
    assert r_pause and r_pause.intent == "media_pause" and r_pause.keep_music_paused is True
    assert media.state == "paused"

    r_res = await router.try_handle("continúa la música")
    assert r_res and r_res.intent == "media_resume"
    assert media.state == "playing"

    # 5. Play full Album
    r_alb = await router.try_handle("Miku reproduce el álbum Random Access Memories")
    assert r_alb and r_alb.intent == "play_album"
    assert len(media.queue) == 3  # 1 playing + 3 remaining in queue

    r_next = await router.try_handle("siguiente canción")
    assert r_next and r_next.intent == "media_next"
    assert media.current_track and "Track 2" in media.current_track.title

    r_prev = await router.try_handle("canción anterior")
    assert r_prev and r_prev.intent == "media_previous"
    assert media.current_track and "Track 1" in media.current_track.title

    # 6. Playlists CRUD + Playback
    r_plc = await router.try_handle("crea una playlist llamada Gimnasio")
    assert r_plc and r_plc.intent == "playlist_create"

    r_pla = await router.try_handle("agrega esta canción a la playlist Gimnasio")
    assert r_pla and r_pla.intent == "playlist_add_current"

    r_pla2 = await router.try_handle("agrega Tell Your World a la playlist Gimnasio")
    assert r_pla2 and r_pla2.intent == "playlist_add_song"

    r_pll = await router.try_handle("qué playlists tengo")
    assert r_pll and r_pll.intent == "playlist_list" and "gimnasio" in r_pll.spoken.lower()

    r_plp = await router.try_handle("pon mi playlist Gimnasio en aleatorio")
    assert r_plp and r_plp.intent == "playlist_play"

    # 7. Collaborative Jam with voting priority
    r_jam = await router.try_handle("organiza una jam")
    assert r_jam and r_jam.intent == "jam_start"
    assert media.jam is not None and media.jam.active is True

    await media.jam_add_track("Cancion Uno", added_by="Ana")
    await media.jam_add_track("Cancion Dos", added_by="Luis")
    assert len(media.jam.queue) == 2
    second_id = media.jam.queue[1].id
    await media.jam_vote_track(second_id, voter="Ana")
    await media.jam_vote_track(second_id, voter="Carlos")
    # Cancion Dos now has 3 votes vs 1 vote -> moves to top of queue!
    assert media.jam.queue[0].id == second_id

    r_jnext = await router.try_handle("siguiente")
    assert r_jnext and "Cancion Dos" in r_jnext.spoken

    r_jstop = await router.try_handle("termina la jam")
    assert r_jstop and r_jstop.intent == "jam_stop"
    assert media.jam is None

    # 8. General conversation falls through to LLM (returns None)
    assert await router.try_handle("explícame la relatividad general en dos frases") is None


def test_rest_api_media_playlists_jam_and_guest_room(tmp_path: Path):
    cfg = _make_config(tmp_path)
    app = create_app(cfg)
    runtime = app.state.runtime

    async def fake_search(query: str, limit: int = 5, album_mode: bool = False, added_by: str = "Miku"):
        return [Track(title=query, artist="Test Artist", album="Test Album", source="queue", uri="", added_by=added_by)]

    runtime.media.search_tracks = fake_search  # type: ignore[method-assign]
    client = TestClient(app)

    assert client.get("/jam").status_code == 200
    assert client.get("/api/skills/time").status_code == 200

    # Create playlist, add song, play
    assert client.post("/api/playlists", json={"name": "Estudio"}).json()["ok"] is True
    assert client.post("/api/playlists/Estudio/tracks", json={"query": "Lo-Fi Beats"}).json()["ok"] is True
    assert client.post("/api/playlists/Estudio/play", json={"shuffle": False}).json()["ok"] is True

    # Start Jam via API, join as friend, add track, vote, stop
    j = client.post("/api/jam/start", json={"theme": "", "host": "Brayan"}).json()
    assert j["ok"] is True
    assert j["jam"]["code"].startswith("MIKU-")
    assert client.post("/api/jam/join", json={"participant": "Sofia"}).json()["ok"] is True
    added = client.post("/api/jam/tracks", json={"query": "Instant Crush", "added_by": "Sofia"}).json()
    assert added["ok"] is True
    assert client.post("/api/jam/stop").json()["ok"] is True
