from app.db import connect
from app.services.delay_events import (
    create_delay_event,
    list_delay_event_history,
    list_delay_events,
    update_delay_event,
)


def _project_and_activity(conn):
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Delay event test')")
    activity_id = conn.execute(
        """
        INSERT INTO activity(project_id,row_no,title,quantity,remaining_qty)
        VALUES(1,1,'ریل‌گذاری تونل ۴',100,100)
        """
    ).lastrowid
    conn.commit()
    return activity_id


def _values(activity_id=None):
    return {
        "title": "عدم تحویل جبهه کاری",
        "description": "جبهه کاری در تاریخ مقرر تحویل نشد.",
        "cause_category": "دسترسی به جبهه کار",
        "responsible_party": "کارفرما",
        "affected_activity_id": activity_id,
        "start_date": "1405/07/01",
        "end_date": "1405/07/05",
        "notice_date": "1405/07/02",
        "notice_reference": "نامه ۱۲۳",
        "evidence_reference": "صورتجلسه کارگاهی ۴۵",
        "claimed_impact_days": 5,
        "assessed_impact_days": None,
        "approved_eot_days": None,
        "status": "باز",
        "assessment_notes": "",
    }


def test_delay_event_create_update_and_append_only_history(tmp_path):
    conn = connect(tmp_path / "delay-events.db")
    activity_id = _project_and_activity(conn)

    event_id = create_delay_event(conn, 1, _values(activity_id))
    events = list_delay_events(conn, 1)
    assert len(events) == 1
    assert events[0]["activity_title"] == "ریل‌گذاری تونل ۴"
    assert events[0]["start_date"] == "2026-09-23"

    revised = _values(activity_id)
    revised["responsible_party"] = "مشاور"
    revised["status"] = "در دست بررسی"
    revised["assessed_impact_days"] = 3
    update_delay_event(conn, 1, event_id, revised)

    history = list_delay_event_history(conn, 1, event_id)
    conn.close()

    assert [row["action"] for row in history] == ["CREATED", "UPDATED"]
    assert '"responsible_party": "کارفرما"' in history[0]["snapshot_json"]
    assert '"responsible_party": "مشاور"' in history[1]["snapshot_json"]


def test_delay_event_rejects_activity_from_another_project(tmp_path):
    conn = connect(tmp_path / "delay-events-project-check.db")
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Project 1')")
    conn.execute("INSERT INTO project(id,name) VALUES(2,'Project 2')")
    activity_id = conn.execute(
        "INSERT INTO activity(project_id,title) VALUES(2,'Other project activity')"
    ).lastrowid
    conn.commit()

    try:
        create_delay_event(conn, 1, _values(activity_id))
    except ValueError as error:
        assert "متعلق به این پروژه نیست" in str(error)
    else:
        raise AssertionError("Cross-project activity assignment must be rejected")
    finally:
        conn.close()


def test_delay_event_rejects_end_date_before_start_date(tmp_path):
    conn = connect(tmp_path / "delay-events-date-check.db")
    _project_and_activity(conn)
    values = _values()
    values["start_date"] = "2026-10-10"
    values["end_date"] = "2026-10-09"

    try:
        create_delay_event(conn, 1, values)
    except ValueError as error:
        assert "قبل از تاریخ شروع" in str(error)
    else:
        raise AssertionError("Invalid event date range must be rejected")
    finally:
        conn.close()


def test_delay_event_update_persists_pre_event_baseline_and_impact_mode(tmp_path):
    from app.services.schedule_baseline import create_schedule_baseline

    conn = connect(tmp_path / "delay-event-baseline-update.db")
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Project with baseline')")
    activity_id = conn.execute(
        """
        INSERT INTO activity(project_id,row_no,title,start_date,finish_date,duration_days)
        VALUES(1,1,'Track work','2099-01-01','2099-01-05',5)
        """
    ).lastrowid
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-event update")
    values = _values(activity_id)
    values["start_date"] = "2099-01-02"
    values["end_date"] = "2099-01-03"
    event_id = create_delay_event(conn, 1, values)

    revised = _values(activity_id)
    revised["start_date"] = "2099-01-02"
    revised["end_date"] = "2099-01-03"
    revised["impact_baseline_id"] = baseline_id
    revised["impact_mode"] = "START_DELAY"
    update_delay_event(conn, 1, event_id, revised)
    record = conn.execute(
        "SELECT impact_baseline_id, impact_mode FROM delay_event WHERE id=?",
        (event_id,),
    ).fetchone()
    conn.close()

    assert record["impact_baseline_id"] == baseline_id
    assert record["impact_mode"] == "START_DELAY"
