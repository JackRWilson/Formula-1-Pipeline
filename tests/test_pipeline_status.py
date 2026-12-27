from datetime import datetime, timedelta, timezone

from f1.pipeline_status import group_runs, group_sources

START = datetime(2026, 12, 4, 12, tzinfo=timezone.utc)


def step(run_id, name, status, minute, finished=True):
    started = START + timedelta(minutes=minute)
    return {
        "run_id": run_id,
        "run_type": "scheduled",
        "step": name,
        "status": status,
        "started_at": started,
        "finished_at": started + timedelta(minutes=1) if finished else None,
    }


def test_a_run_takes_the_worst_status_of_its_steps():
    runs = group_runs(
        [
            step("first", "migrate", "success", 0),
            step("first", "predict", "success", 5),
            step("second", "migrate", "success", 60),
            step("second", "extract_f1_site", "failed", 61),
            step("second", "extract_fastf1", "running", 61, finished=False),
            step("third", "migrate", "running", 120, finished=False),
        ]
    )

    assert [run["status"] for run in runs] == ["running", "failed", "success"]
    assert runs[2]["started_at"] == START
    assert runs[2]["finished_at"] == START + timedelta(minutes=6)
    assert runs[0]["finished_at"] is None
    assert [s["step"] for s in runs[2]["steps"]] == ["migrate", "predict"]
    assert "run_id" not in runs[2]["steps"][0]


def test_scheduled_runs_say_when_they_were_due():
    due = "2026-12-04T12:00:00+00:00"
    runs = group_runs(
        [
            step(f"scheduled__{due}", "is_race_weekend", "success", 120),
            step("manual__2026-12-04T11:00:00+00:00", "migrate", "success", 0),
        ]
    )

    assert [run["due_at"] for run in runs] == [due, None]


def test_sources_combine_their_statuses():
    row = {"name": "FastF1", "unit": "sessions"}
    assert group_sources(
        [
            {**row, "status": "success", "total": 5, "last_read": START},
            {**row, "status": "pending", "total": 2, "last_read": None},
        ]
    ) == [{**row, "last_read": START, "counts": {"success": 5, "pending": 2}}]
