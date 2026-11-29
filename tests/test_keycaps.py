"""Unit tests for brw-keycaps built on top of blender-render-workbench Tier-1 SDK."""

from __future__ import annotations

import os
import re
import subprocess
from importlib import resources
from pathlib import Path

import brw
import pytest
import trimesh

import brw_keycaps

REPO = Path(__file__).resolve().parent.parent


def _parse_frontmatter(text: str) -> dict[str, str]:
    import yaml

    lines = text.splitlines()
    assert len(lines) >= 3 and lines[0].strip() == "---"
    end = next(i for i in range(1, len(lines)) if lines[i].strip() == "---")
    block = "\n".join(lines[1:end])

    class _NoDupLoader(yaml.SafeLoader):
        pass

    def _construct_mapping(loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False) -> dict:
        seen: set[object] = set()
        for key_node, _ in node.value:
            key = loader.construct_object(key_node, deep=deep)
            assert key not in seen, f"Duplicate YAML frontmatter key: {key!r}"
            seen.add(key)
        return loader.construct_mapping(node, deep=deep)

    _NoDupLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_mapping)
    loaded = yaml.load(block, Loader=_NoDupLoader)
    assert isinstance(loaded, dict), "SKILL.md frontmatter must parse as a YAML mapping"
    return {str(k): str(v) for k, v in loaded.items()}


def _make_dummy_case_glb(path: Path) -> Path:
    sc = trimesh.Scene()
    sc.add_geometry(trimesh.creation.box(extents=[280.0, 105.0, 18.0]), node_name="Case_Top", geom_name="Case_Top")
    sc.export(str(path))
    return path


def test_kle_layout_and_presets() -> None:
    presets = brw_keycaps.list_presets()
    assert presets["default_hover_mm"] == 5.92
    assert any(lay["name"] == "60-wkl-ansi-stepped" for lay in presets["layouts"])
    assert any(cw["name"] == "classic-retro" for cw in presets["colorways"])

    layout = brw_keycaps.load_layout("60-wkl-ansi-stepped")
    assert layout["format"] == "kle"
    assert len(layout["keys"]) == 58

    # Verify Deep Dish & Homing Bar resolution for F/J
    stp_scoop, ok_s = brw_keycaps.resolve_hineybush_stp("f", 3, 1.0, homing="scoop")
    assert ok_s and "sculpted/F.stp" in stp_scoop
    stp_bar, ok_b = brw_keycaps.resolve_hineybush_stp("j", 3, 1.0, homing="bar")
    assert ok_b and "J_homing_bar.stp" in stp_bar


def test_colorway_swap_and_visibility_preserve_case_rules(tmp_path: Path) -> None:
    ws = tmp_path / "runs"
    glb = _make_dummy_case_glb(tmp_path / "case.glb")
    kc_glb = _make_dummy_case_glb(tmp_path / "kc.glb")
    brw.create_run(glb, name="kc-unit", workspace=ws)
    brw.add_assembly("kc-unit", kc_glb, assembly_id="keycaps", workspace=ws)
    brw.update_recipe(
        "kc-unit",
        {"materials": {"assignments": [{"match": "*", "material": "anodized_alu_silver_beadblast_matte"}]}},
        workspace=ws,
    )
    brw.set_extension_data("kc-unit", "keycaps", {"layout": "60-wkl-ansi-stepped", "hover_mm": 5.92}, workspace=ws)

    cw_res = brw_keycaps.apply_colorway_to_run("kc-unit", "wob", workspace=ws)
    assert cw_res["updated_rules"] == 11

    info = brw.get_run("kc-unit", workspace=ws)
    assignments = info["recipe"]["materials"]["assignments"]
    # Keycap rules must be placed FIRST ahead of catch-all `*`, while preserving `*`
    assert assignments[-1]["match"] == "*"
    assert all(r["group"] == "keycaps" for r in assignments[:-1])
    # Extension merge preserved layout & hover_mm
    assert info["recipe"]["extensions"]["keycaps"] == {
        "layout": "60-wkl-ansi-stepped",
        "hover_mm": 5.92,
        "colorway": "wob",
    }

    brw_keycaps.set_keycaps_visibility("kc-unit", False, workspace=ws)
    assert brw.get_run("kc-unit", workspace=ws)["recipe"]["assemblies"]["keycaps"]["visible"] is False
    brw_keycaps.set_keycaps_visibility("kc-unit", True, workspace=ws)
    assert brw.get_run("kc-unit", workspace=ws)["recipe"]["assemblies"]["keycaps"]["visible"] is True

    # After removing the keycaps assembly, colorway and visibility must refuse instead of mutating orphan entries
    brw.remove_assembly("kc-unit", "keycaps", workspace=ws)
    with pytest.raises(ValueError, match="not present in run"):
        brw_keycaps.apply_colorway_to_run("kc-unit", "bow", workspace=ws)
    with pytest.raises(ValueError, match="not present in run"):
        brw_keycaps.set_keycaps_visibility("kc-unit", False, workspace=ws)


def test_packaged_data_resources_available_inside_brw_keycaps_package() -> None:
    data_pkg = resources.files("brw_keycaps").joinpath("data")
    assert data_pkg.joinpath("colorways.json").is_file()
    assert data_pkg.joinpath("layouts", "60-wkl-ansi-stepped.json").is_file()
    assert not (REPO / "keycaps").exists(), "Presets must live inside src/brw_keycaps/data/ for wheel installs"


def test_brw_schema_version_compatibility_guard(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    brw_keycaps.ensure_brw_compatible()
    monkeypatch.setattr(brw, "SCHEMA_VERSION", 99)
    with pytest.raises(RuntimeError, match="Incompatible blender-render-workbench SCHEMA_VERSION"):
        brw_keycaps.ensure_brw_compatible()
    with pytest.raises(RuntimeError, match="Incompatible blender-render-workbench SCHEMA_VERSION"):
        brw_keycaps.build_keycap_assembly_glb({}, output_glb=tmp_path / "out.glb")


def test_assembly_id_validation_and_missing_keycaps_guard(tmp_path: Path) -> None:
    ws = tmp_path / "runs"
    glb = _make_dummy_case_glb(tmp_path / "case.glb")
    pcb_glb = _make_dummy_case_glb(tmp_path / "pcb.glb")
    brw.create_run(glb, name="no-kc", workspace=ws)
    brw.add_assembly("no-kc", pcb_glb, assembly_id="pcb", workspace=ws)

    # Reject path traversal, trailing dot/newline, reserved names, and 'primary' before touching files or recipe
    for bad_id in ("../escape", "a/b", "a\\b", "con", "aux.txt", "", "keycaps.", "keycaps\n", "primary"):
        with pytest.raises(ValueError, match="Invalid assembly_id"):
            brw_keycaps.apply_keycaps_to_run("no-kc", assembly_id=bad_id, workspace=ws)
        with pytest.raises(ValueError, match="Invalid assembly_id"):
            brw_keycaps.apply_colorway_to_run("no-kc", "wob", assembly_id=bad_id, workspace=ws)
        with pytest.raises(ValueError, match="Invalid assembly_id"):
            brw_keycaps.set_keycaps_visibility("no-kc", False, assembly_id=bad_id, workspace=ws)

    # Refuse overwriting an existing unrelated assembly (e.g. 'pcb') via apply --assembly-id
    with pytest.raises(ValueError, match="not owned by brw-keycaps"):
        brw_keycaps.apply_keycaps_to_run("no-kc", assembly_id="pcb", workspace=ws)

    # Reject mutating colorway/visibility before keycaps exist on run
    with pytest.raises(ValueError, match="does not have keycaps applied yet"):
        brw_keycaps.apply_colorway_to_run("no-kc", "wob", workspace=ws)
    with pytest.raises(ValueError, match="does not have keycaps applied yet"):
        brw_keycaps.set_keycaps_visibility("no-kc", False, workspace=ws)

    # Reject mutating an unrelated assembly_id once keycaps exist
    brw.set_extension_data("no-kc", "keycaps", {"assembly_id": "keycaps"}, workspace=ws)
    with pytest.raises(ValueError, match="unrelated group"):
        brw_keycaps.apply_colorway_to_run("no-kc", "wob", assembly_id="pcb", workspace=ws)
    with pytest.raises(ValueError, match="unrelated group"):
        brw_keycaps.set_keycaps_visibility("no-kc", False, assembly_id="pcb", workspace=ws)


def test_skill_contract_legal_files_and_public_hygiene() -> None:
    skill_dir = REPO / "skills" / "brw-keycaps"
    skill_md = skill_dir / "SKILL.md"
    assert skill_md.is_file()
    assert not (skill_dir / "scripts").exists()
    assert (REPO / "LICENSE").is_file()
    assert (REPO / "THIRD_PARTY_NOTICES.md").is_file()
    retired_pdf = "cherry_mx_" + "datasheet.pdf"
    retired_patch = "pre_removal_" + "brw.patch"
    assert not (REPO / "docs" / retired_pdf).exists()
    assert not (REPO / retired_patch).exists()

    text = skill_md.read_text(encoding="utf-8")
    lines = text.splitlines()
    assert len(lines) <= 100
    fm = _parse_frontmatter(text)
    assert fm.get("name") == "brw-keycaps"
    assert fm.get("description")
    assert "when_to_use" not in fm
    assert "Do not use" in fm["description"]
    assert not re.search(r"\{\{[A-Z_]+\}\}", text)
    assert not re.search(r"(?<![A-Za-z0-9_])[A-Za-z]:[\\/]", text)
    assert not re.search(r"\\\\[A-Za-z0-9_.-]+\\", text)

    pat = re.compile(
        r"([A-Za-z]:[\\/]Users[\\/](?!<|user|runner|example|your)[A-Za-z0-9._-]+"
        r"|@[A-Za-z0-9.-]*(?:gmail|naver|daum|hanmail)\.com"
        r"|gh[po]_[A-Za-z0-9]{20,}"
        r"|-----BEGIN [A-Z ]*PRIVATE KEY-----"
        + "|"
        + re.escape(retired_pdf)
        + "|"
        + re.escape(retired_patch)
        + ")",
        re.IGNORECASE,
    )
    local_deny = os.environ.get("LOCAL_PRIVACY_DENY_REGEX", "").strip()
    local_pat = re.compile(local_deny, re.IGNORECASE) if local_deny else None
    files = subprocess.check_output(["git", "ls-files"], cwd=REPO, text=True).splitlines()
    hits: list[str] = []
    for rel in files:
        p = REPO / rel
        if not p.is_file():
            continue
        try:
            content = p.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        for idx, line in enumerate(content.splitlines(), 1):
            if pat.search(line) or (local_pat is not None and local_pat.search(line)):
                # Redact line body so CI logs never echo matched secrets/PII
                hits.append(f"{rel}:{idx}")
    assert hits == [], "private or retired token detected at: " + ", ".join(hits)
