"""Touch tracking and the palm decision rules.

The rules here mirror plugin/palm-guard.lua; keep the two in sync.
Touches are recorded with their full path, so their verdict can be
re-evaluated whenever the settings change.
"""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Callable, Optional

from .config import BuiltinEdges, Config, Zone

# evdev constants
EV_SYN, EV_KEY, EV_ABS = 0x00, 0x01, 0x03
SYN_REPORT, SYN_DROPPED = 0, 3
ABS_MT_SLOT = 0x2F
ABS_MT_POSITION_X = 0x35
ABS_MT_POSITION_Y = 0x36
ABS_MT_TOOL_TYPE = 0x37
ABS_MT_TRACKING_ID = 0x39
MT_TOOL_PALM = 2

# keycodes (linux/input-event-codes.h) that don't count as typing
MODIFIER_KEYCODES = {29, 42, 54, 56, 58, 97, 100, 125, 126, 127}

# libinput's tap limits (evdev-mt-touchpad-tap.c)
TAP_TIMEOUT_S = 0.180
TAP_MOVE_MM = 1.3
# libinput releases an edge palm that leaves the edge within this time
EDGE_RELEASE_S = 0.200


@dataclass
class Sample:
    t: float  # seconds, monotonic
    nx: float
    ny: float
    xmm: float
    ymm: float
    hw_palm: bool


@dataclass
class Touch:
    slot: int
    key_age_ms: Optional[float]  # time since last key press at touch start
    others_at_start: int = 0  # other touches already down when this one began
    samples: list[Sample] = field(default_factory=list)
    ended: bool = False

    @property
    def start(self) -> Sample:
        return self.samples[0]

    @property
    def duration(self) -> float:
        return self.samples[-1].t - self.samples[0].t

    def max_distance_mm(self) -> float:
        s0 = self.start
        return max((math.hypot(s.xmm - s0.xmm, s.ymm - s0.ymm) for s in self.samples),
                   default=0.0)

    def to_json(self) -> dict:
        return {
            "slot": self.slot,
            "key_age_ms": self.key_age_ms,
            "others_at_start": self.others_at_start,
            "samples": [[round(x.t, 4), round(x.nx, 5), round(x.ny, 5), round(x.xmm, 3),
                         round(x.ymm, 3), int(x.hw_palm)] for x in self.samples],
        }

    @classmethod
    def from_json(cls, d: dict) -> "Touch":
        samples = [Sample(float(t), float(nx), float(ny), float(xm), float(ym), bool(hw))
                   for t, nx, ny, xm, ym, hw in d["samples"]]
        if not samples:
            raise ValueError("touch without samples")
        return cls(int(d.get("slot", 0)), d.get("key_age_ms"), int(d.get("others_at_start", 0)),
                   samples, ended=True)

    def tap_like(self) -> bool:
        """Short and still enough that libinput would treat it as a tap."""
        return self.ended and self.duration <= TAP_TIMEOUT_S and \
            self.max_distance_mm() <= TAP_MOVE_MM


@dataclass
class Verdict:
    zone: Optional[int]  # index into cfg.zones
    typing: bool
    hw_palm: bool
    released_at: Optional[int]  # sample index where a forced palm became a finger
    edge: bool = False  # libinput's own edge palm (only when the plugin didn't act)
    edge_released: bool = False

    @property
    def forced(self) -> bool:
        return self.zone is not None or self.typing

    @property
    def category(self) -> str:
        """finger | zone | typing | zone+typing | released | hw | edge"""
        if self.forced:
            if self.released_at is not None:
                return "released"
            if self.zone is not None and self.typing:
                return "zone+typing"
            return "zone" if self.zone is not None else "typing"
        if self.hw_palm:
            return "hw"
        if self.edge:
            return "released" if self.edge_released else "edge"
        return "finger"

    @property
    def can_tap(self) -> bool:
        return not self.forced and not self.hw_palm and not self.edge


def find_zone(zones: list[Zone], nx: float, ny: float) -> Optional[int]:
    for i, z in enumerate(zones):
        if z.contains(nx, ny):
            return i
    return None


def evaluate(touch: Touch, cfg: Config, edges: Optional[BuiltinEdges] = None) -> Verdict:
    s0 = touch.start
    zone = find_zone(cfg.zones, s0.nx, s0.ny)
    typing = (cfg.typing_block_ms > 0 and touch.key_age_ms is not None
              and touch.key_age_ms < cfg.typing_block_ms)
    released = None
    if zone is not None or typing:
        for i, s in enumerate(touch.samples[1:], 1):
            zone_ok = True
            if zone is not None:
                z = cfg.zones[zone]
                zone_ok = z.release_on_exit and not z.contains(s.nx, s.ny)
            typing_ok = True
            if typing:
                typing_ok = cfg.typing_release_mm > 0 and \
                    math.hypot(s.xmm - s0.xmm, s.ymm - s0.ymm) >= cfg.typing_release_mm
            if zone_ok and typing_ok:
                released = i
                break
    hw = any(s.hw_palm for s in touch.samples)
    v = Verdict(zone, typing, hw, released)
    # libinput's built-in edge rule, reached only if the touch wasn't
    # marked as a palm at its start (the tool-type check runs first)
    if not v.forced and not hw and edges is not None and \
            touch.others_at_start == 0 and edges.contains(s0.nx, s0.ny):
        v.edge = True
        for s in touch.samples[1:]:
            if s.t - s0.t >= EDGE_RELEASE_S:
                break
            if not edges.contains(s.nx, s.ny):
                v.edge_released = True
                break
    return v


@dataclass
class Axis:
    minimum: int
    maximum: int
    resolution: int  # units per mm, 0 if unknown

    def norm(self, v: int) -> float:
        rng = self.maximum - self.minimum
        return (v - self.minimum) / rng if rng > 0 else 0.0

    def mm(self, v: int, fallback_mm: float) -> float:
        res = self.resolution
        if res <= 0:
            res = (self.maximum - self.minimum) / fallback_mm
        return (v - self.minimum) / res

    def size_mm(self, fallback_mm: float) -> float:
        if self.resolution <= 0:
            return fallback_mm
        return (self.maximum - self.minimum) / self.resolution


class Tracker:
    """Turns raw evdev events (MT protocol B) into Touch records."""

    def __init__(self, ax: Axis, ay: Axis, width_mm: float, height_mm: float,
                 history: int = 400):
        self.ax, self.ay = ax, ay
        self.width_mm, self.height_mm = width_mm, height_mm
        self.history_limit = history
        self.last_key_time: Optional[float] = None
        self.history: list[Touch] = []
        self.active: dict[int, Touch] = {}
        self._slot = 0
        self._pos: dict[int, list[int]] = {}
        self._hw_tool: dict[int, int] = {}
        self._dirty: set[int] = set()
        self._began: set[int] = set()
        self._ended: set[int] = set()
        self.on_frame: Optional[Callable[[], None]] = None

    def key_pressed(self, now: float) -> None:
        self.last_key_time = now

    def clear(self) -> None:
        self.history.clear()

    def feed(self, etype: int, code: int, value: int, now: float) -> None:
        if etype == EV_ABS:
            if code == ABS_MT_SLOT:
                self._slot = value
            elif code == ABS_MT_TRACKING_ID:
                if value == -1:
                    self._ended.add(self._slot)
                    self._began.discard(self._slot)
                else:
                    self._began.add(self._slot)
            elif code in (ABS_MT_POSITION_X, ABS_MT_POSITION_Y):
                p = self._pos.setdefault(self._slot, [self.ax.minimum, self.ay.minimum])
                p[0 if code == ABS_MT_POSITION_X else 1] = value
                self._dirty.add(self._slot)
            elif code == ABS_MT_TOOL_TYPE:
                self._hw_tool[self._slot] = value
                self._dirty.add(self._slot)
        elif etype == EV_SYN and code == SYN_REPORT:
            self._sync(now)
        elif etype == EV_SYN and code == SYN_DROPPED:
            self.active.clear()
            self._began.clear()
            self._ended.clear()
            self._dirty.clear()

    def _sample(self, slot: int, now: float) -> Sample:
        x, y = self._pos.get(slot, [self.ax.minimum, self.ay.minimum])
        return Sample(now, self.ax.norm(x), self.ay.norm(y),
                      self.ax.mm(x, self.width_mm), self.ay.mm(y, self.height_mm),
                      self._hw_tool.get(slot, 0) == MT_TOOL_PALM)

    def _sync(self, now: float) -> None:
        for slot in self._ended:
            t = self.active.pop(slot, None)
            if t:
                t.ended = True
        for slot in self._began:
            age = None
            if self.last_key_time is not None:
                age = (now - self.last_key_time) * 1000.0
            others = sum(1 for k in self.active if k != slot)
            t = Touch(slot, age, others, [self._sample(slot, now)])
            self.active[slot] = t
            self.history.append(t)
        for slot in self._dirty - self._began:
            t = self.active.get(slot)
            if t:
                t.samples.append(self._sample(slot, now))
        if len(self.history) > self.history_limit:
            del self.history[: len(self.history) - self.history_limit]
        self._began.clear()
        self._ended.clear()
        self._dirty.clear()
        if self.on_frame:
            self.on_frame()
