"""Explicit first-generation ostar recipes; legacy scripts are never executed.

Atomic declarations are read as data; shell launchers are never executed.
"""

import json
import math
import os
from pathlib import Path
import shlex
import shutil
import sys

from ..core.errors import RunnerError
from ..core.file_snapshot import snapshot
from .native_version import executable_revision
from ..model.initialization import deep_fresh_start_issue, inherited_grey_scaling_issue, lte_initialization_controls, opacity_lte_seed_controls
from ..model.pop_initialization import pop_initialization_controls, pop_source_evidence
from ..model.control_files import control_occurrences
from ..model.activity import inspect_model_activity
from ..model.preflight import inspect_model_preflight
from ..formats.tokens import parse_float_token
from .hydro_lte_alignment import preview_lte_hydro_alignment
from .flux_stdin import preview_flux_stdin
from ..model.validation import validate_rosseland_table, validate_rvtj_core
from ..model.checkpoint_state import EDDFACTOR_FILES, RESTART_FILES, eddfactor_depth_mismatch, inspect_restart
from ..model.templates import resolve_model_template


PROGRAMS = {"main": "cmfgen_dev.exe", "test": "cmfgen_dev.exe", "lte": "main_lte.exe",
            "hydro": "wind_hyd.exe", "flux": "cmf_flux.exe"}
# Observer passes use different grids/profiles. The legacy script discards
# these scratch caches between passes; retire them, including before
# the first pass so reruns cannot consume caches from an earlier invocation.
FLUX_CACHE_FILES = ("EDDFACTOR", "EDDFACTOR_INFO", "ES_J_CONV", "ES_J_CONV_INFO",
                    "J_COMP", "MEANOPAC", "TRANS_INFO")


def override_controls(text: str, values: dict) -> str:
    rows = control_occurrences(text)
    lines = text.splitlines(keepends=True)
    for key, value in values.items():
        if len(rows.get(key, [])) != 1:
            raise RunnerError(f"Expected exactly one [{key}] for control override")
        row = rows[key][0]
        index = row["line_index"]
        lines[index] = lines[index][:row["value_start"]] + str(value) + lines[index][row["value_end"]:]
    return "".join(lines)


def lte_vadat_errors(text: str) -> list[str]:
    """Controls the LTE stage requires in lte/VADAT (TEFF/LOGG align HYDRO_PARAMS)."""
    values = control_occurrences(text)
    errors = []
    for key in ("TEFF", "LOGG", "CHK_NG"):
        rows = values.get(key, [])
        valid = len(rows) == 1
        if valid and key == "CHK_NG":
            valid = rows[0]["value"].upper() in {"T", "F"}
        elif valid:
            number = parse_float_token(rows[0]["value"])
            valid = number is not None and math.isfinite(number) and (key != "TEFF" or number > 0)
        if not valid:
            errors.append(f"Missing, duplicate, or invalid LTE [{key}]")
    return errors


def _links(script: Path, atomic: Path) -> list[dict]:
    result = []
    for number, line in enumerate(script.read_text().splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        # Read only literal link declarations. All other shell text is ignored,
        # including commands continued across physical lines.
        if line.split(None, 1)[0] != "ln":
            continue
        try:
            words = shlex.split(line, comments=True)
        except ValueError as exc:
            raise RunnerError(f"Cannot parse {script}:{number}") from exc
        if not words or words[0] != "ln":
            continue
        if len(words) != 4 or words[1] != "-sf":
            raise RunnerError(f"Unsupported link declaration {script}:{number}")
        target, name = words[2:]
        if target == "He2_IN" and name == "T_IN":
            continue  # Restart link is main-only, not part of atomic setup.
        prefix = next((p for p in ("$ATOMIC/", "$atomic/", "$ATOMICNEW/") if target.startswith(p)), None)
        if not prefix or Path(name).name != name or name in {".", ".."}:
            raise RunnerError(f"Nonliteral atomic link {script}:{number}")
        relative = target[len(prefix):]
        if any(c in relative for c in "$`*?;|&<>") or ".." in Path(relative).parts:
            raise RunnerError(f"Unsafe atomic path {script}:{number}")
        resolved = (atomic / relative).resolve()
        if not resolved.is_relative_to(atomic):
            raise RunnerError(f"Atomic link escapes configured root: {target}")
        result.append({"name": name, "target": str(resolved), "source": str(script), "line": number})
    return result


def resolve_atomic_links(model: Path, stage: str, atomic: Path):
    """Read atomic setup data independently of shell entry-point behavior."""
    record = resolve_model_template(model, "atomic_links.json")
    manifest = Path(record["path"])
    groups = [("base", "batch.sh"), ("ions", "batch_ins.sh")]
    if stage == "flux":
        groups.append(("obs", "obs/batobs.sh"))
    explicit = record["origin"] != "packaged templates"
    links, fallback_links, sources, notes = [], [], [], []
    defaults = None
    for group, filename in groups:
        script = model / filename
        if not explicit and script.is_file():
            try:
                # Inspect atomic declarations only; never require a launcher hash,
                # interpreter, executable bit, sourced environment, or shell command.
                rows = _links(script, atomic)
                links.extend(rows)
                sources.append(script)
                continue
            except (OSError, UnicodeError, RunnerError) as exc:
                notes.append(f"Ignoring unusable atomic declarations in {filename}: {exc}")
        if defaults is None:
            defaults = json.loads(manifest.read_text())
            if not isinstance(defaults, dict) or set(defaults) - {"base", "ions", "obs"}:
                raise RunnerError(f"Invalid atomic link manifest: {manifest}")
        mapping = defaults.get(group, {})
        if not isinstance(mapping, dict):
            raise RunnerError(f"Invalid atomic link group {group}: {manifest}")
        declarations = links if explicit else fallback_links
        for name, relative in mapping.items():
            unsafe = (not name or Path(name).name != name or name in {".", ".."}
                      or not isinstance(relative, str) or not relative
                      or Path(relative).is_absolute() or ".." in Path(relative).parts)
            if unsafe:
                raise RunnerError(f"Unsafe atomic declaration {name}: {manifest}")
            target = (atomic / relative).resolve()
            if not target.is_relative_to(atomic):
                raise RunnerError(f"Atomic link escapes configured root: {name}")
            declarations.append({"name": name, "target": str(target), "source": str(manifest)})
        sources.append(manifest)
        notes.append(f"Atomic {group} declarations from {record['origin']}: {manifest}")
    # A launcher may declare both base and ion links. Packaged defaults fill
    # missing destinations across groups without overriding model choices.
    declared_names = {link["name"] for link in links}
    links.extend(link for link in fallback_links if link["name"] not in declared_names)
    return links, list(dict.fromkeys(sources)), notes


def build_run_plan(model: Path, *, stage: str, cmfgen_root: Path, atomic_root: Path,
                   threads=None, timeout=None, memory_mib=None, iterations=None, fresh_start=False,
                   no_core_dumps=False, lte_initialization=False, t_exc=1.0, pop_initialization=False,
                   opacity_lte_seed=False, lte_structure_seed=False, flux_diagnostics=False) -> dict:
    if flux_diagnostics and stage != "flux":
        raise RunnerError("Flux diagnostics require the flux stage")
    if stage not in PROGRAMS:
        raise RunnerError("Supported stages: test, main, lte, hydro, flux")
    if (threads is not None and threads < 1) or (memory_mib is not None and memory_mib < 128):
        raise RunnerError("Require positive threads and at least 128 MiB memory")
    if memory_mib is not None and sys.platform == "darwin":
        raise RunnerError("--memory-mib is unsupported on macOS: RLIMIT_AS cannot enforce "
                          "the requested address-space cap. Omit --memory-mib to inherit host limits.")
    if timeout is not None and (not math.isfinite(timeout) or timeout <= 0):
        raise RunnerError("--timeout must be a positive finite number of seconds")
    if iterations is not None and (iterations < 1 or stage != "main"):
        raise RunnerError("--iterations is a positive main-stage override only")
    if fresh_start and stage not in {"main", "test"}:
        raise RunnerError("--fresh-start applies only to main/test")
    if lte_structure_seed:
        opacity_lte_seed = True
    if opacity_lte_seed:
        if stage != 'test' or lte_initialization or pop_initialization:
            raise RunnerError('Opacity LTE seed is an exclusive zero-iteration startup test')
        lte_initialization = True
    if pop_initialization and lte_initialization:
        raise RunnerError("Select only one temporary initialization method")
    if pop_initialization and stage not in {"main", "test"}:
        raise RunnerError("POP initialization applies only to main/test")
    if lte_initialization and stage not in {"main", "test"}:
        raise RunnerError("--lte-initialization applies only to main/test")
    if lte_initialization and (not math.isfinite(t_exc) or t_exc <= 0):
        raise RunnerError("T_EXC must be positive and finite (units of 10^4 K)")
    model, cmfgen_root, atomic_root = (p.expanduser().resolve() for p in (model, cmfgen_root, atomic_root))
    if not model.is_dir() or not (model / "VADAT").is_file() or not (model / "MODEL_SPEC").is_file():
        raise RunnerError("Not a model workspace")
    cwd = model / "lte" if stage in {"lte", "hydro"} else model / "obs" if stage == "flux" else model
    errors, warnings = [], []
    retired_caches = []
    restart = inspect_restart(model, fresh_start=fresh_start) if stage in {"main", "test"} else None
    continuing = restart is not None and restart["mode"] == "continuation"
    initialization = None
    if lte_initialization:
        if continuing:
            errors.append("LTE initialization applies to fresh startup; explicitly select --fresh-start to retire checkpoints")
        try:
            initializer = opacity_lte_seed_controls if opacity_lte_seed else lte_initialization_controls
            if opacity_lte_seed:
                initializer((model / "VADAT").read_text(), t_exc, structure=lte_structure_seed)
            else:
                initializer((model / "VADAT").read_text(), t_exc)
        except (ValueError, OSError) as exc:
            errors.append(str(exc))
        vadat = model / "VADAT"
        if vadat.is_symlink() or vadat.stat().st_nlink != 1:
            errors.append("Refusing unsafe writable VADAT for LTE initialization")
        initialization = {"method": "LTE", "t_exc": t_exc, "temporary": True}
        if opacity_lte_seed:
            initialization['opacity_seed'] = True
        if lte_structure_seed:
            from ..model.lte_structure_seed import lte_structure_source
            try:
                initialization['structure_seed'] = lte_structure_source(model)
            except (OSError, ValueError) as exc:
                errors.append(str(exc))
        warnings.append("Fresh LTE initial populations: DC_METH=LTE, T_EXC=" + str(t_exc) + " (10^4 K). VADAT will be restored afterward; convergence remains unassessed.")
    if pop_initialization:
        if continuing:
            errors.append("POP initialization applies only to fresh startup; continuation checkpoints are preserved")
        try:
            pop_initialization_controls((model / "VADAT").read_text())
        except (ValueError, OSError) as exc:
            errors.append(str(exc))
        vadat = model / "VADAT"
        if vadat.is_symlink() or vadat.stat().st_nlink != 1:
            errors.append("Refusing unsafe writable VADAT for POP initialization")
        initialization = {"method": "POP", "temporary": True}
        warnings.append("Fresh POP initialization: temporary DC_METH=POP; native source-model compatibility must be verified.")
    if restart:
        errors.extend(restart["errors"])
        warnings.extend(restart["warnings"])
    activity = inspect_model_activity(model)
    if not activity["safe_to_modify"]:
        errors.append(activity["reason"])
    exe = cmfgen_root / "exe" / PROGRAMS[stage]
    if not exe.is_file() or not os.access(exe, os.X_OK):
        errors.append(f"Executable is missing or non-executable: {exe}")
    if not cwd.is_dir() or not os.access(cwd, os.W_OK | os.X_OK):
        errors.append(f"Workspace is not writable: {cwd}")
    if shutil.disk_usage(model).free < 1024**3:
        errors.append("Runner requires at least 1 GiB free; actual scratch requirements may be larger")
    hydro_controls = control_occurrences((cwd / "HYDRO_PARAMS").read_text()) if stage == "hydro" and (cwd / "HYDRO_PARAMS").is_file() else {}
    old_model = False
    if stage == "hydro":
        rows = hydro_controls.get("OLD_MOD", [])
        if len(rows) != 1 or rows[0]["value"].upper() not in {"T", "F"}:
            errors.append("Hydro requires exactly one boolean [OLD_MOD] in HYDRO_PARAMS")
        else:
            old_model = rows[0]["value"].upper() == "T"
    required = (["VADAT", "MODEL_SPEC", "IN_ITS"] + ([] if continuing else ["GAMMAS_IN", "He2_IN"])) if stage in {"main", "test"} else (
        ["VADAT", "MODEL_SPEC", "GRID_PARAMS"] if stage == "lte" else
        ["HYDRO_PARAMS", "ROSSELAND_LTE_TAB", "MODEL_SPEC"] + (["RVTJ"] if old_model else []) if stage == "hydro" else
        ["CMF_FLUX_PARAM_INIT", "IN_FILE", "../RVTJ", "../MODEL", "../MODEL_SPEC"])
    if stage in {'main','test'} and not continuing and not lte_structure_seed:
        vadat_rows = control_occurrences((model/'VADAT').read_text())
        truth = lambda key: len(vadat_rows.get(key, [])) == 1 and vadat_rows[key][0]['value'].upper().strip('.') in {'T','TRUE'}
        if truth('LTE_EST') and not truth('LIN_INT'):
            required.append('FIN_CAL_GRID')
    flux_stdin = None
    if stage == 'flux':
        try:
            flux_stdin = preview_flux_stdin(model)
            if flux_stdin['create']:
                warnings.append('Missing obs/IN_FILE will be generated at launch using MODEL [MASS], parent RVTJ, and ONLY_OBS_LINES=F.')
        except (OSError, ValueError, UnicodeError) as exc:
            errors.append(f'Invalid flux IN_FILE: {exc}')
    for name in required:
        if stage == 'flux' and name == 'IN_FILE':
            continue  # Validated above, or planned for creation under the run lock.
        path = cwd / name
        if not path.is_file() or not path.stat().st_size:
            errors.append(f"Required nonempty input missing: {path}")
    if stage == "flux" and (model / "RVTJ").is_file():
        try:
            validate_rvtj_core(model / "RVTJ", model / "MODEL_SPEC")
        except (OSError, ValueError, UnicodeError) as exc:
            errors.append(f"Invalid flux input RVTJ: {exc}. Regenerate a finite atmosphere before spectral synthesis.")
    if stage in {"main", "test"}:
        control = model / "IN_ITS"
        rows = control_occurrences(control.read_text()).get("FINAL_OUTPUT_ONLY", []) if control.is_file() else []
        if any(r["value"].upper().strip(".") in {"T", "TRUE"} for r in rows):
            errors.append("FINAL_OUTPUT_ONLY is an output-only native mode; set it to F before running main/test iterations")
        adjustment = model / "ADJUST_CORRECTIONS"
        if adjustment.is_symlink() or (adjustment.exists() and
                (not adjustment.is_file() or adjustment.stat().st_nlink != 1)):
            errors.append("ADJUST_CORRECTIONS must be an unshared regular file")
        for issue in inspect_model_preflight(model)["issues"]:
            if not continuing and issue["code"] == "checkpoint-grid-ignored":
                continue  # A fresh start rebuilds the grid from VADAT.
            if continuing and issue["code"] in {"deep-fresh-start", "inherited-grey-scaling"}:
                continue  # Only a fresh start interpolates the *_IN source model.
            if not continuing and issue["code"] == "stale-radiation-cache":
                continue  # Retired below for this fresh start.
            if continuing and issue['code'] != 'structure-update-required' and (issue["file"] == "RVSIG_COL" or issue["code"] in {"missing-gamma-input", "empty-gamma-input", "unpromoted-lte-result"}):
                warnings.append("Fresh-start input check (not used by continuation): " + issue["message"])
                continue
            (errors if issue["severity"] == "error" else warnings).append(issue["message"])
        if not continuing:
            # Preflight omits these while a usable checkpoint exists; --fresh-start still interpolates *_IN.
            for message in (deep_fresh_start_issue(model), inherited_grey_scaling_issue(model)):
                if message and message not in warnings:
                    warnings.append(message)
            stale = eddfactor_depth_mismatch(model)
            if stale:
                retired_caches = list(EDDFACTOR_FILES)
                warnings.append(f"Retiring EDDFACTOR and EDDFACTOR_INFO ({stale[0]} depth points) for this fresh start "
                                f"with MODEL_SPEC [ND]={stale[1]}; CMFGEN recomputes them.")
    links, recipe_files = [], []
    if stage != "hydro":
        try:
            links, recipe_files, notes = resolve_atomic_links(model, stage, atomic_root)
            warnings.extend(notes)
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
    spec_path = cwd / "MODEL_SPEC" if stage == "lte" else model / "MODEL_SPEC"
    controls = control_occurrences(spec_path.read_text()) if spec_path.is_file() else {}
    if stage == "lte":
        try:
            nd, nc, np_ = (int(controls[key][0]["value"]) for key in ("ND", "NC", "NP"))
            if nd < 1 or nc < 0 or np_ != nd+nc or any(len(controls[k]) != 1 for k in ("ND", "NC", "NP")):
                raise ValueError()
        except (KeyError, IndexError, ValueError):
            errors.append("LTE requires unique integer ND/NC/NP with ND > 0 and NP = ND + NC")
        errors.extend(lte_vadat_errors((cwd / "VADAT").read_text() if (cwd / "VADAT").is_file() else ""))
    elif stage == "hydro":
        try:
            nd_rows = controls["ND"]
            hydro_nd = int(nd_rows[0]["value"])
            if len(nd_rows) != 1 or hydro_nd < 1:
                raise ValueError()
        except (KeyError, IndexError, ValueError):
            hydro_nd = None
            errors.append("Hydro requires exactly one positive integer [ND] in lte/MODEL_SPEC")
        table = cwd / "ROSSELAND_LTE_TAB"
        if table.is_file():
            try:
                validate_rosseland_table(table)
            except (OSError, ValueError, UnicodeError) as exc:
                errors.append(f"Invalid hydro input ROSSELAND_LTE_TAB: {exc}. Rerun the LTE stage.")
            dependencies = [cwd / name for name in ("VADAT", "MODEL_SPEC", "GRID_PARAMS") if (cwd / name).is_file()]
            if dependencies and table.stat().st_mtime_ns < max(path.stat().st_mtime_ns for path in dependencies):
                errors.append("ROSSELAND_LTE_TAB predates an LTE input; rerun the LTE stage before hydro.")
    active = set()
    for key, rows in controls.items():
        if not key.endswith(("_ISF", "_NSF")):
            continue
        try:
            values = [int(value.strip()) for value in rows[0]["value"].split(",")]
            expected = 3 if key.endswith("_ISF") else 2
            if len(rows) != 1 or len(values) != expected or min(values) < 0:
                raise ValueError()
            # ISF = important variables, superlevels, full levels. NV=0 does
            # NOT disable an ion: NS controls whether it is present.
            ns = values[1] if expected == 3 else values[0]
            if ns > 0:
                active.add(key[:-4].upper())
        except ValueError:
            errors.append(f"Invalid or duplicate ion dimensions [{key}]")
    kept, seen, local_atomic_files = [], {}, []
    for link in links:
        previous = seen.get(link["name"])
        if previous is not None:
            if previous["target"] != link["target"]:
                errors.append(
                    f"Conflicting atomic targets for {link['name']}: "
                    f"{previous['target']} (from {previous['source']}) and "
                    f"{link['target']} (from {link['source']})"
                )
            continue
        seen[link["name"]] = link
        destination = cwd / link["name"]
        if destination.exists() and not destination.is_symlink():
            if not destination.is_file() or not os.access(destination, os.R_OK):
                errors.append(f"Atomic destination is not a readable regular file: {destination}")
            else:
                # A model-local copy can deliberately override shared data.
                # It is an input, not a link for the runner to install.
                local_atomic_files.append({**link, "path": str(destination)})
                warnings.append(f"Using model-local atomic data unchanged: {destination}")
            continue
        target = Path(link["target"])
        if not target.is_file() or not os.access(target, os.R_OK):
            ion = link["name"].split("_", 1)[0].upper()
            if link["name"].endswith("_F_TO_S") and ion not in active:
                warnings.append(f"Skipping unavailable inactive-ion link: {link['name']}")
                continue
            errors.append(f"Atomic target is not a readable file: {link['name']} -> {target}")
        kept.append(link)
    if stage in {"main", "test"} and not continuing:
        kept.append({"name": "T_IN", "target": str(model / "He2_IN"), "source": "recipe"})
    permitted_links = set(seen) | {"T_IN"} | {Path(name).name for name in required}
    if stage == "hydro" and cwd.is_dir():
        # The preceding LTE stage leaves its atomic links in this shared
        # workspace. wind_hyd does not use them, but they are known read-only
        # residue when they still resolve inside the configured atomic root.
        for path in cwd.iterdir():
            if not path.is_symlink() or path.name in {"WIND_HYD", "RVSIG_COL_NEW"}:
                continue
            try:
                target = path.resolve(strict=True)
                inherited = target.is_file() and target.is_relative_to(atomic_root)
            except OSError:
                inherited = False
            if inherited:
                permitted_links.add(path.name)
    if cwd.is_dir():
        for path in cwd.iterdir():
            if path.is_symlink() and path.name not in permitted_links:
                errors.append(f"Unclassified symlink in execution workspace: {path}; inspect before running")
    passes = []
    if stage == "flux":
        def spectrum_pass(velocity):
            value = f"{velocity}.0D0"
            return {"id": f"flux-{velocity}", "output": f"obs_fin_{velocity}",
                    "overrides": {"VTURB_FIX": value, "VTURB_MIN": value, "VTURB_MAX": "250.0D0"}}

        continuum = {"NUM_ES": "1", "DO_SOB_LINES": "F", "GLOBAL_LINE": "SOB"}
        template_path = cwd / "CMF_FLUX_PARAM_INIT"
        template_controls = control_occurrences(template_path.read_text()) if template_path.is_file() else {}
        if flux_diagnostics:
            from .flux_diagnostics import check_targets
            try:
                check_targets(cwd)
            except RunnerError as exc:
                errors.append(str(exc))
            # The 10 km/s pass has the finest sampling in the ostar-v1 recipe.
            methods = template_controls.get("INT_METH", [])
            if len(methods) != 1 or methods[0]["value"].upper() != "ETAZ":
                errors.append("Flux diagnostics require ETAZ [INT_METH] in CMF_FLUX_PARAM_INIT")
            for key in ("WR_DFR", "WR_IP"):
                if len(template_controls.get(key, [])) > 1:
                    errors.append(f"Duplicate [{key}] in CMF_FLUX_PARAM_INIT")
        # The reviewed sed recipe only replaces existing rows. These EW
        # bounds are optional in rd_cmf_flux_controls.f (with these defaults),
        # and this pass disables Sobolev EWs. Do not require or insert them
        # in older templates. Present duplicates still fail override checks.
        for key, value in (("SOB_EW_LAM_BEG", "900.0D0"), ("SOB_EW_LAM_END", "5.0E+04")):
            if key in template_controls:
                continuum[key] = value
            else:
                warnings.append(f"Optional [{key}] absent; leaving native default (continuum disables Sobolev EWs)")
        # Always finish on the finest grid so native files in obs/ match obs_fin_10.
        passes = [spectrum_pass(15), spectrum_pass(20),
                  {"id": "continuum", "overrides": continuum, "output": "obs_cont"},
                  spectrum_pass(10)]
        if flux_diagnostics:
            for step in passes:
                step["diagnostics"] = step["id"] == "flux-10"
                flag = "T" if step["diagnostics"] else "F"
                step["overrides"].update(WR_DFR=flag, WR_IP=flag)
    elif stage == "hydro":
        prefix = "RVTJ\n" if old_model else ""
        stdin = prefix + "/null\ne\n" + (f"{hydro_nd}\n" if hydro_nd is not None else "\n") + "\n"
        passes = [{"id": "hydro", "overrides": {}, "stdin": {
            "mode": "generated", "plot_device": "/null", "plot_command": "e",
            "structure_file": "RVTJ" if old_model else None,
            "output_depth_points": hydro_nd, "maximum_optical_depth": "native default", "text": stdin,
        }}]
    else:
        passes = [{"id": stage, "overrides": {"NUM_ITS": "0" if stage == "test" else str(iterations)} if stage == "test" or iterations is not None else {}}]
    for step in passes:
        filename = "CMF_FLUX_PARAM_INIT" if stage == "flux" else "IN_ITS"
        if step["overrides"] and (cwd / filename).is_file():
            try:
                values = step["overrides"]
                if stage == "flux" and flux_diagnostics:
                    # Optional output switches can be inserted by TemporaryControl.
                    values = {k: v for k, v in values.items() if k not in {"WR_DFR", "WR_IP"}}
                override_controls((cwd / filename).read_text(), values)
            except RunnerError as exc:
                errors.append(str(exc))
    for filename in ("IN_ITS", "CMF_FLUX_PARAM"):
        path = cwd / filename
        if path.is_symlink() or (path.exists() and path.stat().st_nlink != 1):
            errors.append(f"Refusing symlinked writable control: {cwd / filename}")
    paths = {cwd / name for name in required} | set(recipe_files)
    if (initialization or {}).get('structure_seed'):
        evidence = initialization['structure_seed']
        paths.add(Path(evidence['source']['path']))
        paths.update(Path(item['path']) for item in evidence['dependencies'])
    paths.update(Path(entry["path"]) for entry in local_atomic_files)
    if stage in {"main", "test"}:
        paths.add(model / "ADJUST_CORRECTIONS")
        if (model / "ROSSELAND_LTE_TAB").is_file():
            paths.add(model / "ROSSELAND_LTE_TAB")
    paths.update(cwd.glob("*_IN"))
    if stage in {"main", "test"}:
        # Snapshot absent files too: a newly appeared checkpoint changes the
        # startup mode and must invalidate a previously prepared plan.
        paths.update(model / name for name in RESTART_FILES)
        if continuing:
            paths.add(model / "MODEL")
            if (model / "RVTJ").is_file():
                # RVTJ is the numerical-health proxy used during restart
                # preflight, so execution must see the same file we checked.
                paths.add(model / "RVTJ")
    paths.update(path for path in (model / "RVSIG_COL", model / "HYDRO_DEFAULTS", model / "RDINR") if path.is_file())
    paths.update(model / name for name in retired_caches)
    if stage == "flux":
        paths.update(model.glob("POP*"))
        paths.update(cwd / name for name in FLUX_CACHE_FILES if (cwd / name).exists())
    lte_alignment = preview_lte_hydro_alignment(model) if stage == "hydro" and not old_model else None
    if lte_alignment:
        if not lte_alignment["ready"]:
            errors.extend(lte_alignment["issues"])
        else:
            paths.update(Path(name) for name in lte_alignment["file_digests"])
            if lte_alignment["changed"]:
                warnings.append(f"Before hydro, align MU_ATOM with LTE: {lte_alignment['current']} -> {lte_alignment['proposed']}")
    plan = {"lte_composition_alignment": lte_alignment, "schema_version": 1, "profile": "ostar-v1", "stage": stage, "model": str(model), "cwd": str(cwd),
            "executable": str(exe), "executable_snapshot": snapshot(exe),
            "native_patch_revision": executable_revision(exe) if stage in {"main", "test"} else None, "links": kept, "passes": passes,
            "local_atomic_files": local_atomic_files,
            "inputs": [snapshot(path) for path in sorted(paths)], "threads": threads, "timeout": timeout,
            "memory_mib": memory_mib, "no_core_dumps": no_core_dumps, "errors": errors, "warnings": warnings,
            "fresh_start": fresh_start, "initialization": initialization,
            "flux_stdin": flux_stdin,
            "restart": restart,
            "permitted_links": sorted(permitted_links),
            "cache_files": list(FLUX_CACHE_FILES) if stage == "flux" else retired_caches,
            "ready": not errors, "cleanup": "retire flux caches before each pass; retain diagnostics and atomic links; recovery retains fresh inputs, history, and diagnostic excerpts",
            "scientific_acceptance": "not assessed", "launches_legacy_scripts": False}
    if pop_initialization:
        try:
            plan['pop_source_evidence'] = pop_source_evidence(model, plan)
        except (OSError, ValueError) as exc:
            errors.append(str(exc))
            plan['ready'] = False
    return plan
