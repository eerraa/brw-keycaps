---
name: brw-keycaps
description: "Mechanical keyboard keycap placement (`brw-keycaps`) built on top of `blender-render-workbench` (`brw`): 14x14 plate cutout auto-detection, KLE Raw JSON layouts, Deep Dish/Homing Bar F&J, 5.92 mm Cherry MX hover, instant GMK/Cherry OG colorway swaps, and Case-Only vs Keycaps-Included toggles. Use whenever the user asks to place keycaps on a keyboard CAD run, swap GMK colorways, apply KLE layouts, or toggle keycap visibility. Do not use for non-keyboard CAD rendering (use the `brw` skill alone) or for modifying `brw-keycaps` source code."
---

# Mechanical Keyboard Keycap Extension (`brw-keycaps`)

Extension CLI on top of the `brw` Tier-1 SDK. For generic CAD ingestion, studio lighting, case materials, preview/final Cycles rendering, and Live GUI framing, follow the **`brw`** skill. Both `brw` and `brw-keycaps` share the same default OS runs workspace (`<user_data_dir>/brw/runs`, override via `BRW_WORKSPACE` / `--workspace`).

## Core Rules

1. **Always pass absolute paths** for external KLE JSON files (`--layout "<abs/path/to/layout.json>"`).
2. **Never delete keycaps to render Case-Only:** Use `brw-keycaps visibility <run> --hide` (`assemblies.keycaps.visible = false`) and `brw render <run> --tag case_only` so lighting, framing, and case materials stay identical between Case-Only and Keycaps-Included renders.
3. **Never overwrite comparison renders:** Always pass `--tag <variant>` (CLI) or `output_tag="<variant>"` (MCP `render`) when comparing colorways, revisions, or Case-Only vs Keycaps.
4. **Preserve case material rules:** `brw-keycaps` writes material rules tagged `group="keycaps"` with `position="first"` so catch-all `*` case rules remain untouched.
5. **Official Cherry MX hover standard:** Keep the default `--hover-mm 5.92` (plate top surface to cylindrical keycap bottom skirt) unless the user explicitly requests a different hover height.

## Standard Keycap Workflows

### 1. Apply Keycaps onto an Existing `brw` Run
Start the keyboard CAD run and configure base case materials/studio lighting via `brw` first, then run:
```bash
# Inspect built-in KLE layouts, GMK colorways, and homing options
brw-keycaps presets

# Detect 14x14 plate cutouts, tessellate CherryMX STPs (~5s), and merge keycaps
brw-keycaps apply <run> --layout 60-wkl-ansi-stepped --colorway classic-retro --homing scoop --mod-style icon_text
```
- External KLE JSON: `--layout "<abs/path/to/my_kle.json>"` (pass `--colorway kle` to use colors embedded in the KLE JSON).
- Homing `F`/`J` options: `scoop` (Deep Dish, default), `bar` (Homing Bar), `none`.
- Modifier legend styles: `icon_text` (default), `icon`, `text`.
- Inspect preview PNGs visually via `brw render <run> --mode preview --tag retro` before running `final`.

### 2. Instant Colorway Swap & Case-Only Toggle (No Geometry Rebuild)
```bash
# Swap colorway in <1s without touching case materials
brw-keycaps colorway <run> wob
brw render <run> --mode preview --tag wob

# Toggle Case-Only without deleting the keycaps assembly
brw-keycaps visibility <run> --hide
brw render <run> --mode preview --tag case_only
brw-keycaps visibility <run> --show
```

## Presets & Custom Layouts
- **Layouts:** `60-wkl-ansi-stepped` built in; place user KLE Raw JSON files in `<user_config_dir>/brw-keycaps/layouts/` (or pass an absolute `--layout` path).
- **Colorways:** `classic-retro`, `classic-retro-accent`, `9009`, `wob`, `bow`, `dolch`, or `kle`.
- **Dual-Revision Comparison:** Create one `brw` run per CAD revision, apply the tuned base `recipe.json` to both runs (`brw` pins `run_name` automatically), run `brw-keycaps apply` on each run, and render identical cameras across both runs.
