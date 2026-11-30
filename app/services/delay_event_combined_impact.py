"""Combined TIA scenario for overlapping, independently assessed delay events.

The current data model assigns one impacted activity to each event. This
service combines distinct activity impacts on one immutable pre-window
schedule snapshot. Events assigned to the same activity are rejected because
the model does not yet contain a multi-activity fragnet or event-day allocation.
"""
from __future__ import annotations

import math
import sqlite3
from datetime import date

from app.services.delay_event_impact import analyze_delay_event_impact
from app.services.schedule_analysis import analyze_critical_path
from app.services.work_calendar import (
    day_index,
    normalize_workday,
    parse_date,
    shift_days,
)


def analyze_delay_event_combined_impact(
    conn: sqlite3.Connection,
    event_ids: list[int] | tuple[int, ...],
    as_of: date | None = None,
) -> dict:
    """Apply selected overlapping events simultaneously to one common baseline.

    All events must belong to one project, use the same baseline captured
    before the earliest event, have a positive assessed impact, overlap on at
    least one common calendar date, and target distinct baseline activities.
    Individual TIA results are shown for comparison but never added as the
    combined result.
    """
    as_of = parse_date(as_of) or date.today()
    try:
        ids = [int(value) for value in event_ids]
    except (TypeError, ValueError) as error:
        raise ValueError("شناسه رویدادها معتبر نیست.") from error
    if len(ids) < 2:
        raise ValueError("برای تحلیل ترکیبی، حداقل دو رویداد انتخاب کنید.")
    if len(set(ids)) != len(ids):
        raise ValueError("شناسه یک رویداد بیش از یک بار انتخاب شده است.")

    placeholders = ",".join("?" for _ in ids)
    records = [
        dict(row)
        for row in conn.execute(
            f"""
            SELECT e.*, p.name AS project_name,
                   b.name AS baseline_name,
                   b.created_at AS baseline_created_at,
                   b.project_id AS baseline_project_id,
                   a.title AS affected_activity_title
            FROM delay_event AS e
            LEFT JOIN project AS p ON p.id=e.project_id
            LEFT JOIN schedule_baseline AS b ON b.id=e.impact_baseline_id
            LEFT JOIN activity AS a ON a.id=e.affected_activity_id
            WHERE e.id IN ({placeholders})
            """,
            ids,
        ).fetchall()
    ]
    by_id = {int(row["id"]): row for row in records}
    missing = [event_id for event_id in ids if event_id not in by_id]
    if missing:
        raise ValueError("یک یا چند رویداد انتخاب‌شده پیدا نشد: " + ", ".join(map(str, missing)))
    events = [by_id[event_id] for event_id in ids]

    project_ids = {int(event["project_id"]) for event in events}
    if len(project_ids) != 1:
        raise ValueError("رویدادها باید متعلق به یک پروژه باشند.")
    if any(event["status"] == "ردشده" for event in events):
        raise ValueError("رویداد ردشده در تحلیل ترکیبی قابل استفاده نیست.")

    periods = []
    for event in events:
        start = parse_date(event.get("start_date"))
        end = parse_date(event.get("end_date")) or as_of
        if start is None:
            raise ValueError(f"تاریخ شروع رویداد «{event['title']}» ثبت نشده است.")
        if end < start:
            raise ValueError(f"بازه زمانی رویداد «{event['title']}» معتبر نیست.")
        periods.append((start, end))
    overlap_start = max(start for start, _end in periods)
    overlap_end = min(end for _start, end in periods)
    if overlap_end < overlap_start:
        raise ValueError(
            "رویدادهای انتخاب‌شده بازه هم‌پوشانی مشترک ندارند؛ "
            "آن‌ها را در پنجره‌های زمانی جداگانه تحلیل کنید."
        )

    baseline_ids = {event["impact_baseline_id"] for event in events}
    if None in baseline_ids or len(baseline_ids) != 1:
        raise ValueError(
            "همه رویدادها باید از یک خط مبنای به‌روزرسانی‌شده مشترک استفاده کنند."
        )
    baseline_id = int(next(iter(baseline_ids)))
    baseline_projects = {event["baseline_project_id"] for event in events}
    if baseline_projects != project_ids:
        raise ValueError("خط مبنا باید متعلق به همان پروژه رویدادها باشد.")
    baseline_created = str(events[0]["baseline_created_at"] or "")[:10]
    earliest_event_start = min(start for start, _end in periods)
    if not baseline_created or baseline_created >= earliest_event_start.isoformat():
        raise ValueError(
            "خط مبنای مشترک باید پیش از شروع زودترین رویداد انتخاب‌شده ثبت شده باشد."
        )

    target_ids = []
    applied_events = []
    for event in events:
        if event["affected_activity_id"] is None:
            raise ValueError(f"رویداد «{event['title']}» فعالیت مرتبط ندارد.")
        target_id = int(event["affected_activity_id"])
        target_ids.append(target_id)
        assessed = event["assessed_impact_days"]
        if assessed is None or float(assessed) <= 0 or not math.isfinite(float(assessed)):
            raise ValueError(
                f"اثر زمانی ارزیابی‌شده رویداد «{event['title']}» باید عددی مثبت و محدود باشد."
            )
        mode = str(event.get("impact_mode") or "DURATION_EXTENSION")
        if mode not in {"DURATION_EXTENSION", "START_DELAY"}:
            raise ValueError(f"مکانیزم اثر رویداد «{event['title']}» پشتیبانی نمی‌شود.")
        applied_days = int(math.ceil(float(assessed)))
        applied_events.append({
            "event_id": int(event["id"]),
            "title": event["title"],
            "activity_id": target_id,
            "activity_title": event["affected_activity_title"] or str(target_id),
            "assessed_impact_days": float(assessed),
            "applied_impact_days": applied_days,
            "impact_mode": mode,
            "impact_mode_label": (
                "تعویق شروع فعالیت" if mode == "START_DELAY" else "افزایش مدت فعالیت"
            ),
            "responsible_party": event["responsible_party"],
            "cause_category": event["cause_category"],
            "start_date": parse_date(event["start_date"]),
            "end_date": parse_date(event["end_date"]),
        })

    if len(set(target_ids)) != len(target_ids):
        repeated = sorted({target for target in target_ids if target_ids.count(target) > 1})
        repeated_titles = [
            event["affected_activity_title"] or str(target)
            for event in events
            if int(event["affected_activity_id"]) in repeated
        ]
        raise ValueError(
            "چند رویداد هم‌زمان به یک فعالیت متصل شده‌اند. "
            "برای جلوگیری از دوباره‌شماری، این سناریو تا زمان تفکیک سهم روزهای اثر "
            "یا ثبت فرگنت مستقل قابل محاسبه نیست. فعالیت‌های تکراری: "
            + "، ".join(dict.fromkeys(repeated_titles))
        )

    snapshots = [
        dict(row)
        for row in conn.execute(
            """
            SELECT activity_id, row_no, title, start_date, finish_date, duration_days
            FROM schedule_baseline_activity
            WHERE baseline_id=?
            ORDER BY row_no, activity_id
            """,
            (baseline_id,),
        ).fetchall()
    ]
    if not snapshots:
        raise ValueError("خط مبنای مشترک فاقد فعالیت است.")
    snapshot_by_id = {int(row["activity_id"]): row for row in snapshots}
    missing_targets = [target for target in target_ids if target not in snapshot_by_id]
    if missing_targets:
        raise ValueError(
            "یک یا چند فعالیت متأثر در خط مبنای مشترک وجود ندارند: "
            + ", ".join(map(str, missing_targets))
        )

    dependencies = [
        dict(row)
        for row in conn.execute(
            """
            SELECT activity_id, predecessor_activity_id, relation_type, lag_days
            FROM schedule_baseline_dependency
            WHERE baseline_id=?
            """,
            (baseline_id,),
        ).fetchall()
    ]
    holidays = [
        row["holiday_date"]
        for row in conn.execute(
            """
            SELECT holiday_date FROM schedule_baseline_holiday
            WHERE baseline_id=? ORDER BY holiday_date
            """,
            (baseline_id,),
        ).fetchall()
    ]

    baseline_activities = [
        {
            "id": row["activity_id"],
            "title": row["title"],
            "start_date": row["start_date"],
            "duration_days": int(row["duration_days"]),
        }
        for row in snapshots
    ]
    impacts_by_activity = {
        event["activity_id"]: event for event in applied_events
    }
    combined_activities = []
    for raw in baseline_activities:
        item = dict(raw)
        impact = impacts_by_activity.get(int(item["id"]))
        if impact is not None:
            if impact["impact_mode"] == "DURATION_EXTENSION":
                item["duration_days"] += impact["applied_impact_days"]
            else:
                normalized_start = normalize_workday(item["start_date"], holidays)
                item["start_date"] = shift_days(
                    normalized_start, impact["applied_impact_days"], holidays
                ).isoformat()
        combined_activities.append(item)

    baseline_cpm = analyze_critical_path(
        baseline_activities, dependencies, holidays=holidays
    )
    combined_cpm = analyze_critical_path(
        combined_activities, dependencies, holidays=holidays
    )
    if baseline_cpm.get("cycle") or combined_cpm.get("cycle"):
        raise ValueError("در روابط خط مبنای مشترک چرخه وجود دارد.")

    baseline_by_id = {row["id"]: row for row in baseline_cpm["activities"]}
    combined_by_id = {row["id"]: row for row in combined_cpm["activities"]}
    baseline_finish = max(
        (parse_date(row.get("earliest_finish")) for row in baseline_cpm["activities"]),
        default=None,
    )
    combined_finish = max(
        (parse_date(row.get("earliest_finish")) for row in combined_cpm["activities"]),
        default=None,
    )
    if baseline_finish is None or combined_finish is None:
        raise ValueError("پایان شبکه در سناریوی مشترک قابل محاسبه نیست.")

    combined_scheduled_days = day_index(baseline_finish, combined_finish, holidays)
    combined_calendar_days = (combined_finish - baseline_finish).days

    individual_results = []
    for event in events:
        individual = analyze_delay_event_impact(conn, int(event["id"]))
        individual_results.append({
            "event_id": int(event["id"]),
            "title": event["title"],
            "activity_title": event["affected_activity_title"] or "—",
            "applied_impact_days": individual["applied_impact_days"],
            "individual_net_project_impact_days": int(
                individual["net_project_impact_scheduled_days"]
            ),
            "individual_project_finish": individual["impacted_project_finish"],
            "impact_mode_label": individual["impact_mode_label"],
        })

    individual_sum = sum(
        item["individual_net_project_impact_days"] for item in individual_results
    )
    largest_individual = max(
        (item["individual_net_project_impact_days"] for item in individual_results),
        default=0,
    )
    activity_impacts = []
    for activity_id, before in baseline_by_id.items():
        after = combined_by_id[activity_id]
        finish_shift = day_index(
            before["earliest_finish"], after["earliest_finish"], holidays
        )
        if finish_shift or bool(before["critical"]) != bool(after["critical"]):
            impact = impacts_by_activity.get(int(activity_id))
            activity_impacts.append({
                "activity_id": activity_id,
                "title": before["title"],
                "event_title": impact["title"] if impact else None,
                "before_finish": before["earliest_finish"],
                "after_finish": after["earliest_finish"],
                "finish_shift_days": finish_shift,
                "critical_before": bool(before["critical"]),
                "critical_after": bool(after["critical"]),
            })

    before_critical = set(baseline_cpm.get("critical_activity_ids", []))
    after_critical = set(combined_cpm.get("critical_activity_ids", []))
    return {
        "project_id": next(iter(project_ids)),
        "event_ids": ids,
        "events": applied_events,
        "overlap_start": overlap_start,
        "overlap_end": overlap_end,
        "overlap_calendar_days": (overlap_end - overlap_start).days + 1,
        "baseline_id": baseline_id,
        "baseline_name": events[0]["baseline_name"],
        "baseline_created_at": events[0]["baseline_created_at"],
        "pre_event_project_finish": baseline_finish,
        "combined_project_finish": combined_finish,
        "combined_net_project_impact_scheduled_days": combined_scheduled_days,
        "combined_net_project_impact_calendar_days": combined_calendar_days,
        "total_applied_event_days": sum(
            event["applied_impact_days"] for event in applied_events
        ),
        "individual_results": individual_results,
        "sum_of_individual_project_impacts_days": individual_sum,
        "largest_individual_project_impact_days": largest_individual,
        "non_additive_difference_days": max(0, individual_sum - combined_scheduled_days),
        "additional_effect_beyond_largest_individual_days": max(
            0, combined_scheduled_days - largest_individual
        ),
        "critical_activity_ids_before": sorted(before_critical, key=str),
        "critical_activity_ids_after": sorted(after_critical, key=str),
        "newly_critical_activity_ids": sorted(after_critical - before_critical, key=str),
        "no_longer_critical_activity_ids": sorted(before_critical - after_critical, key=str),
        "activity_impacts": activity_impacts,
        "qualification": (
            "این تحلیل سناریویی، همه رویدادهای منتخب را هم‌زمان روی یک خط مبنای مشترک "
            "و فعالیت‌های متأثرِ متمایز اعمال می‌کند. اثر خالص از اجرای مجدد CPM روی شبکه "
            "ترکیبی به دست می‌آید؛ جمع اثرهای مستقل، نتیجه تحلیل ترکیبی نیست. اختلاف میان "
            "جمع اثرهای مستقل و اثر ترکیبی فقط شاخص غیرقابل‌جمع‌بودن آثار شبکه است و نباید "
            "به‌عنوان تعداد روزهای هم‌زمان یا شناوری جذب‌شده تفسیر شود. مدل فعلی برای چند "
            "رویداد روی یک فعالیت، فرگنت چندفعالیتی یا تخصیص روزهای اثر درون بازه کافی نیست. "
            "این گزارش مسئولیت قراردادی یا استحقاق تمدید مدت را تعیین نمی‌کند."
        ),
    }
