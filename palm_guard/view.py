"""Cairo drawing of the touchpad, zones and touches (no GTK dependency)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Optional

from .config import BuiltinEdges, Config, Zone
from .engine import Touch, Tracker, evaluate

COLORS = {
    "finger": (0.20, 0.72, 0.36),
    "zone": (0.90, 0.24, 0.24),
    "typing": (0.96, 0.58, 0.10),
    "zone+typing": (0.80, 0.16, 0.48),
    "released": (0.24, 0.52, 0.96),
    "hw": (0.58, 0.36, 0.86),
    "edge": (0.62, 0.64, 0.68),
}
TAP_RING = (1.0, 0.80, 0.0)

HANDLE_PX = 9
MARGIN_PX = 28


@dataclass
class Layout:
    ox: float
    oy: float
    w: float
    h: float

    def to_px(self, nx: float, ny: float) -> tuple[float, float]:
        return self.ox + nx * self.w, self.oy + ny * self.h

    def to_norm(self, px: float, py: float) -> tuple[float, float]:
        return (px - self.ox) / self.w, (py - self.oy) / self.h


@dataclass
class Hit:
    zone: int
    part: str  # "move", or a corner: "tl", "tr", "bl", "br"


class PadView:
    def __init__(self, cfg: Config, width_mm: float, height_mm: float):
        self.cfg = cfg
        self.width_mm = width_mm
        self.height_mm = height_mm
        self.tracker: Optional[Tracker] = None
        self.selected: Optional[int] = None
        self.show_history = True
        self.show_trails = True
        self.only_taps = False
        self.draft: Optional[Zone] = None  # zone being drawn
        self.edges: Optional[BuiltinEdges] = None  # libinput's built-in edges
        self.show_edges = True

    # geometry -----------------------------------------------------------
    def layout(self, w: float, h: float) -> Layout:
        aw, ah = max(w - 2 * MARGIN_PX, 10), max(h - 2 * MARGIN_PX - 46, 10)
        scale = min(aw / self.width_mm, ah / self.height_mm)
        pw, ph = self.width_mm * scale, self.height_mm * scale
        return Layout((w - pw) / 2, MARGIN_PX + (ah - ph) / 2, pw, ph)

    def px_per_mm(self, lay: Layout) -> float:
        return lay.w / self.width_mm

    def hit_test(self, lay: Layout, px: float, py: float) -> Optional[Hit]:
        order = list(range(len(self.cfg.zones)))
        if self.selected is not None and self.selected < len(order):
            order.remove(self.selected)
            order.append(self.selected)  # selected zone wins
        for i in reversed(order):
            z = self.cfg.zones[i]
            x0, y0 = lay.to_px(z.x0, z.y0)
            x1, y1 = lay.to_px(z.x1, z.y1)
            corners = {"tl": (x0, y0), "tr": (x1, y0), "bl": (x0, y1), "br": (x1, y1)}
            for name, (cx, cy) in corners.items():
                if abs(px - cx) <= HANDLE_PX and abs(py - cy) <= HANDLE_PX:
                    return Hit(i, name)
        for i in reversed(order):
            z = self.cfg.zones[i]
            nx, ny = lay.to_norm(px, py)
            if z.contains(nx, ny):
                return Hit(i, "move")
        return None

    # drawing ------------------------------------------------------------
    def draw(self, cr, w: float, h: float,
             fg: tuple[float, float, float] = (0.85, 0.85, 0.88)) -> None:
        """fg: the theme's text colour, used for the legend."""
        self.fg = fg
        lay = self.layout(w, h)
        self._draw_pad(cr, lay)
        if self.show_edges and self.edges:
            self._draw_edges(cr, lay)
        for i, z in enumerate(self.cfg.zones):
            self._draw_zone(cr, lay, z, i, i == self.selected)
        if self.draft:
            self._draw_zone(cr, lay, self.draft.normalized(), None, True)
        if self.tracker:
            if self.show_history:
                self._draw_history(cr, lay)
            for t in self.tracker.active.values():
                self._draw_active(cr, lay, t)
        self._draw_legend(cr, lay, w, h)

    def _rounded(self, cr, x, y, w, h, r):
        cr.new_sub_path()
        cr.arc(x + w - r, y + r, r, -math.pi / 2, 0)
        cr.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
        cr.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
        cr.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
        cr.close_path()

    def _draw_pad(self, cr, lay: Layout) -> None:
        r = 4 * self.px_per_mm(lay)
        self._rounded(cr, lay.ox, lay.oy, lay.w, lay.h, r)
        cr.set_source_rgb(0.16, 0.16, 0.18)
        cr.fill_preserve()
        cr.set_source_rgb(0.42, 0.42, 0.46)
        cr.set_line_width(1.5)
        cr.stroke()
        # 10 mm grid
        cr.save()
        self._rounded(cr, lay.ox, lay.oy, lay.w, lay.h, r)
        cr.clip()
        cr.set_source_rgba(1, 1, 1, 0.06)
        cr.set_line_width(1)
        ppm = self.px_per_mm(lay)
        x = 10.0
        while x < self.width_mm:
            cr.move_to(lay.ox + x * ppm, lay.oy)
            cr.line_to(lay.ox + x * ppm, lay.oy + lay.h)
            x += 10
        y = 10.0
        while y < self.height_mm:
            cr.move_to(lay.ox, lay.oy + y * ppm)
            cr.line_to(lay.ox + lay.w, lay.oy + y * ppm)
            y += 10
        cr.stroke()
        cr.restore()

    def _draw_edges(self, cr, lay: Layout) -> None:
        e = self.edges
        rects = [(0.0, 0.0, e.left, 1.0), (e.right, 0.0, 1.0, 1.0)]
        if e.top is not None:
            rects.append((e.left, 0.0, e.right, e.top))
        cr.save()
        for x0, y0, x1, y1 in rects:
            px0, py0 = lay.to_px(x0, y0)
            px1, py1 = lay.to_px(x1, y1)
            cr.rectangle(px0, py0, px1 - px0, py1 - py0)
        cr.clip()
        # hatching
        cr.set_source_rgba(1, 1, 1, 0.13)
        cr.set_line_width(1)
        step = 7
        d = -lay.h
        while d < lay.w:
            cr.move_to(lay.ox + d, lay.oy + lay.h)
            cr.line_to(lay.ox + d + lay.h, lay.oy)
            d += step
        cr.stroke()
        cr.restore()

    def _draw_zone(self, cr, lay: Layout, z: Zone, idx, selected: bool) -> None:
        x0, y0 = lay.to_px(z.x0, z.y0)
        x1, y1 = lay.to_px(z.x1, z.y1)
        base = (0.24, 0.52, 0.96) if z.release_on_exit else (0.90, 0.24, 0.24)
        cr.rectangle(x0, y0, x1 - x0, y1 - y0)
        cr.set_source_rgba(*base, 0.22 if selected else 0.15)
        cr.fill_preserve()
        cr.set_source_rgba(*base, 0.95 if selected else 0.6)
        cr.set_line_width(2 if selected else 1.2)
        if z.release_on_exit:
            cr.set_dash([6, 4])
        cr.stroke()
        cr.set_dash([])
        if idx is not None:
            cr.set_source_rgba(1, 1, 1, 0.75)
            cr.select_font_face("sans-serif", 0, 1)
            cr.set_font_size(12)
            cr.move_to(x0 + 6, y0 + 16)
            cr.show_text(f"{idx + 1}")
        if selected:
            for cx, cy in ((x0, y0), (x1, y0), (x0, y1), (x1, y1)):
                cr.rectangle(cx - 5, cy - 5, 10, 10)
                cr.set_source_rgb(1, 1, 1)
                cr.fill_preserve()
                cr.set_source_rgba(*base, 1)
                cr.set_line_width(1.5)
                cr.stroke()

    def _draw_history(self, cr, lay: Layout) -> None:
        ppm = self.px_per_mm(lay)
        for t in self.tracker.history:
            if not t.ended:
                continue
            tap = t.tap_like()
            if self.only_taps and not tap:
                continue
            v = evaluate(t, self.cfg, self.edges)
            col = COLORS[v.category]
            x, y = lay.to_px(t.start.nx, t.start.ny)
            if self.show_trails and len(t.samples) > 1 and not tap:
                cr.set_source_rgba(*col, 0.18)
                cr.set_line_width(1.2)
                cr.move_to(x, y)
                for s in t.samples[1:]:
                    cr.line_to(*lay.to_px(s.nx, s.ny))
                cr.stroke()
            r = max(2.5, 1.2 * ppm)
            cr.new_path()
            cr.arc(x, y, r, 0, 2 * math.pi)
            cr.set_source_rgba(*col, 0.85)
            cr.fill()
            if tap:
                # a tap that libinput would have turned into a click
                cr.new_path()
                cr.arc(x, y, r + 3.5, 0, 2 * math.pi)
                if v.can_tap:
                    cr.set_source_rgba(*TAP_RING, 0.95)
                    cr.set_line_width(2.2)
                else:
                    cr.set_source_rgba(*col, 0.6)
                    cr.set_line_width(1.0)
                cr.stroke()

    def _draw_active(self, cr, lay: Layout, t: Touch) -> None:
        v = evaluate(t, self.cfg, self.edges)
        col = COLORS[v.category]
        ppm = self.px_per_mm(lay)
        if len(t.samples) > 1:
            cr.set_source_rgba(*col, 0.7)
            cr.set_line_width(2)
            cr.move_to(*lay.to_px(t.start.nx, t.start.ny))
            for s in t.samples[1:]:
                cr.line_to(*lay.to_px(s.nx, s.ny))
            cr.stroke()
        s = t.samples[-1]
        x, y = lay.to_px(s.nx, s.ny)
        r = 5 * ppm
        cr.new_path()
        cr.arc(x, y, r, 0, 2 * math.pi)
        cr.set_source_rgba(*col, 0.55)
        cr.fill_preserve()
        cr.set_source_rgba(*col, 1)
        cr.set_line_width(2)
        cr.stroke()
        cr.set_source_rgb(1, 1, 1)
        cr.select_font_face("sans-serif", 0, 1)
        cr.set_font_size(max(10, r * 0.7))
        label = str(t.slot)
        ext = cr.text_extents(label)
        cr.move_to(x - ext.width / 2 - ext.x_bearing, y - ext.height / 2 - ext.y_bearing)
        cr.show_text(label)

    def _draw_legend(self, cr, lay: Layout, w: float, h: float) -> None:
        cr.select_font_face("sans-serif", 0, 0)
        cr.set_font_size(11.5)
        items = [("finger", "Finger"), ("zone", "Zone palm"), ("typing", "Typing palm"),
                 ("released", "Released"), ("hw", "Firmware palm"),
                 ("edge", "libinput edge"), (None, "Tap that would click")]
        x, y = lay.ox, lay.oy + lay.h + 22
        for key, text in items:
            item_w = 14 + cr.text_extents(text).x_advance
            if x > lay.ox and x + item_w > lay.ox + lay.w:
                x, y = lay.ox, y + 18  # wrap
            cr.new_path()
            cr.arc(x + 5, y - 4, 5, 0, 2 * math.pi)
            if key is None:
                cr.set_source_rgba(*TAP_RING, 1)
                cr.set_line_width(2)
                cr.stroke()
            else:
                cr.set_source_rgba(*COLORS[key], 0.9)
                cr.fill()
            cr.move_to(x + 14, y)
            cr.set_source_rgba(*self.fg, 0.9)
            cr.show_text(text)
            x += item_w + 18
