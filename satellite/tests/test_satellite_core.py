"""Unit tests for Miku-Satellite hardware drivers, audio helpers, and flasher safety guards."""

from __future__ import annotations

import importlib.util
from pathlib import Path

import pytest
from miku_satellite.audio import generate_chime_pcm16, pcm16_rms_fast
from miku_satellite.config import LedRingConfig, load_satellite_config
from miku_satellite.led_ring import (
    GAMMA_TABLE,
    REG_LED_CTRL_BASE,
    REG_PWM_BASE,
    REG_PWM_UPDATE,
    REG_RESET,
    REG_SHUTDOWN,
    LedRingController,
)


def test_is31fl3236_register_constants_and_gamma_table():
    assert REG_SHUTDOWN == 0x00
    assert REG_PWM_BASE == 0x01
    assert REG_PWM_UPDATE == 0x25
    assert REG_LED_CTRL_BASE == 0x26
    assert REG_RESET == 0x4F
    assert len(GAMMA_TABLE) == 256
    assert GAMMA_TABLE[0] == 0
    assert GAMMA_TABLE[255] == 255
    assert GAMMA_TABLE[128] < 128  # nonlinear gamma curve


def test_led_ring_renders_all_states_and_volume_overlay():
    ctrl = LedRingController(LedRingConfig(backend="none", led_count=12, brightness=0.8))
    for st in ("boot", "idle", "wake", "listening", "thinking", "speaking", "muted", "error"):
        ctrl.set_state(st)
        frame = ctrl.render_frame(1.25)
        assert len(frame) == 12
        for r, g, b in frame:
            assert 0 <= r <= 255
            assert 0 <= g <= 255
            assert 0 <= b <= 255

    # Muted state should be clearly red-dominant
    ctrl.set_state("muted")
    r, g, b = ctrl.render_frame(0.0)[0]
    assert r > g * 3 and r > b * 3

    # Volume flash at 50% should light 6 LEDs and keep 6 off
    ctrl.flash_volume(50)
    vol_frame = ctrl.render_frame(0.0)
    lit = sum(1 for px in vol_frame if px != (0, 0, 0))
    assert lit == 6


def test_chime_synthesis_and_fast_rms():
    chime = generate_chime_pcm16([(587.33, 0.08), (880.0, 0.1)], sample_rate=16000, gain=0.3)
    assert len(chime) == int(16000 * 0.18) * 2
    assert pcm16_rms_fast(chime) > 1000.0
    assert pcm16_rms_fast(b"\x00" * 512) == 0.0


def test_satellite_config_loader(tmp_path: Path):
    cfg_file = tmp_path / "sat.yaml"
    cfg_file.write_text(
        """
satellite_id: "echo-sala"
brain_servers:
  - "ws://192.168.1.50:8765"
  - "ws://192.168.1.20:8765"
led_ring:
  backend: "none"
  brightness: 0.6
""",
        encoding="utf-8",
    )
    cfg = load_satellite_config(cfg_file)
    assert cfg.satellite_id == "echo-sala"
    assert len(cfg.brain_servers) == 2
    assert cfg.led_ring.backend == "none"
    assert cfg.led_ring.brightness == 0.6


def test_flasher_blocks_critical_partitions():
    flasher_path = Path(__file__).resolve().parents[2] / "firmware" / "flasher" / "miku_flasher.py"
    spec = importlib.util.spec_from_file_location("miku_flasher", flasher_path)
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)

    # Safe Slot-B partitions must pass
    mod.validate_safe_partition("boot_b")
    mod.validate_safe_partition("system_b")

    # Critical partitions must ALWAYS raise ValueError to prevent hard brick
    for dangerous in ("preloader", "lk", "lk_a", "tz", "tee1", "tee2", "nvram"):
        with pytest.raises(ValueError, match="BLOQUEO DE SEGURIDAD"):
            mod.validate_safe_partition(dangerous)
