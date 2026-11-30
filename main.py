import sys
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QMainWindow,
    QStackedWidget,
    QVBoxLayout,
    QWidget,
)
from PySide6.QtCore import Qt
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
        side.addItems(
            [
                "۰ | داشبورد",
                "۱ | برنامه اجرایی",
                "۲ | عملکرد روزانه",
                "۳ | کنترل مالی",
                "۴ | برآورد فعالیت",
                "۵ | ماشین‌آلات",
                "۶ | نیروی انسانی",
                "۷ | مصالح و انبار",
                "۸ | ریسک‌ها",
                "۹ | گزارش‌ها",
                "۱۰ | تنظیمات و Excel",
            ]
        )

        stack = QStackedWidget()
        self.stack = stack
        self.dashboard = Dashboard(self.project_id)
        stack.addWidget(self.dashboard)
        stack.addWidget(ActivityPage("برنامه اجرایی", project_id=self.project_id))
        stack.addWidget(ActivityPage("پیشرفت فیزیکی", progress_only=True, project_id=self.project_id))
        stack.addWidget(FinancePage(self.project_id))
        stack.addWidget(ActivityCostResourcePage(self.project_id))
        stack.addWidget(ResourcePage("منابع و ماشین‌آلات", "ماشین‌آلات", project_id=self.project_id))
        stack.addWidget(ResourcePage("نیروی انسانی", "نیروی انسانی", project_id=self.project_id))
        stack.addWidget(ResourcePage("مصالح و انبار", "مصالح", project_id=self.project_id))
        stack.addWidget(RiskPage(self.project_id))
        stack.addWidget(ReportsPage(self.project_id))
        stack.addWidget(SettingsPage(self.refresh_data))

        side.currentRowChanged.connect(stack.setCurrentIndex)
        side.currentRowChanged.connect(self.refresh_dashboard_if_selected)
        side.setCurrentRow(0)

        lay.addWidget(sidebar)
        lay.addWidget(stack)
        self.setCentralWidget(root)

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
