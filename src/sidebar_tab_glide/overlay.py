# SPDX-License-Identifier: GPL-3.0-or-later

from dataclasses import dataclass

import blf
import gpu
from gpu_extras.batch import batch_for_shader


@dataclass(frozen=True, slots=True)
class OverlayGeometry:
    left: float
    bottom: float
    right: float
    top: float
    row_height: float
    first_index: int
    visible_count: int

    def category_index_at(self, x, y):
        if not (self.left <= x <= self.right and self.bottom <= y <= self.top):
            return None
        display_index = int((self.top - y) // self.row_height)
        if not (0 <= display_index < self.visible_count):
            return None
        return self.first_index + display_index


def make_geometry(
    *,
    region_width,
    region_height,
    anchor_x,
    anchor_y,
    panel_width,
    row_height,
    category_count,
    max_visible_rows,
    focus_index,
    first_index,
    margin,
    header_height=0.0,
):
    available_width = max(1.0, region_width - margin * 2.0)
    available_height = max(row_height, region_height - margin * 2.0 - header_height)
    panel_width = min(panel_width, available_width)
    rows_that_fit = max(1, int(available_height // row_height))
    visible_count = min(category_count, max_visible_rows, rows_that_fit)
    max_first = max(0, category_count - visible_count)
    first_index = max(0, min(int(first_index), max_first))

    if focus_index < first_index:
        first_index = focus_index
    elif focus_index >= first_index + visible_count:
        first_index = focus_index - visible_count + 1
    first_index = max(0, min(first_index, max_first))

    focus_display_index = max(
        0,
        min(focus_index - first_index, visible_count - 1),
    )
    height = row_height * visible_count
    left = anchor_x - panel_width * 0.5
    top = anchor_y + (focus_display_index + 0.5) * row_height

    max_left = max(margin, region_width - margin - panel_width)
    left = max(margin, min(left, max_left))
    max_bottom = max(margin, region_height - margin - header_height - height)
    bottom = max(margin, min(top - height, max_bottom))
    top = bottom + height

    return OverlayGeometry(
        left=left,
        bottom=bottom,
        right=left + panel_width,
        top=top,
        row_height=row_height,
        first_index=first_index,
        visible_count=visible_count,
    )


def _rect_vertices(left, bottom, right, top):
    return (
        (left, bottom),
        (right, bottom),
        (right, top),
        (left, bottom),
        (right, top),
        (left, top),
    )


def _draw_rect(shader, left, bottom, right, top, color):
    shader.bind()
    shader.uniform_float("color", color)
    batch_for_shader(
        shader,
        "TRIS",
        {"pos": _rect_vertices(left, bottom, right, top)},
    ).draw(shader)


def _draw_border(shader, left, bottom, right, top, width, color):
    _draw_rect(shader, left, bottom, right, bottom + width, color)
    _draw_rect(shader, left, top - width, right, top, color)
    _draw_rect(shader, left, bottom, left + width, top, color)
    _draw_rect(shader, right - width, bottom, right, top, color)


def _fit_text(font_id, text, max_width):
    if blf.dimensions(font_id, text)[0] <= max_width:
        return text

    suffix = "…"
    low = 0
    high = len(text)
    while low < high:
        mid = (low + high + 1) // 2
        candidate = text[:mid] + suffix
        if blf.dimensions(font_id, candidate)[0] <= max_width:
            low = mid
        else:
            high = mid - 1
    return text[:low] + suffix


def draw_overlay(
    *,
    categories,
    geometry,
    hovered_index,
    active_index,
    ui_scale,
    has_more_before,
    has_more_after,
    title=None,
    draw_icon=None,
):
    shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    font_id = 0
    font_size = max(10, round(13 * ui_scale))
    horizontal_padding = round(12 * ui_scale)
    border_width = max(1.0, 1.0 * ui_scale)

    background = (0.055, 0.055, 0.065, 0.96)
    row_normal = (0.11, 0.11, 0.13, 0.90)
    row_active = (0.16, 0.22, 0.34, 0.94)
    row_hover = (0.22, 0.38, 0.62, 0.98)
    frame = (0.42, 0.42, 0.48, 0.90)
    text_normal = (0.86, 0.86, 0.89, 1.0)
    text_active = (0.94, 0.96, 1.0, 1.0)
    text_hover = (1.0, 1.0, 1.0, 1.0)

    previous_blend = gpu.state.blend_get()
    gpu.state.blend_set("ALPHA")
    try:
        _draw_rect(
            shader,
            geometry.left,
            geometry.bottom,
            geometry.right,
            geometry.top,
            background,
        )

        blf.size(font_id, font_size)
        if title:
            _draw_rect(
                shader,
                geometry.left,
                geometry.top,
                geometry.right,
                geometry.top + geometry.row_height,
                background,
            )
            label = _fit_text(
                font_id, title, geometry.right - geometry.left - horizontal_padding * 2
            )
            text_height = blf.dimensions(font_id, label)[1]
            blf.color(font_id, *text_normal)
            blf.position(
                font_id,
                geometry.left + horizontal_padding,
                geometry.top + (geometry.row_height - text_height) * 0.5,
                0,
            )
            blf.draw(font_id, label)
        for display_index in range(geometry.visible_count):
            category_index = geometry.first_index + display_index
            category = categories[category_index]
            row_top = geometry.top - display_index * geometry.row_height
            row_bottom = row_top - geometry.row_height
            is_hovered = category_index == hovered_index
            is_active = category_index == active_index

            if is_hovered:
                color = row_hover
                text_color = text_hover
            elif is_active:
                color = row_active
                text_color = text_active
            else:
                color = row_normal
                text_color = text_normal
            _draw_rect(
                shader,
                geometry.left + border_width,
                row_bottom + border_width,
                geometry.right - border_width,
                row_top - border_width,
                color,
            )

            if display_index:
                _draw_rect(
                    shader,
                    geometry.left,
                    row_top - border_width,
                    geometry.right,
                    row_top,
                    frame,
                )

            icon_space = 0
            if draw_icon:
                icon_size = geometry.row_height * 0.7
                draw_icon(
                    category.icon,
                    geometry.left + horizontal_padding,
                    row_bottom + (geometry.row_height - icon_size) * 0.5,
                    icon_size,
                )
                icon_space = icon_size + 6 * ui_scale
            label = _fit_text(
                font_id,
                category.label,
                geometry.right - geometry.left - horizontal_padding * 2 - icon_space,
            )
            _text_width, text_height = blf.dimensions(font_id, label)
            text_x = geometry.left + horizontal_padding + icon_space
            text_y = row_bottom + (geometry.row_height - text_height) * 0.5
            blf.color(font_id, *text_color)
            blf.position(font_id, text_x, text_y, 0)
            blf.draw(font_id, label)

        _draw_border(
            shader,
            geometry.left,
            geometry.bottom,
            geometry.right,
            geometry.top,
            border_width,
            frame,
        )

        indicator_size = max(4.0, 4.0 * ui_scale)
        indicator_color = (0.78, 0.78, 0.82, 0.9)
        center_x = (geometry.left + geometry.right) * 0.5
        if has_more_before:
            _draw_rect(
                shader,
                center_x - indicator_size,
                geometry.top + indicator_size,
                center_x + indicator_size,
                geometry.top + indicator_size * 1.7,
                indicator_color,
            )
        if has_more_after:
            _draw_rect(
                shader,
                center_x - indicator_size,
                geometry.bottom - indicator_size * 1.7,
                center_x + indicator_size,
                geometry.bottom - indicator_size,
                indicator_color,
            )
    finally:
        gpu.state.blend_set(previous_blend)
