# SPDX-License-Identifier: GPL-3.0-or-later

"""Draw the tab list beside the cursor in the window's paint-cursor pass.

The list is drawn from a ``WindowManager.draw_cursor_add`` callback, which
Blender runs after it blits every region's offscreen buffer. Updating the list
therefore only needs the window to be composited again: a non-WINDOW region
(a header first) is tagged instead of the editor's main region, so a Rendered
3D View never re-runs its render engine for a hover change.

There is one list at a time. The operator owns input and calls ``open_list``,
``update`` and ``close``; this module owns drawing and the short animations
(highlight slide, confirmed row linger). A timer tags the window only while
something moves. Blender calls paint cursors only while the pointer is over a
region, so ``is_drawn`` stays false until the first real draw.

The look follows Pie Menu Editor's Stack Key list: a translucent menu-colored
panel, a per-row accent color, a tinted highlight with an accent bar, larger
labels near the cursor, a ring on the current tab, faded edges when more rows
exist, and the confirmed row lingering briefly in a deeper color.
"""

import colorsys
import time
from dataclasses import dataclass
from functools import lru_cache
from itertools import pairwise

import blf
import bpy
import gpu
from mathutils import Matrix

from .icons import IconTextures
from .list_layout import ease_out_progress, fade_at, free_rect_of_area, layout_list
from .rounded_rect import draw_rounded_rect

_FONT_ID = 0
_FRAME_SEC = 1.0 / 60.0

# Design sizes in pixels at UI scale 1.0.
_ROW_HEIGHT = 24.0
_ROW_GAP = 2.0
_PANEL_PADDING = 4.0
_ICON_SIZE = 16.0
_TEXT_SIZE = 12.0
_TEXT_PADDING = 9.0
_MIN_WIDTH = 96.0
_RADIUS = 5.0
_CURSOR_GAP = 20.0
_ACCENT_LANE = 7.0
_ACCENT_WIDTH = 3.0
_MARK_LANE = 10.0
_MARK_RADIUS = 2.6
_MARK_LINE = 1.4
_AREA_MARGIN = 6.0
# The list opens beside the cursor, so horizontal hit testing reaches past the
# cursor gap: the pointer position at open already lands on a row.
_HIT_MARGIN_X = 64.0
_HIT_MARGIN_Y = 24.0
# Peek height and fade length at an edge with more rows, in row pitches.
_PEEK_ROWS = 0.7
_FADE_ROWS = 0.45

# Panel opacity relative to the theme's menu background.
_PANEL_ALPHA = 0.66
_HIGHLIGHT_ALPHA = 0.26
_DOT_ALPHA = 0.8
_DOT_HEIGHT = 0.42
# Accent hues rotate evenly through the rows, starting from blue.
_ACCENT_LIGHTNESS = 0.64
_ACCENT_SATURATION = 0.64
_ACCENT_FIRST_HUE = 210.0 / 360.0
# Label sizes are rounded so blf only builds a few glyph sizes.
_TEXT_SIZE_STEP = 0.5
_FOCUS_TEXT_GAIN = 0.16
_WAVE_REACH_ROWS = 2.2

_CONFIRMED_LIGHTNESS = 0.44
_CONFIRMED_SATURATION = 0.52
_CONFIRMED_ALPHA = 0.85
_CONFIRMED_LEFT_RADIUS = 1.5
_CONFIRMED_RIM = 0.5
_CONFIRMED_RIM_ALPHA = 0.9

_HIGHLIGHT_SLIDE_SEC = 0.1
_CLOSE_FADE_SEC = 0.12
_CONFIRM_DEEPEN_SEC = 0.16
_LINGER_SEC = 0.6
_LINGER_FADE_SEC = 0.25

_RADIAL_RETRY_SEC = 0.1
_CLEAR = (0.0, 0.0, 0.0, 0.0)


@dataclass(frozen=True, slots=True)
class _Metrics:
    scale: float
    row_height: float
    row_gap: float
    padding: float
    text_size: float
    text_padding: float
    min_width: float
    radius: float
    cursor_gap: float
    accent_lane: float
    accent_width: float
    mark_lane: float

    @property
    def pitch(self):
        return self.row_height + self.row_gap


def _metrics(scale):
    return _Metrics(
        scale=scale,
        row_height=_ROW_HEIGHT * scale,
        row_gap=_ROW_GAP * scale,
        padding=_PANEL_PADDING * scale,
        text_size=_TEXT_SIZE * scale,
        text_padding=_TEXT_PADDING * scale,
        min_width=_MIN_WIDTH * scale,
        radius=_RADIUS * scale,
        cursor_gap=_CURSOR_GAP * scale,
        accent_lane=_ACCENT_LANE * scale,
        accent_width=_ACCENT_WIDTH * scale,
        mark_lane=_MARK_LANE * scale,
    )


@dataclass
class _List:
    labels: tuple
    layout: object
    scale: float
    window_pointer: int
    highlight: object
    current: object
    cursor_y: float
    highlight_from: float | None
    highlight_to: float | None
    highlight_at: float
    animate_until: float
    icons: tuple = ()
    icon_textures: object = None
    title: str = ""
    frames: int = 0
    confirmed: object = None
    closed_at: object = None
    confirmed_gain: float = 1.0


_list = None


# Registration ---------------------------------------------------------------


def register():
    if _on_load_pre not in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.append(_on_load_pre)


def unregister():
    if _on_load_pre in bpy.app.handlers.load_pre:
        bpy.app.handlers.load_pre.remove(_on_load_pre)
    _remove()
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)


@bpy.app.handlers.persistent
def _on_load_pre(*_args):
    # Loading a file rebuilds windows and regions; never draw at stale places.
    _remove()


# Public API ------------------------------------------------------------------


def open_list(
    window,
    area,
    labels,
    focus_index,
    cursor_x,
    cursor_y,
    *,
    current_index,
    prefer_right,
    max_rows,
    icons=(),
    title="",
):
    """Open the list with row ``focus_index`` at cursor height and return its layout.

    Returns None without opening when two rows do not fit in the free part of
    ``area``. Coordinates are window pixels.
    """
    global _list
    _remove()
    if bpy.app.timers.is_registered(_tick):
        bpy.app.timers.unregister(_tick)

    metrics = _metrics(float(bpy.context.preferences.system.ui_scale))
    row_width = _measure_rows(labels, metrics)
    if icons:
        row_width += _ICON_SIZE * metrics.scale + metrics.text_padding * 0.75
    if title:
        row_width = max(
            row_width, _text_dimensions(title, metrics.text_size)[0] + metrics.text_padding * 2
        )

    def place(free):
        if title:
            free = (*free[:3], free[3] - metrics.pitch)
        return layout_list(
            cursor_x=cursor_x,
            cursor_y=cursor_y,
            free=free,
            row_count=len(labels),
            focus_index=focus_index,
            row_width=row_width,
            row_height=metrics.row_height,
            row_gap=metrics.row_gap,
            padding=metrics.padding,
            margin=_AREA_MARGIN * metrics.scale,
            min_row_width=metrics.min_width,
            cursor_gap=metrics.cursor_gap,
            prefer_right=prefer_right,
            hit_margin_x=_HIT_MARGIN_X * metrics.scale,
            hit_margin_y=_HIT_MARGIN_Y * metrics.scale,
            peek=metrics.pitch * _PEEK_ROWS,
            max_rows=max_rows,
        )

    layout = place(free_rect_of_area(area))
    if layout is None:
        # Overlapping regions are composited after the paint cursor. A list
        # placed underneath them would be selectable without being visible.
        return None

    icon_textures = None
    if icons:
        icon_textures = IconTextures()
        icon_textures.prepare(icons)
    _paint_cursor.add()
    now = time.monotonic()
    _list = _List(
        labels=tuple(labels),
        layout=layout,
        scale=metrics.scale,
        window_pointer=window.as_pointer(),
        highlight=focus_index,
        current=current_index,
        cursor_y=cursor_y,
        highlight_from=None,
        highlight_to=layout.row_center(focus_index),
        highlight_at=now,
        animate_until=now,
        icons=tuple(icons),
        icon_textures=icon_textures,
        title=title,
    )
    _tag_window_compose(window)
    return layout


def is_drawn():
    """Whether the open list has reached the screen at least once."""
    return _list is not None and _list.frames > 0


def frames_drawn():
    """Number of frames the open list has drawn (0 when nothing is open)."""
    return 0 if _list is None else _list.frames


def update(layout, highlight, cursor_y):
    """Change the visible slice, the highlighted row and the cursor height."""
    shown = _list
    if shown is None or shown.closed_at is not None:
        return
    if shown.layout is layout and shown.highlight == highlight and shown.cursor_y == cursor_y:
        return
    now = time.monotonic()
    target = None if highlight is None else layout.row_center(highlight)
    if target != shown.highlight_to:
        # Slide from where the highlight is drawn now; appear in place when
        # there was no highlight.
        shown.highlight_from = _highlight_y(shown, now) if target is not None else None
        shown.highlight_to = target
        shown.highlight_at = now
        shown.animate_until = max(shown.animate_until, now + _HIGHLIGHT_SLIDE_SEC)
    shown.layout = layout
    shown.highlight = highlight
    shown.cursor_y = cursor_y
    window = _find_window(shown.window_pointer)
    if window is not None:
        _tag_window_compose(window)
    _start_motion()


def close(confirmed=None):
    """Close the list. With ``confirmed``, keep that row briefly before it fades.

    A list that never reached the screen closes immediately.
    """
    shown = _list
    if shown is None:
        return
    if confirmed is None or shown.frames == 0 or shown.closed_at is not None:
        _remove()
        return
    now = time.monotonic()
    shown.confirmed = confirmed
    shown.confirmed_gain = _row_gain(shown, _metrics(shown.scale), confirmed)
    shown.closed_at = now
    shown.animate_until = now + _LINGER_SEC + _LINGER_FADE_SEC
    _start_motion()


# Lifetime --------------------------------------------------------------------


def _remove():
    global _list
    shown, _list = _list, None
    _paint_cursor.remove()
    if shown is not None:
        if shown.icon_textures is not None:
            shown.icon_textures.clear()
        window = _find_window(shown.window_pointer)
        if window is not None:
            # Composite once more, or the last drawn frame stays on screen.
            _tag_window_compose(window)


def _find_window(pointer):
    try:
        for window in bpy.context.window_manager.windows:
            if window.as_pointer() == pointer:
                return window
    except (AttributeError, ReferenceError):
        return None
    return None


def _start_motion():
    if not bpy.app.timers.is_registered(_tick):
        bpy.app.timers.register(_tick, first_interval=0.0)


def _tick():
    """Composite every frame while something moves, then stop."""
    shown = _list
    if shown is None:
        return None
    try:
        now = time.monotonic()
        window = _find_window(shown.window_pointer)
        if window is None or (shown.closed_at is not None and now >= shown.animate_until):
            _remove()
            return None
        _tag_window_compose(window)
        if shown.closed_at is not None:
            # The confirmed row rests until its fade begins; sleep until then.
            still_from = shown.closed_at + max(_CLOSE_FADE_SEC, _CONFIRM_DEEPEN_SEC)
            fade_from = shown.closed_at + _LINGER_SEC
            if still_from <= now < fade_from:
                return fade_from - now
        return _FRAME_SEC if now < shown.animate_until else None
    except Exception:
        # Blender drops a timer that raises; drop the paint cursor with it.
        _remove()
        raise


class _PaintCursorRegistration:
    """Owns the ``draw_cursor_add`` handle.

    While a radial control (Sculpt's F, for example) runs, Blender stashes the
    paint cursor list and restores it afterwards. Removing a handle then is
    lost and the callback would stay until Blender quits, so removal waits.
    """

    def __init__(self, draw):
        self._draw = draw
        self._handle = None
        self._in_use = False
        # bpy.app.timers compares functions by identity; keep one bound method.
        self._remove_later_timer = self._remove_later

    def add(self):
        if self._handle is None:
            self._handle = bpy.types.WindowManager.draw_cursor_add(self._draw, ())
        self._in_use = True

    def remove(self):
        self._in_use = False
        if self._handle is None:
            return
        if _radial_control_running():
            if not bpy.app.timers.is_registered(self._remove_later_timer):
                bpy.app.timers.register(
                    self._remove_later_timer,
                    first_interval=_RADIAL_RETRY_SEC,
                    persistent=True,
                )
            return
        handle, self._handle = self._handle, None
        bpy.types.WindowManager.draw_cursor_remove(handle)

    def _remove_later(self):
        if self._in_use or self._handle is None:
            return None
        if _radial_control_running():
            return _RADIAL_RETRY_SEC
        self.remove()
        return None


def _radial_control_running():
    try:
        return any(
            operator.bl_idname in {"WM_OT_radial_control", "wm.radial_control"}
            for window in bpy.context.window_manager.windows
            for operator in window.modal_operators
        )
    except (AttributeError, ReferenceError):
        return False


# Compositing -----------------------------------------------------------------

# Regions tagged to composite the window without redrawing its main region.
# A header is cheapest; the Sidebar runs every Python panel, so it comes late.
_COMPOSE_REGION_ORDER = (
    ("own", "HEADER"),
    ("own", "TOOL_HEADER"),
    ("own", "TOOLS"),
    ("other", "HEADER"),
    ("own", "UI"),
    ("own", None),
    ("other", None),
)


def _compose_region(area, screen):
    """A shown non-WINDOW region whose redraw composites the window again.

    Blender redraws only tagged regions' offscreen buffers, then blits every
    region and runs the paint-cursor pass. Hidden regions keep a 1x1 size, so
    visibility is judged by size.
    """

    def shown_regions(candidate):
        return [
            region
            for region in candidate.regions
            if region.type != "WINDOW" and region.width > 1 and region.height > 1
        ]

    own_pointer = area.as_pointer()
    shown = {
        "own": shown_regions(area),
        "other": [
            region
            for other in screen.areas
            if other.as_pointer() != own_pointer
            for region in shown_regions(other)
        ],
    }
    for scope, region_type in _COMPOSE_REGION_ORDER:
        for region in shown[scope]:
            if region_type is None or region.type == region_type:
                return region
    return None


def _tag_window_compose(window):
    screen = window.screen
    area = next(iter(screen.areas), None)
    if area is None:
        return
    # Without any shown header-like region (fullscreen area), redraw the area.
    (_compose_region(area, screen) or area).tag_redraw()


def _pixel_projection(width, height):
    # Same as ED_region_pixelspace: -0.01 offset, near/far +-100.
    left = bottom = -0.01
    right = float(width) - 0.01
    top = float(height) - 0.01
    return Matrix(
        (
            (2.0 / (right - left), 0.0, 0.0, -(right + left) / (right - left)),
            (0.0, 2.0 / (top - bottom), 0.0, -(top + bottom) / (top - bottom)),
            (0.0, 0.0, -0.01, 0.0),
            (0.0, 0.0, 0.0, 1.0),
        )
    )


def _draw(*_args):
    shown = _list
    if shown is None:
        return
    try:
        window = bpy.context.window
        if window is None or window.as_pointer() != shown.window_pointer:
            # Paint cursors run for every window's composite.
            return
        state = gpu.state
        # Blender sets the whole window as viewport and the hovered region as
        # scissor. Window.width is not in pixels on HiDPI; the viewport is.
        viewport = tuple(state.viewport_get())
        _x, _y, width, height = viewport
        blend = state.blend_get()
        line_width = state.line_width_get()
        state.viewport_set(0, 0, width, height)
        state.scissor_set(0, 0, width, height)
        try:
            with gpu.matrix.push_pop_projection(), gpu.matrix.push_pop():
                gpu.matrix.load_projection_matrix(_pixel_projection(width, height))
                gpu.matrix.load_identity()
                _draw_list(shown, time.monotonic())
        finally:
            state.viewport_set(*viewport)
            state.blend_set(blend)
            state.line_width_set(line_width)
    except Exception:
        # Blender keeps calling a failing callback; close first, then report.
        _remove()
        raise


_paint_cursor = _PaintCursorRegistration(_draw)


# Colors ----------------------------------------------------------------------


def _menu_colors():
    theme = bpy.context.preferences.themes[0].user_interface
    return theme.wcol_menu_back, theme.wcol_menu_item


def _with_alpha(color, alpha):
    base_alpha = float(color[3]) if len(color) > 3 else 1.0
    return (float(color[0]), float(color[1]), float(color[2]), base_alpha * alpha)


def _hue(index, total):
    return (_ACCENT_FIRST_HUE + index / max(1, total)) % 1.0


def _accent(index, total):
    return colorsys.hls_to_rgb(_hue(index, total), _ACCENT_LIGHTNESS, _ACCENT_SATURATION)


def _confirmed_fill(index, total):
    return colorsys.hls_to_rgb(_hue(index, total), _CONFIRMED_LIGHTNESS, _CONFIRMED_SATURATION)


# Text ------------------------------------------------------------------------


def _text_size(metrics, gain):
    return round(metrics.text_size * gain / _TEXT_SIZE_STEP) * _TEXT_SIZE_STEP


@lru_cache(maxsize=512)
def _text_dimensions(text, size):
    blf.size(_FONT_ID, size)
    return blf.dimensions(_FONT_ID, text)


def _measure_rows(labels, metrics):
    """Row width that fits the longest label at its largest (near-cursor) size."""
    size = _text_size(metrics, 1.0 + _FOCUS_TEXT_GAIN)
    longest = max(_text_dimensions(label, size)[0] for label in labels)
    width = (
        metrics.accent_lane
        + metrics.text_padding
        + longest
        + metrics.text_padding
        + metrics.mark_lane
    )
    return max(metrics.min_width, width)


def _focus_gain(distance_rows):
    near = min(max(1.0 - distance_rows / _WAVE_REACH_ROWS, 0.0), 1.0)
    return 1.0 + _FOCUS_TEXT_GAIN * near * near * (3.0 - 2.0 * near)


def _draw_text_clipped(text, x, y, color, size, clip_rect):
    blf.size(_FONT_ID, size)
    blf.color(_FONT_ID, *color)
    blf.position(_FONT_ID, x, y, 0)
    blf.enable(_FONT_ID, blf.CLIPPING)
    try:
        blf.clipping(_FONT_ID, *clip_rect)
        blf.draw(_FONT_ID, text)
    finally:
        blf.disable(_FONT_ID, blf.CLIPPING)


# Drawing ---------------------------------------------------------------------


def _highlight_y(shown, now):
    target = shown.highlight_to
    if target is None or shown.highlight_from is None:
        return target
    progress = ease_out_progress(now - shown.highlight_at, _HIGHLIGHT_SLIDE_SEC)
    return shown.highlight_from + (target - shown.highlight_from) * progress


def _row_gain(shown, metrics, index):
    distance = abs(shown.layout.row_center(index) - shown.cursor_y) / metrics.pitch
    return _focus_gain(distance)


def _draw_list(shown, now):
    shown.frames += 1
    metrics = _metrics(shown.scale)
    text_height = _text_dimensions("Ag", metrics.text_size)[1]
    gpu.state.blend_set("ALPHA")
    closed_at, confirmed = shown.closed_at, shown.confirmed
    if closed_at is None or confirmed is None:
        _draw_rows(shown, metrics, text_height, 1.0, now)
        return
    # After confirming, the panel and other rows fade quickly; the confirmed
    # row stays where it was and deepens.
    alpha = 1.0 - ease_out_progress(now - closed_at, _CLOSE_FADE_SEC)
    if alpha > 0.0:
        _draw_rows(shown, metrics, text_height, alpha, now, confirmed=confirmed)
    _draw_confirmed(shown, confirmed, now - closed_at, metrics, text_height)


def _draw_panel(left, width, metrics, alpha, stops):
    """Borderless translucent panel; opacity follows ``stops`` top to bottom.

    Pieces join on whole pixels so their antialiased edges do not leave a seam.
    """
    back, _item = _menu_colors()
    color = _with_alpha(back.inner, alpha * _PANEL_ALPHA)
    radius = metrics.radius + metrics.padding * 0.5
    snapped = [stops[0]] + [(float(round(y)), value) for y, value in stops[1:-1]] + [stops[-1]]
    pieces = [
        (upper_y, upper, lower_y, lower)
        for (upper_y, upper), (lower_y, lower) in pairwise(snapped)
        if upper_y - lower_y > 0.0
    ]
    for number, (upper_y, upper, lower_y, lower) in enumerate(pieces):
        first, last = number == 0, number == len(pieces) - 1
        draw_rounded_rect(
            left,
            upper_y,
            width,
            upper_y - lower_y,
            radius,
            corners=(last, first, first, last),
            top_color=_with_alpha(color, upper),
            bottom_color=_with_alpha(color, lower),
        )


def _draw_highlight(row_left, row_center, width, metrics, alpha, accent):
    top = row_center + metrics.row_height * 0.5
    draw_rounded_rect(
        row_left,
        top,
        width,
        metrics.row_height,
        metrics.radius,
        top_color=(*accent, alpha * _HIGHLIGHT_ALPHA),
    )
    draw_rounded_rect(
        row_left,
        top,
        metrics.accent_width,
        metrics.row_height,
        metrics.accent_width * 0.5,
        top_color=(*accent, alpha),
    )


def _draw_confirmed_backing(row_left, row_center, width, metrics, alpha, accent, fill, progress):
    """The confirmed row: accent bar plus a fill deepening from the highlight tint."""
    scale = metrics.scale
    top = row_center + metrics.row_height * 0.5
    joint = float(round(row_left + metrics.accent_width))
    left_radius = _CONFIRMED_LEFT_RADIUS * scale
    left_corners, right_corners = (True, True, False, False), (False, False, True, True)

    rim = max(1.0, _CONFIRMED_RIM * scale)
    back, _item = _menu_colors()
    rim_color = _with_alpha(back.inner, alpha * _CONFIRMED_RIM_ALPHA * progress)
    rim_top, rim_height = top + rim, metrics.row_height + rim * 2.0
    draw_rounded_rect(
        row_left - rim,
        rim_top,
        joint - row_left + rim,
        rim_height,
        left_radius + rim,
        corners=left_corners,
        top_color=rim_color,
    )
    draw_rounded_rect(
        joint,
        rim_top,
        row_left + width + rim - joint,
        rim_height,
        metrics.radius + rim,
        corners=right_corners,
        top_color=rim_color,
    )

    draw_rounded_rect(
        row_left,
        top,
        joint - row_left,
        metrics.row_height,
        left_radius,
        corners=left_corners,
        top_color=(*accent, alpha),
    )
    fill_color = (
        *(tint + (deep - tint) * progress for tint, deep in zip(accent, fill, strict=True)),
        alpha * (_HIGHLIGHT_ALPHA + (_CONFIRMED_ALPHA - _HIGHLIGHT_ALPHA) * progress),
    )
    draw_rounded_rect(
        joint,
        top,
        row_left + width - joint,
        metrics.row_height,
        metrics.radius,
        corners=right_corners,
        top_color=fill_color,
    )


def _draw_row(
    label,
    row_left,
    row_center,
    width,
    *,
    accent,
    selected,
    current,
    alpha,
    clip_rect,
    text_height,
    metrics,
    text_gain=1.0,
    on_fill=0.0,
    icon=None,
    icon_textures=None,
):
    """Accent dot, label and current-tab ring of one row."""
    _back, item = _menu_colors()
    if not selected:
        dot_height = metrics.row_height * _DOT_HEIGHT
        draw_rounded_rect(
            row_left + metrics.accent_width * 0.5,
            row_center + dot_height * 0.5,
            metrics.accent_width,
            dot_height,
            metrics.accent_width * 0.5,
            top_color=(*accent, alpha * _DOT_ALPHA),
        )
    size = _text_size(metrics, text_gain)
    text_left = row_left + metrics.accent_lane + metrics.text_padding
    if icon_textures is not None:
        size_icon = _ICON_SIZE * metrics.scale
        # Peek rows fade with their labels; fully clipped icons are omitted.
        if (
            clip_rect[1] <= row_center - size_icon * 0.5
            and row_center + size_icon * 0.5 <= clip_rect[3]
        ):
            icon_textures.draw(
                icon, text_left, row_center - size_icon * 0.5, size_icon, alpha=alpha
            )
        text_left += size_icon + metrics.text_padding * 0.75
    # Labels on the deep confirmed fill move towards white to stay readable.
    text_color = tuple(
        float(channel) + (1.0 - float(channel)) * on_fill for channel in item.text[:3]
    )
    _draw_text_clipped(
        label,
        text_left,
        row_center - text_height * size / metrics.text_size * 0.5,
        (*text_color, alpha),
        size,
        clip_rect,
    )
    if current:
        radius = _MARK_RADIUS * metrics.scale
        center_x = row_left + width - metrics.mark_lane * 0.5
        draw_rounded_rect(
            center_x - radius,
            row_center + radius,
            radius * 2.0,
            radius * 2.0,
            radius,
            top_color=_CLEAR,
            outline_color=_with_alpha(item.text, alpha * 0.9),
            outline_width=_MARK_LINE * metrics.scale,
        )


def _draw_rows(shown, metrics, text_height, alpha, now, *, confirmed=None):
    layout = shown.layout
    stops = layout.edge_fade(layout.peek + metrics.pitch * _FADE_ROWS)
    _draw_panel(layout.left, layout.panel_width, metrics, alpha, stops)
    if shown.title:
        title_top = stops[0][0] + metrics.pitch
        _back, item = _menu_colors()
        _draw_panel(
            layout.left,
            layout.panel_width,
            metrics,
            alpha,
            ((title_top, 1.0), (title_top - metrics.row_height, 1.0)),
        )
        _draw_text_clipped(
            shown.title,
            layout.row_left + metrics.text_padding,
            title_top - metrics.row_height * 0.5 - text_height * 0.5,
            _with_alpha(item.text, alpha),
            metrics.text_size,
            (
                layout.row_left,
                title_top - metrics.row_height,
                layout.row_left + layout.row_width,
                title_top,
            ),
        )

    highlight_y = _highlight_y(shown, now) if confirmed is None else None
    if shown.highlight is not None and highlight_y is not None:
        _draw_highlight(
            layout.row_left,
            highlight_y,
            layout.row_width,
            metrics,
            alpha * fade_at(stops, highlight_y),
            _accent(shown.highlight, layout.total),
        )

    clip_rect = (
        layout.row_left,
        stops[-1][0],
        layout.row_left + layout.row_width - metrics.mark_lane,
        stops[0][0],
    )
    # An edge with more rows also draws the next row inside the faded peek.
    first = layout.first - (1 if layout.more_before else 0)
    end = layout.first + layout.count + (1 if layout.more_after else 0)
    for index in range(first, end):
        center = layout.row_center(index)
        row_alpha = alpha * fade_at(stops, center)
        if row_alpha <= 0.0 or index == confirmed:
            continue
        in_view = layout.first <= index < layout.first + layout.count
        under_highlight = (
            in_view
            and index == shown.highlight
            and highlight_y is not None
            and abs(highlight_y - center) < metrics.pitch * 0.5
        )
        _draw_row(
            shown.labels[index],
            layout.row_left,
            center,
            layout.row_width,
            accent=_accent(index, layout.total),
            selected=under_highlight,
            current=index == shown.current,
            alpha=row_alpha,
            clip_rect=clip_rect,
            text_height=text_height,
            metrics=metrics,
            text_gain=_row_gain(shown, metrics, index) if in_view else 1.0,
            icon=shown.icons[index] if shown.icons else None,
            icon_textures=shown.icon_textures,
        )


def _draw_confirmed(shown, index, elapsed, metrics, text_height):
    alpha = 1.0 if elapsed <= _LINGER_SEC else 1.0 - (elapsed - _LINGER_SEC) / _LINGER_FADE_SEC
    if alpha <= 0.0:
        return
    layout = shown.layout
    center = layout.row_center(index)
    accent = _accent(index, layout.total)
    deepen = ease_out_progress(elapsed, _CONFIRM_DEEPEN_SEC)
    _draw_confirmed_backing(
        layout.row_left,
        center,
        layout.row_width,
        metrics,
        alpha,
        accent,
        _confirmed_fill(index, layout.total),
        deepen,
    )
    half = metrics.row_height * 0.5
    _draw_row(
        shown.labels[index],
        layout.row_left,
        center,
        layout.row_width,
        accent=accent,
        selected=True,
        current=False,
        alpha=alpha,
        clip_rect=(
            layout.row_left,
            center - half,
            layout.row_left + layout.row_width - metrics.mark_lane,
            center + half,
        ),
        text_height=text_height,
        metrics=metrics,
        text_gain=shown.confirmed_gain,
        on_fill=deepen,
        icon=shown.icons[index] if shown.icons else None,
        icon_textures=shown.icon_textures,
    )
