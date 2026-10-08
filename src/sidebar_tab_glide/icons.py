# SPDX-License-Identifier: GPL-3.0-or-later

from pathlib import Path

import bpy
import gpu
from gpu_extras.batch import batch_for_shader

ICON_DIR = Path(__file__).parent / "icons"

_THEME_GROUPS = {
    "icon_scene": {"SCENE", "OUTPUT", "TOOL_SETTINGS", "SCENE_DATA", "RENDER_RESULT"},
    "icon_collection": {"GROUP"},
    "icon_object": {"OBJECT_DATA"},
    "icon_modifier": {
        "MODIFIER",
        "PARTICLES",
        "PHYSICS",
        "SHADERFX",
        "CONSTRAINT",
        "CONSTRAINT_BONE",
    },
    "icon_shading": {"MATERIAL", "TEXTURE", "WORLD"},
    "icon_object_data": {
        "ARMATURE_DATA",
        "BONE_DATA",
        "CAMERA_DATA",
        "CURVE_DATA",
        "CURVES_DATA",
        "EMPTY_DATA",
        "FONT_DATA",
        "LATTICE_DATA",
        "LIGHT_DATA",
        "MESH_DATA",
        "META_DATA",
        "SURFACE_DATA",
        "SPEAKER",
        "POINTCLOUD_DATA",
        "VOLUME_DATA",
        "OUTLINER_DATA_LIGHTPROBE",
        "LIGHTPROBE_SPHERE",
        "LIGHTPROBE_PLANE",
        "LIGHTPROBE_VOLUME",
        "OUTLINER_DATA_GREASEPENCIL",
        "GREASEPENCIL",
    },
}


def icon_color(icon, theme):
    ui = theme.user_interface
    for attribute, icons in _THEME_GROUPS.items():
        if icon in icons:
            color = tuple(getattr(ui, attribute))
            # Native icon saturation blends toward grayscale in the same theme.
            gray = color[0] * 0.2126 + color[1] * 0.7152 + color[2] * 0.0722
            saturation = ui.icon_saturation
            return (*(gray + (channel - gray) * saturation for channel in color[:3]), color[3])
    return (*theme.properties.space.text, 1.0)


class IconTextures:
    """Session-owned GPU textures; no Image datablocks survive loading."""

    def __init__(self):
        self._textures = {}
        self._shader = None

    def prepare(self, names):
        for name in {*names, "PROPERTIES"}:
            if name in self._textures:
                continue
            path = ICON_DIR / f"{name.lower()}.png"
            if not path.is_file():
                continue
            image = bpy.data.images.load(str(path), check_existing=False)
            try:
                width, height = image.size
                image.colorspace_settings.name = "Non-Color"
                pixels = gpu.types.Buffer("FLOAT", width * height * 4, image.pixels[:])
                texture = gpu.types.GPUTexture((width, height), format="RGBA32F", data=pixels)
                self._textures[name] = (texture, width, height)
            finally:
                bpy.data.images.remove(image)

    def draw(self, name, x, y, size):
        entry = self._textures.get(name, self._textures.get("PROPERTIES"))
        if entry is None:
            return
        texture, width, height = entry
        scale = size / max(width, height)
        w, h = width * scale, height * scale
        x += (size - w) * 0.5
        y += (size - h) * 0.5
        if self._shader is None:
            self._shader = gpu.shader.from_builtin("IMAGE_COLOR")
        shader = self._shader
        shader.bind()
        shader.uniform_sampler("image", texture)
        color = icon_color(name, bpy.context.preferences.themes[0])
        # IMAGE_COLOR consumes scene-linear color; theme icon colors are sRGB.
        linear = tuple(
            c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in color[:3]
        )
        shader.uniform_float("color", (*linear, color[3]))
        blend = gpu.state.blend_get()
        try:
            # BLF can leave blending disabled after the preceding label.
            gpu.state.blend_set("ALPHA")
            batch_for_shader(
                shader,
                "TRI_FAN",
                {
                    "pos": ((x, y), (x + w, y), (x + w, y + h), (x, y + h)),
                    "texCoord": ((0, 0), (1, 0), (1, 1), (0, 1)),
                },
            ).draw(shader)
        finally:
            gpu.state.blend_set(blend)

    def clear(self):
        self._textures.clear()
        self._shader = None
