import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

import app.modules as modules
from app.db import connect as db_connect
from datetime import date, timedelta

from PySide6.QtCore import Qt

import app.ui as dashboard_ui


def _make_risk_database(path):
    conn = db_connect(path)
    conn.execute(
        "INSERT INTO project(id,name) VALUES(1,'Risk action test')"
    )
    risk_id = conn.execute(
        """
        INSERT INTO risk(
            project_id,category,title,consequence,probability,impact,control,score,action
        ) VALUES(1,'اجرایی','تأخیر تأمین ریل','توقف جبهه کاری',4,5,3,60,'پیگیری تأمین')
        """
    ).lastrowid
    conn.commit()
    conn.close()
    return risk_id


def test_risk_page_creates_edits_completes_and_deletes_corrective_action(
    monkeypatch, tmp_path
):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "risk-action-lifecycle.db"
    risk_id = _make_risk_database(db_path)
    monkeypatch.setattr(modules, "connect", lambda: db_connect(db_path))

    class FakeRecordDialog:
        def __init__(self, title, fields, initial=None, parent=None):
            self.initial = initial or {}

        def exec(self):
            return QDialog.Accepted

        def values(self):
            if self.initial:
                return {
                    "title": "هماهنگی مجدد تأمین‌کننده",
                    "responsible": "مدیر تدارکات",
                    "due_date": "1400/01/15",
                    "status": "انجام‌شده",
                    "completion_date": "1400/01/14",
                    "followup_note": "تأمین‌کننده برنامه حمل را تأیید کرد",
                }
            return {
                "title": "پیگیری برنامه حمل ریل",
                "responsible": "سرپرست تدارکات",
                "due_date": "1400/01/15",
                "status": "باز",
                "completion_date": None,
                "followup_note": "دریافت برنامه قطعی حمل",
            }

    monkeypatch.setattr(modules, "RecordDialog", FakeRecordDialog)
    page = modules.RiskPage(project_id=1)

    assert page.table.rowCount() == 1
    assert page._selected_risk_id() == risk_id
    page.add_corrective_action()

    conn = db_connect(db_path)
    action = conn.execute(
        "SELECT * FROM risk_action WHERE project_id=1 AND risk_id=?",
        (risk_id,),
    ).fetchone()
    conn.close()
    assert action is not None
    assert action["responsible"] == "سرپرست تدارکات"
    assert action["due_date"] == "2021-04-04"
    assert action["status"] == "باز"
    assert page.action_table.rowCount() == 1

    page.action_table.setCurrentCell(0, 0)
    page.edit_corrective_action()

    conn = db_connect(db_path)
    edited = conn.execute(
        "SELECT * FROM risk_action WHERE id=?", (action["id"],)
    ).fetchone()
    conn.close()
    assert edited["status"] == "انجام‌شده"
    assert edited["completion_date"] == "2021-04-03"
    assert edited["updated_at"] >= action["updated_at"]
    assert page.action_table.item(0, 3).text() == "انجام‌شده"

    monkeypatch.setattr(
        QMessageBox, "question", lambda *args, **kwargs: QMessageBox.Yes
    )
    page.action_table.setCurrentCell(0, 0)
    page.delete_corrective_action()

    conn = db_connect(db_path)
    assert conn.execute(
        "SELECT 1 FROM risk_action WHERE id=?", (action["id"],)
    ).fetchone() is None
    conn.close()
    assert page.action_table.rowCount() == 0

    page.close()
    assert app is not None


def test_corrective_actions_are_filtered_by_selected_risk_and_project(
    monkeypatch, tmp_path
):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "risk-action-filter.db"
    conn = db_connect(db_path)
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Project one')")
    conn.execute("INSERT INTO project(id,name) VALUES(2,'Project two')")
    first_risk = conn.execute(
        "INSERT INTO risk(project_id,title,score) VALUES(1,'ریسک اول',80)"
    ).lastrowid
    second_risk = conn.execute(
        "INSERT INTO risk(project_id,title,score) VALUES(1,'ریسک دوم',30)"
    ).lastrowid
    other_project_risk = conn.execute(
        "INSERT INTO risk(project_id,title,score) VALUES(2,'ریسک پروژه دیگر',100)"
    ).lastrowid
    conn.executemany(
        """
        INSERT INTO risk_action(
            project_id,risk_id,title,responsible,due_date,status
        ) VALUES(?,?,?,?,?,?)
        """,
        [
            (1, first_risk, "اقدام اول", "مسئول ۱", "2026-12-20", "باز"),
            (1, second_risk, "اقدام دوم", "مسئول ۲", "2026-12-21", "در حال انجام"),
            (2, other_project_risk, "اقدام خارج پروژه", "مسئول ۳", "2026-12-22", "باز"),
        ],
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(modules, "connect", lambda: db_connect(db_path))
    page = modules.RiskPage(project_id=1)

    assert page._selected_risk_id() == first_risk
    assert page.action_table.rowCount() == 1
    assert page.action_table.item(0, 0).text() == "اقدام اول"

    page.table.setCurrentCell(1, 0)
    assert page._selected_risk_id() == second_risk
    assert page.action_table.rowCount() == 1
    assert page.action_table.item(0, 0).text() == "اقدام دوم"

    page.close()
    assert app is not None


def test_dashboard_lists_only_overdue_open_actions_and_dispatches_selection(
    monkeypatch, tmp_path
):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "dashboard-overdue-risk-actions.db"
    conn = db_connect(db_path)
    conn.execute(
        "INSERT INTO project(id,name,contract_value,period_label) "
        "VALUES(1,'Dashboard overdue actions',100000,'آذر 1405')"
    )
    conn.execute(
        "INSERT INTO project(id,name,contract_value,period_label) "
        "VALUES(2,'Other project',100000,'آذر 1405')"
    )
    conn.execute(
        "INSERT INTO kpi(project_id,physical_progress,revenue,cost,balance,revenue_progress) "
        "VALUES(1,0,1000,600,400,0)"
    )
    risk_id = conn.execute(
        "INSERT INTO risk(project_id,title,score) VALUES(1,'تأخیر تأمین ریل',80)"
    ).lastrowid
    other_risk_id = conn.execute(
        "INSERT INTO risk(project_id,title,score) VALUES(2,'ریسک پروژه دیگر',90)"
    ).lastrowid
    yesterday = (date.today() - timedelta(days=1)).isoformat()
    tomorrow = (date.today() + timedelta(days=1)).isoformat()
    overdue_id = conn.execute(
        """
        INSERT INTO risk_action(
            project_id,risk_id,title,responsible,due_date,status
        ) VALUES(1,?,'پیگیری برنامه حمل','مدیر تدارکات',?,'در حال انجام')
        """,
        (risk_id, yesterday),
    ).lastrowid
    conn.execute(
        """
        INSERT INTO risk_action(
            project_id,risk_id,title,responsible,due_date,status
        ) VALUES(1,?,'اقدام تکمیل‌شده','سرپرست کارگاه',?,'انجام‌شده')
        """,
        (risk_id, yesterday),
    )
    conn.execute(
        """
        INSERT INTO risk_action(
            project_id,risk_id,title,responsible,due_date,status
        ) VALUES(1,?,'اقدام آینده','سرپرست کارگاه',?,'باز')
        """,
        (risk_id, tomorrow),
    )
    conn.execute(
        """
        INSERT INTO risk_action(
            project_id,risk_id,title,responsible,due_date,status
        ) VALUES(2,?,'اقدام پروژه دیگر','مسئول دیگر',?,'باز')
        """,
        (other_risk_id, yesterday),
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(dashboard_ui, "connect", lambda: db_connect(db_path))
    opened = []
    page = dashboard_ui.Dashboard(
        project_id=1,
        on_open_risk_action=lambda selected_risk, selected_action: opened.append(
            (selected_risk, selected_action)
        ),
    )

    assert page.overdue_actions_table.rowCount() == 1
    assert page.overdue_actions_table.item(0, 0).text() == "تأخیر تأمین ریل"
    assert page.overdue_actions_table.item(0, 1).text() == "پیگیری برنامه حمل"
    assert page.overdue_actions_table.item(0, 2).text() == "مدیر تدارکات"
    assert page.overdue_actions_table.item(0, 4).text() == "در حال انجام — معوق"
    first_cell = page.overdue_actions_table.item(0, 0)
    assert first_cell.data(Qt.UserRole) == overdue_id
    assert first_cell.data(Qt.UserRole + 1) == risk_id

    page.overdue_actions_table.cellDoubleClicked.emit(0, 1)
    assert opened == [(risk_id, overdue_id)]

    page.close()
    assert app is not None


def test_risk_page_opens_the_risk_and_corrective_action_selected_from_dashboard(
    monkeypatch, tmp_path
):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "risk-page-dashboard-selection.db"
    conn = db_connect(db_path)
    conn.execute("INSERT INTO project(id,name) VALUES(1,'Risk selection test')")
    first_risk = conn.execute(
        "INSERT INTO risk(project_id,title,score) VALUES(1,'ریسک اول',90)"
    ).lastrowid
    target_risk = conn.execute(
        "INSERT INTO risk(project_id,title,score) VALUES(1,'ریسک دوم',60)"
    ).lastrowid
    conn.execute(
        """
        INSERT INTO risk_action(
            project_id,risk_id,title,responsible,due_date,status
        ) VALUES(1,?,'اقدام غیرهدف','مسئول ۱','2026-12-10','باز')
        """,
        (first_risk,),
    )
    target_action = conn.execute(
        """
        INSERT INTO risk_action(
            project_id,risk_id,title,responsible,due_date,status
        ) VALUES(1,?,'اقدام هدف','مسئول ۲','2026-12-11','باز')
        """,
        (target_risk,),
    ).lastrowid
    conn.commit()
    conn.close()

    monkeypatch.setattr(modules, "connect", lambda: db_connect(db_path))
    page = modules.RiskPage(project_id=1)

    assert page.open_corrective_action(target_risk, target_action) is True
    assert page._selected_risk_id() == target_risk
    selected_action = page._selected_action()
    assert selected_action["id"] == target_action
    assert page.action_table.currentRow() == 0
    assert page.action_table.item(0, 0).text() == "اقدام هدف"

    page.close()
    assert app is not None
