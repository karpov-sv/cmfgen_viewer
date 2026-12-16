# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

A local Flask viewer for CMFGEN / CMF_FLUX stellar-atmosphere model directories. It has grown well beyond a file browser. It also includes structured parsers for many CMFGEN outputs, spectrum plotting and observed-spectrum fitting against CMFGEN and imported TLUSTY/BOSZ/PHOENIX/PoWR grids, guarded model editing and workflows, and a native CMFGEN runner with an automatic convergence loop. It also maintains a patch set against upstream CMFGEN source (release 18jun25).

`AGENTS.md` (gitignored) describes an early, smaller version of the layout. Where it disagrees with this file, trust the code. For example, `web/views.py` no longer holds route implementations, and modules now live in layer subpackages.

## Commands

```bash
python3 -m venv .venv && source .venv/bin/activate && pip install -r requirements.txt

# Run the viewer (settings can also come from ~/.cmfgenrc or ./.cmfgenrc: key = value, no section header)
python viewer.py --dir /path/to/model/root --port 5567 --debug        # or: python -m cmfgen_viewer
python viewer.py --dir ... --read-write                               # enables mutating model operations (off by default)

# Standalone tools (no Flask)
python3 cmfgen_run.py /path/to/model [--stage main --plan|--auto]     # native runner; stages: prepare-lte, lte, hydro, promote-hydro, main, flux, cleanup, test
python3 cmfgen_model.py show|get|set|copy|cleanup|structure ... [--plan] [--json]
python3 cmfgen_patch.py /path/to/cur_cmf [--check]                    # apply bundled CMFGEN source patch
python3 cmfgen_patch.py /path/to/cur_cmf --list                       # known patch sets (working, git history, installed)
python3 cmfgen_patch.py /path/to/cur_cmf --revert-to REV|upstream [--check]  # install an earlier patch set
python3 cmfgen_spectra.py [files...] [--session FILE]                # desktop spectrum viewer (Tk + matplotlib, requirements-desktop.txt)

# Checks
python3 -m compileall cmfgen_viewer viewer.py
pytest -m "not slow and not desktop"           # fast run, ~2.5 min (config in pyproject.toml)
pytest -m "not desktop"                        # full suite without desktop windows, ~7 min
pytest -m desktop                              # desktop viewer windows only, ~7 min over a remote display
pytest                                         # everything
pytest tests/test_parsers_core.py -k rvtj      # single file / test
ruff check                                     # rule set pinned in pyproject.toml
```

JavaScript is tested through pytest. `tests/test_*_javascript.py` run the `tests/*.cjs` drivers with `node`. `tests/test_browser_smoke.py` drives `tests/browser_smoke.mjs` in headless Chromium. Both skip when `node`, `chromium` or `plotly` are missing. The `slow` marker covers whole files of runner, automatic-convergence and detached-job integration tests. The `desktop` marker covers the tests that open Tk windows of the desktop viewer; run them when changing `cmfgen_viewer/desktop/` or the `spectra` code it uses, and mark any new test that creates a Tk root or uses the `app`/`fit_app` fixtures. In the automatic-convergence and runner files, the `stub_process_scan` marker (see `tests/conftest.py`) makes the model-activity guard skip the host-wide process walk; tests marked `real_process_scan` keep it. Tests of process detection itself (`test_process_monitor.py`, `test_model_activity.py`, `test_detached_jobs.py`, covering `model/process_monitor.py` and `model/activity.py`) must not use the stub.

## Architecture

**App and routes.** `web/cli.py` parses the `.cmfgenrc` settings and CLI flags, then calls `web/app.create_app()`. That function stores all runtime settings in `app.config["CMFGEN_VIEWER"]` and registers the job stores in `app.extensions`. It registers a single blueprint, `bp`, defined in `web/view_common.py`. Route modules (`*_views.py`) attach handlers to that blueprint when imported. `web/views.py` only imports them all, so a new route module has to be added there.

**Layering.** Every module belongs to one layer: `formats` < `core` < `model` < `spectra`/`parsers` < `runner` < `runner.auto` < `web`, each a subpackage of `cmfgen_viewer`. The `desktop` layer (Tk/matplotlib spectrum viewer) sits on `spectra`; `web` and `desktop` never import each other. `tests/test_layers.py` holds the module → layer table and the allowed imports; add each new module there. Runner modules reach automatic convergence only through `runner/auto/entry.py`, imported inside functions. Subpackage `__init__.py` files stay free of imports; paths to templates, static files, `doc/` and `data/` come from `core/locations.py`. `tests/test_domain_imports.py` checks that non-web modules load without Flask and that runner modules load no automatic-convergence module. `tests/test_private_imports.py` forbids importing another module's underscore names. Put logic in a plain module and keep `*_views.py` thin.

**File browsing and parsing.**
- `web/browser.py`: directory listing (paths resolved by `core/paths.py`), plus `classify_cmfgen_role()`, which maps filenames and patterns to roles.
- `parsers/__init__.py`: `_resolve_parser()` matches a file to a parser in two steps. It first looks up the exact name or stem in `PARSERS`, then tries alias regexes such as `obs_fin*` (handled as OBSFLUX), `RVSIG_COL*` and `HYDRO*`. `parse_known_file()` caches results and enforces a size limit. Only `BOUNDED_PARSERS` (OUTGEN, OUTLTE, WIND_HYD) may read files larger than that limit.
- `web/syntax.py`: Pygments highlighting, including the CMFGEN input lexer (`value [KEY] !comment`).

**Adding a new CMFGEN file type** usually means changing four places:
1. the role mapping in `web/browser.py`,
2. a parser plus a `PARSERS` or alias entry,
3. docs in `doc/*.md`,
4. quick-link priorities (`QUICK_LINK_FILES` / `QUICK_LINK_GLOBS` in `web/view_common.py`), if the file should get one.

Prefer explicit rules over aggressive autodetection.

**Model summaries and grid fitting.** `spectra/summary_cache.py` keeps model summaries in `model_summary_cache.sqlite` at the repo root (gitignored). Upload grid fitting finds candidate models only through this database and never crawls the filesystem. Long tasks run through `core/job_store.JobStore` (`spectra/grid_jobs`, `cache_jobs`, `summary_jobs`), and `core/live_events` pushes progress to the browser. Fits can run in a multiprocessing pool (`--fit-pool-size`). The `scripts/` download and import tools write imported grids to `data/{tlusty,bosz,phoenix,powr,...}`; `spectra/grid_catalog.py` and `spectra/grid_storage.py` read them. See `MODEL_GRIDS.md`.

**Model mutation.** Writes require `--read-write` (`read_write_enabled` in the app config, checked by the write routes); `core/workflow_permissions.py` keeps written files readable. Control-file edits go through `model/control_files.py` and `model/editor.py`. Each edit shows a diff for review, uses optimistic concurrency checks and atomic replacement, and creates checkpoints and stale-solution markers. `model/staging.py` handles copy/out→in staging (`*OUT → *_IN`, `GAMMAS → GAMMAS_IN`). Cleanup follows CMFGEN's `com/clean.sh` policy (`runner/cleanup.py`, `runner/full_cleanup.py`).

**Native runner.** `runner/run.py` is the entry point for `cmfgen_run.py`. It uses the other `runner/` modules (recipe, preparation, child process, promotion, output, status, workflows), `model/checkpoint_state.py` for restarts and `model/preflight.py`. Run journals and logs go to `.cmfgen-runs/` inside the model. The UI launches the same runner as detached jobs (`runner/detached_jobs.py`, `runner/detached_worker.py`) that survive viewer restarts.

**Automatic convergence (`--auto`).** `runner/auto/controller.py` is the controller. It owns locking, budgets, rollback, execution and journals. `runner/auto/policies.py` is a versioned diagnosis→remedy registry whose rules inspect evidence and return declarative `Decision`s; rules never mutate files or launch processes. Evidence comes from `runner/auto/diagnostics.py` and `runner/auto/history.py`. Remedy implementations live in the other `runner/auto/` modules, including `bounded_ng`/`global_ng`, `population_projection` and `opacity_recovery`. A new remedy should be registered as a policy, not added as a branch in the controller. Numerical convergence needs verification with a fresh Jacobian. Background and investigation notes are in `doc/developer/automatic-convergence-policies.md` and the `doc/developer/*-investigation.md` files.

**CMFGEN source patches.** The cumulative patch is `doc/developer/patches/cmfgen-current.patch`, with its manifest `cmfgen-current.json`. Its revision tag looks like `CMFGEN_VIEWER_PATCH YYYY-MM-DD.N`; each revision must contain every earlier fix. `runner/native_version.py` reads the revision from executables (`--version`) and from output stamps in MOD_SUM, RVTJ and OUTGEN. Fortran/Python regression drivers are in `doc/developer/cmfgen-review-tests/`. See `doc/developer/cmfgen-versioning.md` and `cmfgen-source-fixes.md`.

**Documentation and templates.** The in-app Documentation menu is built from `doc/*.md` in the order of `web/documentation.MENU_ORDER`, plus `doc/reference/*.md`. Workflow setup templates are packaged by default and can be overridden with `--template-root`; see `doc/templates-and-configuration.md`.

## Conventions

- Keep edits targeted and preserve existing UI behaviour.
- Commits: small and single-purpose, with a descriptive subject and a wrapped body explaining what changed and why. Bodies often end with a `Validation:` paragraph listing the tests and checks run.
- The untracked `CMFGEN_*_investigation_*.md/.txt` files at the repo root are working investigation logs. Do not commit them unless asked.
- After UI changes, also smoke-check by hand: the `/view/` listing and file detail pages, parser-backed files (`RVTJ`, `OBSFLUX`, `MOD_SUM`), and the Documentation pages and dropdown links.
