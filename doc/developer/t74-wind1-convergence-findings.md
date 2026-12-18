# t74_wind1 convergence: findings

`models/tests/t74_wind1` never converged. Corrections stayed at
1e5–1e11 %, full and Lambda solves alternated, and the outer/inner
luminosity mismatch stayed near 9%. The investigation in December 2026
concluded that most of the outer wind lies outside the regime CMFGEN
models. The failure is not a defect of the native Newton scheme. This
note keeps the parts that apply to other models.

## The model

T_eff is 7,500 K and L is 460 L☉. The structure is a prescribed envelope
(`RVSIG_COL` from `make_model.py`, Ṁ = 6e-5 M☉/yr, v∞ = 146 km/s, RMAX =
20 R*), so the Rosseland photosphere sits inside the wind at about 3.8 R*.
The model includes H (with H⁻), He I, Na I, Mg II, Si II, Ca II and Fe II,
and no C, N or O.

## What happened

- **The outer wind started cool and kept cooling.** At record 1 the
  layers beyond 6 R* were at 2,900–5,500 K, with hydrogen 99.99% neutral.
  By record 55 they were at 230–800 K with a jagged profile. The
  photosphere moved only from 9.7 kK to 8.9 kK. Below about 3–4 kK a real
  outflow is governed by molecules (H₂, CO) and dust. CMFGEN has none of
  these, and this model's atom set lacks the main neutral coolants.
- **Temperature fell only on full solves.** `FIDDLE_POP_CORRECTIONS_V2`
  (`SCALE_OPT=MAJOR`) scales the whole correction at each depth,
  temperature included, by one factor. Only populations above 1e-10 Nₑ
  set that factor, and trace populations are clipped one by one at a 90%
  decrease. From about record 20, each full solve cut the proton density
  by exactly 90% in the outer layers and cooled them by 5–20%. The
  following Lambda solve restored the populations but cannot change T,
  so temperature ratcheted down. `T_MIN` defaults to 0, so nothing stops
  the descent.
- **Huge corrections come from trace populations.** On the captured
  three-band operator (record 98), the ten smallest singular values
  (about 1e-14, against 163 for the largest) belong to pure fractional
  changes of H I n=2 at depths 1–23, where n₂/n₁ ≈ 1e-18. These ten modes
  carry 99.9% of the undamped Newton step. About 50 further near-null
  modes are other trace levels in the same cold layers. In absolute
  density these corrections are tiny. They still drive the MAJOR limiter
  and the Lambda scheduling (`LAM_VAL`).
- **The interior was healthy.** Depths 26–60, including the photosphere,
  had significant corrections below 1 throughout.

## Confirmation

A copy with RMAX cut to 5.95 R* (original depths 25–60, ND=36, fresh
start from the staged solution, no other changes) behaved like an
ordinary model. After 5 iterations every step was a full solve, there
were no corrections above 100%, the largest correction fell from 30% to
12% over 40 iterations, and the outer boundary stayed at 5.7 kK. It was
not yet converged. The remaining corrections and an 11% luminosity
excess sit at τ_Ross ≈ 1, where T jumps from 7.6 kK to 9.2 kK between
two depth points: the photospheric grid is too coarse.

## How to recognize this in other models

- The outer-wind temperature drops below about 3–4 kK, or falls on almost
  every full solve while the intervening Lambda solves keep it fixed.
- The maximum corrections sit on populations below 1e-10 Nₑ in those
  layers (often H I n=2), and the depth of the maximum moves between them.

Use remedies that stay within CMFGEN's range: reduce RMAX so the grid
ends before the wind cools, or set a `T_MIN` floor in `VADAT`. Do not
read the outer temperatures as physical in either case.

## Other findings of general use

- **`SRCE_CHK` can make the residual jump.** When a blended line opacity
  changes sign, the source-function floor can raise the opacity by
  400–1500× at that frequency and depth. Residual descent then fails
  abruptly. `NEG_OPAC_OPT=ESEC_CHK` avoided this in the tests.
- **A small boundary-derivative omission.** The variation routine leaves
  out how the ray-derived outer boundary ratio `HBC = H/J` responds to
  the populations. This doubles the native surface derivative of the
  H I n=2 rate (−1542 vs −795 measured). Correcting it in an experimental
  build changed the runaway negligibly.
- **A real double count.** `RJ_SUM` in `BA_UPDATE_V7` was counted twice
  per frequency. It is fixed in revision `2026-12-18.1`; see
  [versioning](cmfgen-versioning.md).

## Experimental solvers

The positive constrained least-squares step and the trust-region step
keep element and charge conservation and population positivity. They are
kept, disabled by default, as the overlay
[`cmfgen-secant-guard-experimental.patch`](patches/cmfgen-secant-guard-experimental.patch)
for later review. On this model they lowered fixed-scale residuals but did
not converge, because they worked inside the degenerate cold region. The
working notes, trial data, analysis scripts and the earlier automatic
`trust_region` policy are archived outside the repository.
