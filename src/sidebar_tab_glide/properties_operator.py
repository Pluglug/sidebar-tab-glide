# SPDX-License-Identifier: GPL-3.0-or-later

from time import perf_counter

import bpy
import gpu

from . import overlay
from .operator import (
    _ACTIVE_SESSIONS,
    _TIMER_INTERVAL,
    _find_region,
    _rna_pointer,
    _session_remove,
)
from .preferences import (
    DEFAULT_EDGE_SCROLL_SPEED,
    DEFAULT_HOLD_TIME_MS,
    DEFAULT_LIST_PLACEMENT,
    DEFAULT_MAX_VISIBLE_ROWS,
    DEFAULT_SWITCH_TABS_ON_HOVER,
    get_preferences,
)
from .properties import collect_properties_tabs, collect_properties_targets
from .rounded_rect import draw_rounded_rect


class WM_OT_properties_tab_glide(bpy.types.Operator):
    bl_idname = "wm.properties_tab_glide"
    bl_label = "Properties Tab Glide"
    bl_description = "Hold and glide to switch tabs in the nearest Properties editor"
    bl_options = {"INTERNAL"}

    @classmethod
    def poll(cls, context):
        return bool(
            context.window
            and context.area
            and context.space_data
            and _find_region(context.area, "WINDOW") is not None
            and hasattr(type(context.space_data), "draw_handler_add")
        )

    def invoke(self, context, event):
        if any(session.owns_window(context.window) for session in _ACTIVE_SESSIONS):
            self.report({"WARNING"}, "Tab Glide is already active")
            return {"CANCELLED"}
        self._targets, self._target_index = collect_properties_targets(
            context.screen,
            context.area,
            event.mouse_x,
            event.mouse_y,
        )
        if not self._targets:
            self.report({"INFO"}, "No Properties editor in this screen")
            return {"CANCELLED"}

        overlay.close()
        self._window_manager = context.window_manager
        self._window = context.window
        self._screen = context.screen
        self._area = context.area
        self._region = _find_region(self._area, "WINDOW")
        self._space_class = type(context.space_data)
        self._window_pointer = _rna_pointer(self._window)
        self._screen_pointer = _rna_pointer(self._screen)
        self._area_pointer = _rna_pointer(self._area)
        self._space_pointer = _rna_pointer(context.space_data)
        self._region_pointer = _rna_pointer(self._region)
        self._trigger_type = event.type
        self._started_at = perf_counter()
        self._mouse_x, self._mouse_y = event.mouse_x, event.mouse_y
        self._anchor_x, self._anchor_y = event.mouse_x, event.mouse_y
        self._terminated = False
        self._hold_started = False
        self._visible = False
        self._pending_since = None
        self._target_draw_seen = False
        self._draw_error = False
        self._moved = False
        self._tabs = ()
        self._active_identifier = None
        self._hovered = None
        self._geometry = None
        self._region_size = None
        self._target_draw_handle = None
        self._timer = None
        self._layout_frame = 0
        self._list_handed_off = False
        self._edge_paused = False
        self._next_edge_scroll_at = None

        prefs = get_preferences(context)
        self._hold_seconds = getattr(prefs, "hold_time_ms", DEFAULT_HOLD_TIME_MS) / 1000
        self._switch_on_hover = getattr(prefs, "switch_tabs_on_hover", DEFAULT_SWITCH_TABS_ON_HOVER)
        self._ui_scale = max(0.5, context.preferences.system.ui_scale)
        self._prefer_right = (
            getattr(prefs, "list_placement", DEFAULT_LIST_PLACEMENT) == "CURSOR_RIGHT"
        )
        self._edge_scroll_seconds = 1.0 / max(
            2, getattr(prefs, "edge_scroll_speed", DEFAULT_EDGE_SCROLL_SPEED)
        )
        self._max_rows = getattr(prefs, "max_visible_rows", DEFAULT_MAX_VISIBLE_ROWS)
        try:
            self._timer = self._window_manager.event_timer_add(_TIMER_INTERVAL, window=self._window)
            context.window_manager.modal_handler_add(self)
        except (RuntimeError, ValueError):
            self._cleanup()
            return {"CANCELLED"}
        _ACTIVE_SESSIONS.append(self)
        return {"RUNNING_MODAL"}

    @property
    def _target(self):
        return self._targets[self._target_index]

    def owns_window(self, window):
        return _rna_pointer(window) == self._window_pointer

    def _owner_is_live(self):
        try:
            return (
                _rna_pointer(self._window.screen) == self._screen_pointer
                and any(_rna_pointer(a) == self._area_pointer for a in self._screen.areas)
                and _rna_pointer(self._area.spaces.active) == self._space_pointer
                and any(_rna_pointer(r) == self._region_pointer for r in self._area.regions)
                and self._target.is_live(self._screen)
            )
        except (AttributeError, ReferenceError, RuntimeError):
            return False

    def _tag_redraw(self, *extra_areas):
        for area in (self._target.area, *extra_areas):
            try:
                area.tag_redraw()
            except (ReferenceError, RuntimeError):
                pass

    def _restore_target(self, target):
        if not target.mutated:
            return True
        if not target.is_live(self._screen, active=False):
            return False
        try:
            target.space.context = target.original_context
            target.area.tag_redraw()
            target.mutated = False
            return True
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
            return False

    def _begin_hold(self):
        self._hold_started = True
        try:
            self._target_draw_handle = bpy.types.SpaceProperties.draw_handler_add(
                self._draw_target,
                (),
                "WINDOW",
                "POST_PIXEL",
            )
            self._wait_for_target_draw()
        except (AttributeError, RuntimeError, ValueError):
            self._draw_error = True

    def _wait_for_target_draw(self):
        overlay.close()
        self._edge_paused = False
        self._next_edge_scroll_at = None
        self._visible = False
        self._tabs = ()
        self._geometry = None
        self._hovered = None
        self._moved = False
        self._target_draw_seen = False
        self._pending_since = perf_counter()
        self._anchor_x, self._anchor_y = self._mouse_x, self._mouse_y
        self._tag_redraw()

    def _title(self):
        if len(self._targets) == 1:
            return "Properties"
        return f"Properties {self._target_index + 1}/{len(self._targets)} · Tab"

    def _collect_after_draw(self):
        if not self._target_draw_seen:
            return
        snapshot = collect_properties_tabs(self._window, self._target)
        if snapshot is None:
            return
        self._tabs, self._active_identifier = snapshot
        self._target.original_context = self._active_identifier
        self._pending_since = None
        self._visible = True
        self._rebuild_geometry()
        self._tag_redraw()

    def _area_signature(self):
        return (
            self._area.x,
            self._area.y,
            self._area.width,
            self._area.height,
            *((r.type, r.x, r.y, r.width, r.height) for r in self._area.regions),
        )

    def _rebuild_geometry(self):
        focus = next(
            (i for i, tab in enumerate(self._tabs) if tab.identifier == self._active_identifier), 0
        )
        current = next(
            (
                i
                for i, tab in enumerate(self._tabs)
                if tab.identifier == self._target.original_context
            ),
            None,
        )
        self._geometry = overlay.open_list(
            self._window,
            self._area,
            tuple(tab.label for tab in self._tabs),
            focus,
            self._anchor_x,
            self._anchor_y,
            current_index=current,
            prefer_right=self._prefer_right,
            max_rows=self._max_rows,
            icons=tuple(tab.icon for tab in self._tabs),
            title=self._title(),
        )
        self._layout_frame = overlay.frames_drawn()
        self._region_size = self._area_signature()
        if self._geometry is None:
            self._draw_error = True

    @property
    def _draw_seen(self):
        return self._geometry is not None and overlay.frames_drawn() > self._layout_frame

    def _update_hover(self):
        if self._geometry is None:
            self._hovered = None
            return
        self._hovered = self._geometry.row_at(self._mouse_x, self._mouse_y)
        overlay.update(self._geometry, self._hovered, self._mouse_y)

    def _scroll(self, direction):
        layout = self._geometry.scrolled(direction)
        if layout is self._geometry:
            return
        self._geometry = layout
        self._layout_frame = overlay.frames_drawn()
        self._update_hover()

    def _process_edge_scroll(self):
        if not self._moved or self._edge_paused or not self._draw_seen:
            self._next_edge_scroll_at = None
            return
        direction = self._geometry.edge_scroll(self._mouse_x, self._mouse_y)
        if not direction:
            self._next_edge_scroll_at = None
            return
        now = perf_counter()
        if self._next_edge_scroll_at is None:
            self._next_edge_scroll_at = now + self._edge_scroll_seconds
        elif now >= self._next_edge_scroll_at:
            self._scroll(direction)
            self._next_edge_scroll_at = now + self._edge_scroll_seconds

    def _apply_tab(self, identifier):
        if not self._target.is_live(self._screen):
            return False
        try:
            self._target.space.context = identifier
            self._target.mutated = identifier != self._target.original_context
            self._active_identifier = identifier
            self._tag_redraw()
            return True
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
            return False

    def _preview(self):
        if self._draw_seen and self._moved and self._switch_on_hover and self._hovered is not None:
            identifier = self._tabs[self._hovered].identifier
            if identifier != self._active_identifier:
                self._apply_tab(identifier)

    def _cycle_target(self, direction):
        if len(self._targets) < 2:
            return
        previous_area = self._target.area
        if not self._restore_target(self._target):
            self._draw_error = True
            return
        for offset in range(1, len(self._targets) + 1):
            index = (self._target_index + offset * direction) % len(self._targets)
            if self._targets[index].is_live(self._screen):
                self._target_index = index
                break
        self._wait_for_target_draw()
        # タブ未変更でも、旧エリアの描画済みの枠は再描画するまで残る。
        self._tag_redraw(previous_area)

    def modal(self, context, event):
        if self._terminated:
            return {"CANCELLED"}
        if (
            not self.owns_window(context.window)
            or not self._owner_is_live()
            or event.type == "WINDOW_DEACTIVATE"
        ):
            return self._finish(False)
        if self._draw_error:
            self.report({"WARNING"}, "Properties Tab Glide could not draw the chooser")
            return self._finish(False)
        if event.type == "TIMER":
            if not self._hold_started and perf_counter() - self._started_at >= self._hold_seconds:
                self._begin_hold()
            if self._pending_since is not None:
                try:
                    self._collect_after_draw()
                except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
                    return self._finish(False)
                if self._pending_since is not None and perf_counter() - self._pending_since > 1:
                    self.report({"WARNING"}, "Properties tabs are not ready")
                    return self._finish(False)
            if self._visible:
                if self._region_size != self._area_signature():
                    self._rebuild_geometry()
                    if self._moved:
                        self._update_hover()
                self._preview()
                self._process_edge_scroll()
            return {"PASS_THROUGH"}

        self._mouse_x, self._mouse_y = event.mouse_x, event.mouse_y
        if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
            return self._finish(False)
        if event.type == self._trigger_type and event.value == "RELEASE":
            if not self._visible or not self._draw_seen or not self._moved:
                return self._finish(False)
            self._update_hover()
            if self._hovered is None:
                return self._finish(False)
            succeeded = self._apply_tab(self._tabs[self._hovered].identifier)
            if succeeded:
                self._target.mutated = False
                overlay.close(confirmed=self._hovered)
                self._list_handed_off = True
            return self._finish(succeeded)
        if self._hold_started and event.type == "TAB" and event.value == "PRESS":
            self._cycle_target(-1 if event.shift else 1)
            return {"RUNNING_MODAL"}
        if self._visible:
            if event.type == "MOUSEMOVE":
                if not self._draw_seen:
                    # Paint cursors need a real region under the pointer first.
                    return {"PASS_THROUGH"}
                self._moved = True
                self._edge_paused = False
                self._update_hover()
                self._preview()
                self._process_edge_scroll()
            elif event.type in {"WHEELUPMOUSE", "WHEELDOWNMOUSE"}:
                self._edge_paused = True
                self._moved = True
                self._scroll(-1 if event.type == "WHEELUPMOUSE" else 1)
        return {"RUNNING_MODAL"}

    def _draw_target(self):
        if (
            not self._owner_is_live()
            or _rna_pointer(bpy.context.window) != self._window_pointer
            or _rna_pointer(bpy.context.area) != self._target.area_pointer
            or bpy.context.region.type != "WINDOW"
        ):
            return
        self._target_draw_seen = True
        blend = gpu.state.blend_get()
        try:
            gpu.state.blend_set("ALPHA")
            region = bpy.context.region
            draw_rounded_rect(
                1,
                region.height - 1,
                region.width - 2,
                region.height - 2,
                0,
                top_color=(0, 0, 0, 0),
                outline_color=(0.35, 0.65, 1.0, 0.9),
                outline_width=2 * self._ui_scale,
            )
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
            self._draw_error = True
        finally:
            gpu.state.blend_set(blend)

    def _cleanup(self):
        if not self._list_handed_off:
            overlay.close()
        if self._target_draw_handle is not None:
            try:
                bpy.types.SpaceProperties.draw_handler_remove(self._target_draw_handle, "WINDOW")
            except (ReferenceError, RuntimeError, ValueError):
                pass
        self._target_draw_handle = None
        if self._timer is not None:
            try:
                self._window_manager.event_timer_remove(self._timer)
            except (ReferenceError, RuntimeError, ValueError):
                pass
            self._timer = None
        self._visible = False
        self._tag_redraw()
        _session_remove(self)

    def _finish(self, committed):
        self._terminated = True
        restored = True
        for target in self._targets:
            restored = self._restore_target(target) and restored
        if not restored:
            self.report({"WARNING"}, "A previous Properties tab could not be restored")
        self._cleanup()
        return {"FINISHED"} if committed else {"CANCELLED"}

    def cancel_from_unregister(self):
        self._finish(False)

    def cancel(self, _context):
        self.cancel_from_unregister()
