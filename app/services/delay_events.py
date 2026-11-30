"""Documented delay-event register with an append-only change history.

The register stores reported facts and assessments separately. It never
converts a selected responsible party or claimed impact into a legal finding.
"""
from __future__ import annotations

import json
import math
import sqlite3
from datetime import date

from app.services.dates import normalize_date


CAUSE_CATEGORIES = (
    "دسترسی به جبهه کار",
    "نقشه و طراحی",
    "ابلاغ و دستورکار",
    "تأمین مصالح",
    "تجهیزات و ماشین‌آلات",
    "تداخل با پیمانکاران دیگر",
    "مجوز و تأییدیه",
    "شرایط جوی و محیطی",
    "تأسیسات و معارض",
    "نیروی انسانی",
    "بهره‌وری و اجرا",
    "سایر",
)
RESPONSIBLE_PARTIES = (
    "نامشخص",
    "پیمانکار",
    "کارفرما",
    "مشاور",
    "شخص ثالث",
    "مشترک",
)
IMPACT_MODES = {
    "DURATION_EXTENSION": "افزایش مدت فعالیت",
    "START_DELAY": "تعویق شروع فعالیت",
}
EVENT_STATUSES = (
    "باز",
    "در دست بررسی",
    "مستندشده",
    "ردشده",
    "مختومه",
)


def _clean_date(value, field_name):
    if value in (None, ""):
        return None
    try:
        return normalize_date(value)
    except ValueError as exc:
        raise ValueError(f"تاریخ «{field_name}»: {exc}") from exc


def _validated_values(values):
    data = dict(values)
    data["title"] = str(data.get("title") or "").strip()
    if not data["title"]:
        raise ValueError("عنوان رویداد الزامی است.")

    data["description"] = str(data.get("description") or "").strip() or None
    data["assessment_notes"] = str(data.get("assessment_notes") or "").strip() or None
    data["cause_category"] = str(data.get("cause_category") or "").strip()
    if data["cause_category"] not in CAUSE_CATEGORIES:
        raise ValueError("دسته علت رویداد معتبر نیست.")

    data["responsible_party"] = str(data.get("responsible_party") or "نامشخص")
    if data["responsible_party"] not in RESPONSIBLE_PARTIES:
        raise ValueError("عامل منتسب معتبر نیست.")

    data["impact_mode"] = str(data.get("impact_mode") or "DURATION_EXTENSION")
    if data["impact_mode"] not in IMPACT_MODES:
        raise ValueError("نوع اثر زمانی رویداد معتبر نیست.")

    data["status"] = str(data.get("status") or "باز")
    if data["status"] not in EVENT_STATUSES:
        raise ValueError("وضعیت رویداد معتبر نیست.")

    for key, label in (
        ("start_date", "شروع رویداد"),
        ("end_date", "پایان رویداد"),
        ("notice_date", "تاریخ ابلاغ/اخطار"),
    ):
        data[key] = _clean_date(data.get(key), label)
    if data["start_date"] and data["end_date"] and data["end_date"] < data["start_date"]:
        raise ValueError("تاریخ پایان رویداد نمی‌تواند قبل از تاریخ شروع باشد.")
    if data["notice_date"] and data["start_date"] and data["notice_date"] < data["start_date"]:
        # Notices may precede the event (advance notice), so this is valid.
        pass

    for key in ("claimed_impact_days", "assessed_impact_days", "approved_eot_days"):
        value = data.get(key)
        if value in (None, ""):
            data[key] = None if key != "claimed_impact_days" else 0.0
        else:
            data[key] = float(value)
            if not math.isfinite(data[key]) or data[key] < 0:
                raise ValueError("تعداد روزها باید یک عدد محدود و غیرمنفی باشد.")

    activity_id = data.get("affected_activity_id")
    data["affected_activity_id"] = int(activity_id) if activity_id not in (None, "") else None
    baseline_id = data.get("impact_baseline_id")
    data["impact_baseline_id"] = int(baseline_id) if baseline_id not in (None, "") else None
    for key in ("notice_reference", "evidence_reference"):
        data[key] = str(data.get(key) or "").strip() or None
    return data


def _snapshot(conn: sqlite3.Connection, event_id: int) -> dict:
    row = conn.execute(
        "SELECT * FROM delay_event WHERE id=?", (event_id,)
    ).fetchone()
    if row is None:
        raise ValueError("رویداد تأخیر پیدا نشد.")
    return dict(row)


def _record_history(conn, event_id: int, action: str):
    snapshot = _snapshot(conn, event_id)
    conn.execute(
        """
        INSERT INTO delay_event_history(event_id, action, snapshot_json)
        VALUES(?,?,?)
        """,
        (event_id, action, json.dumps(snapshot, ensure_ascii=False, default=str)),
    )


def list_delay_events(conn, project_id: int) -> list[dict]:
    return [
        dict(row)
        for row in conn.execute(
            """
            SELECT e.*, a.row_no AS activity_row_no, a.title AS activity_title,
                   b.name AS impact_baseline_name, b.created_at AS impact_baseline_created_at
            FROM delay_event AS e
            LEFT JOIN activity AS a ON a.id=e.affected_activity_id
            LEFT JOIN schedule_baseline AS b ON b.id=e.impact_baseline_id
            WHERE e.project_id=?
            ORDER BY
                CASE e.status
                    WHEN 'باز' THEN 0
                    WHEN 'در دست بررسی' THEN 1
                    WHEN 'مستندشده' THEN 2
                    WHEN 'ردشده' THEN 3
                    ELSE 4
                END,
                e.start_date, e.id DESC
            """,
            (project_id,),
        ).fetchall()
    ]


def create_delay_event(conn, project_id: int, values: dict) -> int:
    data = _validated_values(values)
    if data["affected_activity_id"] is not None:
        activity = conn.execute(
            "SELECT id FROM activity WHERE id=? AND project_id=?",
            (data["affected_activity_id"], project_id),
        ).fetchone()
        if activity is None:
            raise ValueError("فعالیت انتخاب‌شده متعلق به این پروژه نیست.")

    if data["impact_baseline_id"] is not None:
        baseline = conn.execute(
            "SELECT id FROM schedule_baseline WHERE id=? AND project_id=?",
            (data["impact_baseline_id"], project_id),
        ).fetchone()
        if baseline is None:
            raise ValueError("خط مبنای انتخاب‌شده متعلق به این پروژه نیست.")

    keys = [
        "title", "description", "cause_category", "responsible_party",
        "affected_activity_id", "start_date", "end_date", "notice_date",
        "notice_reference", "evidence_reference", "claimed_impact_days",
        "assessed_impact_days", "approved_eot_days", "impact_baseline_id", "impact_mode", "status", "assessment_notes",
    ]
    cursor = conn.execute(
        f"INSERT INTO delay_event(project_id,{','.join(keys)}) "
        f"VALUES({','.join('?' for _ in range(len(keys) + 1))})",
        [project_id, *(data[key] for key in keys)],
    )
    event_id = int(cursor.lastrowid)
    _record_history(conn, event_id, "CREATED")
    conn.commit()
    return event_id


def update_delay_event(conn, project_id: int, event_id: int, values: dict) -> None:
    exists = conn.execute(
        "SELECT id FROM delay_event WHERE id=? AND project_id=?",
        (event_id, project_id),
    ).fetchone()
    if exists is None:
        raise ValueError("رویداد تأخیر متعلق به این پروژه نیست یا حذف شده است.")

    data = _validated_values(values)
    if data["affected_activity_id"] is not None:
        activity = conn.execute(
            "SELECT id FROM activity WHERE id=? AND project_id=?",
            (data["affected_activity_id"], project_id),
        ).fetchone()
        if activity is None:
            raise ValueError("فعالیت انتخاب‌شده متعلق به این پروژه نیست.")

    if data["impact_baseline_id"] is not None:
        baseline = conn.execute(
            "SELECT id FROM schedule_baseline WHERE id=? AND project_id=?",
            (data["impact_baseline_id"], project_id),
        ).fetchone()
        if baseline is None:
            raise ValueError("خط مبنای انتخاب‌شده متعلق به این پروژه نیست.")

    keys = [
        "title", "description", "cause_category", "responsible_party",
        "affected_activity_id", "start_date", "end_date", "notice_date",
        "notice_reference", "evidence_reference", "claimed_impact_days",
        "assessed_impact_days", "approved_eot_days", "impact_baseline_id", "impact_mode", "status", "assessment_notes",
    ]
    conn.execute(
        f"UPDATE delay_event SET {','.join(f'{key}=?' for key in keys)}, "
        "updated_at=CURRENT_TIMESTAMP WHERE id=? AND project_id=?",
        [*(data[key] for key in keys), event_id, project_id],
    )
    _record_history(conn, event_id, "UPDATED")
    conn.commit()


def list_delay_event_history(conn, project_id: int, event_id: int) -> list[dict]:
    exists = conn.execute(
        "SELECT id FROM delay_event WHERE id=? AND project_id=?",
        (event_id, project_id),
    ).fetchone()
    if exists is None:
        raise ValueError("رویداد تأخیر پیدا نشد.")
    rows = conn.execute(
        """
        SELECT h.id, h.action, h.snapshot_json, h.changed_at
        FROM delay_event_history AS h
        JOIN delay_event AS e ON e.id=h.event_id
        WHERE h.event_id=? AND e.project_id=?
        ORDER BY h.id
        """,
        (event_id, project_id),
    ).fetchall()
    return [dict(row) for row in rows]
