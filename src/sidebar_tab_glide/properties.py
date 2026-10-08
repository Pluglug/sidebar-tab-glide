# SPDX-License-Identifier: GPL-3.0-or-later

from dataclasses import dataclass

import bpy

from .categories import _enum_identifiers_from_error
from .operator import _find_region, _rna_pointer


@dataclass(frozen=True, slots=True)
class PropertiesTab:
    identifier: str
    label: str
    icon: str


@dataclass(slots=True)
class PropertiesTarget:
    area: object
    space: object
    area_pointer: int
    space_pointer: int
    original_context: str | None = None
    mutated: bool = False

    @classmethod
    def capture(cls, area):
        space = area.spaces.active
        return cls(area, space, _rna_pointer(area), _rna_pointer(space))

    def is_live(self, screen, *, active=True):
        try:
            if not any(_rna_pointer(area) == self.area_pointer for area in screen.areas):
                return False
            if active:
                return _rna_pointer(self.area.spaces.active) == self.space_pointer
            return any(_rna_pointer(space) == self.space_pointer for space in self.area.spaces)
        except (AttributeError, ReferenceError, RuntimeError):
            return False


def area_distance_squared(area, x, y):
    dx = max(area.x - x, 0, x - (area.x + area.width))
    dy = max(area.y - y, 0, y - (area.y + area.height))
    return dx * dx + dy * dy


def collect_properties_targets(screen, origin_area, mouse_x, mouse_y):
    areas = sorted(
        (area for area in screen.areas if area.type == "PROPERTIES"),
        key=lambda area: (area.x, -area.y),
    )
    targets = tuple(PropertiesTarget.capture(area) for area in areas)
    if not targets:
        return (), 0
    origin_pointer = _rna_pointer(origin_area)
    index = min(
        range(len(targets)),
        key=lambda i: (
            0 if targets[i].area_pointer == origin_pointer else 1,
            area_distance_squared(targets[i].area, mouse_x, mouse_y),
            i,
        ),
    )
    return targets, index


def collect_properties_tabs(window, target):
    """Read the target's live enum, including its dynamic object-data icon.

    Like Sidebar categories, the static RNA enum is not the live tab list.
    Call after a target-region draw; rejected assignment never applies a value.
    """
    region = _find_region(target.area, "WINDOW")
    if region is None:
        return None
    with bpy.context.temp_override(window=window, area=target.area, region=region):
        try:
            target.space.context = "__STG_PROPERTIES_ENUM_PROBE__"
        except TypeError as exc:
            identifiers = _enum_identifiers_from_error(str(exc))
        else:
            return None
        if not identifiers:
            return None

        icon_names = {
            item.value: item.identifier
            for item in bpy.types.UILayout.bl_rna.functions["prop"].parameters["icon"].enum_items
        }
        translation_context = target.space.bl_rna.properties["context"].translation_context
        tabs = []
        for identifier in identifiers:
            name = bpy.types.UILayout.enum_item_name(target.space, "context", identifier)
            if not name:
                return None
            icon_id = bpy.types.UILayout.enum_item_icon(target.space, "context", identifier)
            label = bpy.app.translations.pgettext_iface(name, translation_context)
            tabs.append(PropertiesTab(identifier, label, icon_names.get(icon_id, "PROPERTIES")))
        current = target.space.context
        if current not in identifiers:
            return None
        return tuple(tabs), current
