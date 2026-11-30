"""Simplified event-based Time Impact Analysis against a pre-event update.

This is a single-activity fragnet approximation: assessed event duration is
inserted into the selected affected activity and propagated through the
snapshot's dependency network. It is not a full contractual TIA when a
multi-activity fragnet or contemporaneous update is required.
"""
from __future__ import annotations

import math
import sqlite3

from app.services.schedule_analysis import analyze_critical_path
from app.services.work_calendar import day_index, normalize_workday, parse_date, shift_days


def analyze_delay_event_impact(conn: sqlite3.Connection, event_id: int) -> dict:
    event = conn.execute(
        """
        SELECT e.*, p.name AS project_name, b.name AS baseline_name,
               b.created_at AS baseline_created_at, b.project_id AS baseline_project_id
        FROM delay_event AS e
        LEFT JOIN project AS p ON p.id=e.project_id
        LEFT JOIN schedule_baseline AS b ON b.id=e.impact_baseline_id
        WHERE e.id=?
        """,
        (event_id,),
    ).fetchone()
    if event is None:
        raise ValueError("رویداد تأخیر پیدا نشد.")
    event = dict(event)

    if event["affected_activity_id"] is None:
        raise ValueError("برای تحلیل اثر زمانی، رویداد باید به یک فعالیت متصل باشد.")
    if event["impact_baseline_id"] is None:
        raise ValueError(
            "خط مبنای به‌روزرسانی‌شده بلافاصله پیش از وقوع رویداد انتخاب نشده است."
        )
    if event["baseline_project_id"] != event["project_id"]:
        raise ValueError("خط مبنای انتخاب‌شده متعلق به پروژه این رویداد نیست.")
    event_start = parse_date(event["start_date"])
    if event_start is None:
        raise ValueError("تاریخ شروع رویداد برای تحلیل اثر زمانی الزامی است.")
    baseline_created = str(event["baseline_created_at"] or "")[:10]
    if not baseline_created or baseline_created >= event_start.isoformat():
        raise ValueError(
            "خط مبنا باید پیش از تاریخ شروع رویداد ثبت شده باشد؛ "
            "خط مبنای اولیه یا پس از وقوع، جایگزین به‌روزرسانی پیش از رویداد نیست."
        )

    assessed_days = event["assessed_impact_days"]
    if assessed_days is None or float(assessed_days) <= 0:
        raise ValueError(
            "ابتدا اثر زمانی رویداد را در دفتر رویدادها ارزیابی و تعداد روزها را ثبت کنید."
        )
    applied_days = int(math.ceil(float(assessed_days)))
    if applied_days != float(assessed_days):
        rounding_note = (
            f"اثر ارزیابی‌شده {assessed_days:g} روز بوده و برای محاسبه شبکه "
            f"به {applied_days} روز برنامه‌ای گرد شده است."
        )
    else:
        rounding_note = "اثر ارزیابی‌شده بدون گرد کردن در شبکه برنامه اعمال شده است."

    baseline_id = int(event["impact_baseline_id"])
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
        raise ValueError("خط مبنای انتخاب‌شده فاقد فعالیت است.")

    target_id = int(event["affected_activity_id"])
    target = next((row for row in snapshots if int(row["activity_id"]) == target_id), None)
    if target is None:
        raise ValueError(
            "فعالیت مرتبط با رویداد در خط مبنای پیش از رویداد وجود ندارد."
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

    # Use the frozen snapshot's dates as the unimpacted update. Setting
    # finish_date=None makes the CPM engine honor the frozen duration_days.
    activities = [
        {
            "id": row["activity_id"],
            "title": row["title"],
            "start_date": row["start_date"],
            "duration_days": int(row["duration_days"]),
        }
        for row in snapshots
    ]
    impact_mode = str(event.get("impact_mode") or "DURATION_EXTENSION")
    if impact_mode not in {"DURATION_EXTENSION", "START_DELAY"}:
        raise ValueError("مکانیزم اثر زمانی این رویداد پشتیبانی نمی‌شود.")

    impacted_activities = []
    for row in activities:
        item = dict(row)
        if int(item["id"]) == target_id:
            if impact_mode == "DURATION_EXTENSION":
                item["duration_days"] += applied_days
            else:
                normalized_start = normalize_workday(item["start_date"], holidays)
                item["start_date"] = shift_days(
                    normalized_start, applied_days, holidays
                ).isoformat()
        impacted_activities.append(item)

    unimpacted = analyze_critical_path(
        activities, dependencies, holidays=holidays
    )
    impacted = analyze_critical_path(
        impacted_activities, dependencies, holidays=holidays
    )
    if unimpacted.get("cycle") or impacted.get("cycle"):
        raise ValueError("در روابط خط مبنای پیش از رویداد چرخه وجود دارد.")

    unimpacted_by_id = {row["id"]: row for row in unimpacted["activities"]}
    impacted_by_id = {row["id"]: row for row in impacted["activities"]}
    before_finish = max(
        (parse_date(row.get("earliest_finish")) for row in unimpacted["activities"]),
        default=None,
    )
    after_finish = max(
        (parse_date(row.get("earliest_finish")) for row in impacted["activities"]),
        default=None,
    )
    if before_finish is None or after_finish is None:
        raise ValueError("پایان شبکه در سناریوی قبل یا بعد از رویداد قابل محاسبه نیست.")

    net_scheduled_days = day_index(before_finish, after_finish, holidays)
    net_calendar_days = (after_finish - before_finish).days
    before_target = unimpacted_by_id[target_id]
    after_target = impacted_by_id[target_id]
    target_finish_shift = day_index(
        before_target["earliest_finish"], after_target["earliest_finish"], holidays
    )
    absorbed_days = max(0, applied_days - net_scheduled_days)

    before_critical = set(unimpacted.get("critical_activity_ids", []))
    after_critical = set(impacted.get("critical_activity_ids", []))
    newly_critical = sorted(after_critical - before_critical, key=str)
    no_longer_critical = sorted(before_critical - after_critical, key=str)

    activity_impacts = []
    for activity_id in unimpacted_by_id:
        before = unimpacted_by_id[activity_id]
        after = impacted_by_id[activity_id]
        shift = day_index(before["earliest_finish"], after["earliest_finish"], holidays)
        if shift or before["critical"] != after["critical"]:
            activity_impacts.append({
                "activity_id": activity_id,
                "title": before["title"],
                "before_finish": before["earliest_finish"],
                "after_finish": after["earliest_finish"],
                "finish_shift_days": shift,
                "critical_before": bool(before["critical"]),
                "critical_after": bool(after["critical"]),
            })

    return {
        "event_id": event_id,
        "event_title": event["title"],
        "event_start": event_start,
        "baseline_id": baseline_id,
        "baseline_name": event["baseline_name"],
        "baseline_created_at": event["baseline_created_at"],
        "affected_activity_id": target_id,
        "affected_activity_title": target["title"],
        "assessed_impact_days": float(assessed_days),
        "applied_impact_days": applied_days,
        "rounding_note": rounding_note,
        "pre_event_project_finish": before_finish,
        "impacted_project_finish": after_finish,
        "net_project_impact_scheduled_days": net_scheduled_days,
        "net_project_impact_calendar_days": net_calendar_days,
        "float_absorbed_days": absorbed_days,
        "affected_activity_finish_shift_days": target_finish_shift,
        "critical_activity_ids_before": sorted(before_critical, key=str),
        "critical_activity_ids_after": sorted(after_critical, key=str),
        "newly_critical_activity_ids": newly_critical,
        "no_longer_critical_activity_ids": no_longer_critical,
        "activity_impacts": activity_impacts,
        "impact_mode": impact_mode,
        "impact_mode_label": (
            "تعویق شروع فعالیت"
            if impact_mode == "START_DELAY"
            else "افزایش مدت فعالیت"
        ),
        "method": "SINGLE_ACTIVITY_IMPACT",
        "qualification": (
            "تحلیل سناریویی TIA بر مبنای یک خط مبنای به‌روزرسانی‌شده پیش از رویداد است. "
            f"اثر ارزیابی‌شده با روش «{'تعویق شروع فعالیت' if impact_mode == 'START_DELAY' else 'افزایش مدت فعالیت'}» "
            "روی فعالیت مرتبط اعمال شده است. "
            "برای رویدادهای دارای چند فعالیت، روابط پیچیده یا اثرات هم‌زمان، باید فرگنت مستقل "
            "و تحلیل هم‌زمانی تأخیرها تهیه شود. این محاسبه به‌تنهایی مسئولیت قراردادی یا "
            "استحقاق تمدید مدت را اثبات نمی‌کند."
        ),
    }
