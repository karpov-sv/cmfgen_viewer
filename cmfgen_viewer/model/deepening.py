"""Proposal to deepen an analytic-velocity-law structure that is too optically thin at its core.

CMFGEN's inner boundary needs a Rosseland optical depth of at least 50,
preferably 100. With velocity laws 3 and 6 the core velocity VCORE sets how
deep the quasi-hydrostatic structure reaches. The proposal is computed only;
applying it goes through the guarded control-file editor, after review.
"""
from __future__ import annotations

import math
from pathlib import Path

from ..formats.tokens import parse_float_token
from .control_files import control_occurrences
from .control_patches import patch_control_text
from .editor import load_model_parameter_file, review_model_parameter_edit, save_model_parameter_edits
from .initialization import inherited_grey_scaling_issue

REQUIRED_TAU = 50.0
TARGET_TAU = 80.0
# tau(core) ~ VCORE**-1.2: a tenfold lower VCORE took MN30_model1002 from 4.0
# to 65 and model1623 from 5.0 to 78 (legacy WR grid, velocity law 3).
VCORE_EXPONENT = 1.2
MAX_VCORE_FACTOR = 20.0
MIN_ADDED_DEPTHS = 10
MAX_ADDED_DEPTHS = 40
VCORE_LAWS = {3, 6}


def _controls(path: Path) -> dict:
    try:
        return control_occurrences(path.read_text(errors="replace"))
    except OSError:
        return {}


def _value(controls: dict, key: str) -> str | None:
    rows = controls.get(key, [])
    return rows[0]["value"] if len(rows) == 1 else None


def _number(controls: dict, key: str) -> float | None:
    value = _value(controls, key)
    number = parse_float_token(value) if value is not None else None
    return number if number is not None and math.isfinite(number) else None


def inner_optical_depths(model: Path) -> list[float]:
    """Rosseland optical depth per depth from MEANOPAC, outermost first."""
    try:
        lines = (Path(model) / "MEANOPAC").read_text(errors="replace").splitlines()
    except OSError:
        return []
    taus = []
    for line in lines[1:]:
        fields = line.split()
        if len(fields) < 3 or not fields[1].isdigit():
            continue
        tau = parse_float_token(fields[2])
        if tau is None or not math.isfinite(tau):
            return []
        taus.append(tau)
    return taus


def _rounded(value: float) -> str:
    """Two significant figures, written plainly (0.033, 0.04, 1.8, 10)."""
    digits = max(0, 1 - int(math.floor(math.log10(value))))
    text = f"{round(value, digits):.{digits}f}"
    # Only fractional zeros may go: 10 must not become 1.
    return text.rstrip("0").rstrip(".") if "." in text else text


def deepening_proposal(model: Path) -> dict:
    """Controls that should take the inner boundary to about TARGET_TAU, or why none apply."""
    model = Path(model)
    vadat, spec = _controls(model / "VADAT"), _controls(model / "MODEL_SPEC")
    taus = inner_optical_depths(model)
    result = {"applicable": False, "tau": taus[-1] if taus else None, "changes": {}, "notes": []}
    nd, nc = _number(spec, "ND"), _number(spec, "NC")
    if not taus or nd is None or len(taus) != int(nd):
        result["reason"] = "MEANOPAC does not give the Rosseland optical depth of the current depth grid."
        return result
    tau = taus[-1]
    if tau >= REQUIRED_TAU:
        result["reason"] = f"The inner Rosseland optical depth is already {tau:.3g}."
        return result
    law = _number(vadat, "VEL_LAW")
    vcore = _number(vadat, "VCORE")
    if law not in VCORE_LAWS or vcore is None or vcore <= 0:
        result["reason"] = ("Only analytic velocity laws 3 and 6 set the inner structure through VCORE; regenerate "
                            "the structure through the LTE/hydro stages instead.")
        return result
    if tau <= 0 or nc is None:
        result["reason"] = "The inner optical depth or NC is not usable."
        return result
    factor = (TARGET_TAU / tau) ** (1.0 / VCORE_EXPONENT)
    if factor > MAX_VCORE_FACTOR:
        factor = MAX_VCORE_FACTOR
        result["notes"].append(f"The core is very thin; VCORE is lowered by at most {MAX_VCORE_FACTOR:g}× in one step, "
                               "so check the new inner optical depth and repeat if needed.")
    new_vcore = _rounded(vcore / factor)
    # Keep the depth spacing of the innermost decade over the added depth range.
    per_decade = sum(1 for value in taus if value >= tau / 10)
    added = math.ceil(math.log10(TARGET_TAU / tau) * per_decade)
    added = min(MAX_ADDED_DEPTHS, max(MIN_ADDED_DEPTHS, added))
    new_nd = int(nd) + added
    changes = {"VADAT": {"VCORE": new_vcore}, "MODEL_SPEC": {"ND": str(new_nd), "NP": str(new_nd + int(nc))}}
    if (_value(vadat, "IT_ON_T") or "").upper().strip(".") not in {"T", "TRUE"}:
        changes["VADAT"]["IT_ON_T"] = "T"
    method = (_value(vadat, "SOL_METH") or "").strip().upper()
    if _number(spec, "NUM_BNDS") == 1 and method and method != "DIAG":
        changes["MODEL_SPEC"]["NUM_BNDS"] = "3"
    files = {"VADAT": vadat, "MODEL_SPEC": spec}
    result["rows"] = [{"file": name, "key": key, "current": _value(files[name], key), "proposed": value}
                      for name, values in changes.items() for key, value in values.items()]
    result.update(applicable=True, changes=changes, evidence={
        "inner_tau": tau, "target_tau": TARGET_TAU, "vcore": vcore, "vcore_factor": factor,
        "depths_per_inner_decade": per_decade, "added_depths": added})
    result["notes"][:0] = [
        f"Expected inner Rosseland optical depth about {TARGET_TAU:g} (from {tau:.3g}), using τ ∝ VCORE^-{VCORE_EXPONENT:g} "
        "measured on two legacy WR models; confirm it in MEANOPAC after the first iteration.",
        "The depth count changes, so the next main run must be a fresh start (--fresh-start): the binary checkpoint "
        "cannot be continued. The runner retires stale EDDFACTOR caches itself.",
        "IT_ON_T=T gives the new deep layers grey temperatures for the model's luminosity.",
    ]
    grey = inherited_grey_scaling_issue(model, assume_it_on_t=True)
    if grey:
        result["notes"].append(grey + " Automatic runs set it aside themselves.")
    return result


def review_deepening(basepath: str, model_relpath: str, model: Path) -> dict:
    """The proposal with a reviewed diff per control file (nothing is written)."""
    proposal = deepening_proposal(model)
    reviews = []
    for name, values in proposal["changes"].items():
        record = load_model_parameter_file(basepath, model_relpath=model_relpath, file_relpath=name)
        contents = patch_control_text(str(record["contents"]), values)
        reviews.append(review_model_parameter_edit(basepath, model_relpath=model_relpath, file_relpath=name,
                                                   expected_digest=str(record["digest"]), contents=contents))
    return {**proposal, "reviews": reviews}


def apply_deepening(basepath: str, model_relpath: str, model: Path, reviewed: dict[str, list[str]]) -> list[dict]:
    """Save the reviewed edits, only if every file still matches its reviewed version and proposal.

    ``reviewed`` maps each file to [current digest, proposed digest] from the review.
    """
    review = review_deepening(basepath, model_relpath, model)
    if not review["applicable"]:
        raise ValueError(review.get("reason") or "No deepening is proposed for this model.")
    current = {str(item["file"]["file_relpath"]): [str(item["file"]["digest"]), str(item["proposed_digest"])]
               for item in review["reviews"]}
    if current != reviewed:
        raise ValueError("The control files or the proposal changed after review; review the changes again.")
    # Both files or neither: a half-applied proposal would propose another VCORE step.
    return save_model_parameter_edits(basepath, model_relpath=model_relpath, edits=[
        {"file_relpath": str(item["file"]["file_relpath"]), "expected_digest": str(item["file"]["digest"]),
         "contents": str(item["contents"])} for item in review["reviews"]])
