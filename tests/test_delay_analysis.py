from datetime import date

from app.db import connect
from app.services.delay_analysis import analyze_project_delay
from app.services.schedule_baseline import create_schedule_baseline


def _project(conn):
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Delay analysis test')")


def _activity(conn, title, start, finish, quantity=10, daily_target=2):
    return conn.execute(
        """
        INSERT INTO activity(
            project_id,row_no,title,quantity,remaining_qty,baseline_actual_qty,
            actual_qty,start_date,finish_date,duration_days,daily_target,source
        ) VALUES(1,1,?,?,?,0,0,?,?,?,?,'MANUAL')
        """,
        (
            title, quantity, quantity, start, finish,
            (date.fromisoformat(finish) - date.fromisoformat(start)).days + 1,
            daily_target,
        ),
    ).lastrowid


def _actual(conn, activity_id, actual_date, quantity):
    conn.execute(
        """
        INSERT INTO activity_daily_actual(activity_id,actual_date,quantity,source)
        VALUES(?,?,?,'MANUAL')
        """,
        (activity_id, actual_date, quantity),
    )


def test_completed_late_activity_is_reported_against_immutable_baseline(tmp_path):
    conn = connect(tmp_path / "completed-late.db")
    _project(conn)
    activity = _activity(conn, "Completed track", "2026-10-01", "2026-10-05")
    baseline_id = create_schedule_baseline(conn, 1, "Approved")
    conn.commit()
    _actual(conn, activity, "2026-10-08", 10)
    conn.commit()

    report = analyze_project_delay(conn, baseline_id, as_of=date(2026, 10, 8))
    item = report["activities"][0]
    conn.close()

    assert report["baseline_project_finish"] == date(2026, 10, 5)
    assert item["actual_finish"] == date(2026, 10, 8)
    assert item["finish_variance_calendar_days"] == 3
    assert item["delay_signal"] == "COMPLETED_LATE"
    assert item["responsibility_assessment"] == "NOT_ASSESSED"


def test_in_progress_activity_reports_remaining_work_forecast_variance(tmp_path):
    conn = connect(tmp_path / "in-progress-late.db")
    _project(conn)
    activity = _activity(
        conn, "Ongoing track", "2026-10-01", "2026-10-05",
        quantity=50, daily_target=10,
    )
    baseline_id = create_schedule_baseline(conn, 1, "Approved")
    conn.commit()
    _actual(conn, activity, "2026-10-04", 10)
    conn.commit()

    report = analyze_project_delay(conn, baseline_id, as_of=date(2026, 10, 8))
    item = report["activities"][0]
    conn.close()

    assert item["forecast_status"] == "IN_PROGRESS"
    assert item["earliest_finish"] == date(2026, 10, 12)
    assert item["finish_variance_calendar_days"] == 7
    assert item["delay_signal"] == "REMAINING_WORK_FORECAST_LATE"


def test_unknown_overdue_activity_keeps_project_finish_indeterminate(tmp_path):
    conn = connect(tmp_path / "unknown-delay.db")
    _project(conn)
    _activity(conn, "Overdue without start", "2026-10-01", "2026-10-05")
    baseline_id = create_schedule_baseline(conn, 1, "Approved")
    conn.commit()

    report = analyze_project_delay(conn, baseline_id, as_of=date(2026, 10, 8))
    item = report["activities"][0]
    conn.close()

    assert report["project_finish_indeterminate"] is True
    assert report["project_finish"] is None
    assert item["delay_signal"] == "NOT_STARTED_OVERDUE"
    assert item["finish_variance_calendar_days"] is None


def test_project_delay_analysis_includes_linked_documented_events(tmp_path):
    from app.services.delay_events import create_delay_event

    conn = connect(tmp_path / "delay-events-linked.db")
    _project(conn)
    activity = _activity(conn, "Track access", "2026-10-01", "2026-10-05")
    baseline_id = create_schedule_baseline(conn, 1, "Approved")
    create_delay_event(
        conn,
        1,
        {
            "title": "عدم تحویل جبهه کاری",
            "description": "ثبت واقعه برای بررسی اثر زمانی",
            "cause_category": "دسترسی به جبهه کار",
            "responsible_party": "نامشخص",
            "affected_activity_id": activity,
            "start_date": "2026-10-02",
            "end_date": "2026-10-04",
            "notice_date": "2026-10-02",
            "notice_reference": "نامه ۲۱",
            "evidence_reference": "صورتجلسه ۸",
            "claimed_impact_days": 3,
            "assessed_impact_days": None,
            "approved_eot_days": None,
            "status": "در دست بررسی",
            "assessment_notes": "",
        },
    )

    report = analyze_project_delay(conn, baseline_id, as_of=date(2026, 10, 3))
    conn.close()

    assert len(report["delay_events"]) == 1
    assert report["activities"][0]["delay_events"][0]["title"] == "عدم تحویل جبهه کاری"
    assert report["activities"][0]["delay_events"][0]["responsible_party"] == "نامشخص"
