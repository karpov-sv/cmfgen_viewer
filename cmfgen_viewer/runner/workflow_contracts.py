"""Declarative contracts of the external CMFGEN workflow stages and their terminal commands."""

from dataclasses import dataclass
from pathlib import Path
import shlex

from .workflow_preflight import STAGE_INPUTS


@dataclass(frozen=True)
class StageContract:
    id: str
    workspace: str
    inputs: tuple[str, ...]
    outputs: tuple[str, ...]
    validation: tuple[str, ...]
    approval_required: bool = False


CONTRACTS = {
    "main": StageContract("main", ".", STAGE_INPUTS["main"] + ("GAMMAS_IN or GAMMAS", "*_IN"),
                          ("MOD_SUM", "RVTJ", "MODEL", "*OUT", "GAMMAS", "OUTGEN", "batch.log"),
                          ("No active process", "No fatal diagnostics", "Current MOD_SUM finalization marker and RVTJ",
                           "Scientific convergence review remains separate")),
    "lte": StageContract("lte", "lte", STAGE_INPUTS["lte"],
                         ("ROSSELAND_LTE_TAB", "OUTLTE", "ltebat.log"),
                         ("No active LTE process", "Fresh Rosseland output", "No current fatal LTE diagnostics")),
    "hydro": StageContract("hydro", "lte", STAGE_INPUTS["hydro"], ("RVSIG_COL_NEW", "WIND_HYD"),
                           ("No active hydro process", "Fresh structure output", "Review luminosity, depth count, and radius ratio"), True),
    "flux": StageContract("flux", "obs", STAGE_INPUTS["flux"] + ("../POP*",),
                          ("OBSFRAME → script-selected spectra", "OUT_FLUX", "batobs.log"),
                          ("No active CMF_FLUX process", "No fatal diagnostics", "All planned passes and current spectra present")),
}


def external_stage_command(model_dir: Path, stage: str) -> str:
    contract = CONTRACTS[stage]
    cwd = model_dir if contract.workspace == "." else model_dir / contract.workspace
    if stage == "hydro":
        command = 'set -o pipefail && "$cmfdist/exe/wind_hyd.exe" 2>&1 | tee WIND_HYD'
    else:
        command = {"main": "./batch.sh", "lte": "./ltebat.sh", "flux": "./batobs.sh"}[stage]
    return f"cd {shlex.quote(str(cwd))} && {command}"
