"""Files and patterns that CMFGEN's com/clean.sh deletes from a finished model, with reasons."""


# Active deletions in cur_cmf/com/clean.sh. EDDFACTOR and EDDFACTOR_INFO are
# intentionally absent because their commands are commented out in that canonical script.
MODEL_CLEANUP_FILES = {
    "BAION": "Matrix workspace",
    "BAMAT": "Matrix workspace",
    "BAIONPNT": "Matrix workspace",
    "BAMATPNT": "Matrix workspace",
    "BA_STEQ": "Matrix workspace",
    "J_COMP": "Diagnostic output",
    "JEW": "Diagnostic output",
    "EWDATA": "Diagnostic output",
    "STEQ_VALS": "Diagnostic output",
    "LINEHEAT": "Diagnostic output",
    "NETRATE": "Diagnostic output",
    "TOTRATE": "Diagnostic output",
    "TRANS_INFO": "Diagnostic output",
    "CFDAT_OUT": "Diagnostic output",
    "CONT_FREQ": "Diagnostic output",
    "fort.63": "Fortran scratch unit",
    "fort.88": "Fortran scratch unit",
    "fort.53": "Fortran scratch unit",
}
MODEL_CLEANUP_PATTERNS = (
    ("BA_ASCI_N_D*", "Matrix workspace"),
    ("*SCRATCH*", "Scratch file"),
)
