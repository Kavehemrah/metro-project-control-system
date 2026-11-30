from datetime import date

from app.db import connect
from app.services.delay_event_impact import analyze_delay_event_impact
from app.services.delay_events import create_delay_event
from app.services.schedule_baseline import create_schedule_baseline


def _project(conn):
    conn.execute("INSERT INTO project(id,name) VALUES(1,'TIA test')")


def _activity(conn, row_no, title, start, finish):
    duration = (date.fromisoformat(finish) - date.fromisoformat(start)).days + 1
    return conn.execute(
        """
        INSERT INTO activity(
            project_id,row_no,title,quantity,remaining_qty,start_date,finish_date,duration_days
        ) VALUES(1,?,?,?,?,?,?,?)
        """,
        (row_no, title, 100, 100, start, finish, duration),
    ).lastrowid


def _event(conn, activity_id, baseline_id, start_date, assessed_days, impact_mode="DURATION_EXTENSION"):
    return create_delay_event(
        conn,
        1,
        {
            "title": "عدم تحویل جبهه کاری",
            "description": "رویداد آزمایشی",
            "cause_category": "دسترسی به جبهه کار",
            "responsible_party": "نامشخص",
            "affected_activity_id": activity_id,
            "impact_baseline_id": baseline_id,
            "impact_mode": impact_mode,
            "start_date": start_date,
            "end_date": start_date,
            "notice_date": None,
            "notice_reference": "نامه TIA",
            "evidence_reference": "صورتجلسه TIA",
            "claimed_impact_days": assessed_days,
            "assessed_impact_days": assessed_days,
            "approved_eot_days": None,
            "status": "مستندشده",
            "assessment_notes": "",
        },
    )


def test_tia_propagates_assessed_event_impact_through_finish_to_start_chain(tmp_path):
    conn = connect(tmp_path / "tia-chain.db")
    _project(conn)
    first = _activity(conn, 1, "تحویل جبهه", "2099-01-01", "2099-01-03")
    second = _activity(conn, 2, "اجرای روسازی", "2099-01-04", "2099-01-05")
    conn.execute(
        """
        INSERT INTO activity_dependency(
            project_id,activity_id,predecessor_activity_id,relation_type,lag_days
        ) VALUES(1,?,?, 'finish_to_start',0)
        """,
        (second, first),
    )
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-event update")
    event_id = _event(conn, first, baseline_id, "2099-01-02", 2)

    report = analyze_delay_event_impact(conn, event_id)
    conn.close()

    assert report["pre_event_project_finish"] == date(2099, 1, 5)
    assert report["impacted_project_finish"] == date(2099, 1, 7)
    assert report["net_project_impact_scheduled_days"] == 2
    assert report["float_absorbed_days"] == 0
    assert report["affected_activity_finish_shift_days"] == 2
    assert any(row["title"] == "اجرای روسازی" and row["finish_shift_days"] == 2
               for row in report["activity_impacts"])


def test_tia_reports_event_impact_absorbed_by_available_network_float(tmp_path):
    conn = connect(tmp_path / "tia-float.db")
    _project(conn)
    affected = _activity(conn, 1, "فعالیت دارای شناوری", "2099-01-01", "2099-01-03")
    _activity(conn, 2, "مسیر طولانی‌تر", "2099-01-01", "2099-01-05")
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-event update")
    event_id = _event(conn, affected, baseline_id, "2099-01-02", 2)

    report = analyze_delay_event_impact(conn, event_id)
    conn.close()

    assert report["pre_event_project_finish"] == date(2099, 1, 5)
    assert report["impacted_project_finish"] == date(2099, 1, 5)
    assert report["net_project_impact_scheduled_days"] == 0
    assert report["float_absorbed_days"] == 2
    assert report["affected_activity_id"] == affected


def test_tia_rejects_baseline_created_after_event_started(tmp_path):
    conn = connect(tmp_path / "tia-late-baseline.db")
    _project(conn)
    activity = _activity(conn, 1, "فعالیت", "2020-01-01", "2020-01-05")
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Late baseline")
    event_id = _event(conn, activity, baseline_id, "2020-01-02", 2)

    try:
        analyze_delay_event_impact(conn, event_id)
    except ValueError as error:
        assert "باید پیش از تاریخ شروع رویداد" in str(error)
    else:
        raise AssertionError("TIA must reject a baseline captured after the event")
    finally:
        conn.close()


def test_tia_requires_assessed_impact_not_only_claimed_days(tmp_path):
    conn = connect(tmp_path / "tia-unassessed.db")
    _project(conn)
    activity = _activity(conn, 1, "فعالیت", "2099-01-01", "2099-01-05")
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-event update")
    event_id = _event(conn, activity, baseline_id, "2099-01-02", 0)
    conn.execute(
        "UPDATE delay_event SET assessed_impact_days=NULL WHERE id=?",
        (event_id,),
    )
    conn.commit()

    try:
        analyze_delay_event_impact(conn, event_id)
    except ValueError as error:
        assert "ابتدا اثر زمانی رویداد" in str(error)
    else:
        raise AssertionError("TIA must require an assessed event impact")
    finally:
        conn.close()


def test_tia_can_model_delay_to_activity_start(tmp_path):
    conn = connect(tmp_path / "tia-start-delay.db")
    _project(conn)
    first = _activity(conn, 1, "تحویل جبهه", "2099-01-01", "2099-01-03")
    second = _activity(conn, 2, "اجرای روسازی", "2099-01-04", "2099-01-05")
    conn.execute(
        """
        INSERT INTO activity_dependency(
            project_id,activity_id,predecessor_activity_id,relation_type,lag_days
        ) VALUES(1,?,?, 'finish_to_start',0)
        """,
        (second, first),
    )
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-event update")
    event_id = _event(
        conn, first, baseline_id, "2099-01-02", 2, impact_mode="START_DELAY"
    )

    report = analyze_delay_event_impact(conn, event_id)
    conn.close()

    assert report["impact_mode"] == "START_DELAY"
    assert report["net_project_impact_scheduled_days"] == 2
    assert report["impacted_project_finish"] == date(2099, 1, 7)
