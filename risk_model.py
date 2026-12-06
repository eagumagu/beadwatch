"""BEADWatch v0.1 risk model: an explainable 0-100 risk score with a straight-line trend forecast.

Each factor is scaled to 0-100, then weighted (weights in config.yaml):
    schedule   SPI = actual / planned        risk = clamp((1 - SPI) * 200)
    cost       CPI = actual / spent          risk = clamp((1 - CPI) * 200)
    milestones 25 points per BEAD milestone past its planned date and not done, max 100
    security   % of security items due so far that are not done
This is not machine learning. Calibrating weights and thresholds on real project
history is the next step, once a pilot provides that data.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).parent
CONSTRUCTION_THRESHOLDS = {"25% construction": 25, "50% construction": 50,
                           "75% construction": 75, "100% construction": 100}
FACTORS = ["schedule", "cost", "milestones", "security"]


# ---------------------------------------------------------------- the four factors

def clamp(x: float, lo: float = 0.0, hi: float = 100.0) -> float:
    return float(max(lo, min(hi, x)))


def schedule_risk(actual_pct: float, planned_pct: float, min_pct: float = 5) -> float:
    """0 when on or ahead of plan; 100 when built is half (or less) of what was planned."""
    if planned_pct is None or np.isnan(planned_pct) or planned_pct < min_pct:
        return 0.0
    return clamp((1 - actual_pct / planned_pct) * 200)


def cost_risk(actual_pct: float, spent_pct: float, min_pct: float = 5) -> float:
    """0 when spending matches what is built; rises as spending outruns construction."""
    if spent_pct is None or np.isnan(spent_pct) or spent_pct < min_pct:
        return 0.0
    return clamp((1 - actual_pct / spent_pct) * 200)


def milestone_risk(n_overdue: int) -> float:
    return float(min(25 * n_overdue, 100))


def security_risk(n_due: int, n_open: int) -> float:
    return 0.0 if n_due == 0 else 100.0 * n_open / n_due


def total_score(factors: dict, weights: dict) -> float:
    return float(sum(factors[k] * weights[k] for k in weights))


def band(score: float, bands: dict) -> str:
    if score >= bands["red"]:
        return "Red"
    if score >= bands["yellow"]:
        return "Yellow"
    return "Green"


# ---------------------------------------------------------------- loading

@dataclass
class Data:
    projects: pd.DataFrame
    milestones: pd.DataFrame
    progress: pd.DataFrame
    security: pd.DataFrame


def load_config(path: Path = ROOT / "config.yaml") -> dict:
    cfg = yaml.safe_load(Path(path).read_text())
    if abs(sum(cfg["weights"].values()) - 1.0) > 1e-9:
        raise ValueError("weights in config.yaml must add up to 1.0")
    return cfg


def load_data(folder: Path = ROOT / "data") -> Data:
    projects = pd.read_csv(folder / "projects.csv", dtype={"county_fips": str})
    milestones = pd.read_csv(folder / "milestones.csv", parse_dates=["planned_date", "actual_date"])
    progress = pd.read_csv(folder / "progress.csv", parse_dates=["month"])
    security = pd.read_csv(folder / "security.csv")
    return Data(projects, milestones, progress, security)


# ---------------------------------------------------------------- scoring one project

def _overdue(ms: pd.DataFrame, when: pd.Timestamp) -> list[str]:
    late = ms[(ms["planned_date"] < when) & (ms["actual_date"].isna() | (ms["actual_date"] > when))]
    return late["milestone"].tolist()


def _security_open(sec: pd.DataFrame, ms: pd.DataFrame, when: pd.Timestamp) -> tuple[int, list[str]]:
    due_dates = dict(zip(ms["milestone"], ms["planned_date"]))
    due = sec[sec["due_phase"].map(lambda m: due_dates.get(m, pd.Timestamp.max) <= when)]
    open_items = due[due["done"] == 0]["control_family"].tolist()
    return len(due), open_items


def _drivers(factors: dict, weights: dict, ctx: dict, top: int = 2) -> list[str]:
    text = {
        "schedule": f"Schedule: built {ctx['actual']:.0f}% vs {ctx['planned']:.0f}% planned",
        "cost": f"Cost: spent {ctx['spent']:.0f}%, built {ctx['actual']:.0f}%",
        "milestones": f"Milestones: {len(ctx['overdue'])} overdue ({', '.join(ctx['overdue'][:2])})",
        "security": f"Security: {len(ctx['sec_open'])} of {ctx['sec_due']} due checks open "
                    f"({', '.join(ctx['sec_open'])})",
    }
    ranked = sorted(FACTORS, key=lambda k: factors[k] * weights[k], reverse=True)
    return [text[k] for k in ranked if factors[k] * weights[k] >= 1][:top]


def _trend(months: pd.Series, ratio: pd.Series, target: pd.Timestamp, n_min: int, n_max: int) -> float:
    """Straight line through the last n_min..n_max monthly values of a ratio, read off at the target date.

    The trend is fitted to SPI and CPI rather than to raw percent complete, because the
    planned curve is S-shaped: a straight line through raw percentages would lag the plan
    and make every healthy project look late.
    """
    r = ratio.dropna()
    if len(r) < n_min:
        return float(r.iloc[-1]) if len(r) else 1.0
    r = r.iloc[-n_max:]
    m = months[r.index]
    x = (m - m.iloc[-1]).dt.days.values.astype(float)
    slope, intercept = np.polyfit(x, r.values, 1)
    return float(intercept + slope * (target - m.iloc[-1]).days)


def score_project(pid: str, data: Data, cfg: dict, when: pd.Timestamp, horizon_days: int = 0) -> dict:
    """Score one project as of `when`, or forecast `horizon_days` ahead of it."""
    w, min_pct = cfg["weights"], cfg["min_pct_for_ratio"]
    prog = data.progress[data.progress["project_id"] == pid].sort_values("month").reset_index(drop=True)
    ms = data.milestones[data.milestones["project_id"] == pid]
    sec = data.security[data.security["project_id"] == pid]

    hist = prog[(prog["month"] <= when) & prog["actual_pct"].notna()]
    if hist.empty:
        empty = dict.fromkeys(FACTORS, 0.0)
        return {**empty, "score": 0.0, "planned": 0.0, "actual": 0.0, "spent": 0.0,
                "overdue": [], "sec_due": 0, "sec_open": [], "drivers": [], "phase": "Not started"}

    last = hist.iloc[-1]
    target = when + pd.Timedelta(days=horizon_days)
    if horizon_days == 0:
        planned, actual, spent = last["planned_pct"], last["actual_pct"], last["spent_pct"]
        overdue = _overdue(ms, when)
        sec_due, sec_open = _security_open(sec, ms, when)
    else:
        fc = cfg["forecast"]
        x = prog["month"].map(pd.Timestamp.toordinal).values
        planned = float(np.interp(target.toordinal(), x, prog["planned_pct"].values))
        spi = (hist["actual_pct"] / hist["planned_pct"]).where(hist["planned_pct"] >= min_pct)
        cpi = (hist["actual_pct"] / hist["spent_pct"]).where(hist["spent_pct"] >= min_pct)
        spi_f = float(np.clip(_trend(hist["month"], spi, target, fc["min_months"], fc["max_months"]), 0, 1.2))
        cpi_f = float(np.clip(_trend(hist["month"], cpi, target, fc["min_months"], fc["max_months"]), 0.3, 1.2))
        actual = float(np.clip(planned * spi_f, last["actual_pct"], 100))  # built work does not go down
        spent = float(np.clip(actual / cpi_f, last["spent_pct"], 130))
        # Milestones: already overdue stay overdue; construction milestones follow the forecast;
        # milestones not yet due are assumed on time (no evidence either way).
        overdue = [m for m in _overdue(ms, when) if CONSTRUCTION_THRESHOLDS.get(m, 101) > actual]
        for _, r in ms.iterrows():
            thr = CONSTRUCTION_THRESHOLDS.get(r["milestone"])
            if thr and pd.isna(r["actual_date"]) and when <= r["planned_date"] < target and actual < thr:
                overdue.append(r["milestone"])
        sec_due, sec_open = _security_open(sec, ms, when)  # held at today's value

    factors = {
        "schedule": schedule_risk(actual, planned, min_pct),
        "cost": cost_risk(actual, spent, min_pct),
        "milestones": milestone_risk(len(overdue)),
        "security": security_risk(sec_due, len(sec_open)),
    }
    ctx = dict(planned=planned, actual=actual, spent=spent, overdue=overdue, sec_due=sec_due, sec_open=sec_open)
    activated = ms[(ms["milestone"] == "Service activation") & ms["actual_date"].notna()]
    phase = ("Complete" if not activated.empty else "Handover" if actual >= 100
             else "Construction" if actual > 0 else "Pre-construction")
    return {**factors, "score": total_score(factors, w), **ctx,
            "drivers": _drivers(factors, w, ctx), "phase": phase}


# ---------------------------------------------------------------- scoring everything

def score_all(data: Data, cfg: dict) -> pd.DataFrame:
    when = pd.Timestamp(cfg["as_of_date"])
    rows = []
    for p in data.projects.itertuples(index=False):
        now = score_project(p.project_id, data, cfg, when)
        d30 = score_project(p.project_id, data, cfg, when, 30)
        d60 = score_project(p.project_id, data, cfg, when, 60)
        rows.append({
            "project_id": p.project_id, "state": p.state, "provider": p.provider_alias,
            "technology": p.technology, "award_amount": p.award_amount, "phase": now["phase"],
            "planned_pct": now["planned"], "actual_pct": now["actual"], "spent_pct": now["spent"],
            **{f: round(now[f], 1) for f in FACTORS},
            "score": round(now["score"], 1), "band": band(now["score"], cfg["bands"]),
            "drivers": "; ".join(now["drivers"]),
            "overdue_milestones": ", ".join(now["overdue"]),
            "score_30": round(d30["score"], 1), "band_30": band(d30["score"], cfg["bands"]),
            "score_60": round(d60["score"], 1), "band_60": band(d60["score"], cfg["bands"]),
        })
    out = pd.DataFrame(rows)
    order = {"Green": 0, "Yellow": 1, "Red": 2}
    # Flag projects whose color worsens within 60 days, or whose score jumps 15+ points.
    out["worsening"] = (out["band_60"].map(order) > out["band"].map(order)) | (out["score_60"] - out["score"] >= 15)
    return out.sort_values("score", ascending=False).reset_index(drop=True)


if __name__ == "__main__":
    cfg = load_config()
    scores = score_all(load_data(), cfg)
    print(scores[["project_id", "provider", "score", "band", "score_60", "band_60", "drivers"]].head(15).to_string())
    print(scores["band"].value_counts().to_dict(), "worsening:", int(scores["worsening"].sum()))
