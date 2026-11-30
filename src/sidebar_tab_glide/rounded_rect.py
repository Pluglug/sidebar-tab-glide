# SPDX-License-Identifier: GPL-3.0-or-later

"""Antialiased rounded rectangles drawn with one cached SDF shader.

A single unit quad and shader are built on first use; each rectangle is one
draw call with push constants, so no vertex buffer is rebuilt per frame. When
the shader cannot be built (missing create-info API or a driver failure), the
failure is printed once and plain rectangles are drawn instead.
"""

import traceback

import bpy
import gpu
from gpu_extras.batch import batch_for_shader

_CLEAR = (0.0, 0.0, 0.0, 0.0)

_shader = None
_quad = None
_unavailable = False
_fallback_shader = None


def reset_cache():
    """Drop GPU objects (they belong to the GPU context of the loaded session)."""
    global _shader, _quad, _unavailable, _fallback_shader
    _shader = None
    _quad = None
    _unavailable = False
    _fallback_shader = None


@bpy.app.handlers.persistent
def _on_load_post(*_args):
    reset_cache()


def register():
    if _on_load_post not in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.append(_on_load_post)


def unregister():
    if _on_load_post in bpy.app.handlers.load_post:
        bpy.app.handlers.load_post.remove(_on_load_post)
    reset_cache()


def draw_rounded_rect(
    left,
    top,
    width,
    height,
    radius,
    *,
    corners=(True, True, True, True),
    top_color,
    bottom_color=None,
    outline_color=_CLEAR,
    outline_width=0.0,
):
    """Draw one rounded rectangle whose top-left corner is ``(left, top)``.

    ``corners`` selects rounded corners as (bottom-left, top-left, top-right,
    bottom-right). Colors are straight (non-premultiplied) RGBA in sRGB.
    """
    if width <= 0.0 or height <= 0.0:
        return
    bottom_color = top_color if bottom_color is None else bottom_color
    shader = _ensure_shader()
    if shader is None:
        _draw_fallback(left, top, width, height, top_color, outline_color, outline_width)
        return

    radius = max(0.0, min(float(radius), width * 0.5, height * 0.5))
    line_width = max(0.0, float(outline_width)) if outline_color[3] > 0.0 else 0.0
    # Coverage reaches 0.5 px outside the analytic rect; give the quad room.
    pad = 1.0
    previous_blend = gpu.state.blend_get()
    shader.bind()
    shader.uniform_float(
        "ModelViewProjectionMatrix",
        gpu.matrix.get_projection_matrix() @ gpu.matrix.get_model_view_matrix(),
    )
    shader.uniform_float(
        "position_bounds", (left - pad, top + pad, left + width + pad, top - height - pad)
    )
    shader.uniform_float("uv_bounds", (-pad, height + pad, width + pad, -pad))
    shader.uniform_float("rect_size", (float(width), float(height)))
    bottom_left, top_left, top_right, bottom_right = corners
    shader.uniform_float(
        "corner_radii",
        (
            radius if bottom_left else 0.0,
            radius if bottom_right else 0.0,
            radius if top_right else 0.0,
            radius if top_left else 0.0,
        ),
    )
    shader.uniform_float("line_width", line_width)
    shader.uniform_float("inner_top_color", tuple(top_color))
    shader.uniform_float("inner_bottom_color", tuple(bottom_color))
    shader.uniform_float("outline_color", tuple(outline_color))
    gpu.state.blend_set("ALPHA_PREMULT")
    try:
        _quad.draw(shader)
    finally:
        gpu.state.blend_set(previous_blend)


def _ensure_shader():
    global _shader, _quad, _unavailable
    if _shader is not None:
        return _shader
    if _unavailable:
        return None
    try:
        _shader = _build_shader()
        _quad = batch_for_shader(
            _shader,
            "TRIS",
            {"pos": ((0.0, 0.0), (1.0, 0.0), (1.0, 1.0), (0.0, 1.0))},
            indices=((0, 1, 2), (0, 2, 3)),
        )
    except Exception:
        # Report the cause once, then keep drawing with plain rectangles.
        print("Sidebar Tab Glide: rounded rectangle shader is unavailable")
        traceback.print_exc()
        _shader = None
        _quad = None
        _unavailable = True
        return None
    return _shader


def _draw_fallback(left, top, width, height, color, outline_color, outline_width):
    global _fallback_shader
    if _fallback_shader is None:
        _fallback_shader = gpu.shader.from_builtin("UNIFORM_COLOR")
    shader = _fallback_shader

    def rect(x0, y0, x1, y1, rgba):
        if rgba[3] <= 0.0:
            return
        shader.bind()
        shader.uniform_float("color", tuple(rgba))
        batch_for_shader(
            shader,
            "TRIS",
            {"pos": ((x0, y0), (x1, y0), (x1, y1), (x0, y1))},
            indices=((0, 1, 2), (0, 2, 3)),
        ).draw(shader)

    previous_blend = gpu.state.blend_get()
    gpu.state.blend_set("ALPHA")
    try:
        right, bottom = left + width, top - height
        rect(left, bottom, right, top, color)
        if outline_width > 0.0:
            w = outline_width
            rect(left, top - w, right, top, outline_color)
            rect(left, bottom, right, bottom + w, outline_color)
            rect(left, bottom + w, left + w, top - w, outline_color)
            rect(right - w, bottom + w, right, top - w, outline_color)
    finally:
        gpu.state.blend_set(previous_blend)


def _build_shader():
    interface = gpu.types.GPUStageInterfaceInfo("stg_rounded_rect_interface")
    interface.smooth("VEC2", "uv_interp")

    info = gpu.types.GPUShaderCreateInfo()
    info.push_constant("MAT4", "ModelViewProjectionMatrix")
    # With this builtin name Blender sets the target color space on bind.
    info.push_constant("BOOL", "srgbTarget")
    info.push_constant("VEC4", "position_bounds")
    info.push_constant("VEC4", "uv_bounds")
    info.push_constant("VEC2", "rect_size")
    info.push_constant("VEC4", "corner_radii")
    info.push_constant("FLOAT", "line_width")
    info.push_constant("VEC4", "inner_top_color")
    info.push_constant("VEC4", "inner_bottom_color")
    info.push_constant("VEC4", "outline_color")
    info.vertex_in(0, "VEC2", "pos")
    info.vertex_out(interface)
    info.fragment_out(0, "VEC4", "FragColor")
    info.vertex_source(_VERTEX_SOURCE)
    info.fragment_source(_FRAGMENT_SOURCE)
    return gpu.shader.create_from_info(info)


_VERTEX_SOURCE = """
void main()
{
  vec2 position = vec2(pos.x == 0.0 ? position_bounds.x : position_bounds.z,
                       pos.y == 0.0 ? position_bounds.y : position_bounds.w);
  uv_interp = vec2(pos.x == 0.0 ? uv_bounds.x : uv_bounds.z,
                   pos.y == 0.0 ? uv_bounds.y : uv_bounds.w);
  gl_Position = ModelViewProjectionMatrix * vec4(position, 0.0, 1.0);
}
"""

_FRAGMENT_SOURCE = """
vec4 premultiply_color(vec4 color)
{
  return vec4(color.rgb * color.a, color.a);
}

vec4 premultiplied_srgb_to_framebuffer_space(vec4 color)
{
  if (!srgbTarget || color.a <= 0.0) {
    return color;
  }
  vec3 c = max(color.rgb / color.a, vec3(0.0));
  vec3 c1 = c * (1.0 / 12.92);
  vec3 c2 = pow((c + 0.055) * (1.0 / 1.055), vec3(2.4));
  vec3 linear_color = mix(c1, c2, step(vec3(0.04045), c));
  return vec4(linear_color * color.a, color.a);
}

void main()
{
  vec2 uv = uv_interp;
  bool upper_half = uv.y > rect_size.y * 0.5;
  bool right_half = uv.x > rect_size.x * 0.5;
  float corner_rad;
  float ratio = abs(dFdy(uv.y) / dFdx(uv.x));
  vec2 uv_sdf = uv;
  uv_sdf.x *= ratio;

  if (right_half) {
    corner_rad = upper_half ? corner_radii.z : corner_radii.y;
    uv_sdf.x = rect_size.x * ratio - uv_sdf.x;
  }
  else {
    corner_rad = upper_half ? corner_radii.w : corner_radii.x;
  }
  if (upper_half) {
    uv_sdf.y = rect_size.y - uv_sdf.y;
  }

  uv_sdf -= corner_rad;
  float inner_sdf = max(0.0, min(uv_sdf.x, uv_sdf.y));
  float outer_sdf = -length(min(uv_sdf, vec2(0.0)));
  float sdf = inner_sdf + outer_sdf + corner_rad;
  float aa_radius = 0.5;

  float outer_mask = smoothstep(-aa_radius, aa_radius, sdf);
  float inner_mask = line_width > 0.0 ?
      smoothstep(-aa_radius, aa_radius, sdf - line_width) : outer_mask;
  float outline_mask = max(0.0, outer_mask - inner_mask);

  float inner_factor = clamp(uv_interp.y / rect_size.y, 0.0, 1.0);
  vec4 inner_color = mix(inner_bottom_color, inner_top_color, inner_factor);
  vec4 color = premultiply_color(inner_color) * inner_mask;
  color += premultiply_color(outline_color) * outline_mask;
  float output_alpha = min(color.a, 1.0);
  FragColor = premultiplied_srgb_to_framebuffer_space(
      vec4(clamp(color.rgb, vec3(0.0), vec3(output_alpha)), output_alpha));
}
"""
