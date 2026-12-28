"""Zero-dependency Linux evdev physical button listener for Echo Dot Gen-3.

Reads Action, Mute, Volume+, Volume- directly from `/dev/input/event*` using
Python stdlib `struct` so no C compiler is required on Alpine Linux ARM.
"""

from __future__ import annotations

import asyncio
import logging
import os
import struct
from collections.abc import Awaitable, Callable
from pathlib import Path

from .config import ButtonsConfig

logger = logging.getLogger("miku_satellite.buttons")

EV_KEY = 0x01
# Linux input_event struct: timeval (2x long) + type (H) + code (H) + value (i)
INPUT_EVENT_FMT = "llHHi"
INPUT_EVENT_SIZE = struct.calcsize(INPUT_EVENT_FMT)

ButtonCallback = Callable[[str, bool], Awaitable[None]]


def discover_input_devices() -> list[Path]:
    """Find candidate `/dev/input/event*` nodes (prefers gpio-keys / mt8516 keys)."""
    dev_dir = Path("/dev/input")
    if not dev_dir.exists():
        return []

    prioritized: list[tuple[int, Path]] = []
    for event_node in sorted(dev_dir.glob("event*")):
        if not os.access(event_node, os.R_OK):
            continue
        sys_name = Path("/sys/class/input") / event_node.name / "device" / "name"
        name = ""
        if sys_name.exists():
            try:
                name = sys_name.read_text(encoding="utf-8", errors="ignore").strip().lower()
            except OSError:
                pass
        score = 0
        if any(k in name for k in ("gpio", "key", "button", "mtk", "echo", "donut")):
            score = 10
        prioritized.append((score, event_node))

    prioritized.sort(key=lambda pair: (-pair[0], str(pair[1])))
    return [p for _s, p in prioritized]


class ButtonListener:
    """Async reader translating Linux evdev key codes into Miku button events."""

    def __init__(self, config: ButtonsConfig, on_button: ButtonCallback) -> None:
        self.cfg = config
        self._on_button = on_button
        self._code_to_name: dict[int, str] = {int(v): k for k, v in config.key_map.items()}
        self._tasks: list[asyncio.Task[None]] = []
        self._running = False

    async def start(self) -> None:
        if self.cfg.backend == "disabled":
            return
        self._running = True
        devices: list[Path] = []
        if self.cfg.device_path:
            p = Path(self.cfg.device_path)
            if p.exists() and os.access(p, os.R_OK):
                devices.append(p)
        else:
            devices = discover_input_devices()[:4]

        if not devices:
            logger.info("No readable /dev/input/event* button devices found (normal on desktop).")
            return

        for dev in devices:
            self._tasks.append(asyncio.create_task(self._watch_device(dev)))
        logger.info("Watching %d evdev button device(s): %s", len(devices), [str(d) for d in devices])

    async def _watch_device(self, device: Path) -> None:
        loop = asyncio.get_running_loop()
        fd = -1
        try:
            fd = os.open(str(device), os.O_RDONLY | os.O_NONBLOCK)
            queue: asyncio.Queue[bytes] = asyncio.Queue()

            def _on_readable() -> None:
                try:
                    data = os.read(fd, INPUT_EVENT_SIZE * 16)
                    if data:
                        queue.put_nowait(data)
                except BlockingIOError:
                    pass
                except OSError:
                    pass

            loop.add_reader(fd, _on_readable)
            try:
                while self._running:
                    buf = await queue.get()
                    for offset in range(0, len(buf) - INPUT_EVENT_SIZE + 1, INPUT_EVENT_SIZE):
                        _sec, _usec, ev_type, code, value = struct.unpack_from(
                            INPUT_EVENT_FMT, buf, offset
                        )
                        if ev_type == EV_KEY and code in self._code_to_name and value in (0, 1):
                            btn = self._code_to_name[code]
                            await self._on_button(btn, value == 1)
            finally:
                loop.remove_reader(fd)
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.debug("Stopped watching %s: %s", device, exc)
        finally:
            if fd >= 0:
                os.close(fd)

    async def stop(self) -> None:
        self._running = False
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            try:
                await t
            except asyncio.CancelledError:
                pass
        self._tasks.clear()
