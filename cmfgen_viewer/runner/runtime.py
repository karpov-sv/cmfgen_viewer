"""Read-only process and file-progress monitoring for external CMFGEN runs."""

from __future__ import annotations

from datetime import datetime
import os
from pathlib import Path
import re
import time

from ..model.process_monitor import scan_model_processes, snapshot_native_processes
from ..formats.tokens import parse_float_token
from .run_diagnostics import diagnose_flux_run, diagnose_main_run
from .journal_evidence import active_runner_run, matching_runner_run, runner_flux_outputs


PROCESS_TOKENS = {
    "main": ("cmfgen", "batch.sh"),
    "flux": ("cmf_flux", "batobs.sh", "bat_ins.sh", "batch.sh"),
    "lte": ("main_lte", "ltebat"),
    "hydro": ("wind_hyd",),
}
PROCESS_LABELS = {
    "main": "CMFGEN",
    "flux": "CMF_FLUX",
    "lte": "LTE",
    "hydro": "Hydro structure",
}
PROCESS_STATES = {
    "R": "running",
    "S": "sleeping",
    "D": "waiting for I/O",
    "T": "stopped",
    "t": "tracing stop",
    "Z": "zombie",
    "X": "dead",
    "I": "idle",
}


def _format_duration(seconds: float) -> str:
    total = max(0, int(seconds))
    days, remainder = divmod(total, 86400)
    hours, remainder = divmod(remainder, 3600)
    minutes, secs = divmod(remainder, 60)
    if days:
        return f"{days}d {hours:02d}:{minutes:02d}:{secs:02d}"
    return f"{hours:02d}:{minutes:02d}:{secs:02d}"


def _format_memory(size_bytes: int) -> str:
    value = float(max(0, size_bytes))
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if value < 1024 or unit == "TB":
            return f"{value:.1f} {unit}" if unit != "B" else f"{int(value)} B"
        value /= 1024
    return f"{size_bytes} B"


def _read_tail(path: Path, limit: int = 2 * 1024 * 1024) -> str:
    try:
        size = path.stat().st_size
        with path.open("rb") as handle:
            if size > limit:
                handle.seek(size - limit)
                handle.readline()
            payload = handle.read(limit)
    except OSError:
        return ""
    return payload.decode("utf-8", errors="replace")


def read_from_latest_marker(path: Path, marker: bytes) -> tuple[str, bool]:
    """Read the latest appended run, locating its boundary without loading old runs."""
    chunk_size = 256 * 1024
    try:
        size = path.stat().st_size
        marker_offset: int | None = None
        with path.open("rb") as handle:
            end = size
            right_prefix = b""
            while end > 0:
                start = max(0, end - chunk_size)
                handle.seek(start)
                chunk = handle.read(end - start)
                combined = chunk + right_prefix
                index = combined.rfind(marker)
                if index >= 0:
                    marker_offset = start + index
                    break
                right_prefix = chunk[: max(0, len(marker) - 1)]
                end = start
            if marker_offset is None:
                return _read_tail(path), False
            handle.seek(marker_offset)
            payload = handle.read()
    except OSError:
        return "", False
    return payload.decode("utf-8", errors="replace"), True


def _proc_uptime(proc_root: Path) -> float:
    try:
        return float((proc_root / "uptime").read_text(encoding="ascii").split()[0])
    except (OSError, ValueError, IndexError):
        return 0.0


def _process_record(
    process_dir: Path,
    *,
    target_dir: Path,
    tokens: tuple[str, ...],
    uptime: float,
    now_epoch: float,
    clock_ticks: int,
) -> dict[str, object] | None:
    try:
        cwd = Path(os.readlink(process_dir / "cwd")).resolve()
        if cwd != target_dir:
            return None
        command_bytes = (process_dir / "cmdline").read_bytes()
        command = command_bytes.replace(b"\x00", b" ").decode("utf-8", errors="replace").strip()
        comm = (process_dir / "comm").read_text(encoding="utf-8", errors="replace").strip()
        searchable = f"{comm} {command}".lower()
        if not any(token in searchable for token in tokens):
            return None
        stat_text = (process_dir / "stat").read_text(encoding="ascii", errors="replace")
        stat_fields = stat_text.rsplit(") ", 1)[1].split()
        state_code = stat_fields[0]
        ppid = int(stat_fields[1])
        cpu_seconds = (int(stat_fields[11]) + int(stat_fields[12])) / clock_ticks
        start_ticks = int(stat_fields[19])
        elapsed = max(0.0, uptime - start_ticks / clock_ticks)
        start_epoch = now_epoch - elapsed
        rss_bytes = 0
        threads = 0
        for line in (process_dir / "status").read_text(
            encoding="utf-8", errors="replace"
        ).splitlines():
            if line.startswith("VmRSS:"):
                rss_bytes = int(line.split()[1]) * 1024
            elif line.startswith("Threads:"):
                threads = int(line.split()[1])
    except (OSError, ValueError, IndexError):
        return None
    return {
        "pid": int(process_dir.name),
        "ppid": ppid,
        "name": comm,
        "command": command or comm,
        "state": PROCESS_STATES.get(state_code, state_code),
        "state_code": state_code,
        "elapsed_seconds": elapsed,
        "elapsed": _format_duration(elapsed),
        "cpu_seconds": cpu_seconds,
        "cpu_time": _format_duration(cpu_seconds),
        "cpu_percent": round(100.0 * cpu_seconds / elapsed, 1) if elapsed > 0 else 0.0,
        "rss_bytes": rss_bytes,
        "rss": _format_memory(rss_bytes),
        "threads": threads,
        "started_at": datetime.fromtimestamp(start_epoch).astimezone().strftime(
            "%Y-%m-%d %H:%M:%S %Z"
        ),
        "start_epoch": start_epoch,
    }


def _native_workflow_processes(target_dir, kind, now_epoch=None, snapshot=None):
    tokens = PROCESS_TOKENS.get(kind)
    if tokens is None:
        return [], []
    records, uncertainties = scan_model_processes(target_dir, tokens=tokens, now_epoch=now_epoch, snapshot=snapshot)
    for record in records:
        elapsed, cpu, start = record["elapsed_seconds"], record["cpu_seconds"], record["start_epoch"]
        record.update({
            "state_code": record["state"],
            "elapsed": _format_duration(elapsed) if elapsed is not None else "—",
            "cpu_time": _format_duration(cpu) if cpu is not None else "—",
            "cpu_percent": round(100 * cpu / elapsed, 1) if elapsed and cpu is not None else "—",
            "rss": _format_memory(record["rss_bytes"]) if record["rss_bytes"] is not None else "—",
            "threads": record["threads"] if record["threads"] is not None else "—",
            "started_at": datetime.fromtimestamp(start).astimezone().strftime("%Y-%m-%d %H:%M:%S %Z") if start else "—",
        })
    records.sort(key=lambda item: (".exe" not in str(item["command"]).lower(), int(item["pid"])))
    return records, uncertainties


def find_workflow_processes(
    target_dir: Path,
    kind: str,
    *,
    proc_root: Path | None = None,
    now_epoch: float | None = None,
) -> list[dict[str, object]]:
    if proc_root is None:
        return _native_workflow_processes(target_dir, kind, now_epoch)[0]
    tokens = PROCESS_TOKENS.get(kind)
    if tokens is None:
        return []
    target = target_dir.expanduser().resolve()
    uptime = _proc_uptime(proc_root)
    now = time.time() if now_epoch is None else now_epoch
    try:
        clock_ticks = int(os.sysconf("SC_CLK_TCK"))
    except (OSError, ValueError):
        clock_ticks = 100
    try:
        process_dirs = [path for path in proc_root.iterdir() if path.name.isdigit()]
    except OSError:
        return []
    records = [
        record
        for path in process_dirs
        if (
            record := _process_record(
                path,
                target_dir=target,
                tokens=tokens,
                uptime=uptime,
                now_epoch=now,
                clock_ticks=clock_ticks,
            )
        )
        is not None
    ]
    records.sort(key=lambda item: (".exe" not in str(item["command"]).lower(), int(item["pid"])))
    return records


def _control_integer(path: Path, key: str) -> int | None:
    text = _read_tail(path, limit=256 * 1024)
    match = re.search(rf"^\s*(\d+)\s+\[{re.escape(key)}\]", text, flags=re.MULTILINE)
    return int(match.group(1)) if match else None


def completed_main_iterations(started: int, latest_iteration_output: str) -> int:
    """Count prior steps plus the latest step once its solver has returned."""
    last_completed = bool(re.search(r"Maximm changes .*? is\s+\S+", latest_iteration_output))
    return max(0, started - 1) + int(last_completed)


def _main_progress(target_dir: Path) -> dict[str, object] | None:
    output, run_boundary_found = read_from_latest_marker(
        target_dir / "OUTGEN",
        b"Model started on:",
    )
    iterations = list(re.finditer(r"Current great iteration count is\s+(\d+)", output))
    if not iterations:
        iterations = list(re.finditer(r"\(iteration\s+(\d+)\)", output, flags=re.IGNORECASE))
    if not iterations:
        return None
    global_iteration = int(iterations[-1].group(1))
    current = len(iterations) if run_boundary_found else global_iteration
    requested = _control_integer(target_dir / "IN_ITS", "NUM_ITS")
    evidence = matching_runner_run(target_dir, 'main')
    if evidence:
        journal = evidence['journal']
        for control in (journal / 'main' / 'IN_ITS', journal / 'inputs' / 'IN_ITS'):
            effective = _control_integer(control, 'NUM_ITS')
            if effective is not None:
                requested = effective
                break
    # A great-iteration marker announces the start, not completion. Starting the
    # next iteration confirms the previous one; the solver return marks the last
    # recorded step complete even before another iteration starts.
    last_iteration_output = output[iterations[-1].end():]
    completed = completed_main_iterations(current, last_iteration_output)
    percent = min(100.0, 100.0 * completed / requested) if requested and requested > 0 else None
    metrics: list[dict[str, str]] = [
        {
            "label": "Current run iteration" if run_boundary_found else "Current iteration",
            "value": str(current),
        }
    ]
    metrics.append({"label": "Completed iterations", "value": str(completed)})
    if run_boundary_found:
        metrics.append({"label": "Global great iteration", "value": str(global_iteration)})
    if requested is not None:
        metrics.append({"label": "Requested iterations", "value": str(requested)})
    luminosities = re.findall(
        r"Luminosity of star .*? is:\s*(\S+)\s+(\S+)", output, flags=re.IGNORECASE
    )
    if luminosities:
        generated = parse_float_token(luminosities[-1][0])
        target = parse_float_token(luminosities[-1][1])
        if generated is not None and target not in {None, 0.0}:
            difference = 100.0 * (generated - target) / abs(target)
            metrics.append({"label": "Luminosity difference", "value": f"{difference:+.4g}%"})
    changes = re.findall(r"Maximm changes .*? is\s+(\S+)", output)
    if changes:
        parsed = parse_float_token(changes[-1])
        if parsed is not None:
            metrics.append({"label": "Latest maximum change", "value": f"{parsed:.6g}"})
    return {
        "label": "CMFGEN iterations",
        "current": current,
        "completed": completed,
        "maximum": requested,
        "percent": round(percent, 1) if percent is not None else None,
        "detail": (
            f"Run iteration {current} of {requested} requested"
            if run_boundary_found and requested is not None
            else f"Run iteration {current}"
            if run_boundary_found
            else f"Iteration {current} of {requested} requested"
            if requested is not None
            else f"Iteration {current}"
        ),
        "estimated": True,
        "metrics": metrics,
    }


def _lte_progress(target_dir: Path) -> dict[str, object] | None:
    output = _read_tail(target_dir / "OUTLTE")
    totals = re.findall(r"Number of frequencies is\s+(\d+)", output)
    counter_text = _read_tail(target_dir / "ML_COUNTER", limit=256 * 1024)
    counters = re.findall(r"\d+", counter_text)
    if not totals or not counters:
        return None
    total = int(totals[-1])
    current = int(counters[-1])
    percent = min(100.0, 100.0 * current / total) if total > 0 else None
    return {
        "label": "LTE frequency integration",
        "current": current,
        "maximum": total,
        "percent": round(percent, 1) if percent is not None else None,
        "detail": f"Frequency {current:,} of {total:,}",
        "estimated": True,
        "metrics": [],
    }


def _hydro_progress(target_dir: Path) -> dict[str, object] | None:
    output = _read_tail(target_dir / "RVSIG_COL_NEW", limit=512 * 1024)
    expected_match = re.search(r"^\s*(\d+)\s*!\s*Number of depth points", output, re.MULTILINE)
    indices = re.findall(r"^\s*\S+\s+\S+\s+\S+\s+\S+\s+(\d+)\s*$", output, re.MULTILINE)
    if expected_match is None or not indices:
        return None
    expected = int(expected_match.group(1))
    current = int(indices[-1])
    percent = min(100.0, 100.0 * current / expected) if expected > 0 else None
    return {
        "label": "Hydro output grid",
        "current": current,
        "maximum": expected,
        "percent": round(percent, 1) if percent is not None else None,
        "detail": f"Depth point {current} of {expected}",
        "estimated": True,
        "metrics": [],
    }


def _cmf_flux_invocation_count(target_dir: Path) -> int | None:
    count = 0
    invocation_pattern = re.compile(
        r"^\s*(?:\$PROG_CMF_OBS|\S*cmf_flux(?:\.exe)?)\s+<\s*\S+",
        flags=re.IGNORECASE | re.MULTILINE,
    )
    for name in ("bat_ins.sh", "batobs.sh"):
        script = _read_tail(target_dir / name, limit=512 * 1024)
        count += len(invocation_pattern.findall(script))
    return count or None


def _fresh_flux_outputs(target_dir: Path, anchor: float | None, names=None) -> list[str]:
    if names is not None:
        current = []
        for name in names:
            path = target_dir / name
            try:
                if path.is_file() and (anchor is None or path.stat().st_mtime + 2.0 >= anchor):
                    current.append(name)
            except OSError:
                continue
        return current
    scripts = [
        _read_tail(target_dir / name, limit=512 * 1024)
        for name in ("bat_ins.sh", "batobs.sh")
    ]
    names: list[str] = []
    move_pattern = re.compile(
        r"^\s*mv(?:\s+-\S+)*\s+OBSFRAME\s+([^\s#;&]+)",
        flags=re.IGNORECASE | re.MULTILINE,
    )
    for script in scripts:
        for match in move_pattern.finditer(script):
            name = match.group(1).strip("'\"")
            relative = Path(name)
            if (
                name
                and not relative.is_absolute()
                and ".." not in relative.parts
                and "$" not in name
                and name not in names
            ):
                names.append(name)

    current: list[str] = []
    for name in names:
        path = target_dir.joinpath(*Path(name).parts)
        try:
            modified = path.stat().st_mtime
        except OSError:
            continue
        if anchor is None or modified + 2.0 >= anchor:
            current.append(name)
    return current


def _flux_is_superseded_by_main(target_dir: Path) -> bool:
    main_times: list[float] = []
    for name in ("OUTGEN", "MOD_SUM"):
        try:
            main_times.append((target_dir.parent / name).stat().st_mtime)
        except OSError:
            pass
    if not main_times:
        return False

    flux_times: list[float] = []
    for path in (target_dir / "OUT_FLUX", *target_dir.glob("obs_fin*"), target_dir / "obs_cont"):
        try:
            flux_times.append(path.stat().st_mtime)
        except OSError:
            pass
    return not flux_times or max(main_times) > max(flux_times)


def _flux_progress(target_dir: Path, *, active: bool = False, processes=None) -> dict[str, object] | None:
    if not active and _flux_is_superseded_by_main(target_dir):
        return None
    log_path = target_dir / "batobs.log"
    log = _read_tail(log_path, limit=512 * 1024)
    output_path = target_dir / "OUT_FLUX"
    try:
        # Native output newer than the legacy log means another launcher has
        # run CMF_FLUX since that log was written.  Do not combine two runs.
        if log_path.stat().st_mtime < output_path.stat().st_mtime:
            log = ""
    except OSError:
        pass
    starts = re.findall(
        r"PID of\s+.*?cmf_flux(?:\.exe)?\s+is:\s*\d+",
        log,
        flags=re.IGNORECASE,
    )
    finishes = re.findall(r"Program finished on:", log, flags=re.IGNORECASE)
    started = len(starts)
    log_completed = min(len(finishes), started)
    total = _cmf_flux_invocation_count(target_dir)
    evidence = matching_runner_run(target_dir.parent, 'flux')
    bound = False
    if evidence is None and active and processes:
        # A running pass is not archived yet; its detected process identifies the run.
        evidence = active_runner_run(target_dir.parent, 'flux', processes, target_dir)
        bound = evidence is not None
    runner_outputs = runner_flux_outputs(evidence) if evidence else None
    if runner_outputs:
        total = len(runner_outputs)
        log = ''
        started = log_completed = 0
        starts = finishes = []
    anchor_paths = [
        target_dir / name
        for name in ("CMF_FLUX_PARAM_INIT", "IN_FILE", "RVTJ", "MODEL")
    ]
    if not runner_outputs:
        anchor_paths.extend(target_dir / name for name in ('batobs.sh', 'bat_ins.sh'))
    anchor_paths.extend(target_dir.parent / name for name in ("RVTJ", "MODEL", "MOD_SUM"))
    anchor_times: list[float] = []
    for path in anchor_paths:
        try:
            anchor_times.append(path.stat().st_mtime)
        except OSError:
            pass
    current_outputs = _fresh_flux_outputs(target_dir, max(anchor_times) if anchor_times else None, runner_outputs)

    output = _read_tail(output_path, limit=512 * 1024)
    native_finished = bool(re.search(r"CMF_FLUX has finished", output, flags=re.IGNORECASE))
    if not starts and not finishes and not output and not current_outputs and not runner_outputs:
        return None

    has_log_history = bool(starts or finishes)
    completed = log_completed if has_log_history else len(current_outputs)
    if runner_outputs:
        succeeded = {step.get('id') for step in evidence['result']['passes'] if step.get('status') == 'succeeded'}
        completed = sum(step.get('id') in succeeded and step['output'] in current_outputs
                        for step in evidence['plan']['passes'])
    if total is not None:
        completed = min(completed, total)
    running_pass = started if started > log_completed else None
    if active and running_pass is None:
        running_pass = min(completed + 1, total) if total else completed + 1
    if running_pass is not None:
        detail = (
            f"CMF_FLUX pass {running_pass} of {total} running"
            if total is not None
            else f"CMF_FLUX pass {running_pass} running"
        )
    elif has_log_history or runner_outputs:
        detail = (
            f"Completed {completed} of {total} CMF_FLUX passes"
            if total is not None
            else f"Completed {completed} CMF_FLUX passes"
        )
    elif total is not None:
        detail = f"Detected {completed} of {total} current CMF_FLUX spectra"
    elif native_finished:
        detail = "Latest native CMF_FLUX invocation completed"
    else:
        detail = "Native CMF_FLUX output is available"
    percent = 100.0 * completed / total if total and total > 0 else None
    metrics: list[dict[str, str]] = [
        {
            "label": "Completed passes" if has_log_history or runner_outputs else "Current spectra",
            "value": f"{completed} of {total}" if total is not None else str(completed),
        }
    ]

    control_path = target_dir / "CMF_FLUX_PARAM"
    try:
        output_is_current = output_path.stat().st_mtime >= control_path.stat().st_mtime
    except OSError:
        output_is_current = output_path.is_file()
    if output_is_current:
        loops = re.findall(r"LS loop\s*(\d+)\s+is finished", output, flags=re.IGNORECASE)
        if loops:
            metrics.append({"label": "Latest LS loop", "value": loops[-1]})
        if native_finished:
            metrics.append({"label": "Native status", "value": "Finished"})

    control = _read_tail(control_path, limit=256 * 1024)
    turbulence = re.search(r"^\s*(\S+)\s+\[VTURB_FIX\]", control, flags=re.MULTILINE)
    if turbulence:
        metrics.append({"label": "VTURB_FIX", "value": turbulence.group(1)})
    return {
        "label": "CMF_FLUX passes",
        "current": completed,
        "maximum": total,
        "percent": round(percent, 1) if percent is not None else None,
        "detail": detail,
        "estimated": True,
        "metrics": metrics,
        # Bound to the running process itself, so an OUT_FLUX not yet
        # rewritten by a just-started pass does not void it. Completed
        # journals keep the freshness screening.
        "bound_to_active_run": bound,
    }


def inspect_workflow_runtime(
    target_dir: Path,
    kind: str,
    *,
    proc_root: Path | None = None,
    now_epoch: float | None = None,
    snapshot=None,
) -> dict[str, object]:
    """Describe native workflow processes; ``snapshot`` shares a process walk."""
    uncertainties = []
    if proc_root is None:
        if snapshot is None:
            snapshot = snapshot_native_processes(now_epoch=now_epoch)
        processes, uncertainties = _native_workflow_processes(target_dir, kind, now_epoch, snapshot)
        monitoring_available = not uncertainties
    else:
        monitoring_available = _proc_uptime(proc_root) > 0
        if monitoring_available:
            try:
                with os.scandir(proc_root):
                    pass
            except OSError:
                monitoring_available = False
        processes = find_workflow_processes(target_dir, kind, proc_root=proc_root, now_epoch=now_epoch)
    main_processes_active = bool(processes)
    flux_processes: list[dict[str, object]] = []
    phase = kind
    progress_target = target_dir
    if kind == "main":
        flux_dir = target_dir / "obs"
        if flux_dir.is_dir():
            if proc_root is None:
                flux_processes, flux_uncertainties = _native_workflow_processes(flux_dir, "flux", now_epoch, snapshot)
                uncertainties.extend(flux_uncertainties)
                monitoring_available = not uncertainties
            else:
                flux_processes = find_workflow_processes(flux_dir, "flux", proc_root=proc_root, now_epoch=now_epoch)
        if flux_processes:
            processes.extend(flux_processes)
            processes.sort(key=lambda item: int(item["pid"]))
            phase = "flux"
            progress_target = flux_dir
    progress_reader = {
        "main": _main_progress,
        "flux": _flux_progress,
        "lte": _lte_progress,
        "hydro": _hydro_progress,
    }.get(phase)
    progress = (
        progress_reader(progress_target, active=bool(processes), processes=processes)
        if phase == "flux" and progress_reader is not None
        else progress_reader(progress_target)
        if progress_reader is not None
        else None
    )
    progress_source = {
        "main": target_dir / "OUTGEN",
        "flux": progress_target / "OUT_FLUX",
        "lte": target_dir / "ML_COUNTER",
        "hydro": target_dir / "RVSIG_COL_NEW",
    }.get(phase)
    if processes and progress is not None and progress_source is not None and not progress.get("bound_to_active_run"):
        try:
            source_mtime = progress_source.stat().st_mtime
        except OSError:
            source_mtime = 0.0
        starts = [item["start_epoch"] for item in processes]
        earliest_start = min(starts) if all(start is not None for start in starts) else None
        if earliest_start is None or source_mtime < earliest_start:
            progress = None
    recorded_progress: list[dict[str, object]] = []
    if kind == "main" and not processes:
        main_progress = progress if phase == "main" else _main_progress(target_dir)
        flux_dir = target_dir / "obs"
        flux_progress = _flux_progress(flux_dir) if flux_dir.is_dir() else None
        if main_progress is not None:
            recorded_progress.append(
                {
                    "phase": "main",
                    "phase_label": PROCESS_LABELS["main"],
                    "progress": main_progress,
                }
            )
        if flux_progress is not None:
            recorded_progress.append(
                {
                    "phase": "flux",
                    "phase_label": PROCESS_LABELS["flux"],
                    "progress": flux_progress,
                }
            )
    diagnostics: list[dict[str, object]] = []
    if kind == "main":
        diagnostics = [
            diagnose_main_run(target_dir, active=main_processes_active),
            diagnose_flux_run(
                target_dir / "obs",
                active=bool(flux_processes),
                main_active=main_processes_active and not flux_processes,
            ),
        ]
    return {
        "kind": kind,
        "label": "Main model workflow" if kind == "main" else PROCESS_LABELS.get(kind, kind),
        "phase": phase,
        "phase_label": PROCESS_LABELS.get(phase, phase),
        "active": bool(processes),
        "monitoring_available": monitoring_available,
        "monitoring_uncertainties": list(dict.fromkeys(uncertainties)),
        "workspace_available": target_dir.is_dir(),
        "processes": processes,
        "progress": progress,
        "recorded_progress": recorded_progress,
        "diagnostics": diagnostics,
        "checked_at": datetime.now().astimezone().strftime("%H:%M:%S"),
    }
