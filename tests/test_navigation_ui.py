import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QApplication, QFrame, QListWidget, QPushButton

import main
import app.modules as modules
import app.ui as ui
from app.db import connect as db_connect


def test_sidebar_navigation_groups_pages_without_changing_their_indices():
    app = QApplication.instance() or QApplication([])
    side = QListWidget()

    page_rows = main.populate_sidebar(side)

    assert set(page_rows) == set(range(11))
    assert len(page_rows) == 11

    headings = [
        side.item(row)
        for row in range(side.count())
        if side.item(row).data(Qt.UserRole) is None
    ]
    assert [item.text() for item in headings] == [
        "نمای کلی",
        "برنامه و اجرا",
        "برآورد و امور مالی",
        "منابع و پشتیبانی",
        "کنترل و گزارش",
        "مدیریت سامانه",
    ]
    assert all(not (item.flags() & Qt.ItemIsSelectable) for item in headings)

    for page_index, row in page_rows.items():
        assert side.item(row).data(Qt.UserRole) == page_index

    assert app is not None


def test_dashboard_quick_actions_navigate_to_the_expected_pages(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "dashboard-quick-actions.db"
    conn = db_connect(db_path)
    conn.execute(
        "INSERT INTO project(id,name,contract_value,period_label) "
        "VALUES(1,'Dashboard quick actions',100000,'مهر 1405')"
    )
    conn.execute(
        "INSERT INTO kpi(project_id,physical_progress,revenue,cost,balance,revenue_progress) "
        "VALUES(1,0,1000,600,400,0)"
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(ui, "connect", lambda: db_connect(db_path))
    visited_pages = []
    page = ui.Dashboard(project_id=1, on_navigate=visited_pages.append)

    buttons = {
        button.text(): button
        for button in page.findChildren(QPushButton, "dashboardQuickAction")
    }
    expected = {
        "برنامه اجرایی": 1,
        "ثبت عملکرد روزانه": 2,
        "برآورد فعالیت": 4,
        "ریسک‌ها": 8,
    }
    assert set(buttons) == set(expected)

    for label, page_index in expected.items():
        buttons[label].click()
        assert visited_pages[-1] == page_index

    page.close()
    assert app is not None


def test_dashboard_critical_activity_opens_its_activity_workspace(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "dashboard-open-activity.db"
    conn = db_connect(db_path)
    conn.execute(
        "INSERT INTO project(id,name,contract_value,period_label) "
        "VALUES(1,'Dashboard activity navigation',100000,'مهر 1405')"
    )
    conn.execute(
        "INSERT INTO kpi(project_id,physical_progress,revenue,cost,balance,revenue_progress) "
        "VALUES(1,0,1000,600,400,0)"
    )
    activity_id = conn.execute(
        """
        INSERT INTO activity(
            project_id,row_no,position,zone,title,unit,quantity,remaining_qty,
            progress,delay_days,status,source
        ) VALUES(1,7,'تونل ۴','خط شرقی','بتن‌ریزی اسلب','مترمکعب',100,75,
                 0.25,4,'CRITICAL','MANUAL')
        """
    ).lastrowid
    conn.commit()
    conn.close()

    monkeypatch.setattr(ui, "connect", lambda: db_connect(db_path))
    opened_activities = []
    page = ui.Dashboard(project_id=1, on_open_activity=opened_activities.append)

    assert page.activity_table.rowCount() == 1
    assert page.activity_table.item(0, 0).data(Qt.UserRole) == activity_id
    page.activity_table.cellDoubleClicked.emit(0, 1)
    assert opened_activities == [activity_id]

    page.close()
    assert app is not None



def test_settings_page_distinguishes_excel_import_backup_and_restore_actions():
    app = QApplication.instance() or QApplication([])
    page = modules.SettingsPage(lambda: None)

    assert page.findChild(QFrame, "excelImportCard") is not None
    assert page.findChild(QFrame, "backupCard") is not None
    assert page.findChild(QFrame, "restoreCard") is not None

    import_button = page.findChild(QPushButton, "primaryAction")
    backup_button = page.findChild(QPushButton, "secondaryAction")
    restore_button = page.findChild(QPushButton, "dangerAction")

    assert import_button is not None
    assert import_button.text() == "انتخاب و ورود فایل Excel"
    assert backup_button is not None
    assert backup_button.text() == "تهیه نسخه پشتیبان از دیتابیس"
    assert restore_button is not None
    assert restore_button.text() == "انتخاب فایل و بازیابی"

    assert "QPushButton#dangerAction" in page.styleSheet()
    page.close()
    assert app is not None


def test_dashboard_workflow_guide_is_collapsed_until_requested(monkeypatch, tmp_path):
    app = QApplication.instance() or QApplication([])
    db_path = tmp_path / "dashboard-workflow-guide.db"
    conn = db_connect(db_path)
    conn.execute(
        "INSERT INTO project(id,name,contract_value,period_label) "
        "VALUES(1,'Dashboard workflow guide',100000,'مهر 1405')"
    )
    conn.execute(
        "INSERT INTO kpi(project_id,physical_progress,revenue,cost,balance,revenue_progress) "
        "VALUES(1,0,1000,600,400,0)"
    )
    conn.commit()
    conn.close()

    monkeypatch.setattr(ui, "connect", lambda: db_connect(db_path))
    page = ui.Dashboard(project_id=1)
    guide = page.findChild(QFrame, "workflowGuidePanel")
    toggle = page.findChild(QPushButton, "workflowGuideToggle")

    assert guide is not None
    assert toggle is not None
    assert guide.isHidden()
    assert toggle.text() == "نمایش راهنمای گردش کار"

    toggle.click()
    assert not guide.isHidden()
    assert toggle.text() == "بستن راهنمای گردش کار"

    toggle.click()
    assert guide.isHidden()
    assert toggle.text() == "نمایش راهنمای گردش کار"

    page.close()
    assert app is not None
