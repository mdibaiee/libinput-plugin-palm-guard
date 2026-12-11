"""Minimal read-only evdev access, without python-evdev."""

from __future__ import annotations

import fcntl
import os
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Optional

from .engine import ABS_MT_POSITION_X, ABS_MT_POSITION_Y, Axis

EVENT_FMT = "llHHi"  # struct input_event on 64-bit: timeval, type, code, value
EVENT_SIZE = struct.calcsize(EVENT_FMT)
ABSINFO_FMT = "6i"  # value, minimum, maximum, fuzz, flat, resolution
ABSINFO_SIZE = struct.calcsize(ABSINFO_FMT)


def _ior(type_char: str, nr: int, size: int) -> int:
    return (2 << 30) | (size << 16) | (ord(type_char) << 8) | nr


def eviocgabs(abs_code: int) -> int:
    return _ior("E", 0x40 + abs_code, ABSINFO_SIZE)


@dataclass
class TouchpadInfo:
    path: str
    name: str
    width_mm: Optional[float]
    height_mm: Optional[float]
    internal: bool


def _udev_props(event_dir: Path) -> dict[str, str]:
    try:
        major_minor = (event_dir / "dev").read_text().strip()
    except OSError:
        return {}
    props = {}
    try:
        for line in Path(f"/run/udev/data/c{major_minor}").read_text().splitlines():
            if line.startswith("E:") and "=" in line:
                k, v = line[2:].split("=", 1)
                props[k] = v
    except OSError:
        pass
    return props


def find_touchpads() -> list[TouchpadInfo]:
    """Touchpads known to udev, internal ones first."""
    found = []
    for event_dir in sorted(Path("/sys/class/input").glob("event*"),
                            key=lambda p: int(p.name[5:])):
        props = _udev_props(event_dir)
        if props.get("ID_INPUT_TOUCHPAD") != "1":
            continue
        try:
            name = (event_dir / "device" / "name").read_text().strip()
        except OSError:
            name = event_dir.name

        def num(key: str) -> Optional[float]:
            try:
                return float(props[key])
            except (KeyError, ValueError):
                return None

        internal = props.get("ID_INPUT_TOUCHPAD_INTEGRATION", "internal") == "internal"
        found.append(TouchpadInfo(f"/dev/input/{event_dir.name}", name,
                                  num("ID_INPUT_WIDTH_MM"), num("ID_INPUT_HEIGHT_MM"),
                                  internal))
    return sorted(found, key=lambda p: not p.internal)


def default_touchpad() -> Optional[TouchpadInfo]:
    pads = find_touchpads()
    return pads[0] if pads else None


class EvdevDevice:
    def __init__(self, path: str):
        self.path = path
        self.fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
        self._buf = b""

    def absinfo(self, code: int) -> Axis:
        buf = bytearray(ABSINFO_SIZE)
        fcntl.ioctl(self.fd, eviocgabs(code), buf)
        _value, minimum, maximum, _fuzz, _flat, resolution = struct.unpack(ABSINFO_FMT, buf)
        return Axis(minimum, maximum, resolution)

    def axes(self) -> tuple[Axis, Axis]:
        return self.absinfo(ABS_MT_POSITION_X), self.absinfo(ABS_MT_POSITION_Y)

    def read_events(self) -> list[tuple[int, int, int]]:
        """All pending (type, code, value); [] if nothing is pending."""
        out = []
        while True:
            try:
                data = os.read(self.fd, EVENT_SIZE * 64)
            except BlockingIOError:
                break
            if not data:
                break
            data = self._buf + data
            n = len(data) // EVENT_SIZE
            for i in range(n):
                _s, _us, etype, code, value = struct.unpack_from(EVENT_FMT, data, i * EVENT_SIZE)
                out.append((etype, code, value))
            self._buf = data[n * EVENT_SIZE:]
        return out

    def close(self) -> None:
        if self.fd >= 0:
            os.close(self.fd)
            self.fd = -1
