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
    assert dialog.table.item(0, 7).text() == "2"
    dialog.close()
    app.processEvents()
