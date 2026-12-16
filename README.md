# CMFGEN Viewer

A local Flask viewer for CMFGEN and CMF_FLUX model directories, with standalone
command-line tools for model maintenance and native execution. Besides browsing
and parsing model files, it plots and fits spectra against CMFGEN models and
imported model grids, guards model editing and workflows, runs CMFGEN with an
optional automatic convergence loop, and maintains fixes to the CMFGEN source.

## Features

- **File browsing:** browsing confined to the selected root directory, with
  sortable listings, quick links, CMFGEN/CMF_FLUX role tags, and raw views with
  syntax highlighting, including a lexer for CMFGEN input files. Parsed views
  cover many outputs, such as `RVTJ`, `OBSFLUX`, `MOD_SUM`, `OUTGEN`, `POP*` and
  `*OUT` files ([file reference](doc/file-reference.md)).
- **Spectra:** single-model, multi-model, and Models-page comparison plots with
  line markers, telluric guides, zoom presets, redshift, broadening, reddening,
  and distance scaling ([spectrum viewer](doc/spectrum-viewer.md)).
- **Observed data and grid fitting:** uploaded spectra and photometry, fitted in
  the background against CMFGEN models and imported TLUSTY, BOSZ, PHOENIX, and
  PoWR grids ([uploads](doc/spectrum-viewer.md#upload-observed-data),
  [model grids](MODEL_GRIDS.md)).
- **Model editing** (read-write mode only): copying a model into a fresh one,
  renaming and moving, cleanup following CMFGEN's `com/clean.sh`, a control-file
  editor and quick parameter editor with diff review and checkpoints, and
  tabulated-structure updates ([templates and configuration](doc/templates-and-configuration.md)).
- **Workflows:** LTE/hydro preparation and main computation pages with preflight
  checks, process monitoring, convergence overviews, and end-of-run
  recommendations. Runs launch as background jobs that survive viewer restarts
  ([LTE and hydro](doc/lte-hydro.md), [main computation](doc/main-computation.md)).
- **Command-line tools:** `cmfgen_run.py` for model status and native execution,
  including automatic convergence, and `cmfgen_model.py` for maintenance.
- **Desktop spectrum viewer:** `cmfgen_spectra.py`, a Tk/matplotlib window to
  overlay and transform model and observed spectra, with reference lines and
  saved sessions ([desktop viewer](doc/spectrum-viewer.md#desktop-viewer)).
- **CMFGEN source fixes:** a cumulative patch set against the 18jun25 release,
  with a standalone updater.
- **System page and documentation:** effective settings, background tasks,
  imported-grid inventory, and summary-cache maintenance; in-app guides built
  from `doc/`.

### Limitations

- The viewer does not run arbitrary shell scripts or accept scientific results
  automatically. Successful execution and numerical convergence do not establish
  scientific quality.
- Editing is limited to allowlisted control files and the guarded workflows.
- Some CMFGEN outputs have no dedicated parser and are shown as text. There is
  no generic reader for direct-access files described by `_INFO` sidecars.
- Cross-file scientific consistency checks go no further than the main-workflow
  preflight.
- It is a single-user local tool. Optional HTTP Basic Auth is available, but
  multi-user deployment is not hardened. Background jobs other than runner jobs
  are kept in memory by a single server process, and grid-fit jobs do not
  survive a restart.

## Installation

### Prerequisites

- Python 3.10+ recommended
- `pip`

### Setup

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

## Local CMFGEN Source Fixes

This repository tracks local fixes against the CMFGEN website release
**version 18jun25** (18 Jun 2025), including numerical repairs, initialization
options, and build fixes. Installing the viewer does not apply these changes.

From the viewer checkout, use the standalone updater (Python and `git` required;
no viewer dependencies are needed):

```bash
# Preview the latest bundled source patch set
python3 cmfgen_patch.py /path/to/cur_cmf --check

# Apply it, or update a previously patched installation
python3 cmfgen_patch.py /path/to/cur_cmf
```

After updating the viewer repository, rerun these commands to install its latest
patch set. The updater preserves `Makefile_definitions` and
`com/aliases_for_cmfgen.sh`, backs up changed files under `.cmfgen-backups/`,
and retains update state in `.cmfgen-patches/`. It supports clean 18jun25 sources
and recognized older patch sets; unfamiliar local source edits stop the update
for review. It does not build executables or change model folders.

Between model jobs, rebuild the patched source tree serially and check its
reported patch revision:

```bash
cd /path/to/cur_cmf
make -j1 clean && make -j1 all
./exe/cmfgen_dev.exe --version
```

Use a separate source/build tree if calculations are still using the installed
executables. The clean target removes the tree's existing executables and
archives. No build-recording command is required.

See [source updates and versioning](doc/developer/cmfgen-versioning.md) for update
behavior and build details, and the
[consolidated summary](doc/developer/cmfgen-source-fixes.md) for fixes, validation,
and limitations. The complete changes are in
[cmfgen-current.patch](doc/developer/patches/cmfgen-current.patch), with baseline
and file hashes in its [manifest](doc/developer/patches/cmfgen-current.json).
[Regression drivers](doc/developer/cmfgen-review-tests/README.md) are included.

## Running the Viewer

```bash
python3 viewer.py --dir /path/to/cmfgen/run --port 5567
```

Open `http://127.0.0.1:5567`. `python3 -m cmfgen_viewer` accepts the same
options; for example, `--lambda-min 1200 --lambda-max 9000` limits the displayed
wavelength range.

### Shared configuration

Use `~/.cmfgenrc` for user defaults or `.cmfgenrc` in the startup directory for
local overrides. Both the viewer and `cmfgen_run.py` read these files
automatically, so one file can hold the installation, runner, and viewer settings.

```ini
cmfgen_root = "/path/to/cur_cmf"
atomic_root = "/path/to/atomic"
nthreads = 1
# Viewer defaults:
dir = "/path/to/cmfgen/run"
port = 5567
host = "127.0.0.1"
all = false
lambda_min = 800
lambda_max = 250000
fit_pool_size = 0
upload_dir = "/path/to/persistent/spectrum-uploads"
read_write = false
debug = false
# Optional:
# secret = "fixed-secret"
# auth_user = "viewer"
# auth_password = "change-me"
# auth_realm = "CMFGEN Viewer"
```

Entries use `key = value` without a section header. Quote values containing
spaces; relative paths are resolved from the `.cmfgenrc` directory. With these
defaults, start the viewer with `python3 viewer.py`; CLI flags can override them.
Installation roots and native threads also honor `CMFDIST`, `ATOMIC`, and
`OMP_NUM_THREADS`. See [configuration precedence](doc/templates-and-configuration.md#installation-and-configuration).

### Useful flags

- `--dir <path>` model root directory to browse.
- `--port 5567`, `--host 0.0.0.0` listening port and interface (default `127.0.0.1`).
- `--all` show hidden files/directories.
- `--lambda-min 800`, `--lambda-max 250000` wavelength window (Å) for model spectra and uploaded overlays.
- `--upload-dir <path>` store uploaded-spectrum bundles in a persistent directory instead of the default temporary location.
- `--fit-pool-size 0` max worker processes for upload grid fitting (`0` = auto/CPU count).
- `--read-write` enable operations that modify the configured model directory tree (disabled by default).
- `--read-only` explicitly disable model-directory mutations, overriding a read-write config setting.
- `--cmfgen-root <path>`, `--atomic-root <path>` CMFGEN installation and atomic-data roots for launched runs.
- `--template-root <path>` workflow setup templates overriding the [packaged defaults](doc/templates-and-configuration.md).
- `--auth-user <name>`, `--auth-password <value>` enable HTTP Basic Auth (both required); `--auth-realm <label>` sets the prompt text (default: `CMFGEN Viewer`).
- `--debug` enable Flask debug and auto-reload.
- `--secret <value>` set a fixed Flask secret key.

## Model Grids

The upload viewer fits observed spectra and photometry against CMFGEN models
and imported TLUSTY, BOSZ, PHOENIX, or PoWR grids, with candidate filtering, progress,
cancellation, and best-fit overlays. See [Model Grids](MODEL_GRIDS.md) for
CMFGEN fit settings, TLUSTY downloads, local BOSZ/PHOENIX/PoWR imports, flux
conventions, quality checks, and fitting performance.

## Command-line Model Maintenance

`cmfgen_model.py` uses the same copying, cleanup, and quick-parameter operations
as the UI, without starting a web server or requiring CMFGEN installation paths.
Use `--plan` to inspect any mutating command before executing it; `--json`
provides structured output.

```bash
# List available quick parameters and their current values
python3 cmfgen_model.py show /path/to/model

# Capture one explicit parameter value (original CMFGEN notation)
luminosity=$(python3 cmfgen_model.py get /path/to/model LSTAR)

# Seed a fresh model from the current solution (*OUT -> *_IN, GAMMAS -> GAMMAS_IN)
python3 cmfgen_model.py copy /path/to/model /path/to/new_model --plan

# Review cleanup of the main folder or LTE workspace
python3 cmfgen_model.py cleanup /path/to/model --plan
python3 cmfgen_model.py cleanup /path/to/model --lte --plan

# Review permanent cleanup including recovery archives and run/job history
python3 cmfgen_model.py cleanup /path/to/model --full --plan

# Review a luminosity change with radius and mass scaled to preserve Teff and log g
python3 cmfgen_model.py set /path/to/model LSTAR=4e5 --keep-teff-logg --plan
python3 cmfgen_model.py set /path/to/model TEFF=3.5 --keep-luminosity-logg --plan

# Change the number of iterations requested per invocation
python3 cmfgen_model.py set /path/to/model --file IN_ITS NUM_ITS=10
```

Omit `--plan` to apply the operation. Copying never overwrites an existing model;
parameter edits create checkpoints and mark affected solutions stale. Cleanup
follows the compact recovery policy, with full-size recovery available through
`--keep-large-files` or `.cmfgenrc`. See the in-app **Templates and configuration**
guide for details.

For `VEL_OPT=RVSIG_COL` models, edits to mass loss, core radius, velocity-law
controls, or depth count also flag a required structure update. Use **Edit
Parameters → Update structure**, or `cmfgen_model.py structure`, to generate or
import a candidate, review the diff, and apply it with checkpoint archiving.
The same action can resample the current grid, insert local or outer-boundary
points, insert explicit radii, or recalculate sigma without a prior parameter edit.
See [Updating a tabulated hydrostatic structure](doc/command-line-runner.md#updating-a-tabulated-hydrostatic-structure)
for the native options, manual candidate workflow, and initialization requirements.

## Command-line Runner

`cmfgen_run.py` inspects model state and runs a reviewed subset of the ostar
workflows directly through native CMFGEN/CMF_FLUX executables. It runs
independently of Flask and does not execute the legacy shell scripts.

It reads the installation and atomic-data roots from the
[shared configuration](#shared-configuration). You can also supply
`--cmfgen-root` and `--atomic-root`, or set `CMFDIST` and `ATOMIC` in the
environment.

```bash
# Read-only model information, run/checkpoint state, iteration counts, and preflight
python3 cmfgen_run.py /path/to/model

# Preview a main-stage run without changing the model
python3 cmfgen_run.py /path/to/model --stage main --plan

# Run the model using its configured iteration controls
python3 cmfgen_run.py /path/to/model --stage main

# Continue with bounded automatic numerical adjustments and fresh-BA verification
python3 cmfgen_run.py /path/to/model --stage main --auto

# Run a zero-iteration native startup test
python3 cmfgen_run.py /path/to/model --stage test
```

Execution requires an explicit `--stage`. The `test` stage validates startup
and writes atmosphere/checkpoint outputs; it does not create a model directory.
Available stages are `prepare-lte`, `lte`, `hydro`, `promote-hydro`, `main`,
`flux`, `cleanup`, and `test`. Repeat `--stage` for an ordered sequence, for example
`--stage prepare-lte --stage lte --stage hydro --stage promote-hydro`.

Main/test runs continue from usable checkpoints automatically. Use
`--fresh-start` to archive them and start from `*_IN`; `--iterations N`
temporarily overrides the main-stage iteration count. Memory, time, and thread
controls are opt-in through `--memory-mib`, `--timeout`, and `--threads` (or
configured thread settings); host limits still apply. Terminal progress bars
appear when an estimate is available. `--json` returns structured status,
plans, or results, and executed actions retain logs under `.cmfgen-runs/`,
except full cleanup and cleanup with no candidates.

Cleanup succeeds without creating a journal when the model is already clean.
Use `--stage cleanup --full --plan` to review permanent cleanup of temporary
files, recovery archives, run/job history, metadata, and locks; omit `--plan`
to execute. Full cleanup uses the same policy as `cmfgen_model.py cleanup --full`
and creates no replacement archive. It requires a standalone cleanup stage and
cannot be combined with `--cleanup-file`.

Optional `--auto` applies to the main stage, optionally followed by spectra
(`--stage main --stage flux --auto`). The UI offers the same loop through the
**Automatic mode** checkbox on Main Computation and **Automatic main
convergence** in Model runner. It runs batches of 5 iterations (override with
`--iterations`), with defaults of 100 attempts and 500 total iterations.
Remedies are chosen automatically from a versioned policy registry, so no
per-problem flags are needed; unknown failures stop with an investigation
report. Changes and a rolling full checkpoint are retained, multi-step remedies
keep a rollback baseline until all verification steps pass, and numerical
convergence requires independent fresh-Jacobian verification. Scientific quality
remains a separate assessment. Preview with `--auto --plan`. The registered
remedies are listed in
[automatic convergence and recovery rules](doc/main-computation.md#automatic-convergence-and-recovery-rules);
the runner guide covers limits and persistent control changes.

Workflow templates mirror the model layout under `templates/`, including
`lte/` and `obs/`. Both the viewer and runner accept `--template-root`; missing
setup files fall back to the [packaged defaults](doc/templates-and-configuration.md).

See the [standalone runner guide](doc/command-line-runner.md) for stage
requirements, configuration precedence, resource controls, journals, recovery,
and exit codes. Execution checks do not establish scientific convergence.

## Repository Layout

- `viewer.py`: viewer entry point (also `python3 -m cmfgen_viewer`).
- `cmfgen_run.py`, `cmfgen_model.py`, `cmfgen_patch.py`: standalone runner,
  model maintenance, and CMFGEN source-patch updater.
- `cmfgen_viewer/`: the package, in subpackages by layer from the bottom up.
  `tests/test_layers.py` lists which layer each module belongs to and what it may import.
  - `formats/`: file-format readers shared by model code and previews.
  - `core/`: generic infrastructure: path resolution, path anchors
    (`core/locations.py`), configuration options, job store, live events.
  - `model/`: model files and state: control files, editors, staging,
    preflight, summaries, checkpoints, process activity.
  - `spectra/`: spectrum reading, transforms and fitting, uploads, imported
    grids, and the model summary cache.
  - `parsers/`: parsed file previews and the filename → parser registry.
  - `runner/`: native runner, stage recipes, workflows, and detached jobs;
    `runner/auto/` holds automatic convergence, entered only through
    `runner/auto/entry.py`.
  - `web/`: Flask app factory, CLI, and route modules (`*_views.py`).
  - `templates/`, `static/`: Jinja templates, JavaScript, and CSS;
    `data/templates/`: packaged workflow setup templates.
- `scripts/`: model-grid download, import, and compaction tools (see [Model Grids](MODEL_GRIDS.md)).
- `data/`: imported model grids (not tracked) and bundled reference tables.
- `tests/`: pytest suite, including Node.js drivers for the shared JavaScript.
- `doc/`: user guides shown in the Documentation menu; `doc/reference/` holds
  linked technical references, and `doc/developer/` holds implementation notes,
  investigations, and the CMFGEN source patches.

## Validation

Run the checks from the repository root:

```bash
python3 -m pytest -q -m "not slow"   # fast run
python3 -m pytest -q                 # full suite, including runner integration tests
ruff check
python3 -m compileall -q cmfgen_viewer viewer.py cmfgen_run.py cmfgen_model.py cmfgen_patch.py scripts
```

When Node.js is available, pytest also compares the shared browser reddening and broadening calculations
against the Python fitting implementation. The optional browser smoke check requires Chromium, Node.js,
and the Python `plotly` package:

```bash
CMFGEN_BROWSER_TESTS=1 python3 -m pytest -q -s tests/test_browser_smoke.py
```

It starts an isolated local server and exercises parsed-file pages, documentation links, all three spectrum
plots, redshift/reset, axes, resizing, and bulk visibility. It serves real Plotly locally and omits external
Bootstrap/Font Awesome assets, so it checks application behavior without depending on CDN access.
