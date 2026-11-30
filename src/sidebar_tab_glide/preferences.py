# SPDX-License-Identifier: GPL-3.0-or-later

import bpy
import rna_keymap_ui
from bpy.props import BoolProperty, EnumProperty, IntProperty

DEFAULT_HOLD_TIME_MS = 200
DEFAULT_LIST_PLACEMENT = "CURSOR_LEFT"
DEFAULT_MAX_VISIBLE_ROWS = 15
DEFAULT_EDGE_SCROLL_SPEED = 10
DEFAULT_SWITCH_TABS_ON_HOVER = True


class SidebarTabGlidePreferences(bpy.types.AddonPreferences):
    bl_idname = __package__

    switch_tabs_on_hover: BoolProperty(
        name="Switch Tabs on Hover",
        description=(
            "Preview Sidebar and Properties tabs as the pointer moves over them; cancelling "
            "restores the original tab"
        ),
        default=DEFAULT_SWITCH_TABS_ON_HOVER,
    )
    hold_time_ms: IntProperty(
        name="Hold Time",
        description="Milliseconds before a tab chooser appears",
        default=DEFAULT_HOLD_TIME_MS,
        min=50,
        max=1000,
    )
    list_placement: EnumProperty(
        name="List Placement",
        description="Side of the pointer where the tab list opens",
        items=(
            ("CURSOR_LEFT", "Left of Cursor", "Open the tab list to the left of the pointer"),
            ("CURSOR_RIGHT", "Right of Cursor", "Open the tab list to the right of the pointer"),
        ),
        default=DEFAULT_LIST_PLACEMENT,
    )
    max_visible_rows: IntProperty(
        name="Maximum Visible Tabs",
        description="Maximum number of rows shown before the list scrolls",
        default=DEFAULT_MAX_VISIBLE_ROWS,
        min=3,
        max=30,
    )
    edge_scroll_speed: IntProperty(
        name="Edge Scroll Speed",
        description=(
            "Rows per second the list scrolls while the pointer rests on the outer "
            "half of a first or last visible row"
        ),
        default=DEFAULT_EDGE_SCROLL_SPEED,
        min=2,
        max=40,
    )

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        col = layout.column()
        col.prop(self, "switch_tabs_on_hover")
        col.prop(self, "hold_time_ms")
        col.prop(self, "list_placement")
        col.prop(self, "max_visible_rows")
        col.prop(self, "edge_scroll_speed")

        layout.separator()
        layout.operator("wm.sidebar_tab_glide_refresh_keymaps", icon="FILE_REFRESH")

        layout.separator()
        layout.label(text="Tap the native Sidebar shortcut to toggle it.")
        layout.label(text="Hold and glide over tabs; release on a row to confirm.")
        layout.label(text="With Region Toggle Pie enabled, drag before Hold to open it.")

        layout.separator()
        layout.label(text="Properties shortcut (hold to glide through tabs):")
        layout.label(text="With multiple Properties editors, Tab / Shift+Tab switches the target.")
        keyconfig = context.window_manager.keyconfigs.user
        if keyconfig:
            keymap = keyconfig.keymaps.get("Window")
            if keymap:
                for kmi in keymap.keymap_items:
                    if kmi.idname == "wm.properties_tab_glide":
                        rna_keymap_ui.draw_kmi([], keyconfig, keymap, kmi, layout, 0)


def get_preferences(context):
    addon = context.preferences.addons.get(__package__)
    return addon.preferences if addon is not None else None
