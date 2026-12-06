"""BEADWatch: early-warning dashboard for BEAD broadband deployment projects (prototype).

Run locally:  streamlit run app.py
"""

from __future__ import annotations

import json
from pathlib import Path

import pandas as pd
import plotly.express as px
import plotly.graph_objects as go
import streamlit as st

import risk_model as rm

ROOT = Path(__file__).parent
BAND_COLORS = {"Red": "#C62828", "Yellow": "#E0A100", "Green": "#2E7D32"}
COUNTIES_GEOJSON = "https://raw.githubusercontent.com/plotly/datasets/master/geojson-counties-fips.json"

st.set_page_config(page_title="BEADWatch (prototype)", layout="wide")


# ---------------------------------------------------------------- data

@st.cache_data
def load():
    cfg = rm.load_config(ROOT / "config.yaml")
    data = rm.load_data(ROOT / "data")
    scores = rm.score_all(data, cfg)
    source = json.loads((ROOT / "data" / "source.json").read_text())
    return cfg, data, scores, source


cfg, data, scores, source = load()
AS_OF = pd.Timestamp(cfg["as_of_date"])


def banner():
    """Shown at the top of every page. Do not remove it for screenshots."""
    if source.get("fixture"):
        st.error("TEST FIXTURE DATA: sample rows, not BEAD filings. Do not use this build for any exhibit.")
    st.warning("Prototype. Project list from public BEAD filings; progress, cost and checkpoint data are "
               "simulated for demonstration.")
    st.caption(f"{cfg['as_of_label']}: {AS_OF:%B %d, %Y} (a future date, so projects are shown mid-construction; "
               "see About). Providers are shown as aliases and project IDs are dummy IDs. "
               "Scores describe simulated data and say nothing about any real company.")


NOTICE = ("Prototype with simulated progress, cost and checkpoint data. Project list from public BEAD "
          "filings; providers and project IDs replaced. Not an official report.")


def money(x: float) -> str:
    return f"${x / 1e9:.2f}B" if x >= 1e9 else f"${x / 1e6:.1f}M"


def whole(df: pd.DataFrame, cols=("score", "score_30", "score_60")) -> pd.DataFrame:
    """Scores as whole numbers for display."""
    out = df.copy()
    for c in cols:
        if c in out:
            out[c] = out[c].round(0).astype(int)
    return out


def color_band(v):
    return f"background-color: {BAND_COLORS.get(v, '')}; color: white; font-weight: 600" if v in BAND_COLORS else ""


GRACE_DAYS = 14  # finishing within two weeks of plan counts as on time


def milestone_status(row) -> str:
    if pd.notna(row.actual_date):
        late = (row.actual_date - row.planned_date).days
        return f"Done, {late} days late" if late > GRACE_DAYS else "Done on time"
    if row.planned_date < AS_OF:
        return f"Overdue by {(AS_OF - row.planned_date).days} days"
    return "Upcoming"


# ---------------------------------------------------------------- pages

def page_overview():
    banner()
    st.title("Overview")
    counts = scores["band"].value_counts()
    c = st.columns(5)
    c[0].metric("Projects", len(scores))
    c[1].metric("BEAD funding in these projects", money(scores["award_amount"].sum()))
    c[2].metric("Red", int(counts.get("Red", 0)))
    c[3].metric("Yellow", int(counts.get("Yellow", 0)))
    c[4].metric("Green", int(counts.get("Green", 0)))

    left, right = st.columns([3, 2])
    with left:
        st.subheader("Risk by state")
        by_state = scores.groupby(["state", "band"]).size().reset_index(name="projects")
        fig = px.bar(by_state, x="state", y="projects", color="band", color_discrete_map=BAND_COLORS,
                     category_orders={"band": ["Red", "Yellow", "Green"]})
        fig.update_layout(height=340, margin=dict(l=0, r=0, t=10, b=0), legend_title_text="")
        st.plotly_chart(fig, width="stretch")
    with right:
        st.subheader("State allocations")
        alloc = pd.DataFrame({"State": list(cfg["allocations"]),
                              "BEAD allocation": [money(v) for v in cfg["allocations"].values()]})
        awarded = scores.groupby("state")["award_amount"].sum()
        alloc["In these projects"] = alloc["State"].map(lambda s: money(awarded.get(s, 0)))
        st.dataframe(alloc, hide_index=True, width="stretch")
        st.caption("Allocations: NTIA BEAD allocation table (June 2023). Project funding: state final-proposal files.")

    st.subheader("Early warnings: projects getting worse in the next 60 days")
    st.caption(f"Color worsens within 60 days, or score rises 15+ points, on a straight-line trend of the last "
               f"{cfg['forecast']['min_months']} to {cfg['forecast']['max_months']} months of SPI and CPI.")
    warn = scores[scores["worsening"]][["project_id", "state", "provider", "score", "band",
                                        "score_30", "score_60", "band_60", "drivers"]]
    if warn.empty:
        st.info("No project is forecast to worsen.")
    else:
        st.dataframe(whole(warn).style.map(color_band, subset=["band", "band_60"]), hide_index=True,
                     width="stretch",
                     column_config={"project_id": "Project", "state": "State", "provider": "Provider",
                                    "score": "Score now", "band": "Now",
                                    "score_30": "Score in 30 days", "score_60": "Score in 60 days",
                                    "band_60": "In 60 days", "drivers": "Main drivers"})


def page_risk_table():
    banner()
    st.title("Risk table")
    f1, f2, f3 = st.columns(3)
    states = f1.multiselect("State", sorted(scores["state"].unique()), default=sorted(scores["state"].unique()))
    techs = f2.multiselect("Technology", sorted(scores["technology"].unique()),
                           default=sorted(scores["technology"].unique()))
    bands = f3.multiselect("Color", ["Red", "Yellow", "Green"], default=["Red", "Yellow", "Green"])
    view = scores[scores["state"].isin(states) & scores["technology"].isin(techs) & scores["band"].isin(bands)]
    cols = ["project_id", "state", "provider", "technology", "phase", "score", "band", "drivers",
            "score_30", "score_60", "band_60"]
    st.dataframe(
        whole(view[cols]).style.map(color_band, subset=["band", "band_60"]),
        hide_index=True, width="stretch", height=560,
        column_config={
            "project_id": "Project", "state": "State", "provider": "Provider", "technology": "Technology",
            "phase": "Phase",
            "score": st.column_config.ProgressColumn("Score (0-100)", min_value=0, max_value=100, format="%.0f"),
            "band": "Color", "drivers": st.column_config.TextColumn("Why", width="large"),
            "score_30": "30-day", "score_60": "60-day", "band_60": "60-day color"})
    w = cfg["weights"]
    st.caption(f"Score = {w['schedule']:.2f} x schedule + {w['cost']:.2f} x cost + {w['milestones']:.2f} x "
               f"milestones + {w['security']:.2f} x security. Red at {cfg['bands']['red']}+, yellow at "
               f"{cfg['bands']['yellow']}+. Each factor is scaled 0 to 100; see the About page.")


def page_project():
    banner()
    st.title("Project detail")
    pid = st.selectbox("Project", scores["project_id"],
                       format_func=lambda p: f"{p}  ({scores.set_index('project_id').loc[p, 'band']}, "
                                             f"{scores.set_index('project_id').loc[p, 'score']:.0f})")
    s = scores.set_index("project_id").loc[pid]
    proj = data.projects.set_index("project_id").loc[pid]

    c = st.columns(4)
    c[0].metric("Risk score", f"{s.score:.0f}", help="0 = on plan, 100 = worst")
    c[1].metric("Color", s.band)
    c[2].metric("60-day outlook", f"{s.score_60:.0f}", delta=f"{s.score_60 - s.score:+.0f}", delta_color="inverse")
    c[3].metric("Award", money(proj.award_amount))
    st.markdown(f"**{proj.provider_alias}** · {proj.technology} · {proj.state} · {s.phase} · "
                f"planned {proj.start_date} to {proj.planned_completion}")
    if s.drivers:
        st.markdown("**Why:** " + s.drivers)

    left, right = st.columns([3, 2])
    with left:
        prog = data.progress[data.progress["project_id"] == pid]
        fig = go.Figure()
        fig.add_scatter(x=prog["month"], y=prog["planned_pct"], name="Planned % built",
                        line=dict(color="#888", dash="dash"))
        fig.add_scatter(x=prog["month"], y=prog["actual_pct"], name="Actual % built", line=dict(color="#1565C0", width=3))
        fig.add_scatter(x=prog["month"], y=prog["spent_pct"], name="% of award spent", line=dict(color="#C62828"))
        fig.add_vline(x=AS_OF, line_dash="dot", line_color="#555")
        fig.update_layout(height=360, margin=dict(l=0, r=0, t=30, b=0), yaxis_title="Percent",
                          title="Progress and spending (simulated)", legend=dict(orientation="h", y=-0.15))
        st.plotly_chart(fig, width="stretch")
    with right:
        w = cfg["weights"]
        contrib = pd.DataFrame({"factor": ["Schedule", "Cost", "Milestones", "Security"],
                                "points": [s.schedule * w["schedule"], s.cost * w["cost"],
                                           s.milestones * w["milestones"], s.security * w["security"]]})
        fig = px.bar(contrib, x="points", y="factor", orientation="h", title="Points each factor adds to the score",
                     color_discrete_sequence=["#455A64"])
        fig.update_layout(height=360, margin=dict(l=0, r=0, t=30, b=0), xaxis_title="Points", yaxis_title="",
                          yaxis=dict(autorange="reversed"))
        st.plotly_chart(fig, width="stretch")

    left, right = st.columns(2)
    with left:
        st.subheader("BEAD milestones")
        ms = data.milestones[data.milestones["project_id"] == pid].copy()
        ms["status"] = ms.apply(milestone_status, axis=1)
        ms["planned_date"] = ms["planned_date"].dt.date
        ms["actual_date"] = ms["actual_date"].dt.date
        st.dataframe(ms[["milestone", "planned_date", "actual_date", "status"]], hide_index=True,
                     width="stretch")
    with right:
        st.subheader("Security checkpoints (NIST SP 800-53 families)")
        sec = data.security[data.security["project_id"] == pid].copy()
        planned = dict(zip(ms["milestone"], pd.to_datetime(ms["planned_date"])))
        sec["status"] = [("Done" if d else ("Open, due" if planned.get(p, pd.Timestamp.max) <= AS_OF else "Not due yet"))
                         for d, p in zip(sec["done"], sec["due_phase"])]
        st.dataframe(sec[["control_family", "item", "due_phase", "status"]], hide_index=True,
                     width="stretch",
                     column_config={"control_family": "Family", "due_phase": "Due by"})


def page_map():
    banner()
    st.title("Map")
    merged = scores.merge(data.projects[["project_id", "county_fips"]], on="project_id")
    table = None
    if merged["county_fips"].notna().any():
        by = merged.dropna(subset=["county_fips"]).groupby("county_fips").agg(
            worst=("score", "max"), projects=("project_id", "count")).reset_index()
        fig = px.choropleth(by, geojson=COUNTIES_GEOJSON, locations="county_fips", color="worst",
                            color_continuous_scale=["#2E7D32", "#E0A100", "#C62828"], range_color=(0, 100),
                            scope="usa", hover_data=["projects"], labels={"worst": "Highest score"})
        fig.update_geos(fitbounds="locations", visible=False)
        st.caption("Each county is colored by the highest project risk score in it.")
    else:
        by = merged.groupby("state").agg(
            projects=("project_id", "count"),
            red=("band", lambda b: int((b == "Red").sum())),
            yellow=("band", lambda b: int((b == "Yellow").sum())),
            worst=("score", "max")).reset_index()
        by["at_risk_pct"] = (100 * (by["red"] + by["yellow"]) / by["projects"]).round(0)
        by["worst"] = by["worst"].round(0).astype(int)
        fig = px.choropleth(by, locations="state", locationmode="USA-states", color="at_risk_pct", scope="usa",
                            color_continuous_scale=["#2E7D32", "#E0A100", "#C62828"], range_color=(0, 50),
                            hover_data={"state": True, "at_risk_pct": True, "red": True, "yellow": True,
                                        "projects": True, "worst": True},
                            labels={"at_risk_pct": "% red or yellow", "red": "Red projects",
                                    "yellow": "Yellow projects", "projects": "Projects",
                                    "worst": "Highest score"})
        st.caption("Each state is colored by the share of its projects that are red or yellow, so one "
                   "struggling project is not hidden by many healthy ones. Hover for counts and the highest "
                   "score. State level only: the public project files do not give a county for each project.")
        table = by.rename(columns={"state": "State", "projects": "Projects", "red": "Red", "yellow": "Yellow",
                                   "at_risk_pct": "% red or yellow", "worst": "Highest score"})
    fig.update_layout(height=520, margin=dict(l=0, r=0, t=0, b=0))
    st.plotly_chart(fig, width="stretch")
    if table is not None:
        st.dataframe(table, hide_index=True, width="stretch")


def page_summary():
    banner()
    st.title("Milestone status summary (unofficial)")
    st.caption("A working summary for internal review. It is not an NTIA reporting format and is not endorsed "
               "by any agency.")
    state = st.selectbox("State", ["All"] + sorted(scores["state"].unique()))
    ms = data.milestones.merge(data.projects[["project_id", "state", "provider_alias"]], on="project_id")
    if state != "All":
        ms = ms[ms["state"] == state]
    ms["status"] = ms.apply(milestone_status, axis=1)
    ms["group"] = ms["status"].str.extract(r"^(Done on time|Done|Overdue|Upcoming)")[0].replace("Done", "Done late")
    pivot = ms.pivot_table(index="milestone", columns="group", values="project_id", aggfunc="count", fill_value=0)
    pivot = pivot.reindex([m for m in data.milestones["milestone"].unique() if m in pivot.index])
    pivot = pivot.reindex(columns=[c for c in ["Done on time", "Done late", "Overdue", "Upcoming"] if c in pivot.columns])
    st.dataframe(pivot, width="stretch")
    st.caption(f"Done within {GRACE_DAYS} days of the planned date counts as on time.")

    out = ms[["project_id", "state", "provider_alias", "milestone", "planned_date", "actual_date", "status"]].copy()
    for col in ["planned_date", "actual_date"]:
        out[col] = out[col].dt.strftime("%Y-%m-%d")
    out = whole(out.merge(scores[["project_id", "score", "band"]], on="project_id"))
    st.download_button("Download milestone status summary (CSV)", out.to_csv(index=False).encode(),
                       file_name=f"beadwatch_milestone_summary_{AS_OF:%Y%m%d}.csv", mime="text/csv")
    st.dataframe(out, hide_index=True, width="stretch", height=420,
                 column_config={"project_id": "Project", "state": "State", "provider_alias": "Provider",
                                "milestone": "Milestone", "planned_date": "Planned", "actual_date": "Actual",
                                "status": "Status", "score": "Risk score", "band": "Color"})


def page_about():
    banner()
    st.title("About BEADWatch")
    w, b = cfg["weights"], cfg["bands"]
    st.markdown(f"""
BEADWatch is an open-source prototype of a monthly early-warning dashboard for Broadband Equity,
Access, and Deployment (BEAD) projects. It shows which projects are drifting toward a cost overrun,
a late milestone or an unfinished security checkpoint, and why. It has **not yet been piloted** by any
state broadband office or subgrantee.

**What is real**
- The project list: state, BEAD funding and period of performance, from each state's public
  final-proposal file (`fp_deployment_projects.csv`). Files used: {", ".join(source["project_files"])}.
- BEAD allocations by state, from NTIA.

**What is simulated**
- Monthly progress and spending, milestone completion dates and security checkpoint status. Nobody publishes
  these for BEAD projects. They are generated by `generate_sim.py` with a fixed random seed ({source["seed"]}).
- The scenario date ({AS_OF:%B %d, %Y}). A future date is used because construction only began after
  final-proposal approvals in 2026.
- Subgrantees are replaced with shuffled aliases, and project IDs with dummy IDs (for example CA-P014).
  No score here describes any real company.

**Why the date is March 31, 2029.** BEAD construction only began after the final proposals were approved
in 2025 and 2026, so at today's date almost nothing is built and every project would look green. The
scenario date is set about halfway through the four-year build period, so the dashboard shows projects
mid-construction, which is when early warnings matter. It is fixed so the app shows the same result
every time it is opened.

**How the score works** (explainable risk score with a trend forecast, v0.1)

| Factor | Calculation | Weight |
|---|---|---|
| Schedule | SPI = built % / planned %; risk = (1 - SPI) x 200, limited to 0-100 | {w['schedule']} |
| Cost | CPI = built % / spent %; risk = (1 - CPI) x 200, limited to 0-100 | {w['cost']} |
| Milestones | 25 points per BEAD milestone past its planned date and not done, max 100 | {w['milestones']} |
| Security | % of security items due so far that are not done | {w['security']} |

Below {cfg['min_pct_for_ratio']}% planned or spent, schedule and cost risk are set to 0 because the ratios are not
meaningful. Red at {b['red']}+, yellow at {b['yellow']}+, green below. The 30- and 60-day outlook fits a straight
line to the last {cfg['forecast']['min_months']} to {cfg['forecast']['max_months']} months of SPI and CPI and rescores.

**Known limits**
- Weights and thresholds are set by judgment, not calibrated on real outcomes.
- The cost factor penalizes buying materials early, which can be legitimate for fiber and BABA-compliant equipment.
- The forecast holds security status at today's value and assumes milestones not yet due will be on time.

**Next steps:** a pilot with a state broadband office or subgrantee using real monthly data; calibration of
weights and thresholds on that data; machine-learning forecasting once enough real history exists.

Security checkpoints are mapped to NIST SP 800-53 control families (SR, AC, AU, CM, PS). BEADWatch is not
affiliated with or endorsed by NTIA, NIST or any other organization. MIT license.

Built by Emmanuel R. Agumagu, December 2026.
""")


pg = st.navigation([
    st.Page(page_overview, title="Overview", default=True),
    st.Page(page_risk_table, title="Risk table", url_path="risk-table"),
    st.Page(page_project, title="Project detail", url_path="project"),
    st.Page(page_map, title="Map", url_path="map"),
    st.Page(page_summary, title="Milestone status summary", url_path="summary"),
    st.Page(page_about, title="About", url_path="about"),
])
st.sidebar.warning(NOTICE)
pg.run()
st.divider()
st.caption(NOTICE)
