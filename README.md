# Formula 1 Data Engineering and Analysis

An Airflow pipeline that collects Formula 1 data into PostgreSQL, predicts qualifying and race results, estimates which drivers keep their seat, and publishes it all to a website: **[Gridcast](https://jackrwilson.github.io/Formula-1-Pipeline/)**.

| Schedule | Race predictions |
| --- | --- |
| ![Schedule page with the latest race and its track outline](docs/images/schedule.png) | ![Predicted qualifying and race order of the 2027 Bahrain Grand Prix](docs/images/race.png) |
| **Accuracy** | **Driver retention** |
| ![Past predictions next to the results, and how often they were right](docs/images/accuracy.png) | ![Each driver's chance of keeping their seat](docs/images/retention.png) |

## How it works

1. **Extract:** raw data is saved as parquet files in blob storage (Azurite). Manifest tables record what has been collected, so later runs only fetch what is new.
2. **Transform and load:** the raw files are cleaned, joined and upserted into PostgreSQL.
3. **Predict:** upcoming rounds are predicted again as practice and qualifying data comes in.
4. **Publish:** the results are exported as JSON and published to GitHub Pages.

Airflow runs this every 3 hours during race weekends. The rest of the time it only updates the weather forecast and next season's line-up.

| Source | Data |
| --- | --- |
| Formula 1 website | Results, qualifying, practice, starting grids and pit stops |
| FastF1 | Season calendar, laps, weather and race control messages |
| Jolpica | Drivers |
| Wikipedia | Circuits and next season's line-up |
| Photon, Open-Elevation | Circuit coordinates and elevation |
| Open-Meteo | Weather forecasts |

Contract end dates are kept by hand in `data/reference/driver_contracts.csv`, with the source of each.

## Predictions

Two ridge regressions on recent form, practice pace and grid position feed 10,000 simulated sessions, which give each driver's chance of a win, podium and top 10. Each round is predicted before the weekend, after practice and after qualifying.

Replaying 175 races from 2019 to 2026, the favorite after qualifying won 58% of them, against 54% for the driver first on the grid. On 2024-2026, the seasons not used to choose the model's settings, both are at 59%.

## Database

![Database diagram of the Formula 1 tables and how they are related](docs/architecture/formula_one_schema.png)

A dotted box groups tables that share the same relationships. The diagram ([draw.io source](docs/architecture/formula_one_schema.drawio)) leaves out the weather forecasts and the tables that track the pipeline itself. The schema is managed with Alembic, and each run applies new migrations.

## Getting started

You need Python, Docker Desktop and Chrome (for the scraper). Copy `.env.example` to `.env` and fill it in, then, on Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt

docker compose up -d db azurite
python src\f1\main.py                      # collect and load the data, export the website's
python src\f1\predictions\run.py           # predict the upcoming rounds
python src\f1\export_site.py               # export again, with the predictions
python -m http.server 8000 -d site         # open http://localhost:8000
```

On macOS or Linux, activate with `source .venv/bin/activate` and use `/` in the paths. The first run collects every season, so it takes a while.

**To run it on a schedule instead:** start Airflow with `docker compose up -d --build`, open <http://localhost:8081> and unpause `f1_etl`. The `admin` password is in the container at `/opt/airflow/simple_auth_manager_passwords.json.generated`. To publish the website as well, set `SITE_GITHUB_TOKEN` in `.env` to a fine-grained token with **Contents: Read and write**.

## Repository layout

```text
├── dags/                    # Airflow DAG
├── data/reference/          # Hand-kept circuit variants and contract end dates
├── docker/                  # Airflow and PostgreSQL images
├── docs/                    # Database diagram and screenshots
├── site/                    # The website: static HTML, CSS and JavaScript
├── sql/                     # Query behind the retention analysis
├── src/f1/                  # Extract, transform, load and export
│   ├── migrations/          # Alembic database migrations
│   ├── predictions/         # Race prediction model and its accuracy
│   └── retention/           # Driver retention model
└── tests/
```
