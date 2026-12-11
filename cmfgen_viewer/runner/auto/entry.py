"""The runner's only entry into automatic convergence.

Runner-side modules import this module, lazily inside the functions that need
it, and never the automatic-convergence modules themselves. It offers three
services:

- starting automatic runs: default_budgets, policy_manifest, configure_auto,
  run_auto_plan;
- advice after ordinary main runs: load_accepted_history,
  capture_main_evidence, analyze_main_end, inspect_main_recommendations;
- checks of the probe plans that automatic runs ask the runner to execute:
  probe_problem, history_refresh_baseline, validate_history_refresh.

Each function looks its implementation up when called, so importing this module
loads no automatic-convergence code and a patched implementation is always the
one used.
"""

from importlib import import_module

def _call(module: str, name: str, *args, **kwargs):
    return getattr(import_module(f"{__package__}.{module}"), name)(*args, **kwargs)


# Starting automatic runs.

def default_budgets() -> tuple[int, int]:
    """Default (maximum attempts, maximum iterations) of an automatic run."""
    policies = import_module(f"{__package__}.policies")
    return policies.DEFAULT_MAX_ATTEMPTS, policies.DEFAULT_MAX_ITERATIONS


def policy_manifest(*args, **kwargs):
    return _call("policies", "manifest", *args, **kwargs)


def configure_auto(*args, **kwargs):
    return _call("controller", "configure_auto", *args, **kwargs)


def run_auto_plan(*args, **kwargs):
    return _call("controller", "run_auto_plan", *args, **kwargs)


# Advice after ordinary main runs.

def load_accepted_history(*args, **kwargs):
    return _call("history", "load", *args, **kwargs)


def capture_main_evidence(*args, **kwargs):
    return _call("main_recommendations", "capture_main_evidence", *args, **kwargs)


def analyze_main_end(*args, **kwargs):
    return _call("main_recommendations", "analyze_main_end", *args, **kwargs)


def inspect_main_recommendations(*args, **kwargs):
    return _call("retrospective_diagnostics", "inspect_main_recommendations", *args, **kwargs)


# Checks of probe plans.

def probe_problem(*args, **kwargs):
    """Why the runner must refuse a probe plan, or None when it may run it."""
    return _call("probes", "probe_problem", *args, **kwargs)


def history_refresh_baseline(*args, **kwargs):
    return _call("probes", "history_refresh_baseline", *args, **kwargs)


def validate_history_refresh(*args, **kwargs):
    return _call("history", "validate_refresh", *args, **kwargs)
