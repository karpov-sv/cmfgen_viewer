from __future__ import annotations

import os
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path

import pytest

from cmfgen_viewer.runner.runtime import find_workflow_processes, inspect_workflow_runtime


def _empty_proc(root: Path) -> Path:
    proc_root = root / "proc"
    proc_root.mkdir()
    (proc_root / "uptime").write_text("1000.0 0.0\n", encoding="ascii")
    return proc_root


def test_runtime_distinguishes_unavailable_monitoring_from_idle(tmp_path):
    model = tmp_path / "model"
    model.mkdir()
    unavailable = inspect_workflow_runtime(model, "main", proc_root=tmp_path / "missing-proc")
    assert not unavailable["active"]
    assert not unavailable["monitoring_available"]
    assert unavailable["workspace_available"]
    idle = inspect_workflow_runtime(model, "main", proc_root=_empty_proc(tmp_path))
    assert not idle["active"]
    assert idle["monitoring_available"]


def _write_fake_process(
    proc_root: Path,
    pid: int,
    *,
    cwd: Path,
    command: str,
    comm: str,
) -> None:
    process = proc_root / str(pid)
    process.mkdir()
    os.symlink(cwd, process / "cwd")
    (process / "cmdline").write_bytes(command.encode("utf-8") + b"\0")
    (process / "comm").write_text(f"{comm}\n", encoding="utf-8")
    ticks = int(os.sysconf("SC_CLK_TCK"))
    fields = ["R"] + ["0"] * 50
    fields[1] = "42"
    fields[11] = str(2 * ticks)
    fields[12] = str(ticks)
    fields[19] = str(500 * ticks)
    (process / "stat").write_text(
        f"{pid} ({comm}) " + " ".join(fields) + "\n",
        encoding="ascii",
    )
    (process / "status").write_text(
        "Name:\ttest\nState:\tR (running)\nVmRSS:\t2048 kB\nThreads:\t4\n",
        encoding="utf-8",
    )


def _write_flux_spectrum(path: Path) -> None:
    path.write_text(
        "Continuum Frequencies (3)\n"
        "1.0 2.0 3.0\n"
        "Observed intensity (Janskys)\n"
        "4.0 5.0 6.0\n",
        encoding="utf-8",
    )


def _runner_journal(model, stage, steps, *, name='20261221T150000Z-run', status='succeeded'):
    journal = model / '.cmfgen-runs' / name
    journal.mkdir(parents=True)
    result_steps = [dict(step, status='succeeded', returncode=0) for step in steps]
    for step in result_steps:
        if 'output' in step:
            step['output'] = str(model / 'obs' / step['output'])
    (journal / 'result.json').write_text(json.dumps({'stage': stage, 'status': status, 'passes': result_steps}))
    (journal / 'plan.json').write_text(json.dumps({'stage': stage, 'passes': steps}))
    native_name = 'OUTGEN' if stage == 'main' else 'OUT_FLUX'
    archived = journal / steps[-1]['id']
    archived.mkdir()
    source = model / native_name if stage == 'main' else model / 'obs' / native_name
    shutil.copy2(source, archived / native_name)
    return journal


def test_main_progress_uses_matching_effective_iteration_request_after_restoration(tmp_path):
    model = tmp_path / 'model'
    model.mkdir()
    (model / 'IN_ITS').write_text('30 [NUM_ITS]\n')
    output = 'Model started on: today\n' + ''.join(
        f'Current great iteration count is {i}\nMaximm changes as returned by SOLVEBA_V13 is 0.1\n'
        for i in range(77, 97))
    (model / 'OUTGEN').write_text(output)
    journal = _runner_journal(model, 'main', [{'id': 'main', 'overrides': {'NUM_ITS': '20'}}])
    (journal / 'main' / 'IN_ITS').write_text('20 [NUM_ITS]\n')
    runtime = inspect_workflow_runtime(model, 'main', proc_root=_empty_proc(tmp_path))
    assert runtime['progress']['maximum'] == 20
    assert runtime['progress']['completed'] == 20
    assert runtime['progress']['percent'] == 100
    # A subsequent external run must not inherit the old journal's request.
    (model / 'OUTGEN').write_text(output + 'external run\n')
    progress = inspect_workflow_runtime(model, 'main', proc_root=tmp_path / 'proc')['progress']
    assert progress['maximum'] == 30


def test_main_journal_matches_compacted_logs_only_within_original_run(tmp_path):
    from cmfgen_viewer.model.recovery_files import copy_recovery, RECOVERY_FILE_LIMIT
    from cmfgen_viewer.model.journal_evidence import matching_runner_run

    model = tmp_path / 'model'
    model.mkdir()
    live = model / 'OUTGEN'
    live.write_text('Model started on: today\n' + 'x' * (RECOVERY_FILE_LIMIT + 100)
                    + '\nCurrent great iteration count is 20\n')
    journal = _runner_journal(model, 'main', [{'id': 'main', 'overrides': {}}])
    report_path = journal / 'result.json'
    report = json.loads(report_path.read_text())
    epoch = live.stat().st_mtime
    report.update(started_at=datetime.fromtimestamp(epoch - 10, timezone.utc).isoformat(),
                  finished_at=datetime.fromtimestamp(epoch + 10, timezone.utc).isoformat())
    report_path.write_text(json.dumps(report))
    copy_recovery(live, journal / 'main' / 'OUTGEN')
    assert matching_runner_run(model, 'main') is not None
    # Reusing an identical tail later is insufficient evidence of this run.
    os.utime(live, (epoch + 100, epoch + 100))
    assert matching_runner_run(model, 'main') is None


def test_main_progress_survives_a_rollback_to_an_older_accepted_output(tmp_path):
    model = tmp_path / 'model'
    model.mkdir()
    (model / 'IN_ITS').write_text('30 [NUM_ITS]\n')
    accepted = 'Model started on: today\n' + ''.join(
        f'Current great iteration count is {i}\nMaximm changes as returned by SOLVEBA_V13 is 0.1\n'
        for i in range(77, 97))
    (model / 'OUTGEN').write_text(accepted)
    older = _runner_journal(model, 'main', [{'id': 'main', 'overrides': {'NUM_ITS': '20'}}])
    (older / 'main' / 'IN_ITS').write_text('20 [NUM_ITS]\n')
    restored = model / 'restored-OUTGEN'
    shutil.copy2(model / 'OUTGEN', restored)
    # A newer, failed attempt wrote its own log; rollback then restores the accepted one (copy2).
    (model / 'OUTGEN').write_text(accepted + 'Current great iteration count is 97\nfailed attempt\n')
    newer = _runner_journal(model, 'main', [{'id': 'main', 'overrides': {'NUM_ITS': '5'}}],
                            name='20261221T160000Z-run', status='failed')
    (newer / 'main' / 'IN_ITS').write_text('5 [NUM_ITS]\n')
    shutil.copy2(restored, model / 'OUTGEN')
    progress = inspect_workflow_runtime(model, 'main', proc_root=_empty_proc(tmp_path))['progress']
    assert progress['maximum'] == 20 and progress['completed'] == 20


@pytest.fixture
def completed_runner_flux(tmp_path):
    model = tmp_path / 'model'
    obs = model / 'obs'
    obs.mkdir(parents=True)
    (model / 'IN_ITS').write_text('30 [NUM_ITS]\n')
    (model / 'OUTGEN').write_text('Model started on: today\nCurrent great iteration count is 20\n')
    (model / 'MODEL').write_text('current atmosphere\n')
    # This legacy contract and failed log must not describe the native runner.
    (obs / 'batobs.sh').write_text('mv -f OBSFRAME obs_fin\n')
    _write_flux_spectrum(obs / 'obs_fin')
    (obs / 'batobs.log').write_text('Fortran runtime error: old failure\n')
    for path in obs.iterdir():
        os.utime(path, (100, 100))
    (obs / 'OUT_FLUX').write_text('LS loop 84 is finished\nCMF_FLUX has finished\n')
    steps = []
    for id, name in [('flux-15', 'obs_fin_15'), ('flux-10', 'obs_fin_10'),
                     ('flux-20', 'obs_fin_20'), ('continuum', 'obs_cont')]:
        _write_flux_spectrum(obs / name)
        steps.append({'id': id, 'overrides': {}, 'output': name})
    journal = _runner_journal(model, 'flux', steps)
    return model, obs, journal, _empty_proc(tmp_path)


def test_runner_flux_status_uses_current_journal_products(completed_runner_flux):
    model, obs, journal, proc = completed_runner_flux
    runtime = inspect_workflow_runtime(model, 'main', proc_root=proc)
    diagnostic = next(item for item in runtime['diagnostics'] if item['phase'] == 'flux')
    assert diagnostic['status'] == 'succeeded', diagnostic
    flux = next(item['progress'] for item in runtime['recorded_progress'] if item['phase'] == 'flux')
    assert flux['current'] == flux['maximum'] == 4
    assert flux['percent'] == 100
    # Script edits are not input changes for a runner that never executes them.
    path = obs / 'batobs.sh'
    future = (obs / 'OUT_FLUX').stat().st_mtime + 100
    os.utime(path, (future, future))
    runtime = inspect_workflow_runtime(model, 'main', proc_root=proc)
    assert runtime['diagnostics'][-1]['status'] == 'succeeded'
    assert runtime['recorded_progress'][-1]['progress']['current'] == 4


@pytest.mark.parametrize('problem', ['missing', 'invalid', 'new-main', 'failed-pass', 'new-input'])
def test_runner_journal_does_not_hide_incomplete_or_stale_flux(completed_runner_flux, problem):
    model, obs, journal, proc = completed_runner_flux
    if problem == 'missing':
        (obs / 'obs_fin_10').unlink()
    elif problem == 'invalid':
        (obs / 'obs_fin_20').write_text('broken spectrum\n')
    elif problem == 'new-main':
        path = model / 'OUTGEN'
        epoch = max(p.stat().st_mtime for p in obs.iterdir()) + 10
        os.utime(path, (epoch, epoch))
    elif problem == 'new-input':
        path = obs / 'CMF_FLUX_PARAM_INIT'
        path.write_text('edited input\n')
        epoch = max(p.stat().st_mtime for p in obs.iterdir()) + 10
        os.utime(path, (epoch, epoch))
    else:
        path = journal / 'result.json'
        report = json.loads(path.read_text())
        report['status'] = 'failed'
        report['passes'][-1]['status'] = 'failed'
        path.write_text(json.dumps(report))
    runtime = inspect_workflow_runtime(model, 'main', proc_root=proc)
    assert runtime['diagnostics'][-1]['status'] == 'incomplete'


def test_new_external_flux_run_falls_back_to_native_detection(completed_runner_flux):
    model, obs, journal, proc = completed_runner_flux
    # Even a successful new native invocation cannot use an old runner's plan.
    (obs / 'OUT_FLUX').write_text('Another external invocation\nCMF_FLUX has finished\n')
    runtime = inspect_workflow_runtime(model, 'main', proc_root=proc)
    assert runtime['diagnostics'][-1]['status'] == 'incomplete'
    assert 'obs_fin' in str(runtime['diagnostics'][-1]['details'])


def test_corrupt_runner_report_falls_back_without_breaking_runtime(completed_runner_flux):
    model, obs, journal, proc = completed_runner_flux
    (journal / 'result.json').write_text('{truncated')
    runtime = inspect_workflow_runtime(model, 'main', proc_root=proc)
    assert runtime['diagnostics'][-1]['status'] == 'incomplete'


def test_process_detection_requires_expected_name_and_exact_working_directory(
    tmp_path: Path,
) -> None:
    target = tmp_path / "model" / "lte"
    target.mkdir(parents=True)
    other = tmp_path / "other"
    other.mkdir()
    proc_root = _empty_proc(tmp_path)
    _write_fake_process(
        proc_root,
        123,
        cwd=target,
        command="/opt/cmfgen/exe/main_lte.exe",
        comm="main_lte.exe",
    )
    _write_fake_process(proc_root, 124, cwd=target, command="zsh", comm="zsh")
    _write_fake_process(
        proc_root,
        125,
        cwd=other,
        command="/opt/cmfgen/exe/main_lte.exe",
        comm="main_lte.exe",
    )

    processes = find_workflow_processes(target, "lte", proc_root=proc_root, now_epoch=2000)

    assert len(processes) == 1
    process = processes[0]
    assert process["pid"] == 123
    assert process["state"] == "running"
    assert process["elapsed"] == "00:08:20"
    assert process["cpu_time"] == "00:00:03"
    assert process["rss"] == "2.0 MB"
    assert process["threads"] == 4


def test_main_progress_reads_iterations_and_convergence_metrics(tmp_path: Path) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    model.mkdir()
    (model / "IN_ITS").write_text("20 [NUM_ITS]\n", encoding="utf-8")
    (model / "OUTGEN").write_text(
        "Luminosity of star (d=1,ND)(iteration 11) is: 2.0100E+05 2.0000E+05\n"
        "Maximm changes as returned by SOLVEBA_V9 is 4.25E-01\n"
        "Current great iteration count is 12\n",
        encoding="utf-8",
    )

    runtime = inspect_workflow_runtime(model, "main", proc_root=proc_root)

    assert runtime["active"] is False
    progress = runtime["progress"]
    assert progress is not None
    assert progress["current"] == 12
    assert progress["maximum"] == 20
    assert progress["percent"] == 55.0
    metrics = {item["label"]: item["value"] for item in progress["metrics"]}
    assert metrics["Luminosity difference"] == "+0.5%"
    assert metrics["Latest maximum change"] == "0.425"


def test_main_progress_counts_only_iterations_in_latest_appended_run(tmp_path: Path) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    model.mkdir()
    (model / "IN_ITS").write_text("30 [NUM_ITS]\n", encoding="utf-8")
    (model / "OUTGEN").write_text(
        "Model started on: 01-Jan-2026 10:00:00\n"
        "Current great iteration count is 34\n"
        "Luminosity of star (iteration 34) is: 2.1E+05 2.0E+05\n"
        "Maximm changes as returned by SOLVEBA_V13 is 4.0E-01\n"
        "Current great iteration count is 35\n"
        "Model started on: 02-Jan-2026 10:00:00\n"
        "Current great iteration count is 36\n",
        encoding="utf-8",
    )

    progress = inspect_workflow_runtime(model, "main", proc_root=proc_root)["progress"]

    assert progress is not None
    assert progress["current"] == 1
    assert progress["maximum"] == 30
    assert progress["percent"] == 0.0
    assert progress["detail"] == "Run iteration 1 of 30 requested"
    metrics = {item["label"]: item["value"] for item in progress["metrics"]}
    assert metrics["Current run iteration"] == "1"
    assert metrics["Global great iteration"] == "36"
    assert "Luminosity difference" not in metrics
    assert "Latest maximum change" not in metrics


def test_main_run_progress_counts_markers_instead_of_skipped_global_numbers(
    tmp_path: Path,
) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    model.mkdir()
    (model / "IN_ITS").write_text("3 [NUM_ITS]\n", encoding="utf-8")
    (model / "OUTGEN").write_text(
        "Model started on: 01-Jan-2026 10:00:00\n"
        "Current great iteration count is 1\n"
        "Current great iteration count is 2\n"
        "Current great iteration count is 4\n",
        encoding="utf-8",
    )

    progress = inspect_workflow_runtime(model, "main", proc_root=proc_root)["progress"]

    assert progress is not None
    assert progress["current"] == 3
    assert progress["percent"] == pytest.approx(66.7)
    metrics = {item["label"]: item["value"] for item in progress["metrics"]}
    assert metrics["Global great iteration"] == "4"


def test_main_runtime_detects_cmf_flux_processes_in_obs_subdirectory(tmp_path: Path) -> None:
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    proc_root = _empty_proc(tmp_path)
    _write_fake_process(
        proc_root,
        123,
        cwd=obs,
        command="/opt/cmfgen/exe/cmf_flux.exe",
        comm="cmf_flux.exe",
    )
    _write_fake_process(
        proc_root,
        124,
        cwd=obs,
        command="tcsh ./batobs.sh",
        comm="tcsh",
    )

    runtime = inspect_workflow_runtime(
        model,
        "main",
        proc_root=proc_root,
        now_epoch=2000,
    )

    assert runtime["active"] is True
    assert runtime["phase"] == "flux"
    assert runtime["phase_label"] == "CMF_FLUX"
    assert {process["pid"] for process in runtime["processes"]} == {123, 124}


def test_cmf_flux_progress_tracks_script_passes_and_latest_loop(tmp_path: Path) -> None:
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    proc_root = _empty_proc(tmp_path)
    (obs / "bat_ins.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE >>& batobs.log\n" * 3,
        encoding="utf-8",
    )
    (obs / "batobs.sh").write_text(
        "source bat_ins.sh\n$PROG_CMF_OBS < IN_FILE >>& batobs.log\n",
        encoding="utf-8",
    )
    (obs / "batobs.log").write_text(
        "PID of /opt/cmfgen/exe/cmf_flux.exe is: 456\n",
        encoding="utf-8",
    )
    (obs / "OUT_FLUX").write_text(
        "LS loop 11 is finished. Number of points along ray=100\n"
        "LS loop 12 is finished. Number of points along ray=90\n",
        encoding="utf-8",
    )
    (obs / "CMF_FLUX_PARAM").write_text("15.0D0 [VTURB_FIX]\n", encoding="utf-8")
    # The log and native output must follow the controls for this invocation.
    control_time = (obs / "CMF_FLUX_PARAM").stat().st_mtime
    for name in ("batobs.log", "OUT_FLUX"):
        os.utime(obs / name, (control_time + 1, control_time + 1))
    _write_fake_process(
        proc_root,
        123,
        cwd=obs,
        command="/opt/cmfgen/exe/cmf_flux.exe",
        comm="cmf_flux.exe",
    )

    runtime = inspect_workflow_runtime(
        model,
        "main",
        proc_root=proc_root,
        now_epoch=2000,
    )

    progress = runtime["progress"]
    assert progress is not None
    assert progress["detail"] == "CMF_FLUX pass 1 of 4 running"
    assert progress["current"] == 0
    assert progress["maximum"] == 4
    assert progress["percent"] == 0.0
    metrics = {item["label"]: item["value"] for item in progress["metrics"]}
    assert metrics == {
        "Completed passes": "0 of 4",
        "Latest LS loop": "12",
        "VTURB_FIX": "15.0D0",
    }


def test_inactive_main_runtime_retains_main_and_flux_progress(tmp_path: Path) -> None:
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    proc_root = _empty_proc(tmp_path)
    (model / "IN_ITS").write_text("2 [NUM_ITS]\n", encoding="utf-8")
    (model / "OUTGEN").write_text(
        "Model started on: 01-Jan-2026 10:00:00\n"
        "Current great iteration count is 10\n"
        "Current great iteration count is 11\n",
        encoding="utf-8",
    )
    (obs / "bat_ins.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE >>& batobs.log\n" * 3,
        encoding="utf-8",
    )
    (obs / "batobs.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE >>& batobs.log\n",
        encoding="utf-8",
    )
    (obs / "CMF_FLUX_PARAM").write_text("15.0D0 [VTURB_FIX]\n", encoding="utf-8")
    (obs / "OUT_FLUX").write_text(
        "LS loop 84 is finished. Number of points along ray=19\nCMF_FLUX has finished\n",
        encoding="utf-8",
    )
    # The launcher appends its completion record after the native executable
    # finishes writing OUT_FLUX; preserve that ordering even on fine-grained filesystems.
    (obs / "batobs.log").write_text(
        "".join(
            f"PID of /opt/cmfgen/exe/cmf_flux.exe is: {pid}\nProgram finished on: now\n"
            for pid in range(1, 5)
        ),
        encoding="utf-8",
    )

    runtime = inspect_workflow_runtime(model, "main", proc_root=proc_root)

    assert runtime["active"] is False
    assert [record["phase"] for record in runtime["recorded_progress"]] == ["main", "flux"]
    main, flux = runtime["recorded_progress"]
    assert main["progress"]["detail"] == "Run iteration 2 of 2 requested"
    assert flux["progress"]["detail"] == "Completed 4 of 4 CMF_FLUX passes"
    flux_metrics = {
        item["label"]: item["value"] for item in flux["progress"]["metrics"]
    }
    assert flux_metrics["Latest LS loop"] == "84"


def test_cmf_flux_progress_uses_native_outputs_without_legacy_log(tmp_path: Path) -> None:
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    proc_root = _empty_proc(tmp_path)
    (obs / "batobs.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE\n"
        "mv -f OBSFRAME obs_fin_15\n"
        "$PROG_CMF_OBS < IN_FILE\n"
        "mv -f OBSFRAME obs_cont\n",
        encoding="utf-8",
    )
    _write_flux_spectrum(obs / "obs_fin_15")
    _write_flux_spectrum(obs / "obs_cont")
    (obs / "OUT_FLUX").write_text(
        "LS loop 32 is finished\nCMF_FLUX has finished\n",
        encoding="utf-8",
    )

    runtime = inspect_workflow_runtime(model, "main", proc_root=proc_root)

    flux = next(item for item in runtime["recorded_progress"] if item["phase"] == "flux")
    progress = flux["progress"]
    assert progress["detail"] == "Detected 2 of 2 current CMF_FLUX spectra"
    assert progress["current"] == 2
    assert progress["maximum"] == 2
    assert progress["percent"] == 100.0
    assert {item["label"]: item["value"] for item in progress["metrics"]} == {
        "Current spectra": "2 of 2",
        "Latest LS loop": "32",
        "Native status": "Finished",
    }
    diagnostic = runtime["diagnostics"][1]
    assert diagnostic["status"] == "succeeded"
    assert "all 2 expected spectrum outputs" in diagnostic["summary"]


def test_newer_native_flux_output_ignores_stale_legacy_log(tmp_path: Path) -> None:
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    proc_root = _empty_proc(tmp_path)
    (obs / "batobs.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE\nmv -f OBSFRAME obs_cont\n",
        encoding="utf-8",
    )
    log = obs / "batobs.log"
    log.write_text(
        "PID of cmf_flux.exe is: 1\nFortran runtime error: old failure\n",
        encoding="utf-8",
    )
    os.utime(log, (1000, 1000))
    _write_flux_spectrum(obs / "obs_cont")
    (obs / "OUT_FLUX").write_text(
        "LS loop 8 is finished\nCMF_FLUX has finished\n",
        encoding="utf-8",
    )

    runtime = inspect_workflow_runtime(model, "main", proc_root=proc_root)

    flux_progress = next(
        item["progress"]
        for item in runtime["recorded_progress"]
        if item["phase"] == "flux"
    )
    assert flux_progress["detail"] == "Detected 1 of 1 current CMF_FLUX spectra"
    assert runtime["diagnostics"][1]["status"] == "succeeded"


def test_newer_finished_main_run_hides_previous_flux_progress(tmp_path: Path) -> None:
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    proc_root = _empty_proc(tmp_path)
    (obs / "batobs.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE\nmv -f OBSFRAME obs_cont\n",
        encoding="utf-8",
    )
    _write_flux_spectrum(obs / "obs_cont")
    (obs / "OUT_FLUX").write_text(
        "Fortran runtime error: failure from previous model\n",
        encoding="utf-8",
    )
    flux_time = (obs / "OUT_FLUX").stat().st_mtime
    main_time = flux_time + 10
    (model / "OUTGEN").write_text(
        "Model started on: now\nCurrent great iteration count is 1\n",
        encoding="utf-8",
    )
    (model / "MOD_SUM").write_text("Model Finalized on: now\n", encoding="utf-8")
    (model / "RVTJ").write_text("new restart\n", encoding="utf-8")
    for name in ("OUTGEN", "MOD_SUM", "RVTJ"):
        os.utime(model / name, (main_time, main_time))

    runtime = inspect_workflow_runtime(model, "main", proc_root=proc_root)

    assert [item["phase"] for item in runtime["recorded_progress"]] == ["main"]
    assert runtime["diagnostics"][1]["status"] == "incomplete"
    assert "must be run again" in runtime["diagnostics"][1]["summary"]


def test_active_main_run_marks_previous_flux_results_outdated(tmp_path: Path) -> None:
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    proc_root = _empty_proc(tmp_path)
    (obs / "batobs.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE\nmv -f OBSFRAME obs_cont\n",
        encoding="utf-8",
    )
    _write_flux_spectrum(obs / "obs_cont")
    (obs / "OUT_FLUX").write_text("CMF_FLUX has finished\n", encoding="utf-8")
    _write_fake_process(
        proc_root,
        123,
        cwd=model,
        command="/opt/cmfgen/exe/cmfgen_dev.exe",
        comm="cmfgen_dev.exe",
    )

    runtime = inspect_workflow_runtime(
        model,
        "main",
        proc_root=proc_root,
        now_epoch=2000,
    )

    assert runtime["active"] is True
    assert runtime["recorded_progress"] == []
    assert runtime["diagnostics"][1]["status"] == "incomplete"
    assert "newer CMFGEN run is active" in runtime["diagnostics"][1]["summary"]


def test_lte_progress_reads_frequency_counter(tmp_path: Path) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "lte"
    model.mkdir()
    (model / "OUTLTE").write_text("Number of frequencies is 112508\n", encoding="utf-8")
    (model / "ML_COUNTER").write_text("54000 55000 56000\n", encoding="utf-8")

    progress = inspect_workflow_runtime(model, "lte", proc_root=proc_root)["progress"]

    assert progress is not None
    assert progress["current"] == 56000
    assert progress["maximum"] == 112508
    assert progress["percent"] == 49.8


def test_hydro_progress_reads_partial_output_grid(tmp_path: Path) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "lte"
    model.mkdir()
    (model / "RVSIG_COL_NEW").write_text(
        "3 !Number of depth points\n"
        "1.0 2.0 3.0 4.0 1\n"
        "1.1 2.1 3.1 4.1 2\n",
        encoding="utf-8",
    )

    progress = inspect_workflow_runtime(model, "hydro", proc_root=proc_root)["progress"]

    assert progress is not None
    assert progress["detail"] == "Depth point 2 of 3"
    assert progress["percent"] == pytest.approx(66.7)


def test_old_file_progress_is_hidden_for_a_new_process(tmp_path: Path) -> None:
    target = tmp_path / "model"
    target.mkdir()
    (target / "IN_ITS").write_text("20 [NUM_ITS]\n", encoding="utf-8")
    output = target / "OUTGEN"
    output.write_text("Current great iteration count is 12\n", encoding="utf-8")
    os.utime(output, (1000, 1000))
    proc_root = _empty_proc(tmp_path)
    _write_fake_process(
        proc_root,
        123,
        cwd=target,
        command="/opt/cmfgen/exe/cmfgen_dev.exe",
        comm="cmfgen_dev.exe",
    )

    runtime = inspect_workflow_runtime(
        target,
        "main",
        proc_root=proc_root,
        now_epoch=2000,
    )

    assert runtime["active"] is True
    assert runtime["progress"] is None


def test_native_outgen_invalidates_results_left_by_failed_wrapperless_run(
    tmp_path: Path,
) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    model.mkdir()
    (model / "MOD_SUM").write_text(
        "Model Finalized on: 01-Jan-2026 00:00:00\n",
        encoding="utf-8",
    )
    (model / "RVTJ").write_text("previous restart\n", encoding="utf-8")
    old_time = (model / "RVTJ").stat().st_mtime - 10
    os.utime(model / "MOD_SUM", (old_time, old_time))
    os.utime(model / "RVTJ", (old_time, old_time))
    (model / "OUTGEN").write_text("new invocation stopped early\n", encoding="utf-8")

    diagnostic = inspect_workflow_runtime(model, "main", proc_root=proc_root)[
        "diagnostics"
    ][0]

    assert diagnostic["status"] == "incomplete"
    assert {detail["path"] for detail in diagnostic["details"]} == {"MOD_SUM", "RVTJ"}


def test_main_diagnostic_reads_native_outgen_fatal_without_wrapper_log(
    tmp_path: Path,
) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    model.mkdir()
    (model / "OUTGEN").write_text(
        "Fortran runtime error: invalid record\nError termination.\n",
        encoding="utf-8",
    )

    diagnostic = inspect_workflow_runtime(model, "main", proc_root=proc_root)[
        "diagnostics"
    ][0]

    assert diagnostic["status"] == "failed"
    assert diagnostic["details"][0]["path"] == "OUTGEN"


def test_main_diagnostic_accepts_native_results_without_wrapper_log(tmp_path: Path) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    model.mkdir()
    (model / "OUTGEN").write_text("CMFGEN native output\n", encoding="utf-8")
    (model / "MOD_SUM").write_text("Model Finalized on: now\n", encoding="utf-8")
    (model / "RVTJ").write_text("new restart\n", encoding="utf-8")

    diagnostic = inspect_workflow_runtime(model, "main", proc_root=proc_root)[
        "diagnostics"
    ][0]

    assert diagnostic["status"] == "succeeded"


def test_main_diagnostic_reports_fortran_failure_despite_shell_completion(
    tmp_path: Path,
) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    model.mkdir()
    (model / "batch.log").write_text(
        "Model started at: Sat Aug 8 08:44:59 PM CEST 2026\n"
        "At line 2233 of file cmfgen_sub.f\n"
        "Fortran runtime error: Expected INTEGER for item 14, got REAL\n"
        "Error termination. Backtrace:\n"
        "Program finished on: Sat Aug 8 08:45:01 PM CEST 2026\n",
        encoding="utf-8",
    )
    # Existing result files must not mask a failed rerun.
    (model / "MOD_SUM").write_text(
        "Model Finalized on: 01-Jan-2026 00:00:00\n",
        encoding="utf-8",
    )
    (model / "RVTJ").write_text("old restart\n", encoding="utf-8")

    runtime = inspect_workflow_runtime(model, "main", proc_root=proc_root)

    diagnostic = runtime["diagnostics"][0]
    assert diagnostic["status"] == "failed"
    assert diagnostic["phase"] == "main"
    assert diagnostic["details"][0]["path"] == "batch.log"
    assert "Fortran runtime error" in diagnostic["details"][0]["message"]


def test_flux_diagnostic_reports_failure_when_script_still_writes_finished_marker(
    tmp_path: Path,
) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    (obs / "batobs.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE >>& batobs.log\n"
        "mv -f OBSFRAME obs_cont\n",
        encoding="utf-8",
    )
    (obs / "batobs.log").write_text(
        "PID of /opt/cmfgen/exe/cmf_flux.exe is: 4321\n"
        "Fortran runtime error: Expected INTEGER for item 14, got REAL\n"
        "Error termination. Backtrace:\n"
        "Program finished on: now\n",
        encoding="utf-8",
    )

    diagnostic = inspect_workflow_runtime(model, "main", proc_root=proc_root)[
        "diagnostics"
    ][1]

    assert diagnostic["status"] == "failed"
    assert diagnostic["phase"] == "flux"
    assert diagnostic["details"][0]["path"] == "batobs.log"
    assert diagnostic["details"][0]["message"].startswith("CMF_FLUX pass 1:")


def test_run_diagnostics_accept_success_and_ignore_benign_numerical_notes(
    tmp_path: Path,
) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    for name in ("batch.sh", "VADAT", "MODEL_SPEC", "IN_ITS", "GAMMAS_IN"):
        (model / name).write_text("input\n", encoding="utf-8")
    (model / "batch.log").write_text(
        "Note: The following floating-point exceptions are signalling: "
        "IEEE_UNDERFLOW_FLAG IEEE_DENORMAL\n"
        "Error --- J(mom) convergence was not obtained at one frequency\n"
        "Program finished on: now\n",
        encoding="utf-8",
    )
    (model / "MOD_SUM").write_text(
        "Model Finalized on: 09-Aug-2026 01:00:00\n",
        encoding="utf-8",
    )
    (model / "RVTJ").write_text("restart\n", encoding="utf-8")

    (obs / "bat_ins.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE >>& batobs.log\n"
        "mv -f OBSFRAME obs_fin_15\n",
        encoding="utf-8",
    )
    (obs / "batobs.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE >>& batobs.log\n"
        "mv -f OBSFRAME obs_cont\n",
        encoding="utf-8",
    )
    (obs / "batobs.log").write_text(
        "PID of /opt/cmfgen/exe/cmf_flux.exe is: 1\n"
        "Note: The following floating-point exceptions are signalling: "
        "IEEE_UNDERFLOW_FLAG IEEE_DENORMAL\n"
        "Program finished on: now\n"
        "PID of /opt/cmfgen/exe/cmf_flux.exe is: 2\n"
        "Program finished on: now\n",
        encoding="utf-8",
    )
    _write_flux_spectrum(obs / "obs_fin_15")
    _write_flux_spectrum(obs / "obs_cont")
    (obs / "OUT_FLUX").write_text("CMF_FLUX has finished\n", encoding="utf-8")

    diagnostics = inspect_workflow_runtime(model, "main", proc_root=proc_root)[
        "diagnostics"
    ]

    assert [item["status"] for item in diagnostics] == ["succeeded", "succeeded"]
    assert "all 2 expected spectrum outputs are current and valid" in diagnostics[1]["summary"]


def test_flux_diagnostic_reports_incomplete_missing_or_unfinished_results(
    tmp_path: Path,
) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    (obs / "batobs.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE >>& batobs.log\n"
        "mv -f OBSFRAME obs_cont\n",
        encoding="utf-8",
    )
    (obs / "batobs.log").write_text(
        "PID of /opt/cmfgen/exe/cmf_flux.exe is: 1\nProgram finished on: now\n",
        encoding="utf-8",
    )
    (obs / "OUT_FLUX").write_text("partial output\n", encoding="utf-8")

    diagnostic = inspect_workflow_runtime(model, "main", proc_root=proc_root)[
        "diagnostics"
    ][1]

    assert diagnostic["status"] == "incomplete"
    messages = [detail["message"] for detail in diagnostic["details"]]
    assert "Expected spectrum obs_cont is missing." in messages
    assert "OUT_FLUX has no successful completion marker." in messages


def test_flux_diagnostic_rejects_invalid_native_spectrum_without_log(
    tmp_path: Path,
) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    (obs / "batobs.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE\nmv -f OBSFRAME obs_cont\n",
        encoding="utf-8",
    )
    (obs / "obs_cont").write_text("truncated spectrum\n", encoding="utf-8")
    (obs / "OUT_FLUX").write_text("CMF_FLUX has finished\n", encoding="utf-8")

    diagnostic = inspect_workflow_runtime(model, "main", proc_root=proc_root)[
        "diagnostics"
    ][1]

    assert diagnostic["status"] == "incomplete"
    assert diagnostic["details"][0]["path"] == "obs_cont"
    assert "does not contain matched frequency" in diagnostic["details"][0]["message"]


def test_flux_diagnostic_reads_native_fatal_signature_without_log(tmp_path: Path) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    obs = model / "obs"
    obs.mkdir(parents=True)
    (obs / "OUT_FLUX").write_text(
        "Fortran runtime error: invalid record\nError termination.\n",
        encoding="utf-8",
    )

    diagnostic = inspect_workflow_runtime(model, "main", proc_root=proc_root)[
        "diagnostics"
    ][1]

    assert diagnostic["status"] == "failed"
    assert diagnostic["details"][0]["path"] == "OUT_FLUX"


def test_main_diagnostic_rejects_results_from_before_latest_batch_start(
    tmp_path: Path,
) -> None:
    proc_root = _empty_proc(tmp_path)
    model = tmp_path / "model"
    model.mkdir()
    (model / "batch.log").write_text(
        "Model started at: Sat Aug 8 08:44:59 PM CEST 2030\n"
        "Program finished on: Sat Aug 8 08:45:01 PM CEST 2030\n",
        encoding="utf-8",
    )
    (model / "MOD_SUM").write_text(
        "Model Finalized on: 01-Jan-2026 00:00:00\n",
        encoding="utf-8",
    )
    (model / "RVTJ").write_text("old restart\n", encoding="utf-8")

    diagnostic = inspect_workflow_runtime(model, "main", proc_root=proc_root)[
        "diagnostics"
    ][0]

    assert diagnostic["status"] == "incomplete"
    assert {detail["path"] for detail in diagnostic["details"]} == {"MOD_SUM", "RVTJ"}


@pytest.mark.parametrize(("started", "solver_finished", "expected"), [
    (1, False, 0.0), (1, True, 20.0), (2, False, 20.0),
    (5, False, 80.0), (5, True, 100.0),
])
def test_main_progress_counts_completed_steps(tmp_path, started, solver_finished, expected):
    model = tmp_path / "model"
    model.mkdir()
    (model / "IN_ITS").write_text("5 [NUM_ITS]\n")
    # Ignore completion evidence from an earlier appended run.
    output = ("Model started on: 01-Jan-2026 10:00:00\n"
              "Current great iteration count is 12\n"
              "Maximm changes as returned by SOLVEBA_V13 is 0.2\n"
              "Model started on: 02-Jan-2026 10:00:00\n")
    output += "".join(f"Current great iteration count is {20 + 2*i}\n" for i in range(started))
    if solver_finished:
        output += "Maximm changes as returned by SOLVEBA_V13 is 0.2\n"
    (model / "OUTGEN").write_text(output)
    progress = inspect_workflow_runtime(model, "main", proc_root=_empty_proc(tmp_path))["progress"]
    assert progress["percent"] == expected
    assert progress["completed"] == started - 1 + int(solver_finished)
    assert progress["current"] == started


def _running_flux_journal(model, pid, *, executable='/opt/cmfgen/exe/cmf_flux.exe', cwd=None):
    journal = model / '.cmfgen-runs' / '20261223T120000Z-flux'
    journal.mkdir(parents=True)
    passes = [{'id': name, 'output': f'obs_fin_{name[5:]}' if name != 'continuum' else 'obs_cont'}
              for name in ('flux-15', 'flux-10', 'flux-20', 'continuum')]
    (journal / 'plan.json').write_text(json.dumps({'stage': 'flux', 'executable': executable,
                                                   'cwd': str(cwd or model / 'obs'), 'passes': passes}))
    (journal / 'result.json').write_text(json.dumps({
        'stage': 'flux', 'status': 'running', 'started_at': datetime.fromtimestamp(0, timezone.utc).isoformat(),
        'passes': [{'id': 'flux-15', 'status': 'succeeded', 'pid': 1, 'returncode': 0},
                   {'id': 'flux-10', 'status': 'running', 'pid': pid}]}))
    return journal


def _active_flux(tmp_path):
    model = tmp_path / 'model'
    obs = model / 'obs'
    obs.mkdir(parents=True)
    proc_root = _empty_proc(tmp_path)
    # Started at 1500 (now 2000, uptime 1000, started 500 s after boot).
    _write_fake_process(proc_root, 123, cwd=obs, command='/opt/cmfgen/exe/cmf_flux.exe', comm='cmf_flux.exe')
    (obs / 'obs_fin_15').write_text('first pass spectrum')
    return model, obs, proc_root


def test_active_runner_flux_run_reports_its_passes_before_any_output(tmp_path):
    model, obs, proc_root = _active_flux(tmp_path)
    # No legacy launcher and no OUT_FLUX yet: only the running journal knows the plan.
    _running_flux_journal(model, 123)
    progress = inspect_workflow_runtime(model, 'main', proc_root=proc_root, now_epoch=2000)['progress']
    assert (progress['current'], progress['maximum'], progress['percent']) == (1, 4, 25.0)
    assert progress['detail'] == 'CMF_FLUX pass 2 of 4 running'


@pytest.mark.parametrize('mismatch', ['pid', 'executable', 'cwd', 'started_later'])
def test_running_journal_must_belong_to_the_detected_process(tmp_path, mismatch):
    model, obs, proc_root = _active_flux(tmp_path)
    journal = _running_flux_journal(model, 999 if mismatch == 'pid' else 123,
                                    executable='/other/exe/cmf_flux.exe' if mismatch == 'executable' else
                                    '/opt/cmfgen/exe/cmf_flux.exe',
                                    cwd=tmp_path / 'other' / 'obs' if mismatch == 'cwd' else None)
    if mismatch == 'started_later':
        # The journal recorded its PID at 1000; process 123 started at 1500, so it reused the PID.
        os.utime(journal / 'result.json', (1000, 1000))
    progress = inspect_workflow_runtime(model, 'main', proc_root=proc_root, now_epoch=2000)['progress']
    assert progress is None or progress['maximum'] is None


def test_new_external_flux_process_does_not_inherit_a_finished_journal(completed_runner_flux):
    import time
    model, obs, journal, proc_root = completed_runner_flux
    # An external CMF_FLUX started after the finished run, before writing any output of its own.
    _write_fake_process(proc_root, 456, cwd=obs, command='/opt/cmfgen/exe/cmf_flux.exe', comm='cmf_flux.exe')
    progress = inspect_workflow_runtime(model, 'main', proc_root=proc_root, now_epoch=time.time() + 10000)['progress']
    assert progress is None or progress['percent'] != 100.0


def test_convergence_overview_uses_the_runs_requested_iterations(tmp_path):
    from cmfgen_viewer.model.convergence import inspect_model_convergence
    model = tmp_path / 'model'
    model.mkdir()
    (model / 'IN_ITS').write_text('10 [NUM_ITS]\n')  # Restored after a 40-iteration --iterations run.
    output = 'Model started on: 01-Jan-2026 00:00:00\n' + ''.join(
        f'Current great iteration count is {i}\nMaximm changes as returned by SOLVEBA_V13 is 0.1\n'
        for i in range(121, 161))
    (model / 'OUTGEN').write_text(output)
    journal = _runner_journal(model, 'main', [{'id': 'main', 'overrides': {'NUM_ITS': '40'}}])
    (journal / 'main' / 'IN_ITS').write_text('40 [NUM_ITS]\n')

    def overview():
        state = inspect_model_convergence(model)
        card = next(c for c in state['cards'] if c['label'] == 'Iterations recorded')
        budget = next((c for c in state['quality']['checks'] if c['code'] == 'iteration_budget'), None)
        return card['value'], budget['detail'] if budget else None

    assert overview() == ('40 / 40', '40 iterations recorded; the run requested 40.')
    # A later run outside the runner falls back to the saved setting.
    (model / 'OUTGEN').write_text(output + 'external run\n')
    assert overview() == ('40 / 10', '40 iterations recorded; current IN_ITS requests 10.')
