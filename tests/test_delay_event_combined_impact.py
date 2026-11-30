from datetime import date

from app.db import connect
from app.services.delay_event_combined_impact import analyze_delay_event_combined_impact
from app.services.delay_events import create_delay_event
from app.services.schedule_baseline import create_schedule_baseline


def _project(conn):
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Combined TIA test')")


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


def _event(
    conn,
    title,
    activity_id,
    baseline_id,
    start_date="2099-01-02",
    end_date="2099-01-05",
    assessed_days=2,
    impact_mode="DURATION_EXTENSION",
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
            "impact_mode": impact_mode,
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


def test_combined_tia_propagates_two_overlapping_events_through_one_dependency_chain(tmp_path):
    conn = connect(tmp_path / "combined-chain.db")
    _project(conn)
    first_activity = _activity(conn, 1, "ریل‌گذاری", "2099-01-01", "2099-01-03")
    second_activity = _activity(conn, 2, "تنظیم خط", "2099-01-04", "2099-01-05")
    conn.execute(
        """
        INSERT INTO activity_dependency(
            project_id,activity_id,predecessor_activity_id,relation_type,lag_days
        ) VALUES(1,?,?,'finish_to_start',0)
        """,
        (second_activity, first_activity),
    )
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-window update")
    first = _event(conn, "عدم تحویل ریل", first_activity, baseline_id)
    second = _event(conn, "محدودیت تنظیم", second_activity, baseline_id)

    report = analyze_delay_event_combined_impact(conn, [first, second])
    conn.close()

    assert report["overlap_start"] == date(2099, 1, 2)
    assert report["overlap_end"] == date(2099, 1, 5)
    assert report["pre_event_project_finish"] == date(2099, 1, 5)
    assert report["combined_project_finish"] == date(2099, 1, 9)
    assert report["combined_net_project_impact_scheduled_days"] == 4
    assert report["sum_of_individual_project_impacts_days"] == 4
    assert report["non_additive_difference_days"] == 0
    assert len(report["activity_impacts"]) == 2


def test_combined_tia_does_not_add_parallel_path_effects_twice(tmp_path):
    conn = connect(tmp_path / "combined-parallel.db")
    _project(conn)
    first_activity = _activity(conn, 1, "مسیر اول", "2099-01-01", "2099-01-05")
    second_activity = _activity(conn, 2, "مسیر دوم", "2099-01-01", "2099-01-05")
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-window update")
    first = _event(conn, "توقف مسیر اول", first_activity, baseline_id)
    second = _event(conn, "توقف مسیر دوم", second_activity, baseline_id)

    report = analyze_delay_event_combined_impact(conn, [first, second])
    conn.close()

    assert report["sum_of_individual_project_impacts_days"] == 4
    assert report["combined_net_project_impact_scheduled_days"] == 2
    assert report["non_additive_difference_days"] == 2
    assert report["additional_effect_beyond_largest_individual_days"] == 0


def test_combined_tia_rejects_multiple_overlapping_events_assigned_to_same_activity(tmp_path):
    conn = connect(tmp_path / "combined-same-activity.db")
    _project(conn)
    activity = _activity(conn, 1, "بتن‌ریزی اسلب", "2099-01-01", "2099-01-05")
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-window update")
    first = _event(conn, "عدم تأمین بتن", activity, baseline_id)
    second = _event(conn, "خرابی پمپ", activity, baseline_id)

    try:
        analyze_delay_event_combined_impact(conn, [first, second])
    except ValueError as error:
        assert "چند رویداد هم‌زمان به یک فعالیت" in str(error)
    else:
        raise AssertionError("same-activity overlapping events must not be added blindly")
    finally:
        conn.close()


def test_combined_tia_rejects_events_using_different_baselines(tmp_path):
    conn = connect(tmp_path / "combined-different-baselines.db")
    _project(conn)
    first_activity = _activity(conn, 1, "ریل‌گذاری", "2099-01-01", "2099-01-05")
    second_activity = _activity(conn, 2, "تنظیم خط", "2099-01-01", "2099-01-05")
    conn.commit()
    first_baseline = create_schedule_baseline(conn, 1, "Update A")
    second_baseline = create_schedule_baseline(conn, 1, "Update B")
    first = _event(conn, "رویداد اول", first_activity, first_baseline)
    second = _event(conn, "رویداد دوم", second_activity, second_baseline)

    try:
        analyze_delay_event_combined_impact(conn, [first, second])
    except ValueError as error:
        assert "یک خط مبنای به‌روزرسانی‌شده مشترک" in str(error)
    else:
        raise AssertionError("mixed baselines must not be combined")
    finally:
        conn.close()


def test_combined_tia_rejects_events_without_a_common_overlap_window(tmp_path):
    conn = connect(tmp_path / "combined-no-overlap.db")
    _project(conn)
    first_activity = _activity(conn, 1, "ریل‌گذاری", "2099-01-01", "2099-01-05")
    second_activity = _activity(conn, 2, "تنظیم خط", "2099-01-01", "2099-01-05")
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-window update")
    first = _event(
        conn, "رویداد اول", first_activity, baseline_id,
        "2099-01-02", "2099-01-03",
    )
    second = _event(
        conn, "رویداد دوم", second_activity, baseline_id,
        "2099-01-04", "2099-01-05",
    )

    try:
        analyze_delay_event_combined_impact(conn, [first, second])
    except ValueError as error:
        assert "بازه هم‌پوشانی مشترک ندارند" in str(error)
    else:
        raise AssertionError("non-overlapping events must be analyzed in separate windows")
    finally:
        conn.close()


def test_combined_tia_applies_start_delay_on_multiple_distinct_activities(tmp_path):
    conn = connect(tmp_path / "combined-start-delay.db")
    _project(conn)
    first_activity = _activity(conn, 1, "تأمین جبهه", "2099-01-01", "2099-01-03")
    second_activity = _activity(conn, 2, "تجهیز ماشین‌آلات", "2099-01-01", "2099-01-03")
    conn.commit()
    baseline_id = create_schedule_baseline(conn, 1, "Pre-window update")
    first = _event(
        conn, "عدم تحویل جبهه", first_activity, baseline_id,
        impact_mode="START_DELAY",
    )
    second = _event(
        conn, "عدم استقرار ماشین‌آلات", second_activity, baseline_id,
        impact_mode="START_DELAY",
    )

    report = analyze_delay_event_combined_impact(conn, [first, second])
    conn.close()

    assert report["combined_net_project_impact_scheduled_days"] == 2
    assert all(event["impact_mode"] == "START_DELAY" for event in report["events"])
