# SPDX-License-Identifier: GPL-3.0-or-later

"""Placement and hit testing of the tab list beside the cursor.

Coordinates are window pixels with y growing upwards. The same ``ListLayout``
answers both where rows are drawn and which row is under the cursor, so the
drawn row and the picked row never disagree. Nothing here imports Blender.
"""

from dataclasses import dataclass, replace
from itertools import pairwise

Rect = tuple[float, float, float, float]  # xmin, ymin, xmax, ymax

# Opacity reached half way through an edge fade (then back up to full).
_FADE_KNEE = 0.35


@dataclass(frozen=True, slots=True)
class ListLayout:
    left: float
    # Panel top and bottom for the visible rows. The peek strip beyond an edge
    # that still has rows is not included.
    top: float
    bottom: float
    panel_width: float
    padding: float
    row_height: float
    pitch: float
    # Visible slice of the full row sequence, and the full row count.
    first: int
    count: int
    total: int
    # Hit testing extends this far beyond the panel, so slightly off input
    # still lands on a row.
    hit_margin_x: float = 0.0
    hit_margin_y: float = 0.0
    # Height the panel grows at an edge that still has rows, to show the next
    # row fading out.
    peek: float = 0.0

    @property
    def row_left(self):
        return self.left + self.padding

    @property
    def row_width(self):
        return self.panel_width - self.padding * 2.0

    @property
    def more_before(self):
        return self.first > 0

    @property
    def more_after(self):
        return self.first + self.count < self.total

    def row_center(self, index):
        """Center y of row ``index``; rows outside the slice extend the sequence."""
        return self.top - self.padding - self.row_height * 0.5 - (index - self.first) * self.pitch

    def scrolled(self, rows):
        """Return the layout with the visible slice moved by ``rows``; the panel stays put."""
        first = min(max(self.first + rows, 0), self.total - self.count)
        return self if first == self.first else replace(self, first=first)

    def edge_scroll(self, x, y):
        """Scroll direction when the point is on the outer half of an edge row
        that still has rows beyond it (-1 back, +1 on), otherwise 0.

        The inner half of an edge row never scrolls, so the pointer can rest on
        it and pick it even when only two rows are visible.
        """
        index = self.row_at(x, y)
        if index is None:
            return 0
        center = self.row_center(index)
        if index == self.first and self.more_before and y > center:
            return -1
        if index == self.first + self.count - 1 and self.more_after and y < center:
            return 1
        return 0

    def edge_fade(self, length):
        """Panel opacity stops from top to bottom as ``(y, opacity 0..1)``.

        An edge with more rows grows by ``peek`` and fades from 0 to full over
        ``length``; a closed edge stays at full opacity.
        """
        top = self.top + (self.peek if self.more_before else 0.0)
        bottom = self.bottom - (self.peek if self.more_after else 0.0)
        stops = []
        if self.more_before:
            stops += [(top, 0.0), (top - length * 0.5, _FADE_KNEE), (top - length, 1.0)]
        else:
            stops.append((top, 1.0))
        if self.more_after:
            stops += [(bottom + length, 1.0), (bottom + length * 0.5, _FADE_KNEE), (bottom, 0.0)]
        else:
            stops.append((bottom, 1.0))
        return tuple(stops)

    def row_at(self, x, y):
        """Row index under the point, or None outside the hit area.

        Between rows the nearer row wins; the vertical margins pick the edge row.
        """
        if not (
            self.left - self.hit_margin_x <= x <= self.left + self.panel_width + self.hit_margin_x
            and self.bottom - self.hit_margin_y <= y <= self.top + self.hit_margin_y
        ):
            return None
        offset = round((self.row_center(self.first) - y) / self.pitch)
        return self.first + min(max(offset, 0), self.count - 1)


def fade_at(stops, y):
    """Opacity at ``y`` on the stops returned by ``ListLayout.edge_fade``."""
    if y >= stops[0][0]:
        return stops[0][1]
    for (upper_y, upper), (lower_y, lower) in pairwise(stops):
        if y >= lower_y:
            span = upper_y - lower_y
            return lower if span <= 0.0 else lower + (upper - lower) * (y - lower_y) / span
    return stops[-1][1]


def layout_list(
    *,
    cursor_x,
    cursor_y,
    free,
    row_count,
    focus_index,
    row_width,
    row_height,
    row_gap,
    padding,
    margin,
    min_row_width,
    cursor_gap,
    prefer_right,
    hit_margin_x=0.0,
    hit_margin_y=0.0,
    peek=0.0,
    max_rows=None,
):
    """Place the list beside the cursor with row ``focus_index`` at cursor height.

    The panel sits ``cursor_gap`` away on the preferred side, switches sides
    when only the other side fits, and is clamped into ``free`` otherwise.
    Visible rows are limited by ``free`` and ``max_rows``; when not every row
    fits, the slice keeps the focus row and reserves ``peek`` at both ends.
    Returns None when two rows or the minimum width do not fit.
    """
    free_left, free_bottom, free_right, free_top = free
    pitch = row_height + row_gap
    available_height = free_top - free_bottom - margin * 2.0 - padding * 2.0 + row_gap
    visible = min(row_count, int(available_height // pitch))
    if max_rows is not None:
        visible = min(visible, max(2, max_rows))
    end_room = 0.0
    if visible < row_count:
        end_room = peek
        visible = min(visible, int((available_height - peek * 2.0) // pitch))
    available_width = free_right - free_left - margin * 2.0 - padding * 2.0
    if visible < min(row_count, 2) or available_width < min_row_width:
        return None
    width = min(row_width, available_width)
    panel_width = width + padding * 2.0
    panel_height = pitch * visible - row_gap + padding * 2.0

    first = min(max(focus_index - visible // 2, 0), row_count - visible)

    top = cursor_y + row_height * 0.5 + padding + (focus_index - first) * pitch
    top = min(
        max(top, free_bottom + margin + end_room + panel_height), free_top - margin - end_room
    )
    lowest = free_left + margin
    highest = free_right - margin - panel_width
    left_side = cursor_x - cursor_gap - panel_width
    right_side = cursor_x + cursor_gap
    left = right_side if prefer_right else left_side
    if prefer_right and right_side > highest and left_side >= lowest:
        left = left_side
    elif not prefer_right and left_side < lowest and right_side <= highest:
        left = right_side
    left = min(max(left, lowest), highest)
    return ListLayout(
        left=left,
        top=top,
        bottom=top - panel_height,
        panel_width=panel_width,
        padding=padding,
        row_height=row_height,
        pitch=pitch,
        first=first,
        count=visible,
        total=row_count,
        hit_margin_x=hit_margin_x,
        hit_margin_y=hit_margin_y,
        peek=end_room,
    )


def free_rect_of_area(area):
    """Window rect of ``area`` minus its visible edge regions (header, Sidebar, ...).

    Blender composites paint cursors before overlapping regions, so anything
    drawn there would sit under the Sidebar or header. Regions are trimmed from
    the edge Blender aligned them to; WINDOW and PREVIEW are the content.
    """
    x0, y0 = float(area.x), float(area.y)
    x1, y1 = x0 + area.width, y0 + area.height
    for region in area.regions:
        if region.type in {"WINDOW", "PREVIEW"} or region.width <= 1 or region.height <= 1:
            continue
        alignment = region.alignment
        if alignment == "TOP":
            y1 = min(y1, float(region.y))
        elif alignment == "BOTTOM":
            y0 = max(y0, float(region.y + region.height))
        elif alignment == "LEFT":
            x0 = max(x0, float(region.x + region.width))
        elif alignment == "RIGHT":
            x1 = min(x1, float(region.x))
    return x0, y0, x1, y1


def ease_out_progress(elapsed, duration):
    """Cubic ease-out from 0 to 1; stays at 1 after ``duration``."""
    if duration <= 0.0 or elapsed >= duration:
        return 1.0
    if elapsed <= 0.0:
        return 0.0
    remaining = 1.0 - elapsed / duration
    return 1.0 - remaining * remaining * remaining
