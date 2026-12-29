# HPC Level Survey Analyzer

A QGIS plugin for **Height of Plane of Collimation (HPC)** level surveys used in
drainage and highway-maintenance investigations. Book a survey by hand or import a
CSV field book, reduce it to reduced levels (RL), check the arithmetic, plot the
longitudinal profile, map the stations, and export the results.

- Version 1.3.2
- Requires QGIS 3.20 or newer
- Menu: **Vector > HPC Level Survey**
- Author: T Alwyn-Clark
- Contact: G7JRD@hotmail.com

## What it does

- Reduces a level book to instrument height (HPC) and reduced levels (RL).
- Runs the standard arithmetic check (Sigma BS minus Sigma FS) with an allowance
  that grows with the number of instrument setups.
- Flags **humps** and **sags** where a station sits above or below the level
  interpolated between its neighbours.
- Identifies drainage assets (gullies, culverts, catchpits and similar) and counts
  them in the summary.
- Plots the longitudinal profile and maps the survey stations.
- Exports a CSV field book, a GeoPackage and a PDF report.
- Ships with a worked sample survey (`SampleSurvey.csv`).

## Installation

1. In QGIS choose **Plugins > Manage and Install Plugins > Install from ZIP**.
2. Select `hpc_level_survey_plugin.zip` and confirm the installation.
3. Ensure **HPC Level Survey Analyzer** is ticked in the plugin list.
4. Open it from **Vector > HPC Level Survey > HPC Level Survey Analyzer**.

## The field book (CSV format)

One header row, then one row per station. Header names are matched case-blind, so
the accepted alternatives below all work.

| Field | Accepted header names | Notes |
| --- | --- | --- |
| Station | Station, Stn, ID, Point | Auto-named "Stn n" if blank |
| Chainage | Chainage, Chainage (m), CH, Dist, Distance | Metres; if blank, derived at 20 m intervals in row order |
| BS | BS, BS (m), Back Sight, Backsight | Backsight (m) |
| IS | IS, IS (m), Intermediate, Inter Sight | Intermediate sight (m) |
| FS | FS, FS (m), Fore Sight, Foresight | Foresight (m) |
| Feature | Feature, Feature / Drainage, Drainage, Gully, Culvert, Structure | Checked against the drainage keywords below |
| Easting / X | Easting, Easting / X, X, Lon, Longitude | If blank, derived from the map pick |
| Northing / Y | Northing, Northing / Y, Y, Lat, Latitude | If blank, derived from the map pick |
| Remarks | Remarks, Notes, Comment, Description | Free text |

`SampleSurvey.csv` is a worked example: 10 stations from benchmark TBM1, through
change point CP1, to closing benchmark TBM2.

### How to book the readings

- **Benchmark rows** are recognised from the station, feature or remarks text
  (BM, B.M., TBM, OBM, benchmark, bench mark). The first backsight establishes the
  plane of collimation from the benchmark RL you enter (default 100.000 m).
- **Change point** is a row booking both a BS and an FS: the plane of collimation
  moves to the new instrument height.
- An **intermediate sight** does not move the plane of collimation.
- A row booking **both FS and IS** raises a warning; the FS is used for the reduction.
- A row booking **BS only** (no FS or IS to reduce) is never reduced, its RL and HPC
  are left blank, its BS is excluded from the arithmetic check, and a warning names
  the station.
- An **FS that closes no setup** (no BS established it) raises a warning.
- An **FS booked on a benchmark row** is not used in the arithmetic check; a warning
  says so.
- Rows without chainage get 20 m spacing; rows without coordinates get geometry
  derived from the two-click map pick (start point plus bearing).
- Imports are limited to 50,000 rows.

## The arithmetic

For each station: `HPC = RL(previous) + BS`, and `RL = HPC - sight`. A foresight
closes the setup; an intermediate sight is taken on the current HPC.

The check compares two independent routes to the same answer:

```
diff_sight   = sum(BS) - sum(FS)
diff_rl      = RL(last) - RL(first)
misclosure   = abs(diff_sight - diff_rl)
tolerance    = max(0.002, 0.002 * sqrt(number of setups))
check passes = misclosure <= tolerance
```

The allowance grows with the number of instrument setups, as it does in the field:
a fixed 2 mm is only fair to a single-setup run. Any readings ignored by the
reduction are reported separately so the check is auditable.

**Humps and sags**: for each interior station the expected RL is the linear
interpolation between its neighbours. A deviation of `tol` (default 0.02 m) or more
above the expected level is flagged **Hump**; the same below is flagged **Sag**.
Stations are also coloured in the field-book table: Benchmark, Normal, Hump, Sag or
Not reduced.

## Arithmetic Self-Test

**Vector > HPC Level Survey > Arithmetic Self-Test** runs 21 regression checks over
the reduction. The cases encode the rules the levelling arithmetic must satisfy:

- ordinary intermediate sights reduce without complaint;
- a change point booked as IS+BS moves the plane of collimation without warning;
- a station that only holds a backsight is never reduced;
- a foresight that closes no setup is reported;
- the Sigma BS minus Sigma FS identity holds in every case.

Each check is an independent probe function, so new rules can be added as one line
each. The result is shown in a dialog (one-line verdict, full report in the details
section) and written to the QGIS message log under the **HPC Survey** tab; the log
level is raised to warning when any check fails.

### Running the self-test outside QGIS

`hpc_selftest.py` has no Qt or QGIS imports of its own. Hand it the reduction:

```python
from hpc_selftest import run_self_test, summary_line
from hpc_survey_dialog import compute_levels  # QGIS env, or plugin folder on sys.path

records, (passed, total) = run_self_test(compute_levels)
print(summary_line(records))
```

If the dialog module cannot be reached, `run_self_test()` raises an `ImportError`
naming the options (load it as part of the `hpc_level_survey` package, put the
plugin folder on `sys.path`, or pass the reduction in directly).

## Outputs

- **CSV** - a round trip of the field book. Cells are written through a guard that
  neutralises spreadsheet formula injection: text a spreadsheet could read as a
  formula (leading `=`, `+`, `-`, `@`, including behind whitespace or after a
  tab or carriage return) gets a leading apostrophe, numbers are written
  untouched. A timestamped backup CSV is also available.
- **GeoPackage** - survey stations and the survey line, styled on import.
- **PDF report** - summary, checks and the profile plot.

## Profile plotting and matplotlib

The profile graph uses matplotlib when the QGIS Python environment provides it
(detected at import). Without matplotlib the plugin still loads, imports, reduces
and checks a survey; only the graph is unavailable and the dialog says so.

## Files in this package

```
hpc_level_survey/
    __init__.py              plugin entry point (classFactory)
    metadata.txt             QGIS metadata and version history
    hpc_survey_plugin.py     menu, toolbar, self-test entry
    hpc_survey_dialog.py     UI, CSV/GeoPackage/PDF I/O, compute_levels reduction
    hpc_selftest.py          21-case arithmetic regression suite
    SampleSurvey.csv         worked example field book
    README.md                this file
```

The full version history is in the `changelog` field of `metadata.txt`, visible in
the Plugin Manager.

## Requirements

- QGIS 3.20 or newer.
- matplotlib (optional, for the profile graph).
