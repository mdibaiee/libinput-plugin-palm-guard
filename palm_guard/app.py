"""Palm Guard: GTK 4 / libadwaita configurator with a live touchpad view."""

from __future__ import annotations

import sys
import time
from pathlib import Path
from typing import Optional

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GLib, Gtk  # noqa: E402

from . import config as cfgmod  # noqa: E402
from . import state as statemod  # noqa: E402
from .config import Config, Zone  # noqa: E402
from .engine import MODIFIER_KEYCODES, Axis, Tracker, evaluate  # noqa: E402
from .evdev_reader import EvdevDevice, default_touchpad  # noqa: E402
from .view import PadView  # noqa: E402

APP_ID = "dev.palmguard.Configurator"
UDEV_RULE_NAME = "70-palm-guard-touchpad.rules"
UDEV_RULE_SRC = Path(__file__).resolve().parent.parent / "udev" / UDEV_RULE_NAME
UDEV_RULE_PACKAGED = Path("/usr/lib/udev/rules.d") / UDEV_RULE_NAME
MIN_ZONE = 0.03
AUTOSAVE_DELAY_MS = 400
STATE_SAVE_INTERVAL_S = 30


class Window(Adw.ApplicationWindow):
    def __init__(self, app: Adw.Application):
        super().__init__(application=app, title="Palm Guard")
        self.app_state = statemod.load()
        win = self.app_state.get("window", {})
        self.set_default_size(int(win.get("width", 1280)), int(win.get("height", 760)))
        if win.get("maximized"):
            self.maximize()

        first_run = not cfgmod.CONFIG_FILE.exists()
        self.cfg = cfgmod.load()
        self.device: Optional[EvdevDevice] = None
        self.watch_id = 0
        self.autosave_id = 0
        self.drag = None  # (hit, start_zone, start_norm)

        info = default_touchpad()
        self.touchpad = info
        wmm = info.width_mm if info and info.width_mm else self.cfg.fallback_width_mm
        hmm = info.height_mm if info and info.height_mm else self.cfg.fallback_height_mm
        self.view = PadView(self.cfg, wmm, hmm)
        self.view.edges = cfgmod.libinput_edges(wmm, hmm)
        if first_run:
            # start from what libinput already does, then grow from there
            self.cfg.zones = cfgmod.edges_as_zones(self.view.edges)
            self._save_config()

        disp = self.app_state.get("display", {})
        for attr in ("show_history", "show_trails", "show_edges", "only_taps"):
            if isinstance(disp.get(attr), bool):
                setattr(self.view, attr, disp[attr])

        self._build_ui()
        self._open_device()
        self.view.tracker.history.extend(
            statemod.touches_from_json(self.app_state.get("history")))
        self._refresh_zone_rows()
        self._refresh_status()
        self._tick_stats()
        GLib.timeout_add(1000, self._tick_stats)
        GLib.timeout_add_seconds(STATE_SAVE_INTERVAL_S, self._periodic_state_save)

    # ------------------------------------------------------------- UI
    def _build_ui(self) -> None:
        self.toasts = Adw.ToastOverlay()
        toolbar = Adw.ToolbarView()
        header = Adw.HeaderBar()
        self.title = Adw.WindowTitle(title="Palm Guard", subtitle="")
        header.set_title_widget(self.title)

        save_btn = Gtk.Button(label="Save Plugin")
        save_btn.add_css_class("suggested-action")
        save_btn.set_tooltip_text("Write a libinput plugin file with these settings. "
                                  "(Settings themselves are saved automatically.)")
        save_btn.connect("clicked", lambda *_: self._export())
        header.pack_end(save_btn)

        toolbar.add_top_bar(header)

        self.banner = Adw.Banner()
        self.banner.set_button_label("How to fix")
        self.banner.connect("button-clicked", lambda *_: self._show_access_help())
        toolbar.add_top_bar(self.banner)

        paned = Gtk.Paned(orientation=Gtk.Orientation.HORIZONTAL)
        paned.set_shrink_start_child(False)
        paned.set_shrink_end_child(False)
        paned.set_resize_end_child(False)

        # canvas
        left = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        self.area = Gtk.DrawingArea(hexpand=True, vexpand=True, focusable=True)
        self.area.set_draw_func(self._draw)
        drag = Gtk.GestureDrag()
        drag.connect("drag-begin", self._on_drag_begin)
        drag.connect("drag-update", self._on_drag_update)
        drag.connect("drag-end", self._on_drag_end)
        self.area.add_controller(drag)
        canvas_keys = Gtk.EventControllerKey()
        canvas_keys.connect("key-pressed", self._on_canvas_key)
        self.area.add_controller(canvas_keys)
        left.append(self.area)

        hint = Gtk.Label(
            label="Drag on empty space to draw a zone · drag a zone to move it · "
                  "drag its corners to resize · Delete removes the selected zone",
            css_classes=["dim-label", "caption"], margin_bottom=6)
        left.append(hint)

        self.stats = Gtk.Label(css_classes=["caption"], margin_bottom=10, wrap=True)
        left.append(self.stats)
        paned.set_start_child(left)

        # sidebar
        page = Adw.PreferencesPage()
        page.set_size_request(380, -1)

        g_dev = Adw.PreferencesGroup(title="Touchpad")
        self.dev_row = Adw.ActionRow(title="Device")
        self.export_row = Adw.ActionRow(title="Plugin file")
        self.plugin_row = Adw.ActionRow(title="Installed plugin")
        g_dev.add(self.dev_row)
        g_dev.add(self.export_row)
        g_dev.add(self.plugin_row)
        page.add(g_dev)

        g_typing = Adw.PreferencesGroup(
            title="While typing",
            description="Touches that begin shortly after a key press are treated as palms. "
                        "libinput's own disable-while-typing only covers 200–500 ms.")
        self.typing_ms = Adw.SpinRow.new_with_range(0, 3000, 50)
        self.typing_ms.set_title("Block new touches for (ms)")
        self.typing_ms.set_subtitle("0 turns this off")
        self.typing_ms.set_value(self.cfg.typing_block_ms)
        self.typing_ms.connect("notify::value", self._on_typing_changed)
        g_typing.add(self.typing_ms)
        self.typing_mm = Adw.SpinRow.new_with_range(0, 60, 1)
        self.typing_mm.set_title("Unless it moves (mm)")
        self.typing_mm.set_subtitle("Then it moves the pointer, but never taps. 0 = never")
        self.typing_mm.set_value(self.cfg.typing_release_mm)
        self.typing_mm.connect("notify::value", self._on_typing_changed)
        g_typing.add(self.typing_mm)
        page.add(g_typing)

        self.g_zones = Adw.PreferencesGroup(
            title="Exclusion zones",
            description="Touches that begin inside a zone are palms. "
                        "With “Release on exit” they may move the pointer after leaving "
                        "the zone (dashed blue), but still never tap.\n\n"
                        "The hatched strips are libinput's own edge zones. They stay "
                        "active whatever you set here: zones can extend them, not "
                        "shrink them.")
        add_btn = Gtk.Button(icon_name="list-add-symbolic", valign=Gtk.Align.CENTER,
                             tooltip_text="Add a zone")
        add_btn.add_css_class("flat")
        add_btn.connect("clicked", lambda *_: self._add_zone(Zone(0.4, 0.4, 0.6, 0.6)))
        self.g_zones.set_header_suffix(add_btn)
        self.zone_rows: list[Gtk.Widget] = []
        page.add(self.g_zones)

        g_reset = Adw.PreferencesGroup()
        reset_row = Adw.ButtonRow(title="Reset zones to libinput's edges")
        reset_row.connect("activated", lambda *_: self._reset_zones())
        g_reset.add(reset_row)
        page.add(g_reset)

        g_test = Adw.PreferencesGroup(
            title="Typing test",
            description="Type here with your hands in their normal position. "
                        "Key presses in this window drive the typing rule in the live view.")
        self.test_view = Gtk.TextView(wrap_mode=Gtk.WrapMode.WORD_CHAR, top_margin=8,
                                      bottom_margin=8, left_margin=8, right_margin=8)
        self.test_view.set_size_request(-1, 110)
        self.test_view.get_buffer().set_text(str(self.app_state.get("typing_test", "")))
        frame = Gtk.Frame(child=self.test_view)
        g_test.add(frame)
        page.add(g_test)

        g_show = Adw.PreferencesGroup(title="Display")
        r_hist = Adw.SwitchRow(title="Show where touches began", active=self.view.show_history)
        r_hist.connect("notify::active", lambda r, _p: self._set_view("show_history", r.get_active()))
        g_show.add(r_hist)
        r_trail = Adw.SwitchRow(title="Show trails", active=self.view.show_trails)
        r_trail.connect("notify::active", lambda r, _p: self._set_view("show_trails", r.get_active()))
        g_show.add(r_trail)
        r_edges = Adw.SwitchRow(title="Show libinput's built-in edges", active=self.view.show_edges)
        r_edges.connect("notify::active", lambda r, _p: self._set_view("show_edges", r.get_active()))
        g_show.add(r_edges)
        r_taps = Adw.SwitchRow(title="Only show taps", active=self.view.only_taps)
        r_taps.connect("notify::active", lambda r, _p: self._set_view("only_taps", r.get_active()))
        g_show.add(r_taps)
        clear_row = Adw.ButtonRow(title="Clear touch history")
        clear_row.connect("activated", lambda *_: self._clear_history())
        g_show.add(clear_row)
        page.add(g_show)

        paned.set_end_child(page)
        paned.set_position(int(self.app_state.get("window", {}).get("paned", 860)))
        self.paned = paned

        toolbar.set_content(paned)
        self.toasts.set_child(toolbar)
        self.set_content(self.toasts)

        keys = Gtk.EventControllerKey()
        keys.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)
        keys.connect("key-pressed", self._on_any_key)
        self.add_controller(keys)

        self.connect("close-request", self._on_close)

    def _draw(self, area, cr, w, h) -> None:
        c = area.get_color()
        self.view.draw(cr, w, h, fg=(c.red, c.green, c.blue))

    # ------------------------------------------------------------- device
    def _ensure_tracker(self, ax: Axis, ay: Axis) -> None:
        """(Re)create the tracker for these axes, keeping recorded touches."""
        old = self.view.tracker
        tracker = Tracker(ax, ay, self.view.width_mm, self.view.height_mm)
        tracker.on_frame = self.area.queue_draw
        if old:
            tracker.history = old.history
            tracker.last_key_time = old.last_key_time
        self.view.tracker = tracker

    def _open_device(self) -> None:
        self.access_error = None
        if self.view.tracker is None:
            # placeholder axes so recorded touches can be shown without a device
            self._ensure_tracker(Axis(0, 1000, 0), Axis(0, 1000, 0))
        if not self.touchpad:
            self.access_error = "No touchpad found."
            return
        try:
            self.device = EvdevDevice(self.touchpad.path)
            ax, ay = self.device.axes()
        except PermissionError:
            self.device = None
            self.access_error = "permission"
            return
        except OSError as e:
            self.device = None
            self.access_error = str(e)
            return
        if self.touchpad.width_mm is None and ax.resolution > 0:
            self.view.width_mm = (ax.maximum - ax.minimum) / ax.resolution
        if self.touchpad.height_mm is None and ay.resolution > 0:
            self.view.height_mm = (ay.maximum - ay.minimum) / ay.resolution
        self.view.edges = cfgmod.libinput_edges(self.view.width_mm, self.view.height_mm)
        self._ensure_tracker(ax, ay)
        self.watch_id = GLib.unix_fd_add_full(
            GLib.PRIORITY_DEFAULT, self.device.fd,
            GLib.IOCondition.IN | GLib.IOCondition.HUP | GLib.IOCondition.ERR,
            self._on_device_readable)

    def _on_device_readable(self, _fd, cond) -> bool:
        if cond & (GLib.IOCondition.HUP | GLib.IOCondition.ERR):
            self.access_error = "The touchpad went away."
            self._refresh_status()
            self.watch_id = 0
            return False
        now = time.monotonic()
        try:
            events = self.device.read_events()
        except OSError as e:
            self.access_error = str(e)
            self._refresh_status()
            self.watch_id = 0
            return False
        tracker = self.view.tracker
        for etype, code, value in events:
            tracker.feed(etype, code, value, now)
        return True

    def _on_close(self, *_):
        if self.autosave_id:
            GLib.source_remove(self.autosave_id)
            self.autosave_id = 0
        self._save_config()
        self._save_state()
        if self.watch_id:
            GLib.source_remove(self.watch_id)
        if self.device:
            self.device.close()
        return False

    # ------------------------------------------------------------- state
    def _changed(self) -> None:
        """Settings changed: redraw, and save them shortly (autosave)."""
        self.area.queue_draw()
        if self.autosave_id:
            GLib.source_remove(self.autosave_id)
        self.autosave_id = GLib.timeout_add(AUTOSAVE_DELAY_MS, self._autosave)
        self._refresh_status()

    def _autosave(self) -> bool:
        self.autosave_id = 0
        self._save_config()
        return False

    def _save_config(self) -> None:
        try:
            cfgmod.save(self.cfg)
        except OSError as e:
            self.toasts.add_toast(Adw.Toast(title=f"Couldn't save settings: {e}"))

    def _save_state(self) -> None:
        buf = self.test_view.get_buffer()
        data = {
            "window": {
                "width": self.get_width() or 1280,
                "height": self.get_height() or 760,
                "maximized": self.is_maximized(),
                "paned": self.paned.get_position(),
            },
            "display": {attr: getattr(self.view, attr) for attr in
                        ("show_history", "show_trails", "show_edges", "only_taps")},
            "typing_test": buf.get_text(buf.get_start_iter(), buf.get_end_iter(), False),
            "history": statemod.touches_to_json(self.view.tracker.history
                                                if self.view.tracker else []),
        }
        if self.is_maximized():  # keep the last unmaximized size
            data["window"]["width"] = self.app_state.get("window", {}).get("width", 1280)
            data["window"]["height"] = self.app_state.get("window", {}).get("height", 760)
        try:
            statemod.save(data)
            self.app_state = data
        except OSError:
            pass

    def _periodic_state_save(self) -> bool:
        self._save_state()
        return True

    def _refresh_status(self) -> None:
        exported = cfgmod.exported_state(self.cfg)
        self.title.set_subtitle({
            "missing": "Plugin not saved yet",
            "outdated": "Settings changed since the plugin was saved",
            "current": "",
        }[exported])
        self.export_row.set_subtitle({
            "missing": "Not saved yet: click Save Plugin",
            "outdated": f"{cfgmod.GENERATED_PLUGIN} (out of date)",
            "current": str(cfgmod.GENERATED_PLUGIN),
        }[exported])

        if self.touchpad:
            self.dev_row.set_subtitle(f"{self.touchpad.name}\n{self.touchpad.path} · "
                                      f"{self.view.width_mm:.0f} × {self.view.height_mm:.0f} mm")
        else:
            self.dev_row.set_subtitle("No touchpad found")

        if self.access_error == "permission":
            self.banner.set_title("Can't read the touchpad: permission denied. "
                                  "The live view needs a one-time udev rule.")
            self.banner.set_revealed(True)
        elif self.access_error:
            self.banner.set_title(self.access_error)
            self.banner.set_revealed(True)
        else:
            self.banner.set_revealed(False)

        state = cfgmod.installed_state(self.cfg)
        text = {
            "missing": "Not installed",
            "default": "Package default is active, not your settings",
            "current": "Installed and matches these settings",
            "outdated": "Installed, but differs from these settings",
            "unreadable": "Can't read the installed plugin",
        }[state]
        self.plugin_row.set_subtitle(text)

    def _tick_stats(self) -> bool:
        tr = self.view.tracker
        if not tr:
            self.stats.set_label("")
            return True
        done = [t for t in tr.history if t.ended]
        taps = [t for t in done if t.tap_like()]
        counts: dict[str, int] = {}
        tap_clicks = 0
        for t in done:
            v = evaluate(t, self.cfg, self.view.edges)
            counts[v.category] = counts.get(v.category, 0) + 1
            if t.tap_like() and v.can_tap:
                tap_clicks += 1
        blocked = sum(n for k, n in counts.items() if k not in ("finger", "released"))
        self.stats.set_label(
            f"{len(done)} touches recorded · {len(taps)} tap-like · "
            f"{tap_clicks} would click with these settings · "
            f"{blocked} blocked as palms · {counts.get('released', 0)} released")
        return True

    def _set_view(self, attr: str, value: bool) -> None:
        setattr(self.view, attr, value)
        self.area.queue_draw()

    def _clear_history(self) -> None:
        if self.view.tracker:
            self.view.tracker.clear()
        self.area.queue_draw()
        self._save_state()

    def _on_typing_changed(self, *_):
        self.cfg.typing_block_ms = int(self.typing_ms.get_value())
        self.cfg.typing_release_mm = float(self.typing_mm.get_value())
        self._changed()

    # ------------------------------------------------------------- zones
    def _refresh_zone_rows(self) -> None:
        for row in self.zone_rows:
            self.g_zones.remove(row)
        self.zone_rows = []
        for i, z in enumerate(self.cfg.zones):
            row = Adw.ActionRow(title=f"Zone {i + 1}", activatable=True)
            row.set_subtitle(
                f"x {z.x0 * 100:.0f}–{z.x1 * 100:.0f}%  ·  y {z.y0 * 100:.0f}–{z.y1 * 100:.0f}%")
            if i == self.view.selected:
                row.add_css_class("accent")
            row.connect("activated", lambda _r, i=i: self._select(i))

            sw = Gtk.Switch(active=z.release_on_exit, valign=Gtk.Align.CENTER,
                            tooltip_text="Release on exit")
            sw.connect("notify::active", lambda s, _p, i=i: self._set_release(i, s.get_active()))
            lbl = Gtk.Label(label="Release on exit", css_classes=["dim-label", "caption"])
            row.add_suffix(lbl)
            row.add_suffix(sw)

            rm = Gtk.Button(icon_name="user-trash-symbolic", valign=Gtk.Align.CENTER,
                            tooltip_text="Remove zone")
            rm.add_css_class("flat")
            rm.connect("clicked", lambda _b, i=i: self._remove_zone(i))
            row.add_suffix(rm)

            self.g_zones.add(row)
            self.zone_rows.append(row)

    def _update_zone_subtitles(self) -> None:
        for row, z in zip(self.zone_rows, self.cfg.zones):
            row.set_subtitle(
                f"x {z.x0 * 100:.0f}–{z.x1 * 100:.0f}%  ·  y {z.y0 * 100:.0f}–{z.y1 * 100:.0f}%")

    def _select(self, i: Optional[int]) -> None:
        self.view.selected = i
        self._refresh_zone_rows()
        self.area.queue_draw()

    def _set_release(self, i: int, value: bool) -> None:
        self.cfg.zones[i].release_on_exit = value
        self._changed()

    def _add_zone(self, z: Zone) -> None:
        self.cfg.zones.append(z.normalized())
        self.view.selected = len(self.cfg.zones) - 1
        self._refresh_zone_rows()
        self._changed()

    def _reset_zones(self) -> None:
        self.cfg.zones = cfgmod.edges_as_zones(self.view.edges)
        self.view.selected = None
        self._refresh_zone_rows()
        self._changed()

    def _remove_zone(self, i: int) -> None:
        del self.cfg.zones[i]
        self.view.selected = None
        self._refresh_zone_rows()
        self._changed()

    def _on_canvas_key(self, _c, keyval, _code, _state) -> bool:
        if keyval in (Gdk.KEY_Delete, Gdk.KEY_BackSpace) and self.view.selected is not None:
            self._remove_zone(self.view.selected)
            return True
        if keyval == Gdk.KEY_Escape:
            self._select(None)
            return True
        return False

    # drag handling
    def _on_drag_begin(self, gesture, x, y):
        self.area.grab_focus()
        lay = self.view.layout(self.area.get_width(), self.area.get_height())
        hit = self.view.hit_test(lay, x, y)
        nx, ny = lay.to_norm(x, y)
        if hit:
            z = self.cfg.zones[hit.zone]
            self.drag = (hit, Zone(z.x0, z.y0, z.x1, z.y1, z.release_on_exit), (x, y))
            if self.view.selected != hit.zone:
                self._select(hit.zone)
        elif 0 <= nx <= 1 and 0 <= ny <= 1:
            self.drag = ("new", (nx, ny), (x, y))
            self.view.draft = Zone(nx, ny, nx, ny)
            self._select(None)
        else:
            self.drag = None
            self._select(None)

    def _on_drag_update(self, gesture, dx, dy):
        if not self.drag:
            return
        lay = self.view.layout(self.area.get_width(), self.area.get_height())
        kind, start, (sx, sy) = self.drag
        ndx, ndy = dx / lay.w, dy / lay.h
        if kind == "new":
            nx0, ny0 = start
            self.view.draft = Zone(nx0, ny0, nx0 + ndx, ny0 + ndy)
            self.area.queue_draw()
            return
        hit, z0 = kind, start
        z = self.cfg.zones[hit.zone]
        if hit.part == "move":
            w, h = z0.x1 - z0.x0, z0.y1 - z0.y0
            x0 = min(max(z0.x0 + ndx, 0.0), 1.0 - w)
            y0 = min(max(z0.y0 + ndy, 0.0), 1.0 - h)
            z.x0, z.y0, z.x1, z.y1 = x0, y0, x0 + w, y0 + h
        else:
            x0, y0, x1, y1 = z0.x0, z0.y0, z0.x1, z0.y1
            if "l" in hit.part:
                x0 = min(max(z0.x0 + ndx, 0.0), x1 - MIN_ZONE)
            if "r" in hit.part:
                x1 = max(min(z0.x1 + ndx, 1.0), x0 + MIN_ZONE)
            if "t" in hit.part:
                y0 = min(max(z0.y0 + ndy, 0.0), y1 - MIN_ZONE)
            if "b" in hit.part:
                y1 = max(min(z0.y1 + ndy, 1.0), y0 + MIN_ZONE)
            z.x0, z.y0, z.x1, z.y1 = x0, y0, x1, y1
        self._update_zone_subtitles()
        self._changed()

    def _on_drag_end(self, gesture, dx, dy):
        if self.drag and self.drag[0] == "new" and self.view.draft:
            z = self.view.draft.normalized()
            self.view.draft = None
            if z.x1 - z.x0 >= MIN_ZONE and z.y1 - z.y0 >= MIN_ZONE:
                self._add_zone(z)
            self.area.queue_draw()
        self.drag = None

    # ------------------------------------------------------------- keys
    def _on_any_key(self, _c, keyval, keycode, _state) -> bool:
        evdev_code = keycode - 8  # XKB keycodes are evdev codes + 8
        if evdev_code not in MODIFIER_KEYCODES and self.view.tracker:
            self.view.tracker.key_pressed(time.monotonic())
        return False

    # ------------------------------------------------------------- plugin export
    def _export(self) -> None:
        try:
            self._save_config()
            path = cfgmod.write_plugin(self.cfg)
        except OSError as e:
            self.toasts.add_toast(Adw.Toast(title=f"Couldn't write the plugin: {e}"))
            return
        self._refresh_status()

        dlg = Adw.AlertDialog(
            heading="Plugin saved", prefer_wide_layout=True,
            body=f"Your settings are in this libinput plugin file:\n{cfgmod.tilde(path)}\n\n"
                  "To use it, run the commands below in a terminal. Your copy in "
                 "/etc/libinput/plugins replaces the package's default plugin. "
                 "libinput loads plugins only when Niri starts, so log out and back "
                 "in afterwards. Do this again whenever you change the settings.")
        dlg.set_extra_child(self._command_box(cfgmod.install_command(path)))
        dlg.add_response("close", "Close")
        dlg.add_response("folder", "Open Folder")
        dlg.add_response("copy", "Copy Commands")
        dlg.set_default_response("copy")
        dlg.set_close_response("close")

        def on_response(_d, resp):
            if resp == "copy":
                Gdk.Display.get_default().get_clipboard().set(cfgmod.install_command(path))
                self.toasts.add_toast(Adw.Toast(title="Commands copied"))
            elif resp == "folder":
                Gtk.FileLauncher.new(Gio.File.new_for_path(str(path))).open_containing_folder(
                    self, None, None)
            self._refresh_status()

        dlg.connect("response", on_response)
        dlg.present(self)

    def _command_box(self, command: str) -> Gtk.Widget:
        lbl = Gtk.Label(label=command, selectable=True, wrap=True, xalign=0, justify=Gtk.Justification.LEFT,
                        css_classes=["monospace"], margin_top=10, margin_bottom=10,
                        margin_start=12, margin_end=12)
        lbl.set_wrap_mode(2)  # WORD_CHAR
        card = Gtk.Box(css_classes=["card"])
        card.append(lbl)
        return card

    def _command_dialog(self, heading: str, body: str, command: Optional[str]) -> None:
        dlg = Adw.AlertDialog(heading=heading, body=body, prefer_wide_layout=True)
        if command:
            dlg.set_extra_child(self._command_box(command))
            dlg.add_response("copy", "Copy Commands")
        dlg.add_response("retry", "Try Again")
        dlg.add_response("close", "Close")
        dlg.set_close_response("close")

        def on_response(_d, resp):
            if resp == "copy":
                Gdk.Display.get_default().get_clipboard().set(command)
                self.toasts.add_toast(Adw.Toast(title="Commands copied"))
            elif resp == "retry":
                self._open_device_again()

        dlg.connect("response", on_response)
        dlg.present(self)

    def _show_access_help(self) -> None:
        if self.access_error != "permission":
            self._open_device_again()
            return
        trigger = ("# apply the rule to input devices now\n"
                   "sudo udevadm trigger --subsystem-match=input --action=change")
        if UDEV_RULE_PACKAGED.exists() or Path("/etc/udev/rules.d", UDEV_RULE_NAME).exists():
            self._command_dialog(
                "Allow reading the touchpad",
                "The udev rule that lets you read the touchpad is installed but not "
                "applied yet. Log out and back in, or apply it now with:",
                trigger)
            return
        self._command_dialog(
            "Allow reading the touchpad",
            "Palm Guard's udev rule gives the user at the active seat read access to "
            "touchpads only (not keyboards). The package installs it; when running "
            "from source, install it with:",
            "# install the touchpad read-access rule\n"
            f"sudo install -Dm644 {UDEV_RULE_SRC} /etc/udev/rules.d/{UDEV_RULE_NAME}\n"
            "# reload udev rules\n"
            "sudo udevadm control --reload\n"
            f"{trigger}")

    def _open_device_again(self) -> None:
        if self.device:
            return
        self._open_device()
        self._refresh_status()


class App(Adw.Application):
    def __init__(self):
        super().__init__(application_id=APP_ID)

    def do_activate(self):
        win = self.props.active_window or Window(self)
        win.present()


def main() -> int:
    return App().run(sys.argv)
