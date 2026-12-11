"""Rolling full recovery snapshots that automatic mode restores on rollback."""
import shutil
import uuid

from .hydro import NATIVE_CONTROLS
from ...core.errors import RunnerError
from ...core.file_io import publish_product, write_json_report
from ...core.file_snapshot import snapshot
from ...core.workflow_permissions import copy_readable, mkdir_readable, open_readable
from ...model.checkpoint_state import RESTART_FILES
from ...model.recovery_files import retire_recovery

RECOVERY_NAMES = (*RESTART_FILES, *NATIVE_CONTROLS, 'ADJUST_CORRECTIONS', 'MODEL', 'RVTJ', 'MOD_SUM',
                  'OUTGEN', 'CORRECTION_SUM', 'CORRECTION_LINK')


def check_safe_file(path):
    """Refuse symlinks, non-regular files and hard-linked files in automatic mode."""
    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
        raise RunnerError(f'Unsafe automatic-mode file: {path}')


def capture_recovery(model, journal, previous=None):
    """Commit a new rolling recovery snapshot before removing its predecessor."""
    paths = [model/n for n in RECOVERY_NAMES]
    for path in paths:
        check_safe_file(path)
    size = sum(p.stat().st_size for p in paths if p.exists())
    if shutil.disk_usage(model).free < size + 64*1024**2:
        raise RunnerError('Insufficient disk space for the full automatic recovery snapshot')
    target = journal / ('recovery-' + uuid.uuid4().hex[:8])
    mkdir_readable(target)
    present = []
    try:
        for path in paths:
            if path.exists():
                copy_readable(path, target/path.name)
                present.append(path.name)
    except BaseException:
        shutil.rmtree(target, ignore_errors=True)
        raise
    write_json_report(journal/'recovery.json', {'directory': target.name, 'present_files': present})
    if previous:
        try:
            shutil.rmtree(previous)
        except OSError as exc:
            # The new snapshot is already committed; do not report the old
            # (possibly partly removed) directory as the recovery checkpoint.
            try:
                with open_readable(journal/'recovery-cleanup.log', 'a') as stream:
                    stream.write(f'Could not remove superseded {previous}: {exc}\n')
            except OSError:
                pass  # recovery.json still identifies the committed snapshot.
    return target


def restore_recovery(model, recovery, *, report_directory=None):
    report = (report_directory or recovery.parent) / ('restore-' + uuid.uuid4().hex[:8] + '.json')
    caches = [model/name for name in ('BAMAT', 'BAMATPNT', 'EDDFACTOR', 'EDDFACTOR_INFO')]
    record = {'snapshot': str(recovery), 'status': 'planned',
              'files': list(RECOVERY_NAMES), 'invalidated_caches': []}
    for path in caches:
        check_safe_file(path)
        if path.exists():
            record['invalidated_caches'].append(snapshot(path))
    write_json_report(report, record)
    for name in RECOVERY_NAMES:
        destination = model/name
        check_safe_file(destination)
        source = recovery/name
        if source.exists():
            publish_product(source, destination)
        else:
            destination.unlink(missing_ok=True)
    # A failed attempt may have replaced caches for a later population state.
    # Regenerate them rather than mixing them with the restored checkpoint.
    for path in caches:
        if path.exists():
            retire_recovery(path, recovery/('invalidated-' + path.name))
    record['status'] = 'restored'
    write_json_report(report, record)
