# requirements/pdal-e2/

The per-user conda environment of the PDAL ground filter of case E2 (spec 017, FR-017-54, task T-017-105).

| File | What it is |
|---|---|
| `environment.yml` | the three requested packages: pdal 2.10.2, python 3.12, numpy (conda-forge only) |
| `pdal-e2.explicit.txt` | the solved set of 2026-12-01 for win-64: every package URL with its MD5 (`micromamba env export --explicit --md5`) |

Recreate it without administrator rights: download a micromamba release from `mamba-org/micromamba-releases`, then
`micromamba create -p <env folder> --file requirements/pdal-e2/pdal-e2.explicit.txt`. Point `PITSTUDIO_PDAL` at the
executable (`<env>/Library/bin/pdal.exe` on Windows, `<env>/bin/pdal` elsewhere) or at the environment folder; without it
`find_pdal` looks for `pdal` on PATH and then for `_venvs/pdal-e2` beside the data root.

Proof on the target runtime (ADR-0011): `pdal --version` reports 2.10.2, `pdal --drivers` lists `filters.outlier`,
`filters.smrf`, `readers.las` and `writers.las`, and `tests/pipeline/test_t_017_105_lidar_ground.py` and
`tests/pipeline/test_t_017_106_lidar_pair.py` pass against it in the studio environment.
Licences: PDAL BSD-3-Clause, GDAL MIT, PROJ MIT, micromamba BSD-3-Clause.
