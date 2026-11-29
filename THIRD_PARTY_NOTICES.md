# Third-Party Notices

`brw-keycaps` is licensed under the **MIT License** ([LICENSE](LICENSE)) and builds on top of the following open-source projects and references:

| Component | License | Notes |
|---|---|---|
| **blender-render-workbench (`brw`)** | MIT AND GPL-3.0-or-later AND CC0-1.0 | Tier-1 public Python SDK (`brw.*`); Blender `bpy` execution stays isolated in `brw` subprocesses |
| **hineybush/CherryMX** | MIT License | Keycap STEP geometry downloaded on demand from `https://github.com/hineybush/CherryMX` (`Copyright (c) 2017 Josh Hinnebusch`) |
| **trimesh** | MIT License | Mesh geometry & GLB assembly export |
| **NumPy** | BSD-3-Clause | Numerical transforms and cutout detection |
| **platformdirs** | MIT License | OS-standard cache and config directory resolution |

## Dimensional Reference

The default `--hover-mm 5.92` offset is derived from publicly documented Cherry MX cylindrical-keycap mechanical dimensions (`0.43"` keycap bottom skirt minus `0.197"` plate top surface = `5.92 mm`). Manufacturer datasheet PDFs are not redistributed in this repository.
