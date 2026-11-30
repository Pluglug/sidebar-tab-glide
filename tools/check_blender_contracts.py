#!/usr/bin/env python3
"""Probe the Blender host contracts used by Sidebar Tab Glide.

Run this file with regular Python and pass a Blender executable. The launcher
opens a temporary factory-startup Blender window because Sidebar categories and
draw freshness do not exist in background mode.
"""

from __future__ import annotations

import argparse
import importlib
import json
import os
import platform
import subprocess
import sys
import tempfile
import time
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SOURCE_ROOT = REPO_ROOT / "src"
DEFAULT_REPORT_DIR = REPO_ROOT / "build" / "contract-probes"
SCHEMA_VERSION = 1
CHILD_MARKER = "--stg-probe-child"


def _script_arguments() -> list[str]:
    if "--" not in sys.argv:
        return sys.argv[1:]
    return sys.argv[sys.argv.index("--") + 1 :]


def _bounded_message(value: object, limit: int = 600) -> str:
    message = str(value)
    return message if len(message) <= limit else f"{message[:limit]}…"


def _run_blender_child(output_path: Path) -> int:
    import bpy
    import gpu

    if str(SOURCE_ROOT) not in sys.path:
        sys.path.insert(0, str(SOURCE_ROOT))

    addon = importlib.import_module("sidebar_tab_glide")
    categories_module = importlib.import_module("sidebar_tab_glide.categories")
    keymaps_module = importlib.import_module("sidebar_tab_glide.keymaps")
    rounded_rect_module = importlib.import_module("sidebar_tab_glide.rounded_rect")

    class ProbeSession:
        def __init__(self):
            build_hash = bpy.app.build_hash
            if isinstance(build_hash, bytes):
                build_hash = build_hash.decode("ascii", errors="replace")
            self.report = {
                "schema_version": SCHEMA_VERSION,
                "status": "running",
                "blender": {
                    "version": ".".join(str(part) for part in bpy.app.version),
                    "version_string": bpy.app.version_string,
                    "build_hash": str(build_hash),
                    "python": platform.python_version(),
                    "platform": platform.platform(),
                },
                "checks": [],
                "facts": {},
            }
            self.started_at = time.monotonic()
            self.timeout_seconds = 20.0
            self.setup_complete = False
            self.finished = False
            self.draw_seen = False
            self.draw_error_type = None
            self.rounded_rect_drawn = None
            self.addon_registered = False
            self.draw_handle = None
            self.window = None
            self.area = None
            self.window_region = None
            self.ui_region = None
            self.space = None
            self.area_pointer = 0
            self.window_region_pointer = 0
            self.original_show_region_ui = None
            self.original_category = None

        def add_check(self, name: str, passed: bool, detail: str = "") -> None:
            check = {"name": name, "passed": bool(passed)}
            if detail:
                check["detail"] = detail
            self.report["checks"].append(check)

        def setup(self) -> bool:
            context = bpy.context
            window = context.window
            window_manager = context.window_manager
            if window is None or window_manager is None:
                return False
            user_keyconfig = window_manager.keyconfigs.user
            if user_keyconfig is None or len(user_keyconfig.keymaps) == 0:
                return False

            screen = window.screen
            area = next(
                (candidate for candidate in screen.areas if candidate.type == "VIEW_3D"), None
            )
            if area is None:
                return False
            window_region = next(
                (region for region in area.regions if region.type == "WINDOW"), None
            )
            ui_region = next((region for region in area.regions if region.type == "UI"), None)
            if window_region is None or ui_region is None:
                return False

            self.window = window
            self.area = area
            self.window_region = window_region
            self.ui_region = ui_region
            self.space = area.spaces.active
            self.area_pointer = int(area.as_pointer())
            self.window_region_pointer = int(window_region.as_pointer())
            self.original_show_region_ui = bool(self.space.show_region_ui)

            addon.register()
            self.addon_registered = True
            self.add_check(
                "addon_registration",
                all(bool(getattr(cls, "is_registered", False)) for cls in addon._CLASSES),
                f"registered={len(addon._CLASSES)}",
            )

            bindings = keymaps_module._discover_user_bindings(user_keyconfig)
            binding_space_types = {binding.space_type for binding in bindings}
            required_space_types = set(keymaps_module.SUPPORTED_SIDEBAR_SPACE_TYPES)
            self.report["facts"]["native_sidebar_bindings"] = [
                {
                    "keymap": binding.name,
                    "space_type": binding.space_type,
                    "key_type": binding.key_type,
                    "route": (
                        "region_toggle_pie"
                        if binding.native_region_pie_on_drag
                        else "context_toggle"
                    ),
                }
                for binding in bindings
            ]
            self.add_check(
                "native_sidebar_keymaps",
                required_space_types.issubset(binding_space_types),
                f"found={len(binding_space_types)}/{len(required_space_types)}",
            )

            inputs = context.preferences.inputs
            host_surface = {
                "context_temp_override": callable(getattr(context, "temp_override", None)),
                "cursor_warp": callable(getattr(window, "cursor_warp", None)),
                "drag_threshold": hasattr(inputs, "drag_threshold"),
                "region_toggle_pie_preference": hasattr(inputs, "use_region_toggle_pie"),
                "region_toggle_pie_menu": hasattr(bpy.types, "WM_MT_region_toggle_pie"),
                "call_menu_pie_operator": hasattr(bpy.ops.wm, "call_menu_pie"),
                "enum_item_name": callable(getattr(bpy.types.UILayout, "enum_item_name", None)),
                "view3d_draw_handler": callable(
                    getattr(bpy.types.SpaceView3D, "draw_handler_add", None)
                ),
                "window_manager_paint_cursor": callable(
                    getattr(bpy.types.WindowManager, "draw_cursor_add", None)
                )
                and callable(getattr(bpy.types.WindowManager, "draw_cursor_remove", None)),
                "gpu_shader_create_info": hasattr(gpu.types, "GPUShaderCreateInfo")
                and hasattr(gpu.types, "GPUStageInterfaceInfo")
                and callable(getattr(gpu.shader, "create_from_info", None)),
            }
            self.report["facts"]["host_surface"] = host_surface
            required_host_surface = (
                "context_temp_override",
                "cursor_warp",
                "drag_threshold",
                "region_toggle_pie_menu",
                "call_menu_pie_operator",
                "enum_item_name",
                "view3d_draw_handler",
                "window_manager_paint_cursor",
                "gpu_shader_create_info",
            )
            self.add_check(
                "required_host_surface",
                all(host_surface[name] for name in required_host_surface),
            )

            self.space.show_region_ui = True
            area.tag_redraw()
            self.draw_handle = bpy.types.SpaceView3D.draw_handler_add(
                self.on_draw,
                (),
                "WINDOW",
                "POST_PIXEL",
            )
            self.setup_complete = True
            return True

        def on_draw(self) -> None:
            try:
                context = bpy.context
                if context.area is None or context.region is None:
                    return
                if int(context.area.as_pointer()) != self.area_pointer:
                    return
                if int(context.region.as_pointer()) != self.window_region_pointer:
                    return
                if self.rounded_rect_drawn is None:
                    # Build the overlay's SDF shader inside a real draw context.
                    rounded_rect_module.draw_rounded_rect(
                        0.0, 8.0, 8.0, 8.0, 2.0, top_color=(0.0, 0.0, 0.0, 0.0)
                    )
                    self.rounded_rect_drawn = rounded_rect_module._shader is not None
                self.draw_seen = True
            except (AttributeError, ReferenceError, RuntimeError, TypeError) as exc:
                self.draw_error_type = type(exc).__name__

        def probe_draw_contracts(self) -> None:
            self.add_check("fresh_view3d_draw", self.draw_seen)
            self.add_check("rounded_rect_shader", bool(self.rounded_rect_drawn))
            if self.draw_error_type:
                self.add_check("draw_callback", False, self.draw_error_type)

            region = self.ui_region
            probe_identifier = "__STG_CONTRACT_PROBE_IDENTIFIER__"
            enum_error_type = None
            enum_error_message = None
            try:
                region.active_panel_category = probe_identifier
            except Exception as exc:  # The concrete exception type is the observed contract.
                enum_error_type = type(exc).__name__
                enum_error_message = _bounded_message(exc)

            parsed_identifiers = None
            if enum_error_message is not None:
                parsed_identifiers = categories_module._enum_identifiers_from_error(
                    enum_error_message
                )
            self.report["facts"]["dynamic_enum_rejection"] = {
                "exception_type": enum_error_type,
                "message": enum_error_message,
                "parsed_identifiers": list(parsed_identifiers or ()),
            }
            self.add_check(
                "dynamic_enum_error_contract",
                enum_error_type == "TypeError" and parsed_identifiers is not None,
            )

            snapshot = categories_module.collect_runtime_sidebar_state(region)
            snapshot_valid = snapshot is not None and len(snapshot.categories) >= 2
            if snapshot is None:
                categories = []
                active_identifier = None
            else:
                categories = [
                    {"identifier": item.identifier, "label": item.label}
                    for item in snapshot.categories
                ]
                active_identifier = snapshot.active_identifier
            self.report["facts"]["view3d_sidebar"] = {
                "categories": categories,
                "active_identifier": active_identifier,
            }
            self.add_check(
                "runtime_sidebar_snapshot",
                snapshot_valid and active_identifier in {item["identifier"] for item in categories},
                f"categories={len(categories)}",
            )

            roundtrip_succeeded = False
            if snapshot_valid and active_identifier is not None:
                target = next(
                    (
                        item.identifier
                        for item in snapshot.categories
                        if item.identifier != active_identifier
                    ),
                    None,
                )
                self.original_category = active_identifier
                if target is not None:
                    try:
                        region.active_panel_category = target
                        roundtrip_succeeded = region.active_panel_category == target
                    finally:
                        region.active_panel_category = active_identifier
                        self.original_category = None
            self.add_check("active_category_roundtrip", roundtrip_succeeded)

        def cleanup(self) -> None:
            if self.draw_handle is not None:
                try:
                    bpy.types.SpaceView3D.draw_handler_remove(self.draw_handle, "WINDOW")
                except (ReferenceError, RuntimeError, ValueError):
                    pass
                self.draw_handle = None

            if self.original_category and self.ui_region is not None:
                try:
                    self.ui_region.active_panel_category = self.original_category
                except (AttributeError, ReferenceError, RuntimeError, TypeError, ValueError):
                    pass
                self.original_category = None
            if self.original_show_region_ui is not None and self.space is not None:
                try:
                    self.space.show_region_ui = self.original_show_region_ui
                except (AttributeError, ReferenceError, RuntimeError, TypeError):
                    pass

            if self.addon_registered:
                try:
                    addon.unregister()
                except Exception as exc:
                    self.add_check("addon_unregistration", False, type(exc).__name__)
                else:
                    self.add_check(
                        "addon_unregistration",
                        not any(
                            bool(getattr(cls, "is_registered", False)) for cls in addon._CLASSES
                        ),
                    )
                self.addon_registered = False

        def finish(self, fatal_error: Exception | None = None) -> None:
            if self.finished:
                return
            self.finished = True
            if fatal_error is not None:
                self.report["fatal_error"] = {
                    "type": type(fatal_error).__name__,
                    "message": _bounded_message(fatal_error),
                }
            self.cleanup()
            self.report["status"] = (
                "pass"
                if fatal_error is None
                and self.report["checks"]
                and all(check["passed"] for check in self.report["checks"])
                else "fail"
            )
            self.report["duration_seconds"] = round(time.monotonic() - self.started_at, 3)
            output_path.parent.mkdir(parents=True, exist_ok=True)
            output_path.write_text(
                json.dumps(self.report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
                encoding="utf-8",
            )
            bpy.ops.wm.quit_blender()

        def tick(self):
            try:
                if time.monotonic() - self.started_at > self.timeout_seconds:
                    raise TimeoutError("foreground draw contract was not observed")
                if not self.setup_complete and not self.setup():
                    return 0.1
                if self.draw_seen:
                    self.probe_draw_contracts()
                    self.finish()
                    return None
                self.area.tag_redraw()
                return 0.05
            except Exception as exc:
                self.finish(exc)
                return None

    session = ProbeSession()
    bpy.app.timers.register(session.tick, first_interval=0.1)
    return 0


def _parse_launcher_args(arguments: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("blender", type=Path, help="Path to the Blender executable")
    parser.add_argument("--output", type=Path, help="Write the JSON report to this path")
    parser.add_argument("--timeout", type=float, default=30.0, help="Launcher timeout in seconds")
    parser.add_argument("--verbose", action="store_true", help="Print Blender stdout and stderr")
    return parser.parse_args(arguments)


def _print_process_output(completed: subprocess.CompletedProcess[str]) -> None:
    if completed.stdout.strip():
        print("--- Blender stdout ---")
        print(completed.stdout.rstrip())
    if completed.stderr.strip():
        print("--- Blender stderr ---", file=sys.stderr)
        print(completed.stderr.rstrip(), file=sys.stderr)


def _run_launcher(arguments: list[str]) -> int:
    args = _parse_launcher_args(arguments)
    blender = args.blender.expanduser().resolve()
    if not blender.is_file():
        raise FileNotFoundError(f"Blender executable not found: {blender}")

    with tempfile.TemporaryDirectory(prefix="stg-contract-probe-") as temp_dir:
        temp_root = Path(temp_dir)
        child_report = temp_root / "report.json"
        blender_temp = temp_root / "blender-temp"
        blender_temp.mkdir()
        environment = os.environ.copy()
        environment.update(
            {
                "TEMP": str(blender_temp),
                "TMP": str(blender_temp),
                "TMPDIR": str(blender_temp),
            }
        )
        command = [
            str(blender),
            "--factory-startup",
            "--python",
            str(Path(__file__).resolve()),
            "--",
            CHILD_MARKER,
            "--output",
            str(child_report),
        ]
        try:
            completed = subprocess.run(
                command,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                env=environment,
                timeout=args.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            print(f"FAIL launcher timeout after {args.timeout:g}s", file=sys.stderr)
            if exc.stdout:
                print(exc.stdout, file=sys.stderr)
            if exc.stderr:
                print(exc.stderr, file=sys.stderr)
            return 2

        if args.verbose or completed.returncode != 0 or not child_report.is_file():
            _print_process_output(completed)
        if not child_report.is_file():
            print(
                f"FAIL Blender exited without a report (exit={completed.returncode})",
                file=sys.stderr,
            )
            return 2

        report = json.loads(child_report.read_text(encoding="utf-8"))
        version = report["blender"]["version"]
        output_path = (
            args.output.expanduser().resolve()
            if args.output is not None
            else DEFAULT_REPORT_DIR / f"blender-{version}.json"
        )
        output_path.parent.mkdir(parents=True, exist_ok=True)
        output_path.write_text(
            json.dumps(report, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

    print(f"Blender {report['blender']['version_string']} / Python {report['blender']['python']}")
    for check in report["checks"]:
        marker = "PASS" if check["passed"] else "FAIL"
        detail = f" ({check['detail']})" if check.get("detail") else ""
        print(f"{marker} {check['name']}{detail}")
    if report.get("fatal_error"):
        fatal = report["fatal_error"]
        print(f"FAIL fatal_error ({fatal['type']}: {fatal['message']})")
    print(f"Report: {output_path}")
    return 0 if completed.returncode == 0 and report["status"] == "pass" else 1


def main() -> int:
    arguments = _script_arguments()
    if CHILD_MARKER in arguments:
        child_parser = argparse.ArgumentParser(add_help=False)
        child_parser.add_argument(CHILD_MARKER, action="store_true")
        child_parser.add_argument("--output", type=Path, required=True)
        child_args = child_parser.parse_args(arguments)
        return _run_blender_child(child_args.output)
    return _run_launcher(arguments)


if __name__ == "__main__":
    exit_code = main()
    if CHILD_MARKER not in _script_arguments():
        raise SystemExit(exit_code)
