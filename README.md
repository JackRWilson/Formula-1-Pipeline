# Formula 1 Data Engineering and Analysis

This repository brings together Formula 1 race-data ingestion and prediction code with a separate driver-retention analysis. The long-term goal is to build a shared, repeatable data pipeline so that both analyses can use the same collected and standardized data.

The project is being reorganized. Some existing scripts still use import paths from the earlier layout, and dependency installation is not fully configured yet. Treat the structure and run instructions below as a guide to the current project, not a claim that every workflow is production-ready.

## Project goals

- Collect Formula 1 race, driver, team, and session data from external sources.
- Clean and combine collected data into reusable datasets.
- Predict race outcomes and driver positions.
- Analyze driver retention across seasons.
- Orchestrate repeatable pipeline runs with Apache Airflow.

## Repository layout

```text
.
├── archive/                 # Historical project material retained for reference
├── artifacts/               # Legacy reports, datasets, and notebooks; currently ignored by Git
├── configs/                 # Local configuration; do not commit secrets
├── dags/                    # Airflow DAGs
├── data/
│   ├── reference/           # Curated circuit data read by the ETL
│   └── cache/               # Local FastF1 cache (ignored by Git)
├── docker/airflow/          # Airflow image customization
├── docs/
│   ├── data-dictionary/     # Dataset and feature documentation
│   └── dev/                 # Working notes and development references
├── notebooks/               # Exploration, cleaning, and analysis notebooks
├── sql/                     # Database schema definitions
│   └── queries/             # Reusable prediction and retention SQL
└── src/f1/
    ├── common/              # Helpers shared across project modules
    ├── db/                  # PostgreSQL connection and loading code
    ├── ingestion/           # Source-specific data collection
    ├── predictions/         # Race prediction code and model inputs
    ├── retention/           # Driver-retention analysis
    └── transformations/     # Cleaning, standardization, and joins
```

Collected data lives in blob storage (Azurite) and PostgreSQL, not in `data/`.

## Data flow

The intended flow is:

1. **Ingest:** collect source data with modules in `src/f1/ingestion/`.
2. **Transform:** clean and join it with modules in `src/f1/transformations/`.
3. **Analyze:** build prediction and retention datasets and results for their respective use cases.

Predictions are stored in PostgreSQL (see [Predictions](#predictions)). The retention analysis reads the same tables and goes straight to the website (see [Website](#website)).

The `data/` directory contains local datasets and may include large generated files. Check `.gitignore` and Git status before committing data; use external storage or a data-versioning solution for large datasets that need to be shared.

## Getting started

### Prerequisites

- Python installed locally.
- Git to clone the repository.
- Docker Desktop for PostgreSQL, Azurite and Airflow.

Install the Python dependencies from `requirements.txt` after creating the virtual environment.

### Create a local virtual environment

From the repository root, on Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

On macOS or Linux:

```bash
python3 -m venv .venv
source .venv/bin/activate
python -m pip install --upgrade pip
python -m pip install -r requirements.txt
```

The local `.venv/` is ignored by Git.

## Running the project

### Normalized relational ETL

After the source parquet blobs are available, run `python src\f1\main.py` from the repository root to transform and upsert the normalized season, location, circuit, constructor, driver, race, result, pit-stop, weather, race-control, and tire-performance tables. It first applies any pending Alembic migrations, so new and existing databases are brought up to date automatically. The load resolves database-generated IDs and loads each table inside its own savepoint: tables that load are committed, a failing table is rolled back on its own (along with any tables that depend on it), and the run then reports the failures. Races the F1 site has not published yet are skipped with a warning and picked up by a later run.

### F1 site scrape ETL

The F1 site extractor discovers race-result pages for 2001 onward, pit stops from 2016, and practice, qualifying, starting-grid, and fastest-lap pages from 2018. From 2021 onward it also discovers sprint-qualifying, sprint-grid, and sprint-results pages. The extractor stores parsed pages in the Azurite `f1-raw` container and tracks status in `formula_one.f1site_scrape_manifest`; session URLs with no result rows are marked `unavailable`, while scrape errors are marked `failed` and remain retryable. The relational loading step is documented above and is run separately from scraping.

The same ETL also reads FastF1 event schedules for 2018 onward. Event metadata (including sprint format and F1 API support) is upserted into `formula_one.fastf1_event_schedule`; each scheduled session, its local/UTC start times, and extraction status are stored in `formula_one.fastf1_scrape_manifest`. Only sessions whose scheduled start has passed and whose event supports the F1 API are extracted. Laps, weather, and race-control messages are saved as separate parquet blobs under `fastf1/` in the same `f1-raw` container. FastF1's local cache uses the existing `data/cache/` directory, including its `fastf1_http_cache.sqlite` database and per-season cache folders. FastF1 rate-limit errors stop the current extraction pass without marking the remaining sessions failed; they remain pending for a later run.

The ETL also extracts circuit metadata from Wikipedia into `circuits_raw.parquet`, then looks up circuit coordinates with Photon and elevations with Open-Elevation into `locations_raw.parquet`. Both blobs are stored in `f1-raw`. Successful location rows are reused from the existing location blob on later runs; failed or incomplete lookups can be retried. Location lookup aliases cover Photon’s canonical names for Suzuka and Okayama; the historic Caesars Palace circuit uses its circuit-specific Wikidata coordinates because Photon returns the nearby hotel rather than the old track. Its elevation remains null unless added from a separately verified source.

`ExtractJolpiDrivers` retrieves driver metadata from the Jolpi API for each season from 2018 through the current year, storing one parquet blob per season under `jolpi/drivers/`. Each record retains the API driver ID, driver code, first and last names, nationality, country code, date of birth, and season year. Existing valid blobs for completed seasons are reused; the current season is refreshed each run to pick up roster changes. To refresh a completed season manually, remove that season's blob before running extraction.

`ExtractOpenMeteo` stores the [Open-Meteo](https://open-meteo.com/) forecast for every session of the next 16 days in `formula_one.weather_forecast`: the highest hourly chance of rain, the total rain, and the average temperature and wind during the session. Each run adds rows instead of replacing them, so past forecasts can be compared with the real weather. The website shows them on the race page. The prediction model does not use them: replaying 2020-2026 with the real weather did not make it more accurate.

`update_lineup` (`src/f1/lineup.py`) reads the drivers signed for the next season from the entry list on Wikipedia's page of that season, into `formula_one.season_lineup`. It reads the season after the last finished one, until its first race. The Retention page shows who is confirmed, and predictions use the signed drivers until the season has started; an open seat keeps its last driver. When the line-up changes, the upcoming rounds are predicted again right away. The chance of staying ignores it, so that the model can still be scored.

`TransformCircuit` normalizes Wikipedia venue rows, filters to circuits used from 2018 onward, and merges curated venue variants from `data/reference/curated_circuits.csv` (currently Bahrain International Outer Circuit). This small, version-controlled file is reference input, not a generated scrape output. Its output uses the physical `circuit_name` as the stable upsert key; `location_city` and `location_country` are staging keys for resolving `location_id`. `TransformLocation` filters Photon results to locations referenced by those circuits and emits `city`, `country`, coordinates, and `elevation_m`. The schema's unique keys on `(city, country)` and `circuit_name` support idempotent upserts. Circuit IDs are database-generated and must be looked up when loading dependent race rows.

Copy `.env.example` to `.env`, start the local PostgreSQL and Azurite services with `docker compose up -d db azurite`, then run `python src\f1\main.py` from the repository root. The scraper requires Chrome. Failed session pages stay marked `failed` and are retried by a later run.

## Configuration and secrets

Use `.env.example` as a template for local environment variables. Copy it to a local `.env` file only when needed, set appropriate local values, and never commit credentials. These settings support the local scraper ETL; broader database deployment remains in development.

## SQL and database

The schema is managed with Alembic. Revisions live in `src/f1/migrations/versions/`; `0001_baseline` runs the frozen schema SQL beside it. To change the schema, add a revision with `alembic revision -m "describe change"` (run from the repository root), write its `upgrade()` with `op.add_column`/`op.execute`, and apply it with `alembic upgrade head`. `python src\f1\main.py` also applies pending revisions before loading, as does the Airflow DAG. Do not edit the baseline files. Keep database files and local database state outside version control; for a local SQLite database, use an ignored local-data directory rather than storing the database beside the schema.

## Predictions

`src/f1/predictions/` predicts the qualifying and race order of each round from the relational tables:

| File | Purpose |
| --- | --- |
| `features.py` | One row per driver and round: recent driver and team form, practice pace, sprint results and grid. Only uses what is known before the predicted session. |
| `model.py` | Two ridge regressions, then 10,000 simulated sessions for win, podium, top-10 and per-position probabilities. After qualifying, win chances are averaged with a model trained only on who wins. |
| `incidents.py` | Expected yellow flags per session, and how often red flags, safety cars and first-lap retirements happen. Worked out while exporting the website, not stored. |
| `accuracy.py` | Compares past predictions with the results. Worked out while exporting the website, not stored. |
| `run.py` | Stores predictions for upcoming rounds, or replays past rounds to score the model. |

Each round is predicted in up to three stages, depending on the data available: `pre_weekend`, `post_practice` and `post_qualifying` (race only). Results go to `formula_one.prediction`, keyed by season and round. Once a session has a result its predictions are no longer updated, so they can be shown next to it. `is_backtest` marks predictions made afterwards by a replay.

```powershell
python src\f1\predictions\run.py                      # upcoming rounds
python src\f1\predictions\run.py --evaluate 2024 2025  # score past seasons, store nothing
python src\f1\predictions\run.py --backfill 2026       # store replayed predictions
```

`post_qualifying` uses the official starting grid, including penalties, from `formula_one.starting_grid`. Until the F1 site publishes it, it uses the qualifying order. The grid page is read again on every run until the race result is in, because penalties can still change it.

Over 2019-2026 the `post_qualifying` favourite won 58% of races, against 54% for the pole-sitter. Settings were chosen on 2019-2023; on 2024-2026 both are at 59%. Judge changes on seasons they were not tuned on: one race moves the 2024-2026 figure by 1.4 points.

The chance of retiring comes from a logistic regression on the grid position and the recent retirements of the driver and team. It is weak: over 2020-2026 the three drivers rated most at risk retired 19% of the time, against 13% of all drivers. A circuit's history helps to predict yellow flags, but not red flags, safety cars or retirements, so those are shown as recent averages.

## Website

`site/` is **Gridcast**, a static site (no build step) with the season schedule, each race's predictions, how often the predictions were right (`src/f1/predictions/accuracy.py`), each driver's chance of keeping their seat (`src/f1/retention/`) and the state of this pipeline (`src/f1/pipeline_status.py`). Results stay hidden until **Show results** is turned on in Settings. It reads JSON files exported from PostgreSQL:

```powershell
python src/f1/export_site.py            # write site/data (not in Git)
python -m http.server 8000 -d site      # then open http://localhost:8000
python src/f1/update_tracks.py          # redraw the track outlines, list circuits without one
```

It is published at <https://jackrwilson.github.io/Formula-1-Pipeline/> by `.github/workflows/site.yml`, when `site/` changes on `main` and after every Airflow run. Airflow's last task, `publish_site`, exports the data to `site/data`, so the local site is up to date as well, and pushes it to the `site-data` branch, which replaces `site/data` in the published copy. It needs a GitHub fine-grained token for this repository with **Contents: Read and write**, set as `SITE_GITHUB_TOKEN` in `.env`; without one only the local site is updated. A page that is already open looks for new data every minute and shows it without a reload.

Contract end dates on the Retention page come from `data/reference/driver_contracts.csv`, which is kept by hand because no dataset has them. `source` is the article each date comes from. The 2026 rows were checked against three articles, which are worth reading again before an update:

- [Motorsport.com](http://motorsport.com/f1/news/f1-driver-contracts-how-long-is-each-driver-tied-down-for/10850679/) (13 November 2026), used for every date except Ocon's
- [PlanetF1](https://www.planetf1.com/news/f1-2026-driver-contract-statuses) (26 November 2026), which marks options and unknown end dates
- [The Race](https://www.the-race.com/formula-1/f1-driver-contracts-when-do-they-expire.md) (28 October 2026)

They disagree on Leclerc (2028, 2030 or later), and on Lawson and Lindblad (2027 or 2026). `confirmed` is `yes` if the team announced the end date. Add rows for a new season with the same driver names as in the database; the model does not use them.

## Airflow and Docker

`dags/f1_etl.py` runs the normalized relational ETL, the same steps as `src/f1/main.py`, then predicts the upcoming rounds and updates the website:

```text
migrate → is_race_weekend → extract_f1_site ───────────────────────┐
                          → extract_fastf1 ────────────────────────┤
                          → extract_drivers ───────────────────────┼→ transform_and_load → predict → publish_site
                          → extract_circuits → extract_locations ──┘
        → extract_forecast ─────────────────────────────────────────────────────────────────────→ publish_site
        → update_lineup ────────────────────────────────────────────────────────────────────────→ publish_site
```

- **Schedule:** every 3 hours from 00:00 UTC. `is_race_weekend` reads the FastF1 season calendar and skips the ETL unless an event is on, meaning from its first session until 36 hours after the race starts. Manually triggered runs skip that check. Without an event, the weather forecast and next season's line-up are still read, and `publish_status` updates the website with them.
- **Failures:** each task is retried twice. If any extract still fails, `transform_and_load` does not run. Individual session pages that fail are only marked `failed`, and the next run retries them.
- **Run history:** each step's start, finish and outcome is stored in `formula_one.pipeline_step`, by `main.py` as well, and shown on the website's Pipeline page. If a step fails, the extra task `publish_status` still updates the website, so the page shows which step it was. Error messages stay in the Airflow logs, because the page is public.
- **Mid-weekend data:** F1 site pages that are still empty stay `pending` until the race result is published. FastF1 sessions are extracted four hours after they start, so a live session is never saved half-finished. An upcoming race is stored under its event name (`Las Vegas Grand Prix_2026`) until the F1 site publishes its first session, then under the site's name (`Las Vegas_2026`).

Start everything with `docker compose up -d --build`, open <http://localhost:8081>, and unpause `f1_etl`. The generated `admin` password is in the container at `/opt/airflow/simple_auth_manager_passwords.json.generated`. Runs are only triggered while Docker is running, and missed runs are not backfilled. Airflow keeps its run history and login inside the container, so recreating the container resets both.

## Documentation

- [Retention analysis feature notes](docs/data-dictionary/retention-analysis.md) — descriptions of the fields documented for the earlier retention-analysis dataset. These need to be checked against the future shared data model.
- `artifacts/` currently contains legacy reports, datasets, and notebooks and is ignored by Git. Review its contents and decide which files should be retained in Git under `docs/`, `notebooks/`, or another appropriate location before relying on it as an archive.
