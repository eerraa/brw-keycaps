"""CLI entry point (`brw-keycaps`) built on top of blender-render-workbench Tier-1 SDK."""

from __future__ import annotations

import argparse
import json
import sys

from . import core


def _print_json(data: object) -> None:
    print(json.dumps(data, indent=2, ensure_ascii=False))


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="brw-keycaps",
        description="Mechanical keyboard keycap placement & GMK colorway CLI for blender-render-workbench",
    )
    parser.add_argument("--workspace", help="Optional brw runs directory override")
    sub = parser.add_subparsers(dest="cmd", required=True)

    sub.add_parser("presets", help="List available KLE layouts, GMK colorways, and hover/homing options")

    p_apply = sub.add_parser("apply", help="Detect plate 14x14 cutouts, generate keycaps GLB, and merge into run")
    p_apply.add_argument("run", help="Existing brw run name")
    p_apply.add_argument("--layout", default=core.DEFAULT_LAYOUT, help="Layout preset name or path to KLE JSON")
    p_apply.add_argument("--colorway", default=core.DEFAULT_COLORWAY, help="Colorway preset name or 'kle'")
    p_apply.add_argument(
        "--hover-mm",
        type=float,
        default=None,
        help=f"Keycap bottom skirt height above plate top in mm (default: {core.DEFAULT_HOVER_MM})",
    )
    p_apply.add_argument("--mod-style", choices=["icon_text", "icon", "text"], default="icon_text")
    p_apply.add_argument("--homing", choices=["scoop", "bar", "none"], default=core.DEFAULT_HOMING)
    p_apply.add_argument("--plate-match", help="Optional substring to select plate part name")
    p_apply.add_argument("--tessellation", choices=["draft", "standard", "fine"], default="standard")
    p_apply.add_argument("--assembly-id", default="keycaps", help="Assembly ID in brw run (default: keycaps)")
    p_apply.add_argument("--no-download", action="store_true", help="Fail instead of downloading missing STEP assets")

    p_cw = sub.add_parser("colorway", help="Swap keycap colorway without rebuilding geometry")
    p_cw.add_argument("run", help="Existing brw run name")
    p_cw.add_argument("colorway", help="Colorway preset name (e.g. classic-retro, wob, bow, dolch, 9009)")
    p_cw.add_argument("--assembly-id", default="keycaps")

    p_vis = sub.add_parser("visibility", help="Show or hide keycaps assembly (for Case-Only vs Keycaps shots)")
    p_vis.add_argument("run", help="Existing brw run name")
    grp = p_vis.add_mutually_exclusive_group(required=True)
    grp.add_argument("--show", dest="visible", action="store_true", help="Show keycaps assembly")
    grp.add_argument("--hide", dest="visible", action="store_false", help="Hide keycaps assembly (case-only)")
    p_vis.add_argument("--assembly-id", default="keycaps")

    return parser


def main(argv: list[str] | None = None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = _build_parser()
    args = parser.parse_args(argv)
    ws = args.workspace

    try:
        if args.cmd == "presets":
            _print_json(core.list_presets())
        elif args.cmd == "apply":
            _print_json(
                core.apply_keycaps_to_run(
                    args.run,
                    layout=args.layout,
                    colorway=args.colorway,
                    hover_mm=args.hover_mm,
                    mod_style=args.mod_style,
                    homing=args.homing,
                    plate_match=args.plate_match,
                    tessellation=args.tessellation,
                    assembly_id=args.assembly_id,
                    auto_download=not args.no_download,
                    workspace=ws,
                )
            )
        elif args.cmd == "colorway":
            _print_json(
                core.apply_colorway_to_run(
                    args.run,
                    args.colorway,
                    assembly_id=args.assembly_id,
                    workspace=ws,
                )
            )
        elif args.cmd == "visibility":
            _print_json(
                core.set_keycaps_visibility(
                    args.run,
                    args.visible,
                    assembly_id=args.assembly_id,
                    workspace=ws,
                )
            )
        return 0
    except Exception as exc:
        print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
