import subprocess
import sys

from test_layers import modules_in

NON_WEB_LAYERS = ("formats", "core", "model", "spectra", "parsers", "runner", "auto.entry", "auto")


def _assert_in_fresh_interpreter(modules: list[str], check: str) -> None:
    imports = "; ".join(f"import {module}" for module in modules)
    subprocess.run([sys.executable, "-c", f"import sys; {imports}; {check}"], check=True)


def test_scientific_and_job_modules_do_not_import_flask():
    # Static layer checks cannot see eager imports added to a package __init__.py.
    _assert_in_fresh_interpreter(modules_in(*NON_WEB_LAYERS), "assert 'flask' not in sys.modules")


def test_ordinary_runner_modules_do_not_load_automatic_convergence():
    # The runner.auto package itself is loaded on the way to its entry module;
    # test_layers checks that package initializers import nothing.
    automatic = [module for module in modules_in("auto") if module != "cmfgen_viewer.runner.auto"]
    loaded = f"[m for m in {automatic!r} if m in sys.modules]"
    _assert_in_fresh_interpreter(modules_in("runner", "auto.entry"), f"assert not {loaded}, {loaded}")
