import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication

from app.db import connect as db_connect
import app.modules as modules
from app.services.delay_events import create_delay_event


def test_delay_event_register_dialog_loads_events_and_activity_link(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "delay-event-ui.db"
    conn = db_connect(db_path)
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Delay event UI')")
    activity_id = conn.execute(
        "INSERT INTO activity(project_id,row_no,title) VALUES(1,7,'بتن‌ریزی اسلب')"
    ).lastrowid
    create_delay_event(
        conn,
        1,
        {
            "title": "عدم تحویل جبهه",
            "description": "شرح رویداد",
            "cause_category": "دسترسی به جبهه کار",
            "responsible_party": "نامشخص",
            "affected_activity_id": activity_id,
            "start_date": "2026-10-01",
            "end_date": "2026-10-02",
            "notice_date": None,
            "notice_reference": "",
            "evidence_reference": "صورتجلسه ۱",
            "claimed_impact_days": 2,
            "assessed_impact_days": None,
            "approved_eot_days": None,
            "status": "باز",
            "assessment_notes": "",
        },
    )
    conn.close()
    monkeypatch.setattr(modules, "connect", lambda: db_connect(db_path))

    dialog = modules.DelayEventRegisterDialog(1)
    assert dialog.table.rowCount() == 1
    assert dialog.table.item(0, 1).text() == "عدم تحویل جبهه"
    assert dialog.table.item(0, 2).text() == "بتن‌ریزی اسلب"
    assert dialog.table.item(0, 3).text() == "—"
    assert dialog.table.item(0, 4).text() == "افزایش مدت فعالیت"
    assert dialog.table.item(0, 9).text() == "2"
    dialog.close()
    app.processEvents()


def test_delay_event_impact_dialog_displays_net_project_effect():
    app = QApplication.instance() or QApplication([])
    from datetime import date

    report = {
        "event_title": "عدم تحویل جبهه",
        "affected_activity_title": "ریل‌گذاری",
        "impact_mode_label": "تعویق شروع فعالیت",
        "applied_impact_days": 3,
        "baseline_name": "به‌روزرسانی پیش از رویداد",
        "baseline_created_at": "2026-11-30 10:00:00",
        "pre_event_project_finish": date(2026, 12, 10),
        "impacted_project_finish": date(2026, 12, 13),
        "net_project_impact_scheduled_days": 3,
        "net_project_impact_calendar_days": 3,
        "float_absorbed_days": 2,
        "qualification": "تحلیل سناریویی است و مسئولیت قراردادی را اثبات نمی‌کند.",
        "rounding_note": "بدون گرد کردن.",
        "activity_impacts": [
            {
                "title": "ریل‌گذاری",
                "before_finish": date(2026, 12, 5),
                "after_finish": date(2026, 12, 8),
                "finish_shift_days": 3,
                "critical_before": False,
                "critical_after": True,
            }
        ],
    }
    dialog = modules.DelayEventImpactDialog(report)
    assert dialog.table.rowCount() == 1
    assert dialog.table.item(0, 0).text() == "ریل‌گذاری"
    assert dialog.table.item(0, 3).text() == "3"
    dialog.close()
    app.processEvents()


def test_delay_event_concurrency_dialog_displays_overlap_windows_and_pair_results():
    app = QApplication.instance() or QApplication([])
    from datetime import date

    report = {
        "as_of": date(2099, 1, 10),
        "event_count": 2,
        "overlap_pair_count": 1,
        "overlap_window_count": 1,
        "excluded_rejected_count": 0,
        "unresolved_events": [],
        "qualification": "گزارش غربالگری است و مسئولیت قراردادی را تعیین نمی‌کند.",
        "overlap_windows": [
            {
                "start_date": date(2099, 1, 4),
                "end_date": date(2099, 1, 5),
                "calendar_days": 2,
                "events": [
                    {"id": 1, "title": "عدم تحویل جبهه", "activity_title": "ریل‌گذاری"},
                    {"id": 2, "title": "محدودیت دسترسی", "activity_title": "تنظیم خط"},
                ],
            }
        ],
        "pairs": [
            {
                "event_a_id": 1,
                "event_a_title": "عدم تحویل جبهه",
                "event_a_activity": "ریل‌گذاری",
                "event_b_id": 2,
                "event_b_title": "محدودیت دسترسی",
                "event_b_activity": "تنظیم خط",
                "overlap_start": date(2099, 1, 4),
                "overlap_end": date(2099, 1, 5),
                "overlap_calendar_days": 2,
                "event_a_tia_days": 2,
                "event_b_tia_days": 2,
                "classification": "POTENTIAL_CONCURRENT_SCHEDULE_IMPACT",
                "note": "نیازمند تحلیل ترکیبی زمان‌مند است.",
            }
        ],
    }

    dialog = modules.DelayEventConcurrencyDialog(report)
    assert dialog.window_table.rowCount() == 1
    assert dialog.window_table.item(0, 2).text() == "2"
    assert "ریل‌گذاری" in dialog.window_table.item(0, 3).text()
    assert dialog.pair_table.rowCount() == 1
    assert dialog.pair_table.item(0, 4).text() == "2 / 2"
    assert dialog.pair_table.item(0, 5).text() == "اثر بالقوه هم‌زمان بر پایان پروژه"
    dialog.close()
    app.processEvents()
