# Sidebar Tab Glide

Sidebar Tab Glide extends Blender's native Sidebar shortcut without replacing the Sidebar itself.

<img width="1756" height="1080" alt="stg-demo" src="https://github.com/user-attachments/assets/e8e40324-7249-4f43-aecf-490fc94d2eef" />

- Tap the shortcut to toggle the Sidebar exactly as before.
- Hold the shortcut until the GPU list appears beside the pointer (left by default; the side is a preference).
- The list opens with the current Sidebar category at pointer height, marked with a small ring.
- By default, moving over a category previews it immediately; release on a row to confirm it. This can be disabled in the extension preferences. Rows stay hit a little beyond the list's edges, so the pointer position at open already counts as over the list.
- Release without moving, or away from the list, to cancel and restore the original category.
- Press `Esc` or the right mouse button to cancel.
- When the category list is longer than the visible panel, rest the pointer on the outer half of the first or last row, or use the mouse wheel.
- When Blender's **Region Toggle Pie** keymap option is active, drag before the Hold gesture begins to invoke the native `WM_MT_region_toggle_pie`.

The extension mirrors active keyboard `wm.context_toggle` items whose data path is `space_data.show_region_ui`, or Blender's corresponding `wm.call_menu_pie` item for `WM_MT_region_toggle_pie`. In the latter case the gesture becomes tap=Sidebar, hold=tab glide, drag=native Pie. It waits for Blender's effective user keymap during startup, so disabled or remapped Sidebar shortcuts are respected. Use **Refresh Native Sidebar Shortcuts** in the extension preferences after editing the native keymap, changing the Region Toggle Pie option, or switching keymap presets.

## Properties Tab Glide

Hold **Ctrl+Alt+N** in any editor to switch tabs in a Properties editor on the same screen. The target is the Properties editor under the pointer, or the one whose edge is closest to the pointer. A blue border identifies the target. The chooser starts at its current tab and displays native tab icons, theme colors, and translated labels. Pinned Properties editors keep their pinned data. Customize the shortcut in the extension preferences.

When several Properties editors are open, **Tab / Shift+Tab** cycles the target while the trigger key is held. Hover previews, release confirms, and **Esc**, right-click, or release outside the list restores the original tab. Switching targets restores the previous target before previewing the next one. A quick tap makes no change. Properties mode shares the Sidebar mode's Hold Time, list placement, scrolling, and Switch Tabs on Hover preferences; its width also accommodates the icons and labels.

## Drawing

The list is drawn in the window's paint-cursor pass instead of an editor draw handler. Hover, scroll and highlight changes only composite the window again, so the editor's main region is not redrawn and a Rendered 3D View does not re-run its render engine while you glide. Changing a preview redraws the Sidebar or the target Properties editor. Both lists use the same Stack Key appearance, including translucent panels, per-row accents, animated highlights, and a briefly lingering confirmed row.

## Supported editors

The default configuration covers 3D View, Graph Editor, Image Editor, Node Editor, Dope Sheet, NLA Editor, Text Editor, Video Sequencer, Movie Clip Editor, and Spreadsheet.

## Category source

Blender exposes `Region.active_panel_category` for selection, but does not expose its dynamic enum items as a Python iterable. After witnessing a fresh Sidebar draw, Sidebar Tab Glide asks RNA to validate a unique impossible enum identifier and parses the rejected assignment's valid identifiers. Every parsed identifier is then verified through RNA. This yields the native runtime order, including C and Python panels whose identifiers are unambiguous in Blender's current error representation. After an exact Sidebar draw witness, the current category getter is used only when two or more live categories prove Blender 4.5's active-fallback invariant; one-category and unrecognized states never read the crash-prone legacy getter. No private memory or `ctypes` access is used. Unrecognized snapshots fall back to the normal tap behavior, and Blender revalidates every selected identifier before it is committed.

## Requirements

- Blender 4.5 through 5.x

## Development

The Blender Extension source is in `src/sidebar_tab_glide`. Run `python -m ruff format --check .` and `python -m ruff check .` for static checks.

Build an installable archive with `python tools/build_extension.py`. The archive is written to `dist/` and contains the extension at its installable root.

Check a new Blender build with `python tools/check_blender_contracts.py "<path-to-blender>"`. A factory-startup Blender window opens briefly so the tool can observe the real Sidebar draw, dynamic category enum, native keymaps, registration lifecycle, and other host API surfaces; the JSON report is written under `build/contract-probes/`.

The manifest version is the release version authority. Pushing a matching `vX.Y.Z` tag runs the release workflow and publishes the generated archive to GitHub Releases. Release archives use `stg{version}+{UTC build time}_{Git SHA8}_b{minimum Blender major/minor}plus.zip`, so the source identity and minimum compatible Blender version remain visible in the filename.

## License

GPL-3.0-or-later
