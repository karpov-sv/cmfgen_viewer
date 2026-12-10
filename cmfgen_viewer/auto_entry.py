"""The runner's only entry into automatic convergence.

Runner-side modules import this module, lazily inside the functions that need
it, and never the automatic-convergence modules themselves. It offers the
interface the runner uses today: starting automatic runs, end-of-run advice for
ordinary main runs, and the checks of probe plans that automatic convergence
creates. Narrowing it to a few purpose-named services is a later step.

Each function looks its implementation up when called, so importing this module
loads no automatic-convergence code and a patched implementation is always the
one used.
"""

from importlib import import_module

def _call(module: str, name: str, *args, **kwargs):
    return getattr(import_module(f"{__package__}.{module}"), name)(*args, **kwargs)


def configure_auto(*args, **kwargs):
    return _call("runner_auto", "configure_auto", *args, **kwargs)


def run_auto_plan(*args, **kwargs):
    return _call("runner_auto", "run_auto_plan", *args, **kwargs)


def policy_manifest(*args, **kwargs):
    return _call("auto_policies", "manifest", *args, **kwargs)


def default_budgets() -> tuple[int, int]:
    """Default (maximum attempts, maximum iterations) of an automatic run."""
    policies = import_module(f"{__package__}.auto_policies")
    return policies.DEFAULT_MAX_ATTEMPTS, policies.DEFAULT_MAX_ITERATIONS


def main_evidence_files() -> tuple[str, ...]:
    return tuple(import_module(f"{__package__}.main_recommendations").EVIDENCE_FILES)


def analyze_main_end(*args, **kwargs):
    return _call("main_recommendations", "analyze_main_end", *args, **kwargs)


def inspect_main_recommendations(*args, **kwargs):
    return _call("retrospective_diagnostics", "inspect_main_recommendations", *args, **kwargs)


def load_accepted_history(*args, **kwargs):
    return _call("auto_history", "load", *args, **kwargs)


def history_digest(*args, **kwargs):
    return _call("auto_history", "digest", *args, **kwargs)


def validate_history_refresh(*args, **kwargs):
    return _call("auto_history", "validate_refresh", *args, **kwargs)


def control_enabled(*args, **kwargs):
    return _call("auto_hydro", "enabled", *args, **kwargs)


def control_number(*args, **kwargs):
    return _call("auto_diagnostics", "number", *args, **kwargs)


def structure_fixed(*args, **kwargs):
    return _call("auto_hydro", "structure_fixed", *args, **kwargs)


def repaired_runtime(*args, **kwargs):
    return _call("auto_recovery", "repaired_runtime", *args, **kwargs)
