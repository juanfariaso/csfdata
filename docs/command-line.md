# Command Line

## Index Catalogue

Build the SQLite search index for every collection in a catalogue:

```bash
csfdata index-catalogue /path/to/catalogue
```

Update only a newly imported or changed collection:

```bash
csfdata index-catalogue /path/to/catalogue --collection dcaf-grid-v1
```

The command writes `registry.sqlite` at the catalogue root and shows a retained
simulation progress bar. It indexes each simulation's canonical `metadata.yaml`
and `config.yaml`; those YAML files remain the source of truth and the SQLite
file can always be rebuilt.

## Catalogue Summary

Print available indexed parameters, their units, availability, and value
ranges without rescanning the catalogue YAML files:

```bash
csfdata catalogue-summary /path/to/catalogue
csfdata catalogue-summary /path/to/catalogue --collection dcaf-grid-v1
```

Run `index-catalogue` first. The summary reads `registry.sqlite` and the
selected collection configuration only.

## Missing Combinations

For a collection that declares `grid_axes`, write the expected parameter
combinations that are absent from the indexed catalogue:

```bash
csfdata missing-combinations /path/to/catalogue \
  --collection dcaf-grid-v1 \
  --output missing-combinations.csv
```

The output CSV uses the declared axis names as headers and can later feed a
scheduler or a manual restart workflow.

## List Snapshots

After an import, the full catalogue automatically creates the collection-level
`snapshot-times.sqlite` inventory and any adapter-supported per-simulation
`formation_times.h5` inventories. Refresh them after raw output changes:

```bash
csfdata refresh-snapshot-times /path/to/catalogue \
  --collection example-collection
```

Omit `--collection` to refresh every collection in the catalogue:

```bash
csfdata refresh-snapshot-times /path/to/catalogue
```

Snapshot-time and formation-time extraction are independent. The command keeps
each successful result when the other source cannot be read, then returns a
nonzero status and reports the affected simulations. While it runs, one
updating terminal line shows the current collection and simulation.

Select the nearest usable snapshot at one target time for every simulation
matching a collection and repeated parameter filters:

```bash
csfdata list-snapshots /path/to/catalogue \
  --collection example-collection \
  --time 10 \
  --filter tff=1.0 \
  --filter sfe=0.1 \
  --output snapshots.yaml
```

The command prints selected and unmatched counts, then writes a readable YAML
manifest. The manifest records the source catalogue identity, filters, exact
selected times, adaptive time tolerance, and source-relative snapshot paths
for a future transfer command. A snapshot must be within half its local output
interval toward the requested time. Use `--normalization PARAMETER` when the
requested time is a multiplier of a Myr-valued configuration parameter.
It reads the collection's local `snapshot-times.sqlite`, so it works from either
a full catalogue or a lite copy without executing CSFData on the source server.

## Import Snapshots

Copy the exact snapshots selected in a manifest into its matching lite
catalogue:

```bash
csfdata import-snapshots snapshots.yaml /path/to/lite-catalogue
```

The command verifies the manifest against the lite catalogue's `lite.yaml` and
local `snapshot-times.sqlite` inventory, then copies only the approved
source-relative paths with resumable `rsync`. Existing files are skipped by
default; replacement requires an explicit `--overwrite` option.

## Clear Snapshots

Remove all locally cached snapshot files from a lite catalogue:

```bash
csfdata clear snapshots /path/to/lite-catalogue
```

This command is non-interactive and refuses a root without `lite.yaml`. It
preserves metadata, canonical configuration, derived products, and non-snapshot
raw files, then reports the number of deleted snapshots and reclaimed size.

## Analysis Add-on

Install `csfdata_analysis` in the same Python environment as `csfdata` to
make its diagnostics available through the main command:

```bash
csfdata analysis diagnostics
csfdata analysis compute lagrangian_radii \
  --catalogue /path/to/catalogue \
  --filter collection=dcaf-grid-v1 \
  --workers 12 \
  --dry-run
```

`csfdata` forwards everything after `analysis` to the add-on. The backbone
does not import AMUSE itself; AMUSE is required only by the separately
installed analysis package. Use `compute-simulation` instead of `compute`
when developing or inspecting one imported simulation directly.

`csfdata` validates local D-CAF simulation grids and imports approved
simulations into a separate local catalogue. It never modifies the source grid.

## Import Lite Collection

Create a lightweight working copy of one collection before using a worker node
that cannot write to the full catalogue:

```bash
csfdata import-lite \
  /path/to/source-catalogue \
  /path/to/working-directory \
  --collection example-collection
```

The source may also be an SSH location. CSFData invokes `rsync` internally and
uses your ordinary SSH credentials:

```bash
csfdata import-lite \
  USER@HOST:/path/to/source-catalogue \
  /path/to/working-directory \
  --collection example-collection
```

The lite catalogue copies collection metadata, canonical configuration, the
collection `snapshot-times.sqlite` inventory, and derived products, then creates
its own `registry.sqlite`. It does not copy raw snapshots. Its `lite.yaml` records the full source catalogue and collection
identity so the analysis add-on can read raw snapshots from the original
catalogue while writing results locally. By
default it creates `./catalogue`; give an existing directory such as
`/path/to/working-directory` to create its `catalogue` child. Use `--root NAME` to choose
a different lite-root folder name. Repeating an ordinary import into the same
compatible lite catalogue copies only missing files and never overwrites
existing files unless `--overwrite` is supplied. Selection-managed
time-series files are the exception: they are atomically regenerated from the
source each time that selection is synchronized.

### Select Derived Data

Use a selection configuration when a lite copy needs only part of the stored
time-series data:

```bash
csfdata import-lite \
  /path/to/source-catalogue \
  /path/to/working-directory \
  --selection derived-selection.yaml
```

The configuration names the one collection represented by the lite catalogue:

```yaml
schema_version: 1
collection: example-collection
time_series:
  lagrangian_radii:
    choices:
      center: [stellar_com]
    fields: [r_l10, r_l50, r_l90]
  bound_fraction:
    fields: [bound_mass_fraction, bound_number_fraction]
    particle_fields: [bound]
```

Only listed time-series diagnostics are copied. Omitted `choices` and `fields`
retain all available choices and ordinary fields. Particle-level data are
opt-in: omit `particle_fields` or use an empty list to exclude `particles.h5`,
use `particle_fields: all` for every particle field, or list individual fields.
Scalar diagnostics are always copied completely. An optional `version: v1`
selects an exact version; otherwise the latest collection-declared version is
used. If `--collection` is also supplied, it must match the configuration.

Selected HDF5 files keep their standard catalogue paths and are atomically
replaced whenever the same selection is synchronized again. Other diagnostic
paths are untouched. Filtered files carry `csfdata_subset = true`, and
`csfdata analysis import-derived` refuses to copy them into a full catalogue,
including under `--overwrite`.

For a local or shared-filesystem source, CSFData reads selected HDF5 datasets
directly and writes only the filtered destination. For an SSH source, selected
complete `series.h5` files are staged locally before filtering because `rsync`
cannot address HDF5 datasets. A particle sidecar is not transferred at all
unless particle fields were requested.

## Installation

From the repository root, create and activate a Python environment, then
install the package:

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e .
```

The editable installation makes the `csfdata` command available in the active
environment. Re-run the installation command after pulling changes that add or
update dependencies.

## Validate

Use `validate` to scan and validate a D-CAF grid:

```bash
csfdata validate /path/to/grid --report validation-report.yaml
```

The command finds D-CAF simulation directories below the supplied root, then
first performs fast structural validation. It checks matching segment lengths
and flags resumed background-gas segments whose time range moves backward.
Only simulations flagged by that first pass have their D-CAF `.amuse` snapshots
opened. For those simulations, `csfdata` compares each stored model time with
the corresponding `background_gas*.dat` record in the same numbered output
segment, and identifies a segment whose complete checkpoint and snapshot
timeline is duplicated by another segment.

This avoids opening snapshots for a structurally clean grid, which is important
on a large shared filesystem. A clean result therefore means the fast checks
passed; it is not a full snapshot-by-snapshot audit.

During an interactive terminal session, the current simulation is shown on one
updating line. When it completes, `csfdata` prints one `OK` or `ISSUE` line;
detailed issue messages appear only for affected simulations.

## Validation Report

`--report` is required. The report is YAML so that a later transfer tool can
read it without scanning the source grid again. It records the hostname and
absolute root path used for validation. Valid simulations are a compact list
of paths relative to that root; simulations with issues map each relative path
to its validation messages:

```yaml
schema_version: 1
source:
  hostname: trillium
  root: /shared/group/dcaf/grid

summary:
  total_simulations: 1900
  valid_simulations: 1858
  simulations_with_issues: 42

valid_simulations:
  - M1000/tff0.5_sfe0.05/01

simulations_with_issues:
  M1000/tff0.5_sfe0.05/00:
    - Segment 0: background_gas.dat has 25 time records but dcaf_output has 72 stellar snapshots.
```

The terminal prints only the total number validated, the number ready for
transfer, the number with issues, and the report path.

## Import

Use `import` after reviewing a validation report:

```bash
csfdata import validation-report.yaml /shared/group/csf-catalogue \
  --collection collection.yaml
```

Before a real transfer, use `--dry-run` to run the same preflight checks
without creating catalogue directories or copying files:

```bash
csfdata import validation-report.yaml /shared/group/csf-catalogue \
  --collection collection.yaml \
  --dry-run
```

The catalogue root must already exist. On the first import for a collection,
the supplied `collection.yaml` is copied into the catalogue. Later imports must
use an equivalent collection configuration.

### Collection Name

The `id` field in `collection.yaml` names the collection. For example:

```yaml
id: dcaf-tff-grid-v1
```

With catalogue root `/shared/group/csf-catalogue`, the first successful import
creates this directory structure automatically:

```text
/shared/group/csf-catalogue/
  collections/
    dcaf-tff-grid-v1/
      collection.yaml
      .staging/
      simulations/
```

Do not create the collection directory manually. The catalogue root itself must
already exist, but the importer creates the collection directory only after its
preflight checks pass.

For each simulation approved by the report, the command assigns a local ID such
as `0001`, then re-reads only the source configuration to
create the catalogue-facing `config.yaml` and confirm required parameters. It
does not rediscover the grid or repeat full simulation validation. It copies
only the source paths selected by the D-CAF adapter into `raw/`, creates an
empty `derived/` directory, writes `metadata.yaml`, verifies the staged files,
and then promotes the simulation into the collection.

Each simulation is staged below `.staging/` before promotion. If an import
fails, its staging directory is kept for inspection. The command never
overwrites an existing simulation or follows a symbolic link in raw data.

During a real import, a retained byte-scaled progress bar shows the current
simulation and cumulative copied raw data. It updates after each copied raw
file; individual filenames are not printed.

## Current Scope

The full-grid validation and import commands currently understand D-CAF
directories only and do not repair simulations. Remote lite-catalogue and
snapshot transfers are supported through SSH locations. Scheduler submission
and derived calculations belong to separate add-ons.
