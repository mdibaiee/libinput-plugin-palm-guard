"""Run: python3 -m tests.test_engine   (from the project folder)"""

import subprocess
import tempfile
from pathlib import Path

from palm_guard import config as cfgmod
from palm_guard.config import Config, Zone
from palm_guard.engine import (ABS_MT_POSITION_X, ABS_MT_POSITION_Y, ABS_MT_SLOT,
                               ABS_MT_TOOL_TYPE, ABS_MT_TRACKING_ID, EV_ABS, EV_SYN,
                               SYN_REPORT, Axis, Tracker, evaluate)

failures = 0


def check(cond, msg):
    global failures
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        failures += 1


def make():
    # 100 x 60 mm, 10 units/mm, same as tests/test_plugin.lua
    return Tracker(Axis(0, 1000, 10), Axis(0, 600, 10), 100, 60)


def frame(tr, now, *events):
    for code, value in events:
        tr.feed(EV_ABS, code, value, now)
    tr.feed(EV_SYN, SYN_REPORT, 0, now)


def down(tr, now, slot, tid, x, y):
    frame(tr, now, (ABS_MT_SLOT, slot), (ABS_MT_TRACKING_ID, tid),
          (ABS_MT_POSITION_X, x), (ABS_MT_POSITION_Y, y))


def move(tr, now, slot, x, y):
    frame(tr, now, (ABS_MT_SLOT, slot), (ABS_MT_POSITION_X, x), (ABS_MT_POSITION_Y, y))


def up(tr, now, slot):
    frame(tr, now, (ABS_MT_SLOT, slot), (ABS_MT_TRACKING_ID, -1))


zones = [Zone(0.0, 0.5, 0.2, 1.0, False), Zone(0.8, 0.5, 1.0, 1.0, True)]
cfg = Config(zones=zones, typing_block_ms=700, typing_release_mm=8)

# middle tap: finger, tap-like, would click
tr = make()
down(tr, 1.0, 0, 1, 500, 300)
up(tr, 1.05, 0)
t = tr.history[-1]
v = evaluate(t, cfg)
check(v.category == "finger" and t.tap_like() and v.can_tap, "middle tap -> finger tap")

# zone without release stays palm
tr = make()
down(tr, 1.0, 0, 1, 50, 500)
move(tr, 1.1, 0, 500, 300)
v = evaluate(tr.history[-1], cfg)
check(v.category == "zone", "bottom-left zone -> palm, not released")

# zone with release_on_exit
tr = make()
down(tr, 1.0, 1, 5, 950, 500)
move(tr, 1.05, 1, 900, 450)
check(evaluate(tr.history[-1], cfg).category == "zone", "still in zone")
move(tr, 1.1, 1, 700, 450)
v = evaluate(tr.history[-1], cfg)
check(v.category == "released" and v.released_at == 2, "released on exit at sample 2")

# typing
tr = make()
tr.key_pressed(1.0)
down(tr, 1.3, 0, 1, 500, 300)
move(tr, 1.35, 0, 540, 300)
check(evaluate(tr.history[-1], cfg).category == "typing", "touch 300ms after key -> typing palm")
move(tr, 1.4, 0, 600, 300)
check(evaluate(tr.history[-1], cfg).category == "released", "moved 10mm -> released")
up(tr, 1.5, 0)
down(tr, 1.8, 0, 2, 500, 300)
check(evaluate(tr.history[-1], cfg).category == "finger", "touch 800ms after key -> finger")

# changing settings re-evaluates history
cfg2 = Config(zones=[], typing_block_ms=0)
check(all(evaluate(t, cfg2).category == "finger" for t in tr.history), "no rules -> all fingers")

# hardware palm
tr = make()
frame(tr, 1.0, (ABS_MT_SLOT, 0), (ABS_MT_TRACKING_ID, 1), (ABS_MT_POSITION_X, 500),
      (ABS_MT_POSITION_Y, 300), (ABS_MT_TOOL_TYPE, 2))
check(evaluate(tr.history[-1], cfg2).category == "hw", "firmware palm flagged")

# second finger in same frame without leading slot event
tr = make()
down(tr, 1.0, 0, 1, 500, 300)
frame(tr, 1.01, (ABS_MT_POSITION_X, 505), (ABS_MT_SLOT, 1), (ABS_MT_TRACKING_ID, 2),
      (ABS_MT_POSITION_X, 50), (ABS_MT_POSITION_Y, 550))
check(len(tr.active) == 2 and tr.active[1].start.nx == 0.05
      and len(tr.active[0].samples) == 2, "multi-slot frame tracked")

# libinput's built-in edges (100 x 60 mm pad: 8 mm sides, top 5 %)
edges = cfgmod.libinput_edges(100, 60)
check(abs(edges.left - 0.08) < 1e-9 and abs(edges.right - 0.92) < 1e-9
      and edges.top == 0.05, "libinput edge geometry")
check(cfgmod.libinput_edges(65, 40) is None, "no edges on small touchpads")
none = Config(zones=[], typing_block_ms=0)
tr = make()
down(tr, 1.0, 0, 1, 30, 300)
up(tr, 1.05, 0)
v = evaluate(tr.history[-1], none, edges)
check(v.category == "edge" and not v.can_tap, "tap at left edge -> libinput edge palm")
tr = make()
down(tr, 1.0, 0, 1, 30, 300)
move(tr, 1.1, 0, 200, 300)
check(evaluate(tr.history[-1], none, edges).category == "released",
      "left edge, out within 200ms -> released")
tr = make()
down(tr, 1.0, 0, 1, 30, 300)
move(tr, 1.3, 0, 200, 300)
check(evaluate(tr.history[-1], none, edges).category == "edge", "out after 200ms -> still edge palm")
tr = make()
down(tr, 1.0, 0, 1, 500, 300)
down(tr, 1.1, 1, 2, 30, 200)
check(evaluate(tr.history[-1], none, edges).category == "finger",
      "edge touch with another finger down -> not a palm")
check(evaluate(tr.history[-1], cfg, edges).category == "finger",
      "same touch, outside every plugin zone -> finger")
dz = Config(zones=cfgmod.edges_as_zones(edges), typing_block_ms=0)
tr = make()
down(tr, 1.0, 0, 1, 500, 300)
down(tr, 1.1, 1, 2, 30, 300)
check(evaluate(tr.history[-1], dz, edges).category == "zone",
      "plugin zone over the edge also blocks with two fingers down")

# config round trip and plugin rendering
with tempfile.TemporaryDirectory() as d:
    p = Path(d) / "config.json"
    cfgmod.save(cfg, p)
    back = cfgmod.load(p)
    check(back.to_dict() == cfg.to_dict(), "config JSON round trip")
    lua = Path(d) / "plugin.lua"
    lua.write_text(cfgmod.render_plugin(cfg))
    ok = subprocess.run(["luac", "-p", str(lua)]).returncode == 0
    check(ok, "rendered plugin is valid Lua")
    src = lua.read_text()
    check("release_on_exit = true" in src and "typing_block_ms = 700," in src,
          "rendered plugin contains the settings")
    check(src.count("-- BEGIN CONFIG") == 1, "config block replaced, not duplicated")
    # re-rendering a rendered file is stable
    lua.write_text(src)
    check(cfgmod.render_plugin(cfg, lua) == src, "rendering is idempotent")

print("ALL PASSED" if failures == 0 else f"{failures} FAILED")
raise SystemExit(1 if failures else 0)
