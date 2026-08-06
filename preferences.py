# SPDX-License-Identifier: GPL-3.0-or-later

import bpy
from bpy.props import BoolProperty, IntProperty

DEFAULT_HOLD_TIME_MS = 200
DEFAULT_PANEL_WIDTH = 240
DEFAULT_ROW_HEIGHT = 30
DEFAULT_MAX_VISIBLE_ROWS = 12
DEFAULT_SWITCH_TABS_ON_HOVER = True


class SidebarTabGlidePreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    switch_tabs_on_hover: BoolProperty(
        name="Switch Tabs on Hover",
        description=(
            "Preview Sidebar tabs as the pointer moves over them; cancelling "
            "restores the original tab"
        ),
        default=DEFAULT_SWITCH_TABS_ON_HOVER,
    )
    hold_time_ms: IntProperty(
        name="Hold Time",
        description="Milliseconds before the Sidebar tab chooser appears",
        default=DEFAULT_HOLD_TIME_MS,
        min=50,
        max=1000,
    )
    panel_width: IntProperty(
        name="Panel Width",
        description="Width of the tab chooser",
        default=DEFAULT_PANEL_WIDTH,
        min=120,
        max=600,
        subtype="PIXEL",
    )
    row_height: IntProperty(
        name="Row Height",
        description="Height of each tab row",
        default=DEFAULT_ROW_HEIGHT,
        min=18,
        max=80,
        subtype="PIXEL",
    )
    max_visible_rows: IntProperty(
        name="Maximum Visible Tabs",
        description="Maximum number of rows shown before mouse-wheel scrolling is used",
        default=DEFAULT_MAX_VISIBLE_ROWS,
        min=3,
        max=30,
    )

    def draw(self, _context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        col = layout.column()
        col.prop(self, "switch_tabs_on_hover")
        col.prop(self, "hold_time_ms")
        col.prop(self, "panel_width")
        col.prop(self, "row_height")
        col.prop(self, "max_visible_rows")

        layout.separator()
        layout.operator("wm.sidebar_tab_glide_refresh_keymaps", icon="FILE_REFRESH")

        layout.separator()
        layout.label(text="Tap the native Sidebar shortcut to toggle it.")
        layout.label(text="Hold and glide over tabs; release on a row to confirm.")
        layout.label(
            text="With Region Toggle Pie enabled, drag before Hold to open it."
        )


def get_preferences(context):
    addon = context.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None
