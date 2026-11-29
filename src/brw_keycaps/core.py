"""Keycap layout detection (14x14 plate cutouts), KLE JSON parser, GMK/Cherry builder, and colorway system.

Built 100% on top of `blender-render-workbench` (`brw`) public Tier-1 Python SDK:
- `brw.get_run()` for read-only plate mesh & `generated_dir` discovery
- `brw.tessellate_batch()` for fast single-worker isolated STEP tessellation
- `brw.add_assembly(..., overwrite=True)` for non-duplicating `generated/` merge
- `brw.set_material_rules(..., group=..., position="first")` for isolated colorway rules
- `brw.set_extension_data(..., "keycaps", ..., merge=True)` for reproducible recipe metadata
"""

from __future__ import annotations

import json
import os
import re
import tempfile
import urllib.parse
import urllib.request
from collections import defaultdict
from importlib import resources
from pathlib import Path
from typing import Any

import brw
import numpy as np
import trimesh
from platformdirs import user_cache_dir, user_config_dir

REPO_ROOT = Path(__file__).resolve().parents[2]
HINEYBUSH_RAW_BASE = "https://raw.githubusercontent.com/hineybush/CherryMX/master/"
SUPPORTED_BRW_SCHEMA_VERSIONS: tuple[int, ...] = (1,)


def ensure_brw_compatible() -> None:
    """Verify the installed `brw` SDK schema version is supported by this extension."""
    schema_version = getattr(brw, "SCHEMA_VERSION", None)
    if schema_version not in SUPPORTED_BRW_SCHEMA_VERSIONS:
        raise RuntimeError(
            f"Incompatible blender-render-workbench SCHEMA_VERSION={schema_version!r}; "
            f"brw-keycaps supports {SUPPORTED_BRW_SCHEMA_VERSIONS}."
        )

DEFAULT_LAYOUT = "60-wkl-ansi-stepped"
DEFAULT_COLORWAY = "classic-retro"
# Official Cherry MX Series Datasheet (p.10-2..10-4, Cylindrical Type 8mm):
#   PCB top -> Metal Frame (Plate) top = 0.197" (5.00 mm)
#   PCB top -> Cherry Cylindrical keycap bottom skirt = 0.43" (10.92 mm)
#   => Plate top -> keycap bottom skirt = 10.92 - 5.00 = 5.92 mm
DEFAULT_HOVER_MM = 5.92
DEFAULT_HOMING = "scoop"  # "scoop" (Deep Dish), "bar" (Homing Bar), or "none"

SURFACE_PROFILES: dict[str, dict[str, dict[str, Any]]] = {
    "gmk_abs": {
        "top": {
            "metallic": 0.0,
            "roughness": 0.39,
            "roughness_variation": 0.03,
            "ior": 1.54,
            "grain_scale": 1400.0,
            "grain_bump": 0.014,
            "coat_weight": 0.06,
            "coat_roughness": 0.28,
            "bevel_mm": 0.06,
        },
        "side": {
            "metallic": 0.0,
            "roughness": 0.30,
            "roughness_variation": 0.02,
            "ior": 1.54,
            "grain_scale": 1600.0,
            "grain_bump": 0.005,
            "coat_weight": 0.10,
            "coat_roughness": 0.22,
            "bevel_mm": 0.06,
        },
        "legend": {
            "metallic": 0.0,
            "roughness": 0.34,
            "roughness_variation": 0.015,
            "ior": 1.54,
            "grain_scale": 1400.0,
            "grain_bump": 0.008,
            "bevel_mm": 0.0,
        },
    },
    "pbt_matte": {
        "top": {
            "metallic": 0.0,
            "roughness": 0.48,
            "roughness_variation": 0.04,
            "ior": 1.49,
            "grain_scale": 1100.0,
            "grain_bump": 0.022,
            "bevel_mm": 0.06,
        },
        "side": {
            "metallic": 0.0,
            "roughness": 0.40,
            "roughness_variation": 0.03,
            "ior": 1.49,
            "grain_scale": 1300.0,
            "grain_bump": 0.012,
            "bevel_mm": 0.06,
        },
        "legend": {
            "metallic": 0.0,
            "roughness": 0.45,
            "roughness_variation": 0.02,
            "ior": 1.49,
            "grain_scale": 1100.0,
            "grain_bump": 0.014,
            "bevel_mm": 0.0,
        },
    },
}


_ASSEMBLY_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_WIN_RESERVED_NAMES = frozenset(
    {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}
)


def _validate_assembly_id(assembly_id: str) -> str:
    """Validate assembly_id strictly (aligned with `brw.paths.safe_name`) before writing GLBs or recipe keys."""
    if (
        not isinstance(assembly_id, str)
        or not _ASSEMBLY_ID_RE.fullmatch(assembly_id)
        or ".." in assembly_id
        or assembly_id.endswith((".", " "))
    ):
        raise ValueError(
            f"Invalid assembly_id {assembly_id!r}: must match ^[A-Za-z0-9][A-Za-z0-9._-]{{0,63}}$ "
            "without '..', trailing dot/space, or newline."
        )
    if assembly_id.lower() == "primary":
        raise ValueError("Invalid assembly_id 'primary': reserved for the primary CAD assembly.")
    if assembly_id.split(".", 1)[0].lower() in _WIN_RESERVED_NAMES:
        raise ValueError(f"Invalid assembly_id {assembly_id!r}: reserved device name.")
    return assembly_id


def _builtin_data_traversable() -> Any:
    return resources.files("brw_keycaps").joinpath("data")


def get_builtin_data_dir() -> Path:
    """Return the filesystem path of packaged built-in presets inside `brw_keycaps`."""
    return Path(str(_builtin_data_traversable()))


def get_data_dir() -> Path:
    env_dir = os.environ.get("BRW_KEYCAPS_DATA_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    builtin_dir = get_builtin_data_dir()
    if builtin_dir.is_dir():
        return builtin_dir
    return Path(user_config_dir("brw-keycaps", appauthor=False))


def get_user_overlay_dir() -> Path:
    return Path(user_config_dir("brw-keycaps", appauthor=False))


def _fs_overlay_roots() -> list[Path]:
    """Filesystem override roots (after packaged built-in resources): optional env dir, user config overlay."""
    roots: list[Path] = []
    env_dir = os.environ.get("BRW_KEYCAPS_DATA_DIR", "").strip()
    if env_dir:
        roots.append(Path(env_dir).expanduser().resolve())
    overlay = get_user_overlay_dir()
    if overlay not in roots:
        roots.append(overlay)
    return roots


def get_cache_dir() -> Path:
    env_dir = os.environ.get("BRW_KEYCAPS_CACHE_DIR", "").strip()
    if env_dir:
        return Path(env_dir).expanduser().resolve()
    local_cache = REPO_ROOT / "assets" / "keycaps" / "cherry_hineybush"
    if local_cache.is_dir():
        return local_cache
    return Path(user_cache_dir("brw-keycaps", appauthor=False)) / "cherry_hineybush"


def hex_to_linear_rgb(hex_color: str) -> list[float]:
    """Convert sRGB hex string (e.g. '#D8D2C3' or '#333') to linear RGB [0..1] for Blender Cycles."""
    s = hex_color.strip().lstrip("#")
    if len(s) == 3:
        s = "".join(ch * 2 for ch in s)
    if len(s) != 6:
        raise ValueError(f"Expected 6-digit hex color, got: {hex_color!r}")
    out: list[float] = []
    for i in (0, 2, 4):
        c = int(s[i : i + 2], 16) / 255.0
        lin = c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4
        out.append(round(lin, 5))
    return out


# ---------------------------------------------------------------------------
# KLE (Keyboard Layout Editor) Raw JSON Parser & hineybush/CherryMX Mapper
# ---------------------------------------------------------------------------


def _parse_profile_row(profile_str: str | None) -> int | None:
    if not profile_str:
        return None
    m = re.search(r"R([1-4])", profile_str.upper())
    return int(m.group(1)) if m else None


def _default_cherry_row(row_idx: int, total_rows: int) -> int:
    if total_rows >= 6:
        mapping = [1, 1, 2, 3, 4, 4]
        return mapping[min(row_idx, len(mapping) - 1)]
    if total_rows == 4:
        mapping = [2, 3, 4, 4]
        return mapping[min(row_idx, len(mapping) - 1)]
    mapping = [1, 2, 3, 4, 4]
    return mapping[min(row_idx, len(mapping) - 1)]


def _normalize_kle_label(raw_label: str) -> str:
    lines = [ln.strip() for ln in raw_label.replace("\r", "").split("\n") if ln.strip()]
    if not lines:
        return ""
    if len(lines) == 1:
        return lines[0].lower()
    top, bot = lines[0].lower(), lines[1].lower()
    if len(bot) == 1:
        return bot
    return f"{top} {bot}"


def _classify_key_role(norm_label: str, raw_label: str, w_u: float, row_idx: int, total_rows: int) -> str:
    if not norm_label and w_u >= 3.0:
        return "space"
    if norm_label in {"esc", "escape"}:
        return "accent"
    if norm_label in {"space", "spacebar"} and w_u >= 3.0:
        return "space"
    if norm_label in {"\\", "| \\", "|"}:
        return "alpha"
    if row_idx == total_rows - 1 and w_u < 3.0:
        return "mod"
    mod_keywords = {
        "backspace", "bksp", "tab", "caps", "caps lock", "capslock",
        "enter", "return", "shift", "ctrl", "control", "alt", "alt gr", "altgr",
        "win", "super", "meta", "code", "menu", "fn", "del", "delete",
        "ins", "insert", "home", "end", "pgup", "pg up", "page up",
        "pgdn", "pg dn", "page down", "prt sc", "prtsc", "print",
        "scroll lock", "pause", "break", "up", "down", "left", "right",
        "↑", "↓", "←", "→",
    }
    if norm_label in mod_keywords or w_u > 1.0:
        return "mod"
    return "alpha"


def _resolve_blank_stp(cherry_row: int, w_u: float, stepped: bool = False, convex: bool = False) -> str:
    w_code = int(round(w_u * 100))
    if cherry_row == 1:
        return "STEP/r1/r1_200.STEP" if w_code >= 180 else "STEP/r1/r1_100.STEP"
    if cherry_row == 2:
        return "STEP/r2/r2_150.STEP" if w_code >= 135 else "STEP/r2/r2_100.STEP"
    if cherry_row == 3:
        if stepped and w_code == 175:
            return "STEP/r3/r3_175_stepped.STEP"
        known_r3 = {
            100: "r3_100.STEP", 125: "r3_125.STEP", 150: "r3_150.STEP",
            175: "r3_175.STEP", 200: "r3_200.STEP", 225: "r3_225.STEP",
        }
        best = min(known_r3, key=lambda k: abs(k - w_code))
        return f"STEP/r3/{known_r3[best]}"
    if w_code >= 550:
        known_sb = {600: "r4_600.STEP", 625: "r4_625.STEP", 700: "r4_700.STEP"}
        best = min(known_sb, key=lambda k: abs(k - w_code))
        return f"STEP/r4/{known_sb[best]}"
    if convex:
        known_c = {
            100: "r4_100C.step", 175: "r4_175C.step", 200: "r4_200C.step",
            225: "r4_225C.step", 275: "r4_275C.step", 300: "r4_300C.step",
        }
        best = min(known_c, key=lambda k: abs(k - w_code))
        return f"STEP/r4/{known_c[best]}"
    known_r4 = {
        100: "r4_100.STEP", 125: "r4_125.STEP", 150: "r4_150.STEP",
        175: "r4_175.STEP", 200: "r4_200.STEP", 225: "r4_225.STEP", 275: "r4_275.STEP",
    }
    best = min(known_r4, key=lambda k: abs(k - w_code))
    return f"STEP/r4/{known_r4[best]}"


def resolve_hineybush_stp(
    norm_label: str,
    cherry_row: int,
    w_u: float,
    stepped: bool = False,
    homing_flag: bool = False,
    mod_style: str = "icon_text",
    homing: str = DEFAULT_HOMING,
) -> tuple[str, bool]:
    """Resolve a KLE key to a hineybush/CherryMX STEP relative path."""
    w_code = int(round(w_u * 100))

    if norm_label in {"", "space", "spacebar"}:
        return _resolve_blank_stp(cherry_row, w_u, stepped=stepped, convex=(w_u >= 1.75)), False

    if cherry_row == 1:
        if norm_label in {"backspace", "bksp"} and w_code == 200:
            opts = {
                "icon_text": "r1 legended/STP/2/Backspace text and icon.stp",
                "icon": "r1 legended/STP/2/Backspace icon.stp",
                "text": "r1 legended/STP/2/Backspace.stp",
            }
            return opts.get(mod_style, opts["icon_text"]), True
        r1_map = {
            "esc": "r1 legended/STP/Esc.stp", "escape": "r1 legended/STP/Esc.stp",
            "`": "r1 legended/STP/TILDE.stp", "~": "r1 legended/STP/TILDE.stp",
            "1": "r1 legended/STP/1_NEW.stp", "2": "r1 legended/STP/2 ansi_NEW.stp",
            "3": "r1 legended/STP/3 ansi_NEW.stp", "4": "r1 legended/STP/4.stp",
            "5": "r1 legended/STP/5_NEW.stp", "6": "r1 legended/STP/6.stp",
            "7": "r1 legended/STP/7_NEW.stp", "8": "r1 legended/STP/8_NEW.stp",
            "9": "r1 legended/STP/9_NEW.stp", "0": "r1 legended/STP/0_NEW.stp",
            "-": "r1 legended/STP/-.stp", "=": "r1 legended/STP/=.stp",
            "\\": "r1 legended/STP/pipe.stp", "|": "r1 legended/STP/pipe.stp",
            "del": "r1 legended/STP/Delete.stp", "delete": "r1 legended/STP/Delete.stp",
            "ins": "r1 legended/STP/Insert.stp", "insert": "r1 legended/STP/Insert.stp",
            "home": "r1 legended/STP/Home.stp", "end": "r1 legended/STP/End.stp",
            "pgup": "r1 legended/STP/Pg Up.stp", "pg up": "r1 legended/STP/Pg Up.stp",
            "page up": "r1 legended/STP/Pg Up.stp", "pgdn": "r1 legended/STP/PgDn.stp",
            "pg dn": "r1 legended/STP/PgDn.stp", "page down": "r1 legended/STP/PgDn.stp",
            "prt sc": "r1 legended/STP/Prt Sc.stp", "prtsc": "r1 legended/STP/Prt Sc.stp",
            "scroll lock": "r1 legended/STP/scroll_lock.stp",
            "pause": "r1 legended/STP/Pause Break.stp",
            "pause break": "r1 legended/STP/Pause Break.stp",
        }
        for fn_i in range(1, 13):
            r1_map[f"f{fn_i}"] = f"r1 legended/STP/F{fn_i}.stp"
        if norm_label in r1_map and w_code == 100:
            return r1_map[norm_label], True

    if cherry_row == 2:
        if w_code == 150:
            if norm_label == "tab":
                opts = {
                    "icon_text": "r2 legended/STP/15/Tab text and icon.stp",
                    "icon": "r2 legended/STP/15/Tab icon.stp",
                    "text": "r2 legended/STP/15/Tab text.stp",
                }
                return opts.get(mod_style, opts["icon_text"]), True
            if norm_label in {"\\", "|"}:
                return "r2 legended/STP/15/Backslash 15.stp", True
            if norm_label in {"backspace", "bksp"}:
                return (
                    "r2 legended/STP/15/Backspace text.stp"
                    if mod_style == "text"
                    else "r2 legended/STP/15/Backspace.stp"
                ), True
            if norm_label in {"del", "delete"}:
                return "r2 legended/STP/15/Delete 15.stp", True
        r2_map = {
            **{ch: f"r2 legended/STP/{ch.upper()}.stp" for ch in "qwertyuiop"},
            "[": "r2 legended/STP/OPEN BRACKETS.stp",
            "]": "r2 legended/STP/CLOSE BRACKETS.stp",
            "del": "r2 legended/STP/Delete.stp", "delete": "r2 legended/STP/Delete.stp",
            "end": "r2 legended/STP/End.stp",
            "pgup": "r2 legended/STP/PgUp.stp", "pg up": "r2 legended/STP/PgUp.stp",
            "pgdn": "r2 legended/STP/Pg Dn.stp", "pg dn": "r2 legended/STP/Pg Dn.stp",
        }
        if norm_label in r2_map and w_code == 100:
            return r2_map[norm_label], True

    if cherry_row == 3:
        if w_code == 175:
            if norm_label in {"caps lock", "caps", "capslock"}:
                if stepped:
                    return (
                        "r3 legended/STP/175/caps_lock_stepped_icon.stp"
                        if mod_style == "icon"
                        else "r3 legended/STP/175/caps_lock_stepped.stp"
                    ), True
                opts = {
                    "icon_text": "r3 legended/STP/175/Caps Lock.stp",
                    "icon": "r3 legended/STP/175/Caps Lock icon.stp",
                    "text": "r3 legended/STP/175/Caps Lock Text.stp",
                }
                return opts.get(mod_style, opts["icon_text"]), True
            if norm_label in {"control", "ctrl"}:
                return (
                    "r3 legended/STP/175/control_stepped.stp"
                    if stepped
                    else "r3 legended/STP/175/Control.stp"
                ), True
        if w_code == 225 and norm_label in {"enter", "return"}:
            opts = {
                "icon_text": "r3 legended/STP/225/Enter Icon and Text 225.stp",
                "icon": "r3 legended/STP/225/Enter Icon 225.stp",
                "text": "r3 legended/STP/225/Enter Text 225.stp",
            }
            return opts.get(mod_style, opts["icon_text"]), True
        if w_code == 100:
            if norm_label in {"f", "j"} and (homing_flag or homing != "none"):
                key_u = norm_label.upper()
                if homing == "scoop":
                    return f"r3 legended/STP/sculpted/{key_u}.stp", True
                if homing == "bar":
                    return f"r3 legended/STP/{key_u}_homing_bar.stp", True
                return f"r3 legended/STP/{key_u}.stp", True
            r3_map = {
                **{ch: f"r3 legended/STP/{ch.upper()}.stp" for ch in "asdfghjkl"},
                ";": "r3 legended/STP/COLONS.stp", "'": "r3 legended/STP/quotes.stp",
                "#": "r3 legended/STP/HASH.stp", "@": "r3 legended/STP/AT SYMBOL.stp",
                "\\": "r3 legended/STP/backslash_ISO_US.stp",
                "ins": "r3 legended/STP/Insert.stp", "insert": "r3 legended/STP/Insert.stp",
                "pgup": "r3 legended/STP/PgUp.stp", "pgdn": "r3 legended/STP/PgDn.stp",
            }
            if norm_label in r3_map:
                return r3_map[norm_label], True

    if cherry_row == 4:
        if norm_label == "shift":
            shift_opts: dict[int, dict[str, str]] = {
                225: {
                    "icon_text": "r4 legended/STP/225/Shift icon and text.stp",
                    "icon": "r4 legended/STP/225/Shift icon.stp",
                    "text": "r4 legended/STP/225/Shift text.stp",
                },
                275: {
                    "icon_text": "r4 legended/STP/275/Shift icon and text.stp",
                    "icon": "r4 legended/STP/275/Shift icon.stp",
                    "text": "r4 legended/STP/275/Shift text.stp",
                },
                175: {
                    "icon_text": "r4 legended/STP/175/Shift short icon and text.stp",
                    "icon": "r4 legended/STP/175/Shift short icon.stp",
                    "text": "r4 legended/STP/175/Shift short text.stp",
                },
                125: {
                    "icon_text": "r4 legended/STP/125/Shift icon and text.stp",
                    "icon": "r4 legended/STP/125/Shift icon.stp",
                    "text": "r4 legended/STP/125/Shift text.stp",
                },
            }
            if w_code in shift_opts:
                opts = shift_opts[w_code]
                return opts.get(mod_style, opts["icon_text"]), True
        if w_code == 150:
            r4_150 = {
                "control": "r4 legended/STP/15/Control.stp", "ctrl": "r4 legended/STP/15/Ctrl.stp",
                "alt": "r4 legended/STP/15/Alt.stp", "alt gr": "r4 legended/STP/15/Alt Gr.stp",
                "altgr": "r4 legended/STP/15/Alt Gr.stp", "strg": "r4 legended/STP/15/strg.stp",
            }
            if norm_label in r4_150:
                return r4_150[norm_label], True
        if w_code == 125:
            r4_125 = {
                "control": "r4 legended/STP/125/Control.stp", "ctrl": "r4 legended/STP/125/Ctrl.stp",
                "alt": "r4 legended/STP/125/Alt.stp", "win": "r4 legended/STP/125/Win.stp",
                "super": "r4 legended/STP/125/Super.stp", "meta": "r4 legended/STP/125/Meta.stp",
                "code": "r4 legended/STP/125/Code.stp", "menu": "r4 legended/STP/125/Menu.stp",
                "fn": "r4 legended/STP/125/Fn.stp",
            }
            if norm_label in r4_125:
                return r4_125[norm_label], True
        if w_code == 100:
            r4_100 = {
                **{ch: f"r4 legended/STP/{ch.upper()}.stp" for ch in "zxcvbnm"},
                ",": "r4 legended/STP/COMMA.stp", ".": "r4 legended/STP/FULL STOP.stp",
                "/": "r4 legended/STP/FORWARD SLASH.stp", "\\": "r4 legended/STP/BACKSLASH.stp",
                "ctrl": "r4 legended/STP/CTRL.stp", "control": "r4 legended/STP/CTRL.stp",
                "alt": "r4 legended/STP/ALT.stp", "win": "r4 legended/STP/WIN.stp",
                "super": "r4 legended/STP/CODE.stp", "code": "r4 legended/STP/CODE.stp",
                "fn": "r4 legended/STP/Fn.stp", "end": "r4 legended/STP/End.stp",
                "pgdn": "r4 legended/STP/PgDn.stp",
                "up": "r4 legended/STP/UP.stp", "↑": "r4 legended/STP/UP.stp",
                "down": "r4 legended/STP/DOWN.stp", "↓": "r4 legended/STP/DOWN.stp",
                "left": "r4 legended/STP/LEFT.stp", "←": "r4 legended/STP/LEFT.stp",
                "right": "r4 legended/STP/RIGHT.stp", "→": "r4 legended/STP/RIGHT.stp",
            }
            if norm_label in r4_100:
                return r4_100[norm_label], True

    return _resolve_blank_stp(cherry_row, w_u, stepped=stepped), False


def parse_kle_json(raw_data: list[Any], fallback_name: str = "kle-layout") -> dict[str, Any]:
    """Parse standard Keyboard Layout Editor (KLE) Raw JSON array into normalized layout dict."""
    if not isinstance(raw_data, list):
        raise ValueError("KLE JSON must be a JSON array of rows (with optional leading metadata object).")

    meta: dict[str, Any] = {}
    rows_raw: list[list[Any]] = []
    for item in raw_data:
        if isinstance(item, dict) and not rows_raw:
            meta = item
        elif isinstance(item, list):
            rows_raw.append(item)

    if not rows_raw:
        raise ValueError("KLE JSON contains no key rows.")

    total_rows = len(rows_raw)
    keys: list[dict[str, Any]] = []
    cur_color = "#D8D2C3"
    cur_text_color = "#171718"
    cur_profile = ""
    cur_y = 0.0
    max_x_u = 0.0

    for row_idx, row_items in enumerate(rows_raw):
        cur_x = 0.0
        w = 1.0
        h = 1.0
        w2 = None
        h2 = None
        x2 = 0.0
        stepped = False
        homing_flag = False
        decal = False

        for entry in row_items:
            if isinstance(entry, dict):
                if "x" in entry:
                    cur_x += float(entry["x"])
                if "y" in entry:
                    cur_y += float(entry["y"])
                if "w" in entry:
                    w = float(entry["w"])
                if "h" in entry:
                    h = float(entry["h"])
                if "w2" in entry:
                    w2 = float(entry["w2"])
                if "h2" in entry:
                    h2 = float(entry["h2"])
                if "x2" in entry:
                    x2 = float(entry["x2"])
                if "l" in entry:
                    stepped = bool(entry["l"])
                if "n" in entry:
                    homing_flag = bool(entry["n"])
                if "d" in entry:
                    decal = bool(entry["d"])
                if "c" in entry and entry["c"]:
                    cur_color = str(entry["c"])
                if "t" in entry and entry["t"]:
                    cur_text_color = str(entry["t"]).split("\n")[0].strip() or cur_text_color
                if "p" in entry:
                    cur_profile = str(entry["p"] or "")
                continue

            if isinstance(entry, str):
                eff_w = max(w, w2) if w2 is not None else w
                eff_h = max(h, h2) if h2 is not None else h
                eff_x = cur_x + min(0.0, x2)
                if not decal:
                    norm = _normalize_kle_label(entry)
                    cherry_row = _parse_profile_row(cur_profile) or _default_cherry_row(row_idx, total_rows)
                    role = _classify_key_role(norm, entry, eff_w, row_idx, total_rows)
                    is_bottom_mod = (row_idx == total_rows - 1) and (eff_w < 3.0)
                    keys.append(
                        {
                            "label": entry.replace("\n", " "),
                            "norm_label": norm,
                            "row": row_idx,
                            "y_u": round(cur_y, 4),
                            "cherry_row": cherry_row,
                            "x_u": round(eff_x, 4),
                            "w_u": round(eff_w, 4),
                            "h_u": round(eff_h, 4),
                            "stepped": stepped,
                            "homing": homing_flag,
                            "align": "left_edge" if stepped else None,
                            "snap_cutout": is_bottom_mod,
                            "role": role,
                            "kle_color": cur_color,
                            "kle_text_color": cur_text_color,
                        }
                    )
                    max_x_u = max(max_x_u, eff_x + eff_w)
                cur_x += eff_w
                w = 1.0
                h = 1.0
                w2 = None
                h2 = None
                x2 = 0.0
                stepped = False
                homing_flag = False
                decal = False

        cur_y += 1.0

    return {
        "format": "kle",
        "name": str(meta.get("name") or fallback_name),
        "description": str(meta.get("notes") or meta.get("description") or ""),
        "profile": "cherry-gmk",
        "total_width_u": round(max_x_u, 4),
        "rows": total_rows,
        "default_hover_mm": DEFAULT_HOVER_MM,
        "keys": keys,
    }


def _layout_sources() -> list[Any]:
    """Ordered layout directories (base -> override): packaged Traversable first, then filesystem overlays."""
    sources: list[Any] = [_builtin_data_traversable().joinpath("layouts")]
    for root in _fs_overlay_roots():
        sources.append(root / "layouts")
    return sources


def list_layouts() -> list[dict[str, Any]]:
    by_stem: dict[str, Any] = {}
    for d in _layout_sources():
        if d.is_dir():
            for p in sorted(d.iterdir(), key=lambda x: x.name):
                if p.is_file() and p.name.endswith(".json"):
                    by_stem[p.name[:-5]] = p

    out: list[dict[str, Any]] = []
    for stem in sorted(by_stem):
        p = by_stem[stem]
        raw = json.loads(p.read_text(encoding="utf-8-sig"))
        data = parse_kle_json(raw, fallback_name=stem) if isinstance(raw, list) else raw
        out.append(
            {
                "name": stem,
                "title": data.get("name", stem),
                "format": data.get("format", "brw"),
                "description": data.get("description", ""),
                "profile": data.get("profile", "cherry-gmk"),
                "key_count": len(data.get("keys", [])),
                "rows": data.get("rows"),
                "total_width_u": data.get("total_width_u"),
                "path": str(p),
            }
        )
    return out


def load_layout(name_or_path: str) -> dict[str, Any]:
    cand = Path(name_or_path)
    src: Any
    if cand.is_file():
        src = cand.resolve()
        stem = src.stem
    else:
        src = None
        for d in reversed(_layout_sources()):
            p = d.joinpath(f"{name_or_path}.json")
            if p.is_file():
                src = p
                break
        if src is None:
            avail = [x["name"] for x in list_layouts()]
            raise FileNotFoundError(
                f"Keycap layout '{name_or_path}' not found. Available presets: {', '.join(avail)}"
            )
        stem = name_or_path
    raw = json.loads(src.read_text(encoding="utf-8-sig"))
    if isinstance(raw, list):
        return parse_kle_json(raw, fallback_name=stem)
    if isinstance(raw, dict) and "keys" in raw:
        return raw
    raise ValueError(f"Unsupported keycap layout JSON format in {src}")


def load_colorways() -> dict[str, dict[str, Any]]:
    merged: dict[str, dict[str, Any]] = {}
    sources: list[Any] = [_builtin_data_traversable(), *_fs_overlay_roots()]
    for base in sources:
        p = base.joinpath("colorways.json")
        if p.is_file():
            data = json.loads(p.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                merged.update(data)
    return merged


def list_presets() -> dict[str, Any]:
    cws = load_colorways()
    return {
        "default_hover_mm": DEFAULT_HOVER_MM,
        "hover_basis": 'Cherry MX official datasheet (Cylindrical Type 8mm): 0.43" (10.92mm) - 0.197" (5.00mm plate top) = 5.92mm',
        "homing_options": ["scoop", "bar", "none"],
        "mod_style_options": ["icon_text", "icon", "text"],
        "layouts": list_layouts(),
        "colorways": [
            {
                "name": k,
                "title": v.get("name", k),
                "description": v.get("description", ""),
                "surface": v.get("surface", "gmk_abs"),
                "colors": v.get("colors", {}),
                "reference": v.get("reference"),
            }
            for k, v in cws.items()
        ],
        "cache_dir": str(get_cache_dir()),
        "data_dir": str(get_data_dir()),
    }


def _ensure_stp_cached(rel_path: str, auto_download: bool = True) -> Path:
    dest = get_cache_dir() / rel_path
    if dest.is_file() and dest.stat().st_size > 0:
        return dest
    if not auto_download:
        raise FileNotFoundError(f"Keycap STEP asset missing in cache: {dest}")
    dest.parent.mkdir(parents=True, exist_ok=True)
    url = HINEYBUSH_RAW_BASE + urllib.parse.quote(rel_path)
    req = urllib.request.Request(url, headers={"User-Agent": "brw-keycaps/0.1"})
    with urllib.request.urlopen(req, timeout=25) as resp:
        dest.write_bytes(resp.read())
    return dest


# ---------------------------------------------------------------------------
# Plate 14x14 Cutout Detector
# ---------------------------------------------------------------------------


def detect_plate_geometry(plate_glb_path: Path) -> dict[str, Any]:
    """Detect plate top Z, thickness, 14x14 switch cutouts, row Y centers, and key pitch (mm)."""
    scene = trimesh.load(str(plate_glb_path), force="scene")
    mesh = scene.to_mesh()
    verts_mm = mesh.vertices * 1000.0
    faces = mesh.faces

    z_top = float(verts_mm[:, 2].max())
    z_bot = float(verts_mm[:, 2].min())
    thickness = z_top - z_bot

    top_mask = np.all(np.abs(verts_mm[faces, 2] - z_top) < 0.05, axis=1)
    top_faces = faces[top_mask]
    if len(top_faces) == 0:
        raise RuntimeError(f"Could not find flat top face on plate mesh: {plate_glb_path}")

    edge_counts: dict[tuple[int, int], int] = defaultdict(int)
    for tri in top_faces:
        for i in range(3):
            a, b = int(tri[i]), int(tri[(i + 1) % 3])
            edge_counts[(a, b) if a < b else (b, a)] += 1

    def _qpt(v: np.ndarray) -> tuple[float, float]:
        return (round(float(v[0]), 3), round(float(v[1]), 3))

    adj: dict[tuple[float, float], set[tuple[float, float]]] = defaultdict(set)
    for (a, b), cnt in edge_counts.items():
        if cnt == 1:
            pa, pb = _qpt(verts_mm[a]), _qpt(verts_mm[b])
            if pa != pb:
                adj[pa].add(pb)
                adj[pb].add(pa)

    visited: set[tuple[float, float]] = set()
    cutouts_14x14: list[dict[str, float]] = []
    other_slots: list[dict[str, float]] = []

    for node in adj:
        if node in visited:
            continue
        comp: list[tuple[float, float]] = []
        stack = [node]
        visited.add(node)
        while stack:
            cur = stack.pop()
            comp.append(cur)
            for nxt in adj[cur]:
                if nxt not in visited:
                    visited.add(nxt)
                    stack.append(nxt)
        arr = np.array(comp)
        mn = arr.min(axis=0)
        mx = arr.max(axis=0)
        w = float(mx[0] - mn[0])
        h = float(mx[1] - mn[1])
        cx = float((mn[0] + mx[0]) * 0.5)
        cy = float((mn[1] + mx[1]) * 0.5)

        if w > 200.0 or h > 60.0:
            continue
        if 13.5 <= w <= 14.5 and 13.5 <= h <= 14.5:
            cutouts_14x14.append({"cx": cx, "cy": cy, "w": w, "h": h})
        elif h >= 10.0 and w >= 14.0:
            other_slots.append({"cx": cx, "cy": cy, "w": w, "h": h})

    if not cutouts_14x14:
        raise RuntimeError(f"No 14x14 switch cutouts found on plate: {plate_glb_path}")

    row_clusters: list[list[dict[str, float]]] = []
    for c in sorted(cutouts_14x14, key=lambda d: -d["cy"]):
        placed = False
        for cluster in row_clusters:
            mean_y = sum(item["cy"] for item in cluster) / len(cluster)
            if abs(c["cy"] - mean_y) < 3.0:
                cluster.append(c)
                placed = True
                break
        if not placed:
            row_clusters.append([c])

    row_y_mm: list[float] = []
    row_cutouts: list[list[float]] = []
    x_diffs: list[float] = []
    for cluster in row_clusters:
        cluster.sort(key=lambda d: d["cx"])
        my = sum(item["cy"] for item in cluster) / len(cluster)
        xs = [item["cx"] for item in cluster]
        row_y_mm.append(round(my, 4))
        row_cutouts.append(xs)
        for i in range(len(xs) - 1):
            diff = xs[i + 1] - xs[i]
            if 18.0 <= diff <= 20.0:
                x_diffs.append(diff)

    y_diffs = [row_y_mm[i] - row_y_mm[i + 1] for i in range(len(row_y_mm) - 1)]
    pitch_y_mm = float(np.median(y_diffs)) if y_diffs else 19.05
    pitch_x_mm = float(np.median(x_diffs)) if x_diffs else pitch_y_mm

    origin_x_center_mm = row_cutouts[0][0]
    origin_x_left_u0_mm = origin_x_center_mm - 0.5 * pitch_x_mm

    return {
        "plate_path": str(plate_glb_path),
        "plate_top_z_mm": round(z_top, 4),
        "plate_bottom_z_mm": round(z_bot, 4),
        "plate_thickness_mm": round(thickness, 4),
        "cutout_14x14_count": len(cutouts_14x14),
        "row_count": len(row_y_mm),
        "row_y_mm": row_y_mm,
        "row_cutout_xs_mm": [[round(x, 4) for x in xs] for xs in row_cutouts],
        "other_slots": other_slots,
        "pitch_x_mm": round(pitch_x_mm, 4),
        "pitch_y_mm": round(pitch_y_mm, 4),
        "origin_x_left_u0_mm": round(origin_x_left_u0_mm, 4),
    }


# ---------------------------------------------------------------------------
# Keycap 3-Slot (Top / Side / Legend) Classification via brw.tessellate_batch()
# ---------------------------------------------------------------------------


def _split_mesh_components(mesh: trimesh.Trimesh) -> list[trimesh.Trimesh]:
    v = mesh.vertices
    f = mesh.faces
    n = len(v)
    if n == 0 or len(f) == 0:
        return []
    parent = list(range(n))

    def find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def union(a: int, b: int) -> None:
        ra, rb = find(a), find(b)
        if ra != rb:
            parent[ra] = rb

    qmap: dict[tuple[float, float, float], int] = {}
    for i, pt in enumerate(v):
        k = (round(float(pt[0]), 6), round(float(pt[1]), 6), round(float(pt[2]), 6))
        if k in qmap:
            union(i, qmap[k])
        else:
            qmap[k] = i
    for tri in f:
        union(int(tri[0]), int(tri[1]))
        union(int(tri[1]), int(tri[2]))

    groups: dict[int, list[int]] = defaultdict(list)
    for fi, tri in enumerate(f):
        groups[find(int(tri[0]))].append(fi)

    if len(groups) <= 1:
        return [mesh]

    out: list[trimesh.Trimesh] = []
    for fis in groups.values():
        sub = mesh.submesh([fis], append=True)
        if isinstance(sub, trimesh.Trimesh) and len(sub.faces) > 0:
            out.append(sub)
    return out


def _get_geom_rgb(geom: trimesh.Trimesh) -> tuple[int, int, int] | None:
    vis = getattr(geom, "visual", None)
    mat = getattr(vis, "material", None) if vis is not None else None
    col = getattr(mat, "baseColorFactor", None) if mat is not None else None
    if col is None:
        return None
    return (int(col[0]), int(col[1]), int(col[2]))


def _classify_color_scene(
    sc: trimesh.Scene, has_legend: bool
) -> tuple[dict[str, list[trimesh.Trimesh]] | None, dict[str, float]]:
    """Classify a merged/colored GLB scene into top/side/legend. Returns (None, bounds) if per-face pass is needed."""
    all_bounds = sc.bounds * 1000.0
    bmin_mm = all_bounds[0]
    bmax_mm = all_bounds[1]
    width_mm = float(bmax_mm[0] - bmin_mm[0])
    height_mm = float(bmax_mm[1] - bmin_mm[1])
    depth_mm = float(bmax_mm[2] - bmin_mm[2])
    bounds_info = {
        "x_min": float(bmin_mm[0]), "x_max": float(bmax_mm[0]),
        "y_min": float(bmin_mm[1]), "y_max": float(bmax_mm[1]),
        "z_min": float(bmin_mm[2]), "z_max": float(bmax_mm[2]),
        "width_mm": width_mm, "height_mm": height_mm, "depth_mm": depth_mm,
    }

    buckets: dict[str, list[trimesh.Trimesh]] = {"top": [], "side": [], "legend": []}

    if not has_legend:
        for g in sc.geometry.values():
            rgb = _get_geom_rgb(g)
            vmin_y = float(g.vertices[:, 1].min() * 1000.0)
            if rgb == (255, 255, 255) and vmin_y > 3.5:
                buckets["top"].append(g.copy())
            else:
                buckets["side"].append(g.copy())
        if not buckets["top"] and buckets["side"]:
            buckets["top"] = buckets["side"]
            buckets["side"] = []
        return buckets, bounds_info

    geoms_meta = []
    for g in sc.geometry.values():
        v_mm = g.vertices * 1000.0
        mn = v_mm.min(axis=0)
        mx = v_mm.max(axis=0)
        rgb = _get_geom_rgb(g)
        geoms_meta.append((g, rgb, mn, mx))

    has_clean_side = any(mn[1] < 0.25 for _, _, mn, _ in geoms_meta)
    has_clean_top = any(rgb == (255, 255, 255) and mn[1] > 4.0 for _, rgb, mn, _ in geoms_meta)
    has_clean_legend = any(rgb != (255, 255, 255) and mn[1] > 4.0 for _, rgb, mn, _ in geoms_meta)

    if has_clean_side and has_clean_top and has_clean_legend:
        for g, rgb, mn, _mx in geoms_meta:
            if mn[1] < 0.25:
                buckets["side"].append(g.copy())
            elif rgb == (255, 255, 255):
                buckets["top"].append(g.copy())
            else:
                buckets["legend"].append(g.copy())
        return buckets, bounds_info

    if has_clean_side and has_clean_legend and not has_clean_top:
        for g, _rgb, mn, mx in geoms_meta:
            if mn[1] > 4.5 and (mx[0] - mn[0]) < width_mm * 0.7:
                buckets["legend"].append(g.copy())
            else:
                buckets["side"].append(g.copy())
        return buckets, bounds_info

    if has_clean_side and has_clean_top and not has_clean_legend:
        for g, rgb, mn, _mx in geoms_meta:
            if rgb == (255, 255, 255) and mn[1] > 4.0:
                buckets["top"].append(g.copy())
            else:
                for comp in _split_mesh_components(g):
                    cv = comp.vertices * 1000.0
                    cmn, cmx = cv.min(axis=0), cv.max(axis=0)
                    if cmn[1] > 4.5 and (cmx[0] - cmn[0]) < width_mm * 0.75:
                        buckets["legend"].append(comp.copy())
                    else:
                        buckets["side"].append(comp.copy())
        if buckets["legend"]:
            return buckets, bounds_info

    return None, bounds_info


def _classify_brep_faces_scene(
    sc_faces: trimesh.Scene, bounds_info: dict[str, float]
) -> dict[str, list[trimesh.Trimesh]]:
    """Special case 3: classify unmerged B-Rep faces into top / side / legend when STEP colors match."""
    bmin_mm = np.array([bounds_info["x_min"], bounds_info["y_min"], bounds_info["z_min"]])
    bmax_mm = np.array([bounds_info["x_max"], bounds_info["y_max"], bounds_info["z_max"]])
    width_mm = bounds_info["width_mm"]
    height_mm = bounds_info["height_mm"]

    buckets: dict[str, list[trimesh.Trimesh]] = {"top": [], "side": [], "legend": []}
    cand_legends: list[tuple[trimesh.Trimesh, np.ndarray, np.ndarray]] = []
    other_faces: list[tuple[trimesh.Trimesh, np.ndarray, np.ndarray]] = []

    for g in sc_faces.geometry.values():
        v_mm = g.vertices * 1000.0
        mn = v_mm.min(axis=0)
        mx = v_mm.max(axis=0)
        ext = mx - mn
        mean_ny = float(g.face_normals[:, 1].mean()) if len(g.faces) > 0 else 0.0
        is_inset = (
            mn[0] > bmin_mm[0] + 3.4
            and mx[0] < bmax_mm[0] - 3.4
            and mn[2] > bmin_mm[2] + 0.8
            and mx[2] < bmax_mm[2] - 4.2
        )
        is_legend_like = (
            mean_ny > 0.3
            and mn[1] > max(5.2, height_mm * 0.65)
            and is_inset
            and ext[0] < min(26.0, width_mm * 0.7)
            and ext[2] < 7.5
            and ext[1] < 1.5
        )
        if is_legend_like:
            cand_legends.append((g, mn, mx))
        else:
            other_faces.append((g, mn, mx))

    for i, (g, mn, mx) in enumerate(cand_legends):
        contained = False
        for j, (_g2, mn2, mx2) in enumerate(cand_legends):
            if i == j:
                continue
            if (
                mn[0] >= mn2[0] - 0.05
                and mx[0] <= mx2[0] + 0.05
                and mn[2] >= mn2[2] - 0.05
                and mx[2] <= mx2[2] + 0.05
                and ((mx[0] - mn[0]) * (mx[2] - mn[2]))
                < ((mx2[0] - mn2[0]) * (mx2[2] - mn2[2])) * 0.6
            ):
                contained = True
                break
        if contained:
            buckets["top"].append(g.copy())
        else:
            buckets["legend"].append(g.copy())

    for g, mn, _mx in other_faces:
        if mn[1] > max(4.5, height_mm * 0.55):
            buckets["top"].append(g.copy())
        else:
            buckets["side"].append(g.copy())

    return buckets


def _batch_extract_keycap_buckets(
    unique_specs: list[tuple[str, bool, Path]],
    tol_linear: float,
    tol_angular: float,
) -> dict[tuple[str, bool], tuple[dict[str, list[trimesh.Trimesh]], dict[str, float]]]:
    """Tessellate all unique keycaps using at most 2 `brw.tessellate_batch()` calls (fast + isolated!)."""
    parsed: dict[tuple[str, bool], tuple[dict[str, list[trimesh.Trimesh]], dict[str, float]]] = {}
    if not unique_specs:
        return parsed

    with tempfile.TemporaryDirectory(prefix="brw-kc-batch-") as tmpdir:
        tmp = Path(tmpdir)
        # Pass 1: all unique keycaps in ONE isolated brw.tessellate_batch() worker
        pass1_items = [
            {
                "input_path": str(stp_path),
                "output_glb": str(tmp / f"p1_{idx:03d}.glb"),
                "tol_linear": tol_linear,
                "tol_angular": tol_angular,
                "split_solids": False,
                "merge_primitives": True,
                "include_materials": True,
            }
            for idx, (_rel, _has_leg, stp_path) in enumerate(unique_specs)
        ]
        brw.tessellate_batch(pass1_items)

        needs_pass2: list[tuple[int, str, bool, Path, dict[str, float]]] = []
        for idx, (stp_rel, has_legend, stp_path) in enumerate(unique_specs):
            sc = trimesh.load(str(tmp / f"p1_{idx:03d}.glb"), force="scene")
            buckets, binfo = _classify_color_scene(sc, has_legend=has_legend)
            if buckets is not None:
                parsed[(stp_rel, has_legend)] = (buckets, binfo)
            else:
                needs_pass2.append((idx, stp_rel, has_legend, stp_path, binfo))

        # Pass 2: only keys needing B-Rep face separation (typically 1-2 keys like Enter)
        if needs_pass2:
            pass2_items = [
                {
                    "input_path": str(stp_path),
                    "output_glb": str(tmp / f"p2_{idx:03d}.glb"),
                    "tol_linear": tol_linear,
                    "tol_angular": tol_angular,
                    "split_solids": False,
                    "merge_primitives": False,
                    "include_materials": False,
                }
                for idx, _rel, _has_leg, stp_path, _binfo in needs_pass2
            ]
            brw.tessellate_batch(pass2_items)
            for idx, stp_rel, has_legend, _stp_path, binfo in needs_pass2:
                sc_faces = trimesh.load(str(tmp / f"p2_{idx:03d}.glb"), force="scene")
                buckets = _classify_brep_faces_scene(sc_faces, binfo)
                parsed[(stp_rel, has_legend)] = (buckets, binfo)

    return parsed


def _transform_cap_to_board(
    mesh: trimesh.Trimesh,
    bounds_info: dict[str, float],
    target_cx_mm: float,
    target_cy_mm: float,
    target_bottom_z_mm: float,
    align_left_x_mm: float | None = None,
) -> trimesh.Trimesh:
    m = mesh.copy()
    v = m.vertices.copy()

    if align_left_x_mm is not None:
        x_shift_m = (align_left_x_mm - bounds_info["x_min"]) * 0.001
    else:
        cap_cx_mm = 0.5 * (bounds_info["x_min"] + bounds_info["x_max"])
        x_shift_m = (target_cx_mm - cap_cx_mm) * 0.001

    cap_cz_mm = 0.5 * (bounds_info["z_min"] + bounds_info["z_max"])
    y_shift_m = (target_cy_mm + cap_cz_mm) * 0.001
    z_shift_m = (target_bottom_z_mm - bounds_info["y_min"]) * 0.001

    new_v = np.empty_like(v)
    new_v[:, 0] = v[:, 0] + x_shift_m
    new_v[:, 1] = -v[:, 2] + y_shift_m
    new_v[:, 2] = v[:, 1] + z_shift_m
    m.vertices = new_v
    return m


def _resolve_key_stp(key_spec: dict[str, Any], mod_style: str, homing: str) -> tuple[str, bool]:
    if key_spec.get("stp"):
        if mod_style == "icon" and key_spec.get("stp_icon"):
            return str(key_spec["stp_icon"]), True
        if mod_style == "text" and key_spec.get("stp_text"):
            return str(key_spec["stp_text"]), True
        stp = str(key_spec["stp"])
        return stp, ("legended" in stp.lower())

    return resolve_hineybush_stp(
        norm_label=str(key_spec.get("norm_label", "")),
        cherry_row=int(key_spec.get("cherry_row", 3)),
        w_u=float(key_spec.get("w_u", 1.0)),
        stepped=bool(key_spec.get("stepped", False)),
        homing_flag=bool(key_spec.get("homing", False)),
        mod_style=mod_style,
        homing=homing,
    )


def _resolve_key_xy(
    key_spec: dict[str, Any],
    plate_info: dict[str, Any],
) -> tuple[float, float, float | None]:
    row = int(key_spec["row"])
    x_u = float(key_spec["x_u"])
    w_u = float(key_spec["w_u"])

    pitch_x = float(plate_info["pitch_x_mm"])
    pitch_y = float(plate_info["pitch_y_mm"])
    row_ys = plate_info["row_y_mm"]
    origin_x0 = float(plate_info["origin_x_left_u0_mm"])

    if row < len(row_ys):
        cy = float(row_ys[row])
        row_xs = plate_info["row_cutout_xs_mm"][row]
    else:
        y_u = float(key_spec.get("y_u", row))
        cy = float(row_ys[0]) - y_u * pitch_y
        row_xs = []

    nominal_cx = origin_x0 + (x_u + 0.5 * w_u) * pitch_x

    if key_spec.get("align") == "left_edge":
        left_x = origin_x0 + x_u * pitch_x + 0.5 * (pitch_x - 18.0)
        return nominal_cx, cy, left_x

    if w_u >= 5.5:
        best_slot = None
        best_d = 999.0
        for s in plate_info.get("other_slots", []):
            if abs(s["cy"] - cy) < 4.0 and s["w"] > 60.0:
                d = abs(s["cx"] - nominal_cx)
                if d < best_d:
                    best_d = d
                    best_slot = s
        if best_slot is not None and best_d < 8.0:
            return float(best_slot["cx"]), cy, None

    snap_tol = 6.0 if key_spec.get("snap_cutout") else 2.5
    if row_xs:
        nearest_x = min(row_xs, key=lambda rx: abs(rx - nominal_cx))
        if abs(nearest_x - nominal_cx) <= snap_tol:
            return float(nearest_x), cy, None

    return nominal_cx, cy, None


def build_keycap_assembly_glb(
    plate_info: dict[str, Any],
    layout_name: str = DEFAULT_LAYOUT,
    output_glb: Path | None = None,
    hover_mm: float | None = None,
    mod_style: str = "icon_text",
    homing: str = DEFAULT_HOMING,
    use_kle_colors: bool = False,
    tessellation: str = "standard",
    auto_download: bool = True,
) -> dict[str, Any]:
    """Build a multi-part keycap assembly GLB aligned to the detected plate geometry using `brw.tessellate_batch()`."""
    ensure_brw_compatible()
    if output_glb is None:
        raise ValueError("output_glb path is required.")

    layout = load_layout(layout_name)
    z_hover = float(hover_mm if hover_mm is not None else layout.get("default_hover_mm", DEFAULT_HOVER_MM))
    target_bottom_z_mm = float(plate_info["plate_top_z_mm"]) + z_hover

    tess = brw.TESSELLATION_PRESETS.get(tessellation, brw.TESSELLATION_PRESETS["standard"])
    tol_lin = max(0.03, float(tess["tol_linear"]))
    tol_ang = float(tess["tol_angular"])

    # Pre-resolve all keys and collect unique STEP files for single-worker batch tessellation
    resolved_keys: list[tuple[dict[str, Any], str, bool]] = []
    unique_map: dict[tuple[str, bool], Path] = {}
    unmapped_legends: list[dict[str, Any]] = []

    for key_spec in layout.get("keys", []):
        role = str(key_spec.get("role", "alpha"))
        stp_rel, matched_legend = _resolve_key_stp(key_spec, mod_style=mod_style, homing=homing)
        if not matched_legend and str(key_spec.get("norm_label", "")).strip():
            unmapped_legends.append(
                {
                    "label": key_spec.get("label"),
                    "row": key_spec.get("row"),
                    "w_u": key_spec.get("w_u"),
                    "fallback_stp": stp_rel,
                }
            )
        stp_path = _ensure_stp_cached(stp_rel, auto_download=auto_download)
        has_legend = matched_legend and (role != "space") and ("legended" in stp_rel.lower())
        resolved_keys.append((key_spec, stp_rel, has_legend))
        unique_map[(stp_rel, has_legend)] = stp_path

    unique_specs = [(rel, has_leg, path) for (rel, has_leg), path in unique_map.items()]
    parsed_cache = _batch_extract_keycap_buckets(unique_specs, tol_linear=tol_lin, tol_angular=tol_ang)

    grouped_meshes: dict[str, list[trimesh.Trimesh]] = defaultdict(list)
    kle_palette: dict[tuple[str, str], str] = {}
    placed_keys: list[dict[str, Any]] = []

    for key_spec, stp_rel, has_legend in resolved_keys:
        role = str(key_spec.get("role", "alpha"))
        buckets, binfo = parsed_cache[(stp_rel, has_legend)]
        cx, cy, align_left_x = _resolve_key_xy(key_spec, plate_info)

        if use_kle_colors:
            kc = str(key_spec.get("kle_color") or "#D8D2C3").upper()
            kt = str(key_spec.get("kle_text_color") or "#171718").upper()
            pair = (kc, kt)
            if pair not in kle_palette:
                kle_palette[pair] = f"kle{len(kle_palette)}"
            group_tag = kle_palette[pair]
        else:
            group_tag = role

        for surface_kind in ("top", "side", "legend"):
            meshes = buckets.get(surface_kind) or []
            if not meshes:
                continue
            part_name = f"kc_{group_tag}_{surface_kind}"
            for m in meshes:
                grouped_meshes[part_name].append(
                    _transform_cap_to_board(
                        m,
                        bounds_info=binfo,
                        target_cx_mm=cx,
                        target_cy_mm=cy,
                        target_bottom_z_mm=target_bottom_z_mm,
                        align_left_x_mm=align_left_x,
                    )
                )

        placed_keys.append(
            {
                "label": key_spec.get("label"),
                "row": key_spec.get("row"),
                "role": role,
                "cx_mm": round(cx, 3),
                "cy_mm": round(cy, 3),
                "bottom_z_mm": round(target_bottom_z_mm, 3),
                "stp": stp_rel,
            }
        )

    out_scene = trimesh.Scene()
    part_summaries: dict[str, dict[str, int]] = {}
    for part_name in sorted(grouped_meshes):
        parts_list = grouped_meshes[part_name]
        if not parts_list:
            continue
        merged = trimesh.util.concatenate(parts_list)
        merged.visual = trimesh.visual.TextureVisuals()
        out_scene.add_geometry(merged, node_name=part_name, geom_name=part_name)
        part_summaries[part_name] = {
            "vertices": int(len(merged.vertices)),
            "faces": int(len(merged.faces)),
        }

    output_glb.parent.mkdir(parents=True, exist_ok=True)
    out_scene.export(str(output_glb))

    return {
        "layout": layout.get("name", layout_name),
        "layout_format": layout.get("format", "brw"),
        "mod_style": mod_style,
        "homing": homing,
        "hover_mm": z_hover,
        "keycap_bottom_z_mm": round(target_bottom_z_mm, 4),
        "key_count": len(placed_keys),
        "unique_stps_tessellated": len(unique_specs),
        "unmapped_legends": unmapped_legends,
        "kle_palette": [
            {"tag": tag, "key_color": pair[0], "legend_color": pair[1]}
            for pair, tag in kle_palette.items()
        ],
        "output_glb": str(output_glb),
        "size_bytes": output_glb.stat().st_size,
        "parts": part_summaries,
        "plate": {
            "plate_top_z_mm": plate_info["plate_top_z_mm"],
            "pitch_x_mm": plate_info["pitch_x_mm"],
            "pitch_y_mm": plate_info["pitch_y_mm"],
            "cutout_14x14_count": plate_info["cutout_14x14_count"],
        },
    }


def build_colorway_material_rules(
    colorway_name: str = DEFAULT_COLORWAY,
    prefix: str | None = None,
    kle_palette: list[dict[str, str]] | None = None,
    surface: str = "gmk_abs",
) -> list[dict[str, Any]]:
    pfx = f"{prefix.strip().rstrip('_')}_" if prefix else ""

    if colorway_name.lower() == "kle":
        if not kle_palette:
            raise ValueError("colorway='kle' requires KLE palette data from the layout build.")
        surf = SURFACE_PROFILES.get(surface, SURFACE_PROFILES["gmk_abs"])
        rules: list[dict[str, Any]] = []
        for item in kle_palette:
            tag = item["tag"]
            for kind, col_hex in (
                ("top", item["key_color"]),
                ("side", item["key_color"]),
                ("legend", item["legend_color"]),
            ):
                spec = dict(surf[kind])
                spec["base_color"] = hex_to_linear_rgb(col_hex)
                rules.append({"match": f"*{pfx}kc_{tag}_{kind}*", "material": spec})
        return rules

    colorways = load_colorways()
    if colorway_name not in colorways:
        raise KeyError(
            f"Unknown keycap colorway '{colorway_name}'. Available: {', '.join(sorted(colorways))} (or 'kle')"
        )
    cw = colorways[colorway_name]
    colors = cw["colors"]
    surf_name = str(cw.get("surface", surface))
    surf = SURFACE_PROFILES.get(surf_name, SURFACE_PROFILES["gmk_abs"])

    def _rule(part: str, hex_col: str, kind: str) -> dict[str, Any]:
        spec = dict(surf[kind])
        spec["base_color"] = hex_to_linear_rgb(hex_col)
        return {"match": f"*{pfx}{part}*", "material": spec}

    return [
        _rule("kc_alpha_top", colors["alpha"], "top"),
        _rule("kc_alpha_side", colors["alpha"], "side"),
        _rule("kc_alpha_legend", colors["alpha_legend"], "legend"),
        _rule("kc_mod_top", colors["mod"], "top"),
        _rule("kc_mod_side", colors["mod"], "side"),
        _rule("kc_mod_legend", colors["mod_legend"], "legend"),
        _rule("kc_accent_top", colors.get("accent", colors["mod"]), "top"),
        _rule("kc_accent_side", colors.get("accent", colors["mod"]), "side"),
        _rule("kc_accent_legend", colors.get("accent_legend", colors["mod_legend"]), "legend"),
        _rule("kc_space_top", colors.get("space", colors["alpha"]), "top"),
        _rule("kc_space_side", colors.get("space", colors["alpha"]), "side"),
    ]


def _find_plate_mesh_from_run(run_info: dict[str, Any], plate_match: str | None = None) -> Path:
    """Find the plate mesh using ONLY public `brw.get_run()['parts']['parts']`."""
    parts = run_info.get("parts", {}).get("parts", [])
    if plate_match:
        for p in parts:
            if plate_match.lower() in str(p.get("name", "")).lower() and p.get("mesh_path"):
                return Path(p["mesh_path"])
    for p in parts:
        if "plate" in str(p.get("name", "")).lower() and p.get("mesh_path"):
            return Path(p["mesh_path"])
    for p in parts:
        mp = p.get("mesh_path")
        if mp:
            try:
                detect_plate_geometry(Path(mp))
                return Path(mp)
            except Exception:
                continue
    raise FileNotFoundError(
        f"Could not locate plate mesh in run '{run_info.get('run_name')}'. Pass --plate-match explicitly."
    )


def _meta_assembly_ids(run_info: dict[str, Any]) -> set[str]:
    """Return the set of active assembly IDs from `run_info['meta']['assemblies']`."""
    raw = (run_info.get("meta") or {}).get("assemblies")
    if isinstance(raw, dict):
        return {str(k) for k in raw}
    if isinstance(raw, list):
        return {str(item["id"]) for item in raw if isinstance(item, dict) and item.get("id")}
    return set()


def apply_keycaps_to_run(
    run_name: str,
    *,
    layout: str = DEFAULT_LAYOUT,
    colorway: str = DEFAULT_COLORWAY,
    hover_mm: float | None = None,
    mod_style: str = "icon_text",
    homing: str = DEFAULT_HOMING,
    plate_match: str | None = None,
    tessellation: str = "standard",
    assembly_id: str = "keycaps",
    overwrite: bool = True,
    auto_download: bool = True,
    workspace: str | Path | None = None,
) -> dict[str, Any]:
    """Detect plate cutouts via `brw.get_run`, build keycap GLB via `brw.tessellate_batch`, and merge via Tier-1 SDK."""
    ensure_brw_compatible()
    assembly_id = _validate_assembly_id(assembly_id)
    run_info = brw.get_run(run_name, workspace=workspace)
    recipe = run_info.get("recipe") or {}
    ext_kc = (recipe.get("extensions") or {}).get("keycaps")
    meta_asm_ids = _meta_assembly_ids(run_info)
    recipe_asms = recipe.get("assemblies") or {}
    if assembly_id in meta_asm_ids or assembly_id in recipe_asms:
        owned_id = str(ext_kc.get("assembly_id") or "keycaps") if isinstance(ext_kc, dict) else None
        if owned_id != assembly_id:
            raise ValueError(
                f"Assembly '{assembly_id}' already exists in run '{run_name}' and is not owned by brw-keycaps; "
                f"refusing to overwrite an unrelated assembly."
            )
    plate_glb = _find_plate_mesh_from_run(run_info, plate_match=plate_match)
    plate_info = detect_plate_geometry(plate_glb)

    generated_dir = Path(run_info["generated_dir"]).resolve()
    generated_dir.mkdir(parents=True, exist_ok=True)
    safe_slug = re.sub(r"[^A-Za-z0-9._-]+", "-", Path(layout).stem).strip("-._") or "layout"
    out_glb = (generated_dir / f"{assembly_id}_{safe_slug}.glb").resolve()
    if not out_glb.is_relative_to(generated_dir):
        raise ValueError(f"Generated output path escapes run generated_dir: {out_glb}")

    build_report = build_keycap_assembly_glb(
        plate_info=plate_info,
        layout_name=layout,
        output_glb=out_glb,
        hover_mm=hover_mm,
        mod_style=mod_style,
        homing=homing,
        use_kle_colors=(colorway.lower() == "kle"),
        tessellation=tessellation,
        auto_download=auto_download,
    )

    asm_result = brw.add_assembly(
        run_name=run_name,
        input_path=out_glb,
        assembly_id=assembly_id,
        prefix=None,
        tessellation=tessellation,
        offset_mm=[0.0, 0.0, 0.0],
        rotation_deg=[0.0, 0.0, 0.0],
        unit_scale="inherit",
        overwrite=overwrite,
        workspace=workspace,
    )

    kc_rules = build_colorway_material_rules(
        colorway_name=colorway,
        prefix=None,
        kle_palette=build_report.get("kle_palette"),
    )
    mat_result = brw.set_material_rules(
        run_name=run_name,
        rules=kc_rules,
        group=assembly_id,
        position="first",
        workspace=workspace,
    )

    ext_meta = {
        "assembly_id": assembly_id,
        "layout": build_report["layout"],
        "layout_format": build_report["layout_format"],
        "colorway": colorway,
        "mod_style": mod_style,
        "homing": homing,
        "hover_mm": build_report["hover_mm"],
        "plate_top_z_mm": plate_info["plate_top_z_mm"],
        "pitch_x_mm": plate_info["pitch_x_mm"],
        "pitch_y_mm": plate_info["pitch_y_mm"],
        "key_count": build_report["key_count"],
    }
    brw.set_extension_data(run_name, "keycaps", ext_meta, merge=True, workspace=workspace)

    return {
        "run_name": run_name,
        "assembly_id": assembly_id,
        "layout": build_report["layout"],
        "layout_format": build_report["layout_format"],
        "colorway": colorway,
        "mod_style": mod_style,
        "homing": homing,
        "hover_mm": build_report["hover_mm"],
        "key_count": build_report["key_count"],
        "unique_stps_tessellated": build_report["unique_stps_tessellated"],
        "unmapped_legends": build_report["unmapped_legends"],
        "plate": build_report["plate"],
        "keycap_parts": build_report["parts"],
        "assembly": asm_result["added_assembly"],
        "material_group_rules": mat_result["group_rule_count"],
        "recipe_path": run_info["recipe_path"],
    }


def _require_keycaps_assembly(
    run_name: str,
    assembly_id: str,
    *,
    workspace: str | Path | None = None,
) -> None:
    """Verify the target run has an active keycaps assembly matching `assembly_id` before mutating rules/visibility."""
    run_info = brw.get_run(run_name, workspace=workspace)
    recipe = run_info.get("recipe") or {}
    ext_kc = (recipe.get("extensions") or {}).get("keycaps")
    if not isinstance(ext_kc, dict):
        raise ValueError(
            f"Run '{run_name}' does not have keycaps applied yet; run `brw-keycaps apply {run_name}` first."
        )
    expected_id = str(ext_kc.get("assembly_id") or "keycaps")
    if assembly_id != expected_id:
        raise ValueError(
            f"Run '{run_name}' keycaps assembly is '{expected_id}', not '{assembly_id}'; refusing to mutate an unrelated group."
        )
    meta_asm_ids = _meta_assembly_ids(run_info)
    if assembly_id not in meta_asm_ids:
        raise ValueError(
            f"Keycaps assembly '{assembly_id}' is not present in run '{run_name}' (it may have been removed); "
            f"re-run `brw-keycaps apply {run_name}` first."
        )


def apply_colorway_to_run(
    run_name: str,
    colorway: str,
    *,
    assembly_id: str = "keycaps",
    workspace: str | Path | None = None,
) -> dict[str, Any]:
    """Swap keycap colorway without rebuilding geometry or touching user case material rules."""
    ensure_brw_compatible()
    assembly_id = _validate_assembly_id(assembly_id)
    _require_keycaps_assembly(run_name, assembly_id, workspace=workspace)
    kc_rules = build_colorway_material_rules(colorway_name=colorway, prefix=None)
    mat_result = brw.set_material_rules(
        run_name=run_name,
        rules=kc_rules,
        group=assembly_id,
        position="first",
        workspace=workspace,
    )
    brw.set_extension_data(run_name, "keycaps", {"colorway": colorway}, merge=True, workspace=workspace)
    return {
        "run_name": run_name,
        "colorway": colorway,
        "assembly_id": assembly_id,
        "updated_rules": mat_result["group_rule_count"],
        "total_rules": mat_result["total_rule_count"],
        "recipe_path": mat_result["recipe_path"],
    }


def set_keycaps_visibility(
    run_name: str,
    visible: bool,
    *,
    assembly_id: str = "keycaps",
    workspace: str | Path | None = None,
) -> dict[str, Any]:
    """Show or hide the keycap assembly in recipe.json for instant Case-Only vs Keycaps comparison."""
    ensure_brw_compatible()
    assembly_id = _validate_assembly_id(assembly_id)
    _require_keycaps_assembly(run_name, assembly_id, workspace=workspace)
    res = brw.update_recipe(
        run_name,
        {"assemblies": {assembly_id: {"visible": bool(visible)}}},
        workspace=workspace,
    )
    return {
        "run_name": run_name,
        "assembly_id": assembly_id,
        "visible": bool(visible),
        "recipe_path": res["recipe_path"],
    }
