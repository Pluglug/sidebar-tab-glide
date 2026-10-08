# SPDX-License-Identifier: GPL-3.0-or-later

from dataclasses import dataclass

import bpy

OPERATOR_ID = "wm.sidebar_tab_glide"
PROPERTIES_OPERATOR_ID = "wm.properties_tab_glide"
SIDEBAR_DATA_PATH = "space_data.show_region_ui"
REGION_TOGGLE_PIE_MENU = "WM_MT_region_toggle_pie"

# Blender's Region Toggle Pie also owns toolbar-only shortcuts (File Browser T
# in 5.1+). Name matching alone would intercept those even though this add-on
# requires a Sidebar. Keep discovery on the editor types with a native Sidebar.
SUPPORTED_SIDEBAR_SPACE_TYPES = frozenset(
    {
        "VIEW_3D",
        "GRAPH_EDITOR",
        "IMAGE_EDITOR",
        "NODE_EDITOR",
        "SPREADSHEET",
        "DOPESHEET_EDITOR",
        "NLA_EDITOR",
        "TEXT_EDITOR",
        "SEQUENCE_EDITOR",
        "CLIP_EDITOR",
    }
)


@dataclass(frozen=True, slots=True)
class KeyBinding:
    name: str
    space_type: str
    region_type: str
    key_type: str
    value: str = "PRESS"
    any: bool = False
    shift: int = 0
    ctrl: int = 0
    alt: int = 0
    oskey: int = 0
    hyper: int = 0
    key_modifier: str = "NONE"
    direction: str = "ANY"
    repeat: bool = False
    native_region_pie_on_drag: bool = False


_addon_keymaps = []
_registration_requested = False
_KEYCONFIG_RETRY_INTERVAL = 0.1


def _binding_from_kmi(keymap, kmi, *, native_region_pie_on_drag):
    return KeyBinding(
        name=keymap.name,
        space_type=keymap.space_type,
        region_type=keymap.region_type,
        key_type=kmi.type,
        value=kmi.value,
        any=bool(kmi.any),
        shift=int(kmi.shift),
        ctrl=int(kmi.ctrl),
        alt=int(kmi.alt),
        oskey=int(kmi.oskey),
        hyper=int(kmi.hyper),
        key_modifier=kmi.key_modifier,
        direction=getattr(kmi, "direction", "ANY"),
        repeat=bool(kmi.repeat),
        native_region_pie_on_drag=native_region_pie_on_drag,
    )


def _discover_user_bindings(keyconfig):
    bindings = []
    known = set()
    for keymap in keyconfig.keymaps:
        if (
            keymap.is_modal
            or keymap.region_type != "WINDOW"
            or keymap.space_type not in SUPPORTED_SIDEBAR_SPACE_TYPES
        ):
            continue
        for kmi in keymap.keymap_items:
            native_region_pie_on_drag = False
            if kmi.idname == "wm.context_toggle":
                if getattr(kmi.properties, "data_path", "") != SIDEBAR_DATA_PATH:
                    continue
                if getattr(kmi.properties, "module", ""):
                    # The tap path invokes Blender's context toggle with its
                    # native empty-module contract. Leave custom roots alone.
                    continue
            elif (
                kmi.idname == "wm.call_menu_pie"
                and getattr(kmi.properties, "name", "") == REGION_TOGGLE_PIE_MENU
            ):
                native_region_pie_on_drag = True
            else:
                continue
            if not kmi.active or kmi.value != "PRESS" or kmi.map_type != "KEYBOARD":
                # Hold needs a keyboard PRESS followed by a matching RELEASE.
                # Unsupported custom bindings remain entirely native.
                continue

            binding = _binding_from_kmi(
                keymap,
                kmi,
                native_region_pie_on_drag=native_region_pie_on_drag,
            )
            signature = (
                binding.name,
                binding.space_type,
                binding.region_type,
                binding.key_type,
                binding.value,
                binding.any,
                binding.shift,
                binding.ctrl,
                binding.alt,
                binding.oskey,
                binding.hyper,
                binding.key_modifier,
                binding.direction,
                binding.repeat,
            )
            # The first effective native route wins if a customized keymap has
            # both toggle and pie items on the same physical shortcut.
            if signature not in known:
                known.add(signature)
                bindings.append(binding)

    return tuple(bindings)


def _remove_registered_items():
    for keymap, kmi in reversed(_addon_keymaps):
        try:
            keymap.keymap_items.remove(kmi)
        except (ReferenceError, RuntimeError):
            pass
    _addon_keymaps.clear()


def _cancel_retry_timer():
    try:
        if bpy.app.timers.is_registered(_deferred_register):
            bpy.app.timers.unregister(_deferred_register)
    except (ReferenceError, RuntimeError, ValueError):
        pass


def _install_from_user_keyconfig():
    try:
        window_manager = bpy.context.window_manager
        user_keyconfig = window_manager.keyconfigs.user
    except (AttributeError, ReferenceError, RuntimeError):
        return None

    # During startup Blender loads add-ons before constructing the effective
    # user keyconfig. An empty map set means "not ready", not "use defaults".
    if user_keyconfig is None or len(user_keyconfig.keymaps) == 0:
        return None

    addon_keyconfig = window_manager.keyconfigs.addon
    if addon_keyconfig is None:
        return None

    _remove_registered_items()
    for binding in _discover_user_bindings(user_keyconfig):
        keymap = addon_keyconfig.keymaps.new(
            name=binding.name,
            space_type=binding.space_type,
            region_type=binding.region_type,
        )
        kmi = keymap.keymap_items.new(
            OPERATOR_ID,
            type=binding.key_type,
            value=binding.value,
            any=binding.any,
            shift=binding.shift,
            ctrl=binding.ctrl,
            alt=binding.alt,
            oskey=binding.oskey,
            hyper=binding.hyper,
            key_modifier=binding.key_modifier,
            direction=binding.direction,
            repeat=binding.repeat,
        )
        kmi.properties.native_region_pie_on_drag = binding.native_region_pie_on_drag
        _addon_keymaps.append((keymap, kmi))
    sidebar_count = len(_addon_keymaps)
    keymap = addon_keyconfig.keymaps.new(name="Window", space_type="EMPTY")
    kmi = keymap.keymap_items.new(
        PROPERTIES_OPERATOR_ID,
        type="N",
        value="PRESS",
        ctrl=True,
        alt=True,
    )
    _addon_keymaps.append((keymap, kmi))
    return sidebar_count


def _deferred_register():
    if not _registration_requested:
        return None
    if _install_from_user_keyconfig() is None:
        return _KEYCONFIG_RETRY_INTERVAL
    return None


def register_keymaps(*, defer=False):
    global _registration_requested

    _registration_requested = True
    _cancel_retry_timer()
    _remove_registered_items()
    if defer:
        bpy.app.timers.register(
            _deferred_register,
            first_interval=_KEYCONFIG_RETRY_INTERVAL,
            persistent=True,
        )
        return None

    count = _install_from_user_keyconfig()
    if count is None:
        bpy.app.timers.register(
            _deferred_register,
            first_interval=_KEYCONFIG_RETRY_INTERVAL,
            persistent=True,
        )
    return count


def unregister_keymaps():
    global _registration_requested

    _registration_requested = False
    _cancel_retry_timer()
    _remove_registered_items()


class WM_OT_sidebar_tab_glide_refresh_keymaps(bpy.types.Operator):
    bl_idname = "wm.sidebar_tab_glide_refresh_keymaps"
    bl_label = "Refresh Native Sidebar Shortcuts"
    bl_description = "Re-read Sidebar shortcuts from Blender's user keymap"
    bl_options = {"INTERNAL"}

    def execute(self, _context):
        count = register_keymaps()
        if count is None:
            self.report({"INFO"}, "Waiting for Blender's user keymap")
        else:
            self.report({"INFO"}, f"Registered {count} Sidebar shortcut(s)")
        return {"FINISHED"}
