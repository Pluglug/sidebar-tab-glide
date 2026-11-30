# SPDX-License-Identifier: GPL-3.0-or-later

from time import perf_counter

import bpy
from bpy.props import BoolProperty

from . import overlay
from .categories import collect_runtime_sidebar_state
from .keymaps import REGION_TOGGLE_PIE_MENU
from .preferences import (
    DEFAULT_EDGE_SCROLL_SPEED,
    DEFAULT_HOLD_TIME_MS,
    DEFAULT_LIST_PLACEMENT,
    DEFAULT_MAX_VISIBLE_ROWS,
    DEFAULT_SWITCH_TABS_ON_HOVER,
    get_preferences,
)

_ACTIVE_SESSIONS = []
_TIMER_INTERVAL = 1.0 / 60.0
_SIDEBAR_DRAW_TIMEOUT = 0.5


def _rna_pointer(value):
    try:
        return int(value.as_pointer())
    except (AttributeError, ReferenceError, TypeError):
        return 0


def _find_region(area, region_type):
    try:
        return next((region for region in area.regions if region.type == region_type), None)
    except ReferenceError:
        return None


def _session_remove(session):
    _ACTIVE_SESSIONS[:] = [item for item in _ACTIVE_SESSIONS if item is not session]


def cancel_active_sessions():
    for session in tuple(_ACTIVE_SESSIONS):
        session.cancel_from_unregister()
    _ACTIVE_SESSIONS.clear()


class WM_OT_sidebar_tab_glide(bpy.types.Operator):
    bl_idname = "wm.sidebar_tab_glide"
    bl_label = "Sidebar Tab Glide"
    bl_description = "Tap to toggle the Sidebar, or hold and glide to a tab"
    bl_options = {"INTERNAL"}

    native_region_pie_on_drag: BoolProperty(
        options={"HIDDEN", "SKIP_SAVE"},
        default=False,
    )

    @classmethod
    def poll(cls, context):
        area = context.area
        region = context.region
        space = context.space_data
        return bool(
            context.window
            and area
            and region
            and region.type == "WINDOW"
            and space
            and hasattr(bpy.types.WindowManager, "draw_cursor_add")
            and hasattr(space, "show_region_ui")
            and _find_region(area, "UI") is not None
            and hasattr(type(space), "draw_handler_add")
            and hasattr(type(space), "draw_handler_remove")
        )

    def invoke(self, context, event):
        for session in tuple(_ACTIVE_SESSIONS):
            if session.owns_window(context.window):
                self.report({"WARNING"}, "Sidebar Tab Glide is already active")
                return {"CANCELLED"}
        # A confirmed row from the previous gesture must not linger over this one.
        overlay.close()

        self._window_manager = context.window_manager
        self._window = context.window
        self._screen = context.screen
        self._area = context.area
        self._window_region = context.region
        self._ui_region = _find_region(context.area, "UI")
        self._space = context.space_data
        self._space_class = type(context.space_data)

        self._window_pointer = _rna_pointer(self._window)
        self._screen_pointer = _rna_pointer(self._screen)
        self._area_pointer = _rna_pointer(self._area)
        self._window_region_pointer = _rna_pointer(self._window_region)
        self._ui_region_pointer = _rna_pointer(self._ui_region)
        self._space_pointer = _rna_pointer(self._space)

        self._trigger_event_type = event.type
        self._started_at = perf_counter()
        self._press_window_x = event.mouse_x
        self._press_window_y = event.mouse_y
        self._mouse_window_x = event.mouse_x
        self._mouse_window_y = event.mouse_y
        self._original_sidebar_visible = bool(self._space.show_region_ui)
        self._invoke_region_pie_on_drag = bool(self.native_region_pie_on_drag)
        self._drag_threshold = max(
            1,
            int(getattr(context.preferences.inputs, "drag_threshold", 30)),
        )

        prefs = get_preferences(context)
        self._switch_tabs_on_hover = bool(
            getattr(
                prefs,
                "switch_tabs_on_hover",
                DEFAULT_SWITCH_TABS_ON_HOVER,
            )
        )
        self._hold_seconds = max(
            0.05,
            float(getattr(prefs, "hold_time_ms", DEFAULT_HOLD_TIME_MS)) / 1000.0,
        )
        self._prefer_right = (
            getattr(prefs, "list_placement", DEFAULT_LIST_PLACEMENT) == "CURSOR_RIGHT"
        )
        self._max_visible_rows = max(
            2,
            int(getattr(prefs, "max_visible_rows", DEFAULT_MAX_VISIBLE_ROWS)),
        )
        self._edge_scroll_seconds = 1.0 / max(
            1,
            int(getattr(prefs, "edge_scroll_speed", DEFAULT_EDGE_SCROLL_SPEED)),
        )

        self._timer = None
        self._ui_draw_handle = None
        self._hold_pending = False
        self._hold_pending_since = 0.0
        self._ui_draw_seen = False
        self._hold_active = False
        self._hold_unavailable = False
        self._opened_sidebar = False
        # Layout of the open list (window pixels), the frame count when it last
        # changed, and the area geometry it was placed in.
        self._layout = None
        self._layout_frame = 0
        self._layout_area_signature = None
        self._list_handed_off = False
        # Whether any list of this gesture reached the screen. Placing the
        # list again (the area changed) starts a new frame count.
        self._list_ever_drawn = False
        self._categories = ()
        self._focus_index = None
        self._original_category_index = None
        self._hovered_index = None
        self._active_category_index = None
        self._active_category_identifier = None
        self._original_category_identifier = None
        self._category_was_mutated = False
        self._hover_preview_pending = False
        self._mouse_moved_since_overlay = False
        # Edge-row scrolling waits after a wheel scroll until the pointer moves.
        self._edge_paused = False
        self._next_edge_scroll_at = None
        self._terminated = False

        self._timer = context.window_manager.event_timer_add(
            _TIMER_INTERVAL,
            window=context.window,
        )
        context.window_manager.modal_handler_add(self)
        _ACTIVE_SESSIONS.append(self)
        return {"RUNNING_MODAL"}

    def owns_window(self, window):
        return self._window_pointer != 0 and _rna_pointer(window) == self._window_pointer

    def _owner_is_live(self):
        try:
            if _rna_pointer(self._window) != self._window_pointer:
                return False
            if _rna_pointer(self._window.screen) != self._screen_pointer:
                return False
            if not any(_rna_pointer(area) == self._area_pointer for area in self._screen.areas):
                return False
            if not any(
                _rna_pointer(region) == self._window_region_pointer for region in self._area.regions
            ):
                return False
            if not any(
                _rna_pointer(region) == self._ui_region_pointer for region in self._area.regions
            ):
                return False
            return _rna_pointer(self._area.spaces.active) == self._space_pointer
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return False

    def _stored_space_is_live(self):
        """Return whether the captured Space still exists for rollback.

        Continuing the modal requires the original screen and active Space.
        Rollback is weaker: an inactive Space on a no-longer-active screen can
        still own the Sidebar state that this operator changed.
        """

        try:
            if _rna_pointer(self._space) != self._space_pointer:
                return False
            if _rna_pointer(self._area) != self._area_pointer:
                return False
            if not any(_rna_pointer(area) == self._area_pointer for area in self._screen.areas):
                return False
            return any(_rna_pointer(space) == self._space_pointer for space in self._area.spaces)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return False

    def _stored_category_region_is_live(self):
        """Return whether the captured UI Region still owns the same editor."""

        try:
            if _rna_pointer(self._screen) != self._screen_pointer:
                return False
            if _rna_pointer(self._area) != self._area_pointer:
                return False
            if not any(_rna_pointer(area) == self._area_pointer for area in self._screen.areas):
                return False
            if not any(
                _rna_pointer(region) == self._ui_region_pointer for region in self._area.regions
            ):
                return False
            return _rna_pointer(self._area.spaces.active) == self._space_pointer
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return False

    def _tag_redraw(self):
        # Only for Sidebar visibility, which changes the area layout anyway.
        try:
            self._area.tag_redraw()
        except (AttributeError, ReferenceError, RuntimeError):
            pass

    def _tag_sidebar_redraw(self):
        # A category change only needs the Sidebar itself. Tagging the whole
        # area would also redraw the main region (the render engine in a
        # Rendered 3D View).
        try:
            self._ui_region.tag_redraw()
        except (AttributeError, ReferenceError, RuntimeError):
            pass

    def _override(self, *, use_ui_region=False):
        region = self._ui_region if use_ui_region else self._window_region
        return bpy.context.temp_override(
            window=self._window,
            screen=self._screen,
            area=self._area,
            region=region,
        )

    def _invoke_native_sidebar_toggle(self):
        if not self._owner_is_live():
            return False
        try:
            with self._override():
                result = bpy.ops.wm.context_toggle(
                    "EXEC_DEFAULT",
                    data_path="space_data.show_region_ui",
                )
            return "FINISHED" in result
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return False

    def _drag_threshold_exceeded(self, event):
        return (
            abs(event.mouse_x - self._press_window_x) > self._drag_threshold
            or abs(event.mouse_y - self._press_window_y) > self._drag_threshold
        )

    def _handoff_native_region_toggle_pie(self, event):
        """End this modal, then hand the held key to Blender's native Pie."""

        if not self._owner_is_live():
            return self._finish(False, restore_state=True)

        current_x = event.mouse_x
        current_y = event.mouse_y
        self._terminated = True
        self._cleanup()

        warped = False
        succeeded = False
        try:
            try:
                self._window.cursor_warp(
                    self._press_window_x,
                    self._press_window_y,
                )
                warped = True
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass

            with self._override():
                result = bpy.ops.wm.call_menu_pie(
                    "INVOKE_DEFAULT",
                    name=REGION_TOGGLE_PIE_MENU,
                )
            succeeded = bool({"FINISHED", "RUNNING_MODAL", "INTERFACE"}.intersection(result))
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            succeeded = False
        finally:
            if warped:
                try:
                    self._window.cursor_warp(current_x, current_y)
                except (AttributeError, ReferenceError, RuntimeError, TypeError):
                    pass

        if not succeeded:
            self.report({"WARNING"}, "Region Toggle Pie is no longer available")
        # The native Pie owns the initiating key's eventual RELEASE now.
        return {"CANCELLED"}

    def _set_sidebar_visible(self, visible):
        if not self._owner_is_live():
            return False
        try:
            self._space.show_region_ui = bool(visible)
            self._tag_redraw()
            return True
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return False

    def _region_category_is_writable(self):
        if not self._owner_is_live():
            return False
        try:
            return not self._ui_region.is_property_readonly("active_panel_category")
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return False

    def _collect_category_state(self):
        if not self._owner_is_live():
            return None
        try:
            with self._override(use_ui_region=True):
                return collect_runtime_sidebar_state(self._ui_region)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return None

    def _add_ui_draw_witness(self):
        if self._ui_draw_handle is not None:
            return True
        try:
            self._ui_draw_handle = self._space_class.draw_handler_add(
                self._ui_draw_callback,
                (),
                "UI",
                "POST_PIXEL",
            )
            return True
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            self._ui_draw_handle = None
            return False

    def _remove_ui_draw_witness(self):
        if self._ui_draw_handle is None:
            return
        try:
            self._space_class.draw_handler_remove(self._ui_draw_handle, "UI")
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass
        self._ui_draw_handle = None

    def _ui_draw_callback(self):
        if not self._hold_pending or not self._owner_is_live():
            return
        if _rna_pointer(bpy.context.area) != self._area_pointer:
            return
        if _rna_pointer(bpy.context.region) != self._ui_region_pointer:
            return
        self._ui_draw_seen = True

    def _area_signature(self):
        try:
            area = self._area
            return (
                area.x,
                area.y,
                area.width,
                area.height,
                *(
                    (region.type, region.x, region.y, region.width, region.height)
                    for region in area.regions
                ),
            )
        except (AttributeError, ReferenceError, TypeError):
            return None

    def _open_list(self):
        """Place and show the list at the pointer. Returns False when it does not fit."""
        self._list_ever_drawn = self._list_ever_drawn or overlay.is_drawn()
        self._layout = None
        if not self._categories or not self._owner_is_live():
            return False
        if self._hovered_index is not None:
            focus_index = self._hovered_index
        elif self._active_category_index is not None:
            focus_index = self._active_category_index
        else:
            focus_index = 0
        self._focus_index = focus_index
        try:
            self._layout = overlay.open_list(
                self._window,
                self._area,
                tuple(category.label for category in self._categories),
                focus_index,
                float(self._mouse_window_x),
                float(self._mouse_window_y),
                current_index=self._original_category_index,
                prefer_right=self._prefer_right,
                max_rows=self._max_visible_rows,
            )
        except ReferenceError:
            # The area went away between the liveness check and placement.
            self._layout = None
        self._layout_frame = overlay.frames_drawn()
        self._layout_area_signature = self._area_signature()
        return self._layout is not None

    def _layout_seen(self):
        """Whether the current slice of the list has been drawn since it changed."""
        return self._layout is not None and overlay.frames_drawn() > self._layout_frame

    def _push_list_state(self):
        if self._layout is None:
            return
        highlight = self._hovered_index if self._mouse_moved_since_overlay else self._focus_index
        overlay.update(self._layout, highlight, float(self._mouse_window_y))

    def _begin_hold(self):
        if self._hold_pending or self._hold_active or self._hold_unavailable:
            return

        self._hold_pending = True
        self._hold_pending_since = perf_counter()
        self._ui_draw_seen = False
        if not self._add_ui_draw_witness():
            self._mark_hold_unavailable()
            return

        if not self._original_sidebar_visible:
            self._opened_sidebar = self._set_sidebar_visible(True)
            if not self._opened_sidebar:
                self._mark_hold_unavailable()
                return
        else:
            # The witness only needs a fresh Sidebar draw.
            self._tag_sidebar_redraw()

    def _restore_opened_sidebar(self):
        if not self._opened_sidebar:
            return True
        if not self._stored_space_is_live():
            return False
        try:
            self._space.show_region_ui = self._original_sidebar_visible
            self._tag_redraw()
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            return False
        self._opened_sidebar = False
        return True

    def _category_index(self, identifier):
        if not identifier:
            return None
        return next(
            (
                index
                for index, category in enumerate(self._categories)
                if category.identifier == identifier
            ),
            None,
        )

    def _restore_original_category(self):
        if not self._category_was_mutated:
            return True
        if not self._original_category_identifier or not self._stored_category_region_is_live():
            return False
        try:
            if self._ui_region.is_property_readonly("active_panel_category"):
                return False
            self._ui_region.active_panel_category = self._original_category_identifier
            self._tag_sidebar_redraw()
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
            return False

        self._active_category_identifier = self._original_category_identifier
        self._active_category_index = self._category_index(self._original_category_identifier)
        self._category_was_mutated = False
        return True

    def _restore_cancelled_state(self):
        # The category belongs to the live UI Region. Restore it before hiding
        # a Sidebar that this gesture opened, otherwise its runtime enum may be
        # cleared before rollback can be validated.
        category_restored = self._restore_original_category()
        visibility_restored = self._restore_opened_sidebar()
        return category_restored and visibility_restored

    def _mark_hold_unavailable(self):
        self._remove_ui_draw_witness()
        self._hold_pending = False
        self._hold_unavailable = True
        self._restore_cancelled_state()

    def _activate_hold(self, category_state):
        self._remove_ui_draw_witness()
        self._hold_pending = False
        categories = category_state.categories
        if len(categories) < 2:
            self._mark_hold_unavailable()
            return

        self._categories = categories
        self._original_category_identifier = category_state.active_identifier
        self._active_category_identifier = category_state.active_identifier
        self._active_category_index = self._category_index(category_state.active_identifier)
        self._original_category_index = self._active_category_index
        self._hovered_index = None
        self._hover_preview_pending = False
        self._mouse_moved_since_overlay = False

        # The Sidebar has drawn by now, so the free part of the area is final.
        if not self._open_list():
            self._mark_hold_unavailable()
            return
        self._hold_active = True

    def _process_hold_pending(self):
        if not self._hold_pending:
            return

        if self._ui_draw_seen:
            category_state = self._collect_category_state()
            if category_state is not None:
                self._activate_hold(category_state)
                return

        if perf_counter() - self._hold_pending_since >= _SIDEBAR_DRAW_TIMEOUT:
            self._mark_hold_unavailable()

    def _scroll(self, direction):
        if self._layout is None or not direction:
            return
        layout = self._layout.scrolled(direction)
        if layout is self._layout:
            return
        self._layout = layout
        # A preview waits until the newly visible rows have been drawn.
        self._layout_frame = overlay.frames_drawn()
        self._hover_preview_pending = False
        self._update_hover_from_mouse()

    def _update_hover_from_mouse(self):
        if self._layout is None:
            return False
        category_index = self._layout.row_at(self._mouse_window_x, self._mouse_window_y)
        changed = category_index != self._hovered_index
        self._hovered_index = category_index
        self._push_list_state()
        return changed

    def _process_edge_scroll(self):
        """Scroll one row per interval while the pointer rests on an edge row's outer half."""
        if self._layout is None or not self._mouse_moved_since_overlay or self._edge_paused:
            self._next_edge_scroll_at = None
            return
        direction = self._layout.edge_scroll(self._mouse_window_x, self._mouse_window_y)
        if not direction:
            self._next_edge_scroll_at = None
            return
        now = perf_counter()
        if self._next_edge_scroll_at is None:
            self._next_edge_scroll_at = now + self._edge_scroll_seconds
        elif now >= self._next_edge_scroll_at:
            self._scroll(direction)
            # A stationary pointer cannot emit a new hover event after scrolling.
            # Preview its new row once the changed slice has reached the screen.
            self._hover_preview_pending = True
            self._next_edge_scroll_at = now + self._edge_scroll_seconds

    def _apply_identifier(self, identifier):
        if not identifier or not self._region_category_is_writable():
            return False
        try:
            with self._override(use_ui_region=True):
                self._ui_region.active_panel_category = identifier
            self._tag_sidebar_redraw()
            return True
        except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
            return False

    def _preview_hovered_category(self):
        if not self._hover_preview_pending:
            return
        if not self._layout_seen():
            return

        self._hover_preview_pending = False
        if not self._switch_tabs_on_hover or not self._original_category_identifier:
            return

        index = self._hovered_index
        if index is None or not (0 <= index < len(self._categories)):
            return
        identifier = self._categories[index].identifier
        if identifier == self._active_category_identifier:
            return
        if not self._apply_identifier(identifier):
            return

        self._active_category_identifier = identifier
        self._active_category_index = index
        self._category_was_mutated = identifier != self._original_category_identifier

    def _list_was_shown(self):
        return self._list_ever_drawn or overlay.is_drawn()

    def _request_commit(self):
        if not self._list_was_shown():
            return self._finish_as_native_tap()
        if not self._layout_seen():
            return self._finish(False, restore_state=True)
        if not self._categories or not self._mouse_moved_since_overlay:
            return self._finish(False, restore_state=True)

        self._update_hover_from_mouse()
        index = self._hovered_index
        if index is None or not (0 <= index < len(self._categories)):
            return self._finish(False, restore_state=True)
        identifier = self._categories[index].identifier

        if self._apply_identifier(identifier):
            self._active_category_identifier = identifier
            self._active_category_index = index
            self._category_was_mutated = False
            # The confirmed row stays briefly after this operator ends.
            overlay.close(confirmed=index)
            self._list_handed_off = True
            return self._finish(True)

        self.report({"WARNING"}, "Sidebar tab is no longer available")
        return self._finish(False, restore_state=True)

    def _finish_as_native_tap(self):
        overlay.close()
        self._hold_active = False
        self._restore_cancelled_state()
        succeeded = self._invoke_native_sidebar_toggle()
        return self._finish(succeeded)

    def modal(self, context, event):
        if getattr(self, "_terminated", False):
            return {"CANCELLED"}

        if not self._owner_is_live() or _rna_pointer(context.window) != self._window_pointer:
            return self._finish(False, restore_state=True)

        if event.type == "TIMER":
            if (
                not self._hold_active
                and not self._hold_pending
                and not self._hold_unavailable
                and perf_counter() - self._started_at >= self._hold_seconds
            ):
                self._begin_hold()

            self._process_hold_pending()

            if self._hold_active:
                if self._area_signature() != self._layout_area_signature:
                    # The area or its regions moved; place the list again.
                    if not self._open_list():
                        return self._finish(False, restore_state=True)
                    self._update_hover_from_mouse()
                self._preview_hovered_category()
                self._process_edge_scroll()
            # bpy.types.Event does not expose which timer emitted a TIMER
            # event. Time checks make processing idempotent; pass the event on
            # so unrelated modal timers in this window are not starved.
            return {"PASS_THROUGH"}

        self._mouse_window_x = event.mouse_x
        self._mouse_window_y = event.mouse_y

        if event.type == "WINDOW_DEACTIVATE":
            return self._finish(False, restore_state=True)

        if event.type in {"ESC", "RIGHTMOUSE"} and event.value == "PRESS":
            return self._finish(False, restore_state=True)

        if (
            event.type == "MOUSEMOVE"
            and self._invoke_region_pie_on_drag
            and not self._hold_active
            and not self._hold_pending
            and not self._hold_unavailable
            and self._drag_threshold_exceeded(event)
        ):
            return self._handoff_native_region_toggle_pie(event)

        if self._hold_active and event.type == "MOUSEMOVE":
            if not self._list_was_shown():
                # Blender runs paint cursors only while the pointer is over a
                # region. Let the move through so the list can appear, and do
                # not pick rows that were never shown.
                return {"PASS_THROUGH"}
            self._mouse_moved_since_overlay = True
            self._edge_paused = False
            self._update_hover_from_mouse()
            self._hover_preview_pending = True
            self._preview_hovered_category()
            self._process_edge_scroll()
            return {"RUNNING_MODAL"}

        if self._hold_active and event.type in {"WHEELUPMOUSE", "WHEELDOWNMOUSE"}:
            self._mouse_moved_since_overlay = True
            self._edge_paused = True
            self._scroll(-1 if event.type == "WHEELUPMOUSE" else 1)
            return {"RUNNING_MODAL"}

        if event.type == self._trigger_event_type and event.value == "RELEASE":
            if (
                not self._hold_active
                and not self._hold_pending
                and not self._hold_unavailable
                and perf_counter() - self._started_at >= self._hold_seconds
            ):
                self._begin_hold()

            if self._hold_active:
                return self._request_commit()
            if self._hold_pending:
                # A chooser that has not completed a fresh Sidebar draw was
                # never presented. Degrade this release to the native tap.
                self._mark_hold_unavailable()

            # The initiating PRESS was consumed while waiting for Hold. Passing
            # this RELEASE through cannot trigger Blender's PRESS keymap item,
            # so the native context-toggle must be executed explicitly.
            return self._finish_as_native_tap()

        return {"RUNNING_MODAL"}

    def _cleanup(self):
        self._remove_ui_draw_witness()

        if not getattr(self, "_list_handed_off", False):
            overlay.close()
        self._layout = None

        timer = getattr(self, "_timer", None)
        if timer is not None:
            try:
                self._window_manager.event_timer_remove(timer)
            except (AttributeError, ReferenceError, RuntimeError, TypeError):
                pass
            self._timer = None

        _session_remove(self)

    def _finish(self, succeeded, *, restore_state=False):
        self._terminated = True
        if restore_state:
            self._restore_cancelled_state()
        self._cleanup()
        return {"FINISHED"} if succeeded else {"CANCELLED"}

    def cancel_from_unregister(self):
        self._terminated = True
        self._restore_cancelled_state()
        self._cleanup()

    def cancel(self, _context):
        self.cancel_from_unregister()
