"""Probe plans: automatic convergence states their prerequisites, the runner refuses the rest."""

import pytest

from cmfgen_viewer.model.checkpoint_state import RESTART_FILES
from cmfgen_viewer.runner.auto import probes
from cmfgen_viewer.runner.auto.probes import history_refresh_baseline, probe_problem
from cmfgen_viewer.runner.run import run_plan
from test_runner import workspace  # noqa: F401  (fixture)

FIXED_STRUCTURE = "F [DO_HYDRO]\n"
HYDRO_GUARD = "T [DO_HYDRO]\nT [STOP_IF_MW]\n"
SEED_SCHEDULE = "1 [N_ITS]\n2 [STRT_ITS]\n0 [ITS_DONE]\n"


@pytest.fixture
def patched(tmp_path, monkeypatch):
    """A model directory and a runtime that reports the revision a probe needs."""
    revisions = {"supported": True}
    monkeypatch.setattr(probes, "repaired_runtime", lambda plan, **_: revisions["supported"])
    return tmp_path, revisions


def plan(iterations, *, mode="continuation", **flags):
    return {"passes": [{"overrides": {"NUM_ITS": iterations}}], "restart": {"mode": mode}, **flags}


def write(model, vadat, hydro_defaults=None):
    (model / "VADAT").write_text(vadat)
    if hydro_defaults is not None:
        (model / "HYDRO_DEFAULTS").write_text(hydro_defaults)


VALID = {
    "hydro": (HYDRO_GUARD, None, plan("1", hydro_recovery_probe=True)),
    "population_recovery": (FIXED_STRUCTURE, None, plan("3", population_recovery_probe=True)),
    "global_ng": (FIXED_STRUCTURE, None, plan("2", global_ng_probe=True)),
    "restart_history": (FIXED_STRUCTURE, None, plan("1", restart_history_probe=True)),
}
MESSAGES = {
    "hydro": "Invalid one-iteration hydro recovery probe",
    "population_recovery": "Invalid fixed-T Lambda population recovery probe",
    "global_ng": "Invalid ordinary full-solve global Ng probe",
    "restart_history": "Invalid output-only restart-history probe",
}


@pytest.mark.parametrize("probe", probes.PROBES)
def test_probe_with_its_prerequisites_is_accepted(patched, probe):
    model, _ = patched
    vadat, hydro_defaults, probe_plan = VALID[probe]
    write(model, vadat, hydro_defaults)
    assert probe_problem(model, probe_plan, "main", probe) is None


def test_hydro_seed_probe_needs_a_fresh_pop_start_and_a_seed_schedule(patched):
    model, _ = patched
    write(model, HYDRO_GUARD, SEED_SCHEDULE)
    seed = plan("1", mode="fresh", hydro_seed_probe=True, initialization={"method": "POP"})
    assert probe_problem(model, seed, "main", "hydro") is None
    assert probe_problem(model, {**seed, "initialization": {"method": "LTE"}}, "main", "hydro") == MESSAGES["hydro"]
    assert probe_problem(model, {**seed, "hydro_recovery_probe": True}, "main", "hydro") == MESSAGES["hydro"]
    write(model, HYDRO_GUARD, SEED_SCHEDULE.replace("0 [ITS_DONE]", "1 [ITS_DONE]"))
    assert probe_problem(model, seed, "main", "hydro") == MESSAGES["hydro"]


@pytest.mark.parametrize("probe", probes.PROBES)
@pytest.mark.parametrize("change", ["stage", "iterations", "fresh_restart", "two_passes"])
def test_probe_outside_its_single_continuation_pass_is_refused(patched, probe, change):
    model, _ = patched
    vadat, hydro_defaults, probe_plan = VALID[probe]
    write(model, vadat, hydro_defaults)
    stage = "test" if change == "stage" else "main"
    if change == "iterations":
        probe_plan = {**probe_plan, "passes": [{"overrides": {"NUM_ITS": "9"}}]}
    elif change == "fresh_restart":
        probe_plan = {**probe_plan, "restart": {"mode": "fresh"}}
    elif change == "two_passes":
        probe_plan = {**probe_plan, "passes": probe_plan["passes"] * 2}
    assert probe_problem(model, probe_plan, stage, probe) == MESSAGES[probe]


@pytest.mark.parametrize("probe", ["population_recovery", "global_ng", "restart_history"])
def test_fixed_structure_probes_need_fixed_structure_and_a_repaired_runtime(patched, probe):
    model, revisions = patched
    vadat, hydro_defaults, probe_plan = VALID[probe]
    write(model, vadat, hydro_defaults)
    revisions["supported"] = False
    assert probe_problem(model, probe_plan, "main", probe) == MESSAGES[probe]
    revisions["supported"] = True
    write(model, "T [DO_HYDRO]\n", "3 [N_ITS]\n0 [ITS_DONE]\n")
    assert probe_problem(model, probe_plan, "main", probe) == MESSAGES[probe]


def test_probes_refuse_conflicting_settings(patched):
    model, _ = patched
    write(model, "T [DO_HYDRO]\nF [STOP_IF_MW]\n")
    assert probe_problem(model, VALID["hydro"][2], "main", "hydro") == MESSAGES["hydro"]
    write(model, FIXED_STRUCTURE + "T [FIX_T]\n")
    assert probe_problem(model, VALID["global_ng"][2], "main", "global_ng") == MESSAGES["global_ng"]
    write(model, FIXED_STRUCTURE + "T [USE_J_REL]\n")
    assert probe_problem(model, VALID["restart_history"][2], "main", "restart_history") == MESSAGES["restart_history"]
    write(model, FIXED_STRUCTURE)
    combined = {**VALID["restart_history"][2], "global_ng_probe": True}
    assert probe_problem(model, combined, "main", "restart_history") == MESSAGES["restart_history"]
    combined = {**VALID["global_ng"][2], "population_recovery_probe": True}
    assert probe_problem(model, combined, "main", "global_ng") == MESSAGES["global_ng"]


def test_history_refresh_baseline_covers_the_restart_files(tmp_path):
    (tmp_path / RESTART_FILES[0]).write_text("checkpoint")
    baseline = history_refresh_baseline(tmp_path)
    assert set(baseline) == set(RESTART_FILES)
    assert baseline[RESTART_FILES[0]] is not None
    assert all(baseline[name] is None for name in RESTART_FILES[1:])


def test_runner_refuses_an_invalid_probe_before_any_native_pass(workspace):  # noqa: F811
    model, make_plan = workspace
    probe_plan = make_plan()
    probe_plan["population_recovery_probe"] = True  # Probes run only as main-stage passes.
    result = run_plan(probe_plan)
    assert result["status"] == "runner_error"
    assert MESSAGES["population_recovery"] in result["error"]
    assert all(record["status"] != "succeeded" for record in result["passes"])
    assert (model / "IN_ITS").read_text() == "2 [NUM_ITS]\n"
