from __future__ import annotations

import os
from pathlib import Path

from cmfgen_viewer.web.app import create_app
from cmfgen_viewer.runner.main_workflow import inspect_main_model_workflow


def _write_model(root: Path) -> Path:
    model = root / "model_a"
    model.mkdir()
    (model / "batch.sh").write_text("#!/bin/sh\n", encoding="utf-8")
    (model / "batch.sh").chmod(0o755)
    (model / "VADAT").write_text("1.0 [RSTAR]\n", encoding="utf-8")
    (model / "MODEL_SPEC").write_text("2 [ND]\n1 [NC]\n3 [NP]\n", encoding="utf-8")
    (model / "IN_ITS").write_text("10 [NUM_ITS]\n", encoding="utf-8")
    for name in ("GAMMAS_IN", "HI_IN"):
        (model / name).write_text(f"{name}\n", encoding="utf-8")
    return model


def test_main_failure_guidance_renders_in_page_and_runtime_api(tmp_path):
    model = _write_model(tmp_path)
    (model / "VADAT").write_text("1 [RSTAR]\nF [IT_ON_T]\n")
    (model / "OBSFLUX").write_text("Normalized luminosity check\n")
    (model / "OUTGEN").write_text(
        "Some normalized luminosities are out by a factor of 2\n"
        "You should check OBSFLUX <script>alert(1)</script>\n",
    )
    app = create_app(basepath=str(tmp_path), read_write_enabled=True, secret_key="test")
    client = app.test_client()
    page = client.get("/model-actions/main-computation/model_a")
    assert page.status_code == 200
    assert b"Inner luminosity consistency check failed" in page.data
    assert b"IT_ON_T=T" in page.data and b"Suggested next steps" in page.data
    assert b'Open <code>OBSFLUX</code>' in page.data
    assert b"&lt;script&gt;alert(1)&lt;/script&gt;" in page.data
    assert b"<script>alert(1)</script>" not in page.data
    runtime = client.get("/model-actions/runtime/main/model_a").get_json()
    diagnosis = runtime["diagnostics"][0]
    assert diagnosis["status"] == "failed"
    assert diagnosis["findings"][0]["code"] == "inner_flux_accuracy"
    # A later wrapperless invocation replaces the failure shown on refresh.
    (model / "OUTGEN").write_text("Model started; no safeguard message\n")
    refreshed = client.get("/model-actions/runtime/main/model_a").get_json()
    assert refreshed["diagnostics"][0]["findings"] == []


def test_non_executable_script_is_advisory_for_native_runner(tmp_path):
    model = _write_model(tmp_path)
    (model / "batch.sh").chmod(0o644)
    state = inspect_main_model_workflow(str(tmp_path), model_relpath="model_a")
    script_errors = [issue for issue in state["preflight"]["issues"]
                     if issue["file"] == "batch.sh" and "not executable" in issue["message"]]
    assert len(script_errors) == 1
    assert state["ready"]
    assert script_errors[0]["severity"] == "warning"


def test_main_computation_state_tracks_missing_stale_and_current_results(tmp_path: Path) -> None:
    model = _write_model(tmp_path)
    state = inspect_main_model_workflow(str(tmp_path), model_relpath="model_a")
    assert state["ready"] is True
    assert state["result_status"] == "missing"
    assert state["command"].endswith("/model_a && ./batch.sh")

    (model / "MOD_SUM").write_text("old result\n", encoding="utf-8")
    os.utime(model / "MOD_SUM", ns=(1, 1))
    assert inspect_main_model_workflow(str(tmp_path), model_relpath="model_a")["result_status"] == "stale"

    newest_input = max(path.stat().st_mtime_ns for path in model.iterdir() if path.name != "MOD_SUM")
    os.utime(model / "MOD_SUM", ns=(newest_input + 1_000_000, newest_input + 1_000_000))
    current = inspect_main_model_workflow(str(tmp_path), model_relpath="model_a")
    assert current["result_status"] == "current"
    assert current["mod_sum_fresh"] is True

    (model / "batch.sh").chmod(0o644)
    blocked_rerun = inspect_main_model_workflow(str(tmp_path), model_relpath="model_a")
    assert blocked_rerun["ready"] is True
    assert blocked_rerun["result_status"] == "current"


def test_generated_gammas_does_not_stale_result_when_gammas_in_exists(tmp_path: Path) -> None:
    model = _write_model(tmp_path)
    (model / "MOD_SUM").write_text("result\n", encoding="utf-8")
    newest_input = max(path.stat().st_mtime_ns for path in model.iterdir())
    result_mtime = newest_input + 1_000_000
    os.utime(model / "MOD_SUM", ns=(result_mtime, result_mtime))
    (model / "GAMMAS").write_text("generated output\n", encoding="utf-8")
    os.utime(model / "GAMMAS", ns=(result_mtime + 1_000_000, result_mtime + 1_000_000))

    state = inspect_main_model_workflow(str(tmp_path), model_relpath="model_a")

    assert state["result_status"] == "current"
    gamma = next(item for item in state["prerequisites"] if item["name"] == "GAMMAS_IN or GAMMAS")
    assert gamma["modified_ns"] == (model / "GAMMAS_IN").stat().st_mtime_ns


def test_gammas_fallback_remains_a_freshness_dependency(tmp_path: Path) -> None:
    model = _write_model(tmp_path)
    (model / "GAMMAS_IN").unlink()
    (model / "GAMMAS").write_text("fallback input\n", encoding="utf-8")
    (model / "MOD_SUM").write_text("result\n", encoding="utf-8")
    input_mtime = (model / "GAMMAS").stat().st_mtime_ns
    os.utime(model / "MOD_SUM", ns=(input_mtime + 1_000_000, input_mtime + 1_000_000))
    assert (
        inspect_main_model_workflow(str(tmp_path), model_relpath="model_a")["result_status"]
        == "current"
    )

    os.utime(model / "GAMMAS", ns=(input_mtime + 2_000_000, input_mtime + 2_000_000))
    assert (
        inspect_main_model_workflow(str(tmp_path), model_relpath="model_a")["result_status"]
        == "stale"
    )


def test_main_computation_page_links_runner_and_is_read_write_gated(tmp_path: Path) -> None:
    _write_model(tmp_path)
    app = create_app(basepath=str(tmp_path), read_write_enabled=True, secret_key="test")
    app.testing = True
    client = app.test_client()

    model_page = client.get("/view/model_a")
    assert model_page.status_code == 200
    assert b"Main Computation" in model_page.data
    assert b'/model-actions/main-computation/model_a' in model_page.data

    page = client.get("/model-actions/main-computation/model_a")
    assert page.status_code == 200
    assert b"Main model computation" in page.data
    assert b"Run stages below" in page.data
    assert b'data-stage="main"' in page.data
    assert b'data-stage="flux"' in page.data
    assert b"workflow_runner.js" in page.data
    assert b"/model-actions/run/model_a" in page.data
    assert b"./batch.sh" in page.data
    assert b"Waiting for" in page.data
    assert b"Process and progress" in page.data
    assert b"Input validation" in page.data
    assert b"Preview main workflow" in page.data
    assert b"Latest run diagnostics" in page.data
    assert b"CMFGEN \xc2\xb7 Unknown" in page.data
    assert b"CMF_FLUX \xc2\xb7 Unknown" in page.data
    assert b'/model-actions/runtime/main/model_a' in page.data
    assert b"model_runtime.js" in page.data
    assert b'data-runtime-active="false"' in page.data

    runtime = client.get("/model-actions/runtime/main/model_a")
    assert runtime.status_code == 200
    assert runtime.json["kind"] == "main"
    assert runtime.json["active"] is False
    assert [item["status"] for item in runtime.json["diagnostics"]] == [
        "unknown",
        "unknown",
    ]
    assert runtime.headers["Cache-Control"] == "no-store"

    read_only = create_app(basepath=str(tmp_path), read_write_enabled=False, secret_key="test")
    read_only.testing = True
    assert read_only.test_client().get("/model-actions/main-computation/model_a").status_code == 403
    assert read_only.test_client().get("/model-actions/runtime/main/model_a").status_code == 403


def test_main_computation_page_blocks_on_preflight_error_and_links_editor(
    tmp_path: Path,
) -> None:
    model = _write_model(tmp_path)
    (model / "MODEL_SPEC").write_text("2 [ND]\n1 [NC]\n2 [NP]\n", encoding="utf-8")
    app = create_app(basepath=str(tmp_path), read_write_enabled=True, secret_key="test")
    app.testing = True

    page = app.test_client().get("/model-actions/main-computation/model_a")

    assert page.status_code == 200
    assert b"at least ND + NC = 3 impact parameters are required" in page.data
    assert b"Resolve the blockers in Input validation above" in page.data
    assert b"Edit MODEL_SPEC" in page.data
    assert b"/model-actions/edit/model_a?file=MODEL_SPEC" in page.data


def test_main_computation_page_shows_recorded_cmfgen_and_flux_progress(tmp_path: Path) -> None:
    model = _write_model(tmp_path)
    (model / "IN_ITS").write_text("1 [NUM_ITS]\n", encoding="utf-8")
    (model / "OUTGEN").write_text(
        "Model started on: now\nCurrent great iteration count is 1\n",
        encoding="utf-8",
    )
    obs = model / "obs"
    obs.mkdir()
    (obs / "batobs.sh").write_text(
        "$PROG_CMF_OBS < IN_FILE >>& batobs.log\n",
        encoding="utf-8",
    )
    (obs / "batobs.log").write_text(
        "PID of /opt/cmfgen/exe/cmf_flux.exe is: 123\nProgram finished on: now\n",
        encoding="utf-8",
    )
    (obs / "OUT_FLUX").write_text(
        "LS loop 4 is finished\nCMF_FLUX has finished\n",
        encoding="utf-8",
    )
    app = create_app(basepath=str(tmp_path), read_write_enabled=True, secret_key="test")
    app.testing = True

    page = app.test_client().get("/model-actions/main-computation/model_a")

    assert page.status_code == 200
    assert b"Last recorded CMFGEN progress" in page.data
    assert b"Last recorded CMF_FLUX progress" in page.data
    assert b"Convergence overview" in page.data


def test_main_computation_page_survives_outgen_reset_before_first_iteration(tmp_path: Path) -> None:
    model = _write_model(tmp_path)
    app = create_app(basepath=str(tmp_path), read_write_enabled=True, secret_key="test")
    app.testing = True
    client = app.test_client()
    # A new native invocation truncates the old log before writing its header.
    stages = [
        ("Model started on: old run\nCurrent great iteration count is 10\n",
         b"Convergence overview"),
        ("", b"OUTGEN is empty or has no readable run data."),
        (" \n\n", b"OUTGEN is empty or has no readable run data."),
        ("Model started on: new run\nReading atomic data\n",
         b"No iteration markers have been recorded"),
        ("Model started on: new run\nCurrent great iteration count is 11\n",
         b"Convergence overview"),
    ]
    for contents, expected in stages:
        (model / "OUTGEN").write_text(contents, encoding="utf-8")
        page = client.get("/model-actions/main-computation/model_a")
        assert page.status_code == 200
        assert expected in page.data


def test_main_computation_page_renders_convergence_cards_and_plot_payload(
    tmp_path: Path,
) -> None:
    model = _write_model(tmp_path)
    (model / "IN_ITS").write_text("2 [NUM_ITS]\n", encoding="utf-8")
    (model / "OUTGEN").write_text(
        "Model started on: 01-Jan-2026 00:00:00\n"
        "Current great iteration count is 10\n"
        "Luminosity of star (iteration 10) is: 9.0E+04 1.0E+05\n"
        "Maximm changes as returned by SOLVEBA_V13 is 4.0E-01\n"
        "Current great iteration count is 11\n"
        "Luminosity of star (iteration 11) is: 9.5E+04 1.0E+05\n"
        "Maximm changes as returned by SOLVEBA_V13 is 2.0E-01\n",
        encoding="utf-8",
    )
    app = create_app(basepath=str(tmp_path), read_write_enabled=True, secret_key="test")
    app.testing = True

    page = app.test_client().get("/model-actions/main-computation/model_a")

    assert page.status_code == 200
    assert b"Convergence overview" in page.data
    assert b"Latest solver maximum change" in page.data
    assert b"Latest luminosity difference" in page.data
    assert b'id="model-convergence-plots"' in page.data
    assert b"model_convergence.js" in page.data


def test_main_computation_requires_promoted_structure_when_lte_workspace_exists(
    tmp_path: Path,
) -> None:
    model = _write_model(tmp_path)
    (model / "lte").mkdir()
    blocked = inspect_main_model_workflow(str(tmp_path), model_relpath="model_a")
    assert blocked["ready"] is False
    assert blocked["lte_handoff_required"] is True
    assert blocked["missing"][-2:] == ["RVSIG_COL", "ROSSELAND_LTE_TAB"]

    (model / "RVSIG_COL").write_text(
        "2 ! Number of depth points\n"
        "2.0 3.0 4.0 5.0 1\n"
        "1.0 2.0 3.0 4.0 2\n",
        encoding="utf-8",
    )
    (model / "ROSSELAND_LTE_TAB").write_text("opacity\n", encoding="utf-8")
    assert inspect_main_model_workflow(str(tmp_path), model_relpath="model_a")["ready"] is True


def test_status_view_walks_host_processes_once(tmp_path, monkeypatch):
    _write_model(tmp_path)
    from cmfgen_viewer.model import process_monitor
    walks = []
    monkeypatch.setattr(process_monitor.psutil, "process_iter", lambda *a, **k: walks.append(1) or iter(()))
    inspect_main_model_workflow(str(tmp_path), model_relpath="model_a")
    assert len(walks) == 1
