"""Native process discovery shared by runtime panels and model write guards."""

import os
from pathlib import Path
import re
import time

try:
    import psutil
except ImportError:  # Missing dependencies must never imply an idle workspace.
    psutil = None

PROGRAM_RE = re.compile(r"^(?:cmfgen[\w.-]*|cmf_flux[\w.-]*|main_lte[\w.-]*|wind_hyd[\w.-]*|rev_rvsig[\w.-]*|"
                        r"(?:batch|batch_ins|batobs|bat_ins|ltebat)\.sh)$", re.I)
SHELL_NAMES = {"sh", "bash", "zsh", "csh", "tcsh", "dash", "ksh"}


def snapshot_native_processes(*, now_epoch=None):
    """Walk host processes once and keep every native candidate in enumeration order.

    Status pages that inspect several workspaces can share one snapshot; write
    guards take a fresh one immediately before each check.
    """
    entries = []
    if psutil is None:
        return tuple(entries) + ({"kind": "unavailable",
                                  "message": "Process visibility is unavailable; install the psutil dependency."},)
    now = time.time() if now_epoch is None else now_epoch
    try:
        for process in psutil.process_iter(["name", "cmdline", "status"], ad_value=None):
            if process.pid == os.getpid():
                continue
            info = process.info
            if info.get("status") in {psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD}:
                continue
            name, arguments = info.get("name"), info.get("cmdline")
            # Paths passed as data (e.g. --working-dir cmfgen_viewer) are not executables.
            candidates = [name, (arguments or [None])[0]]
            if name in SHELL_NAMES and arguments:
                script = next((arg for arg in arguments[1:] if not arg.startswith("-")), None)
                candidates.append(script)
            names = [Path(arg).name for arg in candidates if arg]
            if not any(PROGRAM_RE.fullmatch(arg) for arg in names):
                if (name is None and arguments is None) or (name in SHELL_NAMES and arguments is None):
                    try:
                        # Empty cached fields can describe a process that exited
                        # during enumeration, rather than denied visibility.
                        if not process.is_running():
                            continue
                        if info.get("status") is None and process.status() in {psutil.STATUS_ZOMBIE, psutil.STATUS_DEAD}:
                            continue
                    except psutil.NoSuchProcess:
                        continue
                    except (psutil.AccessDenied, OSError, ValueError):
                        pass  # A still-unidentified process remains unsafe.
                    entries.append({"kind": "unidentified",
                                    "message": f"Cannot identify process {process.pid}; model activity is uncertain."})
                continue
            try:
                # Check PID identity before using a cached process_iter object.
                if not process.is_running():
                    continue
                data = process.as_dict(attrs=["cwd", "create_time", "cpu_times", "memory_info",
                                              "num_threads", "ppid"], ad_value=None)
                if not data.get("cwd"):
                    entries.append({"kind": "problem", "names": names, "message":
                                    f"Cannot inspect working directory of process {process.pid}; model activity is uncertain."})
                    continue
                cwd = Path(data["cwd"]).resolve()
                cpu = data.get("cpu_times")
                memory = data.get("memory_info")
                start = data.get("create_time")
                entries.append({"kind": "process", "names": names, "cwd": cwd, "state_known": info.get("status") is not None,
                                "message": f"Cannot inspect state of process {process.pid}; model activity is uncertain.",
                                "record": {
                    "pid": process.pid, "ppid": data.get("ppid"),
                    "name": name or names[0], "arguments": arguments or [],
                    "command": " ".join(arguments or [name or names[0]]), "cwd": str(cwd),
                    "state": info.get("status") or "unknown",
                    "start_epoch": start, "elapsed_seconds": max(0, now - start) if start else None,
                    "cpu_seconds": cpu.user + cpu.system if cpu else None,
                    "rss_bytes": memory.rss if memory else None, "threads": data.get("num_threads"),
                }})
            except psutil.NoSuchProcess:
                continue  # Exited during inspection (includes ZombieProcess).
            except (psutil.AccessDenied, OSError, ValueError):
                entries.append({"kind": "problem", "names": names,
                                "message": f"Cannot inspect process {process.pid}; model activity is uncertain."})
    except (psutil.Error, OSError):
        entries.append({"kind": "unavailable",
                        "message": "Process visibility is unavailable; cannot establish that the model is idle."})
    return tuple(entries)


def scan_model_processes(target_dir: Path, *, recursive=False, tokens=None, now_epoch=None, snapshot=None):
    """Return matching processes and uncertainty; never infer idle from denied reads.

    Without a snapshot the host is walked now. Uncertainty about processes of
    other native programs is reported only when no program tokens are given.
    """
    if snapshot is None:
        snapshot = snapshot_native_processes(now_epoch=now_epoch)
    records, uncertainties = [], []
    target = target_dir.expanduser().resolve()
    for entry in snapshot:
        if entry["kind"] in {"unidentified", "unavailable"}:
            uncertainties.append(entry["message"])
            continue
        if tokens and not any(token in arg.lower() for arg in entry["names"] for token in tokens):
            continue
        if entry["kind"] == "problem":
            uncertainties.append(entry["message"])
            continue
        cwd = entry["cwd"]
        if cwd != target and not (recursive and target in cwd.parents):
            continue
        if not entry["state_known"]:
            uncertainties.append(entry["message"])
        records.append(dict(entry["record"]))
    return records, list(dict.fromkeys(uncertainties))
