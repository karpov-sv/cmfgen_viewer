# Web implementation notes

Notes on the Flask viewer's background jobs, live updates, and shared page
components. User-facing behavior is described in the Documentation guides.

## Background jobs

`core/job_store.JobStore` keeps job state in memory. Each app owns a grid-fit
store and a cache store through `app.extensions["cmfgen_jobs"]`; background
workers receive their store explicitly. Finished jobs are retained for up to six
hours, and each store keeps a bounded number of recent jobs (32 grid, 16 cache).
Job state and results are lost when the server restarts. Runner jobs are
different: they run in the detached worker (`runner/detached_jobs.py`) and are
recovered from disk.

Bulk summarization and cache maintenance share one atomic job slot, and cache
deletion is blocked while either runs. A summary job reuses one SQLite
connection and commits each model rather than keeping a long transaction open;
summaries already written to SQLite survive a restart. A systemic database
failure stops the job, while individual model failures do not abort the
remaining selection. Retry processes only failed and unfinished folders, with a
link back to the previous attempt. Result pages poll only progress counters.

All of this assumes a single web process. Several worker processes would need a
shared job store and notification service; multi-process coordination and
restart recovery would need durable job bookkeeping and a separate worker.

## Live updates

Task navigation and model runtime panels share one `/tasks/events` server-sent
event connection per visible page. Each connection starts with current
snapshots, including after a reload or reconnect. Job-store changes push task
updates, coalesced to at most once per second. While a runtime panel is open,
the server checks its external processes and output files every five seconds and
pushes changed status, progress, and completion diagnostics. Idle task streams
wait for notifications and send only a keepalive every 15 seconds.

Hidden pages close the stream and resynchronize when visible. The JSON status
endpoints remain a polling fallback when SSE is unavailable, and individual fit
and summary job pages keep their own job-specific progress polling.

Native process detection (`model/process_monitor.py`) uses `psutil`, supports
Linux and macOS, and also finds runs started outside the viewer. Processes are
matched by executable or script name and working directory. Without `psutil`
the workspace is never reported as idle.

## Spectrum pages

Spectrum pages share Jinja components for axes, zoom, line settings,
transformations, the plot canvas, and JSON configuration
(`templates/_spectrum_*.html`). `static/spectrum_controls.js` initializes plots
and binds axes, sampling, line overlays, and resizing, including parsed file
previews. `static/spectrum_viewer.js` adds shared transformation validation,
redshift/velocity synchronization, reset, and trace updates. Numerical code
lives in `static/spectrum_transforms.js`. The single-model, bulk, and upload
scripts supply trace policies and handle their own fitting, visibility toggles,
and grid-search overlays. Change layout and common control behavior in the
shared components rather than copying it into a page adapter.

## Model summary cache

The summary cache stores versioned, named numeric fields, independent of table
column order. Older positional summaries are migrated automatically using their
historical layout; migration keeps their already-rounded values, and refreshing
a model summary reads full precision from its source files. Cache maintenance
refreshes stale entries already in the cache but does not discover new models.

## Parsing and documentation

`parsers.parse_known_file()` refuses files above `MAX_PARSE_FILE_BYTES`
(256 MiB) to avoid heavy accidental loads; only the bounded log parsers (OUTGEN,
OUTLTE, WIND_HYD) read larger files.

Documentation pages are generated from repository Markdown. The menu order is
`MENU_ORDER` in `web/documentation.py`; technical references in `doc/reference/`
are linked through `doc/file-reference.md`. Notes in `doc/developer/` are not
served in the app.
