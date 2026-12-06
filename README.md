# BEADWatch (prototype)

An open-source early-warning dashboard for BEAD broadband deployment projects. Each month it shows a
state broadband office or a BEAD subgrantee which projects are drifting toward a cost overrun, a late
milestone or an unfinished security checkpoint, and why.

> **Prototype.** The project list comes from public BEAD filings. Progress, cost and checkpoint data are
> simulated for demonstration. BEADWatch has not been piloted by any organization and is not affiliated
> with or endorsed by NTIA, NIST or any other agency.

![Overview](docs/screenshot_overview.png)

## What it does

| Page | What it shows |
| --- | --- |
| Overview | Red / yellow / green counts, BEAD funding, state allocations, projects forecast to get worse |
| Risk table | One row per project: score, color, the factors driving it, 30- and 60-day outlook |
| Project detail | Planned vs built vs spent over time, points per factor, BEAD milestones, security checkpoints |
| Map | Risk by state (or by county, if a project-to-county file is supplied) |
| Milestone status summary (unofficial) | Milestone status counts and a CSV download. Not an NTIA reporting format |
| About | Data sources, what is simulated, the formula and its limits |

## Run it locally

```bash
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
python generate_sim.py        # builds data/ from the raw files in data/raw/
pytest                        # runs the scoring tests
streamlit run app.py
```

## Data

**Real (public):**

- State BEAD final-proposal project files in NTIA's format (`fp_deployment_projects.csv`):
  - Texas: Texas Comptroller, Broadband Development Office BEAD page (Final Proposal files).
  - Nebraska: Nebraska Broadband Office, NBEAD Final Proposal page, Exhibit B (Deployment Projects).
  Save them as `data/raw/TX_fp_deployment_projects.csv` and `data/raw/NE_fp_deployment_projects.csv`
  (Excel `.xlsx` also works; change the file name in `config.yaml`). See `data/raw/README.md`.
- BEAD allocations by state from NTIA (in `config.yaml`).

`generate_sim.py` reads each file's columns by meaning (state, project ID, UEI, BEAD funding, period of
performance), so small header differences between states are handled. If a file uses unusual headers,
map them under `columns:` in `config.yaml`.

**Simulated (labeled on every page):** monthly planned / built / spent percentages, milestone completion
dates and security checkpoint status, generated with a fixed random seed so results are reproducible.
About 70% of projects are on track, 20% slipping, 3 clearly in trouble and 2 that look fine but are
trending badly (to test the forecast).

**Privacy.** Providers are keyed by UEI and replaced with shuffled aliases (Provider A, B, C ...).
Real project IDs are replaced with dummy IDs (for example `TX-P014`), numbered in a shuffled order.
Project descriptions, UEIs and real project IDs never leave `generate_sim.py`. The lookup from dummy ID
to real project ID is written to `data/private/id_map.csv` for the author's own checking, and neither
that file nor the raw state files are committed. No score describes a real company. (Award amounts are
real, so a determined reader could match some projects against the public state files; the scores
themselves are simulated either way.)

**Optional files:** `fp_locations.csv` (adds location counts and FCC technology codes) and a
`project_id,county_fips` file (draws the map by county). Add their paths in `config.yaml`.

**Scenario date.** Scores are computed as of a fixed date in `config.yaml` (currently March 31, 2029,
labeled "Simulated scenario date"). A future date is used because BEAD construction only began after
final-proposal approvals in 2026, so at a 2026 date almost nothing is built and every project is green.
The date is fixed so the app shows the same result every time it is opened.

`tests/fixtures/` holds a small sample file used only by the tests. If the app is built from it
(`python generate_sim.py --fixture`) every page shows a red "TEST FIXTURE DATA" banner.

**Missing dates.** Some state files (Texas, for example) leave out the period-of-performance dates, and
some leave out the state column. The state is then taken from the file name (`TX_...`). Missing start
dates are spread over April to September 2026, the six months after final-proposal approval in which
subgrant agreements had to be signed, and missing end dates are set 4 years later for fiber,
2.5 for fixed wireless and 1.5 for satellite. These defaults are part of the simulation.

**Excluded:** projects that list no BEAD funding (blank or $0) are left out, since the cost factor
needs an award amount. `generate_sim.py` prints how many were excluded.

## The risk score (v0.1)

An explainable risk score with a trend forecast. Each factor is scaled 0 to 100, then weighted.
Weights and thresholds live in `config.yaml`.

| Factor | Calculation | Weight |
| --- | --- | --- |
| Schedule | SPI = built % / planned %; risk = (1 - SPI) x 200, limited to 0-100 | 0.35 |
| Cost | CPI = built % / spent %; risk = (1 - CPI) x 200, limited to 0-100 | 0.30 |
| Milestones | 25 points per BEAD milestone past its planned date and not done, max 100 | 0.20 |
| Security | % of security items due so far that are not done | 0.15 |

- Below 5% planned or spent, schedule and cost risk are 0, because the ratios are meaningless near zero.
- **Drivers:** the one or two factors adding the most points, in plain words ("Cost: spent 62%, built 41%").
- **30- and 60-day outlook:** a straight line is fitted to the last 3 to 4 months of SPI and CPI,
  projected forward and rescored. The trend is fitted to the ratios rather than raw percentages because
  the planned curve is S-shaped; a straight line through raw percentages lags the plan and makes healthy
  projects look late. Security status is held at today's value, and milestones not yet due are assumed on time.
- **Early warning:** a project is flagged if its color worsens within 60 days or its score rises 15+ points.

### Threshold choices

Red stays at 60 as planned. Yellow was lowered from 35 to 25 after testing on the simulated data: at 35,
every "slipping" project (about 20% behind schedule and 15% over spend) scored green, which does not match
common sense. At 25, on-track projects stay green (highest about 15), slipping projects split between
green and yellow, and troubled projects are red or high yellow. The forecast window was narrowed from
3-6 to 3-4 months so a stall in the last quarter is not averaged away by earlier good months.

Security checkpoints are mapped to NIST SP 800-53 control families: SR (supply-chain check),
AC (network access control), AU (logging), CM (configuration baseline), PS (contractor access removed).

## Known limits

- Weights and thresholds are set by judgment, not calibrated on real outcomes.
- The cost factor penalizes buying materials early, which can be legitimate for fiber and
  BABA-compliant equipment.
- Real BEAD project files have no county field, so the map is state-level unless a county file is added.
- Free Streamlit Community Cloud apps sleep when idle and take about a minute to wake.

## Roadmap

1. Pilot with a state broadband office or subgrantee using real monthly progress and spend data.
2. Calibrate weights and thresholds on that data.
3. Machine-learning forecasting once enough real project history exists.

## Repository

```
app.py            Streamlit app (six pages)
risk_model.py     scoring, drivers and outlook
generate_sim.py   builds data/ from the raw state files plus simulated monitoring data
config.yaml       weights, thresholds, scenario date, seed, input files
data/             generated CSVs (raw/ holds the public state files)
tests/            pytest tests and a small test fixture
```

## License

MIT. Built by Emmanuel R. Agumagu, December 2026.
