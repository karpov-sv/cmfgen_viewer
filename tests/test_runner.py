import json
import resource
from pathlib import Path
import sys

import pytest

from cmfgen_viewer.runner import run as runner, recipe as runner_recipe, status as runner_status
from cmfgen_viewer.runner.native_version import MINIMUM_PATCH_REVISION
from cmfgen_viewer.runner.run import run_plan, _progress, _validate
from cmfgen_viewer.core.errors import RunnerError
from cmfgen_viewer.core.file_snapshot import snapshot
from cmfgen_viewer.runner.recipe import build_run_plan, override_controls
from test_checkpoint_health import write_checkpoint


RVTJ_CORE = "ND: 2\nRadius\n2 1\nVelocity\n20 10\nTemperature\n1 2\nElectron density\n1e10 2e10\n"

SUCCESS = """
from pathlib import Path
p=Path('.')
(p/'MOD_SUM').write_text('Model Finalized on: today\\n')
(p/'RVTJ').write_text('ND: 2\\nRadius\\n2 1\\nVelocity\\n20 10\\nTemperature\\n1 2\\nElectron density\\n1e10 2e10\\n')
(p/'MODEL').write_text('new model')
(p/'OUTGEN').write_text('computation done')
"""


# Fake native programs answer the runner's --version probe like a current patched
# build. Fakes that only sleep would otherwise make every plan wait out the probe timeout.
VERSION_QUERY = ("import sys\nif sys.argv[1:] == ['--version']:\n"
                 f"    print('CMFGEN_VIEWER_PATCH {MINIMUM_PATCH_REVISION}')\n    raise SystemExit(0)\n")


@pytest.fixture
def workspace(tmp_path, monkeypatch):
    model = tmp_path / "model"
    model.mkdir()
    files = {"batch.sh": "#!/bin/sh\n# reviewed fake entry point, never executed\n",
             "batch_ins.sh": "ln -sf $ATOMIC/test.dat HYD_L_DATA\n",
             "VADAT": "1 [RSTAR]\n", "MODEL_SPEC": "2 [ND]\n1 [NC]\n3 [NP]\n",
             "IN_ITS": "2 [NUM_ITS]\n", "GAMMAS_IN": "gamma", "He2_IN": "helium"}
    for name, text in files.items():
        (model / name).write_text(text)
    (model / "batch.sh").chmod(0o755)
    (tmp_path / "atomic").mkdir()
    (tmp_path / "atomic/test.dat").write_text("data")
    (tmp_path / "cmf/exe").mkdir(parents=True)
    def make_plan(code=SUCCESS, **options):
        stage = options.pop("stage", "test")
        exe = tmp_path / "cmf/exe" / runner_recipe.PROGRAMS[stage]
        exe.write_text(f"#!{sys.executable}\n" + VERSION_QUERY + code)
        exe.chmod(0o755)
        return build_run_plan(model, stage=stage, cmfgen_root=tmp_path / "cmf", atomic_root=tmp_path / "atomic", **options)
    return model, make_plan


def test_success_restores_controls_and_archives_old_logs(workspace):
    model, make_plan = workspace
    (model / "OUTGEN").write_text("old failure")
    plan = make_plan()
    assert plan["ready"], plan["errors"]
    assert plan["timeout"] is None
    assert plan["memory_mib"] is None
    assert plan["threads"] is None
    assert plan["no_core_dumps"] is False
    assert plan["native_patch_revision"] == MINIMUM_PATCH_REVISION
    assert not (model / ".cmfgen-runs").exists()
    events = []
    original_mtime = (model / "IN_ITS").stat().st_mtime_ns
    result = run_plan(plan, events.append)
    assert result["status"] == "tested", result
    assert (model / "IN_ITS").read_text() == "2 [NUM_ITS]\n"
    assert (model / "IN_ITS").stat().st_mtime_ns == original_mtime
    archive = Path(result["journal"])
    assert (archive / "test/IN_ITS").read_text() == "0 [NUM_ITS]\n"
    assert (archive / "test/before/OUTGEN").read_text() == "old failure"
    recorded = json.loads((archive / "result.json").read_text())
    assert recorded["status"] == "tested"
    assert recorded["native_patch_revision"] == MINIMUM_PATCH_REVISION
    assert events[-1]["event"] == "run_finished"
    assert result["scientific_acceptance"] == "not assessed"


@pytest.mark.parametrize("code,expected", [("raise SystemExit(7)", "failed"), ("print('fatal; Fortran STOP with zero exit')", "invalid_output")])
def test_failed_and_zero_exit_runs_are_not_success(workspace, code, expected):
    model, make_plan = workspace
    (model / "MOD_SUM").write_text("Model Finalized on: OLD\n")
    (model / "RVTJ").write_bytes(b"old"*100)
    (model / "MODEL").write_text("old")
    result = run_plan(make_plan(code))
    assert result["status"] == expected
    assert result["passes"][0]["problems"]
    assert (model / "IN_ITS").read_text() == "2 [NUM_ITS]\n"


def test_poisoned_binary_blocks_preflight_despite_stale_finite_rvtj(workspace):
    model, make_plan = workspace
    write_checkpoint(model, bad_record=2)
    (model/'RVTJ').write_text(RVTJ_CORE)
    plan = make_plan(stage='main')
    assert not plan['ready']
    assert plan['restart']['binary_health']['status'] == 'failed'
    assert any('checkpoint 2 contains 1 nonfinite' in error for error in plan['errors'])
    with pytest.raises(RunnerError):
        run_plan(plan)
    assert not (model/'.cmfgen-runs').exists()


@pytest.mark.parametrize("message,code", [
    ("This model does not extend sufficiently deeply to guarantee the accuracy of", "inner_optical_depth"),
    ("Some normalized luminosities are out by a factor of 2", "inner_flux_accuracy"),
])
def test_zero_exit_safeguards_report_cause_before_missing_outputs(workspace, message, code):
    model, make_plan = workspace
    native = "from pathlib import Path\nPath('OUTGEN').write_text(" + repr(message + "\n" + "Later bookkeeping\n" * 30) + ")\n"
    events = []
    result = run_plan(make_plan(native, stage="main"), events.append)
    step = result["passes"][0]
    assert result["status"] == "invalid_output" and step["returncode"] == 0
    finding = step["diagnostic_findings"][0]
    assert finding["code"] == code and finding["severity"] == "error"
    assert step["problems"][0].startswith(finding["title"])
    saved = json.loads((Path(result["journal"]) / "result.json").read_text())
    assert saved["passes"][0]["diagnostic_findings"] == step["diagnostic_findings"]
    event = next(item for item in events if item["event"] == "stage_finished")
    assert event["diagnostic_findings"] == step["diagnostic_findings"]


def test_completed_native_major_warning_is_not_a_false_failure(workspace):
    _model, make_plan = workspace
    code = SUCCESS + "\n(p/'OUTGEN').write_text('Some normalized luminosities are out by a factor of 2\\n')\n"
    result = run_plan(make_plan(code, stage="main"))
    assert result["status"] == "succeeded"
    assert result["passes"][0]["diagnostic_findings"][0]["severity"] == "warning"


def test_timeout_is_bounded_and_restores_controls(workspace):
    model, make_plan = workspace
    result = run_plan(make_plan("import time; time.sleep(20)", timeout=0.3))
    assert result["status"] == "timeout"
    assert result["passes"][0]["returncode"] < 0
    assert (model / "IN_ITS").read_text() == "2 [NUM_ITS]\n"


def test_main_progress_reports_current_run_count_and_requested_total(tmp_path):
    (tmp_path / "IN_ITS").write_text("3 [NUM_ITS]\n")
    (tmp_path / "OUTGEN").write_text(
        "Current great iteration count is 18\n"
        "Current great iteration count is 19\n"
    )

    assert _progress("main", tmp_path) == {
        "phase": "iterations",
        "current": 1,
        "total": 3,
    }


@pytest.mark.parametrize("timeout", [0, -1, float("inf"), float("nan")])
def test_timeout_must_be_positive_and_finite_when_provided(workspace, timeout):
    _model, make_plan = workspace
    with pytest.raises(RunnerError, match="--timeout must be a positive finite"):
        make_plan(timeout=timeout)


def test_cancellation_is_recorded(workspace):
    model, make_plan = workspace
    def cancel(item):
        if item["event"] == "progress":
            raise KeyboardInterrupt()
    result = run_plan(make_plan("import time; time.sleep(20)"), cancel)
    assert result["status"] == "cancelled"
    assert result["passes"][0]["status"] == "cancelled"


def test_changed_inputs_fail_before_mutation(workspace):
    model, make_plan = workspace
    plan = make_plan()
    (model / "VADAT").write_text("2 [RSTAR]\n")
    with pytest.raises(RunnerError, match="changed since preflight"):
        run_plan(plan)
    assert not (model / ".cmfgen-runs").exists()


def test_shell_commands_are_ignored_and_never_executed(workspace):
    model, make_plan = workspace
    (model / "batch_ins.sh").write_text("touch NEVER_RUN\n")
    plan = make_plan()
    assert plan["ready"], plan["errors"]
    assert run_plan(plan)["status"] == "tested"
    assert not (model / "NEVER_RUN").exists()
    (model / "batch.sh").write_text("malicious shell content")
    assert make_plan()["ready"]


def test_unsafe_outputs_do_not_overwrite_symlink_target(workspace, tmp_path):
    model, make_plan = workspace
    external = tmp_path / "keep"
    external.write_text("untouched")
    (model / "OUTGEN").symlink_to(external)
    plan = make_plan()
    assert not plan["ready"]
    with pytest.raises(RunnerError):
        run_plan(plan)
    assert external.read_text() == "untouched"


def test_core_limit_and_threads_are_applied_in_child(workspace):
    _, make_plan = workspace
    code = """
import os
import resource
assert resource.getrlimit(resource.RLIMIT_CORE) == (0, 0)
for name in ('OMP_NUM_THREADS', 'OPENBLAS_NUM_THREADS', 'MKL_NUM_THREADS'):
    assert os.environ[name] == '2'
""" + SUCCESS
    assert run_plan(make_plan(code, threads=2, no_core_dumps=True))["status"] == "tested"


@pytest.mark.skipif(sys.platform == "darwin", reason="macOS does not support RLIMIT_AS caps")
def test_resource_limit_is_applied_in_child(workspace):
    _, make_plan = workspace
    code = "import resource\nassert resource.getrlimit(resource.RLIMIT_AS) == (256*1024**2, 256*1024**2)\n" + SUCCESS
    result = run_plan(make_plan(code, memory_mib=256))
    assert result["status"] == "tested", result


def test_macos_memory_cap_is_rejected_before_workspace_changes(workspace, monkeypatch):
    model, make_plan = workspace
    monkeypatch.setattr(runner_recipe.sys, "platform", "darwin")
    with pytest.raises(RunnerError, match="--memory-mib is unsupported on macOS"):
        make_plan(memory_mib=256)
    assert not (model / ".cmfgen-runs").exists()


def test_default_children_preserve_inherited_limits_and_thread_settings(workspace, monkeypatch):
    _, make_plan = workspace
    monkeypatch.delenv("OMP_NUM_THREADS", raising=False)
    monkeypatch.setenv("OPENBLAS_NUM_THREADS", "3")
    monkeypatch.setenv("MKL_NUM_THREADS", "5")
    limits = {}
    for name, requested in (("RLIMIT_AS", 512*1024**2), ("RLIMIT_CORE", 128*1024**2)):
        inherited = resource.getrlimit(getattr(resource, name))
        _, hard = inherited
        # macOS rejects address-space cap changes; test inheritance without
        # requiring that unrelated optional limit to be supported.
        limits[name] = (inherited if sys.platform == "darwin" and name == "RLIMIT_AS" else
                        (requested if hard == resource.RLIM_INFINITY else min(requested, hard), hard))
    # Set inherited limits in an intermediate process, without altering pytest's limits.
    bootstrap = "import os, resource, sys\n"
    for name, limit in limits.items():
        if limit != resource.getrlimit(getattr(resource, name)):
            bootstrap += f"resource.setrlimit(resource.{name}, {limit!r})\n"
    bootstrap += "os.execv(sys.argv[1], sys.argv[1:])\n"
    original_popen = runner.subprocess.Popen

    def launch(command, **kwargs):
        return original_popen([sys.executable, "-c", bootstrap, *command], **kwargs)

    monkeypatch.setattr(runner.subprocess, "Popen", launch)
    code = "import os, resource, sys\n"
    for name, limit in limits.items():
        code += f"assert resource.getrlimit(resource.{name}) == {limit!r}\n"
    if sys.platform == "darwin":
        hard_stack = resource.getrlimit(resource.RLIMIT_STACK)[1]
        code += f"assert resource.getrlimit(resource.RLIMIT_STACK) == {(hard_stack, hard_stack)!r}\n"
    code += """
assert 'OMP_NUM_THREADS' not in os.environ
assert os.environ['OPENBLAS_NUM_THREADS'] == '3'
assert os.environ['MKL_NUM_THREADS'] == '5'
soft, hard = resource.getrlimit(resource.RLIMIT_STACK)
if sys.platform != 'darwin':
    assert soft == hard
""" + SUCCESS
    result = run_plan(make_plan(code))
    assert result["status"] == "tested", result


def _status_config(monkeypatch, model):
    monkeypatch.setattr(runner, "resolve_runner_config", lambda **kwargs: (
        {"cmfgen_root": model.parent / "cmf", "atomic_root": model.parent / "atomic", "threads": None},
        {},
    ))


@pytest.mark.parametrize("options", [[], ["--plan"], ["--json"], ["--plan", "--json"]])
def test_no_stage_inspects_model_and_main_preflight_without_mutation(workspace, monkeypatch, capsys, options):
    model, make_plan = workspace
    make_plan(stage="main")
    _status_config(monkeypatch, model)
    monkeypatch.setattr(runner, "run_plan", lambda *args: pytest.fail("status must never execute"))
    before = {path.relative_to(model): snapshot(path) for path in model.rglob("*")}

    assert runner.main([str(model), *options]) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    if "--json" in options:
        report = json.loads(captured.out)
        assert report["kind"] == "status"
        assert report["ready"] is True
        assert report["dimensions"]["ND"] == "2"
        assert report["parameters"]["RSTAR"] == "1"
        assert report["state"]["has_run"] is False
        assert report["state"]["saved_iterations"] is None
        assert report["state"]["configured_iterations"] == 2
        assert report["preflight"]["stage"] == "main"
        assert report["preflight"]["passes"] == [{"id": "main", "overrides": {}}]
    else:
        assert "Read-only status" in captured.out
        assert "Run evidence: none recorded" in captured.out
        assert "Configured iterations for next main run: 2" in captured.out
        assert "Main-stage preflight" in captured.out
        assert "[OK] Preflight passed" in captured.out
    assert {path.relative_to(model): snapshot(path) for path in model.rglob("*")} == before
    assert not (model / ".cmfgen-runs").exists()
    assert not (model / ".cmfgen-viewer-write.lock").exists()


def test_status_distinguishes_checkpoint_iterations_from_failed_attempt(workspace, monkeypatch, capsys):
    model, make_plan = workspace
    code = SUCCESS + """
(p/'POINT1').write_text('2 9 1 -1000\\n')
(p/'SCRTEMP').write_bytes(b'\\0'*256)
"""
    assert run_plan(make_plan(code))["status"] == "tested"
    code = "from pathlib import Path; Path('OUTGEN').write_text('Current great iteration count is 10\\nUnable to allocate memory\\n')"
    result = run_plan(make_plan(code, stage="main"))
    assert result["status"] == "invalid_output"
    _status_config(monkeypatch, model)
    monkeypatch.setattr(runner, "run_plan", lambda *args: pytest.fail("status must never execute"))

    assert runner.main([str(model), "--json"]) == 0

    report = json.loads(capsys.readouterr().out)
    assert report["state"]["has_run"] is True
    assert report["state"]["saved_iterations"] == 9
    assert report["state"]["last_logged_iteration"] == 10
    assert report["state"]["latest_run"]["status"] == "invalid_output"
    assert report["state"]["latest_run"]["stage"] == "main"
    assert report["state"]["latest_run"]["journal"] == result["journal"]
    assert report["state"]["restart"]["mode"] == "continuation"

    assert runner.main([str(model), "--color", "never"]) == 0
    text = capsys.readouterr().out
    assert "Saved checkpoint iterations: 9" in text
    assert "Latest logged iteration: 10" in text
    assert "Latest recorded runner run: main — output validation failed" in text


def test_model_status_ignores_unrelated_runs_and_reports_malformed_journals(workspace):
    model, make_plan = workspace
    result = run_plan(make_plan())
    directory = model / ".cmfgen-runs"
    unrelated = directory / "later-cleanup"
    unrelated.mkdir()
    (unrelated / "result.json").write_text(json.dumps({"stage": "cleanup", "status": "succeeded"}))
    malformed = directory / "latest-malformed"
    malformed.mkdir()
    (malformed / "result.json").write_text("[]")

    report = runner_status.inspect_model_status(model)

    assert report["state"]["latest_run"]["journal"] == result["journal"]
    assert report["state"]["latest_run"]["status"] == "tested"
    assert any("latest-malformed" in message for message in report["warnings"])


@pytest.mark.parametrize("planning", [False, True])
def test_startup_test_cli_uses_stage_name_and_success_status(workspace, monkeypatch, capsys, planning):
    model, make_plan = workspace
    make_plan()
    _status_config(monkeypatch, model)
    args = [str(model), "--stage", "test", "--json"] + (["--plan"] if planning else [])

    assert runner.main(args) == 0

    captured = capsys.readouterr()
    assert captured.err == ""
    output = json.loads(captured.out)
    assert output["stage"] == "test"
    assert output["passes"][0]["id"] == "test"
    if planning:
        assert output["passes"][0]["overrides"] == {"NUM_ITS": "0"}
        assert not (model / ".cmfgen-runs").exists()
    else:
        assert output["status"] == "tested"
        archive = Path(output["journal"])
        assert (archive / "test/IN_ITS").read_text() == "0 [NUM_ITS]\n"
        assert not (archive / "init").exists()
        assert (model / "IN_ITS").read_text() == "2 [NUM_ITS]\n"


def test_cli_rejects_old_stage_name(workspace, capsys):
    model, make_plan = workspace
    with pytest.raises(SystemExit) as exc:
        runner.main([str(model), "--stage", "init"])
    assert exc.value.code == 2
    assert "invalid choice" in capsys.readouterr().err
    plan = make_plan()
    plan["stage"] = "init"
    with pytest.raises(RunnerError, match="Unsupported stage"):
        run_plan(plan)
    assert not (model / ".cmfgen-runs").exists()


@pytest.mark.parametrize("problem", ["missing_config", "missing_input"])
def test_status_keeps_model_info_when_main_preflight_is_blocked(workspace, monkeypatch, capsys, problem):
    model, make_plan = workspace
    make_plan(stage="main")
    if problem == "missing_config":
        def resolve(**kwargs):
            raise RunnerError("Missing cmfgen_root")
        monkeypatch.setattr(runner, "resolve_runner_config", resolve)
    else:
        _status_config(monkeypatch, model)
        (model / "GAMMAS_IN").unlink()
    monkeypatch.setattr(runner, "run_plan", lambda *args: pytest.fail("status must never execute"))

    assert runner.main([str(model), "--json"]) == 2

    captured = capsys.readouterr()
    assert captured.err == ""
    report = json.loads(captured.out)
    assert report["kind"] == "status"
    assert report["dimensions"]["ND"] == "2"
    assert report["ready"] is False
    assert report["preflight"]["errors"]
    assert report["preflight"]["stage"] == "main"
    assert not (model / ".cmfgen-runs").exists()


def test_override_is_lossless_and_requires_unique_keys():
    assert override_controls("  20 [NUM_ITS] ! keep\n", {"NUM_ITS": "1"}) == "  1 [NUM_ITS] ! keep\n"
    with pytest.raises(RunnerError):
        override_controls("1 [A]\n2 [A]\n", {"A": "3"})


@pytest.mark.parametrize("count", [" (2)", ""])
def test_flux_validation_requires_complete_finite_vectors(tmp_path, count):
    (tmp_path / "OUT_FLUX").write_text("CMF_FLUX has finished")
    output = tmp_path / "OBSFRAME"
    output.write_text(f"Continuum Frequencies (2)\n1 2\nObserved intensity (Janskys){count}\n3 4\n")
    assert not _validate("flux", tmp_path, {})
    for values in ("3 nan", "3", "3 4 5", "3 ********"):
        output.write_text(f"Continuum Frequencies (2)\n1 2\nObserved intensity (Janskys){count}\n{values}\n")
        assert _validate("flux", tmp_path, {})


def test_lock_remains_held_in_executable(workspace):
    _, make_plan = workspace
    code = """
import fcntl
# An exclusive-lock probe needs a writable descriptor on NFS.
f=open('.cmfgen-viewer-write.lock','r+')
try:
    fcntl.flock(f, fcntl.LOCK_EX|fcntl.LOCK_NB)
except BlockingIOError:
    pass
else:
    raise RuntimeError('runner lost its lease')
""" + SUCCESS
    assert run_plan(make_plan(code))["status"] == "tested"


def test_fresh_start_archives_checkpoint_instead_of_deleting(workspace):
    model, make_plan = workspace
    (model / "POINT1").write_text("old restart")
    assert not make_plan()["ready"]
    result = run_plan(make_plan(fresh_start=True))
    assert result["status"] == "tested"
    assert not (Path(result["journal"]) / "restart-before/POINT1").exists()


def test_main_continues_by_default_and_backs_up_checkpoint(workspace):
    model, make_plan = workspace
    (model / "POINT1").write_text("28-Feb-2004 !Format date\n1 7 1 -1000 F\n")
    original = b"checkpoint" * 500
    (model / "SCRTEMP").write_bytes(original)
    (model / "RVTJ").write_text(RVTJ_CORE)
    (model / "GAMMAS_IN").unlink()
    (model / "He2_IN").unlink()
    code = SUCCESS + """
assert (p/'SCRTEMP').read_bytes() == b'checkpoint'*500
(p/'SCRTEMP').write_bytes(b'updated checkpoint')
(p/'OUTGEN').write_text('Current great iteration count is 8')
"""
    plan = make_plan(code, stage="main")
    assert plan["ready"], plan["errors"]
    assert plan["restart"]["mode"] == "continuation"
    assert plan["restart"]["health"]["status"] == "passed"
    assert any(item["path"] == str(model / "RVTJ") for item in plan["inputs"])
    assert plan["restart"]["pointer"]["iterations"] == 7
    assert not any(link["name"] == "T_IN" for link in plan["links"])
    events = []
    result = run_plan(plan, events.append)
    assert result["status"] == "succeeded", result
    assert result["startup_observed"]["mode"] == "continuation"
    assert events[0]["event"] == "startup"
    assert "Continuation" in events[0]["message"]
    assert (model / "SCRTEMP").read_bytes() == b"updated checkpoint"
    assert not (Path(result["journal"]) / "restart-before/SCRTEMP").exists()


@pytest.mark.parametrize("stage", ["main", "test"])
@pytest.mark.parametrize("continuing", [False, True])
def test_hydro_opacity_blocks_fresh_and_continuation_preflight(workspace, stage, continuing):
    model, make_plan = workspace
    with (model / "VADAT").open("a") as stream:
        stream.write("T [DO_HYDRO]\n")
    (model / "HYDRO_DEFAULTS").write_text("5 [N_ITS]\n")
    if continuing:
        (model / "POINT1").write_text("28-Feb-2004 !Format date\n1 7 1 -1000 F\n")
        (model / "SCRTEMP").write_bytes(bytes(4096))
        (model / "RVTJ").write_text(RVTJ_CORE)

    plan = make_plan(stage=stage)

    assert plan["restart"]["mode"] == ("continuation" if continuing else "fresh")
    assert not plan["ready"]
    assert any("requires ROSSELAND_LTE_TAB" in error for error in plan["errors"])
    with pytest.raises(RunnerError, match="requires ROSSELAND_LTE_TAB"):
        run_plan(plan)
    assert not (model / ".cmfgen-runs").exists()


def test_hydro_opacity_change_invalidates_prepared_plan(workspace):
    model, make_plan = workspace
    with (model / "VADAT").open("a") as stream:
        stream.write("T [DO_HYDRO]\n")
    (model / "HYDRO_DEFAULTS").write_text("5 [N_ITS]\n")
    table = model / "ROSSELAND_LTE_TAB"
    table.write_text("1 !Number of temperatures\n1 !Number of densities\n1 2 3 4 5 6 7 8\n")
    plan = make_plan(stage="main")
    assert plan["ready"], plan["errors"]

    table.unlink()

    with pytest.raises(RunnerError, match="Input changed since preflight: .*ROSSELAND_LTE_TAB"):
        run_plan(plan)
    assert not (model / ".cmfgen-runs").exists()


def test_main_rejects_poisoned_checkpoint_before_launch(workspace):
    model, make_plan = workspace
    (model / "POINT1").write_text("28-Feb-2004 !Format date\n1 7 1 -1000 F\n")
    (model / "SCRTEMP").write_bytes(b"checkpoint" * 500)
    (model / "RVTJ").write_text(RVTJ_CORE.replace("Temperature\n1 2", "Temperature\nNaN NaN"))

    plan = make_plan(stage="main")
    assert not plan["ready"]
    assert plan["restart"]["health"]["status"] == "failed"
    assert any("Checkpoint health check failed" in error for error in plan["errors"])
    with pytest.raises(RunnerError, match="Checkpoint health check failed"):
        run_plan(plan)
    assert not (model / ".cmfgen-runs").exists()

    fresh = make_plan(stage="main", fresh_start=True)
    assert fresh["ready"], fresh["errors"]


def test_native_fresh_fallback_is_reported(workspace):
    model, make_plan = workspace
    (model / "POINT1").write_text("1 7 1 -1000\n")
    (model / "SCRTEMP").write_bytes(b"checkpoint"*500)
    events = []
    result = run_plan(make_plan(SUCCESS + "\n(p/'OUTGEN').write_text('Starting a new model.')", stage="main"), events.append)
    assert result["status"] == "succeeded"
    assert result["restart"]["mode"] == "continuation"
    assert result["startup_observed"]["mode"] == "fresh"
    assert any(item["event"] == "startup_fallback" for item in events)
    assert any("fell back" in warning for warning in result["passes"][0]["diagnostic_warnings"])


@pytest.mark.parametrize("name", ["POINT1", "POINT2", "SCRTEMP"])
def test_new_checkpoint_invalidates_fresh_plan(workspace, name):
    model, make_plan = workspace
    plan = make_plan()
    (model / name).write_text("appeared after preflight")
    with pytest.raises(RunnerError, match="Input changed since preflight"):
        run_plan(plan)
    assert not (model / ".cmfgen-runs").exists()


def test_ion_presence_uses_superlevels_not_important_variables(workspace):
    model, make_plan = workspace
    with (model / "MODEL_SPEC").open("a") as handle:
        handle.write("0,2,3 [OVIII_ISF]\n")
    (model / "batch_ins.sh").write_text("ln -sf $ATOMIC/missing OVIII_F_TO_S\n")
    plan = make_plan()
    assert not plan["ready"]
    assert any("OVIII_F_TO_S" in error for error in plan["errors"])


def test_finalized_main_with_nan_is_rejected(workspace):
    model, make_plan = workspace
    plan = make_plan(SUCCESS.replace("Electron density\\n1e10 2e10", "Electron density\\nnan 2e10"))
    plan["stage"] = "main"
    plan["passes"] = [{"id": "main", "overrides": {}}]
    result = run_plan(plan)
    assert result["status"] == "invalid_output"
    assert any("RVTJ" in message for message in result["passes"][0]["problems"])


def test_unchanged_rvtj_is_not_parsed_as_a_new_output(workspace):
    model, _make_plan = workspace
    (model / "MOD_SUM").write_text("Model Finalized on: old\n")
    (model / "RVTJ").write_text("ND: 11\ninvalid old state\n")
    (model / "MODEL").write_text("old model\n")
    before = {name: snapshot(model / name) for name in ("MOD_SUM", "RVTJ", "MODEL")}

    problems = _validate("main", model, before)

    assert "Missing, empty, or unchanged output: RVTJ" in problems
    assert not any(problem.startswith("Invalid RVTJ:") for problem in problems)


def test_main_without_override_does_not_rewrite_control(workspace):
    model, make_plan = workspace
    plan = make_plan()
    plan["stage"] = "main"
    plan["passes"] = [{"id": "main", "overrides": {}}]
    before = (model / "IN_ITS").stat()
    assert run_plan(plan)["status"] == "succeeded"
    after = (model / "IN_ITS").stat()
    assert (after.st_ino, after.st_mtime_ns, after.st_ctime_ns) == (before.st_ino, before.st_mtime_ns, before.st_ctime_ns)


def test_lte_validation_requires_complete_table(tmp_path):
    output = tmp_path / "ROSSELAND_LTE_TAB"
    header = "1 !Number of temperatures\n2 !Number of densities\n"
    row = "1 2 3 4 5 6 7 8\n"
    output.write_text(header + row*2)
    assert not _validate("lte", tmp_path, {})
    output.write_text(header + row)
    assert _validate("lte", tmp_path, {})


def test_lte_executes_in_its_workspace_and_checks_its_controls(workspace, monkeypatch):
    model, make_plan = workspace
    make_plan()
    lte = model / "lte"
    lte.mkdir()
    script = "# reviewed LTE fixture\n"
    (lte / "ltebat.sh").write_text(script)
    (lte / "MODEL_SPEC").write_text("2 [ND]\n1 [NC]\n3 [NP]\n")
    (lte / "VADAT").write_text("4 [TEFF]\n3 [LOGG]\nF [CHK_NG]\n")
    (lte / "GRID_PARAMS").write_text("fixture grid")
    exe = model.parent / "cmf/exe/main_lte.exe"
    exe.write_text(f"#!{sys.executable}\nfrom pathlib import Path\nassert Path.cwd().name == 'lte'\nPath('ROSSELAND_LTE_TAB').write_text('1 !Number of temperatures\\n1 !Number of densities\\n1 2 3 4 5 6 7 8\\n')\n")
    exe.chmod(0o755)
    options = dict(stage="lte", cmfgen_root=model.parent / "cmf", atomic_root=model.parent / "atomic")
    plan = build_run_plan(model, **options)
    assert plan["ready"], plan["errors"]
    assert run_plan(plan)["status"] == "succeeded"
    assert not (lte / "IN_ITS").exists()
    (lte / "MODEL_SPEC").write_text("2 [ND]\n1 [NC]\n4 [NP]\n")
    assert not build_run_plan(model, **options)["ready"]


def test_hydro_runs_after_lte_with_generated_noninteractive_input(workspace):
    model, make_plan = workspace
    lte = model / "lte"
    lte.mkdir()
    (lte / "MODEL_SPEC").write_text("2 [ND]\n1 [NC]\n3 [NP]\n")
    (lte / "HYDRO_PARAMS").write_text("F [OLD_MOD]\n")
    (lte / "ROSSELAND_LTE_TAB").write_text(
        "! Mean atomic weight (atoms/ions only) 1.30563\n1 !Number of temperatures\n1 !Number of densities\n1 2 3 4 5 6 7 8\n"
    )
    (lte / "inherited_atomic").symlink_to(model.parent / "atomic/test.dat")
    code = """
from pathlib import Path
import sys
assert sys.stdin.read().splitlines() == ['/null', 'e', '2', '']
assert '1.30563' in Path('HYDRO_PARAMS').read_text()
Path('RVSIG_COL_NEW').write_text('''2 !Number of depth points
2.0 20.0 -0.5 0.1 1
1.0 10.0 0.5 100.0 2
''')
print('hydro completed')
"""
    plan = make_plan(code, stage="hydro")
    assert plan["ready"], plan["errors"]
    assert plan["passes"][0]["stdin"]["output_depth_points"] == 2
    assert not plan["links"]
    assert "inherited_atomic" in plan["permitted_links"]
    result = run_plan(plan)
    assert result["status"] == "succeeded", result
    assert (lte / "WIND_HYD").read_text().strip() == "hydro completed"
    assert result["lte_composition_alignment"]["value"] == 1.30563
    assert result["lte_composition_alignment"]["changed"]
    assert (Path(result["journal"]) / "effective/HYDRO_PARAMS").is_file()
    archive = Path(result["journal"]) / "hydro"
    assert (archive / "stdin.txt").read_text() == "/null\ne\n2\n\n"
    assert not (archive / "RVSIG_COL_NEW").exists()
    assert (lte / "RVSIG_COL_NEW").is_file()
    assert (archive / "WIND_HYD").is_file()


def test_hydro_rejects_missing_or_invalid_lte_handoff(workspace):
    model, make_plan = workspace
    lte = model / "lte"
    lte.mkdir()
    (lte / "MODEL_SPEC").write_text("2 [ND]\n")
    (lte / "HYDRO_PARAMS").write_text("F [OLD_MOD]\n")
    missing = make_plan(stage="hydro")
    assert not missing["ready"]
    assert any("ROSSELAND_LTE_TAB" in error for error in missing["errors"])

    (lte / "ROSSELAND_LTE_TAB").write_text("invalid\n")
    invalid = make_plan(stage="hydro")
    assert not invalid["ready"]
    assert any("Invalid hydro input ROSSELAND_LTE_TAB" in error for error in invalid["errors"])


def test_hydro_old_model_requires_and_selects_lte_rvtj(workspace):
    model, make_plan = workspace
    lte = model / "lte"
    lte.mkdir()
    (lte / "MODEL_SPEC").write_text("2 [ND]\n")
    (lte / "HYDRO_PARAMS").write_text("T [OLD_MOD]\n")
    (lte / "ROSSELAND_LTE_TAB").write_text(
        "! Mean atomic weight (atoms/ions only) 1.30563\n1 !Number of temperatures\n1 !Number of densities\n1 2 3 4 5 6 7 8\n"
    )
    missing = make_plan(stage="hydro")
    assert not missing["ready"]
    assert any("RVTJ" in error for error in missing["errors"])

    (lte / "RVTJ").write_text(RVTJ_CORE)
    plan = make_plan(stage="hydro")
    assert plan["ready"], plan["errors"]
    assert plan["passes"][0]["stdin"]["structure_file"] == "RVTJ"
    assert plan["passes"][0]["stdin"]["text"].startswith("RVTJ\n/null\ne\n")


def test_hydro_rejects_unrelated_or_output_symlinks(workspace, tmp_path):
    model, make_plan = workspace
    lte = model / "lte"
    lte.mkdir()
    (lte / "MODEL_SPEC").write_text("2 [ND]\n")
    (lte / "HYDRO_PARAMS").write_text("F [OLD_MOD]\n")
    (lte / "ROSSELAND_LTE_TAB").write_text(
        "! Mean atomic weight (atoms/ions only) 1.30563\n1 !Number of temperatures\n1 !Number of densities\n1 2 3 4 5 6 7 8\n"
    )
    external = tmp_path / "external"
    external.write_text("keep")
    (lte / "unexpected").symlink_to(external)
    plan = make_plan(stage="hydro")
    assert not plan["ready"]
    assert any("unexpected" in error for error in plan["errors"])

    (lte / "unexpected").unlink()
    (lte / "RVSIG_COL_NEW").symlink_to(external)
    output_plan = make_plan(stage="hydro")
    assert not output_plan["ready"]
    assert any("RVSIG_COL_NEW" in error for error in output_plan["errors"])


@pytest.mark.parametrize("fail_first", [False, True])
@pytest.mark.parametrize("ew_controls", ["present", "absent", "duplicate", "missing_required"])
@pytest.mark.parametrize('stdin_mode', ['existing', 'missing'])
def test_flux_passes_and_fail_fast(workspace, monkeypatch, fail_first, ew_controls, stdin_mode):
    model, make_plan = workspace
    make_plan()
    obs = model / "obs"
    obs.mkdir()
    template = "".join(f"1 [{key}]\n" for key in ("VTURB_FIX", "VTURB_MIN", "VTURB_MAX", "NUM_ES", "DO_SOB_LINES", "GLOBAL_LINE", "SOB_EW_LAM_BEG", "SOB_EW_LAM_END"))
    if ew_controls == "absent":
        template = template.replace("1 [SOB_EW_LAM_BEG]\n", "").replace("1 [SOB_EW_LAM_END]\n", "")
    elif ew_controls == "duplicate":
        template += "2 [SOB_EW_LAM_BEG]\n"
    elif ew_controls == "missing_required":
        template = template.replace("1 [DO_SOB_LINES]\n", "")
    (obs / "CMF_FLUX_PARAM_INIT").write_text(template)
    for name in ("EDDFACTOR", "EDDFACTOR_INFO", "ES_J_CONV", "ES_J_CONV_INFO"):
        (obs / name).write_text("incompatible old cache")
    stdin_text = "../RVTJ [RVTJ]\n1 [MASS]\nF [ONLY_OBS_LINES]\n"
    if stdin_mode == 'existing':
        (obs / "IN_FILE").write_text(stdin_text)
    for name in ("batobs.sh", "bat_ins.sh"):
        text = "# reviewed test script\n"
        if name == "batobs.sh":
            text += 'ln -sf $atomic/test.dat OBS_ATOMIC\nsed -e "s/old/new/" \\\n    -e "s/other/value/" TEMPLATE > OUTPUT\n'
        (obs / name).write_text(text)
    (model / "RVTJ").write_text(RVTJ_CORE)
    (model / "MODEL").write_text("50 [MASS]\n")
    exe = model.parent / "cmf/exe/cmf_flux.exe"
    code = "raise SystemExit(9)" if fail_first else """
from pathlib import Path
for name in ('EDDFACTOR', 'EDDFACTOR_INFO', 'ES_J_CONV', 'ES_J_CONV_INFO'):
    assert not Path(name).exists(), 'stale cache was reused'
    Path(name).write_text('current pass cache')
Path('OUT_FLUX').write_text('CMF_FLUX has finished')
Path('OBSFRAME').write_text('Continuum Frequencies (2)\\n1 2\\nObserved intensity (Janskys)\\n3 4\\n')
"""
    exe.write_text(f"#!{sys.executable}\n" + code)
    if not fail_first:
        expected_stdin = stdin_text if stdin_mode == 'existing' else stdin_text.replace('1 [MASS]', '50 [MASS]')
        exe.write_text(f"#!{sys.executable}\nimport sys\nassert sys.stdin.read() == {expected_stdin!r}\n" + code)
    exe.chmod(0o755)
    plan = build_run_plan(model, stage="flux", cmfgen_root=model.parent / "cmf", atomic_root=model.parent / "atomic")
    assert (obs / 'IN_FILE').exists() == (stdin_mode == 'existing')
    if ew_controls in {"duplicate", "missing_required"}:
        assert not plan["ready"]
        key = "SOB_EW_LAM_BEG" if ew_controls == "duplicate" else "DO_SOB_LINES"
        assert any(f"Expected exactly one [{key}]" in error for error in plan["errors"])
        return
    assert plan["ready"], plan["errors"]
    assert any(link["name"] == "OBS_ATOMIC" for link in plan["links"])
    assert [step["id"] for step in plan["passes"]] == ["flux-15", "flux-20", "continuum", "flux-10"]
    assert ("SOB_EW_LAM_BEG" in plan["passes"][2]["overrides"]) == (ew_controls == "present")
    if ew_controls == "absent":
        assert any("Optional [SOB_EW_LAM_BEG] absent" in warning for warning in plan["warnings"])
    if stdin_mode == 'missing':
        # A file supplied after review must be preserved and require a new plan.
        (obs / 'IN_FILE').write_text(stdin_text)
        with pytest.raises(RunnerError, match='changed since preflight'):
            run_plan(plan)
        assert (obs / 'IN_FILE').read_text() == stdin_text
        assert not (model / '.cmfgen-runs').exists()
        (obs / 'IN_FILE').unlink()
    events = []
    result = run_plan(plan, events.append)
    assert (obs / 'IN_FILE').read_text() == (stdin_text if stdin_mode == 'existing' else stdin_text.replace('1 [MASS]', '50 [MASS]'))
    if stdin_mode == 'missing':
        assert (Path(result['journal']) / 'inputs' / 'obs' / 'IN_FILE').read_text() == (obs / 'IN_FILE').read_text()
        assert any(item['event'] == 'flux_stdin_created' for item in events)
    assert result["status"] == ("failed" if fail_first else "succeeded"), result
    assert len(result["passes"]) == (1 if fail_first else 4)
    assert result["planned_passes"] == 4
    flux_progress = [
        item
        for item in events
        if item["event"] == "progress"
        and item["stage"] == "flux"
        and item["phase"] == "passes"
    ]
    assert flux_progress[0]["current"] == 0
    assert flux_progress[-1]["current"] == (0 if fail_first else 4)
    assert all(item["total"] == 4 for item in flux_progress)
    assert not (obs / "CMF_FLUX_PARAM").exists()
    assert (obs / "obs_cont").exists() != fail_first
    assert not (Path(result["journal"]) / "flux-15/before/EDDFACTOR_INFO").exists()
    if not fail_first:
        assert result["passes"][-1]["output"] == str(obs / "obs_fin_10")
        assert not (Path(result["journal"]) / "flux-10/before/EDDFACTOR_INFO").exists()
        effective = (Path(result["journal"]) / "continuum/CMF_FLUX_PARAM").read_text()
        assert ("[SOB_EW_LAM_BEG]" in effective) == (ew_controls == "present")
    # Numeric failure of the parent model is a preflight error, not a native
    # line-profile crash after startup. The archive must not grow.
    for heading, values in (("Temperature", "NaN NaN"), ("Electron density", "0 0")):
        text = RVTJ_CORE
        original = "1 2" if heading == "Temperature" else "1e10 2e10"
        (model / "RVTJ").write_text(text.replace(heading + "\n" + original, heading + "\n" + values))
        bad_plan = build_run_plan(model, stage="flux", cmfgen_root=model.parent / "cmf", atomic_root=model.parent / "atomic")
        assert not bad_plan["ready"]
        assert any("Invalid flux input RVTJ" in error and heading in error for error in bad_plan["errors"])
        before = sorted((model / ".cmfgen-runs").iterdir())
        with pytest.raises(RunnerError, match="Invalid flux input RVTJ"):
            run_plan(bad_plan)
        assert sorted((model / ".cmfgen-runs").iterdir()) == before


def test_atomic_extraction_ignores_nonlink_continuations(workspace):
    model, make_plan = workspace
    (model / "batch_ins.sh").write_text('sed -e "s/old/new/" \\\n    INPUT > NEVER_RUN\n')
    plan = make_plan()
    assert plan["ready"], plan["errors"]
    assert not (model / "NEVER_RUN").exists()


def test_packaged_lte_recipe_runs_after_preparation(workspace):
    from cmfgen_viewer.runner.lte_hydro_workflow import prepare_lte_hydro_workspace

    model, make_plan = workspace
    (model / 'VADAT').write_text(
        '2.5 [TEFF]\n3.7 [LOGG]\nF [CHK_NG]\n11500 [LSTAR]\n'
        '2e-8 [MDOT]\n1800 [VINF]\n2 [BETA]\n',
    )
    prepared = prepare_lte_hydro_workspace(str(model.parent), model_relpath=model.name)
    assert prepared['hydro_initialized']
    code = """
from pathlib import Path
Path('ROSSELAND_LTE_TAB').write_text('1 !Number of temperatures\\n1 !Number of densities\\n1 2 3 4 5 6 7 8\\n')
"""
    plan = make_plan(code, stage='lte')
    assert plan['ready'], plan['errors']
    result = run_plan(plan)
    assert result['status'] == 'succeeded', result


def test_native_signal_is_reported_even_without_output(workspace):
    model, make_plan = workspace
    result = run_plan(make_plan('import os,signal; os.kill(os.getpid(),signal.SIGTERM)'))
    assert result['status'] == 'failed'
    assert result['passes'][0]['returncode'] == -15
    assert 'terminated by SIGTERM' in result['passes'][0]['problems'][0]


@pytest.mark.parametrize('launcher', ['missing', 'nonexecutable', 'wrong_paths'])
def test_native_runner_does_not_require_shell_launcher(workspace, launcher):
    model, make_plan = workspace
    (model / 'atomic_links.json').write_text(json.dumps({
        'base': {'HYD_L_DATA': 'test.dat'}, 'ions': {}, 'obs': {}}))
    (model / 'batch_ins.sh').unlink()
    batch = model / 'batch.sh'
    if launcher == 'missing':
        batch.unlink()
    else:
        batch.write_text('#!/no/interpreter\nsource /missing/setup.sh\ntouch NEVER_RUN\n')
        batch.chmod(0o644 if launcher == 'nonexecutable' else 0o755)
    plan = make_plan("from pathlib import Path\nassert Path('HYD_L_DATA').read_text() == 'data'\n" + SUCCESS)
    assert plan['ready'], plan['errors']
    assert run_plan(plan)['status'] == 'tested'
    assert not (model / 'NEVER_RUN').exists()


def test_missing_scripts_use_packaged_atomic_data_declarations(workspace):
    model, make_plan = workspace
    (model / 'batch.sh').unlink()
    (model / 'batch_ins.sh').unlink()
    plan = make_plan()
    assert any('packaged templates' in note for note in plan['warnings'])
    assert all(error.startswith('Atomic target is not a readable file:') for error in plan['errors'])
    assert any('HYD_L_DATA' in error for error in plan['errors']), 'Missing real atomic data must remain a blocker'


@pytest.mark.parametrize("fallback_target", ["test.dat", "other.dat"])
def test_legacy_atomicnew_link_takes_precedence_over_packaged_fallback(workspace, monkeypatch, fallback_target):
    from cmfgen_viewer.model import templates as model_templates

    model, make_plan = workspace
    (model / "batch.sh").write_text(
        "ln -sf $ATOMIC/test.dat TWO_PHOT_DATA\n"
        "ln -sf $ATOMICNEW/test.dat HYD_L_DATA\n")
    (model / "batch_ins.sh").unlink()
    (model.parent / "atomic/other.dat").write_text("other data")
    packaged = model.parent / "packaged"
    packaged.mkdir()
    manifest = packaged / "atomic_links.json"
    manifest.write_text(json.dumps({"ions": {"HYD_L_DATA": fallback_target, "GBF_N_DATA": "other.dat"}}))
    monkeypatch.setattr(model_templates, "PACKAGED_TEMPLATE_ROOT", packaged)

    plan = make_plan(stage="main")
    assert plan["ready"], plan["errors"]
    links = {link["name"]: link for link in plan["links"]}
    assert len(links) == len(plan["links"])
    assert links["HYD_L_DATA"]["source"] == str(model / "batch.sh")
    assert links["HYD_L_DATA"]["target"] == str(model.parent / "atomic/test.dat")
    assert links["TWO_PHOT_DATA"]["source"] == str(model / "batch.sh")
    assert links["GBF_N_DATA"]["source"] == str(manifest)


@pytest.mark.parametrize("target", ["test.dat", "other.dat"])
def test_overlapping_explicit_atomic_links(workspace, target):
    model, make_plan = workspace
    (model / "batch.sh").write_text(f"ln -sf $ATOMICNEW/{target} HYD_L_DATA\n")
    (model.parent / "atomic/other.dat").write_text("other data")
    plan = make_plan(stage="main")
    assert sum(link["name"] == "HYD_L_DATA" for link in plan["links"]) == 1
    if target == "test.dat":
        assert plan["ready"], plan["errors"]
    else:
        assert not plan["ready"]
        [error] = plan["errors"]
        assert "Conflicting atomic targets for HYD_L_DATA" in error
        assert str(model / "batch.sh") in error
        assert str(model / "batch_ins.sh") in error
        assert "test.dat" in error and "other.dat" in error


def test_explicit_atomic_manifest_rejects_unsafe_targets(workspace):
    model, make_plan = workspace
    (model / 'atomic_links.json').write_text(json.dumps({'base': {'HYD_L_DATA': '../escape'}}))
    plan = make_plan()
    assert not plan['ready']
    assert any('Unsafe atomic declaration' in error for error in plan['errors'])


def test_native_products_and_journals_readable_under_restrictive_umask(workspace):
    import os

    model, make_plan = workspace
    (model / "MOD_SUM").write_text("old private output")
    (model / "MOD_SUM").chmod(0o600)
    plan = make_plan()
    old_mask = os.umask(0o077)
    try:
        result = run_plan(plan)
    finally:
        os.umask(old_mask)
    assert result['status'] == 'tested'
    for name in ('MOD_SUM', 'RVTJ', 'MODEL', 'OUTGEN'):
        assert (model / name).stat().st_mode & 0o777 == 0o644
    journal = Path(result['journal'])
    for path in [journal.parent, journal, *journal.rglob('*')]:
        if path.is_dir():
            assert path.stat().st_mode & 0o555 == 0o555
        elif path.is_file() and not path.is_symlink():
            assert path.stat().st_mode & 0o444 == 0o444


@pytest.mark.parametrize(("started", "finished", "completed"), [
    (1, False, 0), (1, True, 1), (2, False, 1), (5, False, 4), (5, True, 5),
])
def test_cli_and_workflow_count_completed_main_iterations(tmp_path, started, finished, completed):
    from cmfgen_viewer.runner.runtime import _main_progress

    (tmp_path / "IN_ITS").write_text("5 [NUM_ITS]\n")
    text = ("Model started on: 01-Jan-2026 10:00:00\n"
            "Current great iteration count is 40\n"
            "Maximm changes as returned by SOLVEBA_V13 is 1.0\n"
            "Model started on: 02-Jan-2026 10:00:00\n")
    text += "".join(f"Current great iteration count is {100 + i*2}\n" for i in range(started))
    if finished:
        text += "Maximm changes as returned by SOLVEBA_V13 is 0.2\n"
    (tmp_path / "OUTGEN").write_text(text)
    cli = _progress("main", tmp_path)
    ui = _main_progress(tmp_path)
    assert cli == {"phase": "iterations", "current": completed, "total": 5}
    assert ui["completed"] == completed
    assert ui["percent"] == completed * 20.0


@pytest.mark.parametrize("fresh_start", [False, True])
def test_continuation_warns_that_velocity_law_edits_are_ignored(workspace, fresh_start):
    from test_checkpoint_health import checkpoint_bytes
    model, make_plan = workspace
    (model / "VADAT").write_text("3 [VEL_LAW]\n2 [RSTAR]\n1.5 [RMAX]\n0.02 [VCORE]\nF [DO_HYDRO]\n")
    (model / "MODEL").write_text("2 !Number of depth points\n3 !Total number of variables\n\f")
    (model / "POINT1").write_text("28-Feb-2004 !Format date\n2 2 1 -1000 T\n")
    (model / "SCRTEMP").write_bytes(checkpoint_bytes())
    plan = make_plan(stage="main", fresh_start=fresh_start)
    warned = [w for w in plan["warnings"] if "[VCORE] = 0.02 (checkpoint grid: 20)" in w]
    assert len(warned) == (0 if fresh_start else 1)


@pytest.mark.parametrize(("checkpoint", "fresh_start", "warned"), [
    (False, False, True),   # no checkpoint: CMFGEN starts fresh from *_IN
    (True, False, False),   # continuation keeps the checkpoint structure and temperatures
    (True, True, True),     # explicit fresh start with a checkpoint present
])
def test_fresh_start_deeper_than_source_model_is_warned(workspace, checkpoint, fresh_start, warned):
    from test_checkpoint_health import checkpoint_bytes
    from test_model_initialization import DEEP_VADAT, write_dc_source
    model, make_plan = workspace
    (model / "VADAT").write_text(DEEP_VADAT.format(vcore="0.02", it_on_t="F", hydro="F"))
    write_dc_source(model / "HI_IN")
    if checkpoint:
        (model / "MODEL").write_text("2 !Number of depth points\n3 !Total number of variables\n\f")
        (model / "POINT1").write_text("28-Feb-2004 !Format date\n2 2 1 -1000 T\n")
        (model / "SCRTEMP").write_bytes(checkpoint_bytes())
    plan = make_plan(stage="main", fresh_start=fresh_start)
    assert plan["restart"]["mode"] == ("continuation" if checkpoint and not fresh_start else "fresh")
    deep = [w for w in plan["warnings"] if w.startswith("Fresh start extends about 27x deeper")]
    assert len(deep) == (1 if warned else 0)


@pytest.mark.parametrize("checkpoint", [False, True])
def test_fresh_start_retires_radiation_caches_from_another_grid(workspace, checkpoint):
    from test_checkpoint_health import checkpoint_bytes, _eddfactor_info
    from test_model_initialization import write_grey_scaling
    model, make_plan = workspace
    (model / "VADAT").write_text("1 [RSTAR]\nF [COMP_F]\nT [IT_ON_T]\n")
    _eddfactor_info(model, 50)
    (model / "EDDFACTOR").write_bytes(b"old grid radiation")
    write_grey_scaling(model / "GREY_SCL_FAC_IN", 1.192)
    if checkpoint:
        (model / "MODEL").write_text("2 !Number of depth points\n3 !Total number of variables\n\f")
        (model / "POINT1").write_text("28-Feb-2004 !Format date\n2 2 1 -1000 T\n")
        (model / "SCRTEMP").write_bytes(checkpoint_bytes())
        blocked = make_plan(stage="main")
        assert not blocked["ready"] and any("Incompatible number of depth points" in e for e in blocked["errors"])
    plan = make_plan(stage="main", fresh_start=True)
    assert plan["ready"], plan["errors"]
    assert plan["cache_files"] == ["EDDFACTOR", "EDDFACTOR_INFO"]
    assert any(w.startswith("Retiring EDDFACTOR and EDDFACTOR_INFO (50 depth points)") for w in plan["warnings"])
    assert sum(w.startswith("GREY_SCL_FAC_IN will scale") for w in plan["warnings"]) == 1
    result = run_plan(plan)
    assert not (model / "EDDFACTOR").exists() and not (model / "EDDFACTOR_INFO").exists()
    # Like retired checkpoints, recomputable calculated state is not kept by the
    # default recovery policy; CMFGEN recomputes the factors on the new grid.
    assert result["status"] == "succeeded"


def test_main_records_the_structural_steps_of_its_own_solution_arrays(workspace):
    from test_bulk_convergence import NT, _array, _model, _outgen, _record
    model, make_plan = workspace
    (model.parent / "layout").mkdir()
    layout = (_model(model.parent / "layout") / "MODEL").read_text()
    earlier, current = {NT: [0.5, -2.0]}, {NT: [0.25, 0.1]}
    (model / "STEQ_VALS").write_text(_array(earlier))
    code = SUCCESS + f"""
(p/'MODEL').write_text({layout!r})
with (p/'STEQ_VALS').open('a') as stream:
    stream.write({_array(current)!r})
(p/'OUTGEN').write_text({_outgen([_record(6, earlier), _record(7, current)])!r})
"""
    plan = make_plan(code)
    plan["stage"] = "main"
    plan["passes"] = [{"id": "main", "overrides": {}}]
    result = run_plan(plan)
    recorded = json.loads((Path(result["journal"]) / "result.json").read_text())
    assert [(s["global_iteration"], s["temperature_percent"]) for s in recorded["structural_steps"]["steps"]] == [(7, 0.25)]
