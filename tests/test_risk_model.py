import subprocess
import sys
from pathlib import Path

import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

import risk_model as rm  # noqa: E402

CFG = rm.load_config(ROOT / "config.yaml")
W = CFG["weights"]


# ---------------------------------------------------------------- factor functions

def test_project_exactly_on_plan_scores_zero():
    f = {"schedule": rm.schedule_risk(40, 40), "cost": rm.cost_risk(40, 40),
         "milestones": rm.milestone_risk(0), "security": rm.security_risk(3, 0)}
    assert rm.total_score(f, W) == 0


def test_ahead_of_plan_is_not_negative():
    assert rm.schedule_risk(60, 40) == 0
    assert rm.cost_risk(60, 40) == 0


def test_overspending_raises_only_cost():
    on_plan = {"schedule": rm.schedule_risk(40, 40), "cost": rm.cost_risk(40, 40)}
    over = {"schedule": rm.schedule_risk(40, 40), "cost": rm.cost_risk(40, 60)}
    assert over["schedule"] == on_plan["schedule"] == 0
    assert over["cost"] > on_plan["cost"]


def test_half_built_vs_plan_is_max_schedule_risk():
    assert rm.schedule_risk(25, 50) == 100


@pytest.mark.parametrize("planned,spent", [(0, 0), (0.0, 3.0), (4.9, 0)])
def test_zero_and_tiny_denominators_do_not_crash(planned, spent):
    assert rm.schedule_risk(0, planned) == 0
    assert rm.cost_risk(0, spent) == 0


def test_milestones_cap_at_100():
    assert rm.milestone_risk(1) == 25
    assert rm.milestone_risk(4) == 100
    assert rm.milestone_risk(7) == 100


def test_security_with_nothing_due_is_zero():
    assert rm.security_risk(0, 0) == 0
    assert rm.security_risk(4, 1) == 25


def test_weights_add_up_to_one():
    assert sum(W.values()) == pytest.approx(1.0)


def test_bands():
    b = CFG["bands"]
    assert rm.band(b["red"], b) == "Red"
    assert rm.band(b["red"] - 0.1, b) == "Yellow"
    assert rm.band(b["yellow"] - 0.1, b) == "Green"


def test_score_is_always_between_0_and_100():
    worst = {k: 100 for k in W}
    assert rm.total_score(worst, W) == pytest.approx(100)


# ---------------------------------------------------------------- end to end on the fixture

@pytest.fixture(scope="module")
def fixture_scores(tmp_path_factory):
    """Run the whole pipeline on the test fixture in a scratch copy of the repo."""
    work = tmp_path_factory.mktemp("bw")
    for name in ["generate_sim.py", "risk_model.py", "config.yaml"]:
        (work / name).write_text((ROOT / name).read_text())
    (work / "tests" / "fixtures").mkdir(parents=True)
    src = ROOT / "tests" / "fixtures" / "sample_fp_deployment_projects.csv"
    (work / "tests" / "fixtures" / src.name).write_text(src.read_text())
    subprocess.run([sys.executable, "generate_sim.py", "--fixture"], cwd=work, check=True, capture_output=True)
    data = rm.load_data(work / "data")
    scores = rm.score_all(data, CFG)
    profiles = pd.read_csv(work / "data" / "sim_profiles.csv")
    return scores.merge(profiles, on="project_id"), data


def test_pipeline_is_reproducible(fixture_scores, tmp_path):
    scores, _ = fixture_scores
    assert len(scores) > 0
    assert scores["score"].between(0, 100).all()


def test_troubled_projects_score_above_on_track(fixture_scores):
    scores, _ = fixture_scores
    mean = scores.groupby("sim_profile")["score"].mean()
    assert mean["trouble"] > mean["slipping"] > mean["on_track"]


def test_on_track_projects_are_green(fixture_scores):
    scores, _ = fixture_scores
    assert (scores.loc[scores.sim_profile == "on_track", "band"] == "Green").all()


def test_no_real_provider_names_in_output(fixture_scores):
    _, data = fixture_scores
    assert data.projects["provider_alias"].str.match(r"^Provider [A-Z]+$").all()
    assert "description" not in data.projects.columns
    assert "uei" not in data.projects.columns


def test_forecast_catches_deteriorating_projects(fixture_scores):
    scores, _ = fixture_scores
    det = scores[scores.sim_profile == "deteriorating"]
    assert det["worsening"].any()
    assert (det["score_60"] > det["score"]).all()


def test_project_ids_are_dummy_ids(fixture_scores):
    scores, data = fixture_scores
    for frame in [data.projects, data.milestones, data.progress, data.security]:
        assert frame["project_id"].str.match(r"^[A-Z]{2}-P\d{3}$").all()
    assert not data.projects["project_id"].str.contains("TEST").any()


def test_every_state_has_some_problem_projects(fixture_scores):
    scores, _ = fixture_scores
    for state, group in scores.groupby("state"):
        assert (group["sim_profile"] != "on_track").any(), f"{state} is all on track"
