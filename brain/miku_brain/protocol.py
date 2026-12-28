"""WebSocket and REST protocol definitions for Miku-Dot."""

from __future__ import annotations

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class PipelineState(StrEnum):
    IDLE = "idle"
    WAKE = "wake"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    MUTED = "muted"
    ERROR = "error"


STATE_COLORS: dict[PipelineState, str] = {
    PipelineState.IDLE: "#12343B",
    PipelineState.WAKE: "#39C5BB",
    PipelineState.LISTENING: "#48F0E3",
    PipelineState.THINKING: "#6EA8FE",
    PipelineState.SPEAKING: "#39C5BB",
    PipelineState.MUTED: "#E5484D",
    PipelineState.ERROR: "#F5A524",
}


class SatelliteInfo(BaseModel):
    satellite_id: str
    hardware: str = "generic-linux"
    os: str = "linux"
    sample_rate: int = 16000
    channels: int = 1
    led_count: int = 12
    capabilities: list[str] = Field(default_factory=list)
    state: PipelineState = PipelineState.IDLE
    muted: bool = False
    volume: int = 75
    connected_at: float = 0.0
    last_seen: float = 0.0
    last_rms: float = 0.0
    wake_count: int = 0


class PromptRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=2000)


class TTSPreviewRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=1000)
    voice: str | None = None
    speed: float | None = Field(default=None, ge=0.5, le=2.0)
    lang: str | None = None


class LLMProfilePatch(BaseModel):
    id: str
    label: str
    base_url: str
    model: str
    api_key: str = "local"


class ConfigPatchRequest(BaseModel):
    active_llm_profile: str | None = None
    upsert_llm_profile: LLMProfilePatch | None = None
    system_prompt: str | None = None
    tts_voice: str | None = None
    tts_lang: str | None = None
    tts_speed: float | None = Field(default=None, ge=0.5, le=2.0)
    wakeword_threshold: float | None = Field(default=None, ge=0.01, le=0.95)
    stt_language: str | None = None
    weather_default_city: str | None = None


class LLMTestRequest(BaseModel):
    profile_id: str | None = None
    base_url: str | None = None
    api_key: str | None = None
    model: str | None = None


class VolumeRequest(BaseModel):
    level: int = Field(..., ge=0, le=100)


class MediaPlayRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=300)
    album: bool = False
    added_by: str = "Consola"


class PlaylistCreateRequest(BaseModel):
    name: str = Field(..., min_length=1, max_length=120)
    description: str = ""


class PlaylistTrackRequest(BaseModel):
    query: str | None = None


class PlaylistPlayRequest(BaseModel):
    shuffle: bool = False


class JamStartRequest(BaseModel):
    theme: str = ""
    host: str = "Anfitrión"


class JamJoinRequest(BaseModel):
    participant: str = Field(..., min_length=1, max_length=60)


class JamAddRequest(BaseModel):
    query: str = Field(..., min_length=1, max_length=300)
    added_by: str = "Invitado"


class JamVoteRequest(BaseModel):
    track_id: str
    voter: str = "Invitado"


def make_state_msg(state: PipelineState, detail: str = "") -> dict[str, Any]:
    return {
        "type": "state",
        "state": state.value,
        "detail": detail,
        "color": STATE_COLORS[state],
    }
