"""brw-keycaps — Mechanical keyboard keycap placement & colorway extension on top of brw Tier-1 SDK."""

from __future__ import annotations

from .core import (
    DEFAULT_COLORWAY,
    DEFAULT_HOMING,
    DEFAULT_HOVER_MM,
    DEFAULT_LAYOUT,
    SUPPORTED_BRW_SCHEMA_VERSIONS,
    apply_colorway_to_run,
    apply_keycaps_to_run,
    build_colorway_material_rules,
    build_keycap_assembly_glb,
    detect_plate_geometry,
    ensure_brw_compatible,
    hex_to_linear_rgb,
    list_layouts,
    list_presets,
    load_colorways,
    load_layout,
    parse_kle_json,
    resolve_hineybush_stp,
    set_keycaps_visibility,
)

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "DEFAULT_COLORWAY",
    "DEFAULT_HOMING",
    "DEFAULT_HOVER_MM",
    "DEFAULT_LAYOUT",
    "SUPPORTED_BRW_SCHEMA_VERSIONS",
    "apply_colorway_to_run",
    "apply_keycaps_to_run",
    "build_colorway_material_rules",
    "build_keycap_assembly_glb",
    "detect_plate_geometry",
    "ensure_brw_compatible",
    "hex_to_linear_rgb",
    "list_layouts",
    "list_presets",
    "load_colorways",
    "load_layout",
    "parse_kle_json",
    "resolve_hineybush_stp",
    "set_keycaps_visibility",
]
