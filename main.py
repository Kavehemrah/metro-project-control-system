import sys
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import Qt
from PySide6.QtGui import QColor, QFont
from app.db import get_active_project_id, seed
from app.theme import NAV, apply_theme
from app.ui import Dashboard
from app.modules import (
    ActivityPage,
    ActivityCostResourcePage,
    FinancePage,
    ReportsPage,
    ResourcePage,
    RiskPage,
    SettingsPage,
)


NAVIGATION_GROUPS = (
    ("نمای کلی", (("داشبورد", 0),)),
    ("برنامه و اجرا", (("برنامه اجرایی", 1), ("عملکرد روزانه", 2))),
    ("برآورد و امور مالی", (("کنترل مالی", 3), ("برآورد فعالیت", 4))),
    ("منابع و پشتیبانی", (("ماشین‌آلات", 5), ("نیروی انسانی", 6), ("مصالح و انبار", 7))),
    ("کنترل و گزارش", (("ریسک‌ها", 8), ("گزارش‌ها", 9))),
    ("مدیریت سامانه", (("تنظیمات و Excel", 10),)),
)


def populate_sidebar(side):
    """Add non-selectable group headings and preserve page indices in item data."""
    page_rows = {}
    for group_title, pages in NAVIGATION_GROUPS:
        heading = QListWidgetItem(group_title)
        heading.setFlags(Qt.ItemIsEnabled)
        heading.setForeground(QColor("#A9C6BD"))
        heading.setFont(QFont("Segoe UI", 9, QFont.Bold))
        heading.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
        side.addItem(heading)

        for page_title, page_index in pages:
            item = QListWidgetItem(page_title)
            item.setData(Qt.UserRole, page_index)
            side.addItem(item)
            page_rows[page_index] = side.count() - 1
    return page_rows


class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        application = QApplication.instance()
        if application is not None:
            apply_theme(application)
        self.setWindowTitle("Metro Project Control System")
        self.resize(1440, 880)
        self.setMinimumSize(1080, 700)
        self.setLayoutDirection(Qt.RightToLeft)
        self.project_id = get_active_project_id()

        root = QWidget()
        root.setObjectName("mainRoot")
        lay = QHBoxLayout(root)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)

        side = QListWidget()
        side.setObjectName("sidebar")
        side.setFixedWidth(236)
        side.setSpacing(2)
        side.setUniformItemSizes(True)

        sidebar = QWidget()
        sidebar.setFixedWidth(236)
        sidebar.setStyleSheet(f"background:{NAV};")
        sidebar_layout = QVBoxLayout(sidebar)
        sidebar_layout.setContentsMargins(13, 20, 13, 16)
        sidebar_layout.setSpacing(12)
        brand = QLabel("مترو | کنترل پروژه")
        brand.setStyleSheet("color:white;font-size:15pt;font-weight:700;padding:5px 9px;")
        brand.setWordWrap(True)
        subtitle = QLabel("مدیریت و پایش عملیات")
        subtitle.setStyleSheet(f"color:#B4CBC3;font-size:9pt;padding:0 9px 10px;")
        sidebar_layout.addWidget(brand)
        sidebar_layout.addWidget(subtitle)
        sidebar_layout.addWidget(side, 1)
        self.navigation_rows = populate_sidebar(side)
        self.navigation_list = side

        stack = QStackedWidget()
        self.stack = stack
        self.dashboard = Dashboard(
            self.project_id,
            on_navigate=self.navigate_to_page,
            on_open_activity=self.open_activity_from_dashboard,
            on_open_risk_action=self.open_risk_action_from_dashboard,
        )
        stack.addWidget(self.dashboard)
        stack.addWidget(ActivityPage("برنامه اجرایی", project_id=self.project_id))
        self.progress_page = ActivityPage(
            "پیشرفت فیزیکی", progress_only=True, project_id=self.project_id
        )
        stack.addWidget(self.progress_page)
        stack.addWidget(FinancePage(self.project_id))
        stack.addWidget(ActivityCostResourcePage(self.project_id))
        stack.addWidget(ResourcePage("منابع و ماشین‌آلات", "ماشین‌آلات", project_id=self.project_id))
        stack.addWidget(ResourcePage("نیروی انسانی", "نیروی انسانی", project_id=self.project_id))
        stack.addWidget(ResourcePage("مصالح و انبار", "مصالح", project_id=self.project_id))
        self.risk_page = RiskPage(self.project_id)
        stack.addWidget(self.risk_page)
        stack.addWidget(ReportsPage(self.project_id))
        stack.addWidget(SettingsPage(self.refresh_data))

        side.currentRowChanged.connect(self.navigate_to_row)
        side.setCurrentRow(self.navigation_rows[0])

        lay.addWidget(sidebar)
        lay.addWidget(stack)
        self.setCentralWidget(root)

    def navigate_to_page(self, page_index):
        row = self.navigation_rows.get(int(page_index))
        if row is not None:
            self.navigation_list.setCurrentRow(row)

    def open_activity_from_dashboard(self, activity_id):
        self.navigate_to_page(2)
        self.progress_page.open_workspace(activity_id=int(activity_id))

    def open_risk_action_from_dashboard(self, risk_id, action_id):
        """Route the dashboard shortcut to the exact risk and corrective action."""
        self.navigate_to_page(8)
        self.risk_page.open_corrective_action(
            risk_id=int(risk_id),
            action_id=int(action_id),
        )

    def navigate_to_row(self, row):
        if row < 0:
            return
        item = self.navigation_list.item(row)
        page_index = item.data(Qt.UserRole)
        if page_index is None:
            return
        page_index = int(page_index)
        self.stack.setCurrentIndex(page_index)
        self.refresh_dashboard_if_selected(page_index)

    def refresh_data(self):
        # Excel import affects more than the dashboard and finance summary.
        # Refresh every data page so currently open tables do not remain stale.
        for index in range(self.stack.count()):
            page = self.stack.widget(index)
            if page is self.dashboard:
                page.build()
                continue
            refresh = getattr(page, "refresh", None)
            if callable(refresh):
                refresh()

    def refresh_dashboard_if_selected(self, index):
        if index == 0:
            self.dashboard.build()


if __name__ == "__main__":
    seed()
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())
