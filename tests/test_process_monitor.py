import os
import shutil
import signal
import subprocess
import sys
import time
from types import SimpleNamespace

import pytest

from cmfgen_viewer import process_monitor as monitor
from cmfgen_viewer.model_activity import inspect_model_activity, model_mutation_guard
from cmfgen_viewer.model_runtime import inspect_workflow_runtime


class Process:
    def __init__(self, pid, cwd, name='cmfgen.exe', arguments=None, status='running', error=None):
        self.pid = pid
        self.info = dict(name=name, cmdline=arguments or [name], status=status)
        self.data = dict(cwd=str(cwd) if cwd else None, create_time=100,
                         cpu_times=SimpleNamespace(user=2, system=1),
                         memory_info=SimpleNamespace(rss=2048), num_threads=2, ppid=1)
        self.error = error
        self.vanished = False
        self.inspected = False

    def is_running(self):
        return True

    def status(self):
        return self.info['status']

    def as_dict(self, attrs=None, **kwargs):
        if set(attrs or ()) <= {'cmdline', 'status'}:
            if self.vanished:
                raise monitor.psutil.NoSuchProcess(self.pid)
            self.inspected = True
            return {key: self.info[key] for key in attrs}
        if self.error:
            raise self.error
        return self.data


def install_processes(monkeypatch, processes):
    monkeypatch.setattr(monitor.psutil, 'process_iter', lambda *args, **kwargs: iter(processes))


def test_native_detector_scopes_processes_and_ignores_path_arguments(tmp_path, monkeypatch):
    install_processes(monkeypatch, [
        Process(101, tmp_path),
        Process(102, tmp_path / 'lte', name='main_lte.exe'),
        Process(103, tmp_path.parent / 'other'),
        Process(104, tmp_path, name='python', arguments=['python', '--dir', '/tmp/cmfgen_viewer']),
        Process(105, tmp_path, status=monitor.psutil.STATUS_ZOMBIE),
        Process(106, tmp_path, name='sh', arguments=['sh', '/tmp/batch.sh']),
    ])
    records, errors = monitor.scan_model_processes(tmp_path, now_epoch=110)
    assert not errors
    assert {p['pid'] for p in records} == {101, 106}
    assert records[0]['elapsed_seconds'] == 10
    assert records[0]['cpu_seconds'] == 3
    state = inspect_model_activity(tmp_path)
    assert {p['pid'] for p in state['processes']} == {101, 102, 106}
    assert not state['safe_to_modify']
    with pytest.raises(ValueError, match='active'):
        with model_mutation_guard(tmp_path):
            pytest.fail('Must refuse to modify an active workspace')


def test_native_detector_handles_denied_and_exited_processes(tmp_path, monkeypatch):
    install_processes(monkeypatch, [Process(101, tmp_path, error=monitor.psutil.NoSuchProcess(101))])
    assert inspect_model_activity(tmp_path)['state'] == 'idle'
    install_processes(monkeypatch, [Process(101, None)])
    assert inspect_model_activity(tmp_path)['state'] == 'unknown'
    runtime = inspect_workflow_runtime(tmp_path, 'main')
    assert not runtime['monitoring_available']
    assert runtime['monitoring_uncertainties']
    install_processes(monkeypatch, [Process(101, tmp_path, error=monitor.psutil.AccessDenied(101))])
    assert not inspect_model_activity(tmp_path)['safe_to_modify']


@pytest.mark.parametrize('status', [None, monitor.psutil.STATUS_ZOMBIE, monitor.psutil.STATUS_DEAD])
def test_exiting_unidentified_process_does_not_make_model_activity_uncertain(tmp_path, monkeypatch, status):
    process = Process(101, None)
    process.info = dict(name=None, cmdline=None, status=status)
    monkeypatch.setattr(process, 'is_running', lambda: False)
    install_processes(monkeypatch, [process])
    assert inspect_model_activity(tmp_path)['state'] == 'idle'


def test_live_unidentified_process_still_blocks_mutation(tmp_path, monkeypatch):
    process = Process(101, None)
    process.info = dict(name=None, cmdline=None, status='running')
    install_processes(monkeypatch, [process])
    assert not inspect_model_activity(tmp_path)['safe_to_modify']


def test_manual_structure_revision_blocks_model_mutations(tmp_path, monkeypatch):
    install_processes(monkeypatch, [Process(101, tmp_path, name='rev_rvsig.exe')])
    assert not inspect_model_activity(tmp_path)['safe_to_modify']


def test_native_metrics_are_optional_and_missing_dependency_is_unknown(tmp_path, monkeypatch):
    process = Process(101, tmp_path)
    process.data.update(cpu_times=None, memory_info=None, create_time=None, num_threads=None)
    install_processes(monkeypatch, [process])
    runtime = inspect_workflow_runtime(tmp_path, 'main')
    assert runtime['active']
    assert runtime['processes'][0]['cpu_time'] == '—'
    assert runtime['processes'][0]['rss'] == '—'
    monkeypatch.setattr(monitor, 'psutil', None)
    assert inspect_model_activity(tmp_path)['state'] == 'unknown'
    assert not inspect_workflow_runtime(tmp_path, 'main')['monitoring_available']


@pytest.mark.parametrize('kind,name', [('main', 'cmfgen.exe'), ('flux', 'cmf_flux.exe'),
                                      ('lte', 'main_lte.exe'), ('hydro', 'wind_hyd.exe')])
def test_native_workflow_runtime_tracks_start_and_completion(tmp_path, monkeypatch, kind, name):
    install_processes(monkeypatch, [Process(101, tmp_path, name=name)])
    runtime = inspect_workflow_runtime(tmp_path, kind, now_epoch=110)
    assert runtime['active'] and runtime['monitoring_available']
    assert runtime['processes'][0]['cpu_percent'] == 30
    install_processes(monkeypatch, [])
    runtime = inspect_workflow_runtime(tmp_path, kind)
    assert not runtime['active'] and runtime['monitoring_available']


def test_main_monitor_detects_flux_child_workspace(tmp_path, monkeypatch):
    (tmp_path / 'obs').mkdir()
    install_processes(monkeypatch, [Process(101, tmp_path / 'obs', name='cmf_flux.exe')])
    runtime = inspect_workflow_runtime(tmp_path, 'main')
    assert runtime['active'] and runtime['phase'] == 'flux'


def test_sleeping_native_process_still_counts_as_an_active_run(tmp_path, monkeypatch):
    install_processes(monkeypatch, [Process(101, tmp_path, name='main_lte.exe',
                                          status=monitor.psutil.STATUS_SLEEPING)])
    runtime = inspect_workflow_runtime(tmp_path, 'lte')
    assert runtime['active'] and runtime['monitoring_available']
    assert runtime['processes'][0]['state'] == 'sleeping'
    assert not inspect_model_activity(tmp_path)['safe_to_modify']


@pytest.mark.parametrize('name,expected', [
    ('cmfgen_dev.exe', True), ('cmf_flux_dev.ex', True),  # Kernel names are truncated to 15 characters.
    ('batch.sh', True), ('bash', True), (None, True),
    ('python3', False), ('sleep', False), ('batch.sh.bak', False),
])
def test_name_prefilter_keeps_every_possible_native_match(name, expected):
    assert monitor.may_match_name(name) is expected


def test_unrelated_processes_are_skipped_without_reading_command_lines(tmp_path, monkeypatch):
    unrelated = Process(101, tmp_path, name='python', arguments=['python', 'cmfgen_dev.exe'])
    shell = Process(102, tmp_path, name='bash', arguments=['bash', 'batch.sh'])
    native = Process(103, tmp_path, name='cmfgen_dev.exe')
    install_processes(monkeypatch, [unrelated, shell, native])
    records, errors = monitor.scan_model_processes(tmp_path)
    assert not errors and {p['pid'] for p in records} == {102, 103}
    assert not unrelated.inspected and shell.inspected and native.inspected


def test_process_exiting_between_name_and_detail_reads_is_ignored(tmp_path, monkeypatch):
    process = Process(101, tmp_path)
    process.vanished = True
    install_processes(monkeypatch, [process])
    assert inspect_model_activity(tmp_path)['state'] == 'idle'


@pytest.mark.skipif(not sys.platform.startswith(('linux', 'darwin')), reason='POSIX process names')
def test_real_symlinked_truncated_and_script_processes_are_detected(tmp_path):
    sleep = shutil.which('sleep')
    if not sleep:
        pytest.skip('sleep is unavailable')
    model = tmp_path / 'model'
    model.mkdir()
    for name in ('cmfgen_dev.exe', 'cmf_flux_probe_long.exe'):
        (tmp_path / name).symlink_to(sleep)
    script = tmp_path / 'batch.sh'
    script.write_text(f'#!/bin/sh\n{sleep} 30\n')
    script.chmod(0o755)
    commands = [[str(tmp_path / 'cmfgen_dev.exe'), '30'], [str(tmp_path / 'cmf_flux_probe_long.exe'), '30'],
                [str(script)]]
    processes = [subprocess.Popen(command, cwd=model, start_new_session=True) for command in commands]
    try:
        expected = {process.pid for process in processes}
        deadline = time.monotonic() + 5
        while True:
            records, errors = monitor.scan_model_processes(model)
            found = {record['pid'] for record in records}
            if expected <= found or time.monotonic() > deadline:
                break
            time.sleep(0.05)  # Wait for exec to replace the forked interpreter image.
        assert expected <= found, (records, errors)
    finally:
        for process in processes:
            os.killpg(process.pid, signal.SIGKILL)  # Includes the script's sleep child.
            process.wait()
