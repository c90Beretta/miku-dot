"""Configuration loader for Miku-Satellite (zero heavy dependencies)."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class AudioConfig:
    backend: str = "alsa"
    capture_device: str = "default"
    playback_device: str = "default"
    sample_rate: int = 16000
    channels: int = 1
    chunk_ms: int = 80
    play_wake_chime: bool = True
    mute_mic_while_speaking: bool = True
    local_rms_gate: int = 0


@dataclass
class LedRingConfig:
    backend: str = "auto"
    i2c_bus: int = 0
    i2c_address: int = 0x3C
    sysfs_dir: str = "/sys/class/leds"
    led_count: int = 12
    brightness: float = 0.75


@dataclass
class ButtonsConfig:
    backend: str = "auto"
    device_path: str = ""
    key_map: dict[str, int] = field(
        default_factory=lambda: {
            "action": 116,
            "mute": 248,
            "vol_up": 115,
            "vol_down": 114,
        }
    )


@dataclass
class SatelliteConfig:
    satellite_id: str = "echo-dot-gen3"
    hardware: str = "echo-dot-gen3-donut"
    os_name: str = "alpine-linux"
    brain_servers: list[str] = field(default_factory=lambda: ["ws://127.0.0.1:8765"])
    audio: AudioConfig = field(default_factory=AudioConfig)
    led_ring: LedRingConfig = field(default_factory=LedRingConfig)
    buttons: ButtonsConfig = field(default_factory=ButtonsConfig)
    reconnect_delay_seconds: float = 2.0
    heartbeat_interval_seconds: float = 15.0


def _merge_dataclass(obj: Any, data: dict[str, Any] | None) -> None:
    if not isinstance(data, dict):
        return
    for key, value in data.items():
        if hasattr(obj, key):
            setattr(obj, key, value)


def load_satellite_config(path: str | Path | None = None) -> SatelliteConfig:
    cfg = SatelliteConfig()
    resolved: Path | None = None

    if path is not None:
        resolved = Path(path).expanduser().resolve()
    else:
        env_p = os.environ.get("MIKU_SATELLITE_CONFIG")
        if env_p:
            resolved = Path(env_p).expanduser().resolve()
        else:
            for candidate in (
                Path("/etc/miku/satellite.yaml"),
                Path.cwd() / "satellite.yaml",
                Path(__file__).resolve().parent.parent / "satellite.yaml",
                Path(__file__).resolve().parent.parent / "satellite.example.yaml",
            ):
                if candidate.exists():
                    resolved = candidate
                    break

    if resolved and resolved.exists():
        raw = yaml.safe_load(resolved.read_text(encoding="utf-8")) or {}
        for scalar in (
            "satellite_id",
            "hardware",
            "os_name",
            "brain_servers",
            "reconnect_delay_seconds",
            "heartbeat_interval_seconds",
        ):
            if scalar in raw:
                setattr(cfg, scalar, raw[scalar])
        _merge_dataclass(cfg.audio, raw.get("audio"))
        _merge_dataclass(cfg.led_ring, raw.get("led_ring"))
        _merge_dataclass(cfg.buttons, raw.get("buttons"))

    if os.environ.get("MIKU_BRAIN_URL"):
        cfg.brain_servers = [u.strip() for u in os.environ["MIKU_BRAIN_URL"].split(",") if u.strip()]
    if os.environ.get("MIKU_SATELLITE_ID"):
        cfg.satellite_id = os.environ["MIKU_SATELLITE_ID"]

    return cfg
