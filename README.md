# `brw-keycaps` — Mechanical Keyboard Keycap Extension for `blender-render-workbench`

Standalone Python package & CLI built **100% on top of the `blender-render-workbench` (`brw`) v0.1 Tier-1 public SDK** — zero modifications to `brw` core.

## Installation

```bash
# End users (install both `brw` CLI and `brw-keycaps` CLI)
uv tool install git+https://github.com/eerraa/blender-render-workbench.git
uv tool install git+https://github.com/eerraa/brw-keycaps.git

# Local development
git clone https://github.com/eerraa/brw-keycaps.git
cd brw-keycaps
uv sync --extra dev
uv run pytest -v
```

## Features
- **Plate 14×14 Switch Cutout Auto-Detection:** Reads the plate mesh via `brw.get_run()`, detects top surface `Z`, switch pitch (e.g. `18.8 mm` / `19.05 mm`), and snaps bottom-row WKL/Tsangan keys to actual cutouts.
- **Official Cherry MX Hover Height (`5.92 mm`):** Derived from Cherry MX cylindrical-keycap mechanical dimensions (`0.43"` cylindrical keycap skirt − `0.197"` plate top = `5.92 mm`).
- **KLE Raw JSON Layouts:** Add any Keyboard Layout Editor Raw JSON to `<user_config_dir>/brw-keycaps/layouts/<name>.json` or pass `--layout /abs/path/to/kle.json`.
- **Fast Isolated Batch Tessellation:** Uses `brw.tessellate_batch()` to convert unique `hineybush/CherryMX` `.stp` files inside a single `python -P` worker (~5s for 58 keys), separating `top`, `side`, and `legend` slots (including Deep Dish / Homing Bar `F`/`J`).
- **Non-Destructive Material Groups & Visibility Toggle:** Uses `brw.set_material_rules(..., group="keycaps", position="first")`, `brw.set_extension_data(..., "keycaps", ..., merge=True)`, and `assemblies.keycaps.visible` so switching colorways or rendering Case-Only vs Keycaps-Included never clobbers case materials or geometry.

## Usage

```bash
# 1. Create a run from a keyboard STEP using brw
brw start "/abs/path/to/keyboard.step" --name my-keyboard --profile studio-clean

# 2. Apply keycaps (60% WKL + Stepped Caps + GMK Classic Retro + Deep Dish F/J + 5.92mm)
brw-keycaps apply my-keyboard --layout 60-wkl-ansi-stepped --colorway classic-retro

# 3. Render with non-destructive tags
brw render my-keyboard --mode preview --tag retro

# 4. Swap colorway in 1 command (no geometry rebuild) & render
brw-keycaps colorway my-keyboard wob
brw render my-keyboard --mode preview --tag wob

# 5. Toggle Case-Only vs Keycaps-Included without deleting keycaps
brw-keycaps visibility my-keyboard --hide
brw render my-keyboard --mode preview --tag case_only
brw-keycaps visibility my-keyboard --show
```

## Layout
- `src/brw_keycaps/` — Tier-1 SDK package & `brw-keycaps` CLI
- `src/brw_keycaps/data/layouts/` — Packaged built-in KLE Raw JSON presets (`60-wkl-ansi-stepped.json`)
- `src/brw_keycaps/data/colorways.json` — Packaged built-in GMK colorway presets (`classic-retro`, `classic-retro-accent`, `9009`, `wob`, `bow`, `dolch`)
- `skills/brw-keycaps/SKILL.md` — Single-source agent skill definition (junctioned into `~/.agents/skills/brw-keycaps` and `~/.claude/skills/brw-keycaps`)
- `LICENSE`, `THIRD_PARTY_NOTICES.md` — MIT license and third-party attributions (`hineybush/CherryMX` STEP assets are downloaded on demand into cache)
