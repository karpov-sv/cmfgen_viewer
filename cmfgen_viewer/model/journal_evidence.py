"""Match runner metadata to the native output currently displayed by the UI."""

import json
import re
from datetime import datetime
from pathlib import Path


def _read_report(path):
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError('Oversized runner report')
    report = json.loads(path.read_text())
    if not isinstance(report, dict):
        raise ValueError('Invalid runner report')
    return report


EXCERPT_MARKER = b'[... middle of large diagnostic log omitted ...]'
MAX_JOURNALS = 200


def _tail(path):
    with path.open('rb') as stream:
        stream.seek(max(0, path.stat().st_size - 4096))
        return stream.read()


def _output_match(live, archived, live_tail):
    """'exact', 'excerpt' (needs the run's time window), or None.

    Recovery copies preserve mtime (copy2), also through an automatic
    rollback's restore. Large logs are excerpted with an omission marker
    instead. A timestamp alone cannot associate different runs, so the
    tails must agree too.
    """
    if not live_tail or _tail(archived) != live_tail:
        return None
    if live.stat().st_mtime_ns == archived.stat().st_mtime_ns:
        return 'exact'
    size = archived.stat().st_size
    if size >= live.stat().st_size:
        return None
    with archived.open('rb') as stream:
        stream.seek(max(0, size // 2 - 256))
        return 'excerpt' if EXCERPT_MARKER in stream.read(512) else None


def _within_run(live, result):
    try:
        started = datetime.fromisoformat(result['started_at']).timestamp()
        finished = datetime.fromisoformat(result['finished_at']).timestamp()
    except (KeyError, ValueError, TypeError):
        return False
    return started <= live.stat().st_mtime <= finished


def matching_runner_run(model: Path, stage: str):
    """The newest executed journal of a stage whose final output is the live one.

    Older journals are searched too: an automatic rollback restores an
    earlier accepted output after newer attempts. Preflight-only journals
    and other stages never match, and an output written by an external
    invocation matches none, which falls back to native detection.
    """
    filename = 'OUTGEN' if stage == 'main' else 'OUT_FLUX'
    live = model / filename if stage == 'main' else model / 'obs' / filename
    try:
        if live.is_symlink() or not live.is_file():
            return None
        live_tail = _tail(live)
        journals = sorted((model / '.cmfgen-runs').iterdir(), reverse=True)[:MAX_JOURNALS]
    except OSError:
        return None
    for journal in journals:
        try:
            if journal.is_symlink() or not journal.is_dir():
                continue
            # Compare outputs before loading (potentially large) reports.
            matches = {}
            for archived in journal.glob(f'*/{filename}'):
                kind = _output_match(live, archived, live_tail)
                if kind:
                    matches[archived.parent.name] = kind
            if not matches:
                continue
            result = _read_report(journal / 'result.json')
            if result.get('stage') != stage:
                continue
            steps = result.get('passes', [])
            if not isinstance(steps, list) or not all(isinstance(step, dict) for step in steps):
                continue
            executed = [step for step in steps if step.get('pid') or 'returncode' in step]
            # Never resolve pass paths supplied by arbitrary report contents.
            kind = matches.get(executed[-1].get('id')) if executed else None
            if kind is None or (kind == 'excerpt' and not _within_run(live, result)):
                continue
            plan = _read_report(journal / 'plan.json')
            if (plan.get('stage') != stage or not isinstance(plan.get('passes'), list)
                    or not all(isinstance(step, dict) for step in plan['passes'])):
                continue
            return {'journal': journal, 'plan': plan, 'result': result}
        except (OSError, ValueError, TypeError):
            continue
    return None


def _same_path(first, second):
    try:
        return Path(str(first)).resolve() == Path(str(second)).resolve()
    except (OSError, RuntimeError):
        return False


def _bound_process(processes, pid, plan, result, report_mtime):
    """The detected process that is this journal's running pass, or None.

    It must be one of the native processes detected in this model's
    workspace, run the planned executable from the planned directory, and
    have started within the run: after it began and no later than the
    journal recorded its PID. A reused PID started later does not match.
    """
    if type(pid) is not int or pid <= 0:
        return None
    try:
        started = datetime.fromisoformat(result['started_at']).timestamp()
    except (KeyError, ValueError, TypeError):
        return None
    for process in processes or ():
        if process.get('pid') != pid:
            continue
        command = (process.get('arguments') or [process.get('command') or ''])[0]
        start = process.get('start_epoch')
        # Detection already required the process to work in this model's workspace;
        # a recorded working directory must still be the planned one.
        cwd_ok = not process.get('cwd') or _same_path(process['cwd'], plan.get('cwd', ''))
        if (_same_path(command, plan.get('executable', '')) and cwd_ok
                and isinstance(start, (int, float)) and started - 2 <= start <= report_mtime + 2):
            return process
    return None


def active_runner_run(model: Path, stage: str, processes, workspace: Path):
    """The stage's newest journal whose running pass is one of the ``processes`` detected in ``workspace``.

    Until a pass finishes, its output is not archived, so matching_runner_run
    cannot identify the run; the detected native process can.
    """
    try:
        journals = sorted((model / '.cmfgen-runs').iterdir(), reverse=True)[:MAX_JOURNALS]
    except OSError:
        return None
    for journal in journals:
        try:
            if journal.is_symlink() or not journal.is_dir() or not (journal / 'plan.json').is_file():
                continue
            result = _read_report(journal / 'result.json')
            if result.get('stage') != stage:
                continue
            steps = result.get('passes', [])
            if (result.get('status') != 'running' or not isinstance(steps, list) or not steps or
                    not all(isinstance(step, dict) for step in steps) or steps[-1].get('status') != 'running'):
                return None
            plan = _read_report(journal / 'plan.json')
            if (plan.get('stage') != stage or not isinstance(plan.get('passes'), list)
                    or not all(isinstance(step, dict) for step in plan['passes'])
                    or not _same_path(plan.get('cwd', ''), workspace)):
                return None
            mtime = (journal / 'result.json').stat().st_mtime
            if _bound_process(processes, steps[-1].get('pid'), plan, result, mtime) is None:
                return None
            return {'journal': journal, 'plan': plan, 'result': result}
        except (OSError, ValueError, TypeError):
            return None
    return None


NUM_ITS_PATTERN = re.compile(r"^\s*(\d+)\s+\[NUM_ITS\]", re.MULTILINE)


def effective_iterations(evidence) -> int | None:
    """NUM_ITS the matched main run actually used: its pass control, else its archived IN_ITS.

    The runner applies --iterations as a temporary IN_ITS override and then
    restores the saved file, so the model's own IN_ITS may say otherwise.
    """
    journal = evidence['journal']
    for control in (journal / 'main' / 'IN_ITS', journal / 'inputs' / 'IN_ITS'):
        try:
            match = NUM_ITS_PATTERN.search(control.read_text(errors='replace')[:256 * 1024])
        except OSError:
            continue
        if match:
            return int(match.group(1))
    return None


def runner_flux_outputs(evidence):
    """Accept only literal, model-local product names from a runner plan."""
    outputs = []
    for step in evidence['plan']['passes']:
        if not isinstance(step, dict):
            return None
        name = step.get('output')
        if not isinstance(name, str) or not name:
            return None
        relative = Path(name)
        if relative.is_absolute() or '..' in relative.parts or '$' in name:
            return None
        outputs.append(relative.as_posix())
    return outputs if outputs and len(set(outputs)) == len(outputs) else None
