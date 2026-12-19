"""Explicit, lossless LTE population initialization controls and fresh-start checks."""
import math
from pathlib import Path

from .control_files import control_occurrences
from ..formats.tokens import parse_float_token


def lte_initialization_controls(contents: str, t_exc: float = 1.0) -> str:
    if not math.isfinite(t_exc) or t_exc <= 0:
        raise ValueError("T_EXC must be positive and finite (units of 10^4 K)")
    rows = control_occurrences(contents)
    for key in ("DC_METH", "T_EXC", "LIN_INT", "LTE_EST"):
        if len(rows.get(key, [])) > 1:
            raise ValueError(f"Duplicate [{key}]; resolve it before selecting LTE initialization")
    for key in ("LIN_INT", "LTE_EST"):
        if rows.get(key) and rows[key][0]["value"].upper() not in {"F", "FALSE", ".FALSE."}:
            raise ValueError(f"LTE departure-coefficient initialization requires [{key}]=F")
    lines = contents.splitlines(keepends=True)
    for key, value in {"DC_METH": "LTE", "T_EXC": f"{t_exc:.12g}"}.items():
        if rows.get(key):
            row = rows[key][0]
            i = row["line_index"]
            lines[i] = lines[i][:row["value_start"]] + value + lines[i][row["value_end"]:]
        else:
            if lines and not lines[-1].endswith("\n"):
                lines[-1] += "\n"
            lines.append(f"{value:<13} [{key}]\n")
    return "".join(lines)


def opacity_lte_seed_controls(contents: str, t_exc: float = 1.0, *, structure=False) -> dict:
    """A diagnosed fresh POP/LTE seed may use reviewed LTE temperatures.

    This is an internal zero-iteration recovery mode, not permission for the
    ordinary LTE flag to override interpolation or to reseed a continuation.
    The caller restores the whole original VADAT using TemporaryControl.
    """
    from .control_patches import patch_control_text
    rows = control_occurrences(contents)
    for key in ('DC_METH', 'LIN_INT', 'IT_ON_T', 'T_EXC', 'LTE_EST', 'T_ON_R', 'SN_MODEL',
                'REVISE_R_GRID', 'FLUX_CAL_ONLY', 'USE_FIXED_J'):
        if len(rows.get(key, [])) > 1:
            raise ValueError(f'Duplicate [{key}]; opacity seed recovery refused')
    value = lambda key, default='': rows[key][0]['value'].upper().strip('.') if rows.get(key) else default
    pop = value('DC_METH') == 'POP' and value('LIN_INT') in {'T', 'TRUE'}
    lte = structure and value('DC_METH') == 'LTE' and value('LIN_INT') in {'F', 'FALSE'}
    if not (pop or lte):
        raise ValueError('Opacity LTE seed requires interpolated POP or explicit LTE with a reviewed structure')
    for key in ('SN_MODEL', 'REVISE_R_GRID', 'FLUX_CAL_ONLY', 'USE_FIXED_J'):
        if value(key, 'F') not in {'F', 'FALSE'}:
            raise ValueError(f'Opacity LTE seed is not validated with [{key}] enabled')
    if not structure and value('T_ON_R', 'T') not in {'T', 'TRUE'}:
        raise ValueError('Opacity LTE seed is validated only with the ordinary radius temperature interpolation')
    changes = {'LIN_INT': 'F', 'IT_ON_T': 'F', 'DC_METH': 'LTE', 'T_EXC': f'{t_exc:.12g}'}
    validation = {'LIN_INT': 'F', 'IT_ON_T': 'F'}
    if lte:
        validation['LTE_EST'] = 'F'  # The reviewed structure is selected separately below.
    lte_initialization_controls(patch_control_text(contents, validation), t_exc)
    if structure:
        changes['LTE_EST'] = 'T'
    return changes


# Fully ionized H/He estimate of the inner-boundary electron density compared
# with the deepest point of the *_IN source model. Partial ionization only
# lowers the estimate, so this ratio does not overstate how much deeper it is.
DEEP_FRESH_START_RATIO = 3.0
_SOURCE_FILES = ("HI_IN", "HeI_IN", "He2_IN")


def _source_inner_boundary(path: Path):
    """Return (radius, electron density, velocity) at the deepest *_IN depth."""
    lines = path.read_text(errors="replace").splitlines()
    # A blank line and the format date precede the R*, L*, NLEV, ND header.
    start = next((i for i, line in enumerate(lines) if "!Format date" in line), None)
    header = next((line.split() for line in lines[start + 1:] if line.strip()), None) if start is not None else None
    if not header or len(header) < 4:
        return None
    nd = int(header[3])
    for line in lines:
        fields = line.split()
        # WRITEDC_V2: R, ion population, ED, T, -, V, CLUMP_FAC, depth index.
        if len(fields) == 8 and fields[7] == str(nd):
            values = [parse_float_token(fields[i]) for i in (0, 2, 5)]
            if all(v is not None and math.isfinite(v) and v > 0 for v in values):
                return tuple(values)
    return None


def deep_fresh_start_issue(model: Path) -> str | None:
    """Warn when a fresh start extends far below the model its *_IN files came from.

    For VEL_LAW 3 and 6 the new grid ends at R=RSTAR with V=VCORE. Layers below
    the source model's inner boundary have no source temperatures; with
    IT_ON_T=F CMFGEN does not iterate the initial temperature (GREY_TAU then
    has no effect), so those layers can start far too cool to carry the
    luminosity, and automatic fixed-T steps may keep them there.
    """
    model = Path(model)
    try:
        controls = control_occurrences((model / "VADAT").read_text())
    except (OSError, UnicodeError):
        return None

    def value(key):
        rows = controls.get(key, [])
        return rows[0]["value"].strip() if len(rows) == 1 else None

    def number(key):
        text = value(key)
        result = parse_float_token(text) if text is not None else None
        return result if result is not None and math.isfinite(result) else None

    def enabled(key):
        return (value(key) or "F").upper().strip(".") in {"T", "TRUE"}

    if number("VEL_LAW") not in (3.0, 6.0) or enabled("DO_HYDRO") or enabled("RD_IN_R_GRID") or enabled("IT_ON_T"):
        return None
    rstar, vcore, mdot = number("RSTAR"), number("VCORE"), number("MDOT")
    hydrogen, helium = number("HYD/X"), number("HE/X")
    if None in (rstar, vcore, mdot, hydrogen, helium) or min(rstar, vcore, mdot) <= 0 or hydrogen < 0 or helium < 0 or hydrogen + helium <= 0:
        return None
    source = None
    for name in _SOURCE_FILES:
        try:
            source = _source_inner_boundary(model / name) if (model / name).is_file() else None
        except (OSError, ValueError, IndexError):
            source = None
        if source:
            break
    if source is None:
        return None
    _, source_density, source_velocity = source
    # Mass-loss rate in Msun/yr, radius in 1e10 cm, velocity in km/s.
    density = mdot * 1.989e33 / 3.15576e7 / (4 * math.pi * (rstar * 1e10) ** 2 * vcore * 1e5)
    electrons = density / 1.6726e-24 * (hydrogen + 2 * helium) / (1.008 * hydrogen + 4.0026 * helium)
    ratio = electrons / source_density
    if ratio < DEEP_FRESH_START_RATIO:
        return None
    return (f"Fresh start extends about {ratio:.0f}x deeper than the model the *_IN files come from: "
            f"the inner-boundary electron density is about {electrons:.2g} cm^-3 (VCORE={vcore:g} km/s), "
            f"against {source_density:.2g} cm^-3 at the source's innermost point (V={source_velocity:.3g} km/s). "
            "The new deep layers have no source temperatures, and with IT_ON_T=F CMFGEN does not iterate the "
            "initial temperature, so they can start far too cool to carry the luminosity. Consider T [IT_ON_T].")
