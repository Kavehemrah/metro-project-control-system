from datetime import date, timedelta

import pytest

from app.db import connect
from app.services.dynamic_critical_path import calculate_dynamic_critical_path


def _project(conn):
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Dynamic CPM test')")


def _activity(
    conn,
    title,
    start="2026-10-16",
    finish=None,
    duration=3,
    quantity=10,
    daily_target=2,
    baseline_actual=0,
):
    if finish is None:
        finish = (date.fromisoformat(start) + timedelta(days=duration - 1)).isoformat()
    return conn.execute(
        """
        INSERT INTO activity(
            project_id,row_no,title,quantity,remaining_qty,baseline_actual_qty,
            actual_qty,start_date,finish_date,duration_days,daily_target,source
        ) VALUES(1,?,?,?,?,?,?,?,?,?,?,'MANUAL')
        """,
        (
            1, title, quantity, max(0, quantity - baseline_actual),
            baseline_actual, baseline_actual, start, finish, duration, daily_target,
        ),
    ).lastrowid


def _dependency(conn, successor, predecessor, relation="FS", lag=0):
    conn.execute(
        """
        INSERT INTO activity_dependency(
            project_id,activity_id,predecessor_activity_id,relation_type,lag_days,source
        ) VALUES(1,?,?,?,?,'MANUAL')
        """,
        (successor, predecessor, relation, lag),
    )


def _actual(conn, activity_id, actual_date, quantity):
    conn.execute(
        """
        INSERT INTO activity_daily_actual(activity_id,actual_date,quantity,source)
        VALUES(?,?,?,'MANUAL')
        """,
        (activity_id, actual_date, quantity),
    )


def test_completed_predecessor_uses_actual_finish_and_successor_chain(tmp_path):
    conn = connect(tmp_path / "completed-chain.db")
    _project(conn)
    first = _activity(conn, "Completed", "2026-10-01", "2026-10-10", 10)
    second = _activity(conn, "Next", "2026-10-16", "2026-10-18", 3)
    third = _activity(conn, "Last", "2026-10-16", "2026-10-17", 2)
    _actual(conn, first, "2026-10-12", 10)
    _dependency(conn, second, first, "FS")
    _dependency(conn, third, second, "FS")

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 15))
    by_id = {item["id"]: item for item in result["activities"]}
    conn.close()

    assert by_id[first]["forecast_status"] == "COMPLETED"
    assert by_id[first]["earliest_finish"] == date(2026, 10, 12)
    assert by_id[second]["earliest_start"] == date(2026, 10, 16)
    assert by_id[second]["earliest_finish"] == date(2026, 10, 18)
    assert by_id[third]["earliest_start"] == date(2026, 10, 19)
    assert by_id[third]["earliest_finish"] == date(2026, 10, 20)
    assert result["project_finish"] == date(2026, 10, 20)


def test_in_progress_remaining_work_is_anchored_after_as_of_not_last_actual(tmp_path):
    conn = connect(tmp_path / "stale-actuals.db")
    _project(conn)
    activity = _activity(
        conn, "Ongoing", "2026-10-01", "2026-10-10",
        duration=10, quantity=50, daily_target=10,
    )
    _actual(conn, activity, "2026-10-10", 10)
    _actual(conn, activity, "2026-10-11", 10)

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 20))
    item = result["activities"][0]
    persisted = conn.execute(
        "SELECT forecast_finish,delay_days FROM activity WHERE id=?", (activity,)
    ).fetchone()
    conn.close()

    assert item["forecast_status"] == "IN_PROGRESS"
    assert item["actual_start"] == date(2026, 10, 10)
    assert item["remaining_duration_days"] == 3
    assert item["earliest_start"] == date(2026, 10, 21)
    assert item["earliest_finish"] == date(2026, 10, 23)
    # The analysis is read-only and does not persist the forecast.
    assert persisted["forecast_finish"] is None
    assert persisted["delay_days"] == 0


@pytest.mark.parametrize(
    ("relation", "expected_start", "expected_finish"),
    [
        ("FS", "2026-10-19", "2026-10-20"),
        ("SS", "2026-10-16", "2026-10-17"),
        ("FF", "2026-10-17", "2026-10-18"),
        ("SF", "2026-10-16", "2026-10-17"),
    ],
)
def test_dynamic_critical_path_supports_all_relationship_types(
    tmp_path, relation, expected_start, expected_finish
):
    conn = connect(tmp_path / f"relation-{relation}.db")
    _project(conn)
    predecessor = _activity(conn, "Predecessor", duration=3)
    successor = _activity(conn, "Successor", duration=2)
    _dependency(conn, successor, predecessor, relation)

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 15))
    by_id = {item["id"]: item for item in result["activities"]}
    conn.close()

    assert by_id[successor]["earliest_start"] == date.fromisoformat(expected_start)
    assert by_id[successor]["earliest_finish"] == date.fromisoformat(expected_finish)


def test_explicit_holidays_are_skipped_in_dynamic_remaining_work(tmp_path):
    conn = connect(tmp_path / "dynamic-holiday.db")
    _project(conn)
    activity = _activity(
        conn, "Holiday work", "2026-10-17", "2026-10-18",
        duration=2, quantity=10,
    )
    conn.execute(
        "INSERT INTO calendar_holiday(project_id,holiday_date,title) "
        "VALUES(1,'2026-10-16','Project holiday')"
    )

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 15))
    item = next(row for row in result["activities"] if row["id"] == activity)
    conn.close()

    assert item["earliest_start"] == date(2026, 10, 17)
    assert item["earliest_finish"] == date(2026, 10, 18)


def test_unknown_overdue_activity_blocks_unstarted_successors_without_dates(tmp_path):
    conn = connect(tmp_path / "unknown-predecessor.db")
    _project(conn)
    overdue = _activity(
        conn, "Overdue", "2026-10-01", "2026-10-05",
        duration=5, quantity=10,
    )
    successor = _activity(
        conn, "Successor", "2026-10-06", "2026-10-08",
        duration=3, quantity=10,
    )
    _dependency(conn, successor, overdue, "FS")

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 10))
    by_id = {item["id"]: item for item in result["activities"]}
    conn.close()

    assert by_id[overdue]["uncertain"] is True
    assert by_id[overdue]["earliest_finish"] is None
    assert by_id[successor]["forecast_status"] == "BLOCKED_BY_UNKNOWN_PREDECESSOR"
    assert by_id[successor]["uncertain"] is True
    assert by_id[successor]["earliest_start"] is None
    assert result["project_finish"] is None
    assert result["project_finish_indeterminate"] is True
    assert result["critical_activity_ids"] == []


def test_multiple_predecessors_determine_late_successor_and_float(tmp_path):
    conn = connect(tmp_path / "multiple-predecessors.db")
    _project(conn)
    short = _activity(conn, "Short", duration=2)
    long = _activity(conn, "Long", duration=4)
    successor = _activity(conn, "Join", duration=2)
    _dependency(conn, successor, short, "FS")
    _dependency(conn, successor, long, "FS")

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 15))
    by_id = {item["id"]: item for item in result["activities"]}
    conn.close()

    assert by_id[successor]["earliest_start"] == date(2026, 10, 20)
    assert by_id[successor]["earliest_finish"] == date(2026, 10, 21)
    assert by_id[short]["total_float_days"] == 2
    assert by_id[long]["total_float_days"] == 0
    assert by_id[successor]["total_float_days"] == 0
    assert result["project_duration_days"] == 6
    assert by_id[long]["critical"] is True
    assert by_id[successor]["critical"] is True


def test_dynamic_critical_path_reports_cycles(tmp_path):
    conn = connect(tmp_path / "dynamic-cycle.db")
    _project(conn)
    first = _activity(conn, "First")
    second = _activity(conn, "Second")
    _dependency(conn, second, first)
    _dependency(conn, first, second)

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 15))
    conn.close()

    assert set(result["cycle"]) == {first, second}
    assert result["project_finish"] is None
    assert result["project_finish_indeterminate"] is True


def test_unknown_finish_on_completed_activity_is_not_invented(tmp_path):
    conn = connect(tmp_path / "completed-unknown-date.db")
    _project(conn)
    activity = _activity(
        conn, "Imported complete", "2026-10-01", "2026-10-10",
        duration=10, quantity=10, baseline_actual=10,
    )

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 15))
    item = result["activities"][0]
    conn.close()

    assert item["forecast_status"] == "COMPLETED"
    assert item["uncertain"] is True
    assert item["earliest_finish"] is None
    assert result["project_finish"] is None



def test_fs_after_actual_completion_on_holiday_uses_next_project_day(tmp_path):
    conn = connect(tmp_path / "actual-holiday-finish.db")
    _project(conn)
    predecessor = _activity(
        conn, "Completed on holiday", "2026-10-01", "2026-10-10",
        duration=10, quantity=10,
    )
    successor = _activity(
        conn, "Successor", "2026-10-17", "2026-10-19",
        duration=3, quantity=10,
    )
    conn.execute(
        "INSERT INTO calendar_holiday(project_id,holiday_date,title) "
        "VALUES(1,'2026-10-16','Project holiday')"
    )
    _actual(conn, predecessor, "2026-10-16", 10)
    _dependency(conn, successor, predecessor, "FS")

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 16))
    by_id = {item["id"]: item for item in result["activities"]}
    conn.close()

    assert by_id[predecessor]["earliest_finish"] == date(2026, 10, 16)
    assert by_id[successor]["earliest_start"] == date(2026, 10, 17)


def test_partial_imported_actual_without_dated_history_is_uncertain(tmp_path):
    conn = connect(tmp_path / "imported-partial-actual.db")
    _project(conn)
    activity = _activity(
        conn, "Partially complete import", "2026-10-16", "2026-10-18",
        duration=3, quantity=10, baseline_actual=4,
    )

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 15))
    item = result["activities"][0]
    conn.close()

    assert item["uncertain"] is True
    assert item["uncertainty_reason"] == "IMPORTED_ACTUAL_WITHOUT_DATED_HISTORY"
    assert item["earliest_start"] is None
    assert result["project_finish"] is None



def test_dynamic_path_applies_positive_fs_lag(tmp_path):
    conn = connect(tmp_path / "fs-lag.db")
    _project(conn)
    predecessor = _activity(conn, "Predecessor", duration=3)
    successor = _activity(conn, "Successor", duration=2)
    _dependency(conn, successor, predecessor, "FS", lag=1)

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 15))
    by_id = {item["id"]: item for item in result["activities"]}
    conn.close()

    assert by_id[successor]["earliest_start"] == date(2026, 10, 20)
    assert by_id[successor]["earliest_finish"] == date(2026, 10, 21)



def test_backward_pass_uses_actual_start_of_in_progress_successor(tmp_path):
    conn = connect(tmp_path / "started-successor-ss.db")
    _project(conn)
    predecessor = _activity(
        conn, "Not started predecessor", "2026-10-16", "2026-10-17",
        duration=2, quantity=10,
    )
    successor = _activity(
        conn, "Already started successor", "2026-10-01", "2026-10-30",
        duration=30, quantity=10, daily_target=1,
    )
    _actual(conn, successor, "2026-10-10", 1)
    _dependency(conn, successor, predecessor, "SS")

    result = calculate_dynamic_critical_path(conn, as_of=date(2026, 10, 15))
    by_id = {item["id"]: item for item in result["activities"]}
    conn.close()

    assert by_id[successor]["forecast_status"] == "IN_PROGRESS"
    assert by_id[predecessor]["total_float_days"] < 0
    assert any(
        item["relation"] == "SS"
        for item in by_id[successor]["dependency_violations"]
    )
