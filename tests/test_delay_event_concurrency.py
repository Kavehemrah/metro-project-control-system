from datetime import date

from app.db import connect
from app.services.delay_event_concurrency import analyze_delay_event_concurrency
from app.services.delay_events import create_delay_event
from app.services.schedule_baseline import create_schedule_baseline


def _project(conn):
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Concurrency test')")


def _activity(conn, row_no, title, start="2099-01-01", finish="2099-01-03"):
    duration = (date.fromisoformat(finish) - date.fromisoformat(start)).days + 1
    return conn.execute(
        """
        INSERT INTO activity(
            project_id,row_no,title,quantity,remaining_qty,start_date,finish_date,duration_days
        ) VALUES(1,?,?,?,?,?,?,?)
        """,
        (row_no, title, 100, 100, start, finish, duration),
    ).lastrowid


def _event(
    conn,
    title,
    activity_id,
    baseline_id,
    start_date,
    end_date,
    assessed_days=2,
):
    return create_delay_event(
        conn,
        1,
        {
            "title": title,
            "description": "رویداد آزمایشی",
            "cause_category": "دسترسی به جبهه کار",
            "responsible_party": "نامشخص",
            "affected_activity_id": activity_id,
            "impact_baseline_id": baseline_id,
            "impact_mode": "DURATION_EXTENSION",
            "start_date": start_date,
            "end_date": end_date,
            "notice_date": None,
            "notice_reference": "",
            "evidence_reference": "گزارش روزانه",
            "claimed_impact_days": assessed_days,
            "assessed_impact_days": assessed_days,
            "approved_eot_days": None,
            "status": "مستندشده",
            "assessment_notes": "",
        },
    )


def test_concurrency_detects_overlap_and_compares_independent_tia_without_adding_days(tmp_path):
    conn = connect(tmp_path / "concurrency-overlap.db")
    _project(conn)
    first_activity = _activity(conn, 1, "ریل‌گذاری")
    second_activity = _activity(conn, 2, "تنظیم خط")
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-event update")
    first = _event(
        conn, "عدم تحویل جبهه اول", first_activity, baseline_id,
        "2099-01-02", "2099-01-05", 2,
    )
    second = _event(
        conn, "محدودیت دسترسی دوم", second_activity, baseline_id,
        "2099-01-04", "2099-01-06", 2,
    )

    report = analyze_delay_event_concurrency(conn, 1)
    conn.close()

    assert report["overlap_pair_count"] == 1
    pair = report["pairs"][0]
    assert (pair["event_a_id"], pair["event_b_id"]) == (first, second)
    assert pair["overlap_start"] == date(2099, 1, 4)
    assert pair["overlap_end"] == date(2099, 1, 5)
    assert pair["overlap_calendar_days"] == 2
    assert pair["event_a_tia_days"] == 2
    assert pair["event_b_tia_days"] == 2
    assert pair["classification"] == "POTENTIAL_CONCURRENT_SCHEDULE_IMPACT"
    assert report["overlap_windows"][0]["event_ids"] == [first, second]
    assert "با هم جمع نمی‌شوند" in report["qualification"]


def test_concurrency_flags_overlapping_events_on_the_same_activity_for_reconciliation(tmp_path):
    conn = connect(tmp_path / "concurrency-same-activity.db")
    _project(conn)
    activity_id = _activity(conn, 1, "بتن‌ریزی اسلب")
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-event update")
    _event(conn, "عدم تحویل بتن", activity_id, baseline_id,
           "2099-01-02", "2099-01-05", 2)
    _event(conn, "توقف پمپ", activity_id, baseline_id,
           "2099-01-04", "2099-01-06", 3)

    report = analyze_delay_event_concurrency(conn, 1)
    conn.close()

    assert report["overlap_pair_count"] == 1
    assert report["pairs"][0]["same_affected_activity"] is True
    assert report["pairs"][0]["classification"] == (
        "SAME_ACTIVITY_OVERLAP_REQUIRES_RECONCILIATION"
    )


def test_concurrency_does_not_compare_independent_tia_from_different_baselines(tmp_path):
    conn = connect(tmp_path / "concurrency-baselines.db")
    _project(conn)
    first_activity = _activity(conn, 1, "ریل‌گذاری")
    second_activity = _activity(conn, 2, "تنظیم خط")
    conn.commit()
    first_baseline = create_schedule_baseline(conn, 1, "Update A")
    second_baseline = create_schedule_baseline(conn, 1, "Update B")
    _event(conn, "رویداد اول", first_activity, first_baseline,
           "2099-01-02", "2099-01-05", 2)
    _event(conn, "رویداد دوم", second_activity, second_baseline,
           "2099-01-04", "2099-01-06", 2)

    report = analyze_delay_event_concurrency(conn, 1)
    conn.close()

    assert report["overlap_pair_count"] == 1
    assert report["pairs"][0]["same_baseline"] is False
    assert report["pairs"][0]["classification"] == "NON_COMPARABLE_BASELINES"


def test_concurrency_windows_split_when_active_event_set_changes(tmp_path):
    conn = connect(tmp_path / "concurrency-windows.db")
    _project(conn)
    activities = [
        _activity(conn, 1, "فعالیت A"),
        _activity(conn, 2, "فعالیت B"),
        _activity(conn, 3, "فعالیت C"),
    ]
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-event update")
    _event(conn, "رویداد A", activities[0], baseline_id,
           "2099-01-01", "2099-01-04", 1)
    _event(conn, "رویداد B", activities[1], baseline_id,
           "2099-01-03", "2099-01-06", 1)
    _event(conn, "رویداد C", activities[2], baseline_id,
           "2099-01-05", "2099-01-08", 1)

    report = analyze_delay_event_concurrency(conn, 1)
    conn.close()

    assert report["overlap_pair_count"] == 2
    assert [
        (window["start_date"], window["end_date"], len(window["event_ids"]))
        for window in report["overlap_windows"]
    ] == [
        (date(2099, 1, 3), date(2099, 1, 4), 2),
        (date(2099, 1, 5), date(2099, 1, 6), 2),
    ]


def test_open_event_uses_as_of_date_as_provisional_end_of_overlap(tmp_path):
    conn = connect(tmp_path / "concurrency-open-event.db")
    _project(conn)
    first_activity = _activity(conn, 1, "ریل‌گذاری")
    second_activity = _activity(conn, 2, "تنظیم خط")
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-event update")
    _event(conn, "رویداد باز", first_activity, baseline_id,
           "2099-01-02", None, 2)
    _event(conn, "رویداد دوم", second_activity, baseline_id,
           "2099-01-04", "2099-01-08", 2)

    report = analyze_delay_event_concurrency(
        conn, 1, as_of=date(2099, 1, 6)
    )
    conn.close()

    assert report["overlap_pair_count"] == 1
    assert report["pairs"][0]["overlap_start"] == date(2099, 1, 4)
    assert report["pairs"][0]["overlap_end"] == date(2099, 1, 6)
    assert report["pairs"][0]["overlap_calendar_days"] == 3
