---
id: usgs-3dep-lpc-bingham-2006
kind: real
title: "USGS 3DEP legacy lidar point clouds of 2006, Salt Lake County, Utah: six LAZ tiles (UT_SALTLAKE_2X0M_2006 and UT_SALTLAKE_1X4M_2006) that cover the Bingham Canyon pit"
spdx: LicenseRef-USGov-PD
licence_class: public-domain
redistribution: redistributable
attribution: "U.S. Geological Survey, 3D Elevation Program (public domain)"
files_sha256:
  - d5687ad8f7ec8f0e31a20fadf67da3f9b1654eda2575423d542d805108f58a92
  - 9f65b821d1c5d6d665705a9ca308b81c66c39167f84ee2366c23bfbb0217470a
  - cf3c5a52518710231d51d926fa4199b7aa87805c8fb80f339dbd1783e8d597ed
  - eecbf0beb59a658d1c1b2553103acbb4bc14f2c0b82329e407d3741a7fa6c577
  - fb5833be2fd532c1b55c02de1233090cca76749ba63ba3fe577335bac990f53b
  - b1bb6ad4ca8bbc014f0c81028323ef0c3cb0a325969007c28de7489d1c710ad6
landing_url: "https://rockyweb.usgs.gov/vdelivery/Datasets/Staged/Elevation/LPC/Projects/legacy/"
citation: "U.S. Geological Survey, 3D Elevation Program, legacy lidar point cloud projects UT_SALTLAKE_2X0M_2006 (tiles 000054, 000055, 000065, 000066) and UT_SALTLAKE_1X4M_2006 (tiles 000025, 000026), LAZ. Retrieved from the USGS staged-products server, tile 000054 on 2026-11-24 and the other five on 2026-12-01."
---

# usgs-3dep-lpc-bingham-2006

## What and why

The older epoch of the survey-resolution E2 case (spec 017, FR-017-54, FR-017-55): airborne lidar of 2006 over the Bingham Canyon pit, differenced against the 3DEP 2018 lidar DEM (`usgs-3dep-bingham`) at 4 m. The six tiles are the ones that cover the scene A1 pit outline (x 401,116 to 403,721 m, y 4,485,465 to 4,487,706 m).

## Composition

| Tile | Project | Points | Extent x (m) | Extent y (m) | Bytes |
|---|---|---|---|---|---|
| `USGS_LPC_UT_SALTLAKE_2X0M_2006_000054.laz` | UT_SALTLAKE_2X0M_2006 | 2,001,665 | 400,000 to 402,000 | 4,484,000 to 4,486,000 | 4,780,830 |
| `USGS_LPC_UT_SALTLAKE_2X0M_2006_000055.laz` | UT_SALTLAKE_2X0M_2006 | 1,721,455 | 400,000 to 402,000 | 4,486,000 to 4,488,000 | 3,659,650 |
| `USGS_LPC_UT_SALTLAKE_2X0M_2006_000065.laz` | UT_SALTLAKE_2X0M_2006 | 1,488,424 | 402,000 to 403,521 | 4,484,000 to 4,486,000 | 2,918,454 |
| `USGS_LPC_UT_SALTLAKE_2X0M_2006_000066.laz` | UT_SALTLAKE_2X0M_2006 | 1,145,396 | 402,000 to 403,521 | 4,486,000 to 4,488,000 | 2,433,053 |
| `USGS_LPC_UT_SALTLAKE_1X4M_2006_000025.laz` | UT_SALTLAKE_1X4M_2006 | 1,568,643 | 403,491 to 404,000 | 4,484,000 to 4,486,000 | 2,537,183 |
| `USGS_LPC_UT_SALTLAKE_1X4M_2006_000026.laz` | UT_SALTLAKE_1X4M_2006 | 1,326,416 | 403,491 to 404,000 | 4,486,000 to 4,488,000 | 2,187,295 |

9,251,999 points in all, about 0.5 per m2 (16 km2). Every file is LAS 1.2, point format 0, scale 0.01 m, written by libLAS 1.7.0b2 and compressed with LASzip. Classification, return number, number of returns and intensity are zero for every point of every tile (read with `pdal info --stats`): the tiles carry no ground class. The header has no coordinate reference system record.

## Collection and provenance

Downloaded through `s00_download` (Python httpx, one request at a time, at least 60 s apart; the server answers HTTP 429 under load and the downloader backs off) from the USGS staged-products server: tile 000054 on 2026-11-24, the other five on 2026-12-01. Digests are in the registry. The 2X0M tiles end at x 403,521 m and the 1X4M tiles start at x 403,491 m: the run clips the 1X4M tiles at 403,521 m so the 30 m overlap is read once.

## Licence and attribution

Public domain, a work of the U.S. Government. SPDX `LicenseRef-USGov-PD`. Credit line: U.S. Geological Survey, 3D Elevation Program (public domain).

## Size checksums and access

18,516,465 bytes in six files; SHA-256 values in the front matter. Anonymous HTTPS, rate limited; never committed or re-hosted.

## Assumptions and limits

- Horizontal frame: UTM zone 12N metres (NAD83, EPSG:26912) is taken from the header extents (tile edges at multiples of 2,000 m) and checked by the stable-ground difference against the 2018 DEM; it is not a recorded value. UNVERIFIED: the project metadata of the two projects could not be read (the USGS server answered HTTP 429 to the metadata folder after a 30 minute wait and a retry). The Utah state lidar page states that most projects are UTM NAD83(2011) zone 12N metres NAVD88 with a geoid model that varies, and gives nothing for this project.
- Vertical datum: not recorded in the files and not confirmed from a project record (UNVERIFIED). The E2 run measures the vertical offset on stable ground against the 2018 DEM (NAVD88) and declares it as a constant transform with that source.
- Vertical accuracy: no reported RMSEz of the 2006 survey was found (UNVERIFIED); the bounds use the measured stable-ground sd.
- Acquisition dates within 2006 are not stated by the product text read.
- No return numbers: vegetation, buildings, trucks and dumps are separated from the ground by the ground filter alone.

## In PitStudio

`pitstudio_studio.survey.lidar_ground` classifies the ground with PDAL's Simple Morphological Filter (Pingel, Clarke and McBride 2013) and grids it at 4 m; `pitstudio_studio.survey.lidar_pair` differences it against the 2018 DEM (recipe `studio/recipes/cases/e2-lidar-2006.yaml`), labelled "measurement, not validation".
