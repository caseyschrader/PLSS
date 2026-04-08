# Excalibur Workflow Toolbox

An ArcGIS Python Toolbox that automates processing of Excalibur land agreement data — converting Excel workbooks to CSVs, mapping tracts to PLSS geometries, and detecting spatial overlaps between lease types.

## Overview

This toolbox supports a gas company's land and right-of-way management workflows by taking an Excalibur Excel export and producing three categorized, spatially-referenced feature services plus an overlap analysis layer.

**Pipeline:**
```
Excel Workbook → CSVs → PLSS Geometry Matching → Feature Services → Overlap Analysis
```

## Files

| File | Description |
|------|-------------|
| `ExcaliburProcessor.pyt` | ArcGIS Python Toolbox — orchestrates the full workflow |
| `excalibur_workbook_to_csvs.py` | Standalone script for Excel → CSV conversion |
| `plss_mapper.py` | Core PLSS geometry matching engine (refactored, production version) |
| `plss_live.py` | Earlier iteration of the PLSS mapper |
| `overlap_mapper.py` | Spatial overlap analysis between lease types |

## Workflow Steps

### Step 1 — Excel to CSV
Reads the Excalibur workbook and splits it into three CSVs based on content:

- **`leasehold.csv`** — Active leasehold and mineral records (`Lse+Min_ACTIVE` sheet)
- **`surface.csv`** — Non-lease surface records (`Non-Lse+Min_ALL` sheet), excluding ROW
- **`row.csv`** — Right of Way / Easement records filtered from the surface sheet

Lease type filtering uses regex to identify ROW records: `RIGHT OF WAY`, `ROW`, `EASEMENT`.

### Step 2–4 — PLSS Geometry Matching
Each CSV is processed by `plss_mapper.py`, which:

1. Parses township, range, section, and quarter-call (aliquot) fields
2. Builds PLSSID strings to query the appropriate state PLSS feature service
3. Matches aliquots to QQ-section geometries and writes matched polygons to a hosted feature service

**Supported states:** Wyoming, Colorado (with meridian fallback logic)

**Match quality levels** (written to `Match_Quality` field):

| Value | Description |
|-------|-------------|
| `Created From Quarter Call Exactly` | Direct QQ match |
| `Created From Section, QtrCall is 'ALL'` | Section-level; quarter call was "ALL" |
| `Created From Section, QtrCall is 'LEGAL' or Empty` | Section-level fallback |
| `Created From Lease Legal Description` | Matched using `Lease_LegalDesc` parsing |
| `Section (Data Mismatch)` | Section fallback due to no QQ match |
| `Parent` | Matched to a parent aliquot |
| `Mixed` | Combination of methods used |

**Meridian fallback:** Records unmatched under the primary meridian (WY: 06, CO: 06) are retried under alternate meridians (WY: 34, CO: 23 then 31).

**Lot handling:** When quarter-call parsing fails or returns section-level fallbacks, the script falls back to parsing `Lease_LegalDesc` to extract explicit lot numbers.

### Step 5 — Overlap Analysis
`overlap_mapper.py` detects spatial overlaps between leases and writes unique intersection polygons to a separate feature service. Three scenarios are analyzed:

- **Scenario 1** — `COMPANY FEE UNLEASED` overlapping `FEE`, `FEDERAL LEASE`, or `STATE LEASE`
- **Scenario 2** — Cross-type overlaps among `FEE`, `FEDERAL LEASE`, `STATE LEASE` (FEE-FEE excluded)
- **Scenario 3** — Same lease type overlapping itself (excluding FEE-FEE)

Output fields include `Overlap_Area`, `Lease_Count`, `Lease_Codes`, `Tract_Codes`, `Lease_Types`, and `Scenarios`.

## Dependencies

- ArcGIS Pro with `arcpy`
- Python 3.x (bundled with ArcGIS Pro)
- `pandas` (for Excel/CSV conversion)

## Usage

### Via ArcGIS Pro Toolbox
1. Add `ExcaliburProcessor.pyt` to your ArcGIS Pro project
2. Open the **Run Excalibur Workflow** tool
3. Provide the input Excel workbook, working directory, and feature service URLs
4. Run — all steps execute sequentially with progress logged to the Geoprocessing pane

### Standalone (CSV conversion only)
```bash
python excalibur_workbook_to_csvs.py
```
Reads `ES_Excalibur-Agreement-Data_11-6-2025.xlsx` from the current directory and writes the three CSVs.

### PLSS Mapper directly
```python
from plss_mapper import main
main(csv_path="leasehold.csv", output_fc="<feature_service_url>", append_mode="TRUNCATE_APPEND")
```

`append_mode` options: `TRUNCATE_APPEND` (default), `APPEND`, `CREATE_NEW`

## PLSS Layer Sources

| State | Service |
|-------|---------|
| Wyoming | Wyoming GISC BLM PLSS Quarter-Quarter Sections |
| Colorado | BLM CO PLSS MapServer |

## Notes

- Duplicate rows in the CSV input are detected by hash and skipped automatically
- The `.gitignore` excludes the source Excel file and intermediate CSVs — these are not committed to the repo
- `plss_live.py` is an earlier version of the mapper retained for reference; `plss_mapper.py` is the production version
