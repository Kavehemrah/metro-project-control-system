import csv
import sqlite3
from datetime import date
import zipfile
from pathlib import Path

from openpyxl.utils.exceptions import InvalidFileException
from PySide6.QtCore import QItemSelectionModel, Qt
from PySide6.QtWidgets import (
    QCompleter,
    QComboBox,
    QAbstractItemView,
    QDialog,
    QDialogButtonBox,
    QDoubleSpinBox,
    QFileDialog,
    QFrame,
    QFormLayout,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QInputDialog,
    QPushButton,
    QSpinBox,
    QScrollArea,
    QTabWidget,
    QTableWidget,
    QTableWidgetItem,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)

from .db import DB_PATH, connect, get_active_project_id
from .services.control import activity_control, update_activity_rollup
from .services.dates import format_date, normalize_date
from .services.forecast import calculate_schedule, forecast_finance
from .services.dynamic_critical_path import calculate_dynamic_critical_path
from .services.delay_analysis import analyze_project_delay
from .services.delay_event_impact import analyze_delay_event_impact
from .services.delay_event_concurrency import analyze_delay_event_concurrency
from .services.delay_event_combined_impact import analyze_delay_event_combined_impact
from .services.delay_events import (
    CAUSE_CATEGORIES,
    EVENT_STATUSES,
    IMPACT_MODES,
    RESPONSIBLE_PARTIES,
    create_delay_event,
    list_delay_event_history,
    list_delay_events,
    update_delay_event,
)
from .services.schedule_analysis import analyze_critical_path
from .services.schedule_baseline import (
    compare_schedule_to_baseline,
    create_schedule_baseline,
    list_schedule_baselines,
)
from .services.work_calendar import count_scheduled_days, project_holidays
from .services.actual_finance import activity_cost_coverage, finance_performance, record_actual
from .services.activity_costs import (
    activity_cost_items,
    activity_resource_forecast,
)
from .ui import BLUE, MUTED, TEXT


def _resolve_project_id(project_id=None):
    """Use the one project context shared by the application."""
    if project_id is not None:
        return int(project_id)
    conn = connect()
    try:
        return get_active_project_id(conn)
    finally:
        conn.close()

from .services.database_safety import (
    create_database_backup,
    restore_database_from_backup,
)


def _configure_table(table, headers):
    table.setColumnCount(len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.horizontalHeader().setStretchLastSection(True)
    table.verticalHeader().setVisible(False)
    table.setEditTriggers(QTableWidget.NoEditTriggers)
    table.setSelectionBehavior(QTableWidget.SelectRows)
    table.setSelectionMode(QTableWidget.SingleSelection)
    table.setAlternatingRowColors(True)
    table.setShowGrid(False)
    table.setWordWrap(False)
    table.setHorizontalScrollMode(QAbstractItemView.ScrollPerPixel)
    table.verticalHeader().setDefaultSectionSize(36)


class _CriticalPathTableItem(QTableWidgetItem):
    def __lt__(self, other):
        left = self.data(Qt.UserRole)
        right = other.data(Qt.UserRole)
        if left is not None and right is not None:
            return left < right
        return self.text() < other.text()


class DynamicCriticalPathDialog(QDialog):
    STATUS_LABELS = {
        "COMPLETED": "تکمیل‌شده",
        "IN_PROGRESS": "در حال اجرا",
        "NOT_STARTED": "شروع‌نشده",
        "RESCHEDULED": "زمان‌بندی مجدد",
        "NOT_STARTED_OVERDUE": "عقب‌افتاده و بدون شروع",
        "BLOCKED_BY_UNKNOWN_PREDECESSOR": "مسدود / پیش‌نیاز نامشخص",
    }
    UNCERTAINTY_LABELS = {
        "OVERDUE_WITHOUT_ACTUAL_START": "فعالیت سررسید گذشته و فاقد شروع واقعی است",
        "BLOCKED_BY_UNKNOWN_PREDECESSOR": "پیش‌نیاز دارای تاریخ پایان نامشخص است",
        "UNKNOWN_PREDECESSOR": "حداقل یک پیش‌نیاز تاریخ پایان نامشخص دارد",
        "COMPLETED_WITHOUT_ACTUAL_FINISH": "تاریخ تکمیل واقعی ثبت نشده است",
        "ACTUAL_START_NOT_RECORDED": "پیشرفت ثبت شده اما تاریخ شروع واقعی موجود نیست",
        "NO_PRODUCTIVITY_BASIS": "نرخ تولید برای برآورد مانده کار موجود نیست",
        "IMPORTED_ACTUAL_WITHOUT_DATED_HISTORY": "پیشرفت تجمعی وارداتی فاقد سوابق تاریخ‌دار است",
    }

    def __init__(self, result, parent=None):
        super().__init__(parent)
        self.setWindowTitle("تحلیل مسیر بحرانی پویا")
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(1420, 760)
        self.rows = list(result.get("activities", []))

        root = QVBoxLayout(self)
        summary = QLabel()
        summary.setWordWrap(True)
        finish = result.get("project_finish")
        known_finish = result.get("known_project_finish")
        if result.get("project_finish_indeterminate"):
            finish_text = (
                "نامشخص؛ حداقل پایان شبکه قابل محاسبه: "
                + (format_date(known_finish) if known_finish else "—")
            )
        else:
            finish_text = format_date(finish) if finish else "—"
        summary.setText(
            f"تاریخ مبنا: {format_date(result.get('as_of'))}    "
            f"پایان پیش‌بینی پروژه: {finish_text}    "
            f"فعالیت بحرانی قطعی: {len(result.get('critical_activity_ids', []))}    "
            f"فعالیت نامطمئن: {len(result.get('uncertain_activity_ids', []))}    "
            f"مغایرت رابطه پیش‌نیازی: {len(result.get('dependency_violations', []))}"
        )
        summary.setStyleSheet(
            "background:#EEF4F8;color:#29445A;border:1px solid #D5E2EA;"
            "border-radius:6px;padding:8px 10px;"
        )
        root.addWidget(summary)

        explanation = QLabel(
            "این تحلیل بر مبنای عملکرد واقعی، مانده کار، نرخ تولید مشاهده‌شده و روابط پیش‌نیازی است. "
            "برای فعالیت در حال اجرا، «شروع زودترین» تاریخ شروع کار باقی‌مانده است و شروع واقعی جداگانه نمایش داده می‌شود. "
            "فعالیت‌های عقب‌افتاده‌ای که شروع واقعی ندارند و توالی‌های وابسته به آن‌ها تاریخ ساختگی نمی‌گیرند. "
            "مسیر بحرانی قطعی فقط وقتی اعلام می‌شود که پایان تمام فعالیت‌های پروژه قابل برآورد باشد."
        )
        explanation.setWordWrap(True)
        root.addWidget(explanation)

        filters = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("جستجو در ردیف یا شرح فعالیت")
        filters.addWidget(self.search, 1)
        self.status_filter = QComboBox()
        self.status_filter.addItem("همه فعالیت‌ها", "all")
        self.status_filter.addItem("بحرانی", "critical")
        self.status_filter.addItem("دارای شناوری", "float")
        self.status_filter.addItem("نامطمئن / مسدود", "uncertain")
        self.status_filter.addItem("در حال اجرا", "in_progress")
        self.status_filter.addItem("شروع‌نشده", "not_started")
        self.status_filter.addItem("تکمیل‌شده", "completed")
        filters.addWidget(self.status_filter)
        root.addLayout(filters)

        self.table = QTableWidget()
        _configure_table(
            self.table,
            [
                "ردیف", "شرح فعالیت", "وضعیت", "مدت باقی‌مانده",
                "شروع واقعی", "شروع زودترین", "پایان زودترین",
                "شروع دیرترین", "پایان دیرترین",
                "شناوری کل (روز برنامه‌ای)", "تحلیل", "ملاحظات",
            ],
        )
        self.table.setSortingEnabled(True)
        root.addWidget(self.table, 1)

        self.search.textChanged.connect(self.refresh)
        self.status_filter.currentIndexChanged.connect(self.refresh)
        self.refresh()

    def refresh(self):
        query = self.search.text().strip().casefold()
        selected = self.status_filter.currentData()
        visible = []
        for row in self.rows:
            title = str(row.get("title") or "")
            row_no = str(row.get("row_no") or "")
            if query and query not in title.casefold() and query not in row_no.casefold():
                continue
            if selected == "critical" and not row.get("critical"):
                continue
            if selected == "float" and (
                row.get("uncertain") or row.get("critical")
                or row.get("total_float_days") is None
                or row.get("total_float_days") <= 0
            ):
                continue
            if selected == "uncertain" and not row.get("uncertain"):
                continue
            if selected == "in_progress" and row.get("forecast_status") != "IN_PROGRESS":
                continue
            if selected == "not_started" and row.get("forecast_status") not in (
                "NOT_STARTED", "RESCHEDULED", "NOT_STARTED_OVERDUE"
            ):
                continue
            if selected == "completed" and row.get("forecast_status") != "COMPLETED":
                continue
            visible.append(row)

        self.table.setSortingEnabled(False)
        self.table.setRowCount(len(visible))
        for index, row in enumerate(visible):
            status = self.STATUS_LABELS.get(
                row.get("forecast_status"), row.get("forecast_status") or "—"
            )
            remaining = row.get("remaining_duration_days")
            remaining_text = f"{remaining} روز" if remaining is not None else "—"
            float_days = row.get("total_float_days")
            float_text = str(float_days) if float_days is not None else "—"
            if row.get("uncertain"):
                analysis = "نامطمئن"
            elif row.get("critical"):
                analysis = "بحرانی"
            elif row.get("critical_candidate"):
                analysis = "نامزد بحرانی؛ پایان پروژه نامشخص"
            else:
                analysis = "دارای شناوری"
            notes = []
            if row.get("uncertainty_reason"):
                notes.append(
                    self.UNCERTAINTY_LABELS.get(
                        row["uncertainty_reason"], row["uncertainty_reason"]
                    )
                )
            if row.get("dependency_uncertain"):
                notes.append("وابستگی به پیش‌نیاز نامطمئن")
            if row.get("dependency_violations"):
                notes.append(
                    f"{len(row['dependency_violations'])} مغایرت رابطه پیش‌نیازی"
                )
            values = [
                row.get("row_no") if row.get("row_no") is not None else row.get("id"),
                row.get("title") or "",
                status,
                remaining_text,
                format_date(row.get("actual_start")) if row.get("actual_start") else "—",
                format_date(row.get("earliest_start")) if row.get("earliest_start") else "—",
                format_date(row.get("earliest_finish")) if row.get("earliest_finish") else "—",
                format_date(row.get("latest_start")) if row.get("latest_start") else "—",
                format_date(row.get("latest_finish")) if row.get("latest_finish") else "—",
                float_text,
                analysis,
                "؛ ".join(notes) if notes else "—",
            ]
            for column, value in enumerate(values):
                item = _CriticalPathTableItem(str(value))
                if column == 0:
                    item.setData(Qt.UserRole, int(value))
                elif column == 3:
                    item.setData(Qt.UserRole, remaining if remaining is not None else -1)
                elif column == 9:
                    item.setData(Qt.UserRole, float_days if float_days is not None else -10**9)
                elif column in (4, 5, 6, 7, 8):
                    date_value = row.get((
                        "actual_start", "earliest_start", "earliest_finish",
                        "latest_start", "latest_finish",
                    )[column - 4])
                    item.setData(
                        Qt.UserRole,
                        date_value.toordinal() if date_value else -10**9,
                    )
                self.table.setItem(index, column, item)
        self.table.setSortingEnabled(True)



class ProjectDelayAnalysisDialog(QDialog):
    SIGNAL_LABELS = {
        "COMPLETED_LATE": "تکمیل واقعی دیرتر از خط مبنا",
        "REMAINING_WORK_FORECAST_LATE": "پیش‌بینی تأخیر ناشی از مانده کار",
        "NOT_STARTED_OVERDUE": "شروع‌نشده و سررسید گذشته",
        "PROJECTED_FINISH_LATE": "پایان پیش‌بینی‌شده دیرتر از خط مبنا",
        "DEPENDENCY_SEQUENCE_WARNING": "هشدار توالی پیش‌نیاز",
        "FORECAST_UNCERTAIN": "پیش‌بینی نامطمئن",
        "NO_FINISH_DELAY_IDENTIFIED": "تأخیر پایان شناسایی نشد",
        "ADDED_AFTER_BASELINE": "فعالیت خارج از خط مبنای انتخابی",
        "REMOVED_AFTER_BASELINE": "فعالیت حذف‌شده پس از خط مبنا",
    }

    def __init__(self, report, parent=None):
        super().__init__(parent)
        self.setWindowTitle("تحلیل تأخیر نسبت به خط مبنای مصوب")
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(1500, 780)
        root = QVBoxLayout(self)

        baseline_finish = report.get("baseline_project_finish")
        project_finish = report.get("project_finish")
        known_finish = report.get("known_project_finish")
        if report.get("project_finish_indeterminate"):
            finish_text = (
                "نامشخص؛ پایان شبکه قابل محاسبه: "
                + (format_date(known_finish) if known_finish else "—")
            )
        else:
            finish_text = format_date(project_finish) if project_finish else "—"
        variance = report.get("project_finish_variance_calendar_days")
        if variance is None and report.get("project_finish_indeterminate"):
            known_variance = report.get("known_project_finish_variance_calendar_days")
            variance_text = (
                f"حداقل {known_variance} روز تقویمی تأخیر در شبکه قابل محاسبه؛ "
                "پایان قطعی پروژه نامشخص"
                if known_variance is not None and known_variance > 0
                else "نامشخص؛ بخشی از شبکه پایان قابل برآورد ندارد"
            )
        elif variance is None:
            variance_text = "نامشخص"
        elif variance > 0:
            variance_text = f"{variance} روز تقویمی تأخیر"
        elif variance < 0:
            variance_text = f"{abs(variance)} روز تقویمی جلوتر"
        else:
            variance_text = "بدون انحراف"
        summary = QLabel(
            f"خط مبنا: {report.get('baseline_name', '—')}    "
            f"تاریخ تحلیل: {format_date(report.get('as_of'))}    "
            f"پایان مبنا: {format_date(baseline_finish) if baseline_finish else '—'}    "
            f"پایان پیش‌بینی: {finish_text}    "
            f"انحراف پایان پروژه: {variance_text}"
        )
        summary.setWordWrap(True)
        summary.setStyleSheet(
            "background:#EEF4F8;color:#29445A;border:1px solid #D5E2EA;"
            "border-radius:6px;padding:8px 10px;"
        )
        root.addWidget(summary)

        note = QLabel(
            "این گزارش انحراف فعالیت‌ها و مصرف شناوری را نشان می‌دهد. اعداد «سهم تأخیر» "
            "به‌صورت جمع‌پذیر تفسیر نمی‌شوند؛ فعالیت‌های موازی ممکن است هم‌زمان تأخیر داشته باشند. "
            "رویدادهای ثبت‌شده در ستون مربوط صرفاً سوابق مستند هستند و اثر علّی یا روزهای قابل قبول "
            "از آن‌ها به‌صورت خودکار استنتاج نمی‌شود. مسئولیت قراردادی پیمانکار یا کارفرما نیز نیازمند "
            "بررسی مستند علت، مسئولیت، مکاتبات و تمدیدهای مجاز است."
        )
        note.setWordWrap(True)
        root.addWidget(note)

        self.table = QTableWidget()
        _configure_table(
            self.table,
            [
                "ردیف", "شرح فعالیت", "وضعیت", "پایان خط مبنا",
                "پایان واقعی / پیش‌بینی", "انحراف (روز تقویمی)",
                "شناوری مبنا", "شناوری باقی‌مانده", "سیگنال تأخیر",
                "اثر بالقوه بر پایان پروژه", "رویدادهای ثبت‌شده",
            ],
        )
        self.table.setSortingEnabled(False)
        rows = list(report.get("activities", []))
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            status = (
                "حذف‌شده پس از خط مبنا"
                if row.get("forecast_status") == "REMOVED"
                else DynamicCriticalPathDialog.STATUS_LABELS.get(
                    row.get("forecast_status"), row.get("forecast_status") or "—"
                )
            )
            finish = (
                row.get("actual_finish")
                if row.get("forecast_status") == "COMPLETED"
                else row.get("earliest_finish")
            )
            variance = row.get("finish_variance_calendar_days")
            float_value = row.get("baseline_total_float_days")
            remaining_float = row.get("remaining_baseline_float_days")
            values = [
                row.get("row_no") if row.get("row_no") is not None else row.get("id"),
                row.get("title") or "",
                status,
                format_date(row.get("baseline_finish")) if row.get("baseline_finish") else "—",
                format_date(finish) if finish else "—",
                str(variance) if variance is not None else "—",
                str(float_value) if float_value is not None else "—",
                str(remaining_float) if remaining_float is not None else "—",
                self.SIGNAL_LABELS.get(row.get("delay_signal"), row.get("delay_signal") or "—"),
                "بله" if row.get("potential_project_impact") else "خیر",
                "؛ ".join("#{} {} ({})".format(event["id"], event["title"], event["status"]) for event in row.get("delay_events", [])) or "—",
            ]
            for column, value in enumerate(values):
                item = _CriticalPathTableItem(str(value))
                if column == 0:
                    item.setData(Qt.UserRole, int(value))
                elif column == 5:
                    item.setData(Qt.UserRole, variance if variance is not None else -10**9)
                elif column in (6, 7):
                    numeric = float_value if column == 6 else remaining_float
                    item.setData(Qt.UserRole, numeric if numeric is not None else -10**9)
                self.table.setItem(index, column, item)
        self.table.setSortingEnabled(True)
        root.addWidget(self.table, 1)




class DelayEventRegisterDialog(QDialog):
    def __init__(self, project_id=None, parent=None):
        super().__init__(parent)
        self.project_id = _resolve_project_id(project_id)
        self.setWindowTitle("دفتر ثبت رویدادهای تأخیر")
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(1450, 720)
        root = QVBoxLayout(self)
        note = QLabel(
            "این دفتر برای ثبت وقایع، مکاتبات و شواهد زمانی است. عامل منتسب و روزهای اثر، "
            "اظهار یا ارزیابی ثبت‌شده‌اند و به‌تنهایی حکم مسئولیت قراردادی یا تمدید مدت نیستند. "
            "هر ویرایش در سابقه تغییرات نگهداری می‌شود؛ حذف فیزیکی رویداد در نظر گرفته نشده است."
        )
        note.setWordWrap(True)
        root.addWidget(note)

        actions = QHBoxLayout()
        self.add_button = QPushButton("ثبت رویداد جدید")
        self.edit_button = QPushButton("ویرایش رویداد")
        self.history_button = QPushButton("سابقه تغییرات")
        self.impact_button = QPushButton("تحلیل اثر زمانی رویداد")
        self.concurrency_button = QPushButton("بررسی هم‌زمانی رویدادها")
        self.refresh_button = QPushButton("بروزرسانی")
        for button in (self.add_button, self.edit_button, self.history_button, self.impact_button, self.concurrency_button, self.refresh_button):
            actions.addWidget(button)
        actions.addStretch()
        root.addLayout(actions)

        self.table = QTableWidget()
        _configure_table(
            self.table,
            ["شناسه", "عنوان رویداد", "فعالیت مرتبط", "خط مبنای پیش از رویداد", "مکانیزم اثر", "دسته علت", "عامل منتسب", "شروع", "پایان", "ادعای اثر (روز)", "ارزیابی (روز)", "تمدید مصوب (روز)", "وضعیت", "آخرین ویرایش"],
        )
        root.addWidget(self.table, 1)
        self.add_button.clicked.connect(self.add_event)
        self.edit_button.clicked.connect(self.edit_event)
        self.history_button.clicked.connect(self.show_history)
        self.impact_button.clicked.connect(self.show_impact_analysis)
        self.concurrency_button.clicked.connect(self.show_concurrency_analysis)
        self.refresh_button.clicked.connect(self.refresh)
        self.table.cellDoubleClicked.connect(lambda _row, _column: self.edit_event())
        self.refresh()

    def _fields(self):
        conn = connect()
        try:
            activities = conn.execute(
                "SELECT id, row_no, title, position, zone FROM activity WHERE project_id=? ORDER BY row_no, id",
                (self.project_id,),
            ).fetchall()
            baselines = conn.execute(
                "SELECT id, name, created_at FROM schedule_baseline WHERE project_id=? ORDER BY id DESC",
                (self.project_id,),
            ).fetchall()
        finally:
            conn.close()
        choices = [
            (int(row["id"]), f"{row['row_no'] or row['id']} | {row['title'] or 'بدون شرح'} | {row['position'] or ''} {row['zone'] or ''}".strip())
            for row in activities
        ]
        baseline_choices = [
            (int(row["id"]), f"{row['name']} | {row['created_at']}")
            for row in baselines
        ]
        return [
            ("title", "عنوان رویداد *", "text", {}),
            ("cause_category", "دسته علت *", "choice", {"choices": list(CAUSE_CATEGORIES)}),
            ("description", "شرح واقعه و توالی رخدادها", "multiline", {"section": "شرح و ارتباط"}),
            ("affected_activity_id", "فعالیت مرتبط", "activity", {"choices": choices, "section": "شرح و ارتباط"}),
            ("impact_baseline_id", "خط مبنای به‌روزرسانی‌شده پیش از رویداد", "baseline", {"choices": baseline_choices, "section": "شرح و ارتباط", "hint": "برای TIA معتبر، این نسخه باید پیش از تاریخ شروع رویداد و ترجیحاً بلافاصله قبل از آن ثبت شده باشد."}),
            ("impact_mode", "مکانیزم اثر بر فعالیت", "choice", {"choices": list(IMPACT_MODES.values()), "default": IMPACT_MODES["DURATION_EXTENSION"], "section": "شرح و ارتباط"}),
            ("responsible_party", "عامل منتسب / مورد بررسی", "choice", {"choices": list(RESPONSIBLE_PARTIES), "default": "نامشخص", "section": "انتساب و زمان"}),
            ("start_date", "تاریخ شروع", "date", {"section": "انتساب و زمان"}),
            ("end_date", "تاریخ پایان", "date", {"section": "انتساب و زمان"}),
            ("claimed_impact_days", "اثر زمانی ادعاشده (روز)", "number", {"minimum": 0, "maximum": 36500, "decimals": 1, "default": 0, "section": "انتساب و زمان"}),
            ("notice_date", "تاریخ نامه / اخطار", "date", {"section": "مستندات"}),
            ("notice_reference", "شماره نامه / مرجع مکاتبه", "text", {"section": "مستندات"}),
            ("evidence_reference", "مرجع مستندات و فایل‌ها", "text", {"section": "مستندات", "hint": "شماره گزارش روزانه، صورتجلسه، نامه، عکس یا مسیر فایل را ثبت کنید."}),
            ("assessed_impact_days", "اثر زمانی ارزیابی‌شده (روز)", "optional_number", {"section": "ارزیابی و وضعیت"}),
            ("approved_eot_days", "تمدید مدت مصوب مرتبط (روز)", "optional_number", {"section": "ارزیابی و وضعیت"}),
            ("status", "وضعیت بررسی", "choice", {"choices": list(EVENT_STATUSES), "default": "باز", "section": "ارزیابی و وضعیت"}),
            ("assessment_notes", "ملاحظات ارزیابی و نتیجه بررسی", "multiline", {"section": "ارزیابی و وضعیت"}),
        ]

    def refresh(self):
        conn = connect()
        try:
            self.records = list_delay_events(conn, self.project_id)
        finally:
            conn.close()
        self.table.setRowCount(len(self.records))
        for row_index, record in enumerate(self.records):
            values = [
                record["id"], record["title"], record["activity_title"] or "—",
                record["impact_baseline_name"] or "—",
                IMPACT_MODES.get(record["impact_mode"], "—"),
                record["cause_category"], record["responsible_party"],
                format_date(record["start_date"]) if record["start_date"] else "—",
                format_date(record["end_date"]) if record["end_date"] else "—",
                f"{record['claimed_impact_days']:g}",
                "—" if record["assessed_impact_days"] is None else f"{record['assessed_impact_days']:g}",
                "—" if record["approved_eot_days"] is None else f"{record['approved_eot_days']:g}",
                record["status"], record["updated_at"],
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if column == 0:
                    item.setData(Qt.UserRole, int(record["id"]))
                self.table.setItem(row_index, column, item)
        self.table.resizeColumnsToContents()

    def _selected_event(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.records):
            QMessageBox.information(self, "انتخاب رویداد", "ابتدا یک رویداد را انتخاب کنید.")
            return None
        return self.records[row]

    def _values(self, title, initial=None):
        dialog = RecordDialog(title, self._fields(), initial, self)
        if dialog.exec() != QDialog.Accepted:
            return None
        try:
            values = dialog.values()
        except ValueError as error:
            QMessageBox.warning(self, "ورودی نامعتبر", str(error))
            return None
        if not values.get("title"):
            QMessageBox.warning(self, "ورودی ناقص", "عنوان رویداد الزامی است.")
            return None
        return values

    def add_event(self):
        values = self._values("ثبت رویداد تأخیر")
        if values is None:
            return
        conn = connect()
        try:
            create_delay_event(conn, self.project_id, values)
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "ثبت رویداد", str(error))
            return
        finally:
            conn.close()
        self.refresh()

    def edit_event(self):
        record = self._selected_event()
        if record is None:
            return
        initial = dict(record)
        values = self._values("ویرایش رویداد تأخیر", initial)
        if values is None:
            return
        conn = connect()
        try:
            update_delay_event(conn, self.project_id, record["id"], values)
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "ویرایش رویداد", str(error))
            return
        finally:
            conn.close()
        self.refresh()

    def show_impact_analysis(self):
        record = self._selected_event()
        if record is None:
            return
        conn = connect()
        try:
            report = analyze_delay_event_impact(conn, int(record["id"]))
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.information(self, "تحلیل اثر زمانی رویداد", str(error))
            return
        finally:
            conn.close()
        dialog = DelayEventImpactDialog(report, self)
        dialog.exec()

    def show_concurrency_analysis(self):
        conn = connect()
        try:
            report = analyze_delay_event_concurrency(conn, self.project_id)
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "بررسی هم‌زمانی رویدادها", str(error))
            return
        finally:
            conn.close()
        dialog = DelayEventConcurrencyDialog(report, self)
        dialog.exec()

    def show_history(self):
        record = self._selected_event()
        if record is None:
            return
        conn = connect()
        try:
            history = list_delay_event_history(conn, self.project_id, record["id"])
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "سابقه تغییرات", str(error))
            return
        finally:
            conn.close()
        dialog = QDialog(self)
        dialog.setWindowTitle(f"سابقه تغییرات رویداد {record['id']}")
        dialog.setLayoutDirection(Qt.RightToLeft)
        dialog.resize(950, 420)
        layout = QVBoxLayout(dialog)
        table = QTableWidget()
        _configure_table(table, ["زمان ثبت", "نوع تغییر", "عنوان ثبت‌شده", "عامل منتسب", "وضعیت", "اثر ادعاشده (روز)"])
        table.setRowCount(len(history))
        import json
        for index, entry in enumerate(history):
            snapshot = json.loads(entry["snapshot_json"])
            values = [entry["changed_at"], "ایجاد" if entry["action"] == "CREATED" else "ویرایش", snapshot.get("title"), snapshot.get("responsible_party"), snapshot.get("status"), snapshot.get("claimed_impact_days")]
            for column, value in enumerate(values):
                table.setItem(index, column, QTableWidgetItem(str(value if value is not None else "—")))
        layout.addWidget(table)
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(dialog.reject)
        buttons.accepted.connect(dialog.accept)
        layout.addWidget(buttons)
        dialog.exec()


class DelayEventImpactDialog(QDialog):
    def __init__(self, report, parent=None):
        super().__init__(parent)
        self.setWindowTitle("تحلیل اثر زمانی رویداد (TIA)")
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(1100, 650)
        root = QVBoxLayout(self)

        net_days = int(report["net_project_impact_scheduled_days"])
        net_calendar = int(report["net_project_impact_calendar_days"])
        absorbed = int(report["float_absorbed_days"])
        summary = QLabel(
            f"رویداد: {report['event_title']}    "
            f"فعالیت متأثر: {report['affected_activity_title']}\n"
            f"مکانیزم اثر: {report['impact_mode_label']}    "
            f"مدت اعمال‌شده: {report['applied_impact_days']} روز برنامه‌ای\n"
            f"خط مبنای پیش از رویداد: {report['baseline_name']} "
            f"({report['baseline_created_at']})\n"
            f"پایان شبکه بدون رویداد: {format_date(report['pre_event_project_finish'])}    "
            f"پایان با اثر رویداد: {format_date(report['impacted_project_finish'])}\n"
            f"اثر خالص بر پایان پروژه: {net_days} روز برنامه‌ای / {net_calendar} روز تقویمی    "
            f"اثر جذب‌شده توسط شناوری شبکه: {absorbed} روز برنامه‌ای"
        )
        summary.setWordWrap(True)
        root.addWidget(summary)

        note = QLabel(
            report["qualification"] + "\n" + report["rounding_note"]
        )
        note.setWordWrap(True)
        root.addWidget(note)

        self.table = QTableWidget()
        _configure_table(
            self.table,
            ["فعالیت", "پایان بدون رویداد", "پایان با رویداد", "جابجایی (روز برنامه‌ای)", "بحرانی قبل", "بحرانی بعد"],
        )
        rows = report.get("activity_impacts", [])
        self.table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = [
                row["title"],
                format_date(row["before_finish"]),
                format_date(row["after_finish"]),
                row["finish_shift_days"],
                "بله" if row["critical_before"] else "خیر",
                "بله" if row["critical_after"] else "خیر",
            ]
            for column, value in enumerate(values):
                self.table.setItem(index, column, QTableWidgetItem(str(value)))
        root.addWidget(self.table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        root.addWidget(buttons)


class DelayEventConcurrencyDialog(QDialog):
    CLASSIFICATION_LABELS = {
        "INSUFFICIENT_DATA_FOR_TIA_COMPARISON": "اطلاعات ناکافی برای مقایسه TIA",
        "SAME_ACTIVITY_OVERLAP_REQUIRES_RECONCILIATION": "هم‌پوشانی روی یک فعالیت؛ نیازمند رفع تداخل",
        "NON_COMPARABLE_BASELINES": "خط مبناهای غیرقابل مقایسه",
        "POTENTIAL_CONCURRENT_SCHEDULE_IMPACT": "اثر بالقوه هم‌زمان بر پایان پروژه",
        "ONLY_ONE_INDEPENDENT_PROJECT_FINISH_EFFECT": "اثر مستقل فقط برای یک رویداد",
        "NO_INDEPENDENT_PROJECT_FINISH_DELAY_IDENTIFIED": "اثر مستقل بر پایان پروژه شناسایی نشد",
    }

    def __init__(self, report, parent=None):
        super().__init__(parent)
        self.setWindowTitle("بررسی هم‌زمانی رویدادهای تأخیر")
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(1450, 760)
        self.parent_report_as_of = report.get("as_of")
        root = QVBoxLayout(self)

        summary = QLabel(
            f"تاریخ تحلیل: {format_date(report.get('as_of'))}    "
            f"رویدادهای قابل بررسی: {report.get('event_count', 0)}    "
            f"زوج‌های دارای هم‌پوشانی: {report.get('overlap_pair_count', 0)}    "
            f"پنجره‌های هم‌زمانی: {report.get('overlap_window_count', 0)}    "
            f"رویدادهای ردشده کنارگذاشته‌شده: {report.get('excluded_rejected_count', 0)}"
        )
        summary.setWordWrap(True)
        root.addWidget(summary)

        note = QLabel(report.get("qualification", ""))
        note.setWordWrap(True)
        root.addWidget(note)

        root.addWidget(QLabel("پنجره‌های زمانی که حداقل دو رویداد هم‌زمان فعال بوده‌اند"))
        self.window_table = QTableWidget()
        _configure_table(
            self.window_table,
            ["شروع هم‌پوشانی", "پایان هم‌پوشانی", "مدت (روز تقویمی)", "رویدادهای فعال"],
        )
        self.windows = list(report.get("overlap_windows", []))
        windows = self.windows
        self.window_table.setRowCount(len(windows))
        for index, window in enumerate(windows):
            event_text = "؛ ".join(
                f"#{item['id']} {item['title']} — {item.get('activity_title') or 'فعالیت نامشخص'}"
                for item in window.get("events", [])
            )
            values = [
                format_date(window.get("start_date")),
                format_date(window.get("end_date")),
                window.get("calendar_days", 0),
                event_text,
            ]
            for column, value in enumerate(values):
                self.window_table.setItem(index, column, QTableWidgetItem(str(value)))
        root.addWidget(self.window_table)
        self.combined_button = QPushButton("تحلیل ترکیبی پنجره منتخب")
        self.combined_button.clicked.connect(self.show_combined_impact)
        root.addWidget(self.combined_button)

        root.addWidget(QLabel("مقایسه زوجی رویدادهای هم‌پوشان"))
        self.pair_table = QTableWidget()
        _configure_table(
            self.pair_table,
            [
                "رویداد اول / فعالیت",
                "رویداد دوم / فعالیت",
                "بازه هم‌پوشانی",
                "روز تقویمی",
                "اثر TIA مستقل (روز برنامه‌ای)",
                "نتیجه غربالگری",
                "ملاحظات",
            ],
        )
        pairs = report.get("pairs", [])
        self.pair_table.setRowCount(len(pairs))
        for index, pair in enumerate(pairs):
            effects = (
                f"{pair.get('event_a_tia_days') if pair.get('event_a_tia_days') is not None else '—'} / "
                f"{pair.get('event_b_tia_days') if pair.get('event_b_tia_days') is not None else '—'}"
            )
            values = [
                f"#{pair['event_a_id']} {pair['event_a_title']} — {pair.get('event_a_activity') or 'نامشخص'}",
                f"#{pair['event_b_id']} {pair['event_b_title']} — {pair.get('event_b_activity') or 'نامشخص'}",
                f"{format_date(pair.get('overlap_start'))} تا {format_date(pair.get('overlap_end'))}",
                pair.get("overlap_calendar_days", 0),
                effects,
                self.CLASSIFICATION_LABELS.get(
                    pair.get("classification"), pair.get("classification", "—")
                ),
                pair.get("note", ""),
            ]
            for column, value in enumerate(values):
                self.pair_table.setItem(index, column, QTableWidgetItem(str(value)))
        root.addWidget(self.pair_table, 1)

        unresolved = report.get("unresolved_events", [])
        unresolved_label = QLabel(
            "رویدادهای نیازمند تکمیل اطلاعات: "
            + (
                "؛ ".join(
                    f"#{item['event_id']} {item['title']}: {item['reason']}"
                    for item in unresolved
                )
                if unresolved else "ندارد"
            )
        )
        unresolved_label.setWordWrap(True)
        root.addWidget(unresolved_label)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        root.addWidget(buttons)


    def show_combined_impact(self):
        row = self.window_table.currentRow()
        if row < 0 or row >= len(self.windows):
            QMessageBox.information(
                self, "تحلیل ترکیبی", "ابتدا یک پنجره هم‌پوشانی را انتخاب کنید."
            )
            return
        window = self.windows[row]
        event_ids = list(window.get("event_ids", []))
        if len(event_ids) < 2:
            QMessageBox.information(
                self, "تحلیل ترکیبی", "پنجره منتخب حداقل دو رویداد فعال ندارد."
            )
            return
        conn = connect()
        try:
            combined_report = analyze_delay_event_combined_impact(
                conn, event_ids, as_of=self.parent_report_as_of
            )
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "تحلیل ترکیبی رویدادها", str(error))
            return
        finally:
            conn.close()
        dialog = DelayEventCombinedImpactDialog(combined_report, self)
        dialog.exec()


class DelayEventCombinedImpactDialog(QDialog):
    def __init__(self, report, parent=None):
        super().__init__(parent)
        self.setWindowTitle("تحلیل ترکیبی اثر رویدادهای تأخیر")
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(1450, 760)
        root = QVBoxLayout(self)

        summary = QLabel(
            f"رویدادهای ترکیب‌شده: {len(report.get('events', []))}    "
            f"خط مبنای مشترک: {report.get('baseline_name') or '—'} "
            f"({report.get('baseline_created_at') or '—'})\n"
            f"پنجره هم‌پوشانی مشترک: {format_date(report.get('overlap_start'))} "
            f"تا {format_date(report.get('overlap_end'))} "
            f"({report.get('overlap_calendar_days', 0)} روز تقویمی)\n"
            f"پایان پروژه بدون رویداد: {format_date(report.get('pre_event_project_finish'))}    "
            f"پایان با اثر ترکیبی: {format_date(report.get('combined_project_finish'))}\n"
            f"اثر خالص ترکیبی: {report.get('combined_net_project_impact_scheduled_days', 0)} "
            f"روز برنامه‌ای / {report.get('combined_net_project_impact_calendar_days', 0)} روز تقویمی"
        )
        summary.setWordWrap(True)
        root.addWidget(summary)

        effects = QLabel(
            f"جمع اثرهای مستقل: {report.get('sum_of_individual_project_impacts_days', 0)} روز    "
            f"اثر ترکیبی شبکه: {report.get('combined_net_project_impact_scheduled_days', 0)} روز    "
            f"اختلاف غیرقابل‌جمع‌بودن آثار: {report.get('non_additive_difference_days', 0)} روز\n"
            f"کل روزهای اعمال‌شده روی فعالیت‌ها: {report.get('total_applied_event_days', 0)} "
            "روز فعالیت؛ این مقدار معادل تأخیر پروژه یا شناوری جذب‌شده نیست."
        )
        effects.setWordWrap(True)
        root.addWidget(effects)

        note = QLabel(report.get("qualification", ""))
        note.setWordWrap(True)
        root.addWidget(note)

        root.addWidget(QLabel("رویدادها و اثر مستقل هرکدام"))
        self.event_table = QTableWidget()
        _configure_table(
            self.event_table,
            ["شناسه", "عنوان رویداد", "فعالیت متأثر", "مکانیزم", "روز اعمال‌شده", "اثر مستقل بر پایان پروژه"],
        )
        events = report.get("individual_results", [])
        self.event_table.setRowCount(len(events))
        for index, event in enumerate(events):
            values = [
                event.get("event_id"),
                event.get("title"),
                event.get("activity_title"),
                event.get("impact_mode_label"),
                event.get("applied_impact_days"),
                event.get("individual_net_project_impact_days"),
            ]
            for column, value in enumerate(values):
                self.event_table.setItem(index, column, QTableWidgetItem(str(value if value is not None else "—")))
        root.addWidget(self.event_table)

        root.addWidget(QLabel("تغییرات شبکه در سناریوی ترکیبی"))
        self.activity_table = QTableWidget()
        _configure_table(
            self.activity_table,
            ["فعالیت", "پایان قبل", "پایان در سناریوی ترکیبی", "جابجایی (روز برنامه‌ای)", "بحرانی قبل", "بحرانی بعد"],
        )
        activity_impacts = report.get("activity_impacts", [])
        self.activity_table.setRowCount(len(activity_impacts))
        for index, activity in enumerate(activity_impacts):
            values = [
                activity.get("title"),
                format_date(activity.get("before_finish")),
                format_date(activity.get("after_finish")),
                activity.get("finish_shift_days"),
                "بله" if activity.get("critical_before") else "خیر",
                "بله" if activity.get("critical_after") else "خیر",
            ]
            for column, value in enumerate(values):
                self.activity_table.setItem(index, column, QTableWidgetItem(str(value if value is not None else "—")))
        root.addWidget(self.activity_table, 1)

        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        root.addWidget(buttons)


class RecordDialog(QDialog):
    def __init__(self, title, fields, initial=None, parent=None):
        super().__init__(parent)
        self.setWindowTitle(title)
        self.setLayoutDirection(Qt.RightToLeft)
        self.fields = fields
        self.inputs = {}
        initial = initial or {}

        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        sections = {}
        for key, label, kind, options in fields:
            value = initial.get(key, options.get("default"))
            if kind == "text":
                widget = QLineEdit("" if value is None else str(value))
            elif kind == "multiline":
                widget = QTextEdit("" if value is None else str(value))
                widget.setMinimumHeight(78)
            elif kind == "optional_number":
                widget = QLineEdit("" if value is None else str(value))
                widget.setPlaceholderText("خالی بماند اگر هنوز ارزیابی نشده است")
            elif kind == "date":
                widget = QLineEdit(format_date(value) if value else "")
                widget.setPlaceholderText("مثلاً 1405/07/17")
            elif kind in ("number", "percent"):
                widget = QDoubleSpinBox()
                widget.setRange(options.get("minimum", 0), options.get("maximum", 1_000_000_000))
                widget.setDecimals(options.get("decimals", 2))
                widget.setValue(float(value or 0) * (100 if kind == "percent" else 1))
                if kind == "percent":
                    widget.setSuffix("%")
            elif kind == "integer":
                widget = QSpinBox()
                widget.setRange(options.get("minimum", 0), options.get("maximum", 1_000_000))
                widget.setValue(int(value or 0))
            elif kind == "choice":
                widget = QComboBox()
                widget.addItems(options["choices"])
                if key == "impact_mode":
                    value = IMPACT_MODES.get(value, value)
                if value in options["choices"]:
                    widget.setCurrentText(value)
            elif kind in ("activity", "baseline", "resource"):
                widget = QComboBox()
                empty_label = {
                    "activity": "بدون تخصیص به فعالیت",
                    "baseline": "انتخاب خط مبنای پیش از رویداد",
                    "resource": "انتخاب منبع",
                }[kind]
                widget.addItem(empty_label, None)
                for item_id, item_label in options["choices"]:
                    widget.addItem(item_label, item_id)
                index = widget.findData(value)
                widget.setCurrentIndex(index if index >= 0 else 0)
            else:
                raise ValueError(f"Unsupported field type: {kind}")
            if options.get("hint"):
                widget.setToolTip(options["hint"])
            self.inputs[key] = (widget, kind, options)
            section = options.get("section", "اطلاعات")
            if section not in sections:
                group = QGroupBox(section)
                group.setLayoutDirection(Qt.RightToLeft)
                section_layout = QFormLayout(group)
                section_layout.setFieldGrowthPolicy(QFormLayout.ExpandingFieldsGrow)
                sections[section] = (group, section_layout)
            sections[section][1].addRow(label, widget)

        for group, _section_layout in sections.values():
            layout.addWidget(group)
        buttons = QDialogButtonBox(
            QDialogButtonBox.Save | QDialogButtonBox.Cancel
        )
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self):
        result = {}
        for key, (widget, kind, _) in self.inputs.items():
            if kind == "text":
                result[key] = widget.text().strip()
            elif kind == "multiline":
                result[key] = widget.toPlainText().strip()
            elif kind == "optional_number":
                raw = widget.text().strip()
                try:
                    result[key] = float(raw) if raw else None
                except ValueError as error:
                    raise ValueError(f"مقدار عددی فیلد «{key}» معتبر نیست.") from error
            elif kind == "date":
                result[key] = widget.text().strip() or None
            elif kind == "choice":
                selected = widget.currentText()
                if key == "impact_mode":
                    selected = next(
                        (mode for mode, label in IMPACT_MODES.items() if label == selected),
                        "DURATION_EXTENSION",
                    )
                result[key] = selected
            elif kind in ("activity", "baseline", "resource"):
                result[key] = widget.currentData()
            else:
                value = widget.value()
                result[key] = value / 100 if kind == "percent" else value
        return result


class RecordPage(QWidget):
    def __init__(
        self,
        title,
        query,
        columns,
        fields,
        table_name,
        project_id=None,
        query_params=(),
    ):
        super().__init__()
        self.setLayoutDirection(Qt.RightToLeft)
        self.title = title
        self.query = query
        self.columns = columns
        self.fields = fields
        self.table_name = table_name
        self.project_id = _resolve_project_id(project_id)
        self.query_params = query_params
        self.records = []

        root = QVBoxLayout(self)
        root.setContentsMargins(22, 20, 22, 22)
        root.setSpacing(12)
        heading = QLabel(title)
        heading.setStyleSheet(f"font-size:21px;font-weight:700;color:{TEXT};")
        root.addWidget(heading)

        actions = QHBoxLayout()
        self.add_button = QPushButton("افزودن")
        self.edit_button = QPushButton("ویرایش")
        self.delete_button = QPushButton("حذف")
        self.refresh_button = QPushButton("بروزرسانی")
        for button in (self.add_button, self.edit_button, self.delete_button, self.refresh_button):
            actions.addWidget(button)
        actions.addStretch()
        root.addLayout(actions)

        self.table = QTableWidget()
        _configure_table(self.table, [column[1] for column in columns])
        root.addWidget(self.table)

        self.add_button.clicked.connect(self.add_record)
        self.edit_button.clicked.connect(self.edit_record)
        self.delete_button.clicked.connect(self.delete_record)
        self.refresh_button.clicked.connect(self.refresh)
        self.table.cellDoubleClicked.connect(lambda _row, _column: self.edit_record())
        self.refresh()

    def refresh(self):
        conn = connect()
        try:
            self.records = conn.execute(
                self.query,
                (self.project_id, *self.query_params),
            ).fetchall()
        finally:
            conn.close()

        self.table.setRowCount(len(self.records))
        for row_index, record in enumerate(self.records):
            for column_index, (key, _label, formatter) in enumerate(self.columns):
                value = record[key]
                text = formatter(value, record) if formatter else str(value if value is not None else "")
                item = QTableWidgetItem(text)
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if column_index == 0 and "id" in record.keys():
                    item.setData(Qt.UserRole, int(record["id"]))
                self.table.setItem(row_index, column_index, item)
        self.table.resizeColumnsToContents()

    def _selected_record(self):
        row = self.table.currentRow()
        if row < 0 or row >= len(self.records):
            QMessageBox.information(self, "انتخاب ردیف", "ابتدا یک ردیف را انتخاب کنید.")
            return None
        return self.records[row]

    def _dialog(self, title, initial=None):
        dialog = RecordDialog(title, self.fields, initial, self)
        if dialog.exec() != QDialog.Accepted:
            return None
        try:
            values = dialog.values()
        except ValueError as error:
            QMessageBox.warning(self, "ورودی نامعتبر", str(error))
            return None
        for key, label, kind, _options in self.fields:
            if kind == "text" and not values[key]:
                QMessageBox.warning(self, "ورودی ناقص", f"فیلد «{label}» الزامی است.")
                return None
        return values

    def _save_values(self, values, record_id=None):
        try:
            values = self.prepare_values(values)
        except ValueError as error:
            QMessageBox.warning(self, "ورودی نامعتبر", str(error))
            return
        keys = list(values)
        conn = connect()
        try:
            if record_id is None:
                columns = ["project_id", *keys]
                placeholders = ", ".join("?" for _ in columns)
                conn.execute(
                    f"INSERT INTO {self.table_name} ({', '.join(columns)}) VALUES ({placeholders})",
                    [self.project_id, *(values[key] for key in keys)],
                )
            else:
                assignments = ", ".join(f"{key}=?" for key in keys)
                conn.execute(
                    f"UPDATE {self.table_name} SET {assignments} WHERE id=? AND project_id=?",
                    [*(values[key] for key in keys), record_id, self.project_id],
                )
            conn.commit()
        finally:
            conn.close()
        self.refresh()
        self.records_changed()

    def prepare_values(self, values):
        return values

    def records_changed(self):
        pass

    def add_record(self):
        values = self._dialog(f"افزودن {self.title}")
        if values is not None:
            self._save_values(values)

    def edit_record(self):
        record = self._selected_record()
        if record is None:
            return
        values = self._dialog(f"ویرایش {self.title}", dict(record))
        if values is not None:
            self._save_values(values, record["id"])

    def delete_record(self):
        record = self._selected_record()
        if record is None:
            return
        answer = QMessageBox.question(
            self,
            "تأیید حذف",
            "این ردیف حذف شود؟",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        conn = connect()
        try:
            conn.execute(
                f"DELETE FROM {self.table_name} WHERE id=? AND project_id=?",
                (record["id"], self.project_id),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh()
        self.records_changed()


ACTIVITY_FIELDS = [
    ("position", "موقعیت", "text", {"section": "۱. مشخصات و محل اجرا"}),
    ("zone", "جبهه کاری", "text", {"section": "۱. مشخصات و محل اجرا"}),
    ("title", "شرح فعالیت", "text", {"section": "۱. مشخصات و محل اجرا"}),
    ("quantity", "حجم کل", "number", {"minimum": 0, "decimals": 2, "section": "۲. مقادیر و واحد"}),
    ("unit", "واحد", "text", {"section": "۲. مقادیر و واحد"}),
    ("start_date", "شروع", "date", {"section": "۳. زمان‌بندی", "hint": "تاریخ شمسی؛ نمونه: 1405/07/17"}),
    ("finish_date", "پایان", "date", {"section": "۳. زمان‌بندی", "hint": "تاریخ شمسی؛ نمونه: 1405/08/17"}),
    ("duration_days", "مدت (روز برنامه‌ای)", "integer", {"minimum": 0, "maximum": 36500, "section": "۳. زمان‌بندی"}),
    ("daily_target", "هدف تولید روزانه", "number", {"minimum": 0, "decimals": 2, "section": "۲. مقادیر و واحد"}),
]


class ActivityWorkspaceDialog(QDialog):
    """Activity-centred workspace with dated histories for plan, progress and finance."""

    def __init__(self, activity_id, project_id=None, parent=None):
        super().__init__(parent)
        self.activity_id = int(activity_id)
        self.project_id = _resolve_project_id(project_id)
        self.setLayoutDirection(Qt.RightToLeft)
        self.resize(1080, 720)
        self.activity = None
        root = QVBoxLayout(self)
        self.heading = QLabel()
        self.heading.setStyleSheet(f"font-size:18px;font-weight:700;color:{TEXT};")
        root.addWidget(self.heading)
        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet("background:#EEF4F8;color:#29445A;border:1px solid #D5E2EA;border-radius:6px;padding:8px;")
        root.addWidget(self.summary)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        root.addWidget(self.tabs, 1)
        self.tab_specs = {}
        self._daily_revenue_rows = []
        self._make_tab(
            "عملکرد روزانه", "activity_daily_actual", "actual_date",
            [("actual_date", "تاریخ عملکرد", "date", {}),
             ("quantity", "مقدار عملکرد", "number", {"minimum": 0.01, "decimals": 2}),
             ("notes", "توضیحات / محل اجرا", "text", {})],
            ["تاریخ", "مقدار عملکرد", "توضیحات", "منبع", "درآمد روزانه (ریال)"], "عملکرد روزانه",
        )
        self._make_finance_tab("هزینه", "COST")
        self._make_finance_tab("درآمد", "REVENUE")
        buttons = QDialogButtonBox(QDialogButtonBox.Close)
        buttons.rejected.connect(self.reject)
        buttons.accepted.connect(self.accept)
        root.addWidget(buttons)
        self.refresh()

    def _make_tab(self, title, table_name, date_column, fields, headers, label):
        page = QWidget()
        layout = QVBoxLayout(page)
        note = QLabel(
            "سوابق به ترتیب تاریخ نمایش داده می‌شوند. رکوردهای Excel فقط برای مشاهده هستند؛ "
            "رکوردهای دستی را می‌توان اضافه، ویرایش یا حذف کرد."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{MUTED};")
        layout.addWidget(note)
        table = QTableWidget()
        _configure_table(table, headers)
        layout.addWidget(table, 1)
        actions = QHBoxLayout()
        add = QPushButton("افزودن")
        edit = QPushButton("ویرایش")
        delete = QPushButton("حذف")
        for button in (add, edit, delete):
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        spec = {
            "table": table, "table_name": table_name, "date_column": date_column,
            "fields": fields, "label": label, "kind": "daily",
        }
        self.tab_specs[title] = spec
        add.clicked.connect(lambda _checked=False, s=spec: self._add_daily(s))
        edit.clicked.connect(lambda _checked=False, s=spec: self._edit_daily(s))
        delete.clicked.connect(lambda _checked=False, s=spec: self._delete_daily(s))
        self.tabs.addTab(page, title)

    def _make_finance_tab(self, title, entry_type):
        page = QWidget()
        layout = QVBoxLayout(page)
        self_finance_note = QLabel(
            "این سربرگ هم مبلغ مبنای تخصیص‌یافته به فعالیت را نشان می‌دهد و هم ثبت‌های واقعی تاریخ‌دار را. "
            "ردیف‌های Excel مرجع و فقط‌خواندنی هستند؛ ثبت‌های دستی قابل مدیریت‌اند."
        )
        self_finance_note.setWordWrap(True)
        self_finance_note.setStyleSheet(f"color:{MUTED};")
        if entry_type == "REVENUE":
            self_finance_note.setText(
                "محاسبه درآمد در سربرگ عملکرد روزانه انجام می‌شود. این بخش فقط گزارش درآمد روزانه و تجمعی را "
                "نمایش می‌دهد؛ سوابق قدیمی و مبالغ مبنای تخصیص در این گزارش تکرار نمی‌شوند."
            )
        layout.addWidget(self_finance_note)
        summary = QLabel()
        summary.setStyleSheet(f"color:{BLUE};font-weight:600;")
        layout.addWidget(summary)
        filters = None
        if entry_type == "REVENUE":
            filter_row = QHBoxLayout()
            date_from = QLineEdit()
            date_from.setPlaceholderText("از تاریخ (شمسی)")
            date_to = QLineEdit()
            date_to.setPlaceholderText("تا تاریخ (شمسی)")
            apply_filter = QPushButton("اعمال فیلتر")
            clear_filter = QPushButton("حذف فیلتر")
            for widget in (date_from, date_to, apply_filter, clear_filter):
                filter_row.addWidget(widget)
            layout.addLayout(filter_row)
            filters = {
                "date_from": date_from, "date_to": date_to,
                "apply": apply_filter, "clear": clear_filter,
            }
            table = QTableWidget()
            _configure_table(
                table,
                ["تاریخ", "درآمد روزانه (ریال)", "درآمد تجمعی (ریال)"],
            )
            apply_filter.clicked.connect(lambda _checked=False, s=title: self._apply_revenue_filter(s))
            clear_filter.clicked.connect(lambda _checked=False, s=title: self._clear_revenue_filter(s))
        else:
            table = QTableWidget()
            _configure_table(table, ["تاریخ / دوره", "شرح", "مبلغ (ریال)", "نوع منبع", "توضیحات"])
        layout.addWidget(table, 1)
        actions = QHBoxLayout()
        add = QPushButton(f"افزودن {title}")
        edit = QPushButton("ویرایش")
        delete = QPushButton("حذف")
        for button in (add, edit, delete):
            actions.addWidget(button)
        actions.addStretch()
        layout.addLayout(actions)
        if entry_type == "REVENUE":
            add.hide()
            edit.hide()
            delete.hide()
        spec = {
            "table": table, "entry_type": entry_type, "summary": summary,
            "kind": "finance", "title": title, "filters": filters,
        }
        self.tab_specs[title] = spec
        add.clicked.connect(lambda _checked=False, s=spec: self._add_finance(s))
        edit.clicked.connect(lambda _checked=False, s=spec: self._edit_finance(s))
        delete.clicked.connect(lambda _checked=False, s=spec: self._delete_finance(s))
        self.tabs.addTab(page, title)

    def refresh(self):
        conn = connect()
        try:
            self.activity = conn.execute(
                "SELECT * FROM activity WHERE id=? AND project_id=?",
                (self.activity_id, self.project_id),
            ).fetchone()
            if self.activity is None:
                self.heading.setText("فعالیت پیدا نشد")
                return
            a = self.activity
            control = activity_control(conn, self.activity_id)
            label = " / ".join(str(x) for x in (a["position"], a["zone"], a["title"]) if x)
            self.heading.setText(f"پرونده فعالیت: {a['row_no'] or '—'} - {label}")
            self.summary.setText(
                f"حجم کل: {float(a['quantity'] or 0):,.2f} {a['unit'] or ''}  |  "
                f"پیشرفت: {control['physical_progress_pct']:.1f}%  |  "
                f"عملکرد تجمعی: {control['cumulative_actual_qty']:,.2f}  |  "
                f"مانده: {control['remaining_qty']:,.2f}  |  "
                f"شروع: {format_date(a['start_date']) or '—'}  |  "
                f"پایان برنامه: {format_date(a['finish_date']) or '—'}  |  "
                f"پایان پیش‌بینی: {format_date(a['forecast_finish']) or '—'}"
            )
            for title, spec in self.tab_specs.items():
                if spec["kind"] == "daily":
                    if spec["table_name"] == "activity_daily_actual":
                        rows = conn.execute(
                            """
                            SELECT id,actual_date AS record_date,quantity,source,notes,0 AS source_order
                            FROM activity_daily_actual WHERE activity_id=?
                            UNION ALL
                            SELECT -id AS id,period AS record_date,actual_qty AS quantity,
                                   'EXCEL_PERIOD' AS source,
                                   'عملکرد دوره‌ای واردشده از Excel؛ تاریخ دقیق روزانه در فایل منبع ثبت نشده است' AS notes,
                                   1 AS source_order
                            FROM activity_period
                            WHERE activity_id=? AND source='EXCEL' AND COALESCE(actual_qty,0)>0
                            ORDER BY record_date,source_order,id
                            """,
                            (self.activity_id, self.activity_id),
                        ).fetchall()
                    else:
                        rows = conn.execute(
                            f"SELECT id,{spec['date_column']} AS record_date,quantity,source,"
                            + ("notes" if spec["table_name"] == "activity_daily_actual" else "'' AS notes")
                            + f" FROM {spec['table_name']} WHERE activity_id=? ORDER BY {spec['date_column']},id",
                            (self.activity_id,),
                        ).fetchall()
                    revenue_budget = conn.execute(
                        """
                        SELECT COALESCE(SUM(amount),0) FROM revenue_entry
                        WHERE project_id=? AND activity_id=?
                          AND source IN ('EXCEL_ACTIVITY','MANUAL')
                        """,
                        (self.project_id, self.activity_id),
                    ).fetchone()[0]
                    activity_quantity = max(0.0, float(a["quantity"] or 0))
                    unit_rate = float(revenue_budget or 0) / activity_quantity if activity_quantity else 0.0
                    table = spec["table"]
                    table.setRowCount(len(rows))
                    self._daily_revenue_rows = []
                    cumulative_revenue = 0.0
                    for ri, row in enumerate(rows):
                        record_source = row["source"] or ""
                        record_date = str(row["record_date"] or "") if record_source == "EXCEL_PERIOD" else format_date(row["record_date"])
                        source_label = "Excel - عملکرد دوره‌ای" if record_source == "EXCEL_PERIOD" else record_source
                        quantity = max(0.0, float(row["quantity"] or 0))
                        daily_revenue = quantity * unit_rate if record_source != "EXCEL_PERIOD" else None
                        values = [record_date, f"{quantity:,.2f}"]
                        if spec["table_name"] == "activity_daily_actual":
                            values.append(row["notes"] or "")
                        values.append(source_label)
                        values.append(f"{daily_revenue:,.0f}" if daily_revenue is not None else "—")
                        for ci, value in enumerate(values):
                            item = QTableWidgetItem(str(value))
                            if ci == 0:
                                item.setData(Qt.UserRole, int(row["id"]))
                                item.setData(Qt.UserRole + 1, record_source)
                            table.setItem(ri, ci, item)
                        if daily_revenue is not None:
                            cumulative_revenue += daily_revenue
                            self._daily_revenue_rows.append({
                                "iso_date": str(row["record_date"] or ""),
                                "date": record_date,
                                "daily": daily_revenue,
                                "cumulative": cumulative_revenue,
                            })
                    table.resizeColumnsToContents()
                else:
                    entry_type = spec["entry_type"]
                    if entry_type == "REVENUE":
                        self._refresh_revenue_report(spec)
                        continue
                    if entry_type == "COST":
                        budget_row = conn.execute(
                            """
                            SELECT COALESCE(SUM(amount),0) AS amount
                            FROM cost_entry WHERE project_id=? AND activity_id=?
                              AND source IN ('EXCEL','MANUAL')
                            """,
                            (self.project_id, self.activity_id),
                        ).fetchone()
                        imported_cost_rows = conn.execute(
                            """
                            SELECT id,period AS record_date,category,amount,source,'' AS notes
                            FROM cost_entry WHERE project_id=? AND activity_id=?
                            ORDER BY period,id
                            """,
                            (self.project_id, self.activity_id),
                        ).fetchall()
                        actual_rows = conn.execute(
                            """
                            SELECT id,entry_date AS record_date,category,amount,source,notes
                            FROM actual_finance_entry
                            WHERE project_id=? AND activity_id=? AND entry_type='COST'
                            ORDER BY entry_date,id
                            """,
                            (self.project_id, self.activity_id),
                        ).fetchall()
                        actual_total = sum(float(row["amount"] or 0) for row in actual_rows)
                        spec["summary"].setText(
                            f"مبلغ مبنای هزینه: {float(budget_row['amount'] or 0):,.0f} ریال  |  "
                            f"هزینه واقعی ثبت‌شده: {actual_total:,.0f} ریال"
                        )
                        combined_cost = [("cost_entry", row) for row in imported_cost_rows] + [
                            ("actual_finance_entry", row) for row in actual_rows
                        ]
                        combined_cost.sort(key=lambda pair: (str(pair[1]["record_date"] or ""), pair[0], int(pair[1]["id"])))
                        table = spec["table"]
                        table.setRowCount(len(combined_cost))
                        for ri, (table_name, row) in enumerate(combined_cost):
                            is_actual = table_name == "actual_finance_entry"
                            values = [
                                format_date(row["record_date"]) if is_actual else str(row["record_date"] or ""),
                                row["category"] or "", f"{float(row['amount'] or 0):,.0f}",
                                ("واقعی " if is_actual else "مبنای هزینه ") + (row["source"] or ""),
                                row["notes"] or "",
                            ]
                            for ci, value in enumerate(values):
                                item = QTableWidgetItem(str(value))
                                if ci == 0:
                                    item.setData(Qt.UserRole, int(row["id"]))
                                    item.setData(Qt.UserRole + 1, row["source"] or "")
                                    item.setData(Qt.UserRole + 2, table_name)
                                table.setItem(ri, ci, item)
                        table.resizeColumnsToContents()
                        continue

                    budget_table = "revenue_entry"
                    budget_rows = conn.execute(
                        f"SELECT id,period AS record_date,category,amount,source,'' AS notes "
                        f"FROM {budget_table} WHERE project_id=? AND activity_id=?",
                        (self.project_id, self.activity_id),
                    ).fetchall()
                    actual_rows = conn.execute(
                        """
                        SELECT id,entry_date AS record_date,category,amount,source,notes
                        FROM actual_finance_entry
                        WHERE project_id=? AND activity_id=? AND entry_type=?
                        """,
                        (self.project_id, self.activity_id, entry_type),
                    ).fetchall()
                    combined = [(budget_table, row) for row in budget_rows] + [
                        ("actual_finance_entry", row) for row in actual_rows
                    ]
                    combined.sort(key=lambda pair: (str(pair[1]["record_date"] or ""), int(pair[1]["id"])))
                    table = spec["table"]
                    table.setRowCount(len(combined))
                    budget_total = sum(float(row["amount"] or 0) for table_name, row in combined if table_name == budget_table)
                    actual_total = sum(float(row["amount"] or 0) for table_name, row in combined if table_name == "actual_finance_entry")
                    spec["summary"].setText(
                        f"مبلغ مبنا/تخصیص‌یافته: {budget_total:,.0f} ریال  |  "
                        f"{'درآمد' if entry_type == 'REVENUE' else 'هزینه'} واقعی ثبت‌شده: {actual_total:,.0f} ریال"
                    )
                    for ri, (table_name, row) in enumerate(combined):
                        source = row["source"] or ""
                        values = [
                            format_date(row["record_date"]) if table_name == "actual_finance_entry" else str(row["record_date"] or ""),
                            row["category"] or "", f"{float(row['amount'] or 0):,.0f}",
                            ("واقعی دستی" if table_name == "actual_finance_entry" else "بودجه " + source),
                            row["notes"] or "",
                        ]
                        for ci, value in enumerate(values):
                            item = QTableWidgetItem(str(value))
                            if ci == 0:
                                item.setData(Qt.UserRole, int(row["id"]))
                                item.setData(Qt.UserRole + 1, source)
                                item.setData(Qt.UserRole + 2, table_name)
                            table.setItem(ri, ci, item)
                    table.resizeColumnsToContents()
        finally:
            conn.close()

    def _refresh_revenue_report(self, spec):
        filters = spec.get("filters") or {}
        start_text = filters.get("date_from").text().strip() if filters else ""
        end_text = filters.get("date_to").text().strip() if filters else ""
        try:
            start_date = normalize_date(start_text) if start_text else None
            end_date = normalize_date(end_text) if end_text else None
        except ValueError:
            QMessageBox.warning(self, "تاریخ نامعتبر", "تاریخ فیلتر را به‌صورت شمسی معتبر وارد کنید.")
            return
        if start_date and end_date and start_date > end_date:
            QMessageBox.warning(self, "بازه نامعتبر", "تاریخ شروع فیلتر نباید بعد از تاریخ پایان باشد.")
            return

        all_rows = self._daily_revenue_rows
        filtered = [
            row for row in all_rows
            if (start_date is None or row["iso_date"] >= start_date)
            and (end_date is None or row["iso_date"] <= end_date)
        ]
        table = spec["table"]
        table.setRowCount(len(filtered))
        for index, row in enumerate(filtered):
            values = [row["date"], f"{row['daily']:,.0f}", f"{row['cumulative']:,.0f}"]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                table.setItem(index, column, item)
        selected_total = sum(row["daily"] for row in filtered)
        cumulative_total = filtered[-1]["cumulative"] if filtered else 0.0
        spec["summary"].setText(
            f"درآمد کل بازه انتخاب‌شده: {selected_total:,.0f} ریال  |  "
            f"درآمد تجمعی تا پایان بازه: {cumulative_total:,.0f} ریال"
        )
        table.resizeColumnsToContents()

    def _apply_revenue_filter(self, title):
        spec = self.tab_specs.get(title)
        if spec:
            self._refresh_revenue_report(spec)

    def _clear_revenue_filter(self, title):
        spec = self.tab_specs.get(title)
        if not spec:
            return
        filters = spec.get("filters") or {}
        filters["date_from"].clear()
        filters["date_to"].clear()
        self._refresh_revenue_report(spec)

    def _selected_row(self, spec):
        row = spec["table"].currentRow()
        if row < 0:
            QMessageBox.information(self, "انتخاب رکورد", "ابتدا یک سابقه را از جدول انتخاب کنید.")
            return None
        item = spec["table"].item(row, 0)
        if item is None:
            return None
        return {
            "id": item.data(Qt.UserRole),
            "source": item.data(Qt.UserRole + 1),
            "table_name": item.data(Qt.UserRole + 2),
        }

    def _add_daily(self, spec):
        self._daily_dialog(spec)

    def _edit_daily(self, spec):
        selected = self._selected_row(spec)
        if not selected:
            return
        if selected["source"] == "EXCEL_PERIOD":
            conn = connect()
            try:
                row = conn.execute(
                    "SELECT * FROM activity_period WHERE id=? AND activity_id=? AND source='EXCEL'",
                    (-int(selected["id"]), self.activity_id),
                ).fetchone()
            finally:
                conn.close()
            if row:
                form = RecordDialog(
                    "ویرایش عملکرد دوره‌ای Excel",
                    [
                        ("planned_qty", "مقدار برنامه دوره", "number", {"minimum": 0, "decimals": 2}),
                        ("actual_qty", "مقدار عملکرد دوره", "number", {"minimum": 0, "decimals": 2}),
                    ],
                    dict(row), self,
                )
                if form.exec() != QDialog.Accepted:
                    return
                values = form.values()
                conn = connect()
                try:
                    conn.execute(
                        "UPDATE activity_period SET planned_qty=?,actual_qty=? WHERE id=? AND activity_id=? AND source='EXCEL'",
                        (values["planned_qty"], values["actual_qty"], row["id"], self.activity_id),
                    )
                    conn.commit()
                finally:
                    conn.close()
                self.refresh()
            return
        if selected["source"] not in ("MANUAL", "EXCEL"):
            QMessageBox.information(self, "رکورد مرجع", "این نوع سابقه از این بخش قابل ویرایش نیست.")
            return
        conn = connect()
        try:
            row = conn.execute(
                f"SELECT * FROM {spec['table_name']} WHERE id=? AND activity_id=? AND source=?",
                (selected["id"], self.activity_id, selected["source"]),
            ).fetchone()
        finally:
            conn.close()
        if row:
            self._daily_dialog(spec, dict(row))

    def _daily_dialog(self, spec, existing=None):
        fields = spec["fields"]
        form = RecordDialog(
            f"{'ویرایش' if existing else 'افزودن'} {spec['label']}",
            fields, existing, self,
        )
        if form.exec() != QDialog.Accepted:
            return
        values = form.values()
        date_key = spec["date_column"]
        if not values.get(date_key) or values.get("quantity", 0) <= 0:
            QMessageBox.warning(self, "ورودی ناقص", "تاریخ و مقدار باید معتبر و مقدار بزرگ‌تر از صفر باشد.")
            return
        try:
            normalized_date = normalize_date(values[date_key])
        except ValueError as error:
            QMessageBox.warning(self, "تاریخ نامعتبر", str(error))
            return
        conn = connect()
        try:
            if existing is None:
                conn.execute(
                    f"INSERT INTO {spec['table_name']}(activity_id,{date_key},quantity,source"
                    + (",notes" if "notes" in values else "")
                    + ") VALUES(?,?,?,'MANUAL'" + (",?" if "notes" in values else "") + ")",
                    (self.activity_id, normalized_date, values["quantity"], *([values.get("notes", "")] if "notes" in values else [])),
                )
            else:
                conn.execute(
                    f"UPDATE {spec['table_name']} SET {date_key}=?,quantity=?"
                    + (",notes=?" if "notes" in values else "")
                    + " WHERE id=? AND activity_id=? AND source=?",
                    (normalized_date, values["quantity"], *([values.get("notes", "")] if "notes" in values else []), existing["id"], self.activity_id, existing.get("source", "MANUAL")),
                )
            if spec["table_name"] == "activity_daily_actual":
                update_activity_rollup(conn, self.activity_id)
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            QMessageBox.warning(self, "تاریخ تکراری", "برای این فعالیت در این تاریخ رکورد دیگری وجود دارد.")
            return
        finally:
            conn.close()
        self.refresh()

    def _delete_daily(self, spec):
        selected = self._selected_row(spec)
        if not selected:
            return
        is_excel_period = selected["source"] == "EXCEL_PERIOD"
        if selected["source"] not in ("MANUAL", "EXCEL", "EXCEL_PERIOD"):
            QMessageBox.information(self, "رکورد مرجع", "این نوع سابقه از این بخش قابل حذف نیست.")
            return
        confirmation = (
            "این عملکرد دوره‌ای واردشده از Excel از پایگاه داده حذف شود؟"
            if is_excel_period else
            "این عملکرد روزانه واردشده از Excel از پایگاه داده حذف شود؟"
            if selected["source"] == "EXCEL" else
            "رکورد انتخاب‌شده حذف شود؟"
        )
        if QMessageBox.question(self, "تأیید حذف", confirmation, QMessageBox.Yes | QMessageBox.No, QMessageBox.No) != QMessageBox.Yes:
            return
        conn = connect()
        try:
            if is_excel_period:
                conn.execute(
                    "DELETE FROM activity_period WHERE id=? AND activity_id=? AND source='EXCEL'",
                    (-int(selected["id"]), self.activity_id),
                )
            else:
                conn.execute(
                    f"DELETE FROM {spec['table_name']} WHERE id=? AND activity_id=? AND source=?",
                    (selected["id"], self.activity_id, selected["source"]),
                )
                if spec["table_name"] == "activity_daily_actual":
                    update_activity_rollup(conn, self.activity_id)
            conn.commit()
        finally:
            conn.close()
        self.refresh()

    def _finance_dialog(self, spec, existing=None):
        is_actual = existing is not None and existing.get("_table") == "actual_finance_entry"
        table_name = existing.get("_table") if existing else "actual_finance_entry"
        if existing is not None and table_name in ("cost_entry", "revenue_entry"):
            fields = [
                ("period", "دوره", "text", {}),
                ("category", "شرح", "text", {}),
                ("amount", "مبلغ مبنا (ریال)", "number", {"minimum": 0, "decimals": 0}),
            ]
        else:
            fields = [
                ("entry_date", "تاریخ", "date", {}),
                ("period", "دوره گزارش", "text", {}),
                ("category", "شرح / دسته", "text", {}),
                ("amount", "مبلغ (ریال)", "number", {"minimum": 0, "decimals": 0}),
                ("is_unplanned", "هزینه پیش‌بینی‌نشده؟", "choice", {"choices": ["خیر", "بله"]}),
                ("notes", "توضیحات", "text", {}),
            ]
        initial = dict(existing or {})
        if "is_unplanned" in initial:
            initial["is_unplanned"] = "بله" if initial.get("is_unplanned") else "خیر"
        form = RecordDialog(
            f"{'ویرایش' if existing else 'افزودن'} {spec['title']}",
            fields, initial, self,
        )
        if form.exec() != QDialog.Accepted:
            return
        values = form.values()
        if not values.get("category") or values.get("amount", 0) <= 0:
            QMessageBox.warning(self, "ورودی ناقص", "شرح و مبلغ مثبت الزامی است.")
            return
        conn = connect()
        try:
            if table_name in ("cost_entry", "revenue_entry"):
                if not values.get("period"):
                    QMessageBox.warning(self, "ورودی ناقص", "دوره و شرح الزامی است.")
                    return
                if existing is None or existing.get("id") is None:
                    conn.execute(
                        f"INSERT INTO {table_name}(project_id,activity_id,period,category,amount,source) VALUES(?,?,?,?,?,'MANUAL')",
                        (self.project_id, self.activity_id, values["period"], values["category"], values["amount"]),
                    )
                else:
                    conn.execute(
                        f"UPDATE {table_name} SET period=?,category=?,amount=? WHERE id=? AND project_id=? AND activity_id=?",
                        (values["period"], values["category"], values["amount"], existing["id"], self.project_id, self.activity_id),
                    )
            else:
                try:
                    entry_date = normalize_date(values["entry_date"])
                except ValueError as error:
                    QMessageBox.warning(self, "تاریخ نامعتبر", str(error))
                    return
                record_actual(
                    conn, project_id=self.project_id, activity_id=self.activity_id,
                    entry_date=entry_date, period=values["period"],
                    entry_type=spec["entry_type"], category=values["category"],
                    amount=values["amount"], notes=values.get("notes", ""),
                    is_unplanned=(values.get("is_unplanned") == "بله"),
                    entry_id=existing["id"] if existing else None,
                )
            conn.commit()
        except (ValueError, sqlite3.Error) as error:
            conn.rollback()
            QMessageBox.warning(self, "ثبت ناموفق", str(error))
            return
        finally:
            conn.close()
        self.refresh()

    def _add_finance(self, spec):
        if spec["entry_type"] == "REVENUE":
            return
        if spec["entry_type"] == "COST":
            self._finance_dialog(spec)
            return
        choice = QMessageBox.question(
            self, f"افزودن {spec['title']}",
            "برای افزودن «بودجه/مبلغ مبنا» پاسخ بله و برای افزودن «ثبت واقعی تاریخ‌دار» پاسخ خیر را انتخاب کنید.",
            QMessageBox.Yes | QMessageBox.No | QMessageBox.Cancel,
            QMessageBox.No,
        )
        if choice == QMessageBox.Cancel:
            return
        if choice == QMessageBox.Yes:
            self._finance_dialog(spec, {"_table": "cost_entry"})
        else:
            self._finance_dialog(spec)

    def _edit_finance(self, spec):
        selected = self._selected_row(spec)
        if not selected:
            return
        table_name = selected["table_name"]
        conn = connect()
        try:
            row = conn.execute(
                f"SELECT * FROM {table_name} WHERE id=? AND "
                + ("project_id=? AND activity_id=?" if table_name != "actual_finance_entry" else "project_id=? AND activity_id=? AND entry_type=?"),
                (selected["id"], self.project_id, self.activity_id, *([spec["entry_type"]] if table_name == "actual_finance_entry" else [])),
            ).fetchone()
        finally:
            conn.close()
        if row:
            data = dict(row)
            data["_table"] = table_name
            self._finance_dialog(spec, data)

    def _delete_finance(self, spec):
        selected = self._selected_row(spec)
        if not selected:
            return
        if QMessageBox.question(
            self, "تأیید حذف",
            "رکورد مالی انتخاب‌شده حذف شود؟\nدر صورت Excel بودن، ردیف مرجع نیز از پایگاه داده حذف خواهد شد.",
            QMessageBox.Yes | QMessageBox.No, QMessageBox.No
        ) != QMessageBox.Yes:
            return
        table_name = selected["table_name"]
        conn = connect()
        try:
            conn.execute(
                f"DELETE FROM {table_name} WHERE id=? AND project_id=? AND activity_id=?"
                + (" AND entry_type=?" if table_name == "actual_finance_entry" else "")
                ,
                (selected["id"], self.project_id, self.activity_id, *([spec["entry_type"]] if table_name == "actual_finance_entry" else [])),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh()


class ScheduleToolsDialog(QDialog):
    """Keep advanced scheduling actions available without crowding the daily workspace."""

    TOOL_GROUPS = (
        (
            "برنامه‌ریزی و تقویم",
            (
                ("مدیریت پیش‌نیازها", "manage_dependencies"),
                ("مدیریت برنامه روزانه", "manage_daily_plan"),
                ("مدیریت تعطیلات", "manage_holidays"),
            ),
        ),
        (
            "تحلیل زمان‌بندی",
            (
                ("مسیر بحرانی پویا", "show_critical_path"),
                ("CPM برنامه ثبت‌شده", "show_baseline_critical_path"),
            ),
        ),
        (
            "خط مبنا و کنترل تأخیر",
            (
                ("ثبت خط مبنای مصوب", "capture_schedule_baseline"),
                ("مقایسه با خط مبنا", "show_baseline_comparison"),
                ("تحلیل تأخیر پروژه", "show_delay_analysis"),
                ("دفتر رویدادهای تأخیر", "show_delay_events"),
            ),
        ),
    )

    def __init__(self, activity_page, parent=None):
        super().__init__(parent or activity_page)
        self.setWindowTitle("ابزارهای زمان‌بندی و کنترل تأخیر")
        self.setLayoutDirection(Qt.RightToLeft)
        self.setMinimumWidth(430)
        self.tool_buttons = {}

        root = QVBoxLayout(self)
        note = QLabel(
            "ابزارهای تخصصی برنامه‌ریزی در این پنجره قرار دارند. "
            "برای کار روزمره، فهرست فعالیت‌ها و پرونده هر فعالیت را استفاده کنید."
        )
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{MUTED};")
        root.addWidget(note)

        for group_title, tools in self.TOOL_GROUPS:
            group = QGroupBox(group_title)
            group_layout = QVBoxLayout(group)
            for label, method_name in tools:
                action = getattr(activity_page, method_name)
                button = QPushButton(label)
                button.setObjectName(f"schedule_tool_{method_name}")
                button.setMinimumHeight(34)
                button.clicked.connect(
                    lambda _checked=False, callback=action: callback()
                )
                group_layout.addWidget(button)
                self.tool_buttons[label] = button
            root.addWidget(group)

        close_button = QPushButton("بستن")
        close_button.clicked.connect(self.accept)
        root.addWidget(close_button)


class ActivityPage(RecordPage):
    def __init__(self, title, progress_only=False, project_id=None):
        self.progress_only = progress_only
        query = (
            "SELECT * FROM activity WHERE project_id=? "
            "ORDER BY delay_days DESC, row_no"
        )
        columns = [
            ("row_no", "ردیف", None),
            ("position", "موقعیت", None),
            ("zone", "جبهه کاری", None),
            ("title", "شرح فعالیت", None),
            ("unit", "واحد", None),
            ("quantity", "حجم کل", lambda v, _r: f"{v or 0:,.2f}"),
            ("finish_date", "پایان برنامه", None),
            ("planned_qty", "برنامه کل بازه", lambda v, _r: f"{v or 0:,.2f}"),
            ("actual_qty", "عملکرد کل بازه", lambda v, _r: f"{v or 0:,.2f}"),
            ("variance_qty", "انحراف کل بازه", lambda v, _r: f"{v or 0:,.2f}"),
            ("achievement_pct", "تحقق برنامه", lambda v, _r: f"{v or 0:.1f}%"),
            ("remaining_qty", "مانده واقعی", lambda v, _r: f"{v or 0:,.2f}"),
            ("progress", "پیشرفت", lambda v, _r: f"{(v or 0) * 100:.1f}%"),
            ("forecast_finish", "پایان پیش‌بینی", None),
            ("forecast_status", "وضعیت پیش‌بینی", None),
            ("overdue_days", "روزهای سررسید گذشته", lambda v, _r: f"{v or 0} روز"),
            ("delay_days", "تأخیر", lambda v, _r: f"{v or 0} روز"),
            ("latest_actual_date", "آخرین تاریخ عملکرد", None),
            ("actual_cost_total", "هزینه واقعی تجمعی", lambda v, _r: f"{v or 0:,.0f}"),
            ("calculated_revenue_total", "درآمد محاسباتی تجمعی", lambda v, _r: f"{v or 0:,.0f}"),
        ]
        super().__init__(
            title,
            query,
            columns,
            ACTIVITY_FIELDS,
            "activity",
            project_id=project_id,
        )
        self.schedule_notice = QLabel()
        self.schedule_notice.setWordWrap(True)
        self.schedule_notice.setStyleSheet(f"color:{MUTED};")
        self.layout().insertWidget(1, self.schedule_notice)
        self.schedule_tools_button = QPushButton("ابزارهای زمان‌بندی و کنترل تأخیر")
        self.schedule_tools_button.setToolTip(
            "مدیریت پیش‌نیازها، تقویم، خط مبنا، مسیر بحرانی و رویدادهای تأخیر"
        )
        self.schedule_tools_button.clicked.connect(self.open_schedule_tools)
        self.layout().itemAt(2).layout().addWidget(self.schedule_tools_button)
        if progress_only:
            self.add_button.hide()
            self.edit_button.hide()
            self.delete_button.hide()
        else:
            self.add_button.setText("افزودن فعالیت")
            self.edit_button.setText("ویرایش فعالیت")
            self.delete_button.setText("حذف فعالیت")

        self.workflow_notice = QLabel(
            "از فهرست فعالیت‌ها، فعالیت موردنظر را پیدا کن و پرونده آن را باز کن. سوابق تاریخ‌دار برنامه و عملکرد در سربرگ‌های جداگانه همان پرونده نمایش داده می‌شوند. "
            "رکوردهای Excel مرجع و فقط‌خواندنی هستند؛ رکوردهای دستی از داخل پرونده قابل افزودن، ویرایش و حذف‌اند."
            if progress_only else
            "مسیر کار: فعالیت و حجم کل را تعریف کن؛ تاریخ‌ها و پیش‌نیازها را کنترل کن؛ سپس عملکرد واقعی را در بخش «پیشرفت فیزیکی» ثبت کن. "
            "مانده و درصد پیشرفت از داده‌های عملکرد محاسبه می‌شوند و نباید دستی وارد شوند."
        )
        self.workflow_notice.setWordWrap(True)
        self.workflow_notice.setStyleSheet(
            "background:#EEF4F8;color:#29445A;border:1px solid #D5E2EA;border-radius:6px;padding:8px 10px;"
        )
        self.layout().insertWidget(3, self.workflow_notice)

        filter_layout = QHBoxLayout()
        filter_layout.addWidget(QLabel("فیلتر موقعیت:"))
        self.position_filter = QComboBox()
        self.position_filter.addItem("همه موقعیت‌ها", None)
        filter_layout.addWidget(self.position_filter)
        filter_layout.addWidget(QLabel("فیلتر فعالیت:"))
        self.activity_filter = QComboBox()
        self.activity_filter.addItem("همه فعالیت‌ها", None)
        self.activity_filter.setMinimumWidth(250)
        filter_layout.addWidget(self.activity_filter)
        self.search_filter = QLineEdit()
        self.search_filter.setPlaceholderText("جستجوی متن در موقعیت، جبهه یا شرح فعالیت")
        filter_layout.addWidget(self.search_filter, 1)
        self.layout().insertLayout(3, filter_layout)
        self.position_filter.currentIndexChanged.connect(
            lambda _index: self.refresh(recalculate_schedule=False)
        )
        self.activity_filter.currentIndexChanged.connect(
            lambda _index: self.refresh(recalculate_schedule=False)
        )
        self.search_filter.textChanged.connect(
            lambda _text: self.refresh(recalculate_schedule=False)
        )
        filter_layout.addWidget(QLabel("وضعیت:"))
        self.status_filter = QComboBox()
        self.status_filter.addItem("همه وضعیت‌ها", "all")
        self.status_filter.addItem("دارای تأخیر", "delayed")
        self.status_filter.addItem("شروع‌نشده و عقب‌افتاده", "overdue")
        self.status_filter.addItem("مسدود به علت پیش‌نیاز", "blocked")
        self.status_filter.addItem("زمان‌بندی مجددشده", "rescheduled")
        self.status_filter.addItem("در حال اجرا", "active")
        self.status_filter.addItem("تکمیل‌شده", "complete")
        self.status_filter.addItem("شروع‌نشده", "not_started")
        filter_layout.addWidget(self.status_filter)
        filter_layout.addWidget(QLabel("مرتب‌سازی:"))
        self.sort_filter = QComboBox()
        self.sort_filter.addItem("ترتیب ردیف", "row")
        self.sort_filter.addItem("بیشترین تأخیر", "delay")
        self.sort_filter.addItem("بیشترین پیشرفت", "progress")
        self.sort_filter.addItem("شرح فعالیت", "title")
        self.sort_filter.addItem("پایان برنامه", "finish")
        filter_layout.addWidget(self.sort_filter)
        self.status_filter.currentIndexChanged.connect(
            lambda _index: self.refresh(recalculate_schedule=False)
        )
        self.sort_filter.currentIndexChanged.connect(
            lambda _index: self.refresh(recalculate_schedule=False)
        )
        self.open_workspace_button = QPushButton("باز کردن پرونده فعالیت")
        self.open_workspace_button.clicked.connect(self.open_workspace)
        self.layout().itemAt(2).layout().addWidget(self.open_workspace_button)
        self.table.cellDoubleClicked.disconnect()
        self.table.cellClicked.connect(self._open_workspace_from_row)
        self._updating_filter_choices = False
        self.refresh()

    def _selected_record(self):
        row_index = self.table.currentRow()
        if row_index < 0:
            QMessageBox.information(self, "انتخاب فعالیت", "ابتدا یک فعالیت را از فهرست انتخاب کنید.")
            return None
        first = self.table.item(row_index, 0)
        activity_id = first.data(Qt.UserRole) if first is not None else None
        return next((record for record in self.records if int(record["id"]) == int(activity_id)), None) if activity_id is not None else None

    def _open_workspace_from_row(self, row, _column):
        if row < 0 or row >= len(self.records):
            return
        self.table.selectRow(row)
        activity = self.records[row]
        self.open_workspace(activity_id=activity["id"])

    def open_workspace(self, activity_id=None):
        if activity_id is None:
            activity = self._selected_record()
            if activity is None:
                return
            activity_id = activity["id"]
        dialog = ActivityWorkspaceDialog(activity_id, self.project_id, self)
        dialog.exec()
        self.refresh(recalculate_schedule=False)

    def open_schedule_tools(self):
        dialog = ScheduleToolsDialog(self, self)
        dialog.exec()

    def show_critical_path(self):
        conn = connect()
        try:
            result = calculate_dynamic_critical_path(
                conn, project_id=self.project_id, as_of=date.today()
            )
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "تحلیل مسیر بحرانی", str(error))
            return
        finally:
            conn.close()

        if result.get("cycle"):
            QMessageBox.warning(
                self,
                "خطای مسیر بحرانی پویا",
                "در روابط پیش‌نیازی چرخه وجود دارد؛ تحلیل قابل محاسبه نیست. فعالیت‌ها: "
                + "، ".join(result.get("cycle_titles", [])),
            )
            return
        dialog = DynamicCriticalPathDialog(result, self)
        dialog.exec()

    def show_delay_analysis(self):
        conn = connect()
        try:
            baselines = list_schedule_baselines(conn, self.project_id)
            if not baselines:
                QMessageBox.information(
                    self,
                    "تحلیل تأخیر پروژه",
                    "برای تحلیل تأخیر ابتدا باید خط مبنای مصوب ثبت شود.",
                )
                return
            labels = [
                f"{item['name']} | {item['created_at']} | {item['activity_count']} فعالیت"
                for item in baselines
            ]
            selected, accepted = QInputDialog.getItem(
                self, "انتخاب خط مبنا", "نسخه مبنای مقایسه:", labels, 0, False
            )
            if not accepted:
                return
            baseline = baselines[labels.index(selected)]
            report = analyze_project_delay(
                conn, baseline["id"], as_of=date.today()
            )
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "تحلیل تأخیر پروژه", str(error))
            return
        finally:
            conn.close()

        if report.get("cycle"):
            QMessageBox.warning(
                self,
                "خطای تحلیل تأخیر",
                "در شبکه برنامه یا روابط جاری چرخه وجود دارد؛ تحلیل قابل محاسبه نیست. "
                + "، ".join(report.get("cycle_titles", [])),
            )
            return
        dialog = ProjectDelayAnalysisDialog(report, self)
        dialog.exec()

    def show_delay_events(self):
        dialog = DelayEventRegisterDialog(self.project_id, self)
        dialog.exec()

    def show_baseline_critical_path(self):
        conn = connect()
        try:
            activities = [
                dict(row)
                for row in conn.execute(
                    "SELECT id, title, duration_days, start_date, finish_date "
                    "FROM activity WHERE project_id=? ORDER BY row_no, id",
                    (self.project_id,),
                ).fetchall()
            ]
            dependencies = [
                dict(row)
                for row in conn.execute(
                    "SELECT activity_id, predecessor_activity_id, relation_type, lag_days "
                    "FROM activity_dependency WHERE project_id=?",
                    (self.project_id,),
                ).fetchall()
            ]
            holidays = [
                row["holiday_date"]
                for row in conn.execute(
                    "SELECT holiday_date FROM calendar_holiday "
                    "WHERE project_id=? ORDER BY holiday_date",
                    (self.project_id,),
                ).fetchall()
            ]
            result = analyze_critical_path(
                activities, dependencies, holidays=holidays
            )
        finally:
            conn.close()

        if result["cycle"]:
            QMessageBox.warning(
                self,
                "خطای CPM برنامه ثبت‌شده",
                "در وابستگی فعالیت‌ها چرخه وجود دارد؛ تحلیل قابل محاسبه نیست. فعالیت‌ها: "
                + "، ".join(result.get("cycle_titles", [])),
            )
            return
        critical = [item for item in result["activities"] if item["critical"]]
        lines = [
            "این خروجی فقط از تاریخ‌ها و مدت‌های ثبت‌شده در برنامه استفاده می‌کند؛ "
            "عملکرد واقعی و مانده کار در آن دخالت ندارند.",
            f"مدت کل محاسباتی: {result['project_duration_days']} روز برنامه‌ای",
            f"تعداد فعالیت‌های بحرانی: {len(critical)}",
            "",
        ]
        for item in critical:
            start = format_date(item["earliest_start"]) if item["earliest_start"] else "—"
            finish = format_date(item["earliest_finish"]) if item["earliest_finish"] else "—"
            lines.append(f"{item['title']} | شروع: {start} | پایان: {finish}")
        lines.extend([
            "",
            f"تعطیلات ثبت‌شده در تقویم: {len(holidays)} روز.",
        ])
        QMessageBox.information(
            self, "CPM برنامه ثبت‌شده (بدون Actual)", "\n".join(lines)
        )

    def capture_schedule_baseline(self):
        name, accepted = QInputDialog.getText(
            self,
            "ثبت خط مبنای برنامه",
            "نام نسخه مصوب:",
            QLineEdit.Normal,
            f"خط مبنای مصوب - {date.today().isoformat()}",
        )
        if not accepted:
            return
        conn = connect()
        try:
            schedule = calculate_schedule(conn, project_id=self.project_id, persist=False)
            if schedule.get("cycle"):
                QMessageBox.warning(
                    self,
                    "خطای برنامه",
                    "به علت وجود چرخه در روابط پیش‌نیازی، خط مبنا ثبت نشد. ابتدا روابط فعالیت‌ها را اصلاح کنید.",
                )
                return
            baseline_id = create_schedule_baseline(
                conn,
                project_id=self.project_id,
                name=name,
                notes="ثبت از صفحه برنامه عملیاتی",
            )
            conn.commit()
        except (ValueError, sqlite3.Error) as error:
            conn.rollback()
            QMessageBox.warning(self, "ثبت خط مبنا ناموفق", str(error))
            return
        finally:
            conn.close()
        QMessageBox.information(
            self,
            "خط مبنا ثبت شد",
            f"نسخه «{name.strip()}» با شناسه {baseline_id} ثبت شد. "
            "این نسخه تاریخی است و با تغییر برنامه جاری بازنویسی نمی‌شود.",
        )

    def show_baseline_comparison(self):
        conn = connect()
        try:
            baselines = list_schedule_baselines(conn, self.project_id)
            if not baselines:
                QMessageBox.information(
                    self,
                    "مقایسه برنامه",
                    "هنوز خط مبنایی ثبت نشده است. ابتدا نسخه مصوب برنامه را ثبت کنید.",
                )
                return
            labels = [
                f"{item['name']} | {item['created_at']} | {item['activity_count']} فعالیت"
                for item in baselines
            ]
            selected, accepted = QInputDialog.getItem(
                self, "انتخاب خط مبنا", "نسخه مورد مقایسه:", labels, 0, False
            )
            if not accepted:
                return
            index = labels.index(selected)
            comparison = compare_schedule_to_baseline(
                conn, baselines[index]["id"], as_of=date.today()
            )
        finally:
            conn.close()

        if comparison.get("cycle"):
            QMessageBox.warning(
                self,
                "خطای تحلیل",
                "در روابط جاری فعالیت‌ها چرخه وجود دارد؛ مقایسه قابل انجام نیست.",
            )
            return

        variance = comparison.get("project_finish_variance_calendar_days")
        if variance is None:
            variance_text = "نامشخص"
        elif variance > 0:
            variance_text = f"{variance} روز تقویمی دیرتر"
        elif variance < 0:
            variance_text = f"{abs(variance)} روز تقویمی زودتر"
        else:
            variance_text = "بدون انحراف تاریخ پایان"

        lines = [
            f"خط مبنا: {comparison['baseline_name']}",
            f"پایان خط مبنا: {format_date(comparison['baseline_project_finish']) if comparison['baseline_project_finish'] else '—'}",
            f"پایان پیش‌بینی: {format_date(comparison['forecast_project_finish']) if comparison['forecast_project_finish'] else '—'}",
            f"انحراف پایان پروژه: {variance_text}",
            "",
            "فعالیت‌های دارای تأخیر نسبت به خط مبنا:",
        ]
        delayed = [
            item for item in comparison["activities"]
            if item["finish_variance_calendar_days"] is not None
            and item["finish_variance_calendar_days"] > 0
        ]
        delayed.sort(key=lambda item: item["finish_variance_calendar_days"], reverse=True)
        if not delayed:
            lines.append("موردی شناسایی نشد.")
        for item in delayed[:12]:
            row_label = item["row_no"] if item["row_no"] is not None else item["activity_id"]
            lines.append(
                f"ردیف {row_label} - {item['title']}: "
                f"{item['finish_variance_calendar_days']} روز تقویمی تأخیر"
            )
        lines.extend([
            "",
            "مبنای انحراف فعالیت‌ها در این گزارش، اختلاف تاریخ پایان پیش‌بینی با پایان خط مبنا بر حسب روز تقویمی است؛ "
            "این شاخص با تأخیر روز برنامه‌ای و شناوری مسیر بحرانی یکسان نیست.",
        ])
        QMessageBox.information(self, "مقایسه با خط مبنا", "\n".join(lines))

    def manage_daily_plan(self):
        activity = self._selected_record()
        if activity is None:
            return

        dialog = QDialog(self)
        dialog.setWindowTitle(f"برنامه روزانه: {activity['title'] or activity['id']}")
        dialog.setLayoutDirection(Qt.RightToLeft)
        dialog.resize(760, 480)
        root = QVBoxLayout(dialog)
        note = QLabel(
            f"مقادیر را با واحد «{activity['unit'] or 'واحد فعالیت'}» وارد کنید. "
            "برنامه واردشده از Excel قابل بازنویسی نیست؛ فقط می‌توانید برای تاریخ‌های خالی برنامه دستی اضافه کنید. "
            "برای تغییر یا حذف، فقط ردیف‌های MANUAL قابل ویرایش هستند. "
            "مقدار برنامه در تاریخ تعطیلی ثبت‌شده از جمع برنامه و تحقق برنامه حذف می‌شود."
        )
        note.setWordWrap(True)
        root.addWidget(note)

        table = QTableWidget()
        _configure_table(table, ["تاریخ برنامه", f"مقدار برنامه ({activity['unit'] or ''})", "منبع"])
        root.addWidget(table)

        def load_plan():
            conn = connect()
            try:
                rows = conn.execute(
                    """
                    SELECT id,plan_date,quantity,source
                    FROM activity_daily_plan
                    WHERE activity_id=?
                    ORDER BY plan_date
                    """,
                    (activity["id"],),
                ).fetchall()
            finally:
                conn.close()
            table.setRowCount(len(rows))
            for row_index, row in enumerate(rows):
                date_item = QTableWidgetItem(format_date(row["plan_date"]))
                date_item.setData(Qt.UserRole, row["id"])
                table.setItem(row_index, 0, date_item)
                table.setItem(row_index, 1, QTableWidgetItem(f"{float(row['quantity'] or 0):,.2f}"))
                table.setItem(row_index, 2, QTableWidgetItem(row["source"] or "EXCEL"))
            table.resizeColumnsToContents()

        def selected_plan():
            row_index = table.currentRow()
            if row_index < 0:
                QMessageBox.information(dialog, "انتخاب برنامه", "ابتدا یک ردیف برنامه را انتخاب کنید.")
                return None
            cell = table.item(row_index, 0)
            plan_id = cell.data(Qt.UserRole) if cell is not None else None
            if plan_id is None:
                return None
            conn = connect()
            try:
                row = conn.execute(
                    """
                    SELECT id,plan_date,quantity,source
                    FROM activity_daily_plan
                    WHERE id=? AND activity_id=?
                    """,
                    (plan_id, activity["id"]),
                ).fetchone()
                return dict(row) if row is not None else None
            finally:
                conn.close()

        def save_plan(existing=None):
            if existing is not None and existing.get("source") != "MANUAL":
                QMessageBox.warning(
                    dialog, "برنامه مرجع Excel",
                    "این ردیف از Excel وارد شده است و برای جلوگیری از تغییر داده مرجع قابل ویرایش نیست.",
                )
                return
            fields = [
                ("plan_date", "تاریخ برنامه", "date", {}),
                ("quantity", f"مقدار برنامه ({activity['unit'] or ''})", "number", {"minimum": 0, "decimals": 2}),
            ]
            form = RecordDialog(
                "افزودن برنامه روزانه" if existing is None else "ویرایش برنامه روزانه",
                fields,
                existing,
                dialog,
            )
            if form.exec() != QDialog.Accepted:
                return
            values = form.values()
            if not values["plan_date"] or values["quantity"] <= 0:
                QMessageBox.warning(dialog, "ورودی ناقص", "تاریخ و مقدار برنامه باید وارد شوند و مقدار از صفر بیشتر باشد.")
                return
            try:
                plan_date = normalize_date(values["plan_date"])
            except ValueError as error:
                QMessageBox.warning(dialog, "تاریخ نامعتبر", str(error))
                return

            conn = connect()
            try:
                if existing is None:
                    duplicate = conn.execute(
                        "SELECT source FROM activity_daily_plan WHERE activity_id=? AND plan_date=?",
                        (activity["id"], plan_date),
                    ).fetchone()
                    if duplicate is not None:
                        message = (
                            "برای این تاریخ برنامه Excel وجود دارد؛ تاریخ دیگری انتخاب کنید."
                            if duplicate["source"] != "MANUAL" else
                            "برای این تاریخ برنامه دستی وجود دارد؛ آن را انتخاب و ویرایش کنید."
                        )
                        QMessageBox.warning(dialog, "تاریخ تکراری", message)
                        return
                    conn.execute(
                        """
                        INSERT INTO activity_daily_plan(activity_id,plan_date,quantity,source)
                        VALUES(?,?,?,'MANUAL')
                        """,
                        (activity["id"], plan_date, values["quantity"]),
                    )
                else:
                    conn.execute(
                        """
                        UPDATE activity_daily_plan SET plan_date=?,quantity=?
                        WHERE id=? AND activity_id=? AND source='MANUAL'
                        """,
                        (plan_date, values["quantity"], existing["id"], activity["id"]),
                    )
                conn.commit()
            except sqlite3.IntegrityError:
                conn.rollback()
                QMessageBox.warning(dialog, "تاریخ تکراری", "برای این فعالیت در این تاریخ برنامه‌ای ثبت شده است.")
                return
            finally:
                conn.close()
            load_plan()

        def edit_selected():
            existing = selected_plan()
            if existing is not None:
                save_plan(existing)

        def delete_selected():
            existing = selected_plan()
            if existing is None:
                return
            if existing["source"] != "MANUAL":
                QMessageBox.warning(
                    dialog, "برنامه مرجع Excel",
                    "ردیف Excel قابل حذف نیست. داده مرجع را از فایل منبع اصلاح کنید.",
                )
                return
            answer = QMessageBox.question(
                dialog, "تأیید حذف",
                f"برنامه {format_date(existing['plan_date'])} حذف شود؟",
                QMessageBox.Yes | QMessageBox.No, QMessageBox.No,
            )
            if answer != QMessageBox.Yes:
                return
            conn = connect()
            try:
                conn.execute(
                    "DELETE FROM activity_daily_plan WHERE id=? AND activity_id=? AND source='MANUAL'",
                    (existing["id"], activity["id"]),
                )
                conn.commit()
            finally:
                conn.close()
            load_plan()

        actions = QHBoxLayout()
        add_button = QPushButton("افزودن روز برنامه")
        add_button.clicked.connect(lambda: save_plan())
        edit_button = QPushButton("ویرایش ردیف دستی")
        edit_button.clicked.connect(edit_selected)
        delete_button = QPushButton("حذف ردیف دستی")
        delete_button.clicked.connect(delete_selected)
        close_button = QPushButton("بستن")
        close_button.clicked.connect(dialog.accept)
        for button in (add_button, edit_button, delete_button, close_button):
            actions.addWidget(button)
        root.addLayout(actions)
        load_plan()
        dialog.exec()
        self.refresh(recalculate_schedule=False)

    def manage_holidays(self):
        dialog = QDialog(self)
        dialog.setWindowTitle("مدیریت تعطیلات پروژه")
        dialog.setLayoutDirection(Qt.RightToLeft)
        dialog.resize(720, 460)
        root = QVBoxLayout(dialog)
        note = QLabel(
            "تاریخ را شمسی وارد کنید. فقط روزهای ثبت‌شده در این فهرست از زمان‌بندی، "
            "وقفه روابط، پیش‌بینی پایان و محاسبه برنامه روزانه کنار گذاشته می‌شوند. "
            "هیچ روز هفته‌ای به‌صورت خودکار تعطیل نیست. عملکرد واقعی ثبت‌شده حذف نمی‌شود."
        )
        note.setWordWrap(True)
        root.addWidget(note)
        table = QTableWidget()
        _configure_table(table, ["تاریخ تعطیلی", "شرح", "منبع"])
        root.addWidget(table)

        def load_holidays():
            conn = connect()
            try:
                rows = conn.execute(
                    "SELECT id, holiday_date, title, source FROM calendar_holiday "
                    "WHERE project_id=? ORDER BY holiday_date",
                    (self.project_id,),
                ).fetchall()
            finally:
                conn.close()
            table.setRowCount(len(rows))
            for row_index, row in enumerate(rows):
                date_item = QTableWidgetItem(format_date(row["holiday_date"]))
                date_item.setData(Qt.UserRole, row["id"])
                table.setItem(row_index, 0, date_item)
                table.setItem(row_index, 1, QTableWidgetItem(row["title"] or ""))
                table.setItem(row_index, 2, QTableWidgetItem(row["source"] or "MANUAL"))
            table.resizeColumnsToContents()

        def edit_holiday(existing=None):
            initial = dict(existing or {})
            fields = [
                ("holiday_date", "تاریخ تعطیلی", "date", {}),
                ("title", "شرح تعطیلی", "text", {}),
            ]
            record_dialog = RecordDialog(
                "ثبت تعطیلی" if existing is None else "ویرایش تعطیلی",
                fields, initial, dialog,
            )
            if record_dialog.exec() != QDialog.Accepted:
                return
            values = record_dialog.values()
            if not values["holiday_date"] or not values["title"]:
                QMessageBox.warning(dialog, "ورودی ناقص", "تاریخ و شرح تعطیلی الزامی است.")
                return
            try:
                holiday_date = normalize_date(values["holiday_date"])
                conn = connect()
                try:
                    if existing is None:
                        conn.execute(
                            "INSERT INTO calendar_holiday(project_id,holiday_date,title,source) "
                            "VALUES(?,?,?,'MANUAL')",
                            (self.project_id, holiday_date, values["title"]),
                        )
                    else:
                        conn.execute(
                            "UPDATE calendar_holiday SET holiday_date=?, title=?, source='MANUAL' "
                            "WHERE id=? AND project_id=?",
                            (holiday_date, values["title"], existing["id"], self.project_id),
                        )
                    conn.commit()
                finally:
                    conn.close()
            except (ValueError, sqlite3.Error) as error:
                QMessageBox.warning(
                    dialog, "ثبت تعطیلی ناموفق",
                    "تاریخ نامعتبر است یا برای این روز تعطیلی دیگری ثبت شده است.\n" + str(error),
                )
                return
            load_holidays()

        def selected_holiday():
            row_index = table.currentRow()
            if row_index < 0:
                return None
            item = table.item(row_index, 0)
            holiday_id = item.data(Qt.UserRole) if item is not None else None
            if holiday_id is None:
                return None
            conn = connect()
            try:
                row = conn.execute(
                    "SELECT id,holiday_date,title,source FROM calendar_holiday "
                    "WHERE id=? AND project_id=?",
                    (holiday_id, self.project_id),
                ).fetchone()
                return dict(row) if row is not None else None
            finally:
                conn.close()

        def edit_selected():
            record = selected_holiday()
            if record is None:
                QMessageBox.information(dialog, "انتخاب تعطیلی", "ابتدا یک تعطیلی را انتخاب کنید.")
                return
            edit_holiday(record)

        def delete_selected():
            record = selected_holiday()
            if record is None:
                QMessageBox.information(dialog, "انتخاب تعطیلی", "ابتدا یک تعطیلی را انتخاب کنید.")
                return
            answer = QMessageBox.question(dialog, "تأیید حذف", f"تعطیلی «{record['title']}» حذف شود؟")
            if answer != QMessageBox.Yes:
                return
            conn = connect()
            try:
                conn.execute(
                    "DELETE FROM calendar_holiday WHERE id=? AND project_id=?",
                    (record["id"], self.project_id),
                )
                conn.commit()
            finally:
                conn.close()
            load_holidays()

        actions = QHBoxLayout()
        add_button = QPushButton("ثبت تعطیلی")
        add_button.clicked.connect(lambda: edit_holiday())
        edit_button = QPushButton("ویرایش انتخاب‌شده")
        edit_button.clicked.connect(edit_selected)
        delete_button = QPushButton("حذف انتخاب‌شده")
        delete_button.clicked.connect(delete_selected)
        close_button = QPushButton("بستن")
        close_button.clicked.connect(dialog.accept)
        for button in (add_button, edit_button, delete_button, close_button):
            actions.addWidget(button)
        root.addLayout(actions)
        load_holidays()
        dialog.exec()

    def _populate_activity_filters(self, records):
        if not hasattr(self, "position_filter") or self._updating_filter_choices:
            return
        self._updating_filter_choices = True
        try:
            old_position = self.position_filter.currentData()
            old_activity = self.activity_filter.currentData()
            self.position_filter.blockSignals(True)
            self.activity_filter.blockSignals(True)
            self.position_filter.clear()
            self.position_filter.addItem("همه موقعیت‌ها", None)
            positions = sorted({str(row["position"]).strip() for row in records if row["position"]})
            for position in positions:
                self.position_filter.addItem(position, position)
            position_index = self.position_filter.findData(old_position)
            self.position_filter.setCurrentIndex(position_index if position_index >= 0 else 0)
            selected_position = self.position_filter.currentData()

            candidates = [
                row for row in records
                if selected_position is None or (row["position"] or "").strip() == selected_position
            ]
            self.activity_filter.clear()
            self.activity_filter.addItem("همه فعالیت‌ها", None)
            for row in candidates:
                prefix = f"{row['row_no']} - " if row["row_no"] is not None else f"ID {row['id']} - "
                location = " / ".join(part for part in [row["position"], row["zone"]] if part)
                suffix = f" ({location})" if location else ""
                self.activity_filter.addItem(f"{prefix}{row['title'] or 'فعالیت'}{suffix}", row["id"])
            activity_index = self.activity_filter.findData(old_activity)
            self.activity_filter.setCurrentIndex(activity_index if activity_index >= 0 else 0)
            self.position_filter.blockSignals(False)
            self.activity_filter.blockSignals(False)
        finally:
            self._updating_filter_choices = False

    def _dialog(self, title, initial=None):
        form = RecordDialog(title, self.fields, initial, self)
        conn = connect()
        try:
            suggestions = {
                "position": [
                    row[0] for row in conn.execute(
                        "SELECT DISTINCT position FROM activity "
                        "WHERE project_id=? AND COALESCE(position,'')<>'' ORDER BY position",
                        (self.project_id,),
                    ).fetchall()
                ],
                "zone": [
                    row[0] for row in conn.execute(
                        "SELECT DISTINCT zone FROM activity "
                        "WHERE project_id=? AND COALESCE(zone,'')<>'' ORDER BY zone",
                        (self.project_id,),
                    ).fetchall()
                ],
                "unit": [
                    row[0] for row in conn.execute(
                        "SELECT DISTINCT unit FROM activity "
                        "WHERE project_id=? AND COALESCE(unit,'')<>'' ORDER BY unit",
                        (self.project_id,),
                    ).fetchall()
                ],
            }
        finally:
            conn.close()

        for key, values in suggestions.items():
            widget = form.inputs.get(key, (None,))[0]
            if isinstance(widget, QLineEdit) and values:
                completer = QCompleter(values, widget)
                completer.setCaseSensitivity(Qt.CaseInsensitive)
                completer.setFilterMode(Qt.MatchContains)
                widget.setCompleter(completer)
                widget.setToolTip("برای جلوگیری از تفاوت نوشتاری، از پیشنهادهای ثبت‌شده استفاده کنید.")
        for key in ("start_date", "finish_date"):
            widget = form.inputs.get(key, (None,))[0]
            if isinstance(widget, QLineEdit):
                widget.setToolTip(
                    "تاریخ شمسی را به شکل 1405/07/17 وارد کنید؛ تاریخ‌ها هنگام ذخیره اعتبارسنجی می‌شوند."
                )

        if form.exec() != QDialog.Accepted:
            return None
        values = form.values()
        for key, label, kind, _options in self.fields:
            if kind == "text" and not values[key]:
                QMessageBox.warning(self, "ورودی ناقص", f"فیلد «{label}» الزامی است.")
                return None
        return values

    def prepare_values(self, values):
        for key in ("start_date", "finish_date"):
            values[key] = normalize_date(values[key]) if values.get(key) else None
        if float(values.get("quantity") or 0) <= 0:
            raise ValueError("حجم کل فعالیت باید بزرگ‌تر از صفر باشد.")
        start = values.get("start_date")
        finish = values.get("finish_date")
        if start and finish and finish < start:
            raise ValueError("تاریخ پایان نمی‌تواند قبل از تاریخ شروع باشد.")
        if start and finish:
            conn = connect()
            try:
                holidays = project_holidays(conn, self.project_id)
            finally:
                conn.close()
            values["duration_days"] = count_scheduled_days(start, finish, holidays)
        values["source"] = "MANUAL"
        return values

    def refresh(self, recalculate_schedule=True):
        conn = connect()
        try:
            schedule = calculate_schedule(
                conn, self.project_id, persist=recalculate_schedule
            )
            if recalculate_schedule and not schedule["cycle"]:
                conn.commit()
            forecast_by_id = {
                int(item["id"]): item for item in schedule.get("activities", [])
            } if not schedule.get("cycle") else {}
            base_records = conn.execute(
                self.query,
                (self.project_id, *self.query_params),
            ).fetchall()
            if hasattr(self, "position_filter"):
                self._populate_activity_filters(base_records)
                selected_position = self.position_filter.currentData()
                selected_activity = self.activity_filter.currentData()
                search_text = self.search_filter.text().strip().casefold()
                selected_status = self.status_filter.currentData() if hasattr(self, "status_filter") else "all"
                self.records = [
                    row for row in base_records
                    if (selected_position is None or (row["position"] or "").strip() == selected_position)
                    and (selected_activity is None or row["id"] == selected_activity)
                    and (
                        not search_text
                        or search_text in " ".join(
                            str(row[key] or "")
                            for key in ("position", "zone", "title")
                        ).casefold()
                    )
                    and (
                        selected_status == "all"
                        or (selected_status == "delayed" and int(forecast_by_id.get(int(row["id"]), {}).get("delay_days", row["delay_days"] or 0)) > 0)
                        or (selected_status == "overdue" and forecast_by_id.get(int(row["id"]), {}).get("forecast_status") == "NOT_STARTED_OVERDUE")
                        or (selected_status == "blocked" and forecast_by_id.get(int(row["id"]), {}).get("forecast_status") == "BLOCKED_BY_UNKNOWN_PREDECESSOR")
                        or (selected_status == "rescheduled" and forecast_by_id.get(int(row["id"]), {}).get("forecast_status") == "RESCHEDULED")
                        or (selected_status == "complete" and forecast_by_id.get(int(row["id"]), {}).get("forecast_status") == "COMPLETED")
                        or (selected_status == "not_started" and forecast_by_id.get(int(row["id"]), {}).get("forecast_status") in ("NOT_STARTED", "RESCHEDULED"))
                        or (selected_status == "active" and forecast_by_id.get(int(row["id"]), {}).get("forecast_status") == "IN_PROGRESS")
                    )
                ]
                sort_key = self.sort_filter.currentData() if hasattr(self, "sort_filter") else "row"
                if sort_key == "delay":
                    self.records.sort(key=lambda row: int(row["delay_days"] or 0), reverse=True)
                elif sort_key == "progress":
                    self.records.sort(key=lambda row: float(row["progress"] or 0), reverse=True)
                elif sort_key == "title":
                    self.records.sort(key=lambda row: str(row["title"] or "").casefold())
                elif sort_key == "finish":
                    self.records.sort(key=lambda row: str(row["finish_date"] or ""))
                else:
                    self.records.sort(key=lambda row: (row["row_no"] is None, row["row_no"] or 0, row["id"]))
            else:
                self.records = base_records
            if hasattr(self, "schedule_notice") and schedule is not None:
                if schedule["cycle"]:
                    self.schedule_notice.setText("خطا: وابستگی فعالیت‌ها چرخه دارد؛ تاریخ‌های پیش‌بینی به‌روزرسانی نشدند. فعالیت‌ها: " + "، ".join(schedule.get("cycle_titles", [])))
                else:
                    delayed = sum(1 for item in schedule["activities"] if item["delay_days"] > 0)
                    overdue = sum(1 for item in schedule["activities"] if item["forecast_status"] == "NOT_STARTED_OVERDUE")
                    blocked = sum(1 for item in schedule["activities"] if item["forecast_status"] == "BLOCKED_BY_UNKNOWN_PREDECESSOR")
                    rescheduled = sum(1 for item in schedule["activities"] if item["forecast_status"] == "RESCHEDULED")
                    self.schedule_notice.setText(
                        f"موتور زمان‌بندی: {schedule['updated']} فعالیت بررسی شد؛ "
                        f"{delayed} دارای تأخیر، {overdue} شروع‌نشده و عقب‌افتاده، "
                        f"{blocked} مسدود به علت پیش‌نیاز نامشخص و {rescheduled} زمان‌بندی مجددشده. "
                        "محاسبات بر مبنای روزهای برنامه‌ای هستند؛ تعطیلات ثبت‌شده از زمان‌بندی کنار گذاشته می‌شوند."
                    )

            self.table.setRowCount(len(self.records))
            for row_index, record in enumerate(self.records):
                control = activity_control(conn, record["id"])
                latest_actual = conn.execute(
                    "SELECT MAX(actual_date) FROM activity_daily_actual WHERE activity_id=?",
                    (record["id"],),
                ).fetchone()[0]
                latest_period = conn.execute(
                    "SELECT period FROM activity_period WHERE activity_id=? AND source='EXCEL' "
                    "AND COALESCE(actual_qty,0)>0 ORDER BY period DESC LIMIT 1",
                    (record["id"],),
                ).fetchone()
                latest_actual_display = format_date(latest_actual) if latest_actual else (
                    latest_period["period"] if latest_period else None
                )
                actual_cost_total = conn.execute(
                    """
                    SELECT COALESCE(SUM(amount),0) FROM actual_finance_entry
                    WHERE project_id=? AND activity_id=? AND entry_type='COST'
                    """,
                    (self.project_id, record["id"]),
                ).fetchone()[0]
                revenue_budget = conn.execute(
                    """
                    SELECT COALESCE(SUM(amount),0) FROM revenue_entry
                    WHERE project_id=? AND activity_id=?
                      AND source IN ('EXCEL_ACTIVITY','MANUAL')
                    """,
                    (self.project_id, record["id"]),
                ).fetchone()[0]
                daily_actual_total = conn.execute(
                    "SELECT COALESCE(SUM(quantity),0) FROM activity_daily_actual WHERE activity_id=?",
                    (record["id"],),
                ).fetchone()[0]
                activity_quantity = max(0.0, float(record["quantity"] or 0))
                unit_rate = float(revenue_budget or 0) / activity_quantity if activity_quantity else 0.0
                calculated_revenue_total = float(daily_actual_total or 0) * unit_rate
                forecast = forecast_by_id.get(int(record["id"]), {})
                status_labels = {
                    "COMPLETED": "تکمیل‌شده",
                    "IN_PROGRESS": "در حال اجرا",
                    "NOT_STARTED": "شروع‌نشده",
                    "NOT_STARTED_OVERDUE": "شروع‌نشده و عقب‌افتاده",
                    "BLOCKED_BY_UNKNOWN_PREDECESSOR": "مسدود؛ پایان پیش‌نیاز نامشخص",
                    "RESCHEDULED": "زمان‌بندی مجددشده",
                }
                display_values = [
                    record["row_no"],
                    record["position"],
                    record["zone"],
                    record["title"],
                    record["unit"],
                    f"{record['quantity'] or 0:,.2f}",
                    format_date(record["finish_date"]),
                    f"{control['planned_qty']:,.2f}",
                    f"{control['period_actual_qty']:,.2f}",
                    f"{control['variance_qty']:,.2f}",
                    f"{control['achievement_pct']:.1f}%",
                    f"{control['remaining_qty']:,.2f}",
                    f"{control['physical_progress_pct']:.1f}%",
                    format_date(record["forecast_finish"]),
                    status_labels.get(forecast.get("forecast_status"), "نامشخص"),
                    f"{forecast.get('overdue_days', 0)} روز",
                    f"{forecast.get('delay_days', record['delay_days'] or 0)} روز",
                    latest_actual_display or "—",
                    f"{float(actual_cost_total or 0):,.0f}",
                    f"{calculated_revenue_total:,.0f}",
                ]
                for column_index, value in enumerate(display_values):
                    item = QTableWidgetItem(str(value if value is not None else ""))
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                    if column_index == 0:
                        item.setData(Qt.UserRole, int(record["id"]))
                    self.table.setItem(row_index, column_index, item)
        finally:
            conn.close()
        self.table.resizeColumnsToContents()

    def manage_dependencies(self):
        activity = self._selected_record()
        if not activity:
            return

        dialog = QDialog(self)
        dialog.setWindowTitle(f"پیش‌نیازهای فعالیت: {activity['title'] or activity['id']}")
        dialog.setLayoutDirection(Qt.RightToLeft)
        dialog.resize(760, 520)
        root = QVBoxLayout(dialog)
        form = QFormLayout()
        predecessor = QComboBox()
        relation = QComboBox()
        relation.addItem("پایان به شروع (FS)", "finish_to_start")
        relation.addItem("شروع به شروع (SS)", "start_to_start")
        relation.addItem("پایان به پایان (FF)", "finish_to_finish")
        relation.addItem("شروع به پایان (SF)", "start_to_finish")
        lag = QSpinBox()
        lag.setRange(-365, 365)
        lag.setValue(0)
        form.addRow("فعالیت پیش‌نیاز", predecessor)
        form.addRow("نوع رابطه", relation)
        form.addRow("وقفه (روز برنامه‌ای)", lag)
        root.addLayout(form)

        dependency_table = QTableWidget()
        _configure_table(dependency_table, ["پیش‌نیاز", "نوع رابطه", "وقفه (روز)", "منبع"])
        root.addWidget(dependency_table)

        def load_dependencies():
            conn = connect()
            try:
                activities = conn.execute(
                    "SELECT id,row_no,title,zone FROM activity WHERE project_id=? AND id<>? ORDER BY row_no,id",
                    (self.project_id, activity["id"]),
                ).fetchall()
                current = conn.execute(
                    """
                    SELECT d.id,d.relation_type,d.lag_days,d.source,a.row_no,a.title,a.zone
                    FROM activity_dependency d
                    JOIN activity a ON a.id=d.predecessor_activity_id
                    WHERE d.project_id=? AND d.activity_id=?
                    ORDER BY a.row_no,a.id
                    """,
                    (self.project_id, activity["id"]),
                ).fetchall()
            finally:
                conn.close()
            predecessor.clear()
            for item in activities:
                prefix = f"{item['row_no']} - " if item["row_no"] is not None else ""
                suffix = f" ({item['zone']})" if item["zone"] else ""
                predecessor.addItem(f"{prefix}{item['title'] or 'فعالیت'}{suffix}", item["id"])
            dependency_table.setRowCount(len(current))
            relation_labels = {
                "finish_to_start": "FS",
                "start_to_start": "SS",
                "finish_to_finish": "FF",
                "start_to_finish": "SF",
            }
            for row_index, item in enumerate(current):
                cell = QTableWidgetItem(f"{item['row_no'] or ''} - {item['title'] or ''}")
                cell.setData(Qt.UserRole, item["id"])
                dependency_table.setItem(row_index, 0, cell)
                dependency_table.setItem(row_index, 1, QTableWidgetItem(relation_labels.get(item["relation_type"], item["relation_type"] or "")))
                dependency_table.setItem(row_index, 2, QTableWidgetItem(str(item["lag_days"] or 0)))
                dependency_table.setItem(row_index, 3, QTableWidgetItem(item["source"] or ""))
            dependency_table.resizeColumnsToContents()

        def add_dependency():
            predecessor_id = predecessor.currentData()
            if predecessor_id is None:
                QMessageBox.warning(dialog, "پیش‌نیاز", "ابتدا یک فعالیت پیش‌نیاز انتخاب کنید.")
                return
            conn = connect()
            try:
                conn.execute(
                    """
                    INSERT INTO activity_dependency(
                        project_id,activity_id,predecessor_activity_id,relation_type,lag_days,notes,source
                    ) VALUES(?,?,?,?,?,?, 'MANUAL')
                    ON CONFLICT(project_id,activity_id,predecessor_activity_id) DO UPDATE SET
                        relation_type=excluded.relation_type,
                        lag_days=excluded.lag_days,
                        notes=excluded.notes,
                        source='MANUAL'
                    """,
                    (
                        self.project_id, activity["id"], predecessor_id,
                        relation.currentData(), lag.value(),
                        "وابستگی تعریف‌شده توسط کاربر",
                    ),
                )
                conn.commit()
            except sqlite3.IntegrityError as error:
                conn.rollback()
                QMessageBox.warning(dialog, "وابستگی نامعتبر", str(error))
                return
            finally:
                conn.close()
            load_dependencies()

        def remove_dependency():
            row_index = dependency_table.currentRow()
            if row_index < 0:
                return
            item = dependency_table.item(row_index, 0)
            dependency_id = item.data(Qt.UserRole) if item else None
            if dependency_id is None:
                return
            confirm = QMessageBox.question(
                dialog, "حذف پیش‌نیاز", "وابستگی انتخاب‌شده حذف شود؟"
            )
            if confirm != QMessageBox.Yes:
                return
            conn = connect()
            try:
                conn.execute(
                    "DELETE FROM activity_dependency WHERE id=? AND project_id=? AND activity_id=?",
                    (dependency_id, self.project_id, activity["id"]),
                )
                conn.commit()
            finally:
                conn.close()
            load_dependencies()

        actions = QHBoxLayout()
        add_button = QPushButton("ثبت / به‌روزرسانی پیش‌نیاز")
        add_button.clicked.connect(add_dependency)
        remove_button = QPushButton("حذف پیش‌نیاز انتخاب‌شده")
        remove_button.clicked.connect(remove_dependency)
        close_button = QPushButton("بستن")
        close_button.clicked.connect(dialog.accept)
        actions.addWidget(add_button)
        actions.addWidget(remove_button)
        actions.addStretch()
        actions.addWidget(close_button)
        root.addLayout(actions)
        load_dependencies()
        dialog.exec()
        self.refresh()

    def _actual_rows(self, record):
        conn = connect()
        try:
            return conn.execute(
                """
                SELECT id, actual_date, quantity, notes
                FROM activity_daily_actual
                WHERE activity_id=? AND source='MANUAL'
                ORDER BY actual_date DESC, id DESC
                """,
                (record["id"],),
            ).fetchall()
        finally:
            conn.close()

    def _choose_actual(self, record, action):
        rows = self._actual_rows(record)
        if not rows:
            QMessageBox.information(self, "عملکرد روزانه", "برای این فعالیت عملکرد دستی ثبت نشده است.")
            return None
        labels = [
            f"{format_date(row['actual_date'])} | مقدار {float(row['quantity'] or 0):,.2f}"
            + (f" | {row['notes']}" if row["notes"] else "")
            for row in rows
        ]
        selected, accepted = QInputDialog.getItem(
            self, f"{action} عملکرد", "رکورد عملکرد موردنظر را انتخاب کنید:", labels, 0, False
        )
        if not accepted:
            return None
        return rows[labels.index(selected)]

    def _record_actual(self, record, existing_actual=None):
        fields = [
            ("actual_date", "تاریخ عملکرد", "date", {}),
            ("quantity", f"مقدار عملکرد ({record['unit'] or ''})", "number", {"minimum": 0, "decimals": 2}),
            ("notes", "توضیحات", "text", {}),
        ]
        initial = dict(existing_actual) if existing_actual is not None else {}
        dialog = RecordDialog(
            "ویرایش عملکرد روزانه" if existing_actual is not None else "ثبت عملکرد روزانه",
            fields,
            initial,
            self,
        )
        if dialog.exec() != QDialog.Accepted:
            return

        values = dialog.values()
        if not values["actual_date"] or values["quantity"] <= 0:
            QMessageBox.warning(self, "ورودی ناقص", "تاریخ و مقدار عملکرد الزامی است.")
            return
        try:
            actual_date = normalize_date(values["actual_date"])
        except ValueError as error:
            QMessageBox.warning(self, "تاریخ نامعتبر", str(error))
            return

        conn = connect()
        try:
            if existing_actual is not None:
                conn.execute(
                    """
                    UPDATE activity_daily_actual
                    SET actual_date=?, quantity=?, notes=?
                    WHERE id=? AND activity_id=? AND source='MANUAL'
                    """,
                    (
                        actual_date,
                        values["quantity"],
                        values["notes"],
                        existing_actual["id"],
                        record["id"],
                    ),
                )
            else:
                existing_for_date = conn.execute(
                    """
                    SELECT id, source FROM activity_daily_actual
                    WHERE activity_id=? AND actual_date=?
                    """,
                    (record["id"], actual_date),
                ).fetchone()
                if existing_for_date is not None:
                    conn.rollback()
                    title = "عملکرد دستی تکراری" if existing_for_date["source"] == "MANUAL" else "تاریخ متعلق به Excel"
                    message = (
                        "برای این فعالیت و تاریخ قبلاً عملکرد دستی ثبت شده است. برای اصلاح، رکورد را انتخاب و «ویرایش عملکرد روزانه» را بزن."
                        if existing_for_date["source"] == "MANUAL" else
                        "برای این تاریخ رکورد واردشده از Excel وجود دارد؛ برای جلوگیری از بازنویسی داده منبع، عملکرد دستی ثبت نشد."
                    )
                    QMessageBox.warning(self, title, message)
                    return
                conn.execute(
                    """
                    INSERT INTO activity_daily_actual(activity_id, actual_date, quantity, source, notes)
                    VALUES(?, ?, ?, 'MANUAL', ?)
                    """,
                    (record["id"], actual_date, values["quantity"], values["notes"]),
                )
            update_activity_rollup(conn, record["id"])
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            QMessageBox.warning(
                self,
                "تاریخ تکراری",
                "برای این فعالیت در این تاریخ عملکرد ثبت شده است. تاریخ دیگری انتخاب کنید یا همان رکورد را ویرایش کنید.",
            )
            return
        finally:
            conn.close()
        self.refresh()

    def record_actual_batch(self):
        """Enter multiple dated actual quantities for the selected activity atomically."""
        activity = self._selected_record()
        if activity is None:
            return

        dialog = QDialog(self)
        dialog.setWindowTitle(f"ثبت چندروزه عملکرد: {activity['title']}")
        dialog.setLayoutDirection(Qt.RightToLeft)
        dialog.resize(720, 440)
        root = QVBoxLayout(dialog)
        note = QLabel(
            f"برای فعالیت «{activity['title']}» مقادیر هر روز را وارد کنید. "
            f"واحد: {activity['unit'] or '—'}. ردیف‌های خالی نادیده گرفته می‌شوند. "
            "هر تاریخ برای هر فعالیت فقط یک رکورد دارد؛ در صورت وجود رکورد قبلی، کل ثبت انجام نمی‌شود."
        )
        note.setWordWrap(True)
        root.addWidget(note)

        table = QTableWidget(5, 3)
        _configure_table(table, ["تاریخ عملکرد (شمسی)", f"مقدار ({activity['unit'] or ''})", "توضیحات"])
        table.setEditTriggers(QAbstractItemView.AllEditTriggers)
        table.setSelectionBehavior(QAbstractItemView.SelectItems)
        table.horizontalHeader().setStretchLastSection(True)
        table.setColumnWidth(0, 170)
        table.setColumnWidth(1, 150)
        table.setItem(0, 0, QTableWidgetItem(format_date(date.today().isoformat())))
        for row in range(table.rowCount()):
            for column in range(table.columnCount()):
                if table.item(row, column) is None:
                    table.setItem(row, column, QTableWidgetItem(""))
        root.addWidget(table)

        row_actions = QHBoxLayout()
        add_row = QPushButton("افزودن ردیف")
        remove_row = QPushButton("حذف ردیف انتخاب‌شده")
        add_row.clicked.connect(lambda: table.insertRow(table.rowCount()))
        def remove_batch_row():
            row = table.currentRow()
            if row >= 0:
                table.removeRow(row)
            else:
                QMessageBox.information(dialog, "انتخاب ردیف", "ابتدا ردیف موردنظر را انتخاب کنید.")
        remove_row.clicked.connect(remove_batch_row)
        row_actions.addWidget(add_row)
        row_actions.addWidget(remove_row)
        row_actions.addStretch()
        root.addLayout(row_actions)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        root.addWidget(buttons)
        if dialog.exec() != QDialog.Accepted:
            return

        entries = []
        seen_dates = set()
        for row in range(table.rowCount()):
            date_item = table.item(row, 0)
            qty_item = table.item(row, 1)
            notes_item = table.item(row, 2)
            raw_date = date_item.text().strip() if date_item else ""
            raw_qty = qty_item.text().strip() if qty_item else ""
            notes = notes_item.text().strip() if notes_item else ""
            if not raw_date and not raw_qty and not notes:
                continue
            if not raw_date or not raw_qty:
                QMessageBox.warning(
                    self, "ردیف ناقص",
                    f"در ردیف {row + 1} تاریخ و مقدار هر دو الزامی هستند.",
                )
                return
            try:
                digit_map = str.maketrans("۰۱۲۳۴۵۶۷۸۹٠١٢٣٤٥٦٧٨٩", "01234567890123456789")
                normalized_quantity = raw_qty.translate(digit_map).replace(",", "").replace("٬", "")
                actual_date = normalize_date(raw_date)
                quantity = float(normalized_quantity)
            except (ValueError, TypeError):
                QMessageBox.warning(
                    self, "مقدار نامعتبر",
                    f"تاریخ یا مقدار ردیف {row + 1} معتبر نیست. تاریخ شمسی و مقدار عددی وارد کنید.",
                )
                return
            if quantity <= 0:
                QMessageBox.warning(self, "مقدار نامعتبر", f"مقدار ردیف {row + 1} باید بیشتر از صفر باشد.")
                return
            if actual_date in seen_dates:
                QMessageBox.warning(self, "تاریخ تکراری", f"تاریخ {format_date(actual_date)} دوبار در فرم وارد شده است.")
                return
            seen_dates.add(actual_date)
            entries.append((actual_date, quantity, notes))

        if not entries:
            QMessageBox.information(self, "بدون داده", "حداقل یک ردیف تاریخ و مقدار لازم است.")
            return

        conn = connect()
        try:
            existing = []
            for actual_date, _quantity, _notes in entries:
                duplicate = conn.execute(
                    "SELECT source FROM activity_daily_actual WHERE activity_id=? AND actual_date=?",
                    (activity["id"], actual_date),
                ).fetchone()
                if duplicate is not None:
                    source = "Excel" if duplicate["source"] != "MANUAL" else "دستی"
                    existing.append(f"{format_date(actual_date)} ({source})")
            if existing:
                QMessageBox.warning(
                    self, "تداخل تاریخ",
                    "برای تاریخ‌های زیر قبلاً عملکرد ثبت شده است؛ هیچ‌یک از ردیف‌ها ذخیره نشد:\n"
                    + "، ".join(existing),
                )
                return

            control = activity_control(conn, activity["id"])
            proposed_total = control["cumulative_actual_qty"] + sum(item[1] for item in entries)
            if proposed_total > float(activity["quantity"] or 0):
                answer = QMessageBox.question(
                    self,
                    "هشدار مقدار تجمعی",
                    f"عملکرد تجمعی پس از ثبت {proposed_total:,.2f} از حجم کل "
                    f"{float(activity['quantity'] or 0):,.2f} بیشتر می‌شود. ثبت اضافه‌کار تأیید شود؟",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    return

            for actual_date, quantity, notes in entries:
                conn.execute(
                    """
                    INSERT INTO activity_daily_actual(
                        activity_id,actual_date,quantity,source,notes
                    ) VALUES(?,?,?,'MANUAL',?)
                    """,
                    (activity["id"], actual_date, quantity, notes),
                )
            update_activity_rollup(conn, activity["id"])
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            QMessageBox.warning(
                self, "ثبت ناموفق",
                "به دلیل تداخل یا محدودیت داده، هیچ‌یک از ردیف‌ها ذخیره نشد.",
            )
            return
        finally:
            conn.close()

        self.refresh()
        QMessageBox.information(
            self, "ثبت عملکرد انجام شد",
            f"{len(entries)} رکورد برای «{activity['title']}» با موفقیت ثبت شد.",
        )

    def record_actual_quick(self):
        """Guided daily actual entry: choose the activity inside the form."""
        conn = connect()
        try:
            activities = conn.execute(
                """
                SELECT id,row_no,title,position,zone,unit,quantity,remaining_qty,
                       baseline_actual_qty
                FROM activity
                WHERE project_id=?
                ORDER BY row_no, position, zone, title, id
                """,
                (self.project_id,),
            ).fetchall()
            choices = []
            for item in activities:
                row_label = f"{item['row_no']} - " if item["row_no"] is not None else ""
                location = " / ".join(
                    part for part in (item["position"], item["zone"]) if part
                )
                suffix = f" | {location}" if location else ""
                choices.append((
                    int(item["id"]),
                    f"{row_label}{item['title'] or 'فعالیت بدون عنوان'}{suffix} "
                    f"[{item['unit'] or 'بدون واحد'}]",
                ))
        finally:
            conn.close()

        if not choices:
            QMessageBox.information(
                self, "ثبت عملکرد", "برای این پروژه هنوز فعالیتی تعریف نشده است."
            )
            return

        fields = [
            ("activity_id", "فعالیت", "activity", {"choices": choices}),
            ("actual_date", "تاریخ عملکرد", "date", {
                "default": format_date(date.today().isoformat())
            }),
            ("quantity", "مقدار عملکرد", "number", {
                "minimum": 0.01, "decimals": 2
            }),
            ("notes", "توضیحات / محل دقیق اجرا", "text", {}),
        ]
        dialog = RecordDialog("ثبت سریع عملکرد روزانه", fields, parent=self)
        dialog.resize(560, 260)
        if dialog.exec() != QDialog.Accepted:
            return
        values = dialog.values()
        if values["activity_id"] is None or not values["actual_date"]:
            QMessageBox.warning(
                self, "ورودی ناقص", "انتخاب فعالیت و ثبت تاریخ عملکرد الزامی است."
            )
            return
        try:
            actual_date = normalize_date(values["actual_date"])
        except ValueError as error:
            QMessageBox.warning(self, "تاریخ نامعتبر", str(error))
            return

        conn = connect()
        try:
            activity = conn.execute(
                """
                SELECT id,title,unit,quantity FROM activity
                WHERE id=? AND project_id=?
                """,
                (values["activity_id"], self.project_id),
            ).fetchone()
            if activity is None:
                QMessageBox.warning(self, "فعالیت نامعتبر", "فعالیت انتخاب‌شده دیگر در پروژه موجود نیست.")
                return
            duplicate = conn.execute(
                """
                SELECT source FROM activity_daily_actual
                WHERE activity_id=? AND actual_date=?
                """,
                (activity["id"], actual_date),
            ).fetchone()
            if duplicate is not None:
                source_label = "Excel" if duplicate["source"] != "MANUAL" else "دستی"
                QMessageBox.warning(
                    self,
                    "رکورد تکراری",
                    f"برای این فعالیت در تاریخ انتخاب‌شده عملکرد {source_label} وجود دارد. "
                    "برای اصلاح، از «ویرایش عملکرد روزانه» استفاده کنید.",
                )
                return
            control = activity_control(conn, activity["id"])
            proposed_total = control["cumulative_actual_qty"] + values["quantity"]
            if proposed_total > float(activity["quantity"] or 0):
                answer = QMessageBox.question(
                    self,
                    "هشدار مقدار عملکرد",
                    f"با این ثبت، عملکرد تجمعی از حجم کل فعالیت بیشتر می‌شود.\n"
                    f"حجم کل: {float(activity['quantity'] or 0):,.2f} {activity['unit'] or ''}\n"
                    f"عملکرد تجمعی پس از ثبت: {proposed_total:,.2f}\n"
                    "آیا با وجود اضافه‌کار/مقدار مازاد، ثبت ادامه یابد؟",
                    QMessageBox.Yes | QMessageBox.No,
                    QMessageBox.No,
                )
                if answer != QMessageBox.Yes:
                    return
            conn.execute(
                """
                INSERT INTO activity_daily_actual(
                    activity_id,actual_date,quantity,source,notes
                ) VALUES(?,?,?,'MANUAL',?)
                """,
                (activity["id"], actual_date, values["quantity"], values["notes"]),
            )
            update_activity_rollup(conn, activity["id"])
            conn.commit()
        except sqlite3.IntegrityError:
            conn.rollback()
            QMessageBox.warning(
                self, "ثبت ناموفق",
                "برای این فعالیت در این تاریخ رکورد دیگری ثبت شده است.",
            )
            return
        finally:
            conn.close()

        self.refresh()
        QMessageBox.information(
            self,
            "عملکرد ثبت شد",
            f"{activity['title']} | {format_date(actual_date)} | "
            f"{values['quantity']:,.2f} {activity['unit'] or ''}",
        )

    def add_record(self):
        if self.progress_only:
            record = self._selected_record()
            if record:
                self._record_actual(record)
            return
        values = self._dialog("افزودن فعالیت")
        if values is not None:
            values["remaining_qty"] = values["quantity"]
            values["plan_remaining_qty"] = values["quantity"]
            self._save_values(values)

    def edit_record(self):
        if self.progress_only:
            record = self._selected_record()
            if record:
                actual = self._choose_actual(record, "ویرایش")
                if actual:
                    self._record_actual(record, actual)
            return
        super().edit_record()

    def delete_record(self):
        if not self.progress_only:
            super().delete_record()
            return
        record = self._selected_record()
        if not record:
            return
        actual = self._choose_actual(record, "حذف")
        if not actual:
            return
        confirm = QMessageBox.question(
            self,
            "تأیید حذف",
            f"عملکرد {format_date(actual['actual_date'])} با مقدار {float(actual['quantity'] or 0):,.2f} حذف شود؟",
        )
        if confirm != QMessageBox.Yes:
            return
        conn = connect()
        try:
            conn.execute(
                "DELETE FROM activity_daily_actual WHERE id=? AND activity_id=? AND source='MANUAL'",
                (actual["id"], record["id"]),
            )
            update_activity_rollup(conn, record["id"])
            conn.commit()
        finally:
            conn.close()
        self.refresh()



RESOURCE_FIELDS = [
    (
        "category",
        "دسته",
        "choice",
        {"choices": ["ماشین‌آلات", "نیروی انسانی", "مصالح"]},
    ),
    ("title", "عنوان منبع", "text", {}),
    ("required", "موردنیاز", "number", {"minimum": 0, "decimals": 2}),
    ("available", "موجود", "number", {"minimum": 0, "decimals": 2}),
    ("unit", "واحد", "text", {}),
]


class ResourcePage(RecordPage):
    def __init__(self, title, category, project_id=None):
        self.category = category
        query = """
            SELECT resource.*,
                   COALESCE((
                       SELECT GROUP_CONCAT(
                           resource_period.period || ': نیاز ' ||
                           printf('%.2f', resource_period.required_qty) ||
                           ' | موجودی اول دوره ' ||
                           CASE WHEN resource_period.opening_stock IS NULL
                                THEN 'نامشخص'
                                ELSE printf('%.2f', resource_period.opening_stock) END ||
                           ' | خرید ' ||
                           CASE WHEN resource_period.purchase_qty IS NULL
                                THEN 'نامشخص'
                                ELSE printf('%.2f', resource_period.purchase_qty) END ||
                           ' | موجود/تأمین ' ||
                           CASE WHEN resource_period.available_qty IS NULL
                                THEN 'نامشخص'
                                ELSE printf('%.2f', resource_period.available_qty) END ||
                           ' | بهای واحد ' ||
                           CASE WHEN resource_period.unit_price IS NULL
                                THEN 'نامشخص'
                                ELSE printf('%.0f', resource_period.unit_price) END,
                           ' || '
                       )
                       FROM resource_period
                       WHERE resource_period.resource_id=resource.id
                         AND resource_period.source='EXCEL'
                   ), '') AS period_summary,
                    COALESCE((
                        SELECT GROUP_CONCAT(
                            resource_period.period || ': کمبود ' ||
                            CASE
                                WHEN resource_period.available_qty IS NOT NULL THEN
                                    printf('%.2f', MAX(0, resource_period.required_qty - resource_period.available_qty))
                                WHEN resource_period.opening_stock IS NOT NULL
                                     AND resource_period.purchase_qty IS NOT NULL THEN
                                    printf('%.2f', MAX(0, resource_period.required_qty - resource_period.opening_stock - resource_period.purchase_qty))
                                WHEN resource.available IS NOT NULL THEN
                                    printf('%.2f', MAX(0, resource_period.required_qty - resource.available))
                                ELSE 'نامشخص'
                            END,
                            ' || '
                        )
                        FROM resource_period
                        WHERE resource_period.resource_id=resource.id
                          AND resource_period.source IN ('EXCEL','MANUAL')
                    ), '') AS shortage_summary
            FROM resource WHERE resource.project_id=?
        """
        if category:
            query += " AND resource.category=?"
        query += " ORDER BY resource.category, resource.title"
        super().__init__(
            title,
            query,
            [
                ("category", "دسته", None),
                ("title", "عنوان", None),
                ("required", "موردنیاز", lambda value, _record: f"{value:,.2f}" if value is not None else "نامشخص"),
                ("available", "موجود", lambda value, _record: f"{value:,.2f}" if value is not None else "نامشخص"),
                ("unit", "واحد", None),
                ("supply_type", "نوع تأمین", None),
                ("unit_price", "بهای واحد (ریال)", lambda value, _record: f"{value:,.0f}" if value is not None else "نامشخص"),
                ("period_summary", "نیاز دوره‌ای", None),
                ("shortage_summary", "کمبود دوره‌ای", None),
            ],
            RESOURCE_FIELDS,
            "resource",
            project_id=project_id,
            query_params=(category,) if category else (),
        )
        help_text = {
            "ماشین‌آلات": (
                "کار این صفحه: فهرست ماشین‌آلات، ظرفیت/موجودی کلی و اطلاعات تأمین را ثبت یا اصلاح کن. "
                "برای اینکه بدانی هر فعالیت به چه ماشین‌آلاتی نیاز دارد، به «۴ | برآورد هزینه و نیاز هر فعالیت» برو. "
                "این صفحه برنامه استقرار روزانه یا تداخل زمانی ماشین‌آلات را به‌طور کامل مدیریت نمی‌کند."
            ),
            "نیروی انسانی": (
                "کار این صفحه: گروه‌ها/منابع نیروی انسانی و ظرفیت کلی آن‌ها را ثبت یا اصلاح کن. "
                "ضریب نیروی لازم برای اجرای هر فعالیت را در «۴ | برآورد هزینه و نیاز هر فعالیت» تعریف کن. "
                "این صفحه جای ثبت کارکرد روزانه نفرات یا حضور و غیاب نیست."
            ),
            "مصالح": (
                "کار این صفحه: موجودی، واحد، بهای واحد و اطلاعات تأمین مصالح را کنترل کن. "
                "مصرف موردنیاز هر فعالیت را در «۴ | برآورد هزینه و نیاز هر فعالیت» تعریف کن. "
                "کمبود فقط وقتی قابل اتکاست که مقدار موجودی و تأمین دوره‌ای به‌روز باشد."
            ),
        }
        help_notice = QLabel(help_text.get(category, "اطلاعات کلی منابع و تأمین را در این صفحه مدیریت کن."))
        help_notice.setWordWrap(True)
        help_notice.setStyleSheet(
            "background:#EEF4F8;color:#29445A;border:1px solid #D5E2EA;border-radius:6px;padding:8px 10px;"
        )
        self.layout().insertWidget(1, help_notice)

    def _dialog(self, title, initial=None):
        initial = dict(initial or {})
        if self.category:
            initial["category"] = self.category
        return super()._dialog(title, initial)

    def prepare_values(self, values):
        values["source"] = "MANUAL"
        return values


RISK_FIELDS = [
    ("category", "دسته", "text", {}),
    ("title", "شرح ریسک", "text", {}),
    ("consequence", "پیامد", "text", {}),
    ("existing_controls", "کنترل‌های موجود", "text", {}),
    ("probability", "احتمال (۱ تا ۵)", "integer", {"minimum": 1, "maximum": 5}),
    ("impact", "اثر (۱ تا ۵)", "integer", {"minimum": 1, "maximum": 5}),
    ("control", "ضریب کنترل (۱ تا ۵)", "integer", {"minimum": 1, "maximum": 5}),
    ("action", "اقدام اصلاحی پیشنهادی", "text", {}),
]


RISK_ACTION_STATUSES = ["باز", "در حال انجام", "انجام‌شده", "متوقف"]

RISK_ACTION_FIELDS = [
    ("title", "شرح اقدام *", "text", {}),
    ("responsible", "مسئول اقدام *", "text", {}),
    ("due_date", "مهلت انجام *", "date", {"hint": "تاریخ شمسی؛ نمونه: 1405/07/17"}),
    ("status", "وضعیت", "choice", {"choices": RISK_ACTION_STATUSES, "default": "باز"}),
    ("completion_date", "تاریخ تکمیل", "date", {"hint": "فقط برای اقدام انجام‌شده وارد شود."}),
    ("followup_note", "شرح پیگیری / نتیجه", "multiline", {}),
]


class RiskPage(RecordPage):
    def __init__(self, project_id=None):
        super().__init__(
            "ریسک و اقدامات اصلاحی",
            "SELECT * FROM risk WHERE project_id=? ORDER BY score DESC, id",
            [
                ("category", "دسته", None),
                ("title", "شرح ریسک", None),
                ("consequence", "پیامد", None),
                ("existing_controls", "کنترل‌های موجود", None),
                ("probability", "احتمال", None),
                ("impact", "اثر", None),
                ("control", "کنترل", None),
                ("score", "امتیاز", None),
                ("action", "اقدام پیشنهادی", None),
            ],
            RISK_FIELDS,
            "risk",
            project_id=project_id,
        )
        help_notice = QLabel(
            "برای هر ریسک، احتمال و اثر را ارزیابی کن و سپس یک یا چند اقدام اصلاحی مستقل بساز. "
            "هر اقدام باید مسئول، مهلت و وضعیت مشخص داشته باشد؛ اقدام معوق تا زمان تکمیل، باز می‌ماند."
        )
        help_notice.setWordWrap(True)
        help_notice.setStyleSheet(
            "background:#EEF4F8;color:#29445A;border:1px solid #D5E2EA;border-radius:6px;padding:8px 10px;"
        )
        self.layout().insertWidget(1, help_notice)

        self.action_heading = QLabel("اقدامات اصلاحی ریسک انتخاب‌شده")
        self.action_heading.setStyleSheet(f"font-size:16px;font-weight:700;color:{TEXT};")
        self.layout().addWidget(self.action_heading)
        self.action_summary = QLabel("برای نمایش اقدامات، یک ریسک را انتخاب کن.")
        self.action_summary.setWordWrap(True)
        self.action_summary.setStyleSheet(f"color:{MUTED};")
        self.layout().addWidget(self.action_summary)

        action_buttons = QHBoxLayout()
        self.add_action_button = QPushButton("ثبت اقدام اصلاحی")
        self.edit_action_button = QPushButton("ویرایش اقدام")
        self.delete_action_button = QPushButton("حذف اقدام")
        self.refresh_actions_button = QPushButton("بروزرسانی اقدامات")
        for button in (
            self.add_action_button,
            self.edit_action_button,
            self.delete_action_button,
            self.refresh_actions_button,
        ):
            action_buttons.addWidget(button)
        action_buttons.addStretch()
        self.layout().addLayout(action_buttons)

        self.action_table = QTableWidget()
        _configure_table(
            self.action_table,
            ["شرح اقدام", "مسئول", "مهلت", "وضعیت", "تاریخ تکمیل", "آخرین پیگیری"],
        )
        self.action_table.setMinimumHeight(190)
        self.layout().addWidget(self.action_table, 1)

        self.risk_action_records = []
        self._dashboard_selected_risk_id = None
        self._dashboard_selected_action_id = None
        self.table.currentCellChanged.connect(self._on_risk_current_cell_changed)
        self.add_action_button.clicked.connect(self.add_corrective_action)
        self.edit_action_button.clicked.connect(self.edit_corrective_action)
        self.delete_action_button.clicked.connect(self.delete_corrective_action)
        self.refresh_actions_button.clicked.connect(self.refresh_risk_actions)

        if self.records:
            self.table.setCurrentCell(0, 0)
        self.refresh_risk_actions()

    def prepare_values(self, values):
        values["score"] = values["probability"] * values["impact"] * values["control"]
        values["source"] = "MANUAL"
        return values

    def records_changed(self):
        self.refresh_risk_actions()

    def _on_risk_current_cell_changed(self, current_row, *_args):
        if 0 <= current_row < len(self.records):
            selected_risk_id = int(self.records[current_row]["id"])
            if self._dashboard_selected_risk_id != selected_risk_id:
                self._dashboard_selected_action_id = None
            self._dashboard_selected_risk_id = selected_risk_id
        else:
            self._dashboard_selected_risk_id = None
            self._dashboard_selected_action_id = None
        self.refresh_risk_actions()

    def _selected_risk_id(self):
        # The stored context is updated by the table's selection-change handler.
        # It must take precedence because a hidden table can retain a stale
        # currentRow while a dashboard shortcut selects another risk.
        if self._dashboard_selected_risk_id is not None:
            return int(self._dashboard_selected_risk_id)
        row = self.table.currentRow()
        if 0 <= row < len(self.records):
            return int(self.records[row]["id"])
        return None

    def _selected_action(self):
        row = self.action_table.currentRow()
        if 0 <= row < len(self.risk_action_records):
            return self.risk_action_records[row]
        if self._dashboard_selected_action_id is not None:
            return next(
                (
                    record
                    for record in self.risk_action_records
                    if int(record["id"]) == int(self._dashboard_selected_action_id)
                ),
                None,
            )
        QMessageBox.information(
            self, "انتخاب اقدام", "ابتدا یک اقدام اصلاحی را از فهرست انتخاب کن."
        )
        return None

    def open_corrective_action(self, risk_id, action_id):
        """Select a risk and its corrective action from a dashboard shortcut."""
        self.refresh()
        risk_row = next(
            (
                index
                for index, record in enumerate(self.records)
                if int(record["id"]) == int(risk_id)
            ),
            None,
        )
        if risk_row is None:
            raise RuntimeError(
                f"Dashboard selection: risk {risk_id} not found in project "
                f"{self.project_id}; loaded={[int(row['id']) for row in self.records]}"
            )

        conn = connect()
        try:
            target_action = conn.execute(
                """
                SELECT id FROM risk_action
                WHERE id=? AND project_id=? AND risk_id=?
                """,
                (int(action_id), self.project_id, int(risk_id)),
            ).fetchone()
        finally:
            conn.close()
        if target_action is None:
            raise RuntimeError(
                f"Dashboard selection: action {action_id} does not belong to "
                f"risk {risk_id} in project {self.project_id}"
            )

        # Select the parent risk first. Changing its current row refreshes the
        # child action table, so this must happen before resolving the action row.
        risk_item = self.table.item(risk_row, 0)
        if risk_item is None:
            raise RuntimeError(
                f"Dashboard selection: risk row {risk_row} has no visible item"
            )
        self.table.setCurrentItem(risk_item)
        self.table.selectRow(risk_row)

        # Keep the dashboard target explicit as well, including while the page
        # is hidden and the table's selection signal may not have been delivered.
        self._dashboard_selected_risk_id = int(risk_id)
        self._dashboard_selected_action_id = int(action_id)
        self.refresh_risk_actions()

        action_row = next(
            (
                row
                for row, record in enumerate(self.risk_action_records)
                if int(record["id"]) == int(action_id)
            ),
            None,
        )
        if action_row is None:
            raise RuntimeError(
                "Dashboard selection: action validated in database but missing "
                f"from loaded action records; risk={self._selected_risk_id()}, "
                f"actions={[int(row['id']) for row in self.risk_action_records]}"
            )

        action_item = self.action_table.item(action_row, 0)
        if action_item is None:
            raise RuntimeError(
                f"Dashboard selection: action row {action_row} has no visible item"
            )
        # Set the current index through Qt's selection model explicitly.
        # This also works when the page/table is still hidden during dashboard
        # navigation; setCurrentItem alone can leave currentRow() at -1.
        current_index = self.action_table.model().index(action_row, 0)
        self.action_table.selectionModel().setCurrentIndex(
            current_index,
            QItemSelectionModel.ClearAndSelect | QItemSelectionModel.Rows,
        )
        self.action_table.scrollToItem(action_item)
        if self.action_table.currentRow() != action_row:
            raise RuntimeError(
                "Dashboard selection: Qt did not activate the requested action row; "
                f"expected={action_row}, current={self.action_table.currentRow()}"
            )
        return True

    def _action_dialog(self, title, initial=None):
        dialog = RecordDialog(title, RISK_ACTION_FIELDS, initial, self)
        if dialog.exec() != QDialog.Accepted:
            return None
        try:
            values = dialog.values()
            for key, label in (
                ("title", "شرح اقدام"),
                ("responsible", "مسئول اقدام"),
                ("due_date", "مهلت انجام"),
            ):
                if not values.get(key):
                    raise ValueError(f"فیلد «{label}» الزامی است.")
            values["due_date"] = normalize_date(values["due_date"])
            if values.get("completion_date"):
                values["completion_date"] = normalize_date(values["completion_date"])
            if values["status"] == "انجام‌شده":
                values["completion_date"] = (
                    values.get("completion_date") or date.today().isoformat()
                )
            else:
                values["completion_date"] = None
        except ValueError as error:
            QMessageBox.warning(self, "ورودی نامعتبر", str(error))
            return None
        return values

    def refresh_risk_actions(self):
        risk_id = self._selected_risk_id()
        self.risk_action_records = []
        self.action_table.setRowCount(0)
        if risk_id is None:
            self.action_summary.setText("برای نمایش اقدامات، یک ریسک را انتخاب کن.")
            for button in (
                self.add_action_button,
                self.edit_action_button,
                self.delete_action_button,
            ):
                button.setEnabled(False)
            return

        conn = connect()
        try:
            self.risk_action_records = conn.execute(
                """
                SELECT * FROM risk_action
                WHERE project_id=? AND risk_id=?
                ORDER BY CASE WHEN status='انجام‌شده' THEN 1 ELSE 0 END,
                         due_date, id
                """,
                (self.project_id, risk_id),
            ).fetchall()
        finally:
            conn.close()

        today = date.today().isoformat()
        overdue_count = sum(
            1
            for action in self.risk_action_records
            if action["status"] != "انجام‌شده"
            and action["due_date"]
            and action["due_date"] < today
        )
        completed_count = sum(
            1 for action in self.risk_action_records
            if action["status"] == "انجام‌شده"
        )
        open_count = len(self.risk_action_records) - completed_count
        self.action_summary.setText(
            f"کل اقدامات: {len(self.risk_action_records)}  |  باز / در جریان: {open_count}  |  "
            f"معوق: {overdue_count}  |  تکمیل‌شده: {completed_count}"
        )

        self.action_table.setRowCount(len(self.risk_action_records))
        for row_index, action in enumerate(self.risk_action_records):
            status = str(action["status"] or "باز")
            is_overdue = (
                status != "انجام‌شده"
                and bool(action["due_date"])
                and action["due_date"] < today
            )
            display_status = f"{status} — معوق" if is_overdue else status
            values = [
                action["title"],
                action["responsible"],
                format_date(action["due_date"]),
                display_status,
                format_date(action["completion_date"]),
                action["followup_note"],
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value or ""))
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if column == 0:
                    item.setData(Qt.UserRole, int(action["id"]))
                self.action_table.setItem(row_index, column, item)

        has_actions = bool(self.risk_action_records)
        self.add_action_button.setEnabled(True)
        self.edit_action_button.setEnabled(has_actions)
        self.delete_action_button.setEnabled(has_actions)

    def add_corrective_action(self):
        risk_id = self._selected_risk_id()
        if risk_id is None:
            QMessageBox.information(self, "انتخاب ریسک", "ابتدا یک ریسک را انتخاب کن.")
            return
        values = self._action_dialog("ثبت اقدام اصلاحی")
        if values is None:
            return
        conn = connect()
        try:
            conn.execute(
                """
                INSERT INTO risk_action(
                    project_id,risk_id,title,responsible,due_date,status,
                    completion_date,followup_note,source
                ) VALUES(?,?,?,?,?,?,?,?, 'MANUAL')
                """,
                (
                    self.project_id,
                    risk_id,
                    values["title"],
                    values["responsible"],
                    values["due_date"],
                    values["status"],
                    values["completion_date"],
                    values["followup_note"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh_risk_actions()

    def edit_corrective_action(self):
        action = self._selected_action()
        if action is None:
            return
        values = self._action_dialog("ویرایش اقدام اصلاحی", dict(action))
        if values is None:
            return
        conn = connect()
        try:
            conn.execute(
                """
                UPDATE risk_action
                SET title=?,responsible=?,due_date=?,status=?,completion_date=?,
                    followup_note=?,updated_at=CURRENT_TIMESTAMP
                WHERE id=? AND risk_id=? AND project_id=?
                """,
                (
                    values["title"],
                    values["responsible"],
                    values["due_date"],
                    values["status"],
                    values["completion_date"],
                    values["followup_note"],
                    action["id"],
                    action["risk_id"],
                    self.project_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh_risk_actions()

    def delete_corrective_action(self):
        action = self._selected_action()
        if action is None:
            return
        answer = QMessageBox.question(
            self,
            "تأیید حذف",
            "این اقدام اصلاحی حذف شود؟",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return
        conn = connect()
        try:
            conn.execute(
                "DELETE FROM risk_action WHERE id=? AND risk_id=? AND project_id=?",
                (action["id"], action["risk_id"], self.project_id),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh_risk_actions()



class ActivityCostResourcePage(QWidget):
    """Activity-unit cost build-up and resource capacity planning."""

    COST_CATEGORIES = ["مصالح", "ماشین‌آلات", "نیروی انسانی", "پیمانکار", "حمل", "سایر"]

    def __init__(self, project_id=None):
        super().__init__()
        self.project_id = _resolve_project_id(project_id)
        self.setLayoutDirection(Qt.RightToLeft)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        root = QVBoxLayout(content)
        root.setContentsMargins(16, 12, 16, 16)
        root.setSpacing(8)
        outer.addWidget(scroll)
        scroll.setWidget(content)

        title = QLabel("برآورد هزینه و منابع فعالیت")
        title.setStyleSheet(f"font-size:21px;font-weight:700;color:{TEXT};")
        root.addWidget(title)
        note = QLabel("برآورد پیش از اجرا: هزینه پایه و ضریب نیاز هر فعالیت را اینجا تعریف کنید؛ موجودی و ظرفیت کلی در منوهای منابع ثبت می‌شود.")
        note.setWordWrap(True)
        note.setStyleSheet(f"color:{MUTED};")
        root.addWidget(note)

        selector_row = QHBoxLayout()
        selector_row.addWidget(QLabel("فعالیت:"))
        self.activity_selector = QComboBox()
        self.activity_selector.setMinimumWidth(430)
        self.activity_selector.setEditable(True)
        self.activity_selector.setInsertPolicy(QComboBox.NoInsert)
        self.activity_selector.completer().setFilterMode(Qt.MatchContains)
        self.activity_selector.completer().setCaseSensitivity(Qt.CaseInsensitive)
        selector_row.addWidget(self.activity_selector, 1)
        self.activity_info = QLabel()
        self.activity_info.setWordWrap(True)
        selector_row.addWidget(self.activity_info, 1)
        root.addLayout(selector_row)

        cost_title = QLabel("ریز هزینه پایه به ازای واحد فعالیت")
        cost_title.setStyleSheet(f"font-size:16px;font-weight:600;color:{TEXT};")
        root.addWidget(cost_title)
        self.cost_table = QTableWidget()
        _configure_table(
            self.cost_table,
            ["دسته", "شرح هزینه", "واحد هزینه", "ضریب به ازای یک واحد فعالیت", "بهای واحد (ریال)", "هزینه به ازای واحد فعالیت", "برآورد کل فعالیت (ریال)"],
        )
        self.cost_table.setMinimumHeight(170)
        root.addWidget(self.cost_table, 2)
        cost_actions = QHBoxLayout()
        self.add_cost_button = QPushButton("افزودن ردیف هزینه")
        self.edit_cost_button = QPushButton("ویرایش ردیف هزینه")
        self.delete_cost_button = QPushButton("حذف ردیف هزینه")
        for button in (self.add_cost_button, self.edit_cost_button, self.delete_cost_button):
            cost_actions.addWidget(button)
        cost_actions.addStretch()
        root.addLayout(cost_actions)
        self.add_cost_button.clicked.connect(self.add_cost_item)
        self.edit_cost_button.clicked.connect(self.edit_cost_item)
        self.delete_cost_button.clicked.connect(self.delete_cost_item)

        resource_title = QLabel("نیاز منابع بر اساس مقدار برنامه فعالیت")
        resource_title.setStyleSheet(f"font-size:16px;font-weight:600;color:{TEXT};")
        root.addWidget(resource_title)
        self.resource_category = QComboBox()
        self.resource_category.addItem("همه منابع", "ALL")
        self.resource_category.addItem("ماشین‌آلات", "ماشین‌آلات")
        self.resource_category.addItem("نیروی انسانی", "نیروی انسانی")
        self.resource_category.addItem("مصالح", "مصالح")
        self.resource_category.addItem("سایر منابع", "OTHER")
        category_row = QHBoxLayout()
        category_row.addWidget(QLabel("نمایش دسته:"))
        category_row.addWidget(self.resource_category)
        category_row.addStretch()
        root.addLayout(category_row)
        self.resource_tabs = QTabWidget()
        self.resource_tabs.setDocumentMode(True)
        self.resource_table = QTableWidget()
        _configure_table(
            self.resource_table,
            ["دوره", "دسته", "منبع", "واحد منبع", "ضریب به ازای واحد فعالیت", "مقدار خروجی مبنا", "نیاز منبع", "موجود", "کمبود", "هزینه تخمینی کمبود (ریال)"],
        )
        self.resource_table.setMinimumHeight(240)
        self.resource_tabs.addTab(self.resource_table, "نیاز منابع")
        root.addWidget(self.resource_tabs, 3)
        resource_actions = QHBoxLayout()
        self.add_requirement_button = QPushButton("افزودن نیاز منبع")
        self.edit_requirement_button = QPushButton("ویرایش نیاز منبع")
        self.delete_requirement_button = QPushButton("حذف نیاز منبع")
        for button in (self.add_requirement_button, self.edit_requirement_button, self.delete_requirement_button):
            resource_actions.addWidget(button)
        resource_actions.addStretch()
        root.addLayout(resource_actions)
        self.add_requirement_button.clicked.connect(self.add_requirement)
        self.edit_requirement_button.clicked.connect(self.edit_requirement)
        self.delete_requirement_button.clicked.connect(self.delete_requirement)

        self.activity_selector.currentIndexChanged.connect(self.refresh)
        self.resource_category.currentIndexChanged.connect(self._apply_resource_filter)
        self.refresh()

    def _selected_activity(self):
        activity_id = self.activity_selector.currentData()
        if activity_id is None:
            return None
        conn = connect()
        try:
            row = conn.execute(
                "SELECT * FROM activity WHERE id=? AND project_id=?",
                (activity_id, self.project_id),
            ).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def _ensure_activity(self):
        activity = self._selected_activity()
        if activity is None:
            QMessageBox.information(self, "انتخاب فعالیت", "ابتدا یک فعالیت انتخاب کنید.")
        return activity

    def refresh(self):
        conn = connect()
        try:
            activities = conn.execute(
                """
                SELECT id,row_no,position,zone,title,unit,quantity,daily_target
                FROM activity WHERE project_id=?
                ORDER BY row_no,id
                """,
                (self.project_id,),
            ).fetchall()
            old_id = self.activity_selector.currentData()
            self.activity_selector.blockSignals(True)
            self.activity_selector.clear()
            for activity in activities:
                number = f"{activity['row_no']} - " if activity["row_no"] is not None else f"ID {activity['id']} - "
                location = " / ".join(part for part in [activity["position"], activity["zone"]] if part)
                suffix = f" ({location})" if location else ""
                self.activity_selector.addItem(
                    f"{number}{activity['title'] or 'فعالیت'}{suffix}",
                    activity["id"],
                )
            index = self.activity_selector.findData(old_id)
            self.activity_selector.setCurrentIndex(index if index >= 0 else (0 if activities else -1))
            activity_id = self.activity_selector.currentData()
            activity = next((dict(row) for row in activities if row["id"] == activity_id), None)
            if activity:
                self.activity_info.setText(
                    f"حجم فعالیت: {float(activity['quantity'] or 0):,.2f} {activity['unit'] or ''} | "
                    f"راندمان روزانه مبنا: {float(activity['daily_target'] or 0):,.2f}"
                )
            else:
                self.activity_info.setText("فعالیتی ثبت نشده است.")

            if activity is None:
                cost_rows = []
                resource_rows = []
            else:
                cost_rows = activity_cost_items(conn, self.project_id)
                cost_rows = [row for row in cost_rows if row["activity_id"] == activity_id]
                resource_rows = activity_resource_forecast(conn, self.project_id)
                resource_rows = [row for row in resource_rows if row["activity_id"] == activity_id]
        finally:
            self.activity_selector.blockSignals(False)
            conn.close()

        activity_qty = float(activity["quantity"] or 0) if activity else 0.0
        self.cost_table.setRowCount(len(cost_rows))
        for row_index, item in enumerate(cost_rows):
            coeff = float(item["quantity_per_activity_unit"] or 0)
            price = float(item["unit_price"] or 0)
            unit_cost = coeff * price
            values = [
                item["category"], item["item_name"], item["unit"] or "",
                f"{coeff:,.4f}", f"{price:,.0f}", f"{unit_cost:,.0f}",
                f"{float(item['estimated_total'] or 0):,.0f}",
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                if column == 0:
                    cell.setData(Qt.UserRole, item["id"])
                self.cost_table.setItem(row_index, column, cell)
        self.cost_table.resizeColumnsToContents()

        self._all_resource_rows = resource_rows
        self._apply_resource_filter()
        self.resource_table.setRowCount(len(resource_rows))
        for row_index, item in enumerate(resource_rows):
            available = item["available_qty"]
            shortage = item["shortage_qty"]
            shortage_cost = item["shortage_cost"]
            values = [
                item["period"],
                item["category"],
                item["resource_title"],
                item["unit"] or item["resource_unit"] or "",
                f"{float(item['quantity_per_activity_unit'] or 0):,.4f}",
                f"{float(item['planned_activity_qty'] or 0):,.2f}",
                f"{float(item['required_qty'] or 0):,.2f}",
                f"{available:,.2f}" if available is not None else "نامشخص",
                f"{shortage:,.2f}" if shortage is not None else "نامشخص",
                f"{shortage_cost:,.0f}" if shortage_cost is not None else "نامشخص",
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                if column == 0:
                    cell.setData(Qt.UserRole, item["id"])
                self.resource_table.setItem(row_index, column, cell)
        self.resource_table.resizeColumnsToContents()
        self._apply_resource_filter()

    def _apply_resource_filter(self):
        rows = getattr(self, "_all_resource_rows", [])
        if not hasattr(self, "resource_category"):
            return
        category = self.resource_category.currentData()
        if category == "ALL":
            visible = rows
        elif category == "OTHER":
            visible = [row for row in rows if row.get("category") not in ("ماشین‌آلات", "نیروی انسانی", "مصالح")]
        else:
            visible = [row for row in rows if row.get("category") == category]
        # Re-render only the filtered resource rows; source data and calculations remain unchanged.
        self.resource_table.setRowCount(len(visible))
        for row_index, item in enumerate(visible):
            available, shortage, shortage_cost = item["available_qty"], item["shortage_qty"], item["shortage_cost"]
            values = [
                item["period"], item["category"], item["resource_title"],
                item["unit"] or item["resource_unit"] or "",
                f"{float(item['quantity_per_activity_unit'] or 0):,.4f}",
                f"{float(item['planned_activity_qty'] or 0):,.2f}",
                f"{float(item['required_qty'] or 0):,.2f}",
                f"{available:,.2f}" if available is not None else "نامشخص",
                f"{shortage:,.2f}" if shortage is not None else "نامشخص",
                f"{shortage_cost:,.0f}" if shortage_cost is not None else "نامشخص",
            ]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(str(value))
                if column == 0:
                    cell.setData(Qt.UserRole, item["id"])
                self.resource_table.setItem(row_index, column, cell)
        self.resource_table.resizeColumnsToContents()

    def _cost_dialog(self, existing=None):
        fields = [
            ("category", "دسته هزینه", "choice", {"choices": self.COST_CATEGORIES}),
            ("item_name", "شرح هزینه", "text", {}),
            ("unit", "واحد هزینه", "text", {}),
            ("quantity_per_activity_unit", "مقدار به ازای یک واحد فعالیت", "number", {"minimum": 0, "decimals": 4}),
            ("unit_price", "بهای واحد (ریال)", "number", {"minimum": 0, "decimals": 0}),
            ("notes", "توضیحات", "text", {}),
        ]
        dialog = RecordDialog(
            "ویرایش ریز هزینه" if existing else "تعریف هزینه به ازای واحد فعالیت",
            fields,
            dict(existing or {}),
            self,
        )
        if dialog.exec() != QDialog.Accepted:
            return None
        values = dialog.values()
        if not values["item_name"] or not values["unit"]:
            QMessageBox.warning(self, "ورودی ناقص", "شرح و واحد هزینه الزامی است.")
            return None
        return values

    def _selected_cost_item(self):
        row = self.cost_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "انتخاب ردیف", "یک ردیف از جدول هزینه پایه انتخاب کنید.")
            return None
        cell = self.cost_table.item(row, 0)
        item_id = cell.data(Qt.UserRole) if cell else None
        conn = connect()
        try:
            item = conn.execute(
                "SELECT * FROM activity_cost_item WHERE id=? AND project_id=?",
                (item_id, self.project_id),
            ).fetchone()
            return dict(item) if item else None
        finally:
            conn.close()

    def add_cost_item(self):
        activity = self._ensure_activity()
        if not activity:
            return
        values = self._cost_dialog()
        if values is None:
            return
        conn = connect()
        try:
            conn.execute(
                """
                INSERT INTO activity_cost_item(
                    project_id,activity_id,category,item_name,unit,
                    quantity_per_activity_unit,unit_price,notes,source
                ) VALUES(?,?,?,?,?,?,?,?, 'MANUAL')
                """,
                (
                    self.project_id, activity["id"], values["category"], values["item_name"],
                    values["unit"], values["quantity_per_activity_unit"],
                    values["unit_price"], values["notes"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh()

    def edit_cost_item(self):
        current = self._selected_cost_item()
        if not current:
            return
        values = self._cost_dialog(current)
        if values is None:
            return
        activity = self._ensure_activity()
        if not activity:
            return
        conn = connect()
        try:
            conn.execute(
                """
                UPDATE activity_cost_item SET activity_id=?,category=?,item_name=?,unit=?,
                    quantity_per_activity_unit=?,unit_price=?,notes=?,source='MANUAL'
                WHERE id=? AND project_id=?
                """,
                (
                    activity["id"], values["category"], values["item_name"], values["unit"],
                    values["quantity_per_activity_unit"], values["unit_price"], values["notes"],
                    current["id"], self.project_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh()

    def delete_cost_item(self):
        current = self._selected_cost_item()
        if not current:
            return
        answer = QMessageBox.question(self, "تأیید حذف", f"هزینه «{current['item_name']}» حذف شود؟")
        if answer != QMessageBox.Yes:
            return
        conn = connect()
        try:
            conn.execute(
                "DELETE FROM activity_cost_item WHERE id=? AND project_id=?",
                (current["id"], self.project_id),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh()

    def _resource_dialog(self, existing=None):
        activity = self._ensure_activity()
        if not activity:
            return None
        conn = connect()
        try:
            resource_records = [
                dict(row) for row in conn.execute(
                    """
                    SELECT id,category,title,unit,supply_type FROM resource
                    WHERE project_id=? ORDER BY category,title
                    """,
                    (self.project_id,),
                ).fetchall()
            ]
        finally:
            conn.close()
        if not resource_records:
            QMessageBox.information(
                self, "تعریف منبع", "ابتدا منابع را از Excel وارد یا در منوهای ۵ تا ۷ تعریف کنید."
            )
            return None

        dialog = QDialog(self)
        dialog.setWindowTitle("ویرایش نیاز منبع فعالیت" if existing else "افزودن نیاز منبع به فعالیت")
        dialog.setLayoutDirection(Qt.RightToLeft)
        dialog.resize(620, 300)
        root = QVBoxLayout(dialog)
        form = QFormLayout()
        category_selector = QComboBox()
        category_selector.addItem("همه دسته‌ها", "ALL")
        for category_name in ("ماشین‌آلات", "نیروی انسانی", "مصالح"):
            category_selector.addItem(category_name, category_name)
        category_selector.addItem("سایر منابع", "OTHER")
        resource_selector = QComboBox()
        resource_selector.setEditable(True)
        resource_selector.setInsertPolicy(QComboBox.NoInsert)
        resource_selector.setMinimumWidth(360)
        resource_selector.completer().setFilterMode(Qt.MatchContains)
        resource_selector.completer().setCaseSensitivity(Qt.CaseInsensitive)
        coefficient = QDoubleSpinBox()
        coefficient.setRange(0, 1_000_000_000)
        coefficient.setDecimals(4)
        coefficient.setValue(float((existing or {}).get("quantity_per_activity_unit") or 0))
        notes = QLineEdit(str((existing or {}).get("notes") or ""))

        form.addRow("فیلتر دسته منبع", category_selector)
        form.addRow("منبع (قابل جست‌وجو)", resource_selector)
        form.addRow("نیاز به ازای یک واحد فعالیت", coefficient)
        form.addRow("توضیحات", notes)
        root.addLayout(form)

        def category_matches(record, selected_category):
            if selected_category == "ALL":
                return True
            if selected_category == "OTHER":
                return record["category"] not in ("ماشین‌آلات", "نیروی انسانی", "مصالح")
            return record["category"] == selected_category

        def populate_resource_choices():
            previous_id = resource_selector.currentData()
            if previous_id is None and existing:
                previous_id = existing.get("resource_id")
            selected_category = category_selector.currentData()
            filtered = [
                record for record in resource_records
                if category_matches(record, selected_category)
            ]
            resource_selector.blockSignals(True)
            resource_selector.clear()
            resource_selector.addItem("انتخاب منبع", None)
            for record in filtered:
                parts = []
                if selected_category in (None, "ALL", "OTHER"):
                    parts.append(record["category"] or "سایر منابع")
                parts.append(record["title"] or "بدون عنوان")
                if record["unit"]:
                    parts.append(f"({record['unit']})")
                if record.get("supply_type"):
                    parts.append(f"— {record['supply_type']}")
                resource_selector.addItem(" ".join(parts), record["id"])
            idx = resource_selector.findData(previous_id)
            resource_selector.setCurrentIndex(idx if idx >= 0 else 0)
            resource_selector.blockSignals(False)

        initial_category = (existing or {}).get("category")
        category_index = category_selector.findData(
            initial_category if initial_category in ("ماشین‌آلات", "نیروی انسانی", "مصالح") else "ALL"
        )
        category_selector.setCurrentIndex(category_index if category_index >= 0 else 0)
        category_selector.currentIndexChanged.connect(populate_resource_choices)
        populate_resource_choices()
        if existing and existing.get("resource_id") is not None:
            resource_index = resource_selector.findData(existing["resource_id"])
            if resource_index >= 0:
                resource_selector.setCurrentIndex(resource_index)

        buttons = QDialogButtonBox(QDialogButtonBox.Save | QDialogButtonBox.Cancel)
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        root.addWidget(buttons)
        if dialog.exec() != QDialog.Accepted:
            return None

        resource_id = resource_selector.currentData()
        if resource_id is None:
            QMessageBox.warning(dialog, "انتخاب منبع", "یک منبع معتبر از فهرست انتخاب کنید.")
            return None
        source = next((record for record in resource_records if record["id"] == resource_id), None)
        if source is None:
            QMessageBox.warning(dialog, "منبع نامعتبر", "منبع انتخاب‌شده پیدا نشد.")
            return None
        values = {
            "resource_id": resource_id,
            "quantity_per_activity_unit": coefficient.value(),
            "notes": notes.text().strip(),
            "category": source["category"] or "سایر",
            "resource_title": source["title"] or "منبع",
            "unit": source["unit"],
        }
        return values, activity

    def _selected_requirement(self):
        row = self.resource_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "انتخاب ردیف", "یک ردیف از جدول نیاز منابع انتخاب کنید.")
            return None
        cell = self.resource_table.item(row, 0)
        requirement_id = cell.data(Qt.UserRole) if cell else None
        conn = connect()
        try:
            item = conn.execute(
                "SELECT * FROM activity_resource_requirement WHERE id=? AND project_id=?",
                (requirement_id, self.project_id),
            ).fetchone()
            return dict(item) if item else None
        finally:
            conn.close()

    def add_requirement(self):
        result = self._resource_dialog()
        if result is None:
            return
        values, activity = result
        conn = connect()
        try:
            conn.execute(
                """
                INSERT INTO activity_resource_requirement(
                    project_id,activity_id,resource_id,category,resource_title,unit,
                    quantity_per_activity_unit,notes,source
                ) VALUES(?,?,?,?,?,?,?,?, 'MANUAL')
                """,
                (
                    self.project_id, activity["id"], values["resource_id"], values["category"],
                    values["resource_title"], values["unit"],
                    values["quantity_per_activity_unit"], values["notes"],
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh()

    def edit_requirement(self):
        current = self._selected_requirement()
        if not current:
            return
        result = self._resource_dialog(current)
        if result is None:
            return
        values, activity = result
        conn = connect()
        try:
            conn.execute(
                """
                UPDATE activity_resource_requirement SET activity_id=?,resource_id=?,category=?,
                    resource_title=?,unit=?,quantity_per_activity_unit=?,notes=?,source='MANUAL'
                WHERE id=? AND project_id=?
                """,
                (
                    activity["id"], values["resource_id"], values["category"], values["resource_title"],
                    values["unit"], values["quantity_per_activity_unit"], values["notes"],
                    current["id"], self.project_id,
                ),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh()

    def delete_requirement(self):
        current = self._selected_requirement()
        if not current:
            return
        answer = QMessageBox.question(self, "تأیید حذف", f"نیاز منبع «{current['resource_title']}» حذف شود؟")
        if answer != QMessageBox.Yes:
            return
        conn = connect()
        try:
            conn.execute(
                "DELETE FROM activity_resource_requirement WHERE id=? AND project_id=?",
                (current["id"], self.project_id),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh()


class FinancePage(QWidget):
    def __init__(self, project_id=None):
        super().__init__()
        self.project_id = _resolve_project_id(project_id)
        self.setLayoutDirection(Qt.RightToLeft)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea(self)
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        content = QWidget()
        layout = QVBoxLayout(content)
        layout.setContentsMargins(16, 12, 16, 16)
        layout.setSpacing(8)
        outer.addWidget(scroll)
        scroll.setWidget(content)
        title = QLabel("درآمد و هزینه")
        title.setStyleSheet(f"font-size:21px;font-weight:700;color:{TEXT};")
        layout.addWidget(title)
        finance_help = QLabel("نمای کلی مالی، کنترل هزینه فعالیت‌ها، دفتر مالی واقعی و تخصیص درآمد/هزینه؛ داده مرجع Excel و ثبت دستی جدا هستند.")
        finance_help.setWordWrap(True)
        finance_help.setStyleSheet(
            "background:#EEF4F8;color:#29445A;border:1px solid #D5E2EA;border-radius:6px;padding:8px 10px;"
        )
        layout.addWidget(finance_help)

        self.summary = QLabel()
        self.summary.setWordWrap(True)
        self.summary.setStyleSheet(f"font-size:15px;color:{BLUE};font-weight:600;")
        layout.addWidget(self.summary)
        self.forecast_summary = QLabel()
        self.forecast_summary.setWordWrap(True)
        self.forecast_summary.setStyleSheet(f"color:{MUTED};")

        self.actual_summary = QLabel()
        self.actual_summary.setWordWrap(True)
        self.actual_summary.setStyleSheet(f"font-size:14px;color:{TEXT};")
        self.coverage_summary = QLabel()
        self.coverage_summary.setWordWrap(True)
        self.coverage_summary.setStyleSheet(f"font-size:14px;color:{BLUE};")

        self.finance_tabs = QTabWidget()
        self.finance_tabs.setDocumentMode(True)
        coverage_page = QWidget()
        coverage_layout = QVBoxLayout(coverage_page)
        coverage_layout.setContentsMargins(10, 10, 10, 10)
        coverage_layout.addWidget(self.coverage_summary)
        coverage_layout.addWidget(QLabel("بودجه، پیشرفت و هزینه ثبت‌شده هر فعالیت"))
        actual_page = QWidget()
        actual_layout = QVBoxLayout(actual_page)
        actual_layout.setContentsMargins(10, 10, 10, 10)
        actual_layout.addWidget(self.actual_summary)
        monthly_page = QWidget()
        monthly_layout = QVBoxLayout(monthly_page)
        monthly_layout.setContentsMargins(10, 10, 10, 10)
        monthly_layout.addWidget(self.forecast_summary)
        allocation_page = QWidget()
        allocation_layout = QVBoxLayout(allocation_page)
        allocation_layout.setContentsMargins(10, 10, 10, 10)
        self.finance_tabs.addTab(coverage_page, "پوشش هزینه فعالیت‌ها")
        self.finance_tabs.addTab(actual_page, "دفتر مالی واقعی")
        self.finance_tabs.addTab(monthly_page, "خلاصه دوره‌ای")
        self.finance_tabs.addTab(allocation_page, "تخصیص به فعالیت")
        layout.addWidget(self.finance_tabs, 1)

        cost_coverage_title = QLabel("پوشش هزینه در سطح فعالیت")
        cost_coverage_title.setStyleSheet(f"font-size:17px;font-weight:600;color:{TEXT};")
        coverage_layout.addWidget(cost_coverage_title)
        cost_coverage_note = QLabel("هزینه واقعی ثبت‌شده فقط شامل رکوردهای دفتر واقعی است؛ فعالیت بدون بودجه پایه نیازمند تکمیل برآورد است.")
        cost_coverage_note.setWordWrap(True)
        cost_coverage_note.setStyleSheet(f"color:{MUTED};")
        coverage_layout.addWidget(cost_coverage_note)
        self.cost_coverage_table = QTableWidget()
        _configure_table(
            self.cost_coverage_table,
            [
                "فعالیت", "وضعیت بودجه", "بودجه پایه (ریال)", "پیشرفت",
                "ارزش کسب‌شده هزینه (ریال)", "هزینه واقعی ثبت‌شده (ریال)",
                "هزینه پیش‌بینی‌نشده (ریال)", "برآورد قابل ارزیابی (ریال)",
            ],
        )
        coverage_layout.addWidget(self.cost_coverage_table, 1)
        self.open_activity_file_button = QPushButton("باز کردن پرونده فعالیت انتخاب‌شده")
        self.open_activity_file_button.clicked.connect(self.open_selected_activity_file)
        coverage_layout.addWidget(self.open_activity_file_button)
        self.cost_coverage_table.cellDoubleClicked.connect(
            lambda row, _column: (self.cost_coverage_table.selectRow(row), self.open_selected_activity_file())
        )

        actual_title = QLabel("دفتر درآمد و هزینه واقعی")
        actual_title.setStyleSheet(f"font-size:17px;font-weight:600;color:{TEXT};")
        actual_layout.addWidget(actual_title)
        actual_note = QLabel("دفتر واقعی برای درآمد ثبت‌شده و هزینه‌های اضافی/پیش‌بینی‌نشده است؛ هزینه پایه در برآورد فعالیت تعریف می‌شود.")
        actual_note.setWordWrap(True)
        actual_note.setStyleSheet(f"color:{MUTED};")
        actual_layout.addWidget(actual_note)
        self.actual_table = QTableWidget()
        _configure_table(
            self.actual_table,
            ["تاریخ", "دوره", "نوع", "شرح", "مبلغ (ریال)", "پیش‌بینی‌نشده", "فعالیت مرتبط", "توضیحات"],
        )
        actual_layout.addWidget(self.actual_table, 1)
        actual_actions = QHBoxLayout()
        self.add_actual_button = QPushButton("ثبت هزینه/درآمد اضافی یا پیش‌بینی‌نشده")
        self.edit_actual_button = QPushButton("ویرایش رکورد واقعی")
        self.delete_actual_button = QPushButton("حذف رکورد واقعی")
        for button in (self.add_actual_button, self.edit_actual_button, self.delete_actual_button):
            actual_actions.addWidget(button)
        actual_actions.addStretch()
        actual_layout.addLayout(actual_actions)
        self.add_actual_button.clicked.connect(self.add_actual_entry)
        self.edit_actual_button.clicked.connect(self.edit_actual_entry)
        self.delete_actual_button.clicked.connect(self.delete_actual_entry)

        self.table = QTableWidget()
        _configure_table(self.table, ["دوره", "درآمد (ریال)", "هزینه (ریال)", "بالانس (ریال)"])
        monthly_layout.addWidget(QLabel("مبالغ مرجع درآمد و هزینه به تفکیک دوره"))
        monthly_layout.addWidget(self.table, 1)
        refresh_row = QHBoxLayout()
        refresh = QPushButton("بروزرسانی اطلاعات مالی")
        refresh.clicked.connect(self.refresh)
        refresh_row.addWidget(refresh)
        refresh_row.addStretch()
        layout.addLayout(refresh_row)

        allocation_title = QLabel("تخصیص مبالغ مالی به فعالیت‌ها")
        allocation_title.setStyleSheet(f"font-size:17px;font-weight:600;color:{TEXT};")
        allocation_layout.addWidget(allocation_title)
        allocation_note = QLabel("ردیف‌های مالی Excel خودکار به فعالیت متصل نمی‌شوند؛ تخصیص فعالیت را بررسی و سپس ذخیره کنید.")
        allocation_note.setWordWrap(True)
        allocation_note.setStyleSheet(f"color:{MUTED};")
        allocation_layout.addWidget(allocation_note)
        self.allocations_table = QTableWidget()
        _configure_table(
            self.allocations_table,
            ["نوع", "دوره", "شرح", "مبلغ (ریال)", "فعالیت مرتبط"],
        )
        allocation_layout.addWidget(self.allocations_table, 1)
        save_allocations = QPushButton("ذخیره تخصیص‌های مالی")
        save_allocations.clicked.connect(self.save_allocations)
        allocation_layout.addWidget(save_allocations)
        self.refresh()

    def open_selected_activity_file(self):
        row = self.cost_coverage_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "انتخاب فعالیت", "ابتدا یک فعالیت را از فهرست انتخاب کنید.")
            return
        item = self.cost_coverage_table.item(row, 0)
        activity_id = item.data(Qt.UserRole + 1) if item is not None else None
        if activity_id is None:
            QMessageBox.warning(self, "فعالیت نامعتبر", "شناسه فعالیت در این ردیف پیدا نشد.")
            return
        dialog = ActivityWorkspaceDialog(activity_id, self.project_id, self)
        dialog.exec()
        self.refresh()

    def refresh(self):
        conn = connect()
        try:
            rows = conn.execute(
                "SELECT month, revenue, cost FROM monthly_finance WHERE project_id=? ORDER BY id",
                (self.project_id,),
            ).fetchall()
            totals = conn.execute(
                "SELECT revenue, cost, balance FROM kpi WHERE project_id=? ORDER BY id DESC LIMIT 1",
                (self.project_id,),
            ).fetchone()
            forecast = forecast_finance(conn, self.project_id)
            performance = finance_performance(conn, self.project_id)
            cost_coverage = activity_cost_coverage(conn, self.project_id)
            actual_entries = conn.execute(
                """
                SELECT e.*, a.row_no, a.title AS activity_title
                FROM actual_finance_entry e
                LEFT JOIN activity a ON a.id=e.activity_id
                WHERE e.project_id=?
                ORDER BY e.entry_date DESC, e.id DESC
                """,
                (self.project_id,),
            ).fetchall()
            activities = conn.execute(
                "SELECT id,row_no,title,zone FROM activity WHERE project_id=? ORDER BY row_no,id",
                (self.project_id,),
            ).fetchall()
            allocation_rows = []
            for table_name, label in (("revenue_entry", "درآمد"), ("cost_entry", "هزینه")):
                for entry in conn.execute(
                    f"SELECT id,activity_id,period,category,amount FROM {table_name} WHERE project_id=? ORDER BY period,id",
                    (self.project_id,),
                ).fetchall():
                    allocation_rows.append((table_name, label, entry))
        finally:
            conn.close()

        self.cost_coverage_table.setRowCount(len(cost_coverage))
        for row_index, coverage_row in enumerate(cost_coverage):
            prefix = f"{coverage_row['row_no']} - " if coverage_row["row_no"] is not None else ""
            location = " / ".join(
                str(part) for part in (coverage_row["position"], coverage_row["zone"], coverage_row["title"])
                if part
            )
            activity_label = prefix + (location or f"فعالیت {coverage_row['activity_id']}")
            status = coverage_row["budget_source"]
            if coverage_row["zero_cost_item_count"]:
                status += f" | {coverage_row['zero_cost_item_count']} ردیف ریزهزینه ناقص"
            assessed_eac = (
                f"{coverage_row['eac_assessed']:,.0f}"
                if coverage_row["eac_assessed"] is not None else "قابل ارزیابی نیست"
            )
            values = [
                activity_label,
                status,
                f"{coverage_row['base_cost_budget']:,.0f}",
                f"{coverage_row['progress_pct']:.1f}٪",
                f"{coverage_row['earned_value_cost']:,.0f}",
                f"{coverage_row['recorded_actual_cost']:,.0f}",
                f"{coverage_row['unplanned_cost']:,.0f}",
                assessed_eac,
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                if column == 0:
                    item.setData(Qt.UserRole + 1, int(coverage_row["activity_id"]))
                self.cost_coverage_table.setItem(row_index, column, item)
        self.cost_coverage_table.resizeColumnsToContents()

        self.actual_table.setRowCount(len(actual_entries))
        for row_index, entry in enumerate(actual_entries):
            kind = "درآمد واقعی" if entry["entry_type"] == "REVENUE" else "هزینه واقعی"
            activity_label = (
                f"{entry['row_no']} - {entry['activity_title'] or 'فعالیت'}"
                if entry["activity_id"] is not None else "بدون تخصیص"
            )
            values = [
                format_date(entry["entry_date"]), entry["period"] or "", kind, entry["category"],
                f"{float(entry['amount'] or 0):,.0f}", "بله" if entry["is_unplanned"] else "خیر", activity_label, entry["notes"] or "",
            ]
            for column, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                if column == 0:
                    item.setData(Qt.UserRole, entry["id"])
                self.actual_table.setItem(row_index, column, item)
        self.actual_table.resizeColumnsToContents()
        eac_text = (
            f"برآورد هزینه پایه به‌علاوه هزینه‌های پیش‌بینی‌نشده، برای "
            f"{performance['budgeted_activity_count']} فعالیت بودجه‌بندی‌شده از "
            f"{performance['total_activity_count']} فعالیت: {performance['eac_assessed']:,.0f} ریال."
            if performance["eac_assessed"] is not None
            else "هنوز ریز هزینه واحدمحور تعریف نشده است؛ در صفحه «برآورد هزینه و منابع فعالیت» اقلام و بهای واحد را ثبت کنید."
        )
        self.actual_summary.setText(
            f"واقعی ثبت‌شده: درآمد {performance['actual_revenue']:,.0f} ریال | "
            f"هزینه‌های ثبت‌شده {performance['actual_cost']:,.0f} ریال | "
            f"خالص {performance['actual_net']:,.0f} ریال. "
            f"از هزینه‌های ثبت‌شده، {performance['unplanned_actual_cost']:,.0f} ریال پیش‌بینی‌نشده است. "
            f"هزینه پیش‌بینی‌نشده مرتبط با فعالیت فاقد بودجه پایه که در برآورد فعالیتی نیامده: "
            f"{performance['unplanned_cost_on_unbudgeted_activities']:,.0f} ریال. "
            f"ارزش کسب‌شده بر مبنای بودجه هزینه (EV): {performance['earned_value_cost']:,.0f} ریال. "
            f"پوشش فعالیت‌ها با ریز هزینه پایه: {performance['cost_model_coverage_pct']:.1f}٪؛ "
            f"فعالیت فاقد بودجه واحدمحور: {performance['unbudgeted_activity_count']}. "
            f"{eac_text} شاخص CPI و هزینه باقی‌مانده نمایش داده نمی‌شوند، چون برای محاسبه معتبر آن‌ها باید هزینه واقعی عادی به‌صورت کامل تجمیع شود؛ ثبت روزانه برای برآورد پایه لازم نیست."
        )

        self.allocations_table.setRowCount(len(allocation_rows))
        for row_index, (table_name, label, entry) in enumerate(allocation_rows):
            kind_item = QTableWidgetItem(label)
            kind_item.setData(Qt.UserRole, (table_name, entry["id"]))
            self.allocations_table.setItem(row_index, 0, kind_item)
            self.allocations_table.setItem(row_index, 1, QTableWidgetItem(str(entry["period"] or "")))
            self.allocations_table.setItem(row_index, 2, QTableWidgetItem(str(entry["category"] or "")))
            self.allocations_table.setItem(row_index, 3, QTableWidgetItem(f"{float(entry['amount'] or 0):,.0f}"))
            selector = QComboBox()
            selector.addItem("بدون تخصیص", None)
            for activity in activities:
                prefix = f"{activity['row_no']} - " if activity["row_no"] is not None else ""
                suffix = f" ({activity['zone']})" if activity["zone"] else ""
                selector.addItem(f"{prefix}{activity['title'] or 'فعالیت'}{suffix}", activity["id"])
            selector.setEditable(True)
            selector.setInsertPolicy(QComboBox.NoInsert)
            selector.completer().setFilterMode(Qt.MatchContains)
            selector.completer().setCaseSensitivity(Qt.CaseInsensitive)
            index = selector.findData(entry["activity_id"])
            selector.setCurrentIndex(index if index >= 0 else 0)
            self.allocations_table.setCellWidget(row_index, 4, selector)
        self.allocations_table.resizeColumnsToContents()

        if performance["contract_value"] > 0:
            coverage = performance["revenue_coverage_pct"]
            coverage_text = f"{coverage:,.1f}٪" if coverage is not None else "نامشخص"
            difference = performance["revenue_contract_difference"]
            difference_text = f"{difference:,.0f} ریال"
            cost_difference = performance["cost_summary_difference"]
            cost_difference_text = (
                f"{cost_difference:,.0f} ریال"
                if cost_difference is not None
                else "قابل محاسبه نیست؛ دامنه یا دوره زمانی قابل تطبیق نیست"
            )
            self.coverage_summary.setText(
                f"کنترل پوشش درآمد قرارداد: مبلغ قرارداد {performance['contract_value']:,.0f} ریال؛ "
                f"جمع مبالغ درآمد متصل به فعالیت‌ها {performance['revenue_budget_linked']:,.0f} ریال؛ "
                f"پوشش فعلی {coverage_text}؛ فاصله تا مبلغ قرارداد {difference_text}. "
                f"برآورد هزینه پایه فعالیت‌ها {performance['cost_budget_linked']:,.0f} ریال؛ "
                f"جمع مرجع هزینه دوره‌ای Excel {performance['cost_summary_reference']:,.0f} ریال؛ "
                f"اختلاف عددی {cost_difference_text}. "
                "این ارقام ابزار کنترل پوشش‌اند؛ اختلاف هزینه فقط پس از تطبیق دامنه و دوره زمانی قابل تفسیر است "
                "و پوشش درآمد به‌تنهایی تأییدکننده کامل بودن صورت‌وضعیت یا درآمد قابل وصول نیست."
            )
        else:
            self.coverage_summary.setText(
                f"مبلغ قرارداد در اطلاعات پروژه صفر یا تعریف‌نشده است؛ پوشش درآمد قابل محاسبه نیست. "
                f"مبالغ درآمد متصل به فعالیت‌ها: {performance['revenue_budget_linked']:,.0f} ریال."
            )
        if performance["zero_cost_item_count"]:
            self.coverage_summary.setText(
                self.coverage_summary.text()
                + f" هشدار: {performance['zero_cost_item_count']} ردیف ریزهزینه دارای ضریب یا بهای واحد صفر است؛ "
                "این ردیف‌ها در برآورد مثبت هزینه فعالیت سهمی ندارند و باید بررسی شوند."
            )

        self.table.setRowCount(len(rows))
        for row_index, row in enumerate(rows):
            values = [
                row["month"],
                f"{row['revenue']:,.0f}",
                f"{row['cost']:,.0f}",
                f"{row['revenue'] - row['cost']:,.0f}",
            ]
            for col, value in enumerate(values):
                self.table.setItem(row_index, col, QTableWidgetItem(str(value)))
        self.table.resizeColumnsToContents()
        if totals:
            self.summary.setText(
                f"جمع کل: درآمد {totals['revenue']:,.0f} ریال  |  "
                f"هزینه {totals['cost']:,.0f} ریال  |  "
                f"بالانس {totals['balance']:,.0f} ریال"
            )
        else:
            self.summary.setText("اطلاعات مالی ثبت نشده است.")
        revenue = forecast["revenue"]
        cost = forecast["cost"]
        revenue_reference = revenue.get("summary_reference_amount", 0.0)
        revenue_difference = revenue.get("summary_reconciliation_difference")
        cost_reference = cost.get("summary_reference_amount", 0.0)
        cost_difference = cost.get("summary_reconciliation_difference")
        reference_note = ""
        if revenue_reference:
            reference_note += (
                f" درآمد کل در خلاصه Excel {revenue_reference:,.0f} ریال است؛ "
                f"اختلاف آن با جمع نرخ‌های درآمد فعالیت‌ها "
                f"{revenue_difference:,.0f} ریال است. این دو جمع نشده‌اند تا دوباره‌شماری نشود."
            )
        if cost_reference:
            reference_note += (
                f" هزینه خلاصه Excel {cost_reference:,.0f} ریال و اختلاف آن با ریز هزینه‌های "
                f"واحدمحور فعالیت‌ها {cost_difference:,.0f} ریال است."
            )
        self.forecast_summary.setText(
            "مبنای برآورد: بهای واحد و ضریب هزینه فعالیت، به همراه ردیف‌های تخصیص‌یافته موجود. "
            f"درآمد پیشرفت‌وزن‌شده {revenue['earned_to_date']:,.0f} از {revenue['linked_budget']:,.0f} ریال؛ "
            f"هزینه پیشرفت‌وزن‌شده {cost['earned_to_date']:,.0f} از {cost['linked_budget']:,.0f} ریال. "
            f"بدون تخصیص مشخص: درآمد {revenue['unallocated_amount']:,.0f} و هزینه {cost['unallocated_amount']:,.0f} ریال. "
            + reference_note +
            " این ارقام بودجه/برآورد هستند و جایگزین ثبت هزینه یا درآمد واقعی نیستند."
        )

    def save_allocations(self):
        conn = connect()
        try:
            for row_index in range(self.allocations_table.rowCount()):
                kind_item = self.allocations_table.item(row_index, 0)
                if kind_item is None:
                    continue
                target = kind_item.data(Qt.UserRole)
                if not target:
                    continue
                table_name, entry_id = target
                if table_name not in ("revenue_entry", "cost_entry"):
                    continue
                selector = self.allocations_table.cellWidget(row_index, 4)
                activity_id = selector.currentData() if selector is not None else None
                conn.execute(
                    f"UPDATE {table_name} SET activity_id=? WHERE id=? AND project_id=?",
                    (activity_id, entry_id, self.project_id),
                )
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()
        QMessageBox.information(self, "تخصیص مالی", "تخصیص‌های مالی ذخیره شد.")
        self.refresh()


    def _actual_entry_dialog(self, existing=None):
        conn = connect()
        try:
            activities = conn.execute(
                "SELECT id,row_no,title,zone FROM activity WHERE project_id=? ORDER BY row_no,id",
                (self.project_id,),
            ).fetchall()
        finally:
            conn.close()
        choices = []
        for activity in activities:
            prefix = f"{activity['row_no']} - " if activity["row_no"] is not None else f"ID {activity['id']} - "
            suffix = f" ({activity['zone']})" if activity["zone"] else ""
            choices.append((activity["id"], f"{prefix}{activity['title'] or 'فعالیت'}{suffix}"))
        initial = dict(existing or {})
        initial["is_unplanned"] = "بله" if initial.get("is_unplanned") else "خیر"
        initial["entry_type"] = (
            "درآمد واقعی" if initial.get("entry_type") == "REVENUE"
            else "هزینه واقعی" if initial.get("entry_type") == "COST"
            else "هزینه واقعی"
        )
        fields = [
            ("entry_date", "تاریخ", "date", {}),
            ("period", "دوره گزارش", "text", {}),
            ("entry_type", "نوع رکورد", "choice", {"choices": ["درآمد واقعی", "هزینه واقعی"]}),
            ("category", "شرح / دسته", "text", {}),
            ("amount", "مبلغ (ریال)", "number", {"minimum": 0, "decimals": 0}),
            ("activity_id", "فعالیت مرتبط", "activity", {"choices": choices}),
            ("is_unplanned", "هزینه پیش‌بینی‌نشده؟", "choice", {"choices": ["خیر", "بله"]}),
            ("notes", "توضیحات", "text", {}),
        ]
        dialog = RecordDialog("ثبت/ویرایش درآمد و هزینه واقعی", fields, initial, self)
        if dialog.exec() != QDialog.Accepted:
            return
        values = dialog.values()
        if not values["entry_date"] or not values["category"]:
            QMessageBox.warning(self, "ورودی ناقص", "تاریخ و شرح الزامی است.")
            return
        try:
            normalized_date = normalize_date(values["entry_date"])
            entry_type = "REVENUE" if values["entry_type"] == "درآمد واقعی" else "COST"
            conn = connect()
            try:
                record_actual(
                    conn,
                    project_id=self.project_id,
                    entry_date=normalized_date,
                    period=values["period"],
                    entry_type=entry_type,
                    category=values["category"],
                    amount=values["amount"],
                    activity_id=values["activity_id"],
                    notes=values["notes"],
                    is_unplanned=(values["is_unplanned"] == "بله"),
                    entry_id=existing["id"] if existing is not None else None,
                )
                conn.commit()
            finally:
                conn.close()
        except (ValueError, sqlite3.Error) as error:
            QMessageBox.warning(self, "ثبت ناموفق", str(error))
            return
        self.refresh()

    def add_actual_entry(self):
        self._actual_entry_dialog()

    def edit_actual_entry(self):
        row = self.actual_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "انتخاب رکورد", "ابتدا یک رکورد از دفتر واقعی انتخاب کنید.")
            return
        item = self.actual_table.item(row, 0)
        entry_id = item.data(Qt.UserRole) if item is not None else None
        conn = connect()
        try:
            existing = conn.execute(
                "SELECT * FROM actual_finance_entry WHERE id=? AND project_id=? AND source='MANUAL'",
                (entry_id, self.project_id),
            ).fetchone()
        finally:
            conn.close()
        if existing is None:
            QMessageBox.warning(self, "رکورد نامعتبر", "رکورد انتخاب‌شده پیدا نشد یا قابل ویرایش نیست.")
            return
        self._actual_entry_dialog(dict(existing))

    def delete_actual_entry(self):
        row = self.actual_table.currentRow()
        if row < 0:
            QMessageBox.information(self, "انتخاب رکورد", "ابتدا یک رکورد از دفتر واقعی انتخاب کنید.")
            return
        item = self.actual_table.item(row, 0)
        entry_id = item.data(Qt.UserRole) if item is not None else None
        answer = QMessageBox.question(
            self, "تأیید حذف", "رکورد مالی واقعی انتخاب‌شده حذف شود؟"
        )
        if answer != QMessageBox.Yes:
            return
        conn = connect()
        try:
            conn.execute(
                "DELETE FROM actual_finance_entry WHERE id=? AND project_id=? AND source='MANUAL'",
                (entry_id, self.project_id),
            )
            conn.commit()
        finally:
            conn.close()
        self.refresh()


class ReportsPage(QWidget):
    def __init__(self, project_id=None):
        super().__init__()
        self.project_id = _resolve_project_id(project_id)
        self.setLayoutDirection(Qt.RightToLeft)
        layout = QVBoxLayout(self)
        title = QLabel("گزارش‌ها")
        title.setStyleSheet(f"font-size:21px;font-weight:700;color:{TEXT};")
        layout.addWidget(title)
        explanation = QLabel("خروجی CSV را می‌توانید در Excel باز کنید.")
        explanation.setStyleSheet(f"color:{MUTED};")
        layout.addWidget(explanation)
        for label, filename, headers, query in [
            (
                "خروجی فعالیت‌ها",
                "activities.csv",
                ["ردیف", "فعالیت", "جبهه", "حجم", "واحد", "پیشرفت", "تأخیر", "وضعیت"],
                "SELECT row_no,title,zone,quantity,unit,progress,delay_days,status FROM activity WHERE project_id=? ORDER BY row_no",
            ),
            (
                "خروجی منابع",
                "resources.csv",
                ["دسته", "عنوان", "موردنیاز", "موجود", "واحد"],
                "SELECT category,title,required,available,unit FROM resource WHERE project_id=? ORDER BY category,title",
            ),
            (
                "خروجی ریسک‌ها",
                "risks.csv",
                ["دسته", "شرح ریسک", "پیامد", "کنترل‌های موجود", "احتمال", "اثر", "کنترل", "امتیاز", "اقدام"],
                "SELECT category,title,consequence,existing_controls,probability,impact,control,score,action FROM risk WHERE project_id=? ORDER BY score DESC",
            ),
            (
                "خروجی درآمدهای فعالیتی بدون تطبیق",
                "unmatched-activity-revenue.csv",
                ["ردیف Excel", "موقعیت", "جبهه", "شرح فعالیت", "واحد", "بهای واحد (ریال)", "حجم کل", "مبلغ مبنا (ریال)", "وضعیت"],
                "SELECT source_row_no,position,zone,title,unit,unit_rate,total_qty,amount,status FROM unmatched_activity_revenue WHERE project_id=? AND status='CURRENT' ORDER BY source_row_no",
            ),
            (
                "خروجی هزینه‌های مرجع بدون تخصیص",
                "unallocated-excel-costs.csv",
                ["دوره", "شرح هزینه", "مبلغ (ریال)", "منبع"],
                "SELECT period,category,amount,source FROM cost_entry WHERE project_id=? AND activity_id IS NULL AND source='EXCEL' ORDER BY id",
            ),
            (
                "خروجی مغایرت‌های مالی و داده‌ای",
                "data-finance-discrepancies.csv",
                ["عنوان مغایرت", "جزئیات", "شدت", "منبع"],
                "SELECT title,detail,severity,source FROM discrepancy WHERE project_id=? ORDER BY CASE severity WHEN 'HIGH' THEN 0 WHEN 'MEDIUM' THEN 1 ELSE 2 END,id",
            ),
        ]:
            button = QPushButton(label)
            button.clicked.connect(
                lambda _checked=False, file=filename, cols=headers, sql=query: self.export_csv(file, cols, sql)
            )
            layout.addWidget(button)
        layout.addStretch()

    def export_csv(self, filename, headers, query):
        path, _filter = QFileDialog.getSaveFileName(
            self,
            "ذخیره گزارش",
            str(Path.home() / filename),
            "CSV (*.csv)",
        )
        if not path:
            return
        if not path.lower().endswith(".csv"):
            path += ".csv"

        conn = connect()
        try:
            rows = conn.execute(query, (self.project_id,)).fetchall()
        finally:
            conn.close()

        try:
            with open(path, "w", newline="", encoding="utf-8-sig") as output:
                writer = csv.writer(output)
                writer.writerow(headers)
                for row in rows:
                    writer.writerow([self._safe_csv_value(value) for value in row])
        except OSError as error:
            QMessageBox.critical(self, "خطای ذخیره گزارش", str(error))
            return
        QMessageBox.information(self, "گزارش ذخیره شد", f"گزارش در مسیر زیر ذخیره شد:\n{path}")

    @staticmethod
    def _safe_csv_value(value):
        if isinstance(value, str) and value.startswith(("=", "+", "-", "@")):
            return "'" + value
        return value


class SettingsPage(QWidget):
    def __init__(self, imported_callback):
        super().__init__()
        self.imported_callback = imported_callback
        self.setLayoutDirection(Qt.RightToLeft)
        self.setStyleSheet(
            """
            QFrame#excelImportCard, QFrame#backupCard, QFrame#restoreCard {
                background: #FFFFFF;
                border: 1px solid #DDE6E2;
                border-radius: 10px;
            }
            QFrame#excelImportCard {
                border-right: 4px solid #138A72;
            }
            QFrame#restoreCard {
                background: #FFFBFA;
                border-color: #EAD5D1;
            }
            QLabel#settingsTitle {
                color: #20332F;
                font-size: 21px;
                font-weight: 700;
            }
            QLabel#settingsDescription, QLabel#settingsCardDescription {
                color: #71817C;
            }
            QLabel#settingsCardTitle, QLabel#settingsSectionTitle {
                color: #20332F;
                font-size: 13px;
                font-weight: 700;
            }
            QLabel#settingsSectionHint {
                color: #71817C;
                font-size: 9pt;
            }
            QPushButton#primaryAction {
                background: #138A72;
                color: white;
                border: 1px solid #138A72;
                border-radius: 7px;
                padding: 9px 16px;
                min-height: 24px;
                font-weight: 700;
            }
            QPushButton#primaryAction:hover {
                background: #0F755F;
                border-color: #0F755F;
            }
            QPushButton#secondaryAction {
                background: #F2F7F5;
                color: #245247;
                border: 1px solid #C9DCD4;
                border-radius: 7px;
                padding: 8px 14px;
                min-height: 22px;
            }
            QPushButton#secondaryAction:hover {
                background: #E5F0EB;
            }
            QPushButton#dangerAction {
                background: #FFF1EF;
                color: #A33C35;
                border: 1px solid #E7C3BE;
                border-radius: 7px;
                padding: 8px 14px;
                min-height: 22px;
                font-weight: 700;
            }
            QPushButton#dangerAction:hover {
                background: #FCE5E1;
            }
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(26, 22, 26, 24)
        layout.setSpacing(14)

        title = QLabel("مدیریت داده‌ها و پشتیبان‌گیری")
        title.setObjectName("settingsTitle")
        layout.addWidget(title)

        description = QLabel(
            "ورود اطلاعات پروژه، تهیه نسخه پشتیبان و بازیابی امن دیتابیس از این بخش انجام می‌شود."
        )
        description.setObjectName("settingsDescription")
        description.setWordWrap(True)
        layout.addWidget(description)

        excel_card = QFrame()
        excel_card.setObjectName("excelImportCard")
        excel_card.setMinimumHeight(150)
        excel_layout = QHBoxLayout(excel_card)
        excel_layout.setContentsMargins(22, 18, 22, 18)
        excel_layout.setSpacing(22)

        excel_details = QVBoxLayout()
        excel_details.setSpacing(7)
        excel_title = QLabel("ورود و به‌روزرسانی اطلاعات پروژه")
        excel_title.setObjectName("settingsCardTitle")
        excel_details.addWidget(excel_title)

        excel_description = QLabel(
            "فایل Excel مرجع پروژه را انتخاب کنید تا اطلاعات قابل تشخیص در سامانه به‌روزرسانی شود."
        )
        excel_description.setObjectName("settingsCardDescription")
        excel_description.setWordWrap(True)
        excel_details.addWidget(excel_description)

        excel_note = QLabel(
            "رکوردهایی که به‌صورت دستی در نرم‌افزار ثبت یا ویرایش شده‌اند حفظ می‌شوند. "
            "موارد نیازمند بررسی پس از ورود در گزارش نتیجه نمایش داده می‌شوند."
        )
        excel_note.setObjectName("settingsSectionHint")
        excel_note.setWordWrap(True)
        excel_details.addWidget(excel_note)
        excel_layout.addLayout(excel_details, 1)

        import_button = QPushButton("انتخاب و ورود فایل Excel")
        import_button.setObjectName("primaryAction")
        import_button.setMinimumWidth(205)
        import_button.setToolTip(
            "انتخاب فایل Excel مرجع و به‌روزرسانی داده‌های قابل شناسایی پروژه"
        )
        import_button.clicked.connect(self.import_excel)
        excel_layout.addWidget(import_button)
        layout.addWidget(excel_card)

        safety_title = QLabel("حفاظت از اطلاعات")
        safety_title.setObjectName("settingsSectionTitle")
        layout.addWidget(safety_title)

        safety_hint = QLabel(
            "پیشنهاد می‌شود پیش از ورود فایل جدید یا هر تغییر مهم، نسخه پشتیبان تهیه کنید."
        )
        safety_hint.setObjectName("settingsSectionHint")
        layout.addWidget(safety_hint)

        safety_cards = QHBoxLayout()
        safety_cards.setSpacing(14)

        backup_card = QFrame()
        backup_card.setObjectName("backupCard")
        backup_card.setMinimumHeight(168)
        backup_layout = QVBoxLayout(backup_card)
        backup_layout.setContentsMargins(18, 16, 18, 16)
        backup_layout.setSpacing(8)
        backup_title = QLabel("تهیه نسخه پشتیبان")
        backup_title.setObjectName("settingsCardTitle")
        backup_layout.addWidget(backup_title)
        backup_description = QLabel(
            "یک کپی سالم از دیتابیس فعلی ذخیره می‌کند؛ شامل اطلاعات دستی و داده‌های مرجع Excel."
        )
        backup_description.setObjectName("settingsCardDescription")
        backup_description.setWordWrap(True)
        backup_layout.addWidget(backup_description)
        backup_layout.addStretch()
        backup_button = QPushButton("تهیه نسخه پشتیبان از دیتابیس")
        backup_button.setObjectName("secondaryAction")
        backup_button.setToolTip("ذخیره یک نسخه مستقل از دیتابیس فعلی")
        backup_button.clicked.connect(self.backup_database)
        backup_layout.addWidget(backup_button, 0, Qt.AlignRight)
        safety_cards.addWidget(backup_card, 1)

        restore_card = QFrame()
        restore_card.setObjectName("restoreCard")
        restore_card.setMinimumHeight(168)
        restore_layout = QVBoxLayout(restore_card)
        restore_layout.setContentsMargins(18, 16, 18, 16)
        restore_layout.setSpacing(8)
        restore_title = QLabel("بازیابی نسخه پشتیبان")
        restore_title.setObjectName("settingsCardTitle")
        restore_layout.addWidget(restore_title)
        restore_description = QLabel(
            "دیتابیس فعال با فایل انتخاب‌شده جایگزین می‌شود. پیش از جایگزینی، "
            "نسخه ایمنی خودکار از اطلاعات فعلی ساخته خواهد شد."
        )
        restore_description.setObjectName("settingsCardDescription")
        restore_description.setWordWrap(True)
        restore_layout.addWidget(restore_description)
        restore_layout.addStretch()
        restore_button = QPushButton("انتخاب فایل و بازیابی")
        restore_button.setObjectName("dangerAction")
        restore_button.setToolTip(
            "این عملیات دیتابیس فعال را جایگزین می‌کند و نیازمند تأیید نهایی است"
        )
        restore_button.clicked.connect(self.restore_database)
        restore_layout.addWidget(restore_button, 0, Qt.AlignRight)
        safety_cards.addWidget(restore_card, 1)

        layout.addLayout(safety_cards)
        layout.addStretch()

dStretch()

    def backup_database(self):
        source = Path(DB_PATH)
        if not source.exists():
            QMessageBox.warning(self, "نسخه پشتیبان", "فایل دیتابیس هنوز ایجاد نشده است.")
            return
        destination, _filter = QFileDialog.getSaveFileName(
            self,
            "ذخیره نسخه پشتیبان دیتابیس",
            str(Path.home() / "metro-project-control-backup.db"),
            "SQLite database (*.db)",
        )
        if not destination:
            return
        target = Path(destination)
        if target.resolve() == source.resolve():
            QMessageBox.warning(self, "مسیر نامعتبر", "مسیر نسخه پشتیبان نباید با فایل دیتابیس اصلی یکسان باشد.")
            return
        if target.suffix.lower() != ".db":
            target = target.with_suffix(".db")
        try:
            backup_path = create_database_backup(source, target)
        except (OSError, sqlite3.Error, ValueError) as error:
            QMessageBox.critical(self, "خطای نسخه پشتیبان", str(error))
            return
        QMessageBox.information(
            self,
            "نسخه پشتیبان",
            f"نسخه پشتیبان سالم ذخیره شد:\n{backup_path}",
        )

    def restore_database(self):
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "انتخاب نسخه پشتیبان دیتابیس",
            str(Path.home()),
            "SQLite database (*.db *.sqlite *.sqlite3)",
        )
        if not path:
            return

        answer = QMessageBox.question(
            self,
            "تأیید بازیابی دیتابیس",
            "با ادامه عملیات، اطلاعات دیتابیس فعال با نسخه پشتیبان جایگزین می‌شود.\n"
            "ابتدا سلامت و ساختار فایل بررسی خواهد شد و از دیتابیس فعلی "
            "یک نسخه ایمنی خودکار تهیه می‌شود.\n\n"
            f"فایل انتخاب‌شده:\n{path}\n\nآیا بازیابی انجام شود؟",
            QMessageBox.Yes | QMessageBox.No,
            QMessageBox.No,
        )
        if answer != QMessageBox.Yes:
            return

        try:
            safety_backup = restore_database_from_backup(path, DB_PATH)
        except (OSError, sqlite3.Error, ValueError) as error:
            QMessageBox.critical(self, "خطای بازیابی دیتابیس", str(error))
            return

        self.imported_callback()
        details = (
            f"دیتابیس با موفقیت بازیابی شد.\n\nنسخه ایمنی اطلاعات قبلی:\n{safety_backup}"
            if safety_backup
            else "دیتابیس با موفقیت بازیابی شد. دیتابیس قبلی وجود نداشت."
        )
        QMessageBox.information(self, "بازیابی دیتابیس", details)

    def import_excel(self):
        path, _filter = QFileDialog.getOpenFileName(
            self,
            "انتخاب فایل Excel",
            str(Path.home()),
            "Excel (*.xlsx *.xlsm)",
        )
        if not path:
            return
        try:
            from imports.import_excel import import_workbook

            report = import_workbook(path)
        except (
            OSError,
            ValueError,
            KeyError,
            sqlite3.Error,
            InvalidFileException,
            zipfile.BadZipFile,
        ) as error:
            QMessageBox.critical(self, "خطای ورود اطلاعات", str(error))
            return

        summary = (
            f"پروژه: {report.get('project', 'نامشخص')}\n\n"
            "رکوردهای Excel موجود پس از ورود:\n"
            f"• فعالیت‌ها: {report.get('activities', 0)}\n"
            f"• ردیف‌های پیشرفت فیزیکی: {report.get('physical_rows', 0)}\n"
            f"• منابع: {report.get('resources', 0)}\n"
            f"• دوره‌های منابع: {report.get('resource_periods', 0)}\n"
            f"• ریسک‌ها: {report.get('risks', 0)}\n"
            f"• ردیف‌های درآمد مرجع Excel: {report.get('revenue_rows', 0)}\n"
            f"• ردیف‌های هزینه مرجع Excel: {report.get('cost_rows', 0)}\n"
            f"• درآمدهای متصل به فعالیت: {report.get('activity_revenue_rows', 0)}\n"
            f"• درآمد فعالیتی بدون تطبیق: {report.get('unmatched_activity_revenue_rows', 0)} ردیف؛ "
            f"{report.get('unmatched_activity_revenue_amount', 0):,.0f} ریال (خارج از درآمد تأییدشده)\n"
            f"• درآمدهای مرجع بدون تخصیص: {report.get('unallocated_excel_revenue_rows', 0)} ردیف\n"
            f"• هزینه‌های مرجع بدون تخصیص: {report.get('unallocated_excel_cost_rows', 0)} ردیف\n"
            f"• موارد نیازمند بررسی: {len(report.get('warnings', []))}"
        )
        warnings = report.get("warnings", [])
        if warnings:
            details = "\n\n".join(
                f"• {item['title']}: {item['detail']}" for item in warnings[:8]
            )
            if len(warnings) > 8:
                details += f"\n\nو {len(warnings) - 8} مورد دیگر."
            QMessageBox.warning(
                self,
                "ورود Excel با موارد نیازمند بررسی",
                summary + "\n\nموارد مهم:\n" + details,
            )
        else:
            QMessageBox.information(self, "گزارش ورود Excel", summary)
        self.imported_callback()
