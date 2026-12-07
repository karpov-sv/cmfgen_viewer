# H-minus free-free Jacobian consistency

Bundled patch revision `2026-12-07.1`, group 35, adds the missing H-minus
free-free opacity and emissivity derivatives. The forward calculation already
included this process for charge-zero hydrogen in `GENOPAETA_V10`, while
`VAR_OP_V10` only supplied the ordinary ionic free-free derivatives proportional
to charge squared. Its H-minus contribution was therefore zero.

## Implementation

`newsubs/do_h0_ff.f` shares one interpolation routine between the existing
opacity/cooling calculations and the new `VAR_H0_FF` derivative calculation.
It retains the original bilinear interpolation in log temperature and log
frequency, including end-cell extrapolation and the one-sided cell selection at
table knots. No finite differences are used in the production derivative.

Writing the interpolated coefficient per neutral atom and electron as
`a = T exp(s(log T, log nu))`, the opacity is `chi = a Ne n(H I, ground)`.
The logarithmic coefficient derivative is exactly
`d log(a)/d log(T) = 1 + d s/d log(T)` within the selected interpolation cell.
The leading one includes the electron-pressure temperature factor in the table.
The emissivity is `eta = chi Bnu`, and its temperature derivative includes both
the opacity derivative and the Planck-function derivative.

`VAR_OP_V10` adds derivatives with respect to neutral-H ground-state population,
electron density, and temperature to the existing importance-selected arrays.
The density derivatives use multiplication, so zero density does not cause a
division by zero. The charge-zero branch follows the same selection as the
forward calculation, independently of the ordinary ionic `IONFF` switch.
Ordinary ionic Gaunt-factor derivatives are outside this change.

The review also found that the last-depth-only H-minus opacity branch used
depth 1 when evaluating depth ND. Both copies of `GENOPAETA_V10`, in `newsubs`
and `lte_hydro`, now use depth ND. This keeps the innermost forward calculation
consistent with its Jacobian. Full-grid forward opacity and cooling retain
their previous values to rounding precision.

## Reproducible native regression

Run against the patched source tree and a built installation with compatible
modules and libraries. `--root` can also be a source overlay containing the four
changed Fortran files. The installation and atomic data are read only.

```sh
conda run -n cmfgen python doc/developer/cmfgen-review-tests/check_hminus_freefree.py \
  --root /path/to/patched/source --base /path/to/built/cmfgen \
  --atomic /path/to/atomic --output /tmp/hminus-checks
```

The default linker flags match the development Mac. On Linux, supply the site's
BLAS/LAPACK flags, for example `--link-flags='-lopenblas'`. The compiler can be
selected with `--compiler`.

The driver compiles the actual opacity and variation entry points with bounds
checks and floating-point traps at both `-O0` and `-O2`. Only the additive
bound-free cross sections are stubbed to zero to isolate free-free opacity.
For each optimization and each main/LTE opacity implementation it checks 3,036
derivatives against numerical perturbations. Coverage includes neutral-H,
electron-density and temperature changes, table knots, extrapolation, hot
temperatures, both importance routes, full-grid and last-depth-only calls, and
zero-density limits. Temperature checks use one-sided perturbations at knots.
An additional 900-value replay per optimization compares original and patched
opacity, emissivity and cooling with relative tolerance `2e-14`.

## Scope of the convergence evidence

During investigation of `t74_wind1`, the missing derivatives explained much of a
local mismatch between predicted and measured thermal response. A preliminary
numerical-derivative correction reduced the first full-step maximum correction
from approximately 238,000% to 42,800%, but subsequent full/Lambda/full steps
still diverged. The analytic implementation makes this correction consistent
with the native interpolation. This patch does not establish a remedy for the
model's alternating failure cycle or certify physical convergence.

An isolated native build of the analytic implementation completed one full
iteration from the warm `t74_wind1` checkpoint 8 in 161 seconds, writing checkpoint
9 with finite populations and positive temperature/electron density. Its maximum
raw correction was approximately 42,800%, matching the numerical prototype.
The original model's ten tracked file checksums remained unchanged.

An isolated hot `model_Bstar1057` continuation from checkpoint 23 passed startup
and advanced through the frequency sweep, but reached the 600-second validation
limit before completing a full iteration. This is a bounded startup/execution
check, not a completed hot-model solve. The native regression above separately
checks the hot-temperature derivatives and unchanged forward values.

Validation uses isolated source builds and model copies. Applying this bundled
source patch still requires rebuilding the affected CMFGEN executables.
