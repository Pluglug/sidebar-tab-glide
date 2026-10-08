# SPDX-License-Identifier: GPL-3.0-or-later

import bpy

from .keymaps import (
    WM_OT_sidebar_tab_glide_refresh_keymaps,
    register_keymaps,
    unregister_keymaps,
)
from .operator import WM_OT_sidebar_tab_glide, cancel_active_sessions
from .preferences import SidebarTabGlidePreferences
from .properties_operator import WM_OT_properties_tab_glide

_CLASSES = (
    SidebarTabGlidePreferences,
    WM_OT_sidebar_tab_glide_refresh_keymaps,
    WM_OT_sidebar_tab_glide,
    WM_OT_properties_tab_glide,
)


def register():
    for cls in _CLASSES:
        bpy.utils.register_class(cls)
    if not bpy.app.background:
        # Blender constructs the effective user keyconfig after loading
        # add-ons during startup. Defer discovery until the event loop begins.
        register_keymaps(defer=True)


def unregister():
    cancel_active_sessions()
    if not bpy.app.background:
        unregister_keymaps()
    for cls in reversed(_CLASSES):
        bpy.utils.unregister_class(cls)
