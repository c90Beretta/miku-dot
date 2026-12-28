"""Unified Media Manager: Now Playing, MPRIS/Spotify, yt-dlp/local playback, Albums, Playlists & Jam."""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import secrets
import shutil
import subprocess
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import httpx

from ..config import BrainConfig
from .models import JamSession, Playlist, Track
from .spotify_bridge import SpotifyDesktopBridge, normalize_spotify_uri

logger = logging.getLogger("miku_brain.media")

AUDIO_EXTS = frozenset({".mp3", ".flac", ".ogg", ".opus", ".wav", ".m4a", ".aac"})

BroadcastFn = Callable[[dict[str, Any]], Awaitable[None]]
VolumeSyncFn = Callable[[int], Awaitable[None]]


def _slug(text: str) -> str:
    return re.sub(r"\s+", " ", text.strip().lower())


class MediaManager:
    """Manages music playback, Now Playing state, Albums, Playlists, Volume, and collaborative Jams."""

    def __init__(
        self,
        config: BrainConfig,
        broadcast: BroadcastFn | None = None,
        on_volume_sync: VolumeSyncFn | None = None,
    ) -> None:
        self.cfg = config
        self._broadcast = broadcast
        self._on_volume_sync = on_volume_sync
        self.spotify = SpotifyDesktopBridge()

        self.store_path: Path = config.resolve_path(config.media.data_file)
        self.music_dir: Path = Path(config.media.music_dir).expanduser()

        self.state: str = "stopped"  # playing | paused | stopped
        self.active_backend: str = "none"
        self.current_track: Track | None = None
        self.queue: list[Track] = []
        self.history: list[Track] = []
        self.playlists: dict[str, Playlist] = {}
        self.jam: JamSession | None = None
        self.volume: int = config.media.default_volume
        self.shuffle: bool = False
        self.repeat: bool = False

        # Internal audio player subprocess (ffplay) for direct local playback
        self._player_proc: asyncio.subprocess.Process | None = None
        self._watch_task: asyncio.Task[None] | None = None
        self._paused_for_wake: bool = False
        self._paused_via_mpris: bool = False

        self._load_store()

    # ---------------- Persistence ----------------

    def _load_store(self) -> None:
        if not self.store_path.exists():
            return
        try:
            raw = json.loads(self.store_path.read_text(encoding="utf-8"))
            for p_raw in raw.get("playlists", []):
                pl = Playlist.model_validate(p_raw)
                self.playlists[_slug(pl.name)] = pl
            self.volume = int(raw.get("volume", self.volume))
            if raw.get("jam"):
                jam = JamSession.model_validate(raw["jam"])
                if jam.active:
                    self.jam = jam
        except Exception as exc:
            logger.warning("Failed loading media store %s: %s", self.store_path, exc)

    def _save_store(self) -> None:
        try:
            self.store_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {
                "volume": self.volume,
                "playlists": [p.model_dump() for p in self.playlists.values()],
                "jam": self.jam.model_dump() if self.jam else None,
            }
            self.store_path.write_text(
                json.dumps(payload, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except Exception as exc:
            logger.warning("Failed saving media store %s: %s", self.store_path, exc)

    async def _emit_update(self) -> None:
        if self._broadcast is not None:
            await self._broadcast({"type": "media_updated", "media": self.snapshot()})

    # ---------------- MPRIS (Spotify / VLC / Browser on Linux) ----------------

    def _has_playerctl(self) -> bool:
        return shutil.which("playerctl") is not None

    def _mpris_cmd(self, *args: str) -> tuple[bool, str]:
        if not self._has_playerctl():
            return False, ""
        proc = subprocess.run(
            ["playerctl", *args],
            capture_output=True,
            text=True,
            timeout=2.5,
        )
        return proc.returncode == 0, proc.stdout.strip()

    def get_mpris_now_playing(self) -> tuple[str, Track] | None:
        """Query active MPRIS desktop player (Spotify, browser, VLC, etc.)."""
        ok, status = self._mpris_cmd("status")
        if not ok or status.lower() not in ("playing", "paused"):
            return None
        ok_meta, raw = self._mpris_cmd(
            "metadata",
            "--format",
            "{{title}}\t{{artist}}\t{{album}}\t{{mpris:artUrl}}\t{{playerName}}",
        )
        if not ok_meta or not raw:
            return None
        parts = raw.split("\t")
        title = parts[0].strip() if len(parts) > 0 else ""
        artist = parts[1].strip() if len(parts) > 1 else ""
        album = parts[2].strip() if len(parts) > 2 else ""
        art = parts[3].strip() if len(parts) > 3 else ""
        player = parts[4].strip() if len(parts) > 4 else "mpris"
        if not title:
            return None
        track = Track(
            title=title,
            artist=artist or player,
            album=album,
            source="mpris",
            uri=f"mpris://{player}",
            thumbnail=art,
            added_by=player,
        )
        return status.lower(), track

    # ---------------- Local Music Library Scanner ----------------

    def search_local_library(self, query: str, limit: int = 10, album_mode: bool = False) -> list[Track]:
        if not self.music_dir.exists():
            return []
        q_tokens = [tok for tok in _slug(query).split() if len(tok) > 1]
        if not q_tokens:
            return []

        scored: list[tuple[int, Path]] = []
        for path in self.music_dir.rglob("*"):
            if not path.is_file() or path.suffix.lower() not in AUDIO_EXTS:
                continue
            rel = str(path.relative_to(self.music_dir)).lower()
            hits = sum(1 for tok in q_tokens if tok in rel)
            if album_mode:
                # Prefer matching parent directory (album folder)
                parent_hits = sum(1 for tok in q_tokens if tok in path.parent.name.lower())
                hits += parent_hits * 2
            if hits > 0:
                scored.append((hits, path))

        scored.sort(key=lambda pair: (-pair[0], str(pair[1])))
        tracks: list[Track] = []
        for _score, path in scored[:limit]:
            rel_parts = path.relative_to(self.music_dir).parts
            artist = rel_parts[0] if len(rel_parts) >= 3 else "Biblioteca local"
            album = rel_parts[-2] if len(rel_parts) >= 2 else ""
            tracks.append(
                Track(
                    title=path.stem,
                    artist=artist,
                    album=album,
                    source="local",
                    uri=str(path),
                    added_by="Biblioteca",
                )
            )
        return tracks

    # ---------------- yt-dlp / Spotify Search ----------------

    async def search_tracks(
        self,
        query: str,
        limit: int = 5,
        album_mode: bool = False,
        added_by: str = "Miku",
    ) -> list[Track]:
        # 1. Keyless Spotify Desktop Bridge (Spicetify RPC or direct spotify: URI)
        if self.spotify.spicetify_connected or normalize_spotify_uri(query):
            sp_desk = await self.spotify.search(
                query,
                kind="album" if album_mode else "track",
                limit=limit,
                added_by=added_by,
            )
            if sp_desk:
                return sp_desk

        # 2. Local music library (~/Music)
        local_hits = self.search_local_library(query, limit=limit, album_mode=album_mode)
        if local_hits and (album_mode or len(local_hits) >= 1):
            for t in local_hits:
                t.added_by = added_by
            return local_hits

        # 3. Optional Spotify Web API (only if user explicitly configured an access token)
        if self.cfg.media.spotify_access_token:
            sp_hits = await self._search_spotify(query, limit=limit, album_mode=album_mode, added_by=added_by)
            if sp_hits:
                return sp_hits

        # 4. Fallback: yt-dlp streaming audio
        return await asyncio.to_thread(
            self._search_ytdlp_sync, query, limit, album_mode, added_by
        )

    async def _search_spotify(
        self, query: str, limit: int, album_mode: bool, added_by: str
    ) -> list[Track]:
        token = self.cfg.media.spotify_access_token
        headers = {"Authorization": f"Bearer {token}"}
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                if album_mode:
                    resp = await client.get(
                        "https://api.spotify.com/v1/search",
                        headers=headers,
                        params={"q": query, "type": "album", "limit": 1},
                    )
                    resp.raise_for_status()
                    albums = resp.json().get("albums", {}).get("items", [])
                    if not albums:
                        return []
                    alb = albums[0]
                    alb_id = alb["id"]
                    alb_name = alb["name"]
                    art = (alb.get("images") or [{}])[0].get("url", "")
                    tr_resp = await client.get(
                        f"https://api.spotify.com/v1/albums/{alb_id}/tracks",
                        headers=headers,
                        params={"limit": max(limit, 12)},
                    )
                    tr_resp.raise_for_status()
                    items = tr_resp.json().get("items", [])
                    return [
                        Track(
                            title=it["name"],
                            artist=", ".join(a["name"] for a in it.get("artists", [])),
                            album=alb_name,
                            duration_sec=int(it.get("duration_ms", 0) // 1000),
                            source="spotify",
                            uri=it["uri"],
                            thumbnail=art,
                            added_by=added_by,
                        )
                        for it in items
                    ]
                else:
                    resp = await client.get(
                        "https://api.spotify.com/v1/search",
                        headers=headers,
                        params={"q": query, "type": "track", "limit": limit},
                    )
                    resp.raise_for_status()
                    items = resp.json().get("tracks", {}).get("items", [])
                    return [
                        Track(
                            title=it["name"],
                            artist=", ".join(a["name"] for a in it.get("artists", [])),
                            album=it.get("album", {}).get("name", ""),
                            duration_sec=int(it.get("duration_ms", 0) // 1000),
                            source="spotify",
                            uri=it["uri"],
                            thumbnail=(it.get("album", {}).get("images") or [{}])[0].get("url", ""),
                            added_by=added_by,
                        )
                        for it in items
                    ]
        except Exception as exc:
            logger.warning("Spotify search failed: %s", exc)
            return []

    def _search_ytdlp_sync(
        self, query: str, limit: int, album_mode: bool, added_by: str
    ) -> list[Track]:
        try:
            import yt_dlp
        except ImportError:
            logger.warning("yt-dlp not installed; cannot resolve streaming track '%s'", query)
            return [
                Track(
                    title=query,
                    artist="Búsqueda en cola",
                    album=query if album_mode else "",
                    source="queue",
                    uri="",
                    added_by=added_by,
                )
            ]

        search_q = f"{query} full album" if album_mode else query
        opts: dict[str, Any] = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": "in_playlist",
            "default_search": f"ytsearch{max(1, limit)}",
            "noplaylist": not album_mode,
        }
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(search_q, download=False)
        except Exception as exc:
            logger.warning("yt-dlp search failed for '%s': %s", query, exc)
            return []

        entries = info.get("entries") if isinstance(info, dict) else None
        if not entries and isinstance(info, dict) and info.get("title"):
            entries = [info]
        if not entries:
            return []

        results: list[Track] = []
        for ent in entries[:limit]:
            if not isinstance(ent, dict):
                continue
            url = ent.get("webpage_url") or ent.get("url") or ""
            if url and not url.startswith("http"):
                url = f"https://www.youtube.com/watch?v={url}"
            results.append(
                Track(
                    title=str(ent.get("title") or query),
                    artist=str(ent.get("uploader") or ent.get("channel") or "YouTube Audio"),
                    album=query if album_mode else "",
                    duration_sec=int(ent.get("duration") or 0),
                    source="ytdlp",
                    uri=url,
                    thumbnail=str(ent.get("thumbnail") or ""),
                    added_by=added_by,
                )
            )
        return results

    def _resolve_stream_url_sync(self, uri: str) -> str:
        if not uri or not uri.startswith("http"):
            return uri
        try:
            import yt_dlp

            opts = {
                "quiet": True,
                "no_warnings": True,
                "format": "bestaudio/best",
                "noplaylist": True,
            }
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(uri, download=False)
                return str(info.get("url") or uri)
        except Exception as exc:
            logger.warning("Failed resolving direct audio stream URL: %s", exc)
            return uri

    # ---------------- Playback Engine ----------------

    async def _stop_local_player(self) -> None:
        if self._watch_task and not self._watch_task.done():
            self._watch_task.cancel()
            try:
                await self._watch_task
            except asyncio.CancelledError:
                pass
        self._watch_task = None

        proc = self._player_proc
        self._player_proc = None
        if proc is not None and proc.returncode is None:
            try:
                proc.terminate()
                await asyncio.wait_for(proc.wait(), timeout=2.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    async def _start_track(self, track: Track) -> None:
        await self._stop_local_player()
        if self.current_track is not None:
            self.history.append(self.current_track)
            if len(self.history) > 50:
                self.history = self.history[-50:]

        self.current_track = track
        self.state = "playing"

        # Route to keyless Spotify Desktop (Spicetify / MPRIS playerctl) first!
        if track.source == "spotify" and track.uri.startswith("spotify:"):
            if self.spotify.spicetify_connected or self.spotify.is_mpris_spotify_running():
                ok = await self.spotify.play_uri(track.uri, shuffle=self.shuffle)
                if ok:
                    self.active_backend = f"spotify:{self.spotify.mode}"
                    await self._emit_update()
                    return
            if self.cfg.media.spotify_access_token:
                self.active_backend = "spotify:web_api"
                await self._spotify_play_uri(track.uri)
                await self._emit_update()
                return

        # Play local file or resolved yt-dlp audio stream with ffplay
        media_input = track.uri
        if track.source == "ytdlp" and media_input.startswith("http"):
            media_input = await asyncio.to_thread(self._resolve_stream_url_sync, media_input)

        if media_input and shutil.which("ffplay"):
            self.active_backend = "ffplay"
            vol = max(0, min(100, self.volume))
            cmd = [
                "ffplay",
                "-nodisp",
                "-autoexit",
                "-loglevel",
                "quiet",
                "-volume",
                str(vol),
                media_input,
            ]
            self._player_proc = await asyncio.create_subprocess_exec(
                *cmd,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
            )
            self._watch_task = asyncio.create_task(self._watch_track_end(self._player_proc))
        else:
            self.active_backend = "virtual"

        await self._emit_update()

    async def _watch_track_end(self, proc: asyncio.subprocess.Process) -> None:
        try:
            rc = await proc.wait()
            if self._player_proc is proc and self.state == "playing" and rc == 0:
                await self.next_track()
        except asyncio.CancelledError:
            pass

    async def _spotify_play_uri(self, uri: str) -> None:
        headers = {"Authorization": f"Bearer {self.cfg.media.spotify_access_token}"}
        params = {}
        if self.cfg.media.spotify_device_id:
            params["device_id"] = self.cfg.media.spotify_device_id
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                await client.put(
                    "https://api.spotify.com/v1/me/player/play",
                    headers=headers,
                    params=params,
                    json={"uris": [uri]},
                )
        except Exception as exc:
            logger.warning("Spotify playback trigger failed: %s", exc)

    # ---------------- Public Media Controls ----------------

    async def now_playing(self) -> dict[str, Any]:
        # Check live Spicetify / Spotify Desktop state first when active
        if self.spotify.mode != "offline" and self.active_backend in ("none", "mpris", "spotify:spicetify", "spotify:mpris"):
            sp_np = await self.spotify.get_now_playing()
            if sp_np is not None:
                m_state, tr = sp_np
                self.current_track = tr
                self.state = m_state
                self.active_backend = f"spotify:{self.spotify.mode}"
                alb = f", del álbum {tr.album}" if tr.album else ""
                estado = "Está sonando en Spotify" if m_state == "playing" else "Tienes en pausa en Spotify"
                return {
                    "playing": m_state == "playing",
                    "state": m_state,
                    "backend": self.active_backend,
                    "track": tr.model_dump(),
                    "spoken": f"{estado}: {tr.title} de {tr.artist}{alb}.",
                }

        # Prefer active internal playback; otherwise check generic desktop MPRIS (VLC/Browser)
        if self.state in ("playing", "paused") and self.current_track is not None:
            tr = self.current_track
            alb = f", del álbum {tr.album}" if tr.album else ""
            estado = "Sonando ahora" if self.state == "playing" else "En pausa"
            return {
                "playing": self.state == "playing",
                "state": self.state,
                "backend": self.active_backend,
                "track": tr.model_dump(),
                "spoken": f"{estado}: {tr.title} de {tr.artist}{alb}.",
            }

        mpris = self.get_mpris_now_playing()
        if mpris is not None:
            m_state, tr = mpris
            self.current_track = tr
            self.state = m_state
            self.active_backend = "mpris"
            alb = f", del álbum {tr.album}" if tr.album else ""
            estado = "Está sonando" if m_state == "playing" else "Tienes en pausa"
            return {
                "playing": m_state == "playing",
                "state": m_state,
                "backend": "mpris",
                "track": tr.model_dump(),
                "spoken": f"{estado} {tr.title} de {tr.artist}{alb}.",
            }

        return {
            "playing": False,
            "state": "stopped",
            "backend": "none",
            "track": None,
            "spoken": "No hay ninguna canción sonando ahora mismo. Puedes pedirme una canción, un álbum o iniciar una jam.",
        }

    async def play_query(self, query: str, added_by: str = "Voz") -> dict[str, Any]:
        tracks = await self.search_tracks(query, limit=3, album_mode=False, added_by=added_by)
        if not tracks:
            return {
                "ok": False,
                "spoken": f"No encontré resultados para {query}.",
            }
        first = tracks[0]
        await self._start_track(first)
        return {
            "ok": True,
            "track": first.model_dump(),
            "spoken": f"Reproduciendo {first.title} de {first.artist}.",
        }

    async def play_album(self, album_query: str, added_by: str = "Voz") -> dict[str, Any]:
        tracks = await self.search_tracks(album_query, limit=8, album_mode=True, added_by=added_by)
        if not tracks:
            return {
                "ok": False,
                "spoken": f"No encontré el álbum {album_query}.",
            }
        first = tracks[0]
        rest = tracks[1:]
        self.queue = rest + self.queue
        await self._start_track(first)
        extra = f" con {len(tracks)} pistas en cola" if len(tracks) > 1 else ""
        return {
            "ok": True,
            "album": album_query,
            "tracks_count": len(tracks),
            "track": first.model_dump(),
            "spoken": f"Poniendo el álbum {album_query}{extra}, empezando por {first.title}.",
        }

    async def pause(self) -> dict[str, Any]:
        if self._player_proc is not None and self._player_proc.returncode is None:
            # SIGSTOP pauses ffplay cleanly without losing position
            try:
                import signal

                self._player_proc.send_signal(signal.SIGSTOP)
                self.state = "paused"
                await self._emit_update()
                return {"ok": True, "state": "paused", "spoken": "Música en pausa."}
            except Exception:
                await self._stop_local_player()
                self.state = "paused"
                await self._emit_update()
                return {"ok": True, "state": "paused", "spoken": "Música pausada."}

        if self.spotify.mode != "offline" and await self.spotify.pause():
            self.state = "paused"
            await self._emit_update()
            return {"ok": True, "state": "paused", "spoken": "Música en pausa."}

        if self._has_playerctl() and self.get_mpris_now_playing():
            self._mpris_cmd("pause")
            self.state = "paused"
            await self._emit_update()
            return {"ok": True, "state": "paused", "spoken": "Música en pausa."}

        self.state = "paused"
        await self._emit_update()
        return {"ok": True, "state": "paused", "spoken": "Pausado."}

    async def resume(self) -> dict[str, Any]:
        if self._player_proc is not None and self._player_proc.returncode is None:
            try:
                import signal

                self._player_proc.send_signal(signal.SIGCONT)
                self.state = "playing"
                await self._emit_update()
                return {"ok": True, "state": "playing", "spoken": "Continuando la música."}
            except Exception:
                pass

        if self.current_track is not None and self.active_backend in ("ffplay", "virtual"):
            await self._start_track(self.current_track)
            return {"ok": True, "state": "playing", "spoken": f"Reanudando {self.current_track.title}."}

        if self.spotify.mode != "offline" and await self.spotify.play():
            self.state = "playing"
            await self._emit_update()
            return {"ok": True, "state": "playing", "spoken": "Reproduciendo música en Spotify."}

        if self._has_playerctl():
            ok, _ = self._mpris_cmd("play")
            if ok:
                self.state = "playing"
                await self._emit_update()
                return {"ok": True, "state": "playing", "spoken": "Reproduciendo música."}

        # If queue or Jam has items, start the next track
        if self._active_queue():
            return await self.next_track()

        return {"ok": False, "state": self.state, "spoken": "No hay música en cola para reproducir."}

    async def stop(self) -> dict[str, Any]:
        await self._stop_local_player()
        if self._has_playerctl() and self.get_mpris_now_playing():
            self._mpris_cmd("stop")
        self.state = "stopped"
        await self._emit_update()
        return {"ok": True, "state": "stopped", "spoken": "Música detenida."}

    def _active_queue(self) -> list[Track]:
        if self.jam and self.jam.active and self.jam.queue:
            return self.jam.queue
        return self.queue

    async def next_track(self) -> dict[str, Any]:
        # If collaborative Jam is active and has queued tracks, pick highest-voted track!
        if self.jam and self.jam.active and self.jam.queue:
            self.jam.queue.sort(key=lambda t: -t.votes)
            nxt = self.jam.queue.pop(0)
            self._save_store()
            await self._start_track(nxt)
            return {
                "ok": True,
                "track": nxt.model_dump(),
                "spoken": f"Siguiente en la jam: {nxt.title} de {nxt.artist}.",
            }

        if self.queue:
            idx = random.randrange(len(self.queue)) if self.shuffle else 0
            nxt = self.queue.pop(idx)
            await self._start_track(nxt)
            return {
                "ok": True,
                "track": nxt.model_dump(),
                "spoken": f"Siguiente canción: {nxt.title} de {nxt.artist}.",
            }

        if self.spotify.mode != "offline" and await self.spotify.next_track():
            await asyncio.sleep(0.25)
            np_info = await self.now_playing()
            await self._emit_update()
            return {"ok": True, "spoken": f"Siguiente canción. {np_info['spoken']}"}

        if self._has_playerctl() and self.get_mpris_now_playing():
            self._mpris_cmd("next")
            await asyncio.sleep(0.25)
            np_info = await self.now_playing()
            await self._emit_update()
            return {"ok": True, "spoken": f"Siguiente canción. {np_info['spoken']}"}

        await self._stop_local_player()
        self.state = "stopped"
        await self._emit_update()
        return {"ok": False, "spoken": "No hay más canciones en la cola."}

    async def previous_track(self) -> dict[str, Any]:
        if self.history:
            prev = self.history.pop()
            if self.current_track is not None:
                self.queue.insert(0, self.current_track)
            await self._start_track(prev)
            return {
                "ok": True,
                "track": prev.model_dump(),
                "spoken": f"Volviendo a {prev.title} de {prev.artist}.",
            }

        if self.spotify.mode != "offline" and await self.spotify.previous_track():
            await asyncio.sleep(0.25)
            np_info = await self.now_playing()
            await self._emit_update()
            return {"ok": True, "spoken": f"Canción anterior. {np_info['spoken']}"}

        if self._has_playerctl() and self.get_mpris_now_playing():
            self._mpris_cmd("previous")
            await asyncio.sleep(0.25)
            np_info = await self.now_playing()
            await self._emit_update()
            return {"ok": True, "spoken": f"Canción anterior. {np_info['spoken']}"}

        return {"ok": False, "spoken": "No hay una canción anterior en el historial."}

    # ---------------- Ducking for "Miku" Wake Word ----------------

    async def duck_for_voice(self) -> None:
        """Temporarily pause active music when user says 'Miku'."""
        if not self.cfg.media.duck_on_wake:
            return
        if self.state == "playing" and self._player_proc is not None:
            self._paused_for_wake = True
            self._paused_via_mpris = False
            await self.pause()
            return
        mpris = self.get_mpris_now_playing()
        if mpris is not None and mpris[0] == "playing":
            self._paused_for_wake = True
            self._paused_via_mpris = True
            self._mpris_cmd("pause")

    async def unduck_after_voice(self) -> None:
        """Resume music smoothly after Kokoro finishes speaking."""
        if not self._paused_for_wake:
            return
        was_mpris = self._paused_via_mpris
        self._paused_for_wake = False
        self._paused_via_mpris = False
        if was_mpris:
            self._mpris_cmd("play")
        elif self.state == "paused":
            await self.resume()

    # ---------------- Volume Control ----------------

    async def set_volume(self, level: int | None = None, delta: int | None = None) -> dict[str, Any]:
        target = self.volume
        if level is not None:
            target = level
        elif delta is not None:
            target = self.volume + delta
        self.volume = max(0, min(100, int(target)))
        self._save_store()

        # Sync host OS mixer (PipeWire / PulseAudio / ALSA)
        if shutil.which("wpctl"):
            subprocess.run(
                ["wpctl", "set-volume", "@DEFAULT_AUDIO_SINK@", f"{self.volume}%"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
        elif shutil.which("pactl"):
            subprocess.run(
                ["pactl", "set-sink-volume", "@DEFAULT_SINK@", f"{self.volume}%"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )

        # Sync Spotify Desktop volume when active
        if self.spotify.mode != "offline":
            await self.spotify.set_volume(self.volume)

        # Sync Echo Dot hardware satellites (ALSA + 12-LED volume arc!)
        if self._on_volume_sync is not None:
            await self._on_volume_sync(self.volume)

        await self._emit_update()
        return {
            "ok": True,
            "volume": self.volume,
            "spoken": f"Volumen al {self.volume} por ciento.",
        }

    # ---------------- Playlists CRUD & Playback ----------------

    def list_playlists(self) -> list[dict[str, Any]]:
        return [p.model_dump() for p in self.playlists.values()]

    async def create_playlist(self, name: str, description: str = "") -> dict[str, Any]:
        key = _slug(name)
        if not key:
            return {"ok": False, "spoken": "Necesito un nombre para crear la playlist."}
        if key in self.playlists:
            return {
                "ok": True,
                "playlist": self.playlists[key].model_dump(),
                "spoken": f"La playlist {self.playlists[key].name} ya existe.",
            }
        pl = Playlist(name=name.strip(), description=description.strip())
        self.playlists[key] = pl
        self._save_store()
        if self.spotify.spicetify_connected:
            await self.spotify.create_spotify_playlist(pl.name)
        await self._emit_update()
        return {
            "ok": True,
            "playlist": pl.model_dump(),
            "spoken": f"Playlist {pl.name} creada.",
        }

    async def delete_playlist(self, name: str) -> dict[str, Any]:
        key = _slug(name)
        pl = self.playlists.pop(key, None)
        if pl is None:
            return {"ok": False, "spoken": f"No encontré la playlist {name}."}
        self._save_store()
        await self._emit_update()
        return {"ok": True, "spoken": f"Playlist {pl.name} eliminada."}

    async def add_to_playlist(
        self,
        playlist_name: str,
        track_query: str | None = None,
        track: Track | None = None,
    ) -> dict[str, Any]:
        key = _slug(playlist_name)
        pl = self.playlists.get(key)
        if pl is None:
            pl = Playlist(name=playlist_name.strip())
            self.playlists[key] = pl

        chosen = track
        if chosen is None and track_query:
            hits = await self.search_tracks(track_query, limit=1, added_by="Playlist")
            if hits:
                chosen = hits[0]
            else:
                chosen = Track(title=track_query, artist="Personalizada", source="queue")
        elif chosen is None:
            np = await self.now_playing()
            if np.get("track"):
                chosen = Track.model_validate(np["track"])

        if chosen is None:
            return {
                "ok": False,
                "spoken": "No hay ninguna canción sonando ni especificaste qué canción agregar.",
            }

        pl.tracks.append(chosen)
        pl.updated_at = time.time()
        self._save_store()
        await self._emit_update()
        return {
            "ok": True,
            "playlist": pl.model_dump(),
            "track": chosen.model_dump(),
            "spoken": f"Agregué {chosen.title} a tu playlist {pl.name}.",
        }

    async def remove_from_playlist(self, playlist_name: str, track_id_or_title: str) -> dict[str, Any]:
        key = _slug(playlist_name)
        pl = self.playlists.get(key)
        if pl is None:
            return {"ok": False, "spoken": f"No encontré la playlist {playlist_name}."}
        needle = _slug(track_id_or_title)
        before = len(pl.tracks)
        pl.tracks = [
            t for t in pl.tracks if t.id != track_id_or_title and needle not in _slug(t.title)
        ]
        if len(pl.tracks) == before:
            return {"ok": False, "spoken": f"No encontré {track_id_or_title} en {pl.name}."}
        pl.updated_at = time.time()
        self._save_store()
        await self._emit_update()
        return {"ok": True, "playlist": pl.model_dump(), "spoken": f"Canción quitada de {pl.name}."}

    async def play_playlist(self, playlist_name: str, shuffle: bool = False) -> dict[str, Any]:
        key = _slug(playlist_name)
        pl = self.playlists.get(key)
        if pl is None:
            # Fuzzy substring fallback
            for k, candidate in self.playlists.items():
                if key in k or k in key:
                    pl = candidate
                    break
        if pl is None and self.spotify.spicetify_connected:
            # Also search user's real Spotify playlists via Spicetify (zero API key!)
            sp_pls = await self.spotify.list_spotify_playlists()
            for cand in sp_pls:
                cname = _slug(str(cand.get("name", "")))
                if key == cname or key in cname or cname in key:
                    uri = str(cand.get("uri", ""))
                    if uri and await self.spotify.play_uri(uri, shuffle=shuffle):
                        self.state = "playing"
                        self.active_backend = "spotify:spicetify"
                        await self._emit_update()
                        modo = " en modo aleatorio" if shuffle else ""
                        return {
                            "ok": True,
                            "spoken": f"Reproduciendo tu playlist de Spotify {cand['name']}{modo}.",
                        }
        if pl is None:
            return {"ok": False, "spoken": f"No encontré ninguna playlist llamada {playlist_name}."}
        if not pl.tracks:
            return {"ok": False, "spoken": f"La playlist {pl.name} está vacía."}

        tracks = list(pl.tracks)
        self.shuffle = shuffle
        if shuffle:
            random.shuffle(tracks)
        first = tracks[0]
        self.queue = tracks[1:]
        await self._start_track(first)
        modo = " en modo aleatorio" if shuffle else ""
        return {
            "ok": True,
            "playlist": pl.model_dump(),
            "spoken": f"Reproduciendo tu playlist {pl.name}{modo}, empezando por {first.title}.",
        }

    # ---------------- Collaborative Jam Sessions ----------------

    async def start_jam(
        self,
        theme: str = "",
        host: str = "Anfitrión",
        llm_client: Any = None,
        seed_tracks: list[str] | None = None,
    ) -> dict[str, Any]:
        code = f"MIKU-{secrets.token_hex(2).upper()}"
        jam_name = f"Jam de {theme.strip()}" if theme.strip() else "Miku Jam en Vivo"
        jam = JamSession(
            code=code,
            name=jam_name,
            theme=theme.strip(),
            host=host,
            active=True,
            participants=[host],
        )
        self.jam = jam

        # Auto-curate starter songs using seed_tracks, LLM DJ, or yt-dlp mix search
        queries: list[str] = list(seed_tracks or [])
        if not queries and theme.strip() and llm_client is not None:
            queries = await self._ai_curate_jam_tracks(theme.strip(), llm_client)

        if queries:
            for q in queries[:6]:
                hits = await self.search_tracks(q, limit=1, added_by="Miku DJ")
                if hits:
                    jam.queue.append(hits[0])
                else:
                    jam.queue.append(Track(title=q, artist=theme or "Jam Mix", source="queue", added_by="Miku DJ"))
        elif theme.strip():
            hits = await self.search_tracks(f"{theme} mix canciones", limit=5, added_by="Miku DJ")
            jam.queue.extend(hits)

        self._save_store()

        # Start playing first Jam track automatically if queue isn't empty
        started_msg = ""
        if jam.queue:
            first = jam.queue.pop(0)
            await self._start_track(first)
            started_msg = f" Arrancamos con {first.title}."

        await self._emit_update()
        return {
            "ok": True,
            "jam": jam.model_dump(),
            "join_path": "/jam",
            "spoken": (
                f"Listo, inicié {jam.name} con el código {code}. "
                f"Tus invitados pueden entrar a la sala web en /jam para agregar y votar canciones.{started_msg}"
            ),
        }

    async def _ai_curate_jam_tracks(self, theme: str, llm_client: Any) -> list[str]:
        """Ask the configured Laptop/Desktop AI server for 5 tracks matching the Jam vibe."""
        prompt = (
            f"Sugiere exactamente 5 canciones ideales para una jam de '{theme}'. "
            "Responde SOLO con una canción por línea en formato 'Artista - Canción', "
            "sin numeración ni comentarios extra."
        )
        try:
            chunks: list[str] = []
            async for tok in llm_client.stream_reply("miku-jam-dj", prompt):
                chunks.append(tok)
            raw = "".join(chunks)
            lines = [
                re.sub(r"^[\d\.\-\*\)\s]+", "", ln).strip()
                for ln in raw.splitlines()
                if ln.strip()
            ]
            return [ln for ln in lines if len(ln) >= 4][:5]
        except Exception as exc:
            logger.info("AI DJ curation skipped (LLM offline): %s", exc)
            return []

    async def join_jam(self, participant: str) -> dict[str, Any]:
        if not self.jam or not self.jam.active:
            return {"ok": False, "spoken": "No hay una jam activa en este momento."}
        name = participant.strip() or "Invitado"
        if name not in self.jam.participants:
            self.jam.participants.append(name)
            self._save_store()
            await self._emit_update()
        return {"ok": True, "jam": self.jam.model_dump()}

    async def jam_add_track(self, query: str, added_by: str = "Invitado") -> dict[str, Any]:
        if not self.jam or not self.jam.active:
            await self.start_jam(theme="", host=added_by)
        assert self.jam is not None
        if added_by not in self.jam.participants:
            self.jam.participants.append(added_by)
        hits = await self.search_tracks(query, limit=1, added_by=added_by)
        track = (
            hits[0]
            if hits
            else Track(title=query, artist="Petición Jam", source="queue", added_by=added_by)
        )
        track.votes = 1
        track.voters = [added_by]
        self.jam.queue.append(track)
        self._save_store()
        if self.state == "stopped":
            first = self.jam.queue.pop(0)
            await self._start_track(first)
        elif self.spotify.spicetify_connected and track.uri.startswith("spotify:track:"):
            await self.spotify.add_to_queue(track.uri)
        await self._emit_update()
        return {
            "ok": True,
            "track": track.model_dump(),
            "jam": self.jam.model_dump(),
            "spoken": f"Agregué {track.title} a la cola de la jam.",
        }

    async def jam_vote_track(self, track_id: str, voter: str = "Invitado") -> dict[str, Any]:
        if not self.jam or not self.jam.active:
            return {"ok": False, "spoken": "No hay una jam activa."}
        for tr in self.jam.queue:
            if tr.id == track_id:
                if voter not in tr.voters:
                    tr.voters.append(voter)
                    tr.votes += 1
                self.jam.queue.sort(key=lambda t: -t.votes)
                self._save_store()
                await self._emit_update()
                return {"ok": True, "jam": self.jam.model_dump()}
        return {"ok": False, "spoken": "Canción no encontrada en la cola de la jam."}

    async def stop_jam(self) -> dict[str, Any]:
        if not self.jam:
            return {"ok": False, "spoken": "No había ninguna jam activa."}
        name = self.jam.name
        self.jam.active = False
        self.jam = None
        self._save_store()
        await self._emit_update()
        return {"ok": True, "spoken": f"Sesión {name} finalizada."}

    # ---------------- Snapshot for Control Center & Jam Room ----------------

    def snapshot(self) -> dict[str, Any]:
        return {
            "state": self.state,
            "backend": self.active_backend,
            "spotify": self.spotify.status_snapshot(),
            "volume": self.volume,
            "shuffle": self.shuffle,
            "repeat": self.repeat,
            "current_track": self.current_track.model_dump() if self.current_track else None,
            "queue": [t.model_dump() for t in self.queue],
            "playlists": self.list_playlists(),
            "jam": self.jam.model_dump() if self.jam else None,
        }
