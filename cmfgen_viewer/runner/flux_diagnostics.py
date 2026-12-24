"""Protect existing native diagnostics while CMF_FLUX writes their replacements."""
from contextlib import contextmanager
from pathlib import Path
import tempfile

from ..core.errors import RunnerError
from ..core.workflow_permissions import make_readable
from ..spectra.flux_diagnostics import FILES


def check_targets(obs):
    for name in FILES:
        path = obs / name
        if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
            raise RunnerError(f"Unsafe diagnostic output: {path}")


@contextmanager
def diagnostic_outputs(obs: Path):
    """dFR_DATA requires STATUS=NEW. Roll back unless the spectrum was published."""
    check_targets(obs)
    backup = Path(tempfile.mkdtemp(dir=obs, prefix=".previous-flux-"))
    saved = []
    committed = False

    def commit():
        nonlocal committed
        check_targets(obs)
        for name in FILES:
            make_readable(obs / name)
        committed = True

    try:
        for name in FILES:
            if (obs / name).exists():
                (obs / name).rename(backup / name)
                saved.append(name)
        try:
            yield commit
        finally:
            if not committed:
                check_targets(obs)
                for name in FILES:
                    (obs / name).unlink(missing_ok=True)
    finally:
        for name in saved:
            if committed:
                (backup / name).unlink()
            else:
                (backup / name).replace(obs / name)
        backup.rmdir()
