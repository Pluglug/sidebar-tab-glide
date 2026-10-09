# SPDX-License-Identifier: GPL-3.0-or-later

from dataclasses import replace
from time import perf_counter

import blf
import bpy
import gpu

from .icons import IconTextures
from .operator import (
    _ACTIVE_SESSIONS,
    _TIMER_INTERVAL,
    _find_region,
    _rna_pointer,
    _session_remove,
)
from .overlay import _draw_border, draw_overlay, make_geometry
from .preferences import (
    DEFAULT_HOLD_TIME_MS,
    DEFAULT_MAX_VISIBLE_ROWS,
    DEFAULT_PANEL_WIDTH,
    DEFAULT_ROW_HEIGHT,
    DEFAULT_SWITCH_TABS_ON_HOVER,
    get_preferences,
)
from .properties import collect_properties_tabs, collect_properties_targets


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
        self._draw_seen = False
        self._draw_error = False
        self._moved = False
        self._tabs = ()
        self._active_identifier = None
        self._hovered = None
        self._geometry = None
        self._first_index = 0
        self._region_size = None
        self._draw_handle = None
        self._target_draw_handle = None
        self._timer = None
        self._icons = IconTextures()

        prefs = get_preferences(context)
        self._hold_seconds = getattr(prefs, "hold_time_ms", DEFAULT_HOLD_TIME_MS) / 1000
        self._switch_on_hover = getattr(prefs, "switch_tabs_on_hover", DEFAULT_SWITCH_TABS_ON_HOVER)
        self._ui_scale = max(0.5, context.preferences.system.ui_scale)
        self._minimum_width = getattr(prefs, "panel_width", DEFAULT_PANEL_WIDTH) * self._ui_scale
        self._row_height = getattr(prefs, "row_height", DEFAULT_ROW_HEIGHT) * self._ui_scale
        self._max_rows = getattr(prefs, "max_visible_rows", DEFAULT_MAX_VISIBLE_ROWS)
        self._panel_width = self._minimum_width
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
        for area in (self._area, self._target.area, *extra_areas):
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
            self._draw_handle = self._space_class.draw_handler_add(
                self._draw_overlay,
                (),
                "WINDOW",
                "POST_PIXEL",
            )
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
        self._visible = False
        self._tabs = ()
        self._geometry = None
        self._hovered = None
        self._moved = False
        self._draw_seen = False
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
        self._first_index = 0
        self._icons.prepare(tab.icon for tab in self._tabs)
        blf.size(0, max(10, round(13 * self._ui_scale)))
        text_width = max(blf.dimensions(0, tab.label)[0] for tab in self._tabs)
        self._panel_width = max(
            self._minimum_width,
            text_width + 48 * self._ui_scale,
            blf.dimensions(0, self._title())[0] + 24 * self._ui_scale,
        )
        self._pending_since = None
        self._visible = True
        self._rebuild_geometry()
        self._tag_redraw()

    def _rebuild_geometry(self):
        focus = next(
            (i for i, tab in enumerate(self._tabs) if tab.identifier == self._active_identifier), 0
        )
        self._geometry = make_geometry(
            region_width=self._region.width,
            region_height=self._region.height,
            anchor_x=self._anchor_x - self._region.x,
            anchor_y=self._anchor_y - self._region.y,
            panel_width=self._panel_width,
            row_height=self._row_height,
            category_count=len(self._tabs),
            max_visible_rows=self._max_rows,
            focus_index=focus,
            first_index=self._first_index,
            margin=10 * self._ui_scale,
            header_height=self._row_height,
        )
        self._first_index = self._geometry.first_index
        self._region_size = (self._region.width, self._region.height)
        self._draw_seen = False

    def _update_hover(self):
        self._hovered = self._geometry.category_index_at(
            self._mouse_x - self._region.x,
            self._mouse_y - self._region.y,
        )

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
                if self._region_size != (self._region.width, self._region.height):
                    self._rebuild_geometry()
                self._preview()
                self._tag_redraw()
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
            return self._finish(succeeded)
        if self._hold_started and event.type == "TAB" and event.value == "PRESS":
            self._cycle_target(-1 if event.shift else 1)
            return {"RUNNING_MODAL"}
        if self._visible:
            if event.type == "MOUSEMOVE":
                self._moved = True
                self._update_hover()
                self._preview()
            elif event.type in {"WHEELUPMOUSE", "WHEELDOWNMOUSE"}:
                direction = -1 if event.type == "WHEELUPMOUSE" else 1
                max_first = len(self._tabs) - self._geometry.visible_count
                self._first_index = min(max_first, max(0, self._first_index + direction))
                self._geometry = replace(self._geometry, first_index=self._first_index)
                self._draw_seen = False
                self._moved = True
                self._update_hover()
            self._tag_redraw()
        return {"RUNNING_MODAL"}

    def _draw_overlay(self):
        if (
            not self._visible
            or not self._owner_is_live()
            or _rna_pointer(bpy.context.window) != self._window_pointer
            or _rna_pointer(bpy.context.area) != self._area_pointer
            or _rna_pointer(bpy.context.region) != self._region_pointer
        ):
            return
        try:
            active = next(
                (
                    i
                    for i, tab in enumerate(self._tabs)
                    if tab.identifier == self._active_identifier
                ),
                None,
            )
            end = self._geometry.first_index + self._geometry.visible_count
            draw_overlay(
                categories=self._tabs,
                geometry=self._geometry,
                hovered_index=self._hovered,
                active_index=active,
                ui_scale=self._ui_scale,
                has_more_before=self._geometry.first_index > 0,
                has_more_after=end < len(self._tabs),
                title=self._title(),
                draw_icon=self._icons.draw,
            )
            self._draw_seen = True
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
            self._draw_error = True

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
            shader = gpu.shader.from_builtin("UNIFORM_COLOR")
            region = bpy.context.region
            _draw_border(
                shader,
                1,
                1,
                region.width - 1,
                region.height - 1,
                2 * self._ui_scale,
                (0.35, 0.65, 1.0, 0.9),
            )
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
            self._draw_error = True
        finally:
            gpu.state.blend_set(blend)

    def _cleanup(self):
        for handle, space_class in (
            (self._draw_handle, self._space_class),
            (self._target_draw_handle, bpy.types.SpaceProperties),
        ):
            if handle is not None:
                try:
                    space_class.draw_handler_remove(handle, "WINDOW")
                except (ReferenceError, RuntimeError, ValueError):
                    pass
        self._draw_handle = self._target_draw_handle = None
        if self._timer is not None:
            try:
                self._window_manager.event_timer_remove(self._timer)
            except (ReferenceError, RuntimeError, ValueError):
                pass
            self._timer = None
        self._icons.clear()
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
