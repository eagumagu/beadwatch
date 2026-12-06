"""Build BEADWatch's four data files from real BEAD project lists plus simulated monitoring data.

Real:      the project list (state, project ID, subgrantee UEI, funding, dates) from each
           state's public final-proposal file fp_deployment_projects.csv.
Simulated: monthly progress and spending, milestone completion dates and security
           checkpoint status. Nobody publishes these for BEAD projects yet.

Privacy: provider names and real project IDs never leave this script. Subgrantees are
keyed by UEI and replaced with shuffled aliases (Provider A, B, C ...), and each project
gets a dummy ID such as TX-P014. The lookup from dummy ID back to the real project ID is
written to data/private/id_map.csv, which is not committed.

Usage:
    python generate_sim.py                      # uses raw_files in config.yaml
    python generate_sim.py --fixture            # uses the test fixture (never for exhibits)
"""

from __future__ import annotations

import argparse
import json
import re
import string
from pathlib import Path

import numpy as np
import pandas as pd
import yaml

ROOT = Path(__file__).parent
DATA = ROOT / "data"
FIXTURE = ROOT / "tests" / "fixtures" / "sample_fp_deployment_projects.csv"

# BEAD milestones. "frac" places admin milestones within the period of performance;
# construction milestones are placed where the planned curve crosses the threshold.
ADMIN_MILESTONES = [
    ("Subgrant agreement signed", 0.00),
    ("Environmental (NEPA) clearance", 0.08),
    ("BABA documentation", 0.12),
    ("Permits approved", 0.18),
]
CONSTRUCTION_MILESTONES = [("25% construction", 25), ("50% construction", 50),
                           ("75% construction", 75), ("100% construction", 100)]
ACTIVATION = "Service activation"
MILESTONE_ORDER = [m for m, _ in ADMIN_MILESTONES] + [m for m, _ in CONSTRUCTION_MILESTONES] + [ACTIVATION]

# Construction-phase security items mapped to NIST SP 800-53 control families.
SECURITY_ITEMS = [
    ("Pre-construction", "SR", "Vendor equipment supply-chain check", "Permits approved"),
    ("Construction", "AC", "Network access control configured", "50% construction"),
    ("Construction", "AU", "Logging enabled", "50% construction"),
    ("Construction", "CM", "Configuration baseline recorded", "75% construction"),
    ("Handover", "PS", "Contractor access removed at handover", ACTIVATION),
]

PROFILES = {
    #               schedule ratio at end, spend/progress ratio at end, admin delay days, security done prob
    "on_track":      dict(sched_end=(0.96, 1.04), cost_end=(0.97, 1.04), delay=(-15, 12), sec=0.95),
    "slipping":      dict(sched_end=(0.72, 0.84), cost_end=(1.10, 1.25), delay=(20, 90), sec=0.75),
    "trouble":       dict(sched_end=(0.45, 0.55), cost_end=(1.40, 1.60), delay=(90, 240), sec=0.35),
    "deteriorating": dict(sched_end=(0.98, 1.02), cost_end=(0.98, 1.02), delay=(-5, 15), sec=0.90),
}


# ---------------------------------------------------------------- reading real files

def _norm(name: str) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(name).strip().lower()).strip("_")


def pick_column(columns, wanted: str, overrides: dict) -> str | None:
    """Find a column by meaning, tolerant of small header differences between states."""
    if wanted in overrides:
        return _norm(overrides[wanted])
    cols = list(columns)
    rules = {
        "state": lambda c: c in ("state", "state_or_territory"),
        "project_id": lambda c: c == "project_id",
        "uei": lambda c: c == "uei" or c.endswith("_uei"),
        "description": lambda c: "description" in c,
        "project_type": lambda c: c == "project_type",
        "funding": lambda c: "bead" in c and ("fund" in c or "support" in c),
        "start": lambda c: "start" in c,
        "end": lambda c: re.search(r"(^|_)end(_|$)", c) is not None,
        "county_fips": lambda c: "county" in c and ("fips" in c or "geoid" in c),
    }
    for c in cols:
        if rules[wanted](c):
            return c
    return None


def _is_header(line: str) -> bool:
    """A header row has a project ID cell, a state or UEI cell, and several other columns."""
    cells = [_norm(c) for c in str(line).split(",") if str(c).strip() and str(c).lower() != "nan"]
    return "project_id" in cells and ("state" in cells or "uei" in cells) and len(cells) >= 4


def _find_header_row(lines: list[str], p: Path) -> int:
    """Index of the first line that holds the column headers."""
    for i, line in enumerate(lines):
        if _is_header(line):
            return i
    preview = "\n  ".join(str(x)[:120] for x in lines[:8])
    raise SystemExit(f"{p.name}: no header row with a project ID column in the first 30 lines. "
                     f"The file starts with:\n  {preview}")


def read_table(p: Path) -> pd.DataFrame:
    """Read a state CSV or Excel file, skipping any title lines above the header row."""
    if p.suffix.lower() in (".xlsx", ".xls"):
        # Workbooks often open on a contents or definitions sheet; use the first sheet
        # that has a project ID header within its first 30 rows.
        book = pd.ExcelFile(p)
        sheets = sorted(book.sheet_names, key=lambda s: "deploy" not in s.lower())  # likely sheet first
        for sheet in sheets:
            probe = book.parse(sheet, dtype=str, header=None, nrows=30).fillna("")
            lines = probe.astype(str).agg(",".join, axis=1).tolist()
            if any(_is_header(line) for line in lines):
                header_row = _find_header_row(lines, p)
                print(f"{p.name}: reading sheet '{sheet}' (header on row {header_row + 1}).")
                return book.parse(sheet, dtype=str, header=header_row)
        raise SystemExit(f"{p.name}: no sheet has a project ID column. Sheets are: {book.sheet_names}")
    head = p.read_bytes()[:20000].decode("utf-8", errors="replace")
    if "<html" in head.lower() or "<!doctype" in head.lower():
        raise SystemExit(f"{p.name} is a saved web page, not a data file. Download it again: "
                         f"right-click the link and choose 'Save link as'.")
    header_row = _find_header_row(head.splitlines()[:30], p)
    if header_row:
        print(f"{p.name}: skipped {header_row} title line(s) above the header row.")
    return pd.read_csv(p, dtype=str, skiprows=header_row, encoding_errors="replace")


def load_projects(paths: list[Path], overrides: dict) -> pd.DataFrame:
    frames = []
    for p in paths:
        raw = read_table(p)
        raw.columns = [_norm(c) for c in raw.columns]
        cols = {k: pick_column(raw.columns, k, overrides) for k in
                ["state", "project_id", "uei", "description", "project_type", "funding", "start", "end", "county_fips"]}
        for required in ["project_id", "funding"]:
            if cols[required] is None:
                raise SystemExit(f"{p}: no column found for '{required}'. Columns are: {list(raw.columns)}. "
                                 f"Add a mapping under 'columns:' in config.yaml.")
        if cols["state"]:
            state = raw[cols["state"]].str.strip().str.upper()
        else:
            # Some states leave the state column out; take it from the file name (TX_..., NE_...).
            m = re.match(r"^([A-Za-z]{2})_", p.name)
            if not m:
                raise SystemExit(f"{p.name}: no state column, and the file name does not start with a "
                                 f"two-letter state code (for example TX_fp_deployment_projects.xlsx).")
            state = pd.Series(m.group(1).upper(), index=raw.index)
            print(f"{p.name}: no state column; using '{m.group(1).upper()}' from the file name.")
        missing_dates = [k for k in ("start", "end") if cols[k] is None]
        if missing_dates:
            print(f"{p.name}: no period-of-performance {' or '.join(missing_dates)} date column; "
                  f"default dates will be used (see README).")
        df = pd.DataFrame({
            "state": state,
            "project_id": raw[cols["project_id"]].str.strip(),
            "uei": raw[cols["uei"]].str.strip() if cols["uei"] else raw[cols["project_id"]],
            "description": raw[cols["description"]].fillna("") if cols["description"] else "",
            "award_amount": pd.to_numeric(raw[cols["funding"]].str.replace(r"[$,]", "", regex=True), errors="coerce"),
            "start_date": pd.to_datetime(raw[cols["start"]], errors="coerce") if cols["start"] else pd.NaT,
            "planned_completion": pd.to_datetime(raw[cols["end"]], errors="coerce") if cols["end"] else pd.NaT,
            "county_fips": raw[cols["county_fips"]].str.zfill(5) if cols["county_fips"] else None,
        })
        frames.append(df)
        print(f"Loaded {len(df)} projects from {p.name}; columns used: { {k: v for k, v in cols.items() if v} }")
    out = pd.concat(frames, ignore_index=True)
    no_funding = out["award_amount"].isna() | (out["award_amount"] <= 0)
    if no_funding.any():
        print(f"Excluded {int(no_funding.sum())} project(s) with no BEAD funding listed.")
    out = out[~no_funding].drop_duplicates("project_id").reset_index(drop=True)
    return out


def guess_technology(description: str) -> str:
    d = description.lower()
    if any(k in d for k in ["kuiper", "starlink", "satellite", "leo", "spacex"]):
        return "LEO satellite"
    if any(k in d for k in ["wireless", "fwa", "licensed", "unlicensed"]):
        return "Fixed wireless"
    if any(k in d for k in ["fiber", "fibre", "ftth", "fttp"]):
        return "Fiber"
    if "cable" in d or "hfc" in d:
        return "Cable"
    return "Other / not stated"


TECH_CODES = {"50": "Fiber", "40": "Cable", "70": "Fixed wireless", "71": "Fixed wireless",
              "72": "Fixed wireless", "60": "LEO satellite", "61": "LEO satellite"}


def add_location_info(projects: pd.DataFrame, location_paths: list[Path]) -> pd.DataFrame:
    projects["technology"] = projects["description"].map(guess_technology)
    projects["locations"] = np.nan
    if not location_paths:
        return projects
    locs = pd.concat([pd.read_csv(p, dtype=str) for p in location_paths], ignore_index=True)
    locs.columns = [_norm(c) for c in locs.columns]
    tech_col = next((c for c in locs.columns if "technology" in c), None)
    counts = locs.groupby("project_id").size()
    projects["locations"] = projects["project_id"].map(counts)
    if tech_col:
        main = locs.groupby("project_id")[tech_col].agg(lambda s: s.mode().iat[0] if len(s.mode()) else None)
        mapped = projects["project_id"].map(main).map(lambda v: TECH_CODES.get(str(v).split(".")[0]))
        projects["technology"] = mapped.fillna(projects["technology"])
    return projects


def make_dummy_ids(projects: pd.DataFrame, rng: np.random.Generator) -> dict:
    """Real project ID -> dummy ID like TX-P014, numbered in a shuffled order within each state."""
    mapping = {}
    for state, group in projects.groupby("state", sort=True):
        ids = group["project_id"].tolist()
        rng.shuffle(ids)
        mapping.update({real: f"{state}-P{i + 1:03d}" for i, real in enumerate(ids)})
    return mapping


def make_aliases(ueis: pd.Series, rng: np.random.Generator) -> dict:
    unique = sorted(ueis.unique())
    rng.shuffle(unique)
    letters = list(string.ascii_uppercase)
    names = letters + [a + b for a in letters for b in letters]
    return {u: f"Provider {names[i]}" for i, u in enumerate(unique)}


# ---------------------------------------------------------------- simulation

def planned_curve(frac: np.ndarray) -> np.ndarray:
    """Planned % complete: nothing until 20% of the period (pre-construction), S-curve to 100% at 95%."""
    x = np.clip((frac - 0.20) / 0.75, 0, 1)
    k = 8.0
    logistic = lambda z: 1 / (1 + np.exp(-k * (z - 0.5)))
    return 100 * (logistic(x) - logistic(0)) / (logistic(1) - logistic(0))


def fill_dates(p: pd.DataFrame, rng: np.random.Generator) -> pd.DataFrame:
    """Use the filed period of performance; where a state left it blank, use a plausible default."""
    # Missing start dates: spread over April-September 2026, the six months after the last
    # final-proposal approvals in which subgrant agreements had to be signed.
    missing_start = p["start_date"].isna()
    offsets = pd.to_timedelta(rng.integers(0, 183, size=int(missing_start.sum())), unit="D")
    p.loc[missing_start, "start_date"] = pd.Timestamp("2026-04-01") + offsets
    years = p["technology"].map({"LEO satellite": 1.5, "Fixed wireless": 2.5}).fillna(4.0)
    missing_end = p["planned_completion"].isna() | (p["planned_completion"] <= p["start_date"] + pd.DateOffset(months=6))
    p.loc[missing_end, "planned_completion"] = [
        s + pd.DateOffset(months=int(y * 12)) for s, y in zip(p.loc[missing_end, "start_date"], years[missing_end])]
    return p


def assign_profiles(states: np.ndarray, planned_now: np.ndarray, is_sat: np.ndarray,
                    cfg: dict, rng: np.random.Generator) -> np.ndarray:
    """Give each project a simulated health profile, spread across states.

    Every state gets its share of slipping projects, and the troubled and deteriorating
    projects are shared out between states (largest state first), so no state looks
    uniformly healthy. Trouble is placed on projects that should be mid-build, where it
    shows clearly; satellite projects are never given trouble.
    """
    n = len(states)
    profiles = np.array(["on_track"] * n, dtype=object)
    started = planned_now >= 10
    mid_build = (planned_now >= 25) & (planned_now <= 85) & ~is_sat
    late_build = (planned_now >= 25) & (planned_now < 99) & ~is_sat
    order = pd.Series(states).value_counts().index.tolist()  # largest state first

    def share_out(total: int) -> dict:
        counts = dict.fromkeys(order, 0)
        for k in range(total):
            counts[order[k % len(order)]] += 1
        return counts

    trouble, deteriorating = share_out(cfg["sim"]["n_trouble"]), share_out(cfg["sim"]["n_deteriorating"])
    for st in order:
        in_state = states == st
        taken = np.zeros(n, dtype=bool)
        for label, count in (("trouble", trouble[st]), ("deteriorating", deteriorating[st])):
            pool = np.where(in_state & mid_build & ~taken)[0]
            if len(pool) < count:
                pool = np.where(in_state & late_build & ~taken)[0]
            pick = rng.permutation(pool)[:count]
            profiles[pick] = label
            taken[pick] = True
        n_slip = int(round(cfg["sim"]["share_slipping"] * in_state.sum()))
        pool = np.where(in_state & started & ~taken)[0]
        profiles[rng.permutation(pool)[:n_slip]] = "slipping"
    return profiles


def simulate_project(row, profile: str, as_of: pd.Timestamp, rng: np.random.Generator):
    prof = PROFILES[profile]
    start, end = row.start_date, row.planned_completion
    months = pd.date_range(start.to_period("M").to_timestamp(), end.to_period("M").to_timestamp(), freq="MS")
    span_days = max((end - start).days, 1)
    frac = np.clip((months - start).days.values / span_days, 0, 1)
    planned = planned_curve(frac)

    hist = months <= as_of
    n_hist = int(hist.sum())
    t = np.linspace(0, 1, max(n_hist, 1))
    sched_end = rng.uniform(*prof["sched_end"])
    cost_end = rng.uniform(*prof["cost_end"])
    ratio = 1 + (sched_end - 1) * t + rng.normal(0, 0.015, size=t.size)
    actual = np.clip(planned[:n_hist] * ratio, 0, 100)
    if profile in ("on_track", "deteriorating"):
        actual[planned[:n_hist] >= 99.9] = 100.0  # healthy projects finish when the plan does
    actual = np.maximum.accumulate(actual)
    spend_ratio = 1 + (cost_end - 1) * t + rng.normal(0, 0.01, size=t.size)
    spent = np.maximum.accumulate(np.clip(actual * spend_ratio, 0, 130))

    if profile == "deteriorating" and n_hist >= 6:
        # Fine until three months ago; then construction stalls while spending keeps pace
        # with the plan (for example, equipment bought but crews not on site).
        k = n_hist - 3
        base_a, base_s = actual[k - 1], spent[k - 1]
        for j in range(k, n_hist):
            step_plan = planned[j] - planned[j - 1]
            actual[j] = min(100, base_a + 0.40 * step_plan * (j - k + 1))
            spent[j] = min(130, base_s + 1.20 * step_plan * (j - k + 1))

    progress = pd.DataFrame({
        "project_id": row.project_id,
        "month": months.strftime("%Y-%m-%d"),
        "planned_pct": planned.round(1),
        "actual_pct": np.concatenate([actual.round(1), [np.nan] * (len(months) - n_hist)]),
        "spent_pct": np.concatenate([spent.round(1), [np.nan] * (len(months) - n_hist)]),
    })

    # Milestones
    ms_rows = []
    admin = [m for m in ADMIN_MILESTONES if not (row.technology == "LEO satellite" and m[0] == "Permits approved")]
    for name, f in admin:
        planned_date = start + pd.Timedelta(days=int(f * span_days))
        delay = int(rng.uniform(*prof["delay"])) if f > 0 else int(rng.uniform(0, 10))
        actual_date = planned_date + pd.Timedelta(days=delay)
        ms_rows.append((name, planned_date, actual_date if actual_date <= as_of else pd.NaT))
    for name, thr in CONSTRUCTION_MILESTONES:
        crossing = np.argmax(planned >= thr - 1e-9) if (planned >= thr - 1e-9).any() else len(months) - 1
        planned_date = months[crossing] + pd.offsets.MonthEnd(0)
        done = np.where(actual >= thr - 1e-9)[0]
        actual_date = months[done[0]] + pd.offsets.MonthEnd(0) if len(done) else pd.NaT
        if pd.notna(actual_date) and actual_date > as_of:
            actual_date = as_of
        ms_rows.append((name, planned_date, actual_date))
    built_100 = next(r[2] for r in ms_rows if r[0] == "100% construction")
    act = built_100 + pd.Timedelta(days=int(rng.uniform(10, 45))) if pd.notna(built_100) else pd.NaT
    ms_rows.append((ACTIVATION, end, act if pd.notna(act) and act <= as_of else pd.NaT))
    milestones = pd.DataFrame(ms_rows, columns=["milestone", "planned_date", "actual_date"])
    milestones.insert(0, "project_id", row.project_id)

    # Security checkpoints
    planned_by_name = dict(zip(milestones["milestone"], milestones["planned_date"]))
    sec_rows = []
    for phase, fam, item, due in SECURITY_ITEMS:
        due_date = planned_by_name.get(due, planned_by_name.get("BABA documentation"))
        if due_date <= as_of:
            done = int(rng.random() < prof["sec"])
        else:
            done = int(rng.random() < 0.15)  # a few teams finish early
        if profile == "deteriorating" and fam == "CM":
            done = 0
        sec_rows.append((row.project_id, phase, fam, item, due, done))
    security = pd.DataFrame(sec_rows, columns=["project_id", "phase", "control_family", "item", "due_phase", "done"])
    return progress, milestones, security


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--fixture", action="store_true", help="use the test fixture instead of real files")
    args = ap.parse_args()

    cfg = yaml.safe_load((ROOT / "config.yaml").read_text())
    rng = np.random.default_rng(cfg["seed"])
    as_of = pd.Timestamp(cfg["as_of_date"])

    if args.fixture:
        paths, loc_paths = [FIXTURE], []
    else:
        paths = [ROOT / p for p in cfg["raw_files"]["projects"]]
        loc_paths = [ROOT / p for p in cfg["raw_files"].get("locations") or []]
        missing = [str(p) for p in paths + loc_paths if not p.exists()]
        if missing:
            raise SystemExit("Missing raw files:\n  " + "\n  ".join(missing) +
                             "\nDownload them from the state BEAD pages (see README) or run with --fixture to test.")

    projects = load_projects(paths, cfg.get("columns") or {})
    projects = add_location_info(projects, loc_paths)
    county_map = cfg["raw_files"].get("county_map")
    if county_map and (ROOT / county_map).exists():
        cm = pd.read_csv(ROOT / county_map, dtype=str)
        projects["county_fips"] = projects["project_id"].map(dict(zip(cm.project_id, cm.county_fips.str.zfill(5))))
    projects = fill_dates(projects, rng)

    aliases = make_aliases(projects["uei"], rng)
    projects["provider_alias"] = projects["uei"].map(aliases)

    # Replace real project IDs with dummy IDs. Keep the lookup private (not committed).
    dummy = make_dummy_ids(projects, rng)
    (DATA / "private").mkdir(parents=True, exist_ok=True)
    pd.DataFrame({"dummy_id": list(dummy.values()), "real_project_id": list(dummy.keys())}).sort_values(
        "dummy_id").to_csv(DATA / "private" / "id_map.csv", index=False)
    projects["project_id"] = projects["project_id"].map(dummy)

    # Trouble only shows clearly mid-construction, so pick problem projects from those
    # that should be 25-85% built on the as-of date.
    frac_now = ((as_of - projects["start_date"]).dt.days /
                (projects["planned_completion"] - projects["start_date"]).dt.days).clip(0, 1)
    planned_now = planned_curve(frac_now.values)
    is_sat = (projects["technology"] == "LEO satellite").values
    profiles = assign_profiles(projects["state"].values, planned_now, is_sat, cfg, rng)

    prog, mil, sec = [], [], []
    for row, prof in zip(projects.itertuples(index=False), profiles):
        p, m, s = simulate_project(row, prof, as_of, rng)
        prog.append(p), mil.append(m), sec.append(s)

    DATA.mkdir(exist_ok=True)
    out_projects = projects[["project_id", "state", "county_fips", "provider_alias", "technology",
                             "locations", "award_amount", "start_date", "planned_completion"]].copy()
    out_projects.insert(3, "county", None)
    for c in ["start_date", "planned_completion"]:
        out_projects[c] = out_projects[c].dt.strftime("%Y-%m-%d")
    out_projects.to_csv(DATA / "projects.csv", index=False)

    milestones = pd.concat(mil, ignore_index=True)
    for c in ["planned_date", "actual_date"]:
        milestones[c] = pd.to_datetime(milestones[c]).dt.strftime("%Y-%m-%d")
    milestones.to_csv(DATA / "milestones.csv", index=False)
    pd.concat(prog, ignore_index=True).to_csv(DATA / "progress.csv", index=False)
    pd.concat(sec, ignore_index=True).to_csv(DATA / "security.csv", index=False)

    # Kept out of the app: which profile each project was given (for checking the model only).
    pd.DataFrame({"project_id": projects["project_id"], "sim_profile": profiles}).to_csv(
        DATA / "sim_profiles.csv", index=False)
    (DATA / "source.json").write_text(json.dumps({
        "fixture": bool(args.fixture),
        "project_files": [p.name for p in paths],
        "location_files": [p.name for p in loc_paths],
        "seed": cfg["seed"],
        "as_of_date": str(as_of.date()),
    }, indent=2))
    print(f"Wrote {len(projects)} projects to {DATA}/ (fixture={args.fixture}). Profiles: "
          f"{pd.Series(profiles).value_counts().to_dict()}")


if __name__ == "__main__":
    main()
