from datetime import date

from PySide6.QtCore import Qt, QRectF
from PySide6.QtGui import QColor, QFont, QPainter, QPen, QBrush
from PySide6.QtWidgets import (
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QLabel,
    QPushButton,
    QFrame,
    QScrollArea,
    QTableWidget,
    QTableWidgetItem,
    QHeaderView,
)
from .db import connect, get_active_project_id
from .services.control import critical_activities, project_progress_summary
from .services.dates import format_date
from .theme import ACCENT, BG as THEME_BG, MUTED as THEME_MUTED, NAV, TEXT as THEME_TEXT, font_family

NAVY = NAV
BLUE = ACCENT
GREEN = "#17866B"
ORANGE = "#C57A16"
RED = "#C84D45"
BG = THEME_BG
TEXT = THEME_TEXT
MUTED = THEME_MUTED


def money(value):
    return f"{value / 1e9:,.2f} B"


def _clear_layout(layout):
    while layout.count():
        item = layout.takeAt(0)
        widget = item.widget()
        if widget is not None:
            widget.hide()
            widget.setParent(None)
            widget.deleteLater()
            continue

        child_layout = item.layout()
        if child_layout is not None:
            _clear_layout(child_layout)
            child_layout.deleteLater()


def card(title, value, subtitle="", accent=BLUE):
    frame = QFrame()
    frame.setObjectName("card")
    frame.setStyleSheet(
        f"QFrame#card{{background:white;border:1px solid #DDE6E2;"
        f"border-radius:8px;border-top:3px solid {accent};}}"
    )
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(16, 12, 16, 12)
    layout.setSpacing(3)
    frame.setMinimumHeight(104)

    title_label = QLabel(title)
    title_label.setStyleSheet(f"color:{MUTED};font-size:12px;")
    value_label = QLabel(value)
    value_label.setStyleSheet(
        f"color:{accent};font-size:25px;font-weight:700;"
    )
    subtitle_label = QLabel(subtitle)
    subtitle_label.setStyleSheet(f"color:{MUTED};font-size:10px;")

    layout.addWidget(title_label)
    layout.addWidget(value_label)
    layout.addWidget(subtitle_label)
    return frame


class MiniChart(QWidget):
    def __init__(self, values, labels, title):
        super().__init__()
        self.values = values
        self.labels = labels
        self.title = title
        self.setMinimumHeight(210)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.Antialiasing)
        rect = self.rect()
        painter.fillRect(rect, QColor("white"))

        painter.setPen(QPen(QColor("#DDE5EC")))
        for index in range(5):
            y = 48 + index * (rect.height() - 75) / 4
            painter.drawLine(20, y, rect.width() - 18, y)

        painter.setPen(QPen(QColor(TEXT)))
        painter.setFont(QFont(font_family(), 11, QFont.Bold))
        painter.drawText(18, 26, self.title)

        max_value = max(self.values) or 1
        points = []
        for index, value in enumerate(self.values):
            x = 35 + index * (rect.width() - 70) / max(1, len(self.values) - 1)
            y = 48 + (rect.height() - 85) * (1 - value / max_value)
            points.append((x, y))

        painter.setPen(QPen(QColor(BLUE), 3))
        for first, second in zip(points, points[1:]):
            painter.drawLine(first[0], first[1], second[0], second[1])

        painter.setBrush(QBrush(QColor(BLUE)))
        painter.setPen(Qt.NoPen)
        for (x, y), label in zip(points, self.labels):
            painter.drawEllipse(QRectF(x - 4, y - 4, 8, 8))
            painter.setPen(QColor(MUTED))
            painter.setFont(QFont(font_family(), 9))
            painter.drawText(
                x - 25,
                rect.height() - 12,
                50,
                16,
                Qt.AlignCenter,
                label,
            )
            painter.setPen(Qt.NoPen)


class Dashboard(QWidget):
    def __init__(self, project_id=None, on_navigate=None, on_open_activity=None, on_open_risk_action=None):
        super().__init__()
        if project_id is None:
            conn = connect()
            try:
                self.project_id = get_active_project_id(conn)
            finally:
                conn.close()
        else:
            self.project_id = int(project_id)
        self.on_navigate = on_navigate
        self.on_open_activity = on_open_activity
        self.on_open_risk_action = on_open_risk_action
        self.setLayoutDirection(Qt.RightToLeft)
        page_layout = QVBoxLayout(self)
        page_layout.setContentsMargins(0, 0, 0, 0)
        self.scroll_area = QScrollArea()
        self.scroll_area.setWidgetResizable(True)
        self.scroll_area.setFrameShape(QFrame.NoFrame)
        self.content = QWidget()
        self.content.setLayoutDirection(Qt.RightToLeft)
        self.content_layout = QVBoxLayout(self.content)
        self.scroll_area.setWidget(self.content)
        page_layout.addWidget(self.scroll_area)
        self.build()

    def build(self):
        root = self.content_layout
        _clear_layout(root)

        conn = connect()
        project = conn.execute(
            "SELECT * FROM project WHERE id=?", (self.project_id,)
        ).fetchone()
        kpi = conn.execute(
            "SELECT * FROM kpi WHERE project_id=? ORDER BY id DESC LIMIT 1",
            (self.project_id,),
        ).fetchone()
        months = conn.execute(
            "SELECT * FROM monthly_finance WHERE project_id=? ORDER BY id",
            (self.project_id,),
        ).fetchall()
        activities = critical_activities(conn, self.project_id, limit=6)
        risks = conn.execute(
            "SELECT * FROM risk WHERE project_id=? ORDER BY score DESC",
            (self.project_id,),
        ).fetchall()
        discrepancies = conn.execute(
            """
            SELECT * FROM discrepancy
            WHERE project_id=?
            ORDER BY CASE severity
                WHEN 'HIGH' THEN 0
                WHEN 'MEDIUM' THEN 1
                ELSE 2
            END, id
            """,
            (self.project_id,),
        ).fetchall()
        live_progress = project_progress_summary(conn, self.project_id)
        actual_finance = conn.execute(
            """
            SELECT
                COALESCE(SUM(CASE WHEN entry_type='REVENUE' THEN amount ELSE 0 END), 0) AS revenue,
                COALESCE(SUM(CASE WHEN entry_type='COST' THEN amount ELSE 0 END), 0) AS cost,
                COUNT(*) AS entry_count
            FROM actual_finance_entry
            WHERE project_id=? AND source='MANUAL'
            """,
            (self.project_id,),
        ).fetchone()
        as_of = date.today().isoformat()
        overdue_actions_count = conn.execute(
            """
            SELECT COUNT(*)
            FROM risk_action
            WHERE project_id=? AND status<>'انجام‌شده' AND due_date<?
            """,
            (self.project_id, as_of),
        ).fetchone()[0]
        overdue_actions = conn.execute(
            """
            SELECT
                action.id AS action_id,
                action.risk_id,
                action.title AS action_title,
                action.responsible,
                action.due_date,
                action.status,
                risk.title AS risk_title,
                risk.score AS risk_score
            FROM risk_action AS action
            JOIN risk ON risk.id=action.risk_id
                   AND risk.project_id=action.project_id
            WHERE action.project_id=?
              AND action.status<>'انجام‌شده'
              AND action.due_date<?
            ORDER BY action.due_date, risk.score DESC, action.id
            LIMIT 8
            """,
            (self.project_id, as_of),
        ).fetchall()
        conn.close()

        reference_progress = float(kpi["physical_progress"] or 0) if kpi else 0.0
        physical_actual = (
            live_progress["progress_pct"] / 100.0
            if live_progress["progress_pct"] is not None
            else reference_progress
        )
        actual_revenue = float(actual_finance["revenue"] or 0)
        actual_cost = float(actual_finance["cost"] or 0)
        actual_net = actual_revenue - actual_cost

        root.setContentsMargins(22, 20, 22, 24)
        root.setSpacing(16)

        header = QHBoxLayout()
        title = QLabel(project["name"])
        title.setStyleSheet(
            f"font-size:22px;font-weight:700;color:{TEXT};"
        )
        period = QLabel(project["period_label"])
        period.setStyleSheet(f"color:{MUTED};")
        header.addWidget(title)
        header.addStretch()
        header.addWidget(period)
        root.addLayout(header)

        if self.on_navigate is not None:
            quick_actions = QHBoxLayout()
            quick_actions.setSpacing(8)
            for label, page_index in [
                ("برنامه اجرایی", 1),
                ("ثبت عملکرد روزانه", 2),
                ("برآورد فعالیت", 4),
                ("ریسک‌ها", 8),
            ]:
                button = QPushButton(label)
                button.setObjectName("dashboardQuickAction")
                button.setMinimumHeight(36)
                button.clicked.connect(
                    lambda checked=False, target=page_index: self.on_navigate(target)
                )
                quick_actions.addWidget(button, 1)
            root.addLayout(quick_actions)

        cards = QHBoxLayout()
        cards.setSpacing(12)
        cards.addWidget(
            card(
                "پیشرفت وزنی فعالیت‌ها",
                f"{physical_actual * 100:.2f}%",
                f"پوشش {live_progress['weighted_activity_count']}/{live_progress['activity_count']} فعالیت؛ مرجع Excel {reference_progress * 100:.2f}%",
                BLUE,
            )
        )
        cards.addWidget(
            card(
                "درآمد دو ماهه",
                money(kpi["revenue"]),
                "مرجع خلاصه Excel؛ کارکرد + تعدیل + سایر",
                GREEN,
            )
        )
        cards.addWidget(
            card(
                "هزینه دو ماهه",
                money(kpi["cost"]),
                "مبنای خلاصه Excel",
                RED,
            )
        )
        cards.addWidget(
            card(
                "بالانس مالی",
                money(kpi["balance"]),
                "محاسبه از خلاصه Excel",
                BLUE,
            )
        )
        root.addLayout(cards)

        actual_cards = QHBoxLayout()
        actual_cards.setSpacing(12)
        actual_cards.addWidget(
            card(
                "درآمد ثبت‌شده دستی",
                money(actual_revenue),
                "دفتر مالی دستی؛ ممکن است کامل نباشد",
                GREEN,
            )
        )
        actual_cards.addWidget(
            card(
                "هزینه ثبت‌شده دستی",
                money(actual_cost),
                "فقط رکوردهای ثبت‌شده؛ نه کل هزینه قطعی",
                RED,
            )
        )
        actual_cards.addWidget(
            card(
                "خالص ثبت‌شده دستی",
                money(actual_net),
                f"{actual_finance['entry_count']} رکورد مالی دستی",
                BLUE,
            )
        )
        root.addLayout(actual_cards)

        workflow_toggle = QPushButton("نمایش راهنمای گردش کار")
        workflow_toggle.setObjectName("workflowGuideToggle")
        workflow_toggle.setCheckable(True)
        workflow_toggle.setChecked(False)
        workflow_toggle.setToolTip("نمایش یا پنهان‌کردن توضیح مراحل گردش کار پروژه")
        workflow_frame = QFrame()
        workflow_frame.setObjectName("workflowGuidePanel")
        workflow_frame.setVisible(False)
        workflow_frame.setStyleSheet(
            "QFrame{background:#F3F7F9;border:1px solid #D8E4E9;border-radius:8px;}"
        )
        workflow_toggle.toggled.connect(
            lambda expanded: (
                workflow_frame.setVisible(expanded),
                workflow_toggle.setText(
                    "بستن راهنمای گردش کار" if expanded else "نمایش راهنمای گردش کار"
                ),
            )
        )
        root.addWidget(workflow_toggle)
        workflow_layout = QVBoxLayout(workflow_frame)
        workflow_layout.setContentsMargins(16, 12, 16, 12)
        workflow_layout.setSpacing(6)
        workflow_title = QLabel("گردش کار اجرایی پروژه")
        workflow_title.setStyleSheet(f"font-size:16px;font-weight:700;color:{TEXT};border:0;")
        workflow_layout.addWidget(workflow_title)
        workflow_steps = [
            ("برنامه‌ریزی", "فعالیت‌ها، مقادیر کل، تاریخ‌ها و پیش‌نیازها را در برنامه اجرایی کنترل کن."),
            ("ثبت اجرا", "مقدار واقعی اجراشده را همراه تاریخ و توضیح در عملکرد روزانه ثبت کن؛ برنامه و واقعیت را جدا نگه دار."),
            ("برآورد و تأمین", "هزینه و نیاز هر فعالیت را برآورد کن و ظرفیت ماشین‌آلات، نیروی انسانی و مصالح را بررسی کن."),
            ("کنترل و پیگیری", "انحراف‌ها، ریسک‌ها و گزارش‌ها را بررسی کن و برای موارد مهم اقدام اصلاحی تعریف کن."),
        ]
        for step_title, step_text in workflow_steps:
            line = QLabel(f"<b>{step_title}</b> — {step_text}")
            line.setWordWrap(True)
            line.setStyleSheet(f"color:{TEXT};border:0;padding:2px;")
            workflow_layout.addWidget(line)
        root.addWidget(workflow_frame)

        charts = QHBoxLayout()
        charts.addWidget(
            MiniChart(
                [reference_progress * 100, physical_actual * 100],
                ["Excel", "زنده"],
                "مقایسه پیشرفت مرجع و فعالیت‌ها (%)",
            )
        )
        charts.addWidget(
            MiniChart(
                [month["revenue"] / 1e9 for month in months] or [0],
                [str(month["month"]) for month in months] or ["-"],
                "درآمد دوره‌ها (میلیارد ریال)",
            )
        )
        root.addLayout(charts)

        activity_frame = QFrame()
        activity_frame.setStyleSheet("background:white;border:1px solid #E4EAF0;border-radius:8px;")
        activity_layout = QVBoxLayout(activity_frame)
        activity_heading = QLabel("مهم‌ترین فعالیت‌های نیازمند اقدام")
        activity_heading.setStyleSheet(f"font-size:15px;font-weight:700;color:{TEXT};")
        activity_layout.addWidget(activity_heading)
        if self.on_open_activity is not None:
            activity_hint = QLabel(
                "برای باز کردن پرونده و سوابق همان فعالیت، روی ردیف آن دوبار کلیک کن."
            )
            activity_hint.setStyleSheet(f"color:{MUTED};font-size:10px;")
            activity_layout.addWidget(activity_hint)

        activity_table = QTableWidget()
        activity_table.setColumnCount(6)
        activity_table.setHorizontalHeaderLabels(
            ["اولویت", "فعالیت", "جبهه کاری", "پیشرفت", "مانده", "علت پیگیری"]
        )
        activity_table.horizontalHeader().setStretchLastSection(True)
        activity_table.verticalHeader().setVisible(False)
        activity_table.setEditTriggers(QTableWidget.NoEditTriggers)
        activity_table.setAlternatingRowColors(True)
        activity_table.setSelectionBehavior(QTableWidget.SelectRows)
        activity_table.setShowGrid(False)
        activity_table.setWordWrap(False)
        activity_table.setMinimumHeight(220)
        activity_table.verticalHeader().setDefaultSectionSize(36)
        self.activity_table = activity_table
        activity_table.cellDoubleClicked.connect(self._open_activity_from_dashboard)
        activity_table.setRowCount(max(1, len(activities)))
        activity_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeToContents)
        activity_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.Stretch)
        activity_table.horizontalHeader().setSectionResizeMode(5, QHeaderView.Stretch)

        if not activities:
            activity_table.setItem(0, 0, QTableWidgetItem("فعالیت بحرانی یا نیازمند پیگیری ثبت نشده است"))
            activity_table.setSpan(0, 0, 1, 6)
        else:
            for row, activity in enumerate(activities):
                values = [
                    activity["priority_label"],
                    activity["title"],
                    activity["zone"],
                    f"{activity['physical_progress_pct']:.1f}%",
                    f"{activity['remaining_qty']:,.2f}",
                    activity["reason"],
                ]
                for column, value in enumerate(values):
                    cell = QTableWidgetItem(str(value))
                    if column == 0:
                        cell.setData(Qt.UserRole, int(activity["id"]))
                        cell.setForeground(QColor(RED if activity["priority"] == 3 else ORANGE))
                        cell.setFont(QFont(font_family(), 9, QFont.Bold))
                    activity_table.setItem(row, column, cell)
        activity_layout.addWidget(activity_table)
        root.addWidget(activity_frame)

        overdue_frame = QFrame()
        overdue_frame.setStyleSheet(
            "background:white;border:1px solid #E4EAF0;border-radius:8px;"
        )
        overdue_layout = QVBoxLayout(overdue_frame)
        overdue_heading = QLabel(
            f"اقدامات اصلاحی معوق  |  {overdue_actions_count} مورد"
        )
        overdue_heading.setStyleSheet(
            f"font-size:15px;font-weight:700;color:{RED if overdue_actions_count else TEXT};"
        )
        overdue_layout.addWidget(overdue_heading)
        if self.on_open_risk_action is not None:
            overdue_hint = QLabel(
                "برای رفتن به همان ریسک و اقدام، روی ردیف موردنظر دوبار کلیک کن."
            )
            overdue_hint.setStyleSheet(f"color:{MUTED};font-size:10px;")
            overdue_layout.addWidget(overdue_hint)

        self.overdue_actions_table = QTableWidget()
        self.overdue_actions_table.setColumnCount(5)
        self.overdue_actions_table.setHorizontalHeaderLabels(
            ["ریسک", "اقدام اصلاحی", "مسئول", "مهلت", "وضعیت"]
        )
        self.overdue_actions_table.horizontalHeader().setSectionResizeMode(
            QHeaderView.ResizeToContents
        )
        self.overdue_actions_table.horizontalHeader().setSectionResizeMode(
            1, QHeaderView.Stretch
        )
        self.overdue_actions_table.verticalHeader().setVisible(False)
        self.overdue_actions_table.setEditTriggers(QTableWidget.NoEditTriggers)
        self.overdue_actions_table.setSelectionBehavior(QTableWidget.SelectRows)
        self.overdue_actions_table.setAlternatingRowColors(True)
        self.overdue_actions_table.setShowGrid(False)
        self.overdue_actions_table.setWordWrap(False)
        self.overdue_actions_table.verticalHeader().setDefaultSectionSize(36)
        self.overdue_actions_table.setMinimumHeight(150)
        self.overdue_actions_table.cellDoubleClicked.connect(
            self._open_overdue_risk_action
        )
        self.overdue_actions_table.setRowCount(max(1, len(overdue_actions)))
        if not overdue_actions:
            empty_actions = QTableWidgetItem("اقدام اصلاحی معوقی ثبت نشده است")
            self.overdue_actions_table.setItem(0, 0, empty_actions)
            self.overdue_actions_table.setSpan(0, 0, 1, 5)
        else:
            for row, action in enumerate(overdue_actions):
                values = [
                    action["risk_title"],
                    action["action_title"],
                    action["responsible"],
                    format_date(action["due_date"]),
                    f"{action['status']} — معوق",
                ]
                for column, value in enumerate(values):
                    item = QTableWidgetItem(str(value or ""))
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    if column == 0:
                        item.setData(Qt.UserRole, int(action["action_id"]))
                        item.setData(Qt.UserRole + 1, int(action["risk_id"]))
                    if column == 4:
                        item.setForeground(QColor(RED))
                    self.overdue_actions_table.setItem(row, column, item)
        overdue_layout.addWidget(self.overdue_actions_table)
        if overdue_actions_count > len(overdue_actions):
            more_label = QLabel(
                f"نمایش {len(overdue_actions)} مورد از {overdue_actions_count} اقدام معوق"
            )
            more_label.setStyleSheet(f"color:{MUTED};font-size:10px;")
            overdue_layout.addWidget(more_label)
        root.addWidget(overdue_frame)

        lower = QHBoxLayout()
        lower.setSpacing(14)

        risk_frame = QFrame()
        risk_frame.setStyleSheet("background:white;border:1px solid #E4EAF0;border-radius:8px;")
        risk_layout = QVBoxLayout(risk_frame)
        risk_heading = QLabel("ریسک‌های فعال")
        risk_heading.setStyleSheet(f"font-size:15px;font-weight:700;color:{TEXT};")
        risk_layout.addWidget(risk_heading)

        risk_table = QTableWidget()
        risk_table.setColumnCount(3)
        risk_table.setHorizontalHeaderLabels(["ریسک", "امتیاز", "اقدام"])
        risk_table.verticalHeader().setVisible(False)
        risk_table.setEditTriggers(QTableWidget.NoEditTriggers)
        risk_table.setAlternatingRowColors(True)
        risk_table.setSelectionBehavior(QTableWidget.SelectRows)
        risk_table.setShowGrid(False)
        risk_table.setWordWrap(False)
        risk_table.verticalHeader().setDefaultSectionSize(36)
        risk_table.setRowCount(max(1, min(5, len(risks))))

        if not risks:
            risk_table.setItem(0, 0, QTableWidgetItem("ریسکی ثبت نشده است"))
            risk_table.setSpan(0, 0, 1, 3)
        else:
            for row, risk in enumerate(risks[:5]):
                values = [risk["title"], risk["score"], risk["action"]]
                for column, value in enumerate(values):
                    risk_table.setItem(
                        row,
                        column,
                        QTableWidgetItem(str(value)),
                    )

        risk_layout.addWidget(risk_table)
        lower.addWidget(risk_frame, 3)

        discrepancy_frame = QFrame()
        discrepancy_frame.setStyleSheet("background:white;border:1px solid #E4EAF0;border-radius:8px;")
        discrepancy_layout = QVBoxLayout(discrepancy_frame)
        discrepancy_heading = QLabel("مغایرت‌های سیستم")
        discrepancy_heading.setStyleSheet(f"font-size:15px;font-weight:700;color:{TEXT};")
        discrepancy_layout.addWidget(discrepancy_heading)

        if not discrepancies:
            empty = QLabel("مغایرتی ثبت نشده است")
            empty.setStyleSheet(f"color:{MUTED};font-weight:600;")
            discrepancy_layout.addWidget(empty)
        else:
            for discrepancy in discrepancies:
                severity = str(discrepancy["severity"] or "").upper()
                accent = RED if severity == "HIGH" else ORANGE
                title_label = QLabel(
                    f"• [{severity or 'INFO'}] {discrepancy['title'] or 'مغایرت بدون عنوان'}"
                )
                title_label.setStyleSheet(f"color:{accent};font-weight:700;")
                title_label.setWordWrap(True)
                discrepancy_layout.addWidget(title_label)

                detail_text = str(discrepancy["detail"] or "").strip()
                if detail_text:
                    detail_label = QLabel(detail_text)
                    detail_label.setWordWrap(True)
                    detail_label.setTextInteractionFlags(Qt.TextSelectableByMouse)
                    detail_label.setStyleSheet(
                        f"color:{TEXT};padding-right:14px;padding-bottom:5px;"
                    )
                    discrepancy_layout.addWidget(detail_label)

        discrepancy_layout.addStretch()
        lower.addWidget(discrepancy_frame, 2)

        root.addLayout(lower)

    def _open_activity_from_dashboard(self, row, _column):
        if self.on_open_activity is None or row < 0:
            return
        first_cell = self.activity_table.item(row, 0)
        activity_id = first_cell.data(Qt.UserRole) if first_cell is not None else None
        if activity_id is not None:
            self.on_open_activity(int(activity_id))

    def _open_overdue_risk_action(self, row, _column):
        if self.on_open_risk_action is None or row < 0:
            return
        first_cell = self.overdue_actions_table.item(row, 0)
        if first_cell is None:
            return
        action_id = first_cell.data(Qt.UserRole)
        risk_id = first_cell.data(Qt.UserRole + 1)
        if action_id is not None and risk_id is not None:
            self.on_open_risk_action(int(risk_id), int(action_id))
