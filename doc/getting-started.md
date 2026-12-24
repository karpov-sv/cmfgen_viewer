# Getting started

The viewer helps you inspect CMFGEN model folders, compare spectra, and prepare model workflows. Start with a model in the file browser; the compact model toolbar stays available across its file, editor, spectrum, and workflow pages.

## Browse a model

Use the file filters to narrow the listing by filename or role. **Quick links** collect common controls, outputs, and workspace files. Open a file in **Parsed** mode for structured tables and plots, or **Raw** mode to inspect its original text. Downloads preserve the original file.

For a first look at a computed atmosphere, open `MOD_SUM` for a summary, `RVTJ` for the depth structure, and `OUTGEN` for iteration history and numerical diagnostics. Use the model's final spectrum view to inspect observer spectra and continuum together.

Select model folders with their checkboxes to act on several at once. **Plot Spectra** draws each model's first available `obs_fin*` spectrum and `obs/obs_cont` continuum in one interactive plot. **Summarize** builds a parameter table of the selected models and stores it in the model summary cache, which grid fitting uses to find candidates; visiting a model folder with `VADAT` and `MOD_SUM` also adds or refreshes its entry. A summary runs as a background job with a bookmarkable result page showing progress, the current folder, elapsed time, updated/reused/skipped/failed counts, and per-folder diagnostics. The **Background Tasks** menu links to running summaries, and the **Models** page lists recent ones. Cancelling finishes the current folder and keeps the summaries already written. **Retry failed folders** processes only failed and unfinished folders. Unchanged cache entries are reused unless **Force summary refresh** is selected. One model's failure does not stop the others, but a database failure stops the job. Job pages are lost when the viewer restarts; the stored summaries are not. Without JavaScript, reload the result page to see progress.

### Atmosphere

Choose **Atmosphere** in the model toolbar when `RVTJ` is available. Move over the portrait or a profile to inspect the nearest shell. The slider visits each depth in outward order and preserves the file's depth numbering. **Grid** shows the sampling. Both atmosphere views open on **Portrait**. Turn off **Cutaway** to see the whole star, or select a quantitative **Layer** to see full rings. Choose **Fullscreen** to expand the entire visualization, including the profiles and spectral diagnostics. If browser fullscreen is unavailable, the visualization fills the page. Press **Esc** or choose **Exit fullscreen** to return. **Save PNG** exports the current portrait at 2800 × 2400 pixels.

Radii are relative to the innermost RVTJ point. **Expanded** maps height above it as `log(1 + 1000 × (r/Rin − 1))`. **Logarithmic** uses log radius. Both reserve space for the interior. **Linear** preserves true radius ratios, which can make the photosphere very small.

#### Reading a portrait

**Enhanced** exaggerates differences in effective temperature. Cooler surfaces are orange and hotter surfaces are blue. The neutral point is the geometric mean of the two effective temperatures, or 25,000 K for a single star. **Natural** approximates blackbody colours using three visible wavelengths and a 6500 K white point. Surface brightness compresses the range of bolometric flux per unit area (proportional to Tₑff⁴). A grey-blue surface indicates missing effective temperature.

On the cut face, blue marks cooler gas and red marks hotter gas. The colour scale uses logarithmic gas temperature with a common range for both models. Density and Rosseland optical depth, when available, modulate brightness and the halo. **Contrast** increases colour separation. Select an element under **Ion boundaries** to mark changes of the dominant ion on the cut face. The legend lists the transitions from inside out.

The strip beneath the star gives effective temperature, luminosity, photospheric radius, mass-loss rate and terminal velocity. Hover for sources. The viewer uses the `MOD_SUM` temperature at Rosseland optical depth 2/3 when available, otherwise it estimates Tₑff from luminosity and photospheric radius. Rphot uses `MEANOPAC` or the photospheric entry in `MOD_SUM`. Missing values appear as dashes.

Enhanced and Natural are illustrative. Surface texture, glow and wind tracers do not represent resolved spatial structure or synthetic intensity. The photosphere marks Rosseland optical depth 2/3 using log-depth interpolation from `MEANOPAC`. Both ends of that grid must agree with RVTJ to within 0.5%. The estimated sonic radius uses the first outward crossing of the isothermal gas sound speed, calculated as `sqrt(kT × (n_atom + n_e) / ρ)`. Missing or unbracketed markers are omitted.

**Wind** starts automatically when available unless the browser requests reduced motion. It launches more tracers at higher mass-loss rates (Ṁ). The two portraits share the same scales. The launch rate scales with `log10(1 + Ṁ / 10⁻⁹)` with Ṁ in solar masses per year. Slowing playback also slows launches to preserve tracer density. Each star is limited to 2,400 tracers before visibility adjustments. Motion follows positive local velocity with a power of 0.28 to keep slow layers visible. Tracers spend longer in slower layers, and a larger fraction appears where mass density is higher. Colour follows temperature or the selected ionization layer. The radius scale changes apparent travel times. Use the printed values for quantitative comparisons.

Hover over Ṁ or terminal velocity (v∞) to check its source. Ṁ comes from `RVTJ`, then `MOD_SUM`, then `VADAT` if needed. Terminal velocity uses `Vinf1` from `MOD_SUM` or `VINF` from `VADAT`. If Ṁ is missing, the viewer uses a fixed launch rate for both models. Zero Ṁ gives no tracers. Missing density leaves all tracers visible.

#### Ionization structure

Choose **Layer → Ionization structure**, then use **Element** and **Colour by** directly above the ion fractions plot in the shell panel. **Fraction blend** mixes stage colours in proportion to the populations at each depth. **Dominant ion** assigns the colour of the most populated stage. Pick a single ion to see trace fractions on a logarithmic scale from 10⁻¹⁰ to 1. Smaller fractions share the lowest colour. The shell readout always gives the actual percentages.

This layer works independently of flux synthesis. The viewer sums explicit level populations in ASCII `POP*` files, including the final higher ion once. It checks the number of depths, the completion stamp when present in `RVTJ`, and agreement with each element's total population. Hydrogen and helium can also use the population blocks embedded in `RVTJ` if a separate file is missing or incompatible. Elements without usable populations are omitted.

For the wavelength-dependent photosphere and spectral line formation regions, open **Spectral diagnostics** in [Flux by radius](/documentation/spectrum-viewer#flux-by-radius). Keep the ionization layer selected to overlay the half-flux radius on the ion colours. Click a wavelength in the map to inspect the ion fractions at the nearest depth.

### Compare atmospheres

Check two rows on **Models** and choose **Compare atmospheres** in the spectrum toolbar. You can also start from one **Atmosphere** and enter another model path relative to the viewer root. Use **⇄** to swap A and B. Extra checked models appear in the profiles. All selected models need a complete radial grid and temperature in `RVTJ`.

Open **Model parameters** to see changes in `MOD_SUM`, mass fractions and `VADAT`. Choose **Side by side** for matching cutaways, **Split portrait** to drag the divider across the two atmospheres, or **Difference** for a radial map. Entering **Difference** from **Portrait** selects temperature. Returning restores the portrait unless you chose another layer. Choose **Ionization** and a shared element and stage to compare ion fractions. **Full page** gives the profiles more room and stays active when you swap or replace models. Press **Esc** to return.

The parameter strip reports the percentage change from A to B. **Physical size** scales the portraits so that the two photospheric radii have the correct size ratio. The selected radial scale still controls how the wind is drawn. **Highlight ΔT** tints the cut face orange where a shell is hotter than its counterpart and blue where cooler. It compares matching radii in the current portrait coordinate and leaves non-overlapping regions untinted.

The same coordinate drives the slider, plots and white rings. Compare at the same multiple of the inner radius or Rosseland photospheric radius, or choose solar radii for a common physical scale. For strictly monotonic grids you can also compare profiles at equal optical depth, speed or fraction of terminal speed. In those modes the portraits keep the inner-radius scale and the two cursor rings can appear at different radii.

Cyan denotes A and orange denotes B in the profiles. Shading spans the two curves. The lavender residual uses B minus A, the percentage relative to A, or the base-ten logarithm of B divided by A. Missing coverage and undefined ratios leave gaps. Optional [spectrum and formation comparisons](/documentation/spectrum-viewer#compare-atmospheres) use the same pair.

## Inspect and compare spectra

Choose the available spectrum, adjust zoom and axis scales, and enable overlays as needed. Shared spectrum controls also appear in model comparisons and uploaded-data views. See [Spectrum viewer](/documentation/spectrum-viewer) for transformations, reference lines, and display detail.

Upload an observed spectrum or photometry through **Uploads** to compare it with models. Review imported units and points before fitting. Grid fitting uses the selected model grid and fit settings; a good fit still requires checking the data and model assumptions.

## Edit and run a model

Workspace changes require read-write mode, enabled with `--read-write`, viewer configuration `read_write = true`, or `read_write = true` in `.cmfgenrc`. `--read-only` overrides configured defaults. Model parameter and text editors retain recovery checkpoints. Copy a model when you want to explore different controls while preserving the original solution. **Rename or Move Model** renames a model folder or moves it to another directory under the configured root, also across filesystems, without overwriting existing folders; its summary cache entry moves with it.

**New Model from Current** and CLI model copying can read a source with read-only
filesystem permissions. Only the destination parent needs write access. Copying
does not create or write lock files in the source; it shares an existing readable
writer lock when present and checks source activity and file consistency before
publishing the copy. Active or uninspectable sources are rejected. The new model's
directories and copied files are writable by their owner, including when the
source was read-only. Source permissions remain unchanged.

LTE workspace preparation, `out2in`, and hydro-result promotion also create
owner-writable working copies from read-only templates or outputs. This does not
make the source writable or grant extra write access to backups and rollback
copies. Operations that edit, move, clean, restore, or run an existing model
still require its normal write access and model-lock checks.

In **Edit parameters → Quick parameters**, enable **Keep effective temperature and log g fixed** to change luminosity while scaling the saved `RSTAR` by `sqrt(LSTAR / original LSTAR)` and `MASS` by the luminosity ratio. Radius, mass, and log g become read-only while selected; `TEFF` and `LOGG` are retained. `TEFF` is exposed as **Effective temperature**, in units of 10⁴ K. Review the derived changes before saving. Every preview uses the original saved values, and saving creates the usual recovery checkpoint and marks the solution stale. The option requires unique, valid `LSTAR`, `RSTAR`, `MASS`, `TEFF`, and `LOGG` controls, with positive luminosity, radius, mass, and temperature. A review warning flags an existing mass/gravity discrepancy greater than 0.05 dex at the LTE/hydro reference radius; scaling preserves that discrepancy. This edits controls; it does not regenerate the LTE/hydro structure.

Alternatively, enable **Keep luminosity and log g fixed** to edit TEFF while
scaling radius by `(original TEFF / new TEFF)²` and mass by the fourth power of
that ratio. Luminosity, log g, radius and mass become read-only in this mode.
The two checkboxes are mutually exclusive. Both modes derive changes from the
saved model, preserve any existing mass/gravity discrepancy, and require the
normal review and save. Changing the radius can require a structure update
before the next run; neither mode regenerates the structure automatically.


For a new LTE/hydro structure, follow [LTE / Hydro](/documentation/lte-hydro): prepare the workspace, run LTE, run hydro, review the result, then promote it. Promotion updates the root structure and archives incompatible old solution files. Continue to [Main computation](/documentation/main-computation) after the handoff is ready.

The viewer displays commands for execution in your terminal and offers **Model runner** for supported stage sequences. UI-launched jobs run independently and remain available after app restarts. Its workflow pages receive live process status and refresh results when a monitored calculation stops. Unsaved edits defer the reload. The separate [Command-line runner](/documentation/command-line-runner) can execute supported stages directly.

## Setup and reference

Use [Templates and configuration](/documentation/templates-and-configuration) for installation roots, reusable workspace defaults, workflow previews, and write protection. **System** shows effective settings and filesystem details. Its **Model Grids** inventory lists imported TLUSTY, BOSZ, PHOENIX, and PoWR paths, index status, candidates by fitting mode, wavelength coverage, and recorded resolution. Counts reflect accessible indexed spectra and quality checks; an upload's coverage and filters can reduce its matching count. CMFGEN fitting uses the **Model Summary Cache** shown on the same page.

[File reference](/documentation/file-reference) explains model controls, outputs, restart files, and observer products. Successful execution, fresh files, and completed counters do not by themselves establish convergence or scientific acceptance.

## History and recovery

The model toolbar's **History** button opens saved runner journals, editor checkpoints, and workflow recovery archives, including archives inside `lte/` and `obs/`. Each entry shows its date, size, status, and recorded retention policy. Open an entry to view or download individual files and compare archived controls with their current versions. An unrecorded policy means the archive has no retention metadata; it does not imply a complete backup. The archive list stays beside the selected archive on wider screens, with tabs for Files, Compare controls, and Restore inputs. File filtering, a saved-control selector, and highlighted diffs with wrap/changes-only toggles keep review within the detail panel. Archive links retain the age filter and list scroll position. On narrow screens, the panels stack with a bounded archive list.

The full control-file editor always shows **Saved versions** above the file contents. This includes editor backups and recognized control copies from runner and workflow archives. The quick-parameter page links to **Saved versions and recovery**. Choose a version and **Load into Editor**, review the displayed diff, and **Save Reviewed Changes** to restore it. Loading does not modify the model; saving backs up the current control and uses the usual stale-solution handling.

Archives are retained indefinitely. Filter by minimum age, select archives, and **Preview cleanup** to either remove calculated state and scratch files while keeping complete input files, JSON history, and diagnostic excerpts, or delete complete archives. Confirmation is required; changed archives invalidate the preview. Cleanup and recovery writes require read-write mode and an idle model with available process visibility. Read-only browsing remains available during runs. Deleting an archive removes its recovery evidence permanently and can leave older job-detail links without their underlying journal.


In a main/test journal with a complete fresh-input bundle, **Preview input restoration** reviews **Restore inputs for a fresh run**. It restores the saved pre-run controls and population inputs as one set, retires incompatible binary checkpoints, atmosphere and observer results, and atomic links, and marks the solution stale. No calculation starts. Current files are backed up before replacement; failed installation rolls back before any compaction. Required seed inputs are retained even above 2 MiB. Main/test archives with missing seed inputs, changed archive contents, unsafe paths, or changed external atomic/template dependencies cannot be restored as a complete set. Archives without a fresh-input manifest remain available for individual control review. Temporary runner iteration and LTE-initialization overrides are recorded in the run plan and are not reapplied by this action. Review main preflight after restoration.

Recovery preserves inputs and run evidence, rather than a resumable iteration state. Native checkpoint restoration is not offered; normal continuation still uses the live model checkpoints. Existing archives are changed only by explicit History compaction or deletion; the new policy applies automatically only to newly completed operations.
