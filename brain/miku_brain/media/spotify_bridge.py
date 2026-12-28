"""Keyless Spotify Desktop Bridge: Spicetify WebSocket RPC + MPRIS (`playerctl`) fallback.

Allows Miku-Brain to search songs/albums/playlists, queue tracks, manage real
Spotify playlists, control playback, and route audio to Echo Dot (via librespot
Spotify Connect or Bluetooth A2DP) with ZERO Spotify Developer API keys.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import shutil
import subprocess
import uuid
from typing import Any

from fastapi import WebSocket

from .models import Track

logger = logging.getLogger("miku_brain.spotify_bridge")

_SPOTIFY_URL_RE = re.compile(
    r"open\.spotify\.com/(?:intl-[a-z-]+/)?(track|album|playlist|artist)/([A-Za-z0-9]{22})"
)
_SPOTIFY_URI_RE = re.compile(r"^spotify:(track|album|playlist|artist):([A-Za-z0-9]{22})$")


def normalize_spotify_uri(raw: str) -> str | None:
    """Convert a Spotify web URL or URI into canonical `spotify:<type>:<id>`."""
    s = raw.strip()
    if _SPOTIFY_URI_RE.match(s):
        return s
    m = _SPOTIFY_URL_RE.search(s)
    if m:
        return f"spotify:{m.group(1)}:{m.group(2)}"
    return None


def mpris_trackid_to_uri(trackid: str) -> str:
    """Convert Spotify MPRIS trackid (`/com/spotify/track/<id>`) to `spotify:track:<id>`."""
    s = trackid.strip()
    if s.startswith("spotify:"):
        return s
    m = re.search(r"/(track|episode|local)/([A-Za-z0-9]+)$", s)
    if m:
        return f"spotify:{m.group(1)}:{m.group(2)}"
    return s


class SpotifyDesktopBridge:
    """Coordinates live Spicetify WebSocket RPC and Linux MPRIS (`playerctl -p spotify`)."""

    def __init__(self) -> None:
        self._ws: WebSocket | None = None
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}
        self.spicetify_connected: bool = False
        self.spicetify_info: dict[str, Any] = {}
        self.last_push_state: dict[str, Any] = {}

    # ---------------- Spicetify WebSocket RPC ----------------

    @property
    def mode(self) -> str:
        if self.spicetify_connected and self._ws is not None:
            return "spicetify"
        if self.is_mpris_spotify_running():
            return "mpris"
        return "offline"

    async def attach_spicetify(self, ws: WebSocket) -> None:
        self._ws = ws
        self.spicetify_connected = True
        logger.info("Spicetify Miku-Bridge connected!")

    async def detach_spicetify(self, ws: WebSocket) -> None:
        if self._ws is ws:
            self._ws = None
            self.spicetify_connected = False
            for fut in self._pending.values():
                if not fut.done():
                    fut.set_exception(ConnectionError("Spicetify bridge disconnected"))
            self._pending.clear()
            logger.info("Spicetify Miku-Bridge disconnected.")

    def handle_incoming_message(self, payload: dict[str, Any]) -> dict[str, Any] | None:
        """Process RPC replies or live playback state pushes from miku-bridge.js."""
        mtype = payload.get("type", "")
        if mtype == "hello":
            self.spicetify_info = payload
            return None
        if mtype == "rpc_result":
            req_id = str(payload.get("id", ""))
            fut = self._pending.pop(req_id, None)
            if fut is not None and not fut.done():
                fut.set_result(payload)
            return None
        if mtype == "player_state":
            self.last_push_state = payload
            return payload
        return None

    async def rpc(self, cmd: str, params: dict[str, Any] | None = None, timeout: float = 8.0) -> dict[str, Any]:
        if not self.spicetify_connected or self._ws is None:
            return {"ok": False, "error": "Spicetify bridge not connected"}

        req_id = uuid.uuid4().hex[:10]
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[dict[str, Any]] = loop.create_future()
        self._pending[req_id] = fut

        try:
            await self._ws.send_text(
                json.dumps({"type": "rpc", "id": req_id, "cmd": cmd, "params": params or {}})
            )
            return await asyncio.wait_for(fut, timeout=timeout)
        except TimeoutError:
            self._pending.pop(req_id, None)
            return {"ok": False, "error": f"Spicetify RPC '{cmd}' timed out"}
        except Exception as exc:
            self._pending.pop(req_id, None)
            return {"ok": False, "error": str(exc)}

    # ---------------- MPRIS (`playerctl`) Fallback ----------------

    def _find_spotify_player(self) -> str | None:
        if not shutil.which("playerctl"):
            return None
        try:
            proc = subprocess.run(
                ["playerctl", "-l"],
                capture_output=True,
                text=True,
                timeout=2.0,
            )
            if proc.returncode != 0:
                return None
            for name in proc.stdout.splitlines():
                clean = name.strip()
                if clean.lower().startswith("spotify"):
                    return clean
        except Exception:
            return None
        return None

    def is_mpris_spotify_running(self) -> bool:
        return self._find_spotify_player() is not None

    def _mpris(self, *args: str) -> tuple[bool, str]:
        player = self._find_spotify_player()
        if not player:
            return False, ""
        try:
            proc = subprocess.run(
                ["playerctl", "-p", player, *args],
                capture_output=True,
                text=True,
                timeout=2.5,
            )
            return proc.returncode == 0, proc.stdout.strip()
        except Exception:
            return False, ""

    def mpris_now_playing(self) -> tuple[str, Track] | None:
        ok, status = self._mpris("status")
        if not ok or status.lower() not in ("playing", "paused"):
            return None
        ok_m, raw = self._mpris(
            "metadata",
            "--format",
            "{{title}}\t{{artist}}\t{{album}}\t{{mpris:artUrl}}\t{{mpris:trackid}}\t{{mpris:length}}",
        )
        if not ok_m or not raw:
            return None
        parts = raw.split("\t")
        title = parts[0].strip() if len(parts) > 0 else ""
        if not title:
            return None
        artist = parts[1].strip() if len(parts) > 1 else "Spotify"
        album = parts[2].strip() if len(parts) > 2 else ""
        art = parts[3].strip() if len(parts) > 3 else ""
        raw_id = parts[4].strip() if len(parts) > 4 else ""
        dur_us = int(parts[5]) if len(parts) > 5 and parts[5].isdigit() else 0
        uri = mpris_trackid_to_uri(raw_id) if raw_id else ""
        return (
            status.lower(),
            Track(
                title=title,
                artist=artist or "Spotify",
                album=album,
                duration_sec=dur_us // 1_000_000,
                source="spotify",
                uri=uri,
                thumbnail=art,
                added_by="Spotify",
            ),
        )

    # ---------------- High-Level Unified Operations ----------------

    async def get_now_playing(self) -> tuple[str, Track] | None:
        if self.spicetify_connected:
            res = await self.rpc("now_playing")
            if res.get("ok") and res.get("track"):
                t = res["track"]
                st = "playing" if res.get("is_playing") else "paused"
                return (
                    st,
                    Track(
                        title=str(t.get("title", "")),
                        artist=str(t.get("artist", "Spotify")),
                        album=str(t.get("album", "")),
                        duration_sec=int(t.get("duration_sec", 0)),
                        source="spotify",
                        uri=str(t.get("uri", "")),
                        thumbnail=str(t.get("thumbnail", "")),
                        added_by="Spotify",
                    ),
                )
        return self.mpris_now_playing()

    async def search(
        self,
        query: str,
        kind: str = "track",
        limit: int = 5,
        added_by: str = "Spotify",
    ) -> list[Track]:
        # Direct Spotify URI or open.spotify.com link works even without Spicetify!
        direct_uri = normalize_spotify_uri(query)
        if direct_uri:
            return [
                Track(
                    title=query,
                    artist="Spotify",
                    album=query if ":album:" in direct_uri else "",
                    source="spotify",
                    uri=direct_uri,
                    added_by=added_by,
                )
            ]

        if self.spicetify_connected:
            res = await self.rpc("search", {"query": query, "kind": kind, "limit": limit})
            if res.get("ok"):
                tracks: list[Track] = []
                for it in res.get("items") or []:
                    tracks.append(
                        Track(
                            title=str(it.get("title", query)),
                            artist=str(it.get("artist", "Spotify")),
                            album=str(it.get("album", "")),
                            duration_sec=int(it.get("duration_sec", 0)),
                            source="spotify",
                            uri=str(it.get("uri", "")),
                            thumbnail=str(it.get("thumbnail", "")),
                            added_by=added_by,
                        )
                    )
                return tracks
        return []

    async def play_uri(self, uri: str, shuffle: bool | None = None) -> bool:
        if self.spicetify_connected:
            res = await self.rpc("play_uri", {"uri": uri, "shuffle": shuffle})
            if res.get("ok"):
                return True
        ok, _ = self._mpris("open", uri)
        if ok:
            return True
        if shutil.which("xdg-open") and uri.startswith("spotify:"):
            subprocess.Popen(
                ["xdg-open", uri],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
            )
            return True
        return False

    async def add_to_queue(self, uri: str) -> bool:
        if self.spicetify_connected and uri.startswith("spotify:"):
            res = await self.rpc("add_to_queue", {"uri": uri})
            return bool(res.get("ok"))
        return False

    async def pause(self) -> bool:
        if self.spicetify_connected:
            res = await self.rpc("pause")
            if res.get("ok"):
                return True
        ok, _ = self._mpris("pause")
        return ok

    async def play(self) -> bool:
        if self.spicetify_connected:
            res = await self.rpc("play")
            if res.get("ok"):
                return True
        ok, _ = self._mpris("play")
        return ok

    async def stop(self) -> bool:
        if self.spicetify_connected:
            res = await self.rpc("pause")
            if res.get("ok"):
                return True
        ok, _ = self._mpris("stop")
        return ok

    async def next_track(self) -> bool:
        if self.spicetify_connected:
            res = await self.rpc("next")
            if res.get("ok"):
                return True
        ok, _ = self._mpris("next")
        return ok

    async def previous_track(self) -> bool:
        if self.spicetify_connected:
            res = await self.rpc("previous")
            if res.get("ok"):
                return True
        ok, _ = self._mpris("previous")
        return ok

    async def set_volume(self, percent: int) -> bool:
        clamped = max(0, min(100, int(percent)))
        if self.spicetify_connected:
            res = await self.rpc("set_volume", {"level": clamped / 100.0})
            if res.get("ok"):
                return True
        ok, _ = self._mpris("volume", f"{clamped / 100.0:.2f}")
        return ok

    async def list_spotify_playlists(self) -> list[dict[str, Any]]:
        if not self.spicetify_connected:
            return []
        res = await self.rpc("list_playlists")
        return list(res.get("items") or []) if res.get("ok") else []

    async def create_spotify_playlist(self, name: str) -> dict[str, Any] | None:
        if not self.spicetify_connected:
            return None
        res = await self.rpc("create_playlist", {"name": name})
        return res if res.get("ok") else None

    async def add_to_spotify_playlist(self, playlist_uri: str, track_uri: str) -> bool:
        if not self.spicetify_connected:
            return False
        res = await self.rpc(
            "add_to_playlist", {"playlist_uri": playlist_uri, "track_uri": track_uri}
        )
        return bool(res.get("ok"))

    def status_snapshot(self) -> dict[str, Any]:
        return {
            "mode": self.mode,
            "spicetify_connected": self.spicetify_connected,
            "mpris_running": self.is_mpris_spotify_running(),
            "device": self.last_push_state.get("device", ""),
        }
