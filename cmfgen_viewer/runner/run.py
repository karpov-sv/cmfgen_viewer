"""Standalone execution, per-pass evidence, and conservative validation."""

import argparse
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import re
import signal
import subprocess
import sys
import tempfile
import time
import uuid

from ..core.workflow_permissions import copy_readable, make_readable, mkdir_readable, open_readable, readable_mode
from ..model.recovery_files import compact_recovery, copy_recovery, retire_recovery, retention_action
from ..model.activity import model_mutation_guard, model_run_reservation
from ..model.initialization import lte_initialization_controls, opacity_lte_seed_controls
from ..model.pop_initialization import pop_initialization_controls, pop_source_evidence
from ..model.control_files import control_occurrences
from ..model.control_patches import TemporaryControl, TemporaryInput
from .native_diagnostics import analyze_main_diagnostics
from .native_crash import macos_crash_evidence
from ..formats.tokens import parse_float_token
from .config import resolve_runner_config
from .cleanup import build_cleanup_plan
from .preparation import build_preparation_plan, run_preparation_plan
from .promotion import build_promotion_plan
from ..core.errors import RunnerError
from ..core.file_snapshot import snapshot
from .recipe import build_run_plan
from ..model.validation import validate_rosseland_table, validate_rvsig_structure, validate_rvtj_core
from ..model.checkpoint_state import RESTART_FILES, inspect_restart, observe_startup
from .output import TerminalOutput
from .status import inspect_model_status

# Launched by file path, never imported here: it needs the Unix-only resource module.
CHILD_SCRIPT = Path(__file__).with_name("child.py")


NATIVE_STAGES = {"test", "main", "lte", "hydro", "flux"}
FILESYSTEM_STAGES = {"prepare-lte", "promote-hydro", "cleanup"}
STAGE_CHOICES = ("prepare-lte", "lte", "hydro", "promote-hydro", "main", "flux", "cleanup", "test")


def _stage_succeeded(stage: str, status: str) -> bool:
    return status == "succeeded" or (stage == "test" and status == "tested")


def write_json_report(path, value):
    descriptor, temporary = tempfile.mkstemp(prefix=".report-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "w") as handle:
            json.dump(value, handle, indent=2)
            handle.write("\n")
        make_readable(Path(temporary))
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_tail(path, limit=1024*1024):
    if not path.is_file():
        return ""
    with path.open("rb") as handle:
        handle.seek(max(0, path.stat().st_size - limit))
        return handle.read(limit).decode(errors="replace")


def write_control_file(path, contents, mode=0o644):
    descriptor, temporary = tempfile.mkstemp(prefix=".runner-control-", dir=path.parent)
    try:
        with os.fdopen(descriptor, "wb") as handle:
            handle.write(contents)
            handle.flush()
            os.fsync(handle.fileno())
        os.chmod(temporary, readable_mode(mode))
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def publish_product(source, destination):
    descriptor, temporary = tempfile.mkstemp(prefix=".runner-product-", dir=destination.parent)
    os.close(descriptor)
    try:
        copy_readable(source, temporary)
        os.replace(temporary, destination)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def _stop(process):
    # Only the process group created by this runner is signalled.
    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        pass
    try:
        process.wait(timeout=3)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.wait(timeout=3)
    # The leader can exit before descendants. Never leave its process group
    # running after cancellation/timeout.
    try:
        os.killpg(process.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass


def _validate(stage, cwd, before):
    required = {"main": ("MOD_SUM", "RVTJ", "MODEL"), "test": ("RVTJ", "MODEL"),
                "lte": ("ROSSELAND_LTE_TAB",), "hydro": ("RVSIG_COL_NEW",),
                "flux": ("OBSFRAME",)}[stage]
    problems = []
    fresh_outputs = {}
    for name in required:
        current = snapshot(cwd / name)
        fresh_outputs[name] = bool(
            current["exists"] and current.get("size") and current != before.get(name)
        )
        if not fresh_outputs[name]:
            problems.append(f"Missing, empty, or unchanged output: {name}")
    if stage in {"main", "test"}:
        if (
            stage == "main"
            and fresh_outputs["MOD_SUM"]
            and "Model Finalized on:" not in read_tail(cwd / "MOD_SUM")
        ):
            problems.append("Missing CMFGEN finalization record")
        if fresh_outputs["RVTJ"]:
            try:
                validate_rvtj_core(cwd / "RVTJ", cwd / "MODEL_SPEC", finite_all=stage == "main")
                # NUM_ITS=0 does not compute opacity/radiation diagnostics or write
                # MOD_SUM. Its acceptance covers only initialized core vectors.
            except (OSError, ValueError, UnicodeError) as exc:
                problems.append(f"Invalid RVTJ: {exc}")
    elif stage == "flux":
        if "CMF_FLUX has finished" not in read_tail(cwd / "OUT_FLUX"):
            problems.append("Missing native CMF_FLUX completion marker")
        if fresh_outputs["OBSFRAME"]:
            try:
                text = (cwd / "OBSFRAME").read_text()
                arrays = []
                for heading in ("Continuum Frequencies", "Observed intensity (Janskys)"):
                    matches = list(re.finditer(r"^[ \t]*" + re.escape(heading) + r"[ \t]*(?:\([ \t]*(\d+)[ \t]*\))?[ \t]*\n", text, re.I | re.M))
                    if len(matches) != 1:
                        raise ValueError(f"Missing or duplicate {heading} vector")
                    match = matches[0]
                    if not arrays and match[1] is None:
                        raise ValueError("Missing continuum frequency count")
                    expected_count = int(match[1]) if match[1] is not None else len(arrays[0])
                    numbers = []
                    for token in text[match.end():].split():
                        number = parse_float_token(token)
                        if number is None:
                            break
                        numbers.append(number)
                    if len(numbers) != expected_count or len(numbers) < 2 or not all(math.isfinite(x) for x in numbers):
                        raise ValueError(f"Truncated/nonfinite {heading} vector")
                    arrays.append(numbers)
                if len(arrays[0]) != len(arrays[1]) or any(x <= 0 for x in arrays[0]):
                    raise ValueError("Invalid spectrum dimensions/frequencies")
            except Exception as exc:
                problems.append(f"Spectrum could not be parsed: {exc}")
    elif stage == "lte":
        if fresh_outputs["ROSSELAND_LTE_TAB"]:
            try:
                validate_rosseland_table(cwd / "ROSSELAND_LTE_TAB")
            except (OSError, ValueError, UnicodeError) as exc:
                problems.append(f"Invalid Rosseland table: {exc}")
    else:
        if fresh_outputs["RVSIG_COL_NEW"]:
            try:
                validate_rvsig_structure(cwd / "RVSIG_COL_NEW", cwd / "MODEL_SPEC")
            except (OSError, ValueError, UnicodeError) as exc:
                problems.append(f"Invalid hydro structure: {exc}")
    return problems


def _progress(stage, cwd):
    filename = "OUTGEN" if stage in {"main", "test"} else "OUTLTE" if stage == "lte" else "WIND_HYD" if stage == "hydro" else "OUT_FLUX"
    text = read_tail(cwd / filename, 128*1024)
    if stage == "lte":
        total = re.findall(r"Number of frequencies is\s+(\d+)", text)
        counter = re.findall(r"\d+", read_tail(cwd / "ML_COUNTER", 2048))
        if total and counter:
            return {"phase": "frequencies", "current": int(counter[-1]), "total": int(total[-1])}
    elif stage == "main":
        from .runtime import completed_main_iterations, read_from_latest_marker

        text, _ = read_from_latest_marker(cwd / "OUTGEN", b"Model started on:")
        counters = list(re.finditer(r"Current great iteration count is\s+(\d+)", text))
        if counters:
            requested = re.findall(
                r"^\s*(\d+)\s+\[NUM_ITS\]",
                read_tail(cwd / "IN_ITS", 64 * 1024),
                re.M,
            )
            if requested and int(requested[-1]) > 0:
                return {
                    "phase": "iterations",
                    "current": completed_main_iterations(len(counters), text[counters[-1].end():]),
                    "total": int(requested[-1]),
                }
            return {"phase": "iteration", "current": int(counters[-1].group(1))}
    elif stage == "hydro":
        text = read_tail(cwd / "RVSIG_COL_NEW", 512*1024)
        expected = re.search(r"^\s*(\d+)\s*!\s*Number of depth points", text, re.M | re.I)
        indices = re.findall(r"^\s*\S+\s+\S+\s+\S+\s+\S+\s+(\d+)\s*$", text, re.M)
        if expected and indices:
            return {"phase": "output depth", "current": int(indices[-1]), "total": int(expected[1])}
    elif stage == "flux":
        counters = re.findall(r"LS loop\s*(\d+)\s+is finished", text)
        if counters:
            return {"phase": "LS loop", "current": int(counters[-1])}
    return {"phase": "startup check" if stage == "test" else "working"}


def build_requested_stage_plan(
    model: Path,
    stage: str,
    *,
    native_config: dict[str, object],
    configuration_sources: dict[str, str],
    timeout: float | None,
    memory_mib: int | None = None,
    iterations: int | None,
    fresh_start: bool,
    cleanup_files: list[str] | None,
    full: bool = False,
    no_core_dumps: bool = False,
    template_root: Path | None = None,
    lte_initialization: bool = False,
    t_exc: float = 1.0,
) -> dict[str, object]:
    """Build one stage, applying sequence-wide options only where relevant."""
    if stage == "prepare-lte":
        plan = build_preparation_plan(model, template_root=template_root)
        sources: dict[str, str] = {}
    elif stage == "promote-hydro":
        plan = build_promotion_plan(model)
        sources = {}
    elif stage == "cleanup":
        plan = build_cleanup_plan(model, selected_names=cleanup_files, full=full)
        sources = {}
    else:
        plan = build_run_plan(
            model,
            stage=stage,
            **native_config,
            timeout=timeout,
            memory_mib=memory_mib,
            no_core_dumps=no_core_dumps,
            iterations=iterations if stage == "main" else None,
            fresh_start=fresh_start if stage in {"main", "test"} else False,
            lte_initialization=lte_initialization if stage in {"main", "test"} else False,
            t_exc=t_exc,

        )
        sources = configuration_sources
    plan["configuration_sources"] = sources
    return plan


def build_sequence_plan(
    model: Path,
    stages: list[str],
    *,
    native_config: dict[str, object],
    configuration_sources: dict[str, str],
    timeout: float | None,
    memory_mib: int | None = None,
    iterations: int | None,
    fresh_start: bool,
    cleanup_files: list[str] | None,
    no_core_dumps: bool = False,
    template_root: Path | None = None,
    lte_initialization: bool = False,
    t_exc: float = 1.0,
) -> dict[str, object]:
    """Build the initial preflight and a serializable just-in-time stage recipe."""
    if lte_initialization and (not math.isfinite(t_exc) or t_exc <= 0):
        raise RunnerError("T_EXC must be positive and finite")
    if len(stages) < 2:
        raise RunnerError("A multi-stage plan requires at least two stages")
    if len(set(stages)) != len(stages):
        raise RunnerError("A multi-stage run cannot contain duplicate stages")
    fresh_start_stage = (
        next((stage for stage in stages if stage in {"test", "main"}), None)
        if fresh_start
        else None
    )
    initial = build_requested_stage_plan(
        model,
        stages[0],
        native_config=native_config,
        configuration_sources=configuration_sources,
        timeout=timeout,
        memory_mib=memory_mib,
        no_core_dumps=no_core_dumps,
        iterations=iterations,
        fresh_start=stages[0] == fresh_start_stage,
        lte_initialization=lte_initialization, t_exc=t_exc,
        cleanup_files=cleanup_files,
        template_root=template_root,
    )
    model_path = Path(str(initial["model"]))
    serialized_config = {
        key: str(value) if isinstance(value, Path) else value
        for key, value in native_config.items()
    }
    return {
        "schema_version": 1,
        "profile": "ostar-v1",
        "kind": "sequence",
        "stage": "sequence",
        "model": str(model_path),
        "cwd": str(model_path),
        "stages": stages,
        "initial_plan": initial,
        "stage_options": {
            "native_config": serialized_config,
            "timeout": timeout,
            "memory_mib": memory_mib,
            "no_core_dumps": no_core_dumps,
            "iterations": iterations,
            "fresh_start": fresh_start,
            "fresh_start_stage": fresh_start_stage,
            "lte_initialization": lte_initialization, "t_exc": t_exc,
            "cleanup_files": cleanup_files,
            "template_root": str(template_root.expanduser().resolve()) if template_root is not None else None,
        },
        "configuration_sources": configuration_sources,
        "warnings": [
            "Only the first stage is preflighted now; every later stage is "
            "preflighted immediately before execution against outputs from preceding stages."
        ],
        "errors": list(initial.get("errors", [])),
        "ready": bool(initial.get("ready")),
        "scientific_acceptance": (
            "not applicable"
            if all(stage in FILESYSTEM_STAGES for stage in stages)
            else "not assessed"
        ),
        "launches_legacy_scripts": False,
    }


def _sequence_stage_plan(
    sequence: dict[str, object],
    stage: str,
    *,
    timeout: float | None,
) -> dict[str, object]:
    options = sequence["stage_options"]
    native_config = dict(options["native_config"])
    for key in ("cmfgen_root", "atomic_root"):
        if key in native_config:
            native_config[key] = Path(str(native_config[key]))
    plan = build_requested_stage_plan(
        Path(str(sequence["model"])),
        stage,
        native_config=native_config,
        configuration_sources=dict(sequence.get("configuration_sources", {})),
        timeout=timeout,
        memory_mib=int(options["memory_mib"]) if options.get("memory_mib") is not None else None,
        no_core_dumps=options.get("no_core_dumps", False),
        iterations=options.get("iterations"),
        fresh_start=stage == options.get("fresh_start_stage"),
        lte_initialization=options.get("lte_initialization", False),
        t_exc=options.get("t_exc", 1.0),
        cleanup_files=options.get("cleanup_files"),
        template_root=Path(options["template_root"]) if options.get("template_root") else None,
    )
    if stage == 'main' and options.get('automatic_main'):
        from .auto.entry import configure_auto, policy_manifest
        automatic = options['automatic_main']
        if automatic['policies'] != policy_manifest():
            raise RunnerError('Automatic policies changed since sequence preview; preview again')
        plan = configure_auto(plan, cmfgen_root=native_config['cmfgen_root'], atomic_root=native_config['atomic_root'],
                              max_attempts=automatic['max_attempts'], max_iterations=automatic['max_iterations'])
    return plan


def run_plan(plan: dict, emit=None, *, diagnose_main=True, stop_requested=None) -> dict:
    if plan.get("kind") == "auto":
        from .auto.entry import run_auto_plan
        return run_auto_plan(plan, emit, stop_requested=stop_requested)
    if plan.get("kind") == "sequence":
        if plan.get('auto'):
            with model_run_reservation(Path(plan['model']), RunnerError):
                return _run_sequence_plan(plan, emit, stop_requested=stop_requested)
        return _run_sequence_plan(plan, emit, stop_requested=stop_requested)
    if plan["stage"] not in STAGE_CHOICES:
        raise RunnerError(f"Unsupported stage: {plan['stage']}")
    if plan["stage"] == "prepare-lte":
        return run_preparation_plan(plan, emit)
    if plan["stage"] == "cleanup":
        return _run_cleanup_plan(plan, emit)
    if plan["stage"] == "promote-hydro":
        return _run_promotion_plan(plan, emit)
    if not plan["ready"]:
        raise RunnerError("Preflight failed: " + "; ".join(plan["errors"]))
    model, cwd = Path(plan["model"]), Path(plan["cwd"])
    stage = plan["stage"]
    with model_mutation_guard(model, RunnerError) as lock_fd:
        for old in [*plan["inputs"], plan["executable_snapshot"]]:
            if snapshot(Path(old["path"])) != old:
                raise RunnerError(f"Input changed since preflight: {old['path']}")
        for entry in plan.get("local_atomic_files", []):
            path = Path(entry["path"])
            if path.is_symlink() or not path.is_file() or not os.access(path, os.R_OK):
                raise RunnerError(f"Model-local atomic input is no longer a readable regular file: {path}")
        for path in cwd.iterdir():
            if path.is_symlink() and path.name not in plan["permitted_links"]:
                raise RunnerError(f"Unclassified symlink in execution workspace: {path}")
        if stage in {"lte", "hydro"}:
            make_readable(cwd)
        root = model / ".cmfgen-runs"
        if root.is_symlink():
            raise RunnerError("Refusing symlinked run archive")
        mkdir_readable(root, exist_ok=True)
        run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
        journal = root / run_id
        mkdir_readable(journal)
        write_json_report(journal / "plan.json", plan)
        result = {"run_id": run_id, "stage": stage, "status": "running", "journal": str(journal),
                  "passes": [], "planned_passes": len(plan["passes"]),
                  "native_patch_revision": plan.get("native_patch_revision"),
                  "scientific_acceptance": "not assessed", "started_at": datetime.now(timezone.utc).isoformat()}
        if plan.get("restart"):
            result["restart"] = plan["restart"]

        def event(kind, **values):
            item = {"event": kind, "run_id": run_id, "time": datetime.now(timezone.utc).isoformat(), **values}
            with open_readable(journal / "events.jsonl", "a") as handle:
                handle.write(json.dumps(item) + "\n")
            if emit:
                emit(item)

        write_json_report(journal / "result.json", result)
        controls = {}
        process = None
        main_before = None
        solution_offset = 0
        history_refresh_before = None
        prior_main_history = None
        try:
            if stage == 'main' and diagnose_main:
                from .auto.entry import load_accepted_history
                prior_main_history = load_accepted_history(model, plan, exclude=journal)
            if plan.get("restart"):
                event("startup", **plan["restart"])
            # Preserve all small startup controls/restart files used by the run.
            inputs_dir = journal / "inputs"
            mkdir_readable(inputs_dir)
            for record in plan["inputs"]:
                path = Path(record["path"])
                if (record.get("sha256") and path.is_relative_to(model)
                        and (retention_action(path, record["size"]) == "keep")):
                    target = inputs_dir / path.relative_to(model)
                    mkdir_readable(target.parent, parents=True, exist_ok=True)
                    copy_readable(path, target)
            if stage in {"main", "test"}:
                from ..model.history_inputs import capture_inputs
                result["fresh_inputs"] = capture_inputs(model, journal, plan)
            if stage == "hydro" and plan.get("lte_composition_alignment"):
                from .hydro_lte_alignment import apply_lte_hydro_alignment
                alignment = apply_lte_hydro_alignment(model, plan["lte_composition_alignment"]["digest"])
                result["lte_composition_alignment"] = alignment
                effective = journal / "effective"
                mkdir_readable(effective)
                copy_readable(cwd / "HYDRO_PARAMS", effective / "HYDRO_PARAMS")
                event("lte_composition_aligned", **alignment)
            if stage in {"main", "test"} and plan.get("restart", {}).get("present_files"):
                # Continue from live files, retiring them only on explicit fresh startup.
                for name in RESTART_FILES:
                    path = model / name
                    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
                        raise RunnerError(f"Refusing unsafe restart file: {path}")
                    if plan.get("fresh_start") and path.is_file():
                        path.unlink()
            if plan.get('hydro_recovery_probe') or plan.get('hydro_seed_probe'):
                from .auto.entry import control_enabled
                seed = plan.get('hydro_seed_probe', False)
                from .auto.entry import control_number
                seed_valid = (plan.get('restart', {}).get('mode') == 'fresh' and
                    (plan.get('initialization') or {}).get('method') == 'POP' and
                    control_number(model, 'HYDRO_DEFAULTS', 'N_ITS') == 1 and
                    control_number(model, 'HYDRO_DEFAULTS', 'STRT_ITS') == 2 and
                    control_number(model, 'HYDRO_DEFAULTS', 'ITS_DONE') == 0)
                if (stage != 'main' or len(plan['passes']) != 1 or
                        str(plan['passes'][0]['overrides'].get('NUM_ITS')) != '1' or
                        (not seed_valid if seed else plan.get('restart', {}).get('mode') != 'continuation') or
                        (seed and plan.get('hydro_recovery_probe')) or
                        not control_enabled(model, 'DO_HYDRO') or not control_enabled(model, 'STOP_IF_MW', 'T')):
                    raise RunnerError('Invalid one-iteration hydro recovery probe')
                path = cwd/'VADAT'
                controls[path] = TemporaryControl(path, write_control_file)
                controls[path].apply({'STOP_IF_MW': 'F'})
                effective = journal/'effective'
                mkdir_readable(effective, exist_ok=True)
                copy_readable(path, effective/'VADAT')
                result['hydro_seed_probe' if seed else 'hydro_recovery_probe'] = True
                event('hydro_guard_override', stage='main',
                      message='STOP_IF_MW=F for one hydro bridge iteration; restored on every exit')
            if plan.get("initialization"):
                path = cwd / "VADAT"
                if path.is_symlink() or path.stat().st_nlink != 1:
                    raise RunnerError("Refusing unsafe writable VADAT")
                if path not in controls:
                    controls[path] = TemporaryControl(path, write_control_file)
                # Validate compatibility before applying just the selected values.
                if plan["initialization"]["method"] == "POP":
                    pop_source_evidence(model, plan)
                    changes = pop_initialization_controls(controls[path].original.decode())
                elif plan["initialization"].get("opacity_seed"):
                    structure_seed = plan['initialization'].get('structure_seed')
                    changes = opacity_lte_seed_controls(controls[path].original.decode(), plan["initialization"]["t_exc"], structure=bool(structure_seed))
                    if structure_seed:
                        from ..model.lte_structure_seed import lte_structure_source
                        current = lte_structure_source(model)
                        if current != structure_seed:
                            raise RunnerError('LTE structure seed changed since review')
                        target = cwd/'FIN_CAL_GRID'
                        controls[target] = TemporaryInput(target, write_control_file)
                        import hashlib
                        data = Path(structure_seed['source']['path']).read_bytes()
                        if hashlib.sha256(data).hexdigest() != structure_seed['source']['sha256']:
                            raise RunnerError('LTE structure input changed while being read')
                        controls[target].install(data)
                        effective = journal/'effective'
                        mkdir_readable(effective, exist_ok=True)
                        copy_readable(target, effective/'FIN_CAL_GRID')
                        origin = effective/'lte-source'
                        mkdir_readable(origin, exist_ok=True)
                        for item in structure_seed['dependencies']:
                            dependency = Path(item['path'])
                            if dependency.parent == model/'lte':
                                copy_readable(dependency, origin/dependency.name)
                else:
                    lte_initialization_controls(controls[path].original.decode(), plan["initialization"]["t_exc"])
                    changes = {"DC_METH": "LTE", "T_EXC": f"{plan['initialization']['t_exc']:.12g}"}
                controls[path].apply(changes)
                effective = journal / "effective"
                mkdir_readable(effective, exist_ok=True)
                copy_readable(path, effective / "VADAT")
                result["initialization"] = plan["initialization"]
                event("initialization_selected", **plan["initialization"])
            control_name = "CMF_FLUX_PARAM" if stage == "flux" else "IN_ITS"
            if stage == "flux" or (stage == "main" and stop_requested is not None) or any(step["overrides"] for step in plan["passes"]):
                path = cwd / control_name
                if path.is_symlink():
                    raise RunnerError(f"Refusing symlinked control: {path}")
                controls[path] = TemporaryControl(path, write_control_file)
            if plan.get('population_recovery_probe'):
                from .auto.entry import repaired_runtime, structure_fixed
                if (stage != 'main' or len(plan['passes']) != 1 or
                        str(plan['passes'][0]['overrides'].get('NUM_ITS')) != '3' or
                        plan.get('restart', {}).get('mode') != 'continuation' or
                        plan.get('initialization') or plan.get('hydro_recovery_probe') or
                        not structure_fixed(model) or not repaired_runtime(plan)):
                    raise RunnerError('Invalid fixed-T Lambda population recovery probe')
                path = cwd/'VADAT'
                controls[path] = TemporaryControl(path, write_control_file)
                controls[path].apply({'FIX_T': 'T', 'MAX_LAM': '1.0D12', 'COMP_BA': 'T',
                                      'N_FIX_BA': '0', 'FIX_BA': '0.0', 'DO_NG': 'F'})
                effective = journal/'effective'
                mkdir_readable(effective, exist_ok=True)
                for name in ('VADAT',):
                    copy_readable(cwd/name, effective/name)
                result['population_recovery_probe'] = True
                event('population_guard_override', stage='main',
                      message='Three fixed-T Lambda solves, MAX_LAM=1e12; normal controls restored on every exit')
            if plan.get('global_ng_probe'):
                from .auto.entry import repaired_runtime, structure_fixed, control_enabled
                if (plan['global_ng_probe'] is not True or stage != 'main' or
                        len(plan['passes']) != 1 or
                        str(plan['passes'][0]['overrides'].get('NUM_ITS')) != '2' or
                        plan.get('restart', {}).get('mode') != 'continuation' or
                        plan.get('initialization') or plan.get('hydro_recovery_probe') or
                        plan.get('population_recovery_probe') or
                        control_enabled(model, 'FIX_T') or not structure_fixed(model) or
                        not repaired_runtime(plan, minimum='2026-11-02.1')):
                    raise RunnerError('Invalid ordinary full-solve global Ng probe')
                overrides = {
                    'VADAT': {'FIX_T': 'F', 'COMP_F': 'T', 'COMP_BA': 'T', 'N_FIX_BA': '0',
                              'FIX_BA': '0.0', 'DO_NG': 'F'},
                }
                effective = journal/'effective'
                mkdir_readable(effective, exist_ok=True)
                for name, values in overrides.items():
                    path = cwd/name
                    if path not in controls:
                        controls[path] = TemporaryControl(path, write_control_file)
                    controls[path].apply(values)
                    copy_readable(path, effective/name)
                result['global_ng_probe'] = True
                event('global_ng_override', stage='main',
                      message='Two ordinary free-T fresh-BA solves with native Ng disabled; controls restored on every exit')
            if plan.get('restart_history_probe'):
                from .auto.entry import repaired_runtime, structure_fixed, control_enabled, history_digest
                if (plan['restart_history_probe'] is not True or stage != 'main' or
                        len(plan['passes']) != 1 or
                        str(plan['passes'][0]['overrides'].get('NUM_ITS')) != '1' or
                        plan.get('restart', {}).get('mode') != 'continuation' or
                        plan.get('initialization') or
                        any(plan.get(k) for k in ('global_ng_probe', 'population_recovery_probe',
                                                 'hydro_recovery_probe', 'hydro_seed_probe')) or
                        any(control_enabled(model, k) for k in ('SN_MODEL', 'USE_FIXED_J', 'IMPURITY_CODE',
                                                        'USE_J_REL', 'USE_DJDT_RTE')) or
                        not structure_fixed(model) or not repaired_runtime(plan, minimum='2026-11-02.1')):
                    raise RunnerError('Invalid output-only restart-history probe')
                history_refresh_before = {n: history_digest(model/n) for n in RESTART_FILES}
                path = cwd/'VADAT'
                if path not in controls:
                    controls[path] = TemporaryControl(path, write_control_file)
                controls[path].apply({'FLUX_CAL_ONLY': 'T', 'COMP_F': 'T', 'COMP_EHB': 'T', 'DO_NG': 'F'})
                result.update(restart_history_probe=True, solved_iterations=0)
                event('restart_history_refresh', message='Refresh radiation diagnostics at the saved checkpoint; no population solve')
            flux_template = ((cwd / "CMF_FLUX_PARAM_INIT").read_bytes()
                             if stage == "flux" else None)
            write_json_report(journal / "links-before.json", {link["name"]: os.readlink(cwd / link["name"]) if (cwd / link["name"]).is_symlink() else None for link in plan["links"]})
            for link in plan["links"]:
                destination = cwd / link["name"]
                if destination.exists() and not destination.is_symlink():
                    raise RunnerError(f"Refusing non-symlink link destination: {destination}")
                if destination.is_symlink():
                    if os.readlink(destination) == link["target"]:
                        continue
                    destination.unlink()
                destination.symlink_to(link["target"])
            event('runner_links_ready', stage=stage)
            env = os.environ.copy()
            if plan.get("threads") is not None:
                for key in ("OMP_NUM_THREADS", "OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS"):
                    env[key] = str(plan["threads"])
            child_command = [sys.executable, str(CHILD_SCRIPT), plan["executable"]]
            if plan.get("memory_mib") is not None:
                child_command.extend(["--memory-mib", str(plan["memory_mib"])])
            if plan.get("no_core_dumps"):
                child_command.append("--no-core-dumps")
            timeout = plan.get("timeout")
            deadline = time.monotonic() + timeout if timeout is not None else None
            if stage == "flux":
                event(
                    "progress",
                    stage="flux",
                    phase="passes",
                    current=0,
                    total=len(plan["passes"]),
                )
            for step_number, step in enumerate(plan["passes"], 1):
                pass_dir = journal / step["id"]
                mkdir_readable(pass_dir)
                previous = pass_dir / "before"
                mkdir_readable(previous)
                logs = (("OUTGEN", "WARNINGS") if stage in {"main", "test"} else
                        ("OUTLTE", "ML_COUNTER") if stage == "lte" else
                        ("WIND_HYD",) if stage == "hydro" else ("OUT_FLUX",))
                products = (("MOD_SUM", "RVTJ", "MODEL") if stage in {"main", "test"} else
                            ("ROSSELAND_LTE_TAB",) if stage == "lte" else
                            ("RVSIG_COL_NEW",) if stage == "hydro" else ("OBSFRAME",))
                if stage == "main" and diagnose_main and main_before is None:
                    from .auto.entry import main_evidence_files
                    main_before = {name: snapshot(cwd / name) for name in main_evidence_files()}
                    if plan.get('restart', {}).get('mode') == 'continuation':
                        from .auto.entry import repaired_runtime
                        if repaired_runtime(plan):
                            from .checkpoint_physics import checkpoint_physics
                            try:
                                main_before['checkpoint_physics'] = checkpoint_physics(model)
                            except (OSError, ValueError):
                                pass
                    solution_offset = (cwd / "STEQ_VALS").stat().st_size if (cwd / "STEQ_VALS").is_file() else 0
                retired = (*logs, *plan.get("cache_files", []))
                native_names = tuple(dict.fromkeys((*retired, *products, "TIMING", "OUT_PARAMS")))
                for name in native_names:
                    path = cwd / name
                    if path.is_symlink() or (path.exists() and (not path.is_file() or path.stat().st_nlink != 1)):
                        raise RunnerError(f"Refusing unsafe output target: {path}")
                    if path.is_file():
                        if name in retired:
                            retire_recovery(path, previous / name)
                        else:
                            copy_recovery(path, previous / name)
                before = {name: snapshot(cwd / name) for name in products}
                if history_refresh_before is not None:
                    before.update({name: snapshot(cwd/name) for name in ('OBSFLUX', 'MEANOPAC')})
                if step["overrides"] or stage == "flux" or (
                        cwd / control_name in controls and controls[cwd / control_name].owned):
                    control = controls[cwd / control_name]
                    values = dict(step["overrides"])
                    if stage == "flux":
                        if (cwd / "CMF_FLUX_PARAM_INIT").read_bytes() != flux_template:
                            raise RunnerError("CMF_FLUX_PARAM_INIT changed during execution; rebuild the plan")
                        template_rows = control_occurrences(flux_template.decode())
                        if step_number == 1:
                            # Use the reviewed template even when an old active
                            # file remains from a continuum calculation. Track
                            # every change so the original can be restored.
                            original_rows = control_occurrences((control.original or b'').decode())
                            values = ({key: None for key in original_rows.keys() - template_rows.keys()}
                                      | {key: rows[0]['value'] for key, rows in template_rows.items()}
                                      | values)
                        elif control.effective is not None:
                            # Reset the preceding pass's overrides without copying the template.
                            values = {key: template_rows[key][0]["value"] if key in template_rows else None
                                      for key in control.owned - values.keys()} | values
                    else:
                        original_rows = control_occurrences(control.original.decode())
                        values = {key: original_rows[key][0]["value"]
                                  for key in control.owned - values.keys()} | values
                    if plan.get('population_recovery_probe'):
                        values.update({'DO_LAM_IT': 'T', 'DO_LAM_AUTO': 'F',
                                       'DO_T_AUTO': 'F', 'DO_GT_AUTO': 'F'})
                    if plan.get('global_ng_probe'):
                        values.update({'DO_LAM_IT': 'F', 'DO_LAM_AUTO': 'F',
                                       'DO_T_AUTO': 'F', 'DO_GT_AUTO': 'F'})
                    if plan.get('restart_history_probe'):
                        values.update({'FINAL_OUTPUT_ONLY': 'T', 'DO_LAM_IT': 'F',
                                       'DO_LAM_AUTO': 'F', 'DO_T_AUTO': 'F', 'DO_GT_AUTO': 'F'})
                    rendered = control.apply(values, seed=flux_template).decode()
                    if plan.get('global_ng_probe'):
                        copy_readable(cwd/control_name, journal/'effective'/control_name)
                    with open_readable(pass_dir / control_name, "w") as handle:
                        handle.write(rendered)
                record = {"id": step["id"], "status": "running", "log": str(pass_dir / "process.log")}
                result["passes"].append(record)
                write_json_report(journal / "result.json", result)
                event("stage_started", stage=step["id"])
                if deadline is not None and time.monotonic() >= deadline:
                    record["status"] = result["status"] = "timeout"
                    record["problems"] = ["Execution budget exhausted before launch"]
                    event("stage_finished", stage=step["id"], status="timeout", problems=record["problems"])
                    break
                if stage == "flux":
                    input_handle = (cwd / "IN_FILE").open("rb")
                elif stage == "hydro":
                    input_path = pass_dir / "stdin.txt"
                    with open_readable(input_path, "w") as handle:
                        handle.write(step["stdin"]["text"])
                    input_handle = input_path.open("rb")
                else:
                    input_handle = subprocess.DEVNULL
                try:
                    with open_readable(pass_dir / "process.log", "wb") as output:
                        process = subprocess.Popen(child_command,
                                                   cwd=cwd, env=env, stdin=input_handle, stdout=output, stderr=subprocess.STDOUT,
                                                   start_new_session=True, pass_fds=(lock_fd,), umask=0o022)
                        record["pid"] = process.pid
                        write_json_report(journal / "result.json", result)
                        last_report = 0
                        while process.poll() is None:
                            now = time.monotonic()
                            if (stage == 'main' and stop_requested is not None and
                                    not result.get('stop_after_iteration') and stop_requested()):
                                # CMFGEN rereads NUM_ITS at iteration boundaries and runs
                                # a final output iteration. Never use zero (startup test).
                                controls[cwd / control_name].apply({'NUM_ITS': '1'})
                                result['stop_after_iteration'] = True
                                record['stop_after_iteration'] = True
                                event('iteration_stop_requested', stage='main',
                                      message='Finish current iteration and native final-output iteration, then stop')
                            if deadline is not None and now >= deadline:
                                _stop(process)
                                record["status"] = "timeout"
                                break
                            if now - last_report >= 2:
                                progress = _progress(stage, cwd)
                                if result.get('stop_after_iteration'):
                                    progress.pop('total', None)
                                    progress['phase'] = 'finishing iterations'
                                if deadline is not None:
                                    progress["remaining_seconds"] = round(deadline - now, 1)
                                event("progress", stage=step["id"], **progress)
                                last_report = now
                            time.sleep(0.1)
                        record["returncode"] = process.wait()
                finally:
                    if input_handle != subprocess.DEVNULL:
                        input_handle.close()
                if stage == "hydro":
                    publish_product(pass_dir / "process.log", cwd / "WIND_HYD")
                if history_refresh_before is not None:
                    from .auto.entry import validate_history_refresh
                    problems = validate_history_refresh(model, before, history_refresh_before)
                else:
                    problems = _validate(stage, cwd, before)
                diagnostic_sources = {name: read_tail(cwd / name, 64*1024) for name in logs}
                diagnostic_sources["process.log"] = read_tail(pass_dir / "process.log", 64*1024)
                if stage in {"main", "test"} and record["returncode"] < 0:
                    frames = macos_crash_evidence(record["pid"], plan["executable"], since=datetime.fromisoformat(result["started_at"]).timestamp())
                    if frames:
                        diagnostic_sources["process.log"] += "\n" + frames
                        record["native_crash_evidence"] = frames
                diagnostic = "\n".join(diagnostic_sources.values())
                findings = analyze_main_diagnostics(
                    cwd, diagnostic_sources,
                    completed=not problems and record["returncode"] == 0,
                ) if stage in {"main", "test"} else []
                if stage in {'main', 'test'}:
                    checkpoint_health = inspect_restart(model)['binary_health']
                    record['checkpoint_health'] = checkpoint_health
                    if checkpoint_health['status'] == 'failed':
                        findings.append({
                            'code': 'invalid_checkpoint', 'title': 'Invalid saved model checkpoint',
                            'severity': 'error', 'path': 'SCRTEMP',
                            'message': checkpoint_health['problem'],
                            'evidence': checkpoint_health,
                            'suggestions': ['Preserve the failed state and review a finite checkpoint before restarting; '
                                            'no automatic rewind or fresh reseeding has been performed.'],
                        })
                record["diagnostic_findings"] = findings
                problems[:0] = [f"{finding['title']}: {finding['message']}" for finding in findings if finding["severity"] == "error"]
                if record["returncode"] < 0 and record["status"] != "timeout":
                    number = -record["returncode"]
                    try:
                        label = signal.Signals(number).name
                    except ValueError:
                        label = f"signal {number}"
                    problems.insert(0, f"Native executable terminated by {label} (signal {number}).")
                startup_warnings = []
                if plan.get("restart"):
                    record["startup_observed"] = observe_startup(plan["restart"], (cwd / "OUTGEN", pass_dir / "process.log"))
                    result["startup_observed"] = record["startup_observed"]
                    if plan["restart"]["mode"] == "continuation" and record["startup_observed"]["mode"] == "fresh":
                        startup_warnings.append("Expected continuation, but CMFGEN fell back to a fresh *_IN start; inspect native checkpoint diagnostics.")
                        event("startup_fallback", message=startup_warnings[-1], mode="fresh")
                    record["restart_after"] = [snapshot(model / name) for name in RESTART_FILES]
                # Error messages about absent restart pointers/EDDFACTOR can be
                # recoverable. Preserve them as evidence, not blanket failures.
                fatal = [line.strip() for line in diagnostic.splitlines() if re.search(r"Fortran runtime error|SIGSEGV|SIGABRT|segmentation fault|unable to allocate|Error in RD_RV_FILE|different number of depth|differnet number of depth", line, re.I)]
                problems.extend(fatal[-8:])
                if problems:
                    native_errors = [line.strip() for line in diagnostic.splitlines()
                                     if re.search(r"^\s*(?:Error (?:in |with )|Incompatible |Inconsistent |Unable to locate|Routine can't|MIN_FREQ =)", line)]
                    problems.extend(native_errors[-8:])
                if record["status"] != "timeout":
                    record["status"] = "failed" if record["returncode"] != 0 else "invalid_output" if problems else "succeeded"
                record["problems"] = problems
                record["diagnostic_warnings"] = startup_warnings + list(dict.fromkeys(line.strip() for line in diagnostic.splitlines() if re.search(r"warning|floating-point exceptions|possible error", line, re.I)))[-20:]
                record["diagnostic_tail"] = diagnostic[-8000:]
                for name in native_names:
                    path = cwd / name
                    if path.is_file() and not path.is_symlink():
                        make_readable(path)
                        copy_recovery(path, pass_dir / name)
                if record["status"] == "succeeded" and stage in {"main", "lte", "hydro"}:
                    final_progress = _progress(stage, cwd)
                    if final_progress.get("total") is not None and not result.get("stop_after_iteration"):
                        event("progress", stage=step["id"], **final_progress)
                event("stage_finished", stage=step["id"], status=record["status"], returncode=record["returncode"], problems=problems, diagnostic_findings=findings)
                if record["status"] != "succeeded":
                    result["status"] = record["status"]
                    break
                if stage == "flux":
                    destination = cwd / step["output"]
                    if destination.is_symlink():
                        raise RunnerError(f"Refusing symlinked spectrum target: {destination}")
                    if destination.exists():
                        copy_recovery(destination, previous / destination.name)
                    publish_product(cwd / "OBSFRAME", destination)
                    record["output"] = str(destination)
                    event(
                        "progress",
                        stage="flux",
                        phase="passes",
                        current=step_number,
                        total=len(plan["passes"]),
                    )
            else:
                result["status"] = "tested" if stage == "test" else "stopped" if result.get("stop_after_iteration") else "succeeded"
        except KeyboardInterrupt:
            result["status"] = "cancelled"
        except Exception as exc:
            result["status"] = "runner_error"
            result["error"] = f"{type(exc).__name__}: {exc}"
        finally:
            if process is not None and process.poll() is None:
                _stop(process)
            for path, control in controls.items():
                try:
                    conflicts = control.restore()
                    if conflicts:
                        result["status"] = "runner_error"
                        result.setdefault("restore_errors", []).extend(conflicts)
                        event("control_restore_conflict", problems=conflicts)
                except (OSError, RunnerError, UnicodeError) as exc:
                    result["status"] = "runner_error"
                    result.setdefault("restore_errors", []).append(str(exc))
            for record in result["passes"]:
                if record["status"] == "running":
                    record["status"] = result["status"]
            if stage == "main" and diagnose_main and main_before is not None:
                from .auto.entry import analyze_main_end
                try:
                    result["main_diagnostics"] = analyze_main_end(model, plan, result, main_before, solution_offset,
                                                                  accepted_history=prior_main_history)
                except Exception as exc:  # Advice must never change native execution status.
                    result["main_diagnostics"] = {
                        "mode": "advisory", "evidence_status": "unavailable", "findings": [],
                        "summary": "End-of-run recommendations unavailable; review native diagnostics.",
                        "evidence_error": f"{type(exc).__name__}: {exc}"}
                event("main_diagnostics", report=result["main_diagnostics"])
            result["recovery"] = compact_recovery(journal)
            result["finished_at"] = datetime.now(timezone.utc).isoformat()
            write_json_report(journal / "result.json", result)
            event("run_finished", stage=stage, status=result["status"], journal=str(journal))
        return result


def _run_promotion_plan(plan: dict, emit=None) -> dict:
    """Run the existing guarded web promotion with runner-style evidence."""
    if not plan["ready"]:
        raise RunnerError("Preflight failed: " + "; ".join(plan["errors"]))
    model = Path(plan["model"])
    for old in plan["inputs"]:
        if snapshot(Path(old["path"])) != old:
            raise RunnerError(f"Input changed since preflight: {old['path']}")
    root = model / ".cmfgen-runs"
    if root.is_symlink():
        raise RunnerError("Refusing symlinked run archive")
    mkdir_readable(root, exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    journal = root / run_id
    mkdir_readable(journal)
    write_json_report(journal / "plan.json", plan)
    started_at = datetime.now(timezone.utc).isoformat()
    record = {"id": "promote-hydro", "status": "running", "problems": []}
    result = {
        "run_id": run_id,
        "stage": "promote-hydro",
        "status": "running",
        "journal": str(journal),
        "passes": [record],
        "planned_passes": 1,
        "scientific_acceptance": plan.get("scientific_acceptance", "not assessed"),
        "started_at": started_at,
    }

    def event(kind, **values):
        item = {
            "event": kind,
            "run_id": run_id,
            "time": datetime.now(timezone.utc).isoformat(),
            **values,
        }
        with open_readable(journal / "events.jsonl", "a") as handle:
            handle.write(json.dumps(item) + "\n")
        if emit:
            emit(item)

    write_json_report(journal / "result.json", result)
    event("stage_started", stage="promote-hydro")
    try:
        from .lte_hydro_workflow import ModelWorkflowError, promote_lte_hydro_results

        promotion = promote_lte_hydro_results(
            str(model.parent),
            model_relpath=model.name,
            expected_cleanup_entries=plan["lte_cleanup"]["entries"],

        )
        result["promotion"] = {
            "backup_relpath": promotion["backup_relpath"],
            "backup_path": str(model / promotion["backup_relpath"]),
            "invalidated_files": promotion["invalidated_files"],
            "lte_cleanup": promotion["lte_cleanup_result"],
            "recovery": promotion["recovery"],
            "synchronized_rmax": promotion["synchronized_rmax"],
            "synchronized_rstar": promotion["synchronized_rstar"],
            "promoted_files": ["ROSSELAND_LTE_TAB", "RVSIG_COL_NEW", "RVSIG_COL", "VADAT"],
        }
        record["status"] = result["status"] = "succeeded"
    except (ModelWorkflowError, OSError, UnicodeError) as exc:
        record["status"] = result["status"] = "failed"
        record["problems"] = [str(exc)]
    except Exception as exc:  # pragma: no cover - defensive journal preservation
        record["status"] = result["status"] = "runner_error"
        record["problems"] = [f"{type(exc).__name__}: {exc}"]
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    write_json_report(journal / "result.json", result)
    event(
        "stage_finished",
        stage="promote-hydro",
        status=record["status"],
        problems=record["problems"],
    )
    event("run_finished", stage="promote-hydro", status=result["status"], journal=str(journal))
    return result


def _run_cleanup_plan(plan: dict, emit=None) -> dict:
    """Archive canonical cleanup candidates through the shared model guard."""
    if not plan["ready"]:
        raise RunnerError("Preflight failed: " + "; ".join(plan["errors"]))
    if plan.get("full") or not plan["entry_count"]:
        return _run_unarchived_cleanup_plan(plan, emit)
    model = Path(plan["model"])
    root = model / ".cmfgen-runs"
    if root.is_symlink():
        raise RunnerError("Refusing symlinked run archive")
    mkdir_readable(root, exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    journal = root / run_id
    mkdir_readable(journal)
    archive = journal / "removed"
    mkdir_readable(archive)
    write_json_report(journal / "plan.json", plan)
    record = {"id": "cleanup", "status": "running", "problems": []}
    result = {
        "run_id": run_id,
        "stage": "cleanup",
        "status": "running",
        "journal": str(journal),
        "passes": [record],
        "planned_passes": 1,
        "scientific_acceptance": "not applicable",
        "started_at": datetime.now(timezone.utc).isoformat(),
    }

    def event(kind, **values):
        item = {
            "event": kind,
            "run_id": run_id,
            "time": datetime.now(timezone.utc).isoformat(),
            **values,
        }
        with open_readable(journal / "events.jsonl", "a") as handle:
            handle.write(json.dumps(item) + "\n")
        if emit:
            emit(item)

    write_json_report(journal / "result.json", result)
    event("stage_started", stage="cleanup")
    try:
        from ..model.staging import ModelStagingError, cleanup_model_directory

        cleanup = cleanup_model_directory(
            str(model.parent),
            model_relpath=model.name,
            selected_names=plan["selected_names"],
            expected_entries=plan["entries"],
            archive_dir=archive,
        )
        failures = [
            f"{item['name']}: {item['error']}"
            for item in cleanup["failures"]
        ]
        failures.extend(f"Candidate was no longer available: {name}" for name in cleanup["skipped"])
        recovery = compact_recovery(archive)
        result["cleanup"] = {
            "recovery": recovery,
            "archive_path": str(archive),
            "removed_files": [str(item["name"]) for item in cleanup["removed"]],
            "removed_count": cleanup["removed_count"],
            "removed_bytes": sum(int(item["size"]) for item in cleanup["removed"]),
            "skipped": cleanup["skipped"],
            "failures": cleanup["failures"],
        }
        record["problems"] = failures
        record["status"] = result["status"] = "failed" if failures else "succeeded"
    except (ModelStagingError, OSError, UnicodeError) as exc:
        record["status"] = result["status"] = "failed"
        record["problems"] = [str(exc)]
    except Exception as exc:  # pragma: no cover - defensive journal preservation
        record["status"] = result["status"] = "runner_error"
        record["problems"] = [f"{type(exc).__name__}: {exc}"]
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    write_json_report(journal / "result.json", result)
    event(
        "stage_finished",
        stage="cleanup",
        status=record["status"],
        problems=record["problems"],
    )
    event("run_finished", stage="cleanup", status=result["status"], journal=str(journal))
    return result


def _run_unarchived_cleanup_plan(plan: dict, emit=None) -> dict:
    """Full cleanup and empty cleanup must not create a replacement journal."""
    from .full_cleanup import FullCleanupError, run_full_cleanup

    started = datetime.now(timezone.utc).isoformat()
    if emit:
        emit({"event": "stage_started", "stage": "cleanup", "time": started})
    failures = []
    removed = []
    try:
        if plan["entry_count"]:
            cleanup = run_full_cleanup(plan)
            failures = cleanup["failures"]
            removed = cleanup["removed"]
    except (FullCleanupError, OSError) as exc:
        failures = [{"name": "cleanup", "error": str(exc)}]
    status = "failed" if failures else "succeeded"
    problems = [f"{item['name']}: {item['error']}" for item in failures]
    finished = datetime.now(timezone.utc).isoformat()
    result = {"stage": "cleanup", "status": status, "full": bool(plan.get("full")),
              "unchanged": not removed and not failures,
              "started_at": started, "finished_at": finished,
              "scientific_acceptance": "not applicable", "planned_passes": 1,
              "passes": [{"id": "cleanup", "status": status, "problems": problems}],
              "cleanup": {"removed_count": len(removed), "removed_files": removed,
                          "failures": failures, "archive_path": None}}
    if emit:
        emit({"event": "stage_finished", "stage": "cleanup", "status": status,
              "problems": problems, "time": finished})
        emit({"event": "run_finished", "stage": "cleanup", "status": status,
              "time": finished})
    return result


def _run_sequence_plan(plan: dict, emit=None, *, stop_requested=None) -> dict:
    """Run stages in order, rebuilding each preflight after its predecessor."""
    if not plan["ready"]:
        raise RunnerError("Preflight failed: " + "; ".join(plan["errors"]))
    model = Path(plan["model"])
    if plan.get('auto'):
        with model_mutation_guard(model, RunnerError):
            initial = plan['initial_plan']
            for old in [*initial['inputs'], initial['executable_snapshot']]:
                if snapshot(Path(old['path'])) != old:
                    raise RunnerError(f"Input changed since automatic sequence preview: {old['path']}")
    root = model / ".cmfgen-runs"
    if root.is_symlink():
        raise RunnerError("Refusing symlinked run archive")
    mkdir_readable(root, exist_ok=True)
    run_id = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ") + "-" + uuid.uuid4().hex[:8]
    journal = root / run_id
    mkdir_readable(journal)
    write_json_report(journal / "plan.json", plan)
    stages = list(plan["stages"])
    result = {
        "run_id": run_id,
        "stage": "sequence",
        "stages": stages,
        "status": "running",
        "journal": str(journal),
        "stage_results": [],
        "completed_stages": [],
        "planned_stages": len(stages),
        "scientific_acceptance": plan.get("scientific_acceptance", "not assessed"),
        "started_at": datetime.now(timezone.utc).isoformat(),
    }

    def event(kind, **values):
        item = {
            "event": kind,
            "run_id": run_id,
            "time": datetime.now(timezone.utc).isoformat(),
            **values,
        }
        with open_readable(journal / "events.jsonl", "a") as handle:
            handle.write(json.dumps(item) + "\n")
        if emit:
            emit(item)

    write_json_report(journal / "result.json", result)
    configured_timeout = plan["stage_options"].get("timeout")
    remaining_timeout = float(configured_timeout) if configured_timeout is not None else None
    try:
        event("sequence_started", stages=stages)
        event(
            "progress",
            stage="sequence",
            phase="stages",
            current=0,
            total=len(stages),
        )
        for index, stage in enumerate(stages, 1):
            if stop_requested is not None and stop_requested():
                result['status'] = 'stopped'
                break
            event(
                "sequence_stage_preflight",
                stage=stage,
                index=index,
                total=len(stages),
            )
            if stage in NATIVE_STAGES and remaining_timeout is not None and remaining_timeout <= 0:
                stage_result = {
                    "stage": stage,
                    "status": "timeout",
                    "passes": [],
                    "problems": ["Multi-stage execution budget exhausted before preflight"],
                    "preflight_warnings": [],
                }
                result["stage_results"].append(stage_result)
                result["status"] = "timeout"
                result["failed_stage"] = stage
                write_json_report(journal / "result.json", result)
                event(
                    "sequence_stage_blocked",
                    stage=stage,
                    index=index,
                    total=len(stages),
                    status="timeout",
                    problems=stage_result["problems"],
                )
                break
            try:
                stage_plan = _sequence_stage_plan(
                    plan,
                    stage,
                    timeout=remaining_timeout if stage in NATIVE_STAGES else None,
                )
            except (RunnerError, OSError, UnicodeError) as exc:
                stage_result = {
                    "stage": stage,
                    "status": "preflight_failed",
                    "passes": [],
                    "problems": [str(exc)],
                    "preflight_warnings": [],
                }
                result["stage_results"].append(stage_result)
                result["status"] = "preflight_failed"
                result["failed_stage"] = stage
                write_json_report(journal / "result.json", result)
                event(
                    "sequence_stage_blocked",
                    stage=stage,
                    index=index,
                    total=len(stages),
                    status="preflight_failed",
                    problems=stage_result["problems"],
                )
                break
            write_json_report(journal / f"stage-{index:02d}-{stage}-plan.json", stage_plan)
            if not stage_plan["ready"]:
                stage_result = {
                    "stage": stage,
                    "status": "preflight_failed",
                    "passes": [],
                    "problems": list(stage_plan["errors"]),
                    "preflight_warnings": list(stage_plan.get("warnings", [])),
                }
                result["stage_results"].append(stage_result)
                result["status"] = "preflight_failed"
                result["failed_stage"] = stage
                write_json_report(journal / "result.json", result)
                event(
                    "sequence_stage_blocked",
                    stage=stage,
                    index=index,
                    total=len(stages),
                    status="preflight_failed",
                    problems=stage_result["problems"],
                )
                break
            event(
                "sequence_stage_ready",
                stage=stage,
                index=index,
                total=len(stages),
            )
            result["current_stage"] = stage
            write_json_report(journal / "result.json", result)
            execution_started = time.monotonic()
            stage_result = run_plan(stage_plan, emit, **({'stop_requested': stop_requested} if stop_requested is not None else {}))
            if stage in NATIVE_STAGES and remaining_timeout is not None:
                remaining_timeout = max(
                    0.0,
                    remaining_timeout - (time.monotonic() - execution_started),
                )
            if (stage == 'main' and stage_result['status'] == 'succeeded' and
                    stop_requested is not None and stop_requested()):
                stage_result['status'] = 'stopped'
            stage_result["preflight_warnings"] = list(stage_plan.get("warnings", []))
            result["stage_results"].append(stage_result)
            result.pop("current_stage", None)
            if not _stage_succeeded(stage, stage_result["status"]):
                result["status"] = stage_result["status"]
                result["failed_stage"] = stage
                write_json_report(journal / "result.json", result)
                event(
                    "sequence_stage_blocked",
                    stage=stage,
                    index=index,
                    total=len(stages),
                    status=stage_result["status"],
                    problems=[
                        problem
                        for item in stage_result.get("passes", [])
                        for problem in item.get("problems", [])
                    ],
                )
                break
            result["completed_stages"].append(stage)
            write_json_report(journal / "result.json", result)
            event(
                "progress",
                stage="sequence",
                phase="stages",
                current=index,
                total=len(stages),
            )
            event(
                "sequence_stage_completed",
                stage=stage,
                index=index,
                total=len(stages),
                status=stage_result["status"],
                journal=stage_result.get("journal"),
            )
        else:
            result["status"] = "succeeded"
    except KeyboardInterrupt:
        result["status"] = "cancelled"
        if len(result["completed_stages"]) < len(stages):
            result["failed_stage"] = stages[len(result["completed_stages"])]
    except Exception as exc:  # pragma: no cover - defensive journal preservation
        result["status"] = "runner_error"
        result["error"] = f"{type(exc).__name__}: {exc}"
        if len(result["completed_stages"]) < len(stages):
            result["failed_stage"] = stages[len(result["completed_stages"])]
    result.pop("current_stage", None)
    result["remaining_stages"] = stages[len(result["stage_results"]):]
    result["finished_at"] = datetime.now(timezone.utc).isoformat()
    write_json_report(journal / "result.json", result)
    event(
        "sequence_finished",
        status=result["status"],
        completed_stages=result["completed_stages"],
        remaining_stages=result["remaining_stages"],
        journal=str(journal),
    )
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(
        description=(
            "CMFGEN runner (default action: read-only model status and main preflight; reviewed ostar recipes; "
            "no Flask or shell execution)"
        ),
    )
    parser.add_argument("model", type=Path)
    parser.add_argument(
        "--plan",
        action="store_true",
        help="Preview explicitly selected stages without executing (no stage: read-only status)",
    )
    parser.add_argument(
        "--stage",
        choices=STAGE_CHOICES,
        action="append",
        help="Stage to run; repeat for an ordered multi-stage run (no stage: read-only status; test: zero-iteration startup check)",
    )
    parser.add_argument("--template-root", type=Path, help="Template root with lte/ files (default: model-tree templates, then packaged defaults)")
    parser.add_argument("--cmfgen-root", type=Path, help="Installation root (default: CMFDIST or .cmfgenrc)")
    parser.add_argument("--atomic-root", type=Path, help="Atomic data root (default: ATOMIC or .cmfgenrc)")
    parser.add_argument("--threads", "--nthreads", type=int, help="Thread count override (default: OMP_NUM_THREADS, .cmfgenrc nthreads, or inherited library settings)")
    parser.add_argument(
        "--timeout",
        type=float,
        help="Shared execution time limit in seconds (default: no timeout)",
    )
    parser.add_argument(
        "--memory-mib",
        type=int,
        help="Per-child virtual-memory limit in MiB (default: inherit host limits)",
    )
    parser.add_argument("--no-core-dumps", action="store_true", help="Disable core dumps in native children (default: inherit host policy)")
    parser.add_argument("--iterations", type=int)
    parser.add_argument("--auto", action="store_true", help="Bounded automatic main convergence, optionally followed by --stage flux; numerical changes are journaled")
    parser.add_argument("--auto-max-attempts", type=int, default=None, help="Maximum automatic native launches including verification (default: 100)")
    parser.add_argument("--auto-max-iterations", type=int, default=None, help="Total automatic iteration budget including verification (default: 500)")
    # Compatibility with the initial prototype: --auto now selects this
    # remedy itself. Users never need to choose individual recovery flags.
    parser.add_argument('--auto-hydro-recovery', action='store_true', help=argparse.SUPPRESS)
    parser.add_argument("--lte-initialization", action="store_true", help="Use LTE initial departure coefficients for fresh main/test startup; temporarily override VADAT and restore it afterward")
    parser.add_argument("--t-exc", type=float, help="Minimum initial excitation temperature in 10^4 K with --lte-initialization (default: 1.0)")
    parser.add_argument("--fresh-start", action="store_true", help="Retire POINT1/POINT2/SCRTEMP and force *_IN startup (default: continue when checkpoints are usable)")
    parser.add_argument(
        "--cleanup-file",
        action="append",
        help="Restrict cleanup by model-relative candidate path, e.g. lte/POPHYD (repeatable; default: all workspaces)",
    )
    parser.add_argument("--full", action="store_true", help="With standalone --stage cleanup: permanently remove temporary files, recovery archives, run/job history, metadata, and locks; no new archive")
    parser.add_argument("--json", action="store_true", help="Emit the full JSON status/plan/result on stdout (default: readable terminal summary)")
    parser.add_argument("--diagnose", action="store_true", help="Recompute read-only diagnostics from existing outputs; no stage may be specified")
    parser.add_argument("--verbose", action="store_true", help="Show all reported warnings and captured diagnostic tails")
    parser.add_argument("--color", choices=("auto", "always", "never"), default="auto", help="Status-label colors (default: auto; respects NO_COLOR)")
    parser.add_argument("--progress", choices=("text", "json", "none"), help="Live stderr output (default: text, or none with --json)")
    args = parser.parse_args(argv)
    inspection = args.stage is None
    stages = args.stage or ["main"]
    status_report = None
    progress = args.progress or ("none" if args.json else "text")
    terminal = TerminalOutput(sys.stdout, color=args.color, verbose=args.verbose)
    live = TerminalOutput(sys.stderr, color=args.color, verbose=args.verbose)
    def emit(item):
        if progress == "json":
            print(json.dumps(item), file=sys.stderr, flush=True)
        elif progress == "text":
            live.event(item)
    old_handler = signal.signal(signal.SIGTERM, lambda *_: (_ for _ in ()).throw(KeyboardInterrupt()))
    try:
        if args.full and args.stage != ["cleanup"]:
            raise RunnerError("--full requires standalone --stage cleanup; full cleanup removes sequence journals")
        if args.full and args.cleanup_file:
            raise RunnerError("--full cannot be combined with --cleanup-file")
        if args.auto and args.stage not in (["main"], ["main", "flux"]):
            raise RunnerError("--auto requires --stage main, optionally followed by --stage flux")
        if not args.auto and (args.auto_max_attempts is not None or args.auto_max_iterations is not None):
            raise RunnerError("--auto-max-attempts/--auto-max-iterations require --auto")
        if args.auto_hydro_recovery and not args.auto:
            raise RunnerError('--auto-hydro-recovery requires --auto')
        if args.diagnose and not inspection:
            raise RunnerError('--diagnose is read-only and cannot be combined with --stage')
        if inspection:
            status_report = inspect_model_status(args.model, diagnose=args.diagnose)
        if len(set(stages)) != len(stages):
            raise RunnerError("A multi-stage run cannot contain duplicate stages")
        native_stages = [stage for stage in stages if stage in NATIVE_STAGES]
        if not native_stages:
            inapplicable = [
                option
                for option, supplied in (
                    ("--cmfgen-root", args.cmfgen_root is not None),
                    ("--atomic-root", args.atomic_root is not None),
                    ("--threads", args.threads is not None),
                    ("--timeout", args.timeout is not None),
                    ("--memory-mib", args.memory_mib is not None),
                    ("--no-core-dumps", args.no_core_dumps),
                    ("--iterations", args.iterations is not None),
                    ("--fresh-start", args.fresh_start),
                    ("--lte-initialization", args.lte_initialization),
                    ("--t-exc", args.t_exc is not None),
                )
                if supplied
            ]
            if inapplicable:
                stage_label = (
                    "promotion"
                    if stages == ["promote-hydro"]
                    else "cleanup"
                    if stages == ["cleanup"]
                    else "filesystem stages"
                )
                raise RunnerError(
                    f"{', '.join(inapplicable)} do not apply to {stage_label}"
                )
            config: dict[str, object] = {}
            sources = {}
        else:
            config, sources = resolve_runner_config(cmfgen_root=args.cmfgen_root, atomic_root=args.atomic_root, threads=args.threads)
        if native_stages and args.timeout is not None and (
            not math.isfinite(args.timeout) or args.timeout <= 0
        ):
            raise RunnerError("--timeout must be a positive finite number of seconds")
        if native_stages and args.memory_mib is not None and args.memory_mib < 128:
            raise RunnerError("Require at least 128 MiB memory")
        if args.iterations is not None and args.iterations < 1:
            raise RunnerError("--iterations is a positive main-stage override only")
        if args.iterations is not None and "main" not in stages:
            raise RunnerError("--iterations is a positive main-stage override only")
        if args.t_exc is not None and not args.lte_initialization:
            raise RunnerError("--t-exc requires --lte-initialization")
        if args.t_exc is not None and (not math.isfinite(args.t_exc) or args.t_exc <= 0):
            raise RunnerError("T_EXC must be positive and finite")
        if args.lte_initialization and not any(stage in {"test", "main"} for stage in stages):
            raise RunnerError("--lte-initialization applies only to main/test")
        if args.fresh_start and not any(stage in {"test", "main"} for stage in stages):
            raise RunnerError("--fresh-start applies only to main/test")
        if args.template_root is not None and "prepare-lte" not in stages:
            raise RunnerError("--template-root applies only to prepare-lte")
        if args.cleanup_file and "cleanup" not in stages:
            raise RunnerError("--cleanup-file applies only to the cleanup stage")
        if len(stages) == 1:
            plan = build_requested_stage_plan(
                args.model,
                stages[0],
                native_config=config,
                configuration_sources=sources,
                timeout=args.timeout,
                memory_mib=args.memory_mib,
                no_core_dumps=args.no_core_dumps,
                iterations=args.iterations,
                fresh_start=args.fresh_start,
                lte_initialization=args.lte_initialization,
                t_exc=args.t_exc if args.t_exc is not None else 1.0,
                cleanup_files=args.cleanup_file,
                full=args.full,
                template_root=args.template_root,
            )
        else:
            plan = build_sequence_plan(
                args.model,
                stages,
                native_config=config,
                configuration_sources=sources,
                timeout=args.timeout,
                memory_mib=args.memory_mib,
                no_core_dumps=args.no_core_dumps,
                iterations=args.iterations,
                fresh_start=args.fresh_start,
                lte_initialization=args.lte_initialization,
                t_exc=args.t_exc if args.t_exc is not None else 1.0,
                cleanup_files=args.cleanup_file,
                template_root=args.template_root,
            )
        if args.auto:
            from .auto.entry import configure_auto, default_budgets
            default_attempts, default_iterations = default_budgets()
            plan = configure_auto(plan, cmfgen_root=config['cmfgen_root'], atomic_root=config['atomic_root'],
                max_attempts=args.auto_max_attempts if args.auto_max_attempts is not None else default_attempts,
                max_iterations=args.auto_max_iterations if args.auto_max_iterations is not None else default_iterations)
        if inspection:
            status_report["preflight"] = plan
            status_report["ready"] = plan["ready"]
            if args.json:
                print(json.dumps(status_report, indent=2))
            else:
                terminal.status(status_report)
            return 0 if plan["ready"] else 2
        if args.plan:
            if args.json:
                print(json.dumps(plan, indent=2))
            else:
                terminal.plan(plan)
            return 0 if plan["ready"] else 2
        if not args.json:
            (terminal if progress == "json" else live).plan(plan)
            if not plan["ready"]:
                return 2
        result = run_plan(plan, emit)
        if args.json:
            print(json.dumps(result, indent=2))
        else:
            terminal.result(result, preflight_warnings=plan.get("warnings", []))
        return 0 if result["status"] in {"tested", "succeeded"} else 2 if result["status"] == "preflight_failed" else 124 if result["status"] == "timeout" else 130 if result["status"] == "cancelled" else 1
    except (RunnerError, OSError, UnicodeError) as exc:
        if status_report is not None:
            status_report["ready"] = False
            status_report["preflight"] = {"stage": "main", "ready": False, "errors": [str(exc)], "warnings": []}
            if args.json:
                print(json.dumps(status_report, indent=2))
            else:
                terminal.status(status_report)
            return 2
        if args.json:
            print(json.dumps({"status": "preflight_failed", "error": str(exc)}))
        else:
            live.line("ERROR", f"Preflight failed: {exc}")
        return 2
    finally:
        signal.signal(signal.SIGTERM, old_handler)


if __name__ == "__main__":
    sys.exit(main())
