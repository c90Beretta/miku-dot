"""Data models for tracks, playlists, albums, and collaborative Jam sessions."""

from __future__ import annotations

import time
import uuid
from typing import Literal

from pydantic import BaseModel, Field


class Track(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    title: str
    artist: str = "Artista desconocido"
    album: str = ""
    duration_sec: int = 0
    source: Literal["ytdlp", "local", "mpris", "spotify", "queue"] = "ytdlp"
    uri: str = ""
    thumbnail: str = ""
    added_by: str = "Miku"
    votes: int = 0
    voters: list[str] = Field(default_factory=list)


class Playlist(BaseModel):
    id: str = Field(default_factory=lambda: uuid.uuid4().hex[:10])
    name: str
    description: str = ""
    tracks: list[Track] = Field(default_factory=list)
    created_at: float = Field(default_factory=time.time)
    updated_at: float = Field(default_factory=time.time)


class JamSession(BaseModel):
    code: str
    name: str
    theme: str = ""
    host: str = "Anfitrión"
    active: bool = True
    auto_dj: bool = True
    participants: list[str] = Field(default_factory=list)
    queue: list[Track] = Field(default_factory=list)
    created_at: float = Field(default_factory=time.time)
