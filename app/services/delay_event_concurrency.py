"""Conservative screening for overlapping documented delay events.

This module identifies time overlap and compares each event's independent TIA
result. It deliberately does not add individual delay days or infer contractual
concurrency/responsibility. A combined fragnet analysis is a separate step.
"""
from __future__ import annotations

import sqlite3
from datetime import date, timedelta

from app.services.delay_event_impact import analyze_delay_event_impact
from app.services.work_calendar import parse_date


def _overlap_windows(events: list[dict]) -> list[dict]:
    """Return inclusive date windows where at least two events are active."""
    boundaries = set()
    for event in events:
        boundaries.add(event["period_start"])
        boundaries.add(event["period_end"] + timedelta(days=1))

    ordered = sorted(boundaries)
    windows = []
    for index in range(len(ordered) - 1):
        window_start = ordered[index]
        window_end = ordered[index + 1] - timedelta(days=1)
        active = sorted(
            event["id"]
            for event in events
            if event["period_start"] <= window_start
            and event["period_end"] >= window_end
        )
        if len(active) < 2:
            continue
        if (
            windows
            and windows[-1]["event_ids"] == active
            and windows[-1]["end_date"] + timedelta(days=1) == window_start
        ):
            windows[-1]["end_date"] = window_end
            windows[-1]["calendar_days"] = (
                windows[-1]["end_date"] - windows[-1]["start_date"]
            ).days + 1
        else:
            windows.append({
                "start_date": window_start,
                "end_date": window_end,
                "calendar_days": (window_end - window_start).days + 1,
                "event_ids": active,
            })
    return windows


def analyze_delay_event_concurrency(
    conn: sqlite3.Connection,
    project_id: int,
    as_of: date | None = None,
) -> dict:
    """Identify overlapping event periods and assess whether schedule impact is comparable.

    Events with no end date are treated as ongoing through as_of. Pairwise
    isolated TIA results are shown only as independent scenario checks; they
    are never summed. Responsibility and entitlement are never inferred.
    """
    as_of = parse_date(as_of) or date.today()
    rows = conn.execute(
        """
        SELECT e.id, e.title, e.cause_category, e.responsible_party, e.status,
               e.affected_activity_id, a.title AS activity_title,
               e.start_date, e.end_date, e.assessed_impact_days,
               e.impact_baseline_id, b.name AS baseline_name,
               b.created_at AS baseline_created_at
        FROM delay_event AS e
        LEFT JOIN activity AS a ON a.id=e.affected_activity_id
        LEFT JOIN schedule_baseline AS b ON b.id=e.impact_baseline_id
        WHERE e.project_id=?
        ORDER BY e.start_date, e.id
        """,
        (project_id,),
    ).fetchall()

    events = []
    unresolved = []
    excluded_rejected = 0
    for row in rows:
        event = dict(row)
        if event["status"] == "ردشده":
            excluded_rejected += 1
            continue
        start = parse_date(event.get("start_date"))
        if start is None:
            unresolved.append({
                "event_id": event["id"],
                "title": event["title"],
                "reason": "تاریخ شروع رویداد ثبت نشده است.",
            })
            continue
        explicit_end = parse_date(event.get("end_date"))
        end = explicit_end or as_of
        if end < start:
            unresolved.append({
                "event_id": event["id"],
                "title": event["title"],
                "reason": "تاریخ پایان رویداد قبل از تاریخ شروع است.",
            })
            continue
        event.update({
            "period_start": start,
            "period_end": end,
            "open_ended": explicit_end is None,
        })
        events.append(event)

    windows = _overlap_windows(events)
    event_by_id = {event["id"]: event for event in events}
    report_cache = {}
    report_errors = {}

    def isolated_tia(event_id):
        if event_id not in report_cache and event_id not in report_errors:
            try:
                report_cache[event_id] = analyze_delay_event_impact(conn, int(event_id))
            except (ValueError, sqlite3.Error) as error:
                report_errors[event_id] = str(error)
        return report_cache.get(event_id)

    pairs = []
    for left_index, left in enumerate(events):
        for right in events[left_index + 1:]:
            overlap_start = max(left["period_start"], right["period_start"])
            overlap_end = min(left["period_end"], right["period_end"])
            if overlap_end < overlap_start:
                continue

            left_tia = isolated_tia(left["id"])
            right_tia = isolated_tia(right["id"])
            same_activity = (
                left["affected_activity_id"] is not None
                and left["affected_activity_id"] == right["affected_activity_id"]
            )
            same_baseline = (
                left["impact_baseline_id"] is not None
                and left["impact_baseline_id"] == right["impact_baseline_id"]
            )
            left_effect = (
                int(left_tia["net_project_impact_scheduled_days"])
                if left_tia is not None else None
            )
            right_effect = (
                int(right_tia["net_project_impact_scheduled_days"])
                if right_tia is not None else None
            )

            if left_tia is None or right_tia is None:
                classification = "INSUFFICIENT_DATA_FOR_TIA_COMPARISON"
                note = (
                    "برای حداقل یکی از رویدادها TIA مستقل قابل محاسبه نیست؛ "
                    "خط مبنا، فعالیت مرتبط و اثر ارزیابی‌شده را بررسی کنید."
                )
            elif same_activity:
                classification = "SAME_ACTIVITY_OVERLAP_REQUIRES_RECONCILIATION"
                note = (
                    "دو رویداد روی یک فعالیت و در بازه زمانی هم‌پوشان ثبت شده‌اند. "
                    "بدون تفکیک روزهای اثر و مستندات، جمع‌کردن مدت آن‌ها مجاز نیست."
                )
            elif not same_baseline:
                classification = "NON_COMPARABLE_BASELINES"
                note = (
                    "رویدادها از خط مبناهای متفاوت استفاده می‌کنند؛ "
                    "مقایسه مستقیم اثرات منفرد برای نتیجه‌گیری درباره هم‌زمانی معتبر نیست."
                )
            elif left_effect > 0 and right_effect > 0:
                classification = "POTENTIAL_CONCURRENT_SCHEDULE_IMPACT"
                note = (
                    "هر دو TIA مستقل روی پایان پروژه اثر مثبت نشان می‌دهند و بازه وقوعشان هم‌پوشان است. "
                    "این فقط نشانه نیاز به تحلیل ترکیبیِ زمان‌مند است؛ روزهای دو رویداد با هم جمع نمی‌شوند."
                )
            elif left_effect > 0 or right_effect > 0:
                classification = "ONLY_ONE_INDEPENDENT_PROJECT_FINISH_EFFECT"
                note = (
                    "فقط یکی از دو TIA مستقل اثر مثبت بر پایان پروژه نشان می‌دهد؛ "
                    "هم‌پوشانی زمانی به‌تنهایی اثر تأخیری مشترک را اثبات نمی‌کند."
                )
            else:
                classification = "NO_INDEPENDENT_PROJECT_FINISH_DELAY_IDENTIFIED"
                note = (
                    "در TIAهای مستقل، اثر خالص مثبت بر پایان پروژه شناسایی نشده است؛ "
                    "این نتیجه جایگزین بررسی شواهد و به‌روزرسانی‌های برنامه نیست."
                )

            pairs.append({
                "event_a_id": left["id"],
                "event_a_title": left["title"],
                "event_a_activity": left["activity_title"],
                "event_a_responsible_party": left["responsible_party"],
                "event_b_id": right["id"],
                "event_b_title": right["title"],
                "event_b_activity": right["activity_title"],
                "event_b_responsible_party": right["responsible_party"],
                "overlap_start": overlap_start,
                "overlap_end": overlap_end,
                "overlap_calendar_days": (overlap_end - overlap_start).days + 1,
                "same_affected_activity": same_activity,
                "same_baseline": same_baseline,
                "event_a_tia_days": left_effect,
                "event_b_tia_days": right_effect,
                "event_a_tia_error": report_errors.get(left["id"]),
                "event_b_tia_error": report_errors.get(right["id"]),
                "classification": classification,
                "note": note,
            })

    for window in windows:
        window["events"] = [
            {
                "id": event_by_id[event_id]["id"],
                "title": event_by_id[event_id]["title"],
                "activity_title": event_by_id[event_id]["activity_title"],
            }
            for event_id in window["event_ids"]
        ]

    return {
        "project_id": project_id,
        "as_of": as_of,
        "event_count": len(events),
        "overlap_pair_count": len(pairs),
        "overlap_window_count": len(windows),
        "excluded_rejected_count": excluded_rejected,
        "unresolved_events": unresolved,
        "overlap_windows": windows,
        "pairs": pairs,
        "responsibility_assessment": "NOT_ASSESSED",
        "qualification": (
            "این گزارش غربالگری هم‌پوشانی زمانی و مقایسه TIAهای مستقل است. "
            "اثرهای منفرد با هم جمع نمی‌شوند و این گزارش به‌تنهایی تأخیر هم‌زمان، "
            "مسئولیت قراردادی یا استحقاق تمدید مدت را اثبات نمی‌کند. "
            "برای نتیجه نهایی باید به‌روزرسانی برنامه در هر پنجره، فرگنت فعالیت‌ها، "
            "شناوری قابل اعمال و مستندات همان بازه بررسی شود."
        ),
    }
