from datetime import date

from app.db import connect
from app.services.forecast import calculate_schedule


def _add_activity(conn, title, start, finish, quantity=10):
    duration = (date.fromisoformat(finish) - date.fromisoformat(start)).days + 1
    return conn.execute(
        """
        INSERT INTO activity(
            project_id,title,quantity,remaining_qty,baseline_actual_qty,actual_qty,
            start_date,finish_date,duration_days,daily_target,source
        ) VALUES(1,?,?,?,0,0,?,?,?,2,'MANUAL')
        """,
        (title, quantity, quantity, start, finish, duration),
    ).lastrowid


def test_overdue_unstarted_activity_has_no_fabricated_forecast_finish(tmp_path):
    conn = connect(tmp_path / "overdue-unstarted.db")
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Overdue test')")
    _add_activity(conn, "Overdue work", "2026-10-01", "2026-10-05")

    result = calculate_schedule(conn, 1, as_of=date(2026, 10, 10), persist=False)
    conn.close()

    activity = result["activities"][0]
    assert activity["forecast_status"] == "NOT_STARTED_OVERDUE"
    assert activity["forecast_start"] is None
    assert activity["forecast_finish"] is None
    assert activity["overdue_days"] == 5
    assert activity["delay_days"] == 5


def test_successor_is_blocked_when_unstarted_predecessor_has_unknown_finish(tmp_path):
    conn = connect(tmp_path / "blocked-successor.db")
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Blocked successor test')")
    predecessor = _add_activity(conn, "Predecessor", "2026-10-01", "2026-10-05")
    successor = _add_activity(conn, "Successor", "2026-10-06", "2026-10-08")
    conn.execute(
        """
        INSERT INTO activity_dependency(
            project_id,activity_id,predecessor_activity_id,relation_type,lag_days,source
        ) VALUES(1,?,?,'finish_to_start',0,'MANUAL')
        """,
        (successor, predecessor),
    )

    result = calculate_schedule(conn, 1, as_of=date(2026, 10, 10), persist=False)
    conn.close()

    activities = {item["title"]: item for item in result["activities"]}
    assert activities["Predecessor"]["forecast_status"] == "NOT_STARTED_OVERDUE"
    assert activities["Successor"]["forecast_status"] == "BLOCKED_BY_UNKNOWN_PREDECESSOR"
    assert activities["Successor"]["forecast_start"] is None
    assert activities["Successor"]["forecast_finish"] is None
