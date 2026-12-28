"""Configuration models and YAML loader for Miku-Brain."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Literal

import yaml
from pydantic import BaseModel, Field


class ServerConfig(BaseModel):
    host: str = "0.0.0.0"
    port: int = 8765
    cors_origins: list[str] = Field(default_factory=lambda: ["*"])


class WakeWordConfig(BaseModel):
    engine: Literal["auto", "sherpa_onnx", "openwakeword", "disabled"] = "auto"
    keyword: str = "miku"
    phrases: list[str] = Field(
        default_factory=lambda: [
            "MIKU",
            "MIKO",
            "MIKOU",
            "MICO",
            "MEEKO",
            "MEEKOO",
            "MI KU",
            "MEE KOO",
            "ME COO",
            "HEY MIKU",
            "OYE MIKU",
        ]
    )
    sherpa_model_dir: str = "../models/sherpa-onnx-kws-zipformer-gigaspeech-3.3M-2024-01-01"
    openwakeword_model_path: str = "../models/miku.onnx"
    threshold: float = 0.08
    boosting_score: float = 2.5
    cooldown_seconds: float = 2.0


class VADConfig(BaseModel):
    sample_rate: int = 16000
    silence_duration_ms: int = 1100
    min_speech_ms: int = 280
    max_utterance_seconds: float = 15.0
    energy_threshold: float = 350.0
    dynamic_noise_floor: bool = True


class STTConfig(BaseModel):
    engine: Literal["faster_whisper", "openai_api", "mock"] = "faster_whisper"
    model: str = "base"
    language: str = "es"
    device: str = "auto"
    compute_type: str = "int8"
    api_base_url: str = "http://127.0.0.1:8001/v1"
    api_key: str = "local"


class LLMProfile(BaseModel):
    label: str
    base_url: str
    model: str
    api_key: str = "local"


class LLMConfig(BaseModel):
    active_profile: str = "laptop_ollama"
    max_history_turns: int = 12
    temperature: float = 0.7
    max_tokens: int = 320
    timeout_seconds: float = 45.0
    system_prompt: str = (
        "Eres Miku, una asistente de voz rápida, amable y clara que vive dentro de un "
        "Echo Dot modificado con Linux. Responde en español natural, de forma concisa "
        "(2 a 4 oraciones salvo que te pidan detalle), sin usar markdown, asteriscos, "
        "listas con viñetas ni emojis porque tu respuesta será leída en voz alta por Kokoro."
    )
    profiles: dict[str, LLMProfile] = Field(
        default_factory=lambda: {
            "laptop_ollama": LLMProfile(
                label="Laptop Actual (Ollama)",
                base_url="http://127.0.0.1:11434/v1",
                model="qwen2.5:7b",
                api_key="ollama",
            ),
            "desktop_gpu": LLMProfile(
                label="PC de Escritorio (Ollama / vLLM / llama.cpp)",
                base_url="http://192.168.1.50:11434/v1",
                model="qwen2.5:14b",
                api_key="local",
            ),
            "lm_studio": LLMProfile(
                label="LM Studio Local",
                base_url="http://127.0.0.1:1234/v1",
                model="local-model",
                api_key="lm-studio",
            ),
            "llama_cpp": LLMProfile(
                label="llama.cpp Server",
                base_url="http://127.0.0.1:8080/v1",
                model="default",
                api_key="local",
            ),
        }
    )

    def get_active_profile(self) -> LLMProfile:
        if self.active_profile in self.profiles:
            return self.profiles[self.active_profile]
        first_key = next(iter(self.profiles))
        self.active_profile = first_key
        return self.profiles[first_key]


class TTSConfig(BaseModel):
    engine: Literal["auto", "kokoro_onnx", "kokoro_fastapi", "espeak"] = "auto"
    model_path: str = "../models/kokoro-v1.0.int8.onnx"
    voices_path: str = "../models/voices-v1.0.bin"
    voice: str = "ef_dora"
    lang: str = "es"
    speed: float = 1.05
    output_sample_rate: int = 24000
    kokoro_fastapi_url: str = "http://127.0.0.1:8880"


class WeatherConfig(BaseModel):
    default_city: str = "Ciudad de Mexico"
    units: Literal["metric", "imperial"] = "metric"
    timezone: str = "auto"


class MediaConfig(BaseModel):
    # auto (mpris -> stream -> local) | mpris | stream_dot | local_ffplay | spotify
    backend: Literal["auto", "mpris", "stream_dot", "local_ffplay", "spotify"] = "auto"
    music_dir: str = "~/Music"
    data_file: str = "../data/media_store.json"
    default_volume: int = 70
    duck_on_wake: bool = True
    # Optional Spotify Web API token / credentials
    spotify_access_token: str = ""
    spotify_device_id: str = ""


class BrainConfig(BaseModel):
    server: ServerConfig = Field(default_factory=ServerConfig)
    models_dir: str = "../models"
    wakeword: WakeWordConfig = Field(default_factory=WakeWordConfig)
    vad: VADConfig = Field(default_factory=VADConfig)
    stt: STTConfig = Field(default_factory=STTConfig)
    llm: LLMConfig = Field(default_factory=LLMConfig)
    tts: TTSConfig = Field(default_factory=TTSConfig)
    weather: WeatherConfig = Field(default_factory=WeatherConfig)
    media: MediaConfig = Field(default_factory=MediaConfig)

    # Resolved base directory for relative paths (not serialized)
    base_dir: Path = Field(default_factory=lambda: Path.cwd(), exclude=True)

    def resolve_path(self, raw: str) -> Path:
        p = Path(raw)
        if p.is_absolute():
            return p
        return (self.base_dir / p).resolve()


def load_config(config_path: str | Path | None = None) -> BrainConfig:
    """Load configuration from YAML file with optional environment overrides."""
    resolved_file: Path | None = None
    if config_path is not None:
        resolved_file = Path(config_path).expanduser().resolve()
    else:
        env_path = os.environ.get("MIKU_BRAIN_CONFIG")
        if env_path:
            resolved_file = Path(env_path).expanduser().resolve()
        else:
            candidates = [
                Path.cwd() / "config.yaml",
                Path(__file__).resolve().parent.parent / "config.yaml",
                Path(__file__).resolve().parent.parent / "config.example.yaml",
            ]
            for c in candidates:
                if c.exists():
                    resolved_file = c
                    break

    raw_data: dict = {}
    base_dir = Path(__file__).resolve().parent.parent
    if resolved_file and resolved_file.exists():
        base_dir = resolved_file.parent
        with resolved_file.open("r", encoding="utf-8") as fh:
            raw_data = yaml.safe_load(fh) or {}

    cfg = BrainConfig.model_validate(raw_data)
    cfg.base_dir = base_dir

    # Environment overrides for quick deployment
    if os.environ.get("MIKU_LLM_BASE_URL"):
        prof = cfg.llm.get_active_profile()
        prof.base_url = os.environ["MIKU_LLM_BASE_URL"]
    if os.environ.get("MIKU_LLM_MODEL"):
        prof = cfg.llm.get_active_profile()
        prof.model = os.environ["MIKU_LLM_MODEL"]
    if os.environ.get("MIKU_LLM_API_KEY"):
        prof = cfg.llm.get_active_profile()
        prof.api_key = os.environ["MIKU_LLM_API_KEY"]
    if os.environ.get("MIKU_TTS_VOICE"):
        cfg.tts.voice = os.environ["MIKU_TTS_VOICE"]
    if os.environ.get("MIKU_PORT"):
        cfg.server.port = int(os.environ["MIKU_PORT"])

    return cfg
