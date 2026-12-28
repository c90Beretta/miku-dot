"""Hardware & simulated 12-RGB LED ring driver for Echo Dot Gen-3 (ISSI IS31FL3236A).

Supports:
1. Direct Linux I2C driver for ISSI IS31FL3236A (registers 0x00, 0x01..0x24, 0x25, 0x26..0x49, 0x4F)
2. Linux kernel sysfs driver (`leds-is31fl32xx` under `/sys/class/leds/`)
3. ANSI Terminal visual ring simulator for desktop development
4. Null driver for headless/unit tests
"""

from __future__ import annotations

import asyncio
import fcntl
import logging
import math
import os
import sys
import time
from pathlib import Path

from .config import LedRingConfig

logger = logging.getLogger("miku_satellite.led_ring")

# Linux i2c-dev ioctl constant
I2C_SLAVE = 0x0703

# ISSI IS31FL3236A register map (per Lumissil datasheet)
REG_SHUTDOWN = 0x00
REG_PWM_BASE = 0x01       # 0x01..0x24 (36 channels)
REG_PWM_UPDATE = 0x25     # Write 0x00 to latch PWM registers
REG_LED_CTRL_BASE = 0x26  # 0x26..0x49 (enable + current scaling per channel)
REG_GLOBAL_CTRL = 0x4A
REG_OUT_FREQ = 0x4B
REG_RESET = 0x4F

# Perceptual gamma table (gamma=2.2) for smooth LED fades
GAMMA_TABLE = [int(round(((i / 255.0) ** 2.2) * 255.0)) for i in range(256)]

RGB = tuple[int, int, int]


class LedBackend:
    """Abstract base for 12-LED RGB ring backends."""

    name: str = "none"

    def write_frame(self, pixels: list[RGB]) -> None:
        pass

    def close(self) -> None:
        pass


class IS31FL3236I2CBackend(LedBackend):
    """Direct Linux /dev/i2c-N driver for Echo Dot Gen-3 ISSI IS31FL3236A LED controller."""

    name = "is31fl3236_i2c"

    def __init__(self, bus: int = 0, address: int = 0x3C, led_count: int = 12) -> None:
        self.bus = bus
        self.address = address
        self.led_count = min(12, led_count)
        self._fd = os.open(f"/dev/i2c-{bus}", os.O_RDWR)
        try:
            fcntl.ioctl(self._fd, I2C_SLAVE, address)
            self._init_chip()
        except Exception:
            os.close(self._fd)
            raise

    def _write_reg(self, reg: int, value: int) -> None:
        os.write(self._fd, bytes([reg & 0xFF, value & 0xFF]))

    def _write_block(self, start_reg: int, values: list[int]) -> None:
        os.write(self._fd, bytes([start_reg & 0xFF] + [v & 0xFF for v in values]))

    def _init_chip(self) -> None:
        self._write_reg(REG_RESET, 0x00)
        self._write_reg(REG_SHUTDOWN, 0x01)  # Normal operation
        self._write_reg(REG_GLOBAL_CTRL, 0x00)  # Enable all outputs
        # Enable all 36 LED channels at full current ratio (0x01)
        self._write_block(REG_LED_CTRL_BASE, [0x01] * 36)
        self._write_block(REG_PWM_BASE, [0x00] * 36)
        self._write_reg(REG_PWM_UPDATE, 0x00)

    def write_frame(self, pixels: list[RGB]) -> None:
        pwm = [0] * 36
        for idx, (r, g, b) in enumerate(pixels[: self.led_count]):
            base = idx * 3
            pwm[base] = GAMMA_TABLE[max(0, min(255, r))]
            pwm[base + 1] = GAMMA_TABLE[max(0, min(255, g))]
            pwm[base + 2] = GAMMA_TABLE[max(0, min(255, b))]
        self._write_block(REG_PWM_BASE, pwm)
        self._write_reg(REG_PWM_UPDATE, 0x00)

    def close(self) -> None:
        try:
            self._write_block(REG_PWM_BASE, [0x00] * 36)
            self._write_reg(REG_PWM_UPDATE, 0x00)
            self._write_reg(REG_SHUTDOWN, 0x00)
        except Exception:
            pass
        finally:
            os.close(self._fd)


class SysfsLedBackend(LedBackend):
    """Linux kernel `leds-is31fl32xx` driver interface via `/sys/class/leds/`."""

    name = "sysfs"

    def __init__(self, sysfs_dir: str = "/sys/class/leds", led_count: int = 12) -> None:
        root = Path(sysfs_dir)
        self.led_count = led_count
        self._channels: list[Path] = []
        if root.exists():
            # Discover IS31FL3236 / ring LEDs sorted deterministically
            candidates = sorted(
                p / "brightness"
                for p in root.iterdir()
                if (p / "brightness").exists()
                and any(tok in p.name.lower() for tok in ("led", "ring", "rgb", "is31", "out"))
            )
            self._channels = candidates[: led_count * 3]
        if len(self._channels) < 3:
            raise FileNotFoundError(f"No ring LED sysfs nodes found in {sysfs_dir}")

    def write_frame(self, pixels: list[RGB]) -> None:
        flat: list[int] = []
        for r, g, b in pixels[: self.led_count]:
            flat.extend((GAMMA_TABLE[r], GAMMA_TABLE[g], GAMMA_TABLE[b]))
        for path, val in zip(self._channels, flat, strict=False):
            try:
                path.write_text(str(val), encoding="ascii")
            except OSError:
                pass

    def close(self) -> None:
        for path in self._channels:
            try:
                path.write_text("0", encoding="ascii")
            except OSError:
                pass


class TerminalRingBackend(LedBackend):
    """Renders the 12-LED ring as truecolor ANSI dots in the terminal (Desktop simulator)."""

    name = "terminal"

    def __init__(self) -> None:
        self._last_line = ""

    def write_frame(self, pixels: list[RGB]) -> None:
        if not sys.stdout.isatty():
            return
        dots = "".join(f"\x1b[38;2;{r};{g};{b}m●\x1b[0m" for r, g, b in pixels)
        line = f"\r[MIKU RING] {dots}  "
        if line != self._last_line:
            self._last_line = line
            sys.stdout.write(line)
            sys.stdout.flush()

    def close(self) -> None:
        if sys.stdout.isatty():
            sys.stdout.write("\n")
            sys.stdout.flush()


class LedRingController:
    """Async Miku-themed 12-RGB LED ring animator for Echo Dot Gen-3."""

    def __init__(self, config: LedRingConfig) -> None:
        self.cfg = config
        self.backend = self._select_backend(config)
        self.state: str = "boot"
        self.volume_flash_until: float = 0.0
        self.volume_level: int = 75
        self._task: asyncio.Task[None] | None = None
        self._running: bool = False
        self.last_frame: list[RGB] = [(0, 0, 0)] * config.led_count

    def _select_backend(self, cfg: LedRingConfig) -> LedBackend:
        if cfg.backend == "none":
            return LedBackend()
        if cfg.backend in ("auto", "sysfs"):
            try:
                return SysfsLedBackend(cfg.sysfs_dir, cfg.led_count)
            except Exception:
                if cfg.backend == "sysfs":
                    logger.warning("Sysfs LED backend requested but unavailable; falling back.")
        if cfg.backend in ("auto", "is31fl3236_i2c"):
            try:
                return IS31FL3236I2CBackend(cfg.i2c_bus, cfg.i2c_address, cfg.led_count)
            except Exception:
                if cfg.backend == "is31fl3236_i2c":
                    logger.warning("IS31FL3236 I2C backend requested but unavailable; falling back.")
        if cfg.backend in ("auto", "terminal"):
            return TerminalRingBackend()
        return LedBackend()

    def set_state(self, state: str) -> None:
        self.state = state

    def flash_volume(self, level: int) -> None:
        self.volume_level = max(0, min(100, int(level)))
        self.volume_flash_until = time.monotonic() + 1.4

    def render_frame(self, t: float) -> list[RGB]:
        """Compute RGB tuple for each of the 12 LEDs at timestamp t."""
        n = self.cfg.led_count
        br = max(0.05, min(1.0, self.cfg.brightness))

        # Brief volume arc overlay whenever volume changes
        if time.monotonic() < self.volume_flash_until:
            lit = int(round((self.volume_level / 100.0) * n))
            return [
                (int(57 * br), int(197 * br), int(187 * br)) if i < lit else (0, 0, 0)
                for i in range(n)
            ]

        pixels: list[RGB] = []
        state = self.state

        for i in range(n):
            phase = (i / n) * 2.0 * math.pi
            if state == "idle":
                # Subtle Miku teal breathing glow (almost dark at night, unmistakably alive)
                pulse = 0.06 + 0.05 * (0.5 + 0.5 * math.sin(t * 1.4))
                r, g, b = 18 * pulse, 197 * pulse, 187 * pulse
            elif state == "wake":
                # Crisp cyan flash sweep
                wave = 0.5 + 0.5 * math.sin(phase - t * 12.0)
                r, g, b = 80 * wave, 255 * wave, 240 * wave
            elif state == "listening":
                # Focused Hatsune Miku turquoise ring with gentle dual-wave shimmer
                wave = 0.65 + 0.35 * math.sin(phase * 2.0 - t * 6.5)
                r, g, b = 57 * wave, 225 * wave, 212 * wave
            elif state == "thinking":
                # Smooth rotating teal -> electric blue comet
                dist = ((i - (t * 10.0)) % n) / n
                tail = max(0.08, 1.0 - dist * 1.6)
                r, g, b = 45 * tail, 165 * tail, 255 * tail
            elif state == "speaking":
                # Rhythmic voice equalizer pulse in signature Miku cyan + soft magenta highlight
                amp = 0.45 + 0.55 * abs(math.sin(t * 7.5 + phase * 1.5))
                accent = 0.5 + 0.5 * math.sin(t * 3.0 + phase)
                r = 57 * amp + 85 * accent * 0.25
                g = 210 * amp
                b = 195 * amp + 40 * accent
            elif state == "muted":
                # Solid privacy red
                r, g, b = 210, 28, 36
            elif state == "error":
                # Amber double-blink
                blink = 1.0 if math.sin(t * 9.0) > 0 else 0.15
                r, g, b = 245 * blink, 155 * blink, 20 * blink
            else:
                # Boot / connecting sweep
                angle = (t * 4.0 + phase) % (2.0 * math.pi)
                k = max(0.0, math.cos(angle))
                r, g, b = 57 * k, 197 * k, 187 * k

            pixels.append(
                (
                    int(max(0, min(255, r * br))),
                    int(max(0, min(255, g * br))),
                    int(max(0, min(255, b * br))),
                )
            )

        self.last_frame = pixels
        return pixels

    async def start(self) -> None:
        if self._running:
            return
        self._running = True
        self._task = asyncio.create_task(self._loop())

    async def _loop(self) -> None:
        try:
            while self._running:
                frame = self.render_frame(time.monotonic())
                self.backend.write_frame(frame)
                await asyncio.sleep(1.0 / 24.0)
        except asyncio.CancelledError:
            pass

    async def stop(self) -> None:
        self._running = False
        if self._task:
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass
        self.backend.close()
