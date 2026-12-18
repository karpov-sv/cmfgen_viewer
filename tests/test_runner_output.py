import io
import json

import pytest

from cmfgen_viewer.runner import run as runner, output as runner_output
from cmfgen_viewer.runner.output import TerminalOutput


@pytest.fixture
def plan():
    return {
        "ready": True, "stage": "main", "model": "/tmp/test-model",
        "cwd": "/tmp/test-model", "executable": "/opt/cmf/exe/cmfgen_dev.exe",
        "threads": 2, "timeout": None, "memory_mib": 2048,
        "restart": {"message": "Continuation from POINT1 (saved iteration 7, record 2)"},
        "passes": [{"id": "main", "overrides": {}}], "warnings": [], "errors": [],
    }


@pytest.fixture
def result():
    return {
        "status": "succeeded", "stage": "main", "journal": "/tmp/test-model/.cmfgen-runs/test",
        "started_at": "2026-09-07T10:00:00+00:00", "finished_at": "2026-09-07T10:00:02+00:00",
        "passes": [{"id": "main", "status": "succeeded", "returncode": 0,
                    "problems": [], "diagnostic_warnings": [], "log": "/tmp/test/process.log"}],
    }


def test_readable_preflight_summary_and_grouped_warnings(plan):
    plan["warnings"] = [f"Skipping unavailable inactive-ion link: ion-{i}" for i in range(20)]
    stream = io.StringIO()
    TerminalOutput(stream).plan(plan)
    text = stream.getvalue()
    assert "[OK] Preflight passed" in text
    assert "2 thread(s)" in text
    assert "no time limit" in text
    assert "Continuation from POINT1" in text
    assert "[WARN] 20 unavailable inactive-ion" in text
    assert "ion-19" not in text
    assert "\033" not in text
    assert not text.lstrip().startswith("{")


@pytest.mark.parametrize("changes,summary", [
    ([98.984, 71.249, 58.4455], "98.98% → 58.45% (min 58.45%, max 98.98%)"),
    ([0.01, 0.08, 0.02], "0.01% → 0.02% (min 0.01%, max 0.08%)"),
    ([None, None], "unavailable"),
])
def test_auto_checkpoint_shows_batch_solver_change_stats(changes, summary):
    stream = io.StringIO()
    TerminalOutput(stream, color="never").event({
        "event": "auto_assessment", "checkpoint": 13, "counts": {"1.0%": 42394},
        "candidate": False, "solver_maximum_changes": changes,
    })
    output = stream.getvalue()
    assert f"[INFO] Checkpoint 13: solver max change: {summary}; counts {{'1.0%': 42394}}" in output
    assert "convergence candidate: False" in output


def test_auto_checkpoint_without_solver_stats_remains_readable():
    stream = io.StringIO()
    TerminalOutput(stream, color="never").event({
        "event": "auto_assessment", "checkpoint": 13, "counts": {}, "candidate": False,
    })
    assert "Checkpoint 13: counts {}; convergence candidate: False" in stream.getvalue()


def test_native_hydro_trend_reset_is_visible():
    stream = io.StringIO()
    TerminalOutput(stream, color="never").event({
        "event": "auto_history_reset",
        "reason": "Native hydrostatic revision; correction trends restart with subsequent batches",
    })
    assert "[INFO] Native hydrostatic revision; correction trends restart with subsequent batches" in stream.getvalue()


def test_native_schedule_extension_is_informational():
    stream = io.StringIO()
    output = TerminalOutput(stream, color="never")
    output.event({'event': 'auto_attempt', 'attempt': 1, 'phase': 'iterate', 'requested_iterations': 5})
    output.event({'event': 'auto_native_extension', 'requested': 5, 'actual': 6})
    text = stream.getvalue()
    assert 'requested 5 iterations' in text
    assert '[INFO] Native schedule completed 6 iterations (requested 5)' in text
    assert '[WARN]' not in text and '[ERROR]' not in text


def test_readable_preflight_shows_explicit_timeout(plan):
    plan["timeout"] = 60
    stream = io.StringIO()

    TerminalOutput(stream).plan(plan)

    assert "60s budget" in stream.getvalue()


def test_readable_preflight_shows_inherited_resources(plan):
    plan.update(threads=None, memory_mib=None)
    stream = io.StringIO()
    TerminalOutput(stream).plan(plan)
    text = stream.getvalue()
    assert "inherited thread settings" in text
    assert "no runner memory limit (host limits inherited)" in text
    assert "core-dump policy inherited" in text
    assert "None" not in text


def test_rich_failure_guidance_is_visible_without_verbose(result, tmp_path):
    from cmfgen_viewer.runner.native_diagnostics import analyze_main_diagnostics
    (tmp_path / "VADAT").write_text("F [IT_ON_T]\n")
    result["status"] = result["passes"][0]["status"] = "invalid_output"
    result["passes"][0]["diagnostic_findings"] = analyze_main_diagnostics(
        tmp_path, {"OUTGEN": "Some normalized luminosities are out by a factor of 2\n"},
    )
    stream = io.StringIO()
    TerminalOutput(stream, verbose=False).result(result)
    output = stream.getvalue()
    assert "Inner luminosity consistency check failed" in output
    assert "exit code 0" in output and "IT_ON_T=T" in output
    assert "Evidence (OUTGEN)" in output and "Inspect: VADAT" in output


def test_sequence_plan_and_result_are_presented_in_order(plan, result):
    sequence_plan = {
        "kind": "sequence",
        "stage": "sequence",
        "model": "/tmp/test-model",
        "stages": ["test", "main"],
        "initial_plan": plan,
        "warnings": [],
        "ready": True,
    }
    stream = io.StringIO()
    TerminalOutput(stream).plan(sequence_plan)
    text = stream.getvalue()
    assert "Sequence: test → main" in text
    assert "Preflight of stage 1/2 (test)" in text
    assert "[WARN]" not in text
    assert text.count("Recovery:") == 1
    assert text.rstrip().endswith("[OK] Sequence may start")

    first = {**result, "stage": "test", "status": "tested"}
    first["passes"] = [{**result["passes"][0], "id": "test"}]
    sequence_result = {
        "stage": "sequence",
        "status": "preflight_failed",
        "stages": ["test", "main", "flux"],
        "completed_stages": ["test"],
        "remaining_stages": ["flux"],
        "stage_results": [
            first,
            {
                "stage": "main",
                "status": "preflight_failed",
                "passes": [],
                "problems": ["checkpoint is unhealthy"],
                "preflight_warnings": [],
            },
        ],
        "journal": "/tmp/test-model/.cmfgen-runs/sequence",
        "failed_stage": "main",
    }
    sequence_result["stage_results"][1]["preflight_warnings"] = ["Atomic ions declarations from packaged templates"]
    stream = io.StringIO()
    TerminalOutput(stream).result(sequence_result)
    text = stream.getvalue()
    assert "Multi-stage run: preflight failed at main" in text
    assert "Execution checks passed" not in text
    assert "Atomic ions declarations" not in text
    assert text.count("scientific convergence/acceptance is not assessed") == 1
    assert "1/3 stages completed successfully: test" in text
    assert "main: preflight failed" in text
    assert "checkpoint is unhealthy" in text
    assert "Not run: flux" in text
    assert "Sequence report:" in text


def test_success_and_warning_states_are_distinct(result):
    stream = io.StringIO()
    TerminalOutput(stream).result(result)
    assert "[OK] main: completed in 2.00s" in stream.getvalue()
    assert "scientific convergence/acceptance is not assessed" in stream.getvalue()
    assert "/result.json" in stream.getvalue()
    stream = io.StringIO()
    result["passes"][0]["diagnostic_warnings"] = ["Possible error converging f"]
    TerminalOutput(stream).result(result)
    assert "[WARN] main: completed with warnings" in stream.getvalue()
    assert "[WARN] main: Possible error converging f" in stream.getvalue()


@pytest.mark.parametrize(("status", "completion"), [
    ("succeeded", "[OK] main: completed"),
    ("failed", "[ERROR] main: executable failed"),
    ("timeout", "[ERROR] main: time limit exceeded"),
])
def test_live_stage_completion_reports_wall_clock_duration(status, completion):
    stream = io.StringIO()
    output = TerminalOutput(stream)
    output.event({"event": "stage_started", "run_id": "one", "stage": "main",
                  "time": "2026-10-22T10:00:00+00:00"})
    output.event({"event": "stage_finished", "run_id": "one", "stage": "main",
                  "status": status, "time": "2026-10-22T10:01:02.500000+00:00"})
    assert completion + " in 62.50s" in stream.getvalue()
    assert output.stage_started_at == {}


def test_live_stage_timing_is_scoped_to_run_and_stage():
    stream = io.StringIO()
    output = TerminalOutput(stream)
    for run_id, stage, started in [("one", "main", "00"), ("two", "main", "10"),
                                    ("one", "hydro", "15")]:
        output.event({"event": "stage_started", "run_id": run_id, "stage": stage,
                      "time": f"2026-10-22T10:00:{started}+00:00"})
    for run_id, stage in [("one", "main"), ("two", "main"), ("one", "hydro")]:
        output.event({"event": "stage_finished", "run_id": run_id, "stage": stage,
                      "status": "succeeded", "time": "2026-10-22T10:00:20+00:00"})
    text = stream.getvalue()
    assert "main: completed in 20.00s" in text
    assert "main: completed in 10.00s" in text
    assert "hydro: completed in 5.00s" in text
    assert output.stage_started_at == {}


@pytest.mark.parametrize(("started", "finished"), [
    (None, None),
    ("invalid", "2026-10-22T10:00:20+00:00"),
    ("2026-10-22T10:00:30+00:00", "2026-10-22T10:00:20+00:00"),
])
def test_live_completion_omits_unavailable_or_invalid_duration(started, finished):
    stream = io.StringIO()
    output = TerminalOutput(stream)
    output.event({"event": "stage_started", "stage": "main", "time": started})
    output.event({"event": "stage_finished", "stage": "main", "status": "succeeded",
                  "time": finished})
    assert stream.getvalue().splitlines()[-1] == "[OK] main: completed"


def test_interrupted_run_clears_unfinished_stage_timing():
    output = TerminalOutput(io.StringIO())
    output.event({"event": "stage_started", "run_id": "one", "stage": "continuum",
                  "time": "2026-10-22T10:00:00+00:00"})
    output.event({"event": "run_finished", "run_id": "one", "stage": "flux",
                  "status": "cancelled"})
    assert output.stage_started_at == {}


def test_automatic_summary_reports_total_time_across_attempts(result):
    automatic = {**result, "kind": "auto", "attempts": [{}, {}, {}],
                 "iterations_used": 15, "numerical_convergence": "verified with fresh Jacobians",
                 "finished_at": "2026-09-07T12:05:00+00:00"}
    stream = io.StringIO()
    TerminalOutput(stream).result(automatic)
    assert "Automatic main: verified with fresh Jacobians in 7500.00s" in stream.getvalue()


def test_sequence_stage_time_includes_all_native_attempts():
    stream = io.StringIO()
    output = TerminalOutput(stream)
    output.event({"event": "sequence_stage_ready", "run_id": "sequence", "stage": "main",
                  "time": "2026-10-22T10:00:00+00:00"})
    for run_id, started, finished in [("one", "05", "15"), ("two", "20", "30")]:
        output.event({"event": "stage_started", "run_id": run_id, "stage": "main",
                      "time": f"2026-10-22T10:00:{started}+00:00"})
        output.event({"event": "stage_finished", "run_id": run_id, "stage": "main",
                      "status": "succeeded", "time": f"2026-10-22T10:00:{finished}+00:00"})
        output.event({"event": "run_finished", "run_id": run_id, "stage": "main"})
    output.event({"event": "sequence_stage_completed", "run_id": "sequence", "stage": "main",
                  "time": "2026-10-22T10:01:00+00:00"})
    assert stream.getvalue().splitlines()[-1] == "[OK] main: accepted in 60.00s"
    assert output.stage_started_at == {}


def test_single_run_sequence_stage_reports_completion_once():
    stream = io.StringIO()
    output = TerminalOutput(stream)
    output.event({"event": "sequence_stage_ready", "run_id": "sequence", "stage": "prepare-lte",
                  "time": "2026-10-22T10:00:00+00:00"})
    output.event({"event": "stage_started", "run_id": "one", "stage": "prepare-lte",
                  "time": "2026-10-22T10:00:00+00:00"})
    output.event({"event": "stage_finished", "run_id": "one", "stage": "prepare-lte",
                  "status": "succeeded", "warnings": ["Review HYDRO_PARAMS"],
                  "time": "2026-10-22T10:00:01+00:00"})
    output.event({"event": "sequence_stage_completed", "run_id": "sequence", "stage": "prepare-lte",
                  "time": "2026-10-22T10:00:01+00:00"})
    lines = stream.getvalue().splitlines()
    assert lines[-1] == "[WARN] prepare-lte: completed with warnings in 1.00s"
    assert not any("accepted" in line for line in lines)
    assert output.stage_started_at == {}


def test_startup_test_result_reports_test_success(result):
    result.update(stage="test", status="tested")
    result["passes"][0]["id"] = "test"
    stream = io.StringIO()
    TerminalOutput(stream).result(result)
    assert "[OK] test: startup test passed" in stream.getvalue()
    assert "scientific convergence/acceptance is not assessed" in stream.getvalue()


def test_promotion_result_reports_backup_and_invalidated_state(result):
    result["stage"] = "promote-hydro"
    result["passes"][0]["id"] = "promote-hydro"
    result["promotion"] = {
        "synchronized_rmax": 12.5,
        "backup_path": "/tmp/model/.cmfgen-viewer-backups/lte-hydro/test",
        "invalidated_files": ["POINT1", "RVTJ"],
        "lte_cleanup": {"removed_count": 3},
    }
    stream = io.StringIO()

    TerminalOutput(stream).result(result)

    text = stream.getvalue()
    assert "Promoted LTE/hydro results with RMAX=12.5" in text
    assert "Backup: /tmp/model/.cmfgen-viewer-backups/lte-hydro/test" in text
    assert "Archived 3 LTE temporary file(s)" in text
    assert "Invalidated previous main state: POINT1, RVTJ" in text
    assert "Filesystem checks passed" in text


def test_cleanup_plan_summarizes_long_candidate_lists():
    entries = [
        {
            "name": f"SCRATCH{i:02d}",
            "kind": "File",
            "reason": "Native scratch output",
            "target": "",
        }
        for i in range(30)
    ]
    plan = {
        "ready": True,
        "stage": "cleanup",
        "model": "/tmp/test-model",
        "entry_count": len(entries),
        "human_size": "1.0 MB",
        "entries": entries,
        "warnings": [],
        "errors": [],
    }
    stream = io.StringIO()

    TerminalOutput(stream).plan(plan)

    text = stream.getvalue()
    assert "30 candidate(s), 1.0 MB; 30 file(s), 0 symlink(s)" in text
    assert "SCRATCH23" in text
    assert "SCRATCH24" not in text
    assert "6 more candidate(s); use --verbose or --json" in text


def test_cleanup_result_reports_recovery_archive(result):
    result["stage"] = "cleanup"
    result["passes"][0]["id"] = "cleanup"
    result["cleanup"] = {
        "removed_count": 3,
        "archive_path": "/tmp/test-model/.cmfgen-runs/test/removed",
    }
    stream = io.StringIO()

    TerminalOutput(stream).result(result)

    text = stream.getvalue()
    assert "Archived 3 cleanup candidate(s)" in text
    assert "Recovery archive: /tmp/test-model/.cmfgen-runs/test/removed" in text
    assert "Filesystem checks passed" in text

    result["status"] = "failed"
    result["passes"][0].update(status="failed", problems=["fort.63: permission denied"])
    stream = io.StringIO()
    TerminalOutput(stream).result(result)
    text = stream.getvalue()
    assert "cleanup: filesystem operation failed" in text
    assert "[WARN] Archived 3 cleanup candidate(s)" in text
    assert "Recovery archive: /tmp/test-model/.cmfgen-runs/test/removed" in text


@pytest.mark.parametrize("status", ["failed", "invalid_output", "runner_error", "timeout", "cancelled"])
def test_failures_show_diagnostics_and_log_location(result, status):
    result["status"] = status
    step = result["passes"][0]
    step.update(status=status, returncode=9, problems=["Missing OBSFRAME"],
                diagnostic_tail="Error in INS_LINE:\nInconsistent line and start line frequencies")
    stream = io.StringIO()
    TerminalOutput(stream).result(result)
    text = stream.getvalue()
    assert "[ERROR]" in text
    assert "exit status 9" in text
    assert "Missing OBSFRAME" in text
    assert "Inconsistent line and start line frequencies" in text
    assert step["log"] in text


def test_verbose_shows_all_reported_warnings_and_tail(result):
    result["passes"][0]["diagnostic_warnings"] = [f"Warning {i}" for i in range(12)]
    result["passes"][0]["diagnostic_tail"] = "captured native diagnostic"
    stream = io.StringIO()
    TerminalOutput(stream, verbose=True).result(result)
    assert "Warning 11" in stream.getvalue()
    assert "captured native diagnostic" in stream.getvalue()


def test_identical_warnings_across_passes_are_grouped(result):
    step = result["passes"][0]
    step["diagnostic_warnings"] = ["Warning repeated"]
    result["passes"].append({**step, "id": "second"})
    stream = io.StringIO()
    TerminalOutput(stream).result(result)
    assert stream.getvalue().count("Warning repeated") == 1
    assert "main, second: Warning repeated" in stream.getvalue()


def test_color_auto_and_explicit_controls(monkeypatch):
    class TTY(io.StringIO):
        def isatty(self):
            return True
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm")
    stream = TTY()
    TerminalOutput(stream).line("OK", "ready")
    assert "\033[1;32m" in stream.getvalue()
    monkeypatch.setenv("NO_COLOR", "")
    stream = TTY()
    TerminalOutput(stream).line("OK", "ready")
    assert "\033" not in stream.getvalue()
    stream = io.StringIO()
    TerminalOutput(stream, color="always").line("ERROR", "bad")
    assert "\033[1;31m" in stream.getvalue()
    stream = TTY()
    TerminalOutput(stream, color="never").line("OK", "ready")
    assert "\033" not in stream.getvalue()


@pytest.mark.parametrize("interactive", [False, True])
@pytest.mark.parametrize("estimate", [
    {}, {"current": 8}, {"total": 10}, {"current": 4, "total": 0},
    {"current": 4, "total": -1}, {"current": float("nan"), "total": 10},
    {"current": 4, "total": "unknown"},
])
def test_progress_without_estimate_is_silent(interactive, estimate, monkeypatch):
    monkeypatch.setenv("NO_COLOR", "1")  # Plain tags even when the stream claims to be a terminal.
    stream = io.StringIO()
    stream.isatty = lambda: interactive
    output = TerminalOutput(stream)
    event = {"event": "progress", "stage": "main", "phase": "working", **estimate}
    output.event(event)
    output.event(event)
    output.event({**event, "remaining_seconds": 60})
    output.event({**event, "phase": "initialization"})
    assert stream.getvalue() == ""
    assert output.progress_bars == {}
    output.event({"event": "startup_fallback", "message": "fell back to fresh startup"})
    assert "[WARN] fell back" in stream.getvalue()


def test_known_progress_is_silent_when_not_interactive():
    stream = io.StringIO()
    output = TerminalOutput(stream)

    output.event(
        {
            "event": "progress",
            "stage": "lte",
            "phase": "frequencies",
            "current": 25,
            "total": 100,
        }
    )

    output.event({"event": "progress", "stage": "lte", "phase": "frequencies", "current": 50, "total": 100})
    assert stream.getvalue() == ""
    assert output.progress_bars == {}


def test_known_progress_uses_tqdm_with_terminal_autodetection(monkeypatch):
    class TTY(io.StringIO):
        def isatty(self):
            return True

    class FakeTqdm:
        instances = []

        def __init__(self, **kwargs):
            self.kwargs = kwargs
            self.disable = False
            self.n = kwargs["initial"]
            self.closed = False
            self.postfix = kwargs.get("postfix")
            self.__class__.instances.append(self)

        def update(self, amount):
            self.n += amount

        def set_postfix_str(self, value, refresh=False):
            self.postfix = value

        def refresh(self):
            pass

        def close(self):
            self.closed = True

        @staticmethod
        def write(message, file):
            print(message, file=file)

    monkeypatch.setattr(runner_output, "tqdm", FakeTqdm)
    stream = TTY()
    output = TerminalOutput(stream)
    event = {
        "event": "progress",
        "stage": "main",
        "phase": "iterations",
        "current": 2,
        "total": 5,
        "remaining_seconds": 30,
    }

    output.event(event)
    output.event({**event, "current": 4})

    bar = FakeTqdm.instances[0]
    assert bar.kwargs["disable"] is None
    assert bar.kwargs["desc"] == "main: iterations"
    assert bar.kwargs["unit"] == "iteration"
    assert bar.n == 4
    assert bar.postfix == "30s remaining"
    assert stream.getvalue() == ""

    output.event({"event": "progress", "stage": "main", "phase": "working"})
    assert bar.closed is True
    assert output.progress_bars == {}
    assert stream.getvalue() == ""

    output.event({**event, "current": 5})
    bar = FakeTqdm.instances[-1]
    assert bar.n == 5
    assert bar.closed is False

    output.event({"event": "stage_finished", "stage": "main", "status": "succeeded"})
    assert bar.closed is True
    assert output.progress_bars == {}


def setup_cli(monkeypatch, plan, result):
    monkeypatch.setattr(runner, "resolve_runner_config", lambda **kwargs: ({}, {}))
    monkeypatch.setattr(runner, "build_run_plan", lambda *args, **kwargs: plan)
    def run(plan, emit):
        emit({"event": "stage_started", "stage": "main"})
        emit({"event": "stage_finished", "stage": "main", "status": "succeeded"})
        return result
    monkeypatch.setattr(runner, "run_plan", run)


def test_cli_live_completion_includes_elapsed_stage_time(monkeypatch, capsys, plan, result):
    setup_cli(monkeypatch, plan, result)

    def run(_plan, emit):
        emit({"event": "stage_started", "stage": "main", "run_id": "one",
              "time": result["started_at"]})
        emit({"event": "stage_finished", "stage": "main", "run_id": "one",
              "status": "succeeded", "time": result["finished_at"]})
        return result

    monkeypatch.setattr(runner, "run_plan", run)
    assert runner.main(["/tmp/test-model", "--stage", "main"]) == 0
    captured = capsys.readouterr()
    assert "[OK] main: completed in 2.00s" in captured.err
    assert "[OK] main: completed in 2.00s" in captured.out


@pytest.mark.parametrize("planning", [True, False])
def test_cli_selected_stage_defaults_to_human_output(monkeypatch, capsys, plan, result, planning):
    setup_cli(monkeypatch, plan, result)
    args = ["/tmp/test-model", "--stage", "main"] + (["--plan"] if planning else [])
    assert runner.main(args) == 0
    captured = capsys.readouterr()
    assert "[OK]" in captured.out
    assert not captured.out.lstrip().startswith("{")
    assert captured.err == "" if planning else "[RUN]" in captured.err


def test_cli_explicit_stage_runs_without_plan(monkeypatch, capsys, plan, result):
    setup_cli(monkeypatch, plan, result)

    assert runner.main(["--stage", "main", "/tmp/test-model"]) == 0

    captured = capsys.readouterr()
    assert "[OK] main: completed" in captured.out
    assert "[RUN] main: starting" in captured.err


def test_cli_resource_limits_are_opt_in(monkeypatch, capsys, plan):
    seen = []
    monkeypatch.setattr(runner, "resolve_runner_config", lambda **kwargs: ({}, {}))

    def build(*args, **kwargs):
        seen.append((kwargs["timeout"], kwargs["memory_mib"], kwargs["no_core_dumps"]))
        return plan

    monkeypatch.setattr(runner, "build_run_plan", build)

    assert runner.main(["/tmp/test-model", "--stage", "main", "--plan"]) == 0
    assert runner.main(["/tmp/test-model", "--stage", "main", "--plan", "--timeout", "3600", "--memory-mib", "16384", "--no-core-dumps"]) == 0
    capsys.readouterr()

    assert seen == [(None, None, False), (3600.0, 16384, True)]


def test_cli_repeated_stage_builds_ordered_sequence(monkeypatch, capsys, plan):
    captured_stages = []
    monkeypatch.setattr(
        runner,
        "resolve_runner_config",
        lambda **kwargs: ({}, {"threads": "default"}),
    )

    def build(_model, stages, **_options):
        captured_stages.append(stages)
        return {
            "kind": "sequence",
            "stage": "sequence",
            "model": "/tmp/test-model",
            "stages": stages,
            "initial_plan": plan,
            "warnings": [],
            "errors": [],
            "ready": True,
        }

    monkeypatch.setattr(runner, "build_sequence_plan", build)

    assert runner.main(
        [
            "/tmp/test-model",
            "--plan",
            "--stage",
            "test",
            "--stage",
            "main",
            "--stage",
            "flux",
        ]
    ) == 0

    assert captured_stages == [["test", "main", "flux"]]
    assert "Sequence: test → main → flux" in capsys.readouterr().out


@pytest.mark.parametrize("progress", [None, "json"])
def test_json_mode_has_clean_stdout_and_opt_in_events(monkeypatch, capsys, plan, result, progress):
    setup_cli(monkeypatch, plan, result)
    args = ["/tmp/test-model", "--stage", "main", "--json"]
    if progress:
        args += ["--progress", progress]
    assert runner.main(args) == 0
    captured = capsys.readouterr()
    assert json.loads(captured.out)["status"] == "succeeded"
    if progress:
        events = [json.loads(line) for line in captured.err.splitlines()]
        assert [item["event"] for item in events] == ["stage_started", "stage_finished"]
    else:
        assert captured.err == ""


@pytest.mark.parametrize("progress", ["text", "json"])
def test_cli_periodic_progress_is_quiet_in_text_and_available_in_json(monkeypatch, capsys, plan, result, progress):
    setup_cli(monkeypatch, plan, result)
    events = [
        {"event": "stage_started", "stage": "main"},
        {"event": "progress", "stage": "main", "phase": "working"},
        {"event": "progress", "stage": "main", "phase": "working"},
        {"event": "progress", "stage": "main", "phase": "iterations", "current": 2, "total": 5},
        {"event": "stage_finished", "stage": "main", "status": "succeeded"},
    ]

    def run(_plan, emit):
        for item in events:
            emit(item)
        return result

    monkeypatch.setattr(runner, "run_plan", run)
    assert runner.main(["/tmp/test-model", "--stage", "main", "--progress", progress]) == 0
    captured = capsys.readouterr()
    assert "[OK] main: completed" in captured.out
    if progress == "json":
        assert [json.loads(line) for line in captured.err.splitlines()] == events
    else:
        assert "[RUN] main: starting" in captured.err
        assert "[OK] main: completed" in captured.err
        assert "working" not in captured.err
        assert "iterations 2/5" not in captured.err


def test_preflight_failure_never_runs_and_is_readable(monkeypatch, capsys, plan, result):
    setup_cli(monkeypatch, plan, result)
    plan.update(ready=False, errors=["SCRTEMP is missing"])
    monkeypatch.setattr(runner, "run_plan", lambda *args: pytest.fail("should not run"))
    assert runner.main(["/tmp/test-model", "--stage", "main"]) == 2
    captured = capsys.readouterr()
    assert "[ERROR] SCRTEMP is missing" in captured.err
    assert "nothing launched" in captured.err
    assert captured.out == ""


def test_config_error_is_readable_by_default(monkeypatch, capsys):
    def fail(**kwargs):
        raise runner.RunnerError("Missing CMFDIST")
    monkeypatch.setattr(runner, "resolve_runner_config", fail)
    assert runner.main(["/tmp/test-model", "--stage", "main"]) == 2
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "[ERROR] Preflight failed: Missing CMFDIST" in captured.err


def test_progress_none_preserves_final_summary(monkeypatch, capsys, plan, result):
    setup_cli(monkeypatch, plan, result)
    assert runner.main(["/tmp/test-model", "--stage", "main", "--progress", "none"]) == 0
    captured = capsys.readouterr()
    assert "[RUN]" not in captured.err
    assert "[OK] main: completed" in captured.out


def test_promotion_preview_reports_lte_cleanup_candidates(plan):
    plan["stage"] = "promote-hydro"
    plan["lte_cleanup"] = {"entry_count": 1, "human_size": "10 B",
                           "entries": [{"name": "HIOUT", "human_size": "10 B"}]}
    stream = io.StringIO()
    TerminalOutput(stream).plan(plan)
    assert "Will clean 1 LTE temporary file(s) (10 B)" in stream.getvalue()
    assert "lte/HIOUT" in stream.getvalue()


def test_performance_trial_outcome_is_visible():
    import io
    from cmfgen_viewer.runner.output import TerminalOutput
    stream=io.StringIO()
    output=TerminalOutput(stream=stream)
    output.event({'event':'auto_performance_trial','outcome':'rejected',
                  'reason':'Corrections rebounded; conservative checkpoint restored'})
    assert 'Performance trial rejected' in stream.getvalue()
    assert 'conservative checkpoint restored' in stream.getvalue()
