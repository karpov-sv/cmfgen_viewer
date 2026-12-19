import os

import pytest

from cmfgen_viewer.runner.native_diagnostics import analyze_main_diagnostics
from cmfgen_viewer.runner.run_diagnostics import diagnose_main_run


OPTICAL = (
    "This model does not extend sufficiently deeply to guarantee the accuracy of\n"
    " the inner boundary condition. You need to adjust you model so that the\n"
    " minimum optical depth is 50, and preferably 100\n"
)
FLUX = (
    "You have poor flux accuracy in the inner region of the model\n"
    "You should restart you model changing the input options or input files\n"
    "Some normalized luminosities are out by a factor of 2\n"
    "You should check OBSFLUX\n"
)


@pytest.mark.parametrize("text,code", [(OPTICAL, "inner_optical_depth"), (FLUX, "inner_flux_accuracy")])
def test_known_stops_explain_zero_exit_and_recovery(tmp_path, text, code):
    (tmp_path / "VADAT").write_text("F [IT_ON_T]\n")
    findings = analyze_main_diagnostics(tmp_path, {"OUTGEN": text, "process.log": text})
    assert len(findings) == 1
    finding = findings[0]
    assert finding["code"] == code and finding["severity"] == "error"
    assert "exit code 0" in finding["message"]
    assert "native default" in finding["message"]
    assert finding["evidence"] and finding["suggestions"]
    assert finding["links"] == ["VADAT"]
    if code == "inner_flux_accuracy":
        assert any("IT_ON_T=T" in hint for hint in finding["suggestions"])


@pytest.mark.parametrize("controls,completed", [
    ("F [STOP_IF_MW]\n", False), ("T [STOP_IF_MW]\n", True),
    ("T [STOP_IF_MW]\nF [STOP_IF_MW]\n", False),
])
def test_disabled_ambiguous_or_completed_safeguards_are_warnings(tmp_path, controls, completed):
    (tmp_path / "VADAT").write_text(controls)
    assert analyze_main_diagnostics(tmp_path, {"OUTGEN": FLUX}, completed=completed)[0]["severity"] == "warning"


def test_ordinary_warnings_and_25_percent_warning_do_not_become_stops(tmp_path):
    assert analyze_main_diagnostics(tmp_path, {"OUTGEN": "Warning - core radius not identical in REGRIDWSC\nError opening POINT1 in SCR_READ\n"}) == []
    findings = analyze_main_diagnostics(tmp_path, {"OUTGEN": "You have poor flux accuracy in the inner region of the model\nSome normalized luminosities are out by 25%\n"})
    assert len(findings) == 1 and findings[0]["severity"] == "warning"
    assert "does not stop" in findings[0]["message"]


def test_optical_depth_uses_current_meanopac_and_ignores_stale_table(tmp_path):
    (tmp_path / "OUTGEN").write_text(OPTICAL)
    meanopac = tmp_path / "MEANOPAC"
    meanopac.write_text("R I Tau(Ross)\n1 1 3.749D0 " + "0 " * 12 + "\n")
    finding = analyze_main_diagnostics(tmp_path, {"OUTGEN": OPTICAL})[0]
    assert "3.749" in finding["message"] and "MEANOPAC" in finding["links"]
    os.utime(meanopac, (1, 1))
    assert "3.749" not in analyze_main_diagnostics(tmp_path, {"OUTGEN": OPTICAL})[0]["message"]


def test_web_classifies_native_stop_instead_of_generic_missing_outputs(tmp_path):
    (tmp_path / "VADAT").write_text("T [IT_ON_T]\n")
    (tmp_path / "OUTGEN").write_text(FLUX + "\n" + "Later bookkeeping\n" * 30)
    result = diagnose_main_run(tmp_path)
    assert result["status"] == "failed"
    assert result["findings"][0]["code"] == "inner_flux_accuracy"
    assert "luminosity" in result["summary"]
    assert any("current value: T" in suggestion for suggestion in result["findings"][0]["suggestions"])
    assert diagnose_main_run(tmp_path, active=True)["status"] == "running"


def test_web_does_not_use_older_wrapper_failure_or_completed_warning(tmp_path):
    log = tmp_path / "batch.log"
    log.write_text(FLUX)
    os.utime(log, (1, 1))
    (tmp_path / "OUTGEN").write_text("new successful invocation\n")
    (tmp_path / "MOD_SUM").write_text("Model Finalized on: today\n")
    (tmp_path / "RVTJ").write_text("current vectors\n")
    assert diagnose_main_run(tmp_path)["status"] == "succeeded"
    assert diagnose_main_run(tmp_path)["findings"] == []
    (tmp_path / "OUTGEN").write_text(FLUX)
    (tmp_path / "MOD_SUM").write_text("Model Finalized on: today\n")
    (tmp_path / "RVTJ").write_text("current vectors\n")
    result = diagnose_main_run(tmp_path)
    assert result["status"] == "succeeded" and result["findings"][0]["severity"] == "warning"


def test_appended_native_logs_only_diagnose_latest_invocation(tmp_path):
    text = "Model started on: yesterday\n" + FLUX + "Fortran runtime error: old failure\n"
    text += "Model started on: today\nNo current failure\n"
    (tmp_path / "OUTGEN").write_text(text)
    assert analyze_main_diagnostics(tmp_path, {"OUTGEN": text}) == []
    result = diagnose_main_run(tmp_path)
    assert result["status"] == "incomplete" and not result["findings"]


@pytest.mark.parametrize("line", [
    " The value of DTDR is :                       NaN",
    " Luminosity of star (d=1,ND)(iteration 120) is: NaN NaN",
    " Tau(Nu= 1.3160E+01) at outer boundary is:       Infinity",
    " CHI(1)=                       -Inf",
    " CHI(INDX)=                       NaN          10",
])
@pytest.mark.parametrize("completed", [False, True])
def test_nonfinite_state_is_an_error_even_with_completion(tmp_path, line, completed):
    findings = analyze_main_diagnostics(tmp_path, {"OUTGEN": line}, completed=completed)
    assert len(findings) == 1
    assert findings[0]["code"] == "nonfinite_model_state"
    assert findings[0]["severity"] == "error"
    assert findings[0]["evidence"] == line.strip()


def test_nonfinite_detection_ignores_old_invocations_and_incidental_tokens(tmp_path):
    text = "Model started on: yesterday\nThe value of DTDR is : NaN\n"
    text += "Model started on: today\nThe value of DTDR is : 1.0D-6\n"
    text += "Reading NaN_input.dat; uncomputed radiation fields can contain NaN\n"
    assert analyze_main_diagnostics(tmp_path, {"OUTGEN": text}, completed=True) == []


FALLBACK = (
    " ****************************************\n"
    " ******WARNING in CMFGEN*****************\n"
    " Solution method inconsistent with NUM_BNDS\n"
    " METH_SOL=TRIDIANUM_BNDS=           1\n"
    " Using diagnoal solution\n"
)
FLUX_25 = " Some normalized luminosities are out by 25%\n You should check OBSFLUX\n"


@pytest.mark.parametrize(("current", "advice"), [("1", "use 3 [NUM_BNDS]"), ("3", "now sets NUM_BNDS=3")])
def test_diagonal_solution_fallback_is_reported_with_the_logged_band_count(tmp_path, current, advice):
    (tmp_path / "VADAT").write_text("TRIDIAG [SOL_METH]\nT [IT_ON_T]\n")
    (tmp_path / "MODEL_SPEC").write_text(f"{current} [NUM_BNDS]\n")
    findings = analyze_main_diagnostics(tmp_path, {"OUTGEN": FALLBACK + FLUX_25}, completed=True)
    fallback = next(f for f in findings if f["code"] == "diagonal_solution_fallback")
    assert fallback["severity"] == "warning"
    assert fallback["controls"] == {"SOL_METH": "TRIDIA", "NUM_BNDS": "1"}
    assert "Using diagnoal solution" in fallback["evidence"]
    flux = next(f for f in findings if f["code"] == "inner_flux_accuracy_warning")
    assert advice in flux["suggestions"][1]


def test_flux_advice_omits_band_count_without_a_fallback(tmp_path):
    (tmp_path / "VADAT").write_text("T [IT_ON_T]\n")
    findings = analyze_main_diagnostics(tmp_path, {"OUTGEN": FLUX_25}, completed=True)
    assert [f["code"] for f in findings] == ["inner_flux_accuracy_warning"]
    assert not any("NUM_BNDS" in s for s in findings[0]["suggestions"])
