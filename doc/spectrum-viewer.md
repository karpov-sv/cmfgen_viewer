# Spectrum viewer

The single-model, model-comparison, uploaded-data, and parsed wavelength viewers share zoom, axis, and reference-line controls. Available spectra and overlays depend on the page and files in the model.

## Choose a spectrum and view

On a model's final spectrum page, choose an available `obs_fin` spectrum and a spectrum type. Select the continuum or other available overlays to compare curves on the same axes. Missing products must be generated before they can be displayed.

Use the wavelength and flux scale selectors to switch between linear and logarithmic axes. Logarithmic axes require positive values. Drag to zoom, use **Zoom to** for a preset or reference line, and double-click the plot to reset the view. Use the plot legend to show or hide curves.

## Flux by radius

For a model computed with [flux diagnostics](/documentation/command-line-runner#optional-flux-diagnostics), open **Final Spectrum** and select `obs_fin_10`.

Manual runs and `batobs.sh` can leave `dFR_DATA`, `IP_DATA` and their `_INFO` files in `obs/`. Keep both matrices from the same synthesis pass and save its spectrum as `obs_fin` or `obs_fin_*`. The viewer checks the RVTJ radii, observer frequencies and summed shell flux against the saved spectra, trying `obs_fin_10` first. Only the matching spectrum gets the panel. No runner metadata is required. The spectrum page also needs the usual `obs_cont` file.

Move across the plot to follow the cursor. Click to pin a sample, choose a line from **Zoom to**, or enter a rest-frame vacuum wavelength in Å. Check **Follow spectrum cursor** to resume tracking. **View on cutaway** opens the same wavelength in **Atmosphere**, where the contribution layer is also available directly.

The panel uses the nearest native frequency after accounting for display redshift and air wavelengths. It shows the original total flux density in Jy at 1 kpc, before display broadening, extinction, distance scaling or continuum normalization. Each bar gives a radial shell's share of that flux. Hover or tap a bar to see its depth, radius and percentage. Focus the chart and use the arrow keys to step through individual shells. On **Atmosphere**, the cutaway, profiles, slider and bars share the same selection. **Radius** switches the bars and wavelength maps between expanded, logarithmic and linear scales on either page. The amber mark estimates the half-flux radius from the cumulative contributions. These values include continuum and line blends. They cannot isolate the contribution of an individual transition.

The disk interpolates the emergent intensity samples versus impact parameter from `IP_DATA`. Brightness uses the square root of intensity relative to the brightest ray at this wavelength. The displayed half-width adapts to include the bright part of the wind. Read its scale in inner radii when comparing wavelengths.

In **Atmosphere** or **Compare atmospheres**, select **Portrait → Surface → Intensity disk** to enlarge the disk. This option requires matching `IP_DATA` and shell diagnostics for every displayed star. The disk follows **Flux by radius** or the comparison spectrum. Each model uses its nearest native wavelength, shown beneath the image. Disk radius is linear in projected impact parameter, independent of the radial profile axis. The two disks use a common extent in inner-radius units, or solar radii with **Physical size**. Each disk uses its own peak intensity, so compare shapes here and use the spectrum for absolute flux.

For a line-to-continuum comparison, start at line centre, enable **Lock disk scale**, then move to the continuum. The disk stays at the same magnification. Unlock to fit the visible emission again. The intensity view omits illustrative textures, shell markers and moving tracers.

**Spectral diagnostics** opens on **Line formation** by default. With **Centre** set to **Selected wavelength**, both tabs follow the same native wavelength as the flux bars, including spectrum cursor movements and pinned samples. Choose a named line to keep the window centred on its rest wavelength while inspecting the wings. **Centre on sample** resumes tracking the selection. Collapse the panel to focus on the selected wavelength, shell contributions and disk. Switching tabs or reopening the panel keeps the same wavelength, centre, span and wing comparison. The links between Atmosphere and Final Spectrum also preserve these settings.

### Wavelength-dependent photosphere

Select the **Photosphere** tab in **Spectral diagnostics**. Select a line or enter a vacuum wavelength and adjust **Span**. The upper trace shows native flux. The gold curve below shows R50, where half of the total flux has accumulated moving inward through the shells. This uses the same radial interpolation as CMF_FLUX's `PHOTOSPHERIC_RADIUS`. The two dashed curves enclose the middle 80% of the flux. These radii are omitted for signed contributions or nonpositive total flux. The Rosseland τ = 2/3 marker on the star remains a separate reference.

### Spectral line formation regions

Choose **Line formation** to see how each shell's percentage changes from the blue wing through the core to the red wing. The axes show vacuum wavelength, velocity offset from the chosen centre and radius in units of the inner radius. Colours use an inverse hyperbolic sine stretch to reveal weak contributions. Hover for values. Click to inspect a wavelength on the cutaway or disk. Wide windows display a subset of native samples, keeping the nearest sample to the centre.

**Difference from wings** subtracts a straight line in wavelength between each shell's flux densities at the two edges of the displayed interval. Cyan shows excess and coral shows deficit, in Jy per shell. Try changing the span to check for blends at the edges. This comparison includes continuum changes and overlapping lines. It cannot determine the contribution of an isolated transition. The contours and cutaway continue to show total flux.

## Compare models on the Models page

Use the checkbox beside each model name on **Models** (or a bulk summary page)
to overlay its spectrum in **Compare Model Spectra** above the table. Spectra
load only when selected. The checkbox in the MODEL header selects or deselects
the currently visible rows; **Clear selection** removes all curves, including
models hidden by a scatter-plot filter. Filtering or sorting the table does not
otherwise change the comparison selection.

Use **Filter models** immediately above the list to narrow rows by a name or
relative path. Matching ignores case and accepts partial text; `*` matches any
text and `?` matches one character (for example, `Bstar3*` or `grid/*3100`).
Other punctuation is literal. The count shows how many rows match both this
filter and any scatter-plot selection. **Clear filter** or Escape clears only
the name filter; **Clear Point Filter** clears only the scatter selection.
Hidden checked models remain in the spectrum comparison, and the header
checkbox selects only the visible rows. Copy as Text exports only visible rows.

Choose **Normalized (F/Fc)** for line profiles or **Spectrum + continuum** for
absolute flux at the native 1 kpc reference distance. Each model uses its first
available `obs_fin*` file in the same numeric order as the bulk spectrum viewer,
with its own `obs/obs_cont`. Model colors remain stable while selecting curves;
the continuum uses a dotted line in the same color. Legend labels include the
model path so models with identical folder names remain distinguishable.
Missing or unusable spectra are listed without hiding the other selected models.
Use **Reload spectra** after a calculation produces new output.

The inline comparison shares wavelength zoom, axis scales, spectral line markers,
and adaptive display sampling with the other spectrum viewers. The wavelength
window is retained when adding or removing models; the vertical scale refits to
the selected curves. Use the individual or bulk spectrum page for
transformations and observed-data overlays.

### Compare atmospheres

Choose **Compare atmospheres** with two or more models checked. The first two supply A and B. Extra models add structural profiles. The comparison works with just `RVTJ`. When each model has a final spectrum, **Spectrum comparison** uses the file matching its flux diagnostics if available, otherwise the first final spectrum in numerical order. Check the two filenames above the plot when comparing runs with different resolution. No broadening or resolution matching is applied.

Select a line or enter a vacuum wavelength in Å. **Full overlap** shows the common wavelength range within the viewer limits. Click a feature and choose **Centre on sample** for a closer look. Spectra use the union of native samples inside the common interval. The viewer linearly interpolates flux in Jy at 1 kpc and each available continuum before computing F/Fc and B − A. Both continua are required for F/Fc. Wide plots retain extrema of each spectrum and the residual when reducing the point count.

**Line formation** appears for a finite velocity span when both spectra have matching native diagnostics. Move across a map to inspect the two flux shares in a common radial bin and their difference in percentage points. Click to pin the wavelength. Select **Follow cursor** to resume tracking. The radial plot and gold rings follow the nearest of 201 equally spaced map wavelengths. The readouts identify both the spectrum sample and the map wavelength.

The viewer interpolates integrated shell fluxes in wavelength, then distributes each shell across overlapping radial bins assuming uniform contribution per unit radius within that shell. Each model's bin shares sum to 100% of its own monochromatic flux. A and B share a colour scale. The difference map uses its own symmetric scale and leaves bins outside the common domain blank. The gold R50 and dotted R10–R90 rings use the original radial grids before rebinning. Signed shell contributions can make these cumulative radii undefined. All values include continuum and blends.

## Upload observed data

Open **Uploads** to add an observed spectrum or photometry, or upload from a
single-model or bulk-spectrum page. Each upload is stored as a bundle in the
upload directory (`--upload-dir`, by default a temporary directory). Its page
shows the file and format, parsed and skipped points with the reasons, and the
configured wavelength window.

- **Spectra:** FITS (common 1D/2D and table layouts), VOTable, CSV, and plain
  text with named or positional wavelength and flux columns. Flux errors are
  drawn as error bars and weight single-model and grid fits. In normalized
  spectra, points with negative flux are treated as invalid.
- **Photometry:** text, CSV, or VOTable files with explicit wavelength, flux,
  and bandwidth columns (`bandwidth`, `band_width`, `bandpass_width`, or
  `filter_width`, optionally suffixed `_A`) are imported as absolute-flux
  photometry. Commented text headers and quoted comments are supported. A
  generic `width` column or a table without a header is not detected as
  photometry. The points are saved as `source.phot` with their errors,
  comments, and enabled flags (default `1`); the original file stays in the
  bundle. VOTable wavelength and bandwidth units are converted to Å, and
  declared flux and error units to erg/s/cm²/Å, including Jy.

Remove uploads individually or with **Delete All**, which deletes only valid
viewer-managed bundles. Other files in the upload directory are left untouched,
and spectrum files placed there directly are not imported.

## Upload wavelength convention

Choose **Air wavelengths** (the default) or **Vacuum wavelengths** when uploading
from Uploads, a single-model page, or the bulk-spectrum page. On the upload's own
page, change **Uploaded wavelengths** and press **Save wavelength convention** to
correct the interpretation later. This updates metadata only: the source file,
wavelength values, flux values, uncertainties, and bad pixels are not rewritten.
Uploads made before this property existed default to Air. FITS wavelength-medium
keywords are not used to override the explicit choice. Native vacuum uploads
must be marked Vacuum. VizieR-generated photometry is recorded as Vacuum.

Stop a running grid fit before editing its convention, and rerun completed fits
following a change. Cached parsing immediately uses the updated property; old
job overlays with a different convention are rejected. Photometry edits preserve
the saved convention; VizieR points appended to Air photometry are converted to
that convention before merging. Air/vacuum and the velocity frame are separate properties:
the source velocity must match the upload's existing topocentric, heliocentric,
or barycentric frame; the viewer does not infer a velocity-frame correction.

## Spectrum transformations

The **uploaded spectrum defines the fixed plotted wavelength system**. Enter
**Source redshift z** or **Source velocity (km/s)** relative to that system. The
fields use **v = c z**, the optical velocity convention, rather than the
relativistic Doppler velocity. Positive source velocity shifts the model and
stellar reference markers towards **longer** wavelengths.

| Component | Display and fitting behavior |
| --- | --- |
| Upload, its uncertainties and bad pixels | Native values; never shifted, smoothed or resampled |
| Fitting windows, diagnostics and exclusions | Fixed intervals in the upload's original wavelengths |
| Model spectra | Redshift in vacuum, broaden, convert to the upload's convention, then sample at observed pixels for fitting |
| Stellar line markers and line-zoom centers | Redshift vacuum rest wavelengths, then convert to the upload's convention |
| Telluric guides | Fixed in the upload convention, independent of source redshift |

For an Air upload the model coordinate is
`lambda_air = vacuum_to_air(lambda_model_vacuum * (1 + z))`.
For a Vacuum upload it is `lambda_model_vacuum * (1 + z)`.
An air-rest line-list entry is first converted to vacuum so markers follow the
same order of operations as models. At z = 0, Air uploads still require the
model vacuum-to-air conversion; the conversion must not be absorbed into velocity.

Imported TLUSTY/SYNSPEC wavelength tables use air above 2000 Å by default.
The viewer first converts those native model coordinates to vacuum; TLUSTY
frequency-based SEDs already use vacuum. Existing caches with the importer's
`x_axis_kind` metadata are handled automatically, without rewriting their files.
Explicit `wavelength_medium` metadata takes precedence for all-vacuum SYNSPEC
runs. Treating these optical tables as vacuum would introduce an approximately
80 km/s velocity bias and displace reference markers even when the fit looks good.
The convention follows the [SYNSPEC manual, §5.3.1](https://arxiv.org/pdf/1706.01859#page=20).

BOSZ 2024 also uses air above 2000 Å and is converted to vacuum on loading,
including existing `bosz2024_` caches. BOSZ 2017 and PHOENIX-ACES use vacuum.
See [BOSZ 2024, §3.3](https://arxiv.org/pdf/2407.10872#page=5) and
[PHOENIX-ACES, §2.4](https://arxiv.org/pdf/1303.5632#page=5).

Model broadening uses the native model samples before conversion and before
interpolation onto observed pixels. Models with inadequate native resolution
cannot be sharpened. The Gaussian is applied on an even log-wavelength grid.
For evenly sampled grids (TLUSTY, BOSZ, PHOENIX) it has the model's own point
count. CMFGEN `obs_fin` files are sampled very unevenly, at a few km/s inside
lines and hundreds of km/s between them; for such spectra the grid step is
the fine native spacing, doubled while it stays within σ/5, so even small σ
broaden the lines accurately (to about 1% of the effect). Both the Python
fitting pipeline and browser display use
the same wavelength conversion and transform order. Normalized model flux values
are unchanged by the air/vacuum conversion. Absolute F-lambda model densities
include `d(lambda_vacuum)/d(lambda_air)` so integrated flux is preserved.
Extinction is evaluated on the redshifted vacuum wavelengths.

**Spectrum transformations** affects models only. Uploaded fluxes, bandwidths
and errors remain unchanged even when distance, reddening or broadening is edited.
Grid fits load a native vacuum model overlay and initialize the model controls
with its fitted parameters; subsequent edits transform that model from its native
samples, avoiding double shifting, conversion, or broadening. **Reset
transformations** restores z = 0 and the other preview defaults; it does not
change the upload's wavelength property. Invalid transform values retain the
last valid display. Display adjustments do not modify saved observations or the
native data used by subsequent fits.

Candidate model overlays display only within the uploaded wavelength span
(including band edges for photometry). This limit is applied after transforming
and broadening the native model and is updated when preview parameters change.
It uses the whole upload, independently of narrower diagnostic fitting windows.

**Wavelengths** in Line and display settings is locked to the active upload's
property. Update that property on its upload page to correct it. Multiple observed
overlays on a model page must have the same convention; incompatible overlays are
omitted with a warning. Without an upload, model comparisons and their line
markers default to Air, with Vacuum available through **Wavelengths**.

## Fit diagnostic regions in uploaded spectra

Open **Grid Fit → Fit settings → Diagnostic regions** on an uploaded spectrum.
Leave both fields blank for the existing full-spectrum fit, or enter one interval
per line in **Diagnostic windows**, for example:

```text
He I 4471, 4455, 4485
He II 4542, 4525, 4558
```

These are illustrative bounds; choose widths appropriate to the observed shift,
line broadening, blends, and wavelength coverage. A label is optional:
`4455, 4485` also works. Windows must not overlap or share endpoints. In
**Exclude intervals**, use the same format to remove telluric absorption,
nebular emission, unreliable pixels, or line cores. Exclusions override windows;
with no windows, they remove samples from the full fit range.

Diagnostic windows restrict the actual fit as well as defining the reported
diagnostics. The selected samples are the overall wavelength range intersected
with the union of windows (or the whole range when windows are blank), minus
exclusions. The display checkboxes affect only overlays. Editing either field
requires rerunning the fit to update parameters and scores.

Zoom the plot to a region and click **Add zoom range as window** or
**Exclude zoom range** to append its bounds to the corresponding field. Existing
entries are preserved, and an optional label can be added afterward. Both buttons
use uploaded wavelengths, including when the plot has a logarithmic axis.

Diagnostic windows and exclusions are saved automatically in this browser,
separately for each upload, and restored on your next visit. Manual edits and
zoom-button additions both persist; the **Clear** button beside each zoom action
empties its corresponding field, updates the plot guides, and saves it empty. Explicit
URL values and a restored running fit's regions take precedence over saved
drafts. Browser storage does not change a running fit or its saved results.

The **Zoom to → Diagnostic windows** group follows the windows in the form,
including restored browser drafts and zoom-button additions. Each option uses
the window's exact uploaded-wavelength bounds, independently of source redshift
and the line-jump Width field. Incomplete or invalid rows are omitted while
editing; windows outside the displayed spectra's coverage are disabled.

The main plot's separate **Diagnostic windows** checkbox shows faint amber bands
for the windows currently in the form. They update with edits and restored drafts,
stay fixed as source velocity changes, and are independent of the spectral-line
and telluric toggles. These bands show the complete entered windows; fit-range
limits and exclusions still apply to scoring. Labels appear when there is room.
The display toggle does not enable or disable a window for fitting.

**OB-star diagnostic preset** offers Optical wind (Hα and He II 4686), Optical
wind + photosphere (also Hβ, Hγ, He I 4471 and He II 4542), UV wind (N V,
Si IV and C IV doublets), and Far-UV wind (P V). **Half-width (km/s)** sets the
optical-convention velocity extent on either side of each line or doublet;
Choosing a preset sets an editable suggested half-width: 3000 km/s for wind
sets and 250 km/s for GOSSS classification sets. These are starting profile
windows, not universal boundaries or calibrated EW integration limits. Adjust
for rotation, instrumental resolution, and blending. The preview
shows each interval in uploaded wavelengths, including unavailable and partially
covered intervals. It considers both native upload coverage and the overall fit
range; fully unavailable intervals are skipped without changing that fit range.

The four GOSSS classification presets follow [Sota et al. (2011)](https://arxiv.org/abs/1101.4002)
and [Sota et al. (2014)](https://arxiv.org/html/1312.6222v1):

| Preset | Selected features | Interpretation |
| --- | --- | --- |
| Late-O subtype | He I 4144, He II 4200, He I 4388, He II 4542, Si III 4552 | Peak-strength comparisons 4542/4388, 4200/4144 and 4552/4542; Paper II, Table 3. |
| Late-O luminosity | He I+II 4026, Si IV 4089, He II 4686, He I 4713 | Compare 4686/4713 and 4089/4026 for O9–O9.7; Paper I, Table 6. The 4026 feature is blended. |
| Of / Ofc morphology | N III 4634–4642, C III 4647–4652, He II 4686 | Compare emission/absorption morphology. Overlapping nitrogen/carbon windows are combined as context; they are not separate EW measurements. |
| Vz helium diagnostics | He I 4471, He II 4542, He II 4686 | Paper II uses EW(4686) / max[EW(4471), EW(4542)]. This classification ratio is distinct from source redshift z. |

These presets select fitting regions and show profiles; they do not calculate
line-strength ratios, equivalent widths, or spectral classifications. The preset
help popover describes the selected comparison. The reference-line overlay and
diagnostic plots include the added helium/silicon features and representative
positions for the nitrogen/carbon blends.

Preset controls sit below the window and exclusion fields. Click the circled
**i** beside a field or section label for details about selection, persistence,
coordinate conventions, or model limitations. Popovers also work with keyboard
activation; Escape or clicking outside closes them. Live coverage previews,
fit feedback, and the short selection reminder remain visible.

**Add windows** converts vacuum rest bounds using the current source redshift
from Spectrum transformations, then the upload's Air/Vacuum convention, once.
Inserted bounds remain fixed when transformation controls change. Overlapping
new preset intervals are combined into their union; existing windows are kept
and overlapping additions skipped. Clear existing windows first to replace them.
Exclusions are preserved. Added windows save automatically and update the main
plot bands and Zoom to menu. All bounds remain editable.

These presets identify standard diagnostics, not a mass-loss estimator. Wind
parameter estimates require wind models with suitable parameter coverage, such
as CMFGEN, and must account for ionization and clumping. The current hydrostatic
TLUSTY, BOSZ and PHOENIX grids provide photospheric comparisons. See
[Puls, Vink & Najarro (2008)](https://arxiv.org/abs/0811.0487) for wind diagnostics;
the P V doublet wavelengths follow [Fullerton et al. (2006)](https://discovery.ucl.ac.uk/id/eprint/9920/1/9920.pdf).

**Excluded intervals** shows pale red bands, independently of the amber windows
and blue telluric guides. **Add telluric bands** appends the same approximate
bands used by the telluric overlay, converted to the upload's Air/Vacuum convention
and fixed independently of stellar velocity. Only bands overlapping the native
upload coverage are added, using their full bounds regardless of current zoom.
Existing exclusions are preserved and bands already covered by an exclusion
are skipped. The fields save automatically; edit these broad guide intervals
to match your observations. Adding bands affects the next fit, while merely
turning on the telluric display does not exclude any samples.

All bounds are inclusive, in **observed-frame Å**, using the upload's air/vacuum
convention. Windows stay fixed as the model redshift is optimized. The overall
wavelength range still applies. Numeric fields and their plotted boundary markers
refer directly to the stored upload wavelengths. Changing model velocity,
broadening or wavelength conversion does not change the selected observed pixels.
**Use plot range** copies the displayed limits directly, with no redshift or
medium conversion. This applies to Grid Fit and the single-model fit controls.
At least 30
usable samples in total and two unmasked samples per window are required.
Candidate models must cover every selected sample, ensuring the same comparison
data for each candidate, including full-window fits without named diagnostics.
A shorter model segment cannot silently omit observed edge pixels. The redshift search is intersected with the interval
that gives complete coverage (and can become fixed at an edge). Selection happens before the existing fitting sample
cap. Effective sample-size estimates do not correlate residuals across masked
intervals or separate windows.

The current and final best models show **Diagnostic scores** below the compact
parameter summary. For a top candidate, use its **Diagnostic scores** button to
expand a full-width row below the candidate without changing the main columns.
The diagnostic table shows sample counts, sums of squared residuals, and mean
squared residuals per window. These use the existing fit residual weighting
(uploaded uncertainties when available); they are not independent reduced χ²
measurements. The combined score retains pixel weighting, so larger windows
usually contribute more. Inspect all windows for conflicting diagnostics.
Grid confidence intervals are presented in a parameter table with 68%, 90%, and
95% columns; **Fit statistics** and **Residual weighting** retain the detailed
scoring information in collapsible sections.

The final best-fit result also includes **Diagnostic window plots**: one plot per
window with native uploaded samples, the fitted model, and common plus saved
custom stellar line markers at the fitted redshift. Excluded intervals are shaded;
their data are shown for context but remain excluded from the numeric scores.
Plots use the upload's Air/Vacuum convention and the saved best-fit parameters,
independently of later changes to the main plot's transformation controls. Each
plot supports zooming and image export through its Plotly toolbar.

Diagnostic regions work with spectral uploads in the existing supported grid
modes; they do not apply to photometry. Normalized spectra must already be
continuum-normalized. Local continuum fitting, EW measurements, and EW ratios
are not yet implemented.

## Spectral line overlay

Enable **Spectral lines** above a single-model, bulk-model, or uploaded-spectrum
plot to show dotted reference positions. The overlay starts disabled. It is also
available on parsed file plots whose horizontal axis is explicitly Wavelength (Å)
or Wavelength (Angstrom).
For files containing both wavelength and depth plots, use **Separate** to view the
overlay on the wavelength plot.

The model, bulk, upload, and parsed-file viewers share the same zoom and line
controls. Open **Line and display settings** to choose a line group, wavelength
convention, labels, and sampling detail. Spectrum transformations are in a separate
expandable group on the model, bulk, and upload pages.

Choose **All lines**, **Hydrogen**, **Helium**, **Metals**, or **Custom lines**. Hydrogen includes
Lyman, Balmer, Paschen, and Brackett lines; helium includes common He I and He II
diagnostics; metals include UV blends, Ca II, Na I D, and common nebular lines.
This is a small reference list for visual inspection. Multiplets use representative
positions; entries labeled “blend” mark a combined feature, rather than individual
doublet components. Square brackets denote forbidden transitions.

**Air** is the default wavelength convention for model comparisons and line
lists. With an upload, its saved Air/Vacuum property controls the display; models
and markers are converted to match it. This never converts the uploaded axis.
Values below 2000 Å stay vacuum. Parsed model-file plots without transformation
controls retain native vacuum coordinates and initialize their marker display to
Vacuum, so their file axes and markers agree.

Turn **Labels** off to keep only the dotted lines. Markers are limited to the
visible wavelength range. Closely spaced labels are omitted at wide zoom levels;
zoom in to reveal them, or select a single line family. Hover over a label for its
rest wavelength and convention. The overlay leaves the spectrum data, fit bounds,
and exported tables unchanged.

Use **Zoom to** to jump to a reference line, the **optical range (3800–7500 Å)**,
or the **whole spectrum**. The adjacent **Width (Å)** input sets the total span
around a selected line: the default **300 Å** means **±150 Å**, and **40 Å** means
**±20 Å**. Set it before choosing a line; blank uses 300 Å. It applies to common
and custom lines, on linear and logarithmic axes, without changing the Optical
or Whole spectrum presets. The menu works with
the line overlay on or off. Lines are grouped by family and show their current
redshifted positions using the selected air/vacuum convention. Lines
outside the displayed spectra's wavelength coverage are disabled. The whole
spectrum preset covers the current data of all visible curves, excluding curves
hidden through the legend or bulk visibility controls. Presets also fit the vertical
range to visible flux values in the chosen wavelength window, including error bars
and line segments crossing its edges, with a small margin. They retain the selected
linear/logarithmic scales. Empty windows keep the previous vertical range; log
scales use positive flux values. After a jump,
the menu returns to its prompt so you can select the same destination again.

### Custom spectral lines

Open **Line and display settings** and enter custom rest wavelengths in the
textarea, one per line, followed by an optional label. Wavelengths are in Å;
spaces, commas, or semicolons can separate the wavelength and label:

```text
# Optical diagnostics in air
5006.84 [O III]
6562.80, Hα
6678.15 He I
```

The **Input wavelengths** default is **Air**, as in this example. Choose **Vacuum** for vacuum
values. This specifies the convention of the entered numbers independently of
the **Wavelengths** display selector. Below 2000 Å, values remain in vacuum.
Blank lines and lines beginning with `#` are ignored. Labels are optional and
display as plain text. Invalid rows are listed beneath the field and skipped;
valid rows still appear. Edits apply immediately. Previously saved custom lists
retain their saved input convention; new lists default to Air.

Enable **Spectral lines**, then choose **Custom lines** to show only your lines,
or **All lines** to include the built-in catalog. Custom lines also appear in
the **Zoom to** menu, follow the source redshift, and use the same wavelength
conversion and label-spacing rules. Their labels take priority in crowded views.

The list and its input convention are saved in this browser, when browser
storage is available, and shared across viewers and tabs on the same server
origin. Clear the textarea to remove the list. Custom lines affect reference
markers only; model files, uploaded spectrum values, fitting masks, and exports are unchanged.

### Telluric bands

Enable **Telluric bands** beside **Spectral lines** to shade common atmospheric
absorption regions. The toggle starts off and works independently of the stellar
line overlay. The guides use approximate air intervals in Å:

| Band | Approximate interval |
| --- | --- |
| O₂ γ + O₄ | 6270–6335 |
| O₂ B | 6860–6970 |
| H₂O | 7140–7400 |
| O₂ A | 7580–7710 |
| H₂O | 8080–8255 |
| H₂O | 8910–9940 |
| H₂O | 13450–14500 |
| H₂O | 18000–19400 |

The first six are rounded reference regions informed by
[Buton et al. (2013), Table 1](https://www.aanda.org/articles/aa/pdf/2013/01/aa19834-12.pdf).
The two infrared guides use strongly contaminated regions listed in
[Davies et al. (2023), Table B2](https://academic.oup.com/mnras/article/521/1/289/7069299).
These are broad visual guides, not exact boundaries or a complete telluric atlas.
Absorption depths depend on airmass, water vapour, and observing conditions.

Bands use the upload's Air/Vacuum convention and stay fixed as source redshift
changes. The table lists approximate air-frame intervals; selecting Vacuum
converts the atmospheric guides to vacuum without applying stellar redshift.

The atmospheric catalog assumes **topocentric** uploaded wavelengths. A previously
applied barycentric or heliocentric correction also moves atmospheric features;
that prior correction is not inferred from a FITS header or source velocity.
For such uploads the guides remain approximate until that separate correction
is accounted for. It must not be replaced by the star's redshift.

Only overlapping parts of bands are shaded; labels appear when there is room,
with approximate bounds on hover. Guides do not expand the spectrum's wavelength
coverage, correct absorption, modify exports, or automatically exclude fitting
samples. Use **Exclude intervals** in Grid Fit for any desired masks, accounting
for the uploaded spectrum's actual wavelength frame.

## Spectrum detail

Spectral viewers keep native samples in the browser. **Detail → Adaptive** reduces
only the drawn curve: wide views
retain the first/last points and flux minima/maxima in wavelength bins, so narrow
line cores and emission peaks survive the overview. Bins follow the selected
linear or logarithmic wavelength axis. Zooming or panning redraws from the native
spectrum; windows with at most the display budget (normally 5,000 samples per
curve, rising to 12,000 for wide plots) show every original sample. Gaps and
uncertainties remain aligned with the selected samples. Photometry keeps all bands.

Choose **Full resolution in displayed region** to draw every sample even in a
dense window. The count beside the selector shows displayed points and the total
native points of visible curves. Plotly's additional line simplification is disabled.
**Whole spectrum**, double-click/reset, and line-menu availability use the native
coverage, so zooming does not discard access to other wavelengths. The quick zoom
presets calculate the vertical range from native transformed flux and error bars.

Model redshift, distance, reddening, and velocity broadening operate on the complete
native model arrays before display reduction. Broadening therefore has the surrounding
data it needs even when inspecting a narrow window. Fitted-model overlays also
retain their native samples. Display settings do not change fitting or exports.

Keeping native arrays increases page size and browser memory use, especially in
bulk comparisons. Adaptive mode bounds the drawn curve, but loading and physical
transforms still process the full spectrum; full-resolution views of very dense
regions may take longer to draw. The existing wavelength limits and any source
file's intrinsic resolution still apply.

## Reference data

The compact catalog uses the [SDSS reference line table](https://classic.sdss.org/dr7/algorithms/linestable.php),
with hydrogen and helium additions from the NIST strong-line tables for
[hydrogen](https://physics.nist.gov/PhysRefData/Handbook/Tables/hydrogentable2_a.htm)
and [helium](https://physics.nist.gov/PhysRefData/Handbook/Tables/heliumtable2.htm).
Optical Hβ, Hα, [O III], and [S II] positions follow the
[SDSS common-transition table](https://www.sdss4.org/dr17/spectro/spectro_basics/#Vacuum).
Air/vacuum conversion uses the Ciddor (1996) equation documented on that page.
Air catalog entries are converted to vacuum before the display convention is
applied. Source redshift is applied in vacuum before the displayed medium conversion;
the stored rest catalog is unchanged. The catalog and the telluric bands are stored
in `cmfgen_viewer/data/spectral_lines.json`, shared by the web viewer and the
[desktop viewer](#desktop-viewer).

## Desktop viewer

`cmfgen_spectra.py` is a separate desktop window for viewing and comparing
spectra, without the web server. It needs Tk, which comes with Python, and
matplotlib (`pip install -r requirements-desktop.txt`).

```sh
python3 cmfgen_spectra.py model_a/obs/obs_fin star.fits star2.txt
python3 cmfgen_spectra.py --session comparison.json
```

It opens CMFGEN `obs_fin*`, `obs_cont` and `OBSFLUX` files and observed
spectra in the upload formats (FITS, VOTable, text). CMFGEN fluxes (Jy at
1 kpc) are converted to F_λ per Å, as in the absolute display mode above.
Observed files are read as air wavelengths by default; change **File
wavelengths are in** for a vacuum file. All curves are shown on one
wavelength convention, chosen under **View** (air by default).

The menu bar repeats the panel's controls: **File** (spectra, grid models,
sessions), **Spectrum** (show or hide, colour, information, reset transform,
normalize continuum, measure lines, remove), **View** (wavelength convention, log axes, median division, legend,
grid, reset view, fit flux, zoom to), **Lines** (line groups, tellurics, editing custom
lines) and **Help** (mouse and keyboard reference, About, and this guide in a
help window with contents, Find and Back, which follows links between the
`doc/` guides and opens web links in the browser; on macOS it is the
**CMFGEN Spectra Help** entry the system adds to that menu). Menu
and panel settings stay in step. Shortcuts use Command on macOS and Control
elsewhere: O open, G open from a grid, S save the session, I information,
R reset the view, L edit custom lines, M measure lines; Delete removes the
selected spectrum.
On macOS the menu bar names the application "CMFGEN Spectra" rather than
"python3".

The buttons under the spectrum list open files (＋) or grid models (a grid of
dots), remove (−), recolour (the colour swatch), describe (ⓘ) or
normalize (÷) the selected spectrum, and measure lines (↔); each shows a
tooltip.

The grid button (**File → Open from model grid…**) opens model spectra straight from
a grid: choose the grid and absolute or normalized flux, filter
model names (case-insensitive, matching anywhere, with `*` and `?`
wildcards), sort by a parameter column, and open one or several models.
Only the parameters that differ within the grid get a column. Each model
root in the web viewer's model summary cache (`model_summary_cache.sqlite`)
is a CMFGEN grid, named after the root's last two folders: it lists the
summarized models that have `obs/obs_fin*` and `obs/obs_cont`, with Teff,
log g, L, log Ṁ and v∞ from their summaries. As in the web viewer, models
must be summarized there first; the desktop viewer does not scan folders. A model opens
at the selected spectrum's velocity, and sessions reload it from the grid.

Select a spectrum to set its velocity (km/s, applied as z = v/c like the web
viewer), Gaussian broadening σ, reddening E(B−V) with R_V (the slider spans −5 to 5, so negative values
de-redden; ±10 can be typed), a log₁₀ flux factor
and an offset, or apply a change to all spectra. Broadening is applied in the
rest frame, before the velocity shift and reddening. The reference lines are
the catalog above; they can follow the selected spectrum's velocity.
**Custom** shows your own lines: **Edit…** opens a list with one wavelength
and optional label per row, in air or vacuum, read like the web viewer's
custom lines. Edits apply as you type, and the list is saved in sessions.
**Save…** and **Load…** keep lists as plain text files in the same format,
with the convention in a `# wavelengths: air` comment line (ignored when the
lines are read, so the file can also be pasted into the web viewer); a list
without that line loads in the convention currently chosen.
Double-click a spectrum to hide it. The ⓘ button opens a window describing the
selected file as read: type and format, points, wavelength range, pixel
sampling (Δλ and λ/Δλ), the resolving power if a FITS header states it
(`SPEC_RES` and similar keywords), and every FITS header, one tab per HDU,
with keywords, values, strings and comments in different colours. **Copy tab**
puts the current tab on the clipboard. Wavelength ticks are plain numbers on
both linear and log axes; the grid and legend can be turned off.

The mouse wheel zooms around the cursor; the toolbar pans, zooms to a
rectangle (the mode active at start) and saves the figure. Its Home button, a double click on the plot
and **Reset view** all fit the visible spectra; reference lines and telluric
bands never affect the range. **Fit flux to view** rescales the flux axis to
the visible wavelengths. **Zoom to** (under **View**, and in the View menu)
jumps to the whole spectrum, the optical range (3800–7500 Å) or any
reference or custom line, in a window of **Line window** Å (300 by default)
centred on the line where its marker is drawn, and fits the flux axis to it,
like the web viewer's Zoom to; lines outside the shown spectra are disabled,
and the toolbar's back arrow returns to the previous view. Only the visible range is drawn, reduced to the
extremes in each pixel column, so large spectra stay responsive.

The **Fit** tab searches a model grid for the selected spectrum, with the
same fitter as the upload viewer's grid search: an imported grid (TLUSTY,
BOSZ, PHOENIX or PoWR, as installed under `data/`) or a CMFGEN grid.
Absolute-flux spectra fit velocity, broadening, E(B−V) (R_V = 3.1) and a
free flux factor, or for CMFGEN models the distance to their 1 kpc flux;
normalized spectra fit velocity and broadening against the models' line
profiles. Leave a bound empty for its default, give a model-name pattern
such as `*_t8000_*` to search part of a grid, and limit the wavelengths by
hand or to the plotted range with **View**. The fit uses the spectrum as
read from its file, before its display transform. Models are fitted in
parallel, one process per CPU unless `--fit-pool-size` says otherwise. The
best results are listed by χ²/dof with their velocity and σ; **Add to plot**
(or a double click) adds a model as a spectrum with the fitted transform,
plus the shift, flux factor and offset the observed spectrum is shown with,
so it lies on top of it.

**Regions → Edit…** on the Fit tab sets diagnostic windows and exclusions
for the selected spectrum, as in the upload viewer's grid fit: one
`[label,] min, max` per line, in the file's own wavelengths and air/vacuum
convention, before its display velocity. Windows restrict the fit to their
union, exclusions remove samples, and the same checks apply (no overlapping
windows, at least 30 samples, two per window); the editor shows them as you
type, and an invalid selection stops a fit before it starts. **Add plotted
range** appends the plotted limits converted to the file's wavelengths, and
**Add telluric bands** the telluric bands overlapping the spectrum that no
exclusion covers yet. Windows are drawn as amber bands and exclusions as red
bands where the spectrum is shown (**Diagnostic regions** under Reference
lines hides them), and **Zoom to → Diagnostic windows** jumps to each window.
Results list each window's samples and summed squared weighted residuals.
Regions are kept per spectrum in sessions. The OB-star presets and
per-window plots of the upload viewer are not available here.

The ÷ button (**Spectrum → Normalize continuum…**) divides the selected
spectrum by a fitted continuum. Its window plots the file as read, on its
own wavelengths and before the display transform, with the continuum (red)
and the samples it was fitted to; **Show the normalized spectrum** shows the
result instead. The continuum is a cubic spline with knots about **Knot
spacing** Å apart (a twentieth of the fitted range when 0), or a Chebyshev
polynomial of the chosen order. It is fitted to the samples in the
**continuum windows** (every sample if there are none) outside the
**exclusions**, then refitted while samples further than **Reject below**
or **Reject above** times the robust scatter from it are left out, for at
most **Clipping rounds** rounds; rejecting more readily below suits
absorption-line spectra, and emission lines are best excluded. Beyond the
outermost fitted samples the continuum stays constant. Dragging on the plot
adds a window (green) or an exclusion (red), as chosen; both are also
editable as `[label,] min, max` rows in the file's wavelengths. The fit
follows each change. **Create normalized spectrum** adds the result as a
new spectrum, at the source's velocity and with its diagnostic regions,
and hides the source; normalized spectra are fitted against the grids'
normalized models. Opening the window for a normalized spectrum edits its
continuum, and **Update** applies it. Sessions store the settings and
normalize the file again when they open.

The ↔ button (**Spectrum → Measure lines…**) opens the line measurement
window. While it is open, dragging across a line on the plot measures the
selected spectrum between the dragged wavelengths instead of zooming (untick
**Dragging on the plot measures**, or use the toolbar's zoom, to zoom by
dragging; the wheel and double click work as usual). The spectrum is
measured on its own wavelengths, as read or as normalized, without its
display transform. The continuum is 1 for normalized spectra and otherwise a
straight line through the medians of the outer tenth of the range on each
side (**Continuum** chooses either). Each measurement gives the equivalent
width (positive for absorption, in Å) with its error from the flux errors,
or else from the scatter at the range ends (not counting the continuum's
own uncertainty); the depth-weighted centroid; the minimum or maximum
relative to the continuum; the FWHM at half depth; the line flux for
absolute fluxes; and, with **Fit and show Gaussians**, the centre, FWHM,
depth and equivalent width of a fitted Gaussian. While that option is on,
the fitted Gaussians of the shown spectra are drawn over them (black, the
chosen one purple) with the continuum they were measured against (dashed),
following each spectrum's velocity, reddening, flux factor, offset and
median division, though not its broadening, so the quality of each fit can
be judged by eye. Velocities are given relative to the
nearest catalog or custom line inside the range. Selecting a row shows every
value below the table and draws the range as a purple band; a double click
zooms to it. **Copy** puts the selected rows (or all) on the clipboard as
tab-separated text for a spreadsheet, and **Save CSV…** writes them all.
Measurements are kept per spectrum in sessions; they are not recomputed when
a continuum changes.

**File → Save session** writes the open files, their settings and the view to
a JSON file. A session stores file paths, not data. Each path is saved
absolute and relative to the session file, so a folder moved together with
its session still opens. The last fit of each spectrum, its settings and
results, is saved too, and added grid models are reloaded from the grid.

### PoWR optical grids

Choose **PoWR** in the upload viewer to fit imported OB models or Galactic
WNE, WNL-H20, and WC wind models using calibrated or supplied continuum-normalized spectra.
Prepare the paired local downloads with `scripts/import_powr_spectra.py --source ~/PoWR`; the default installed grid is `data/powr/`.
Calibrated source values are log10 flux at 10 pc and are converted to linear
flux during import. Optical air wavelengths are converted to vacuum internally.
Absolute fits solve a free normalization. Optical-only coverage limits the
available photometric bands. Results distinguish inner-boundary T* from T at
optical depth 2/3 and show transformed radius, mass-loss rate, and terminal
wind velocity. See the repository's `MODEL_GRIDS.md` for import details.

To ingest individually downloaded OB spectra, run
`python3 scripts/import_powr_spectra.py --source ~/PoWR/OB-I --append`.
The source must contain the downloader's complete grid and checksum manifest.
Use model pattern `ob-i_*` in the PoWR fit controls to search only OB-I.
OB results retain log g and the wind parameters; WR spectra stay available.
