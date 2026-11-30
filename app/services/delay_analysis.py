"""Project delay exposure analysis against an immutable approved baseline.

This service reports schedule variance and operational signals. It deliberately
does not assign contractual responsibility to the contractor or the employer.
"""
from __future__ import annotations

import sqlite3
from datetime import date

from app.services.dynamic_critical_path import calculate_dynamic_critical_path
from app.services.schedule_analysis import analyze_critical_path
from app.services.work_calendar import day_index, parse_date


def analyze_project_delay(
    conn: sqlite3.Connection,
    baseline_id: int,
    as_of: date | None = None,
) -> dict:
    """Compare the live dynamic forecast with one immutable schedule baseline.

    Positive activity variance means the current projected/actual finish is
    later than the approved baseline finish. Float consumption is reported as
    an indicator, not as an additive allocation of project delay.
    """
    as_of = parse_date(as_of) or date.today()
    baseline = conn.execute(
        "SELECT id, project_id, name, created_at FROM schedule_baseline WHERE id=?",
        (baseline_id,),
    ).fetchone()
    if baseline is None:
        raise ValueError("Schedule baseline not found.")

    project_id = int(baseline["project_id"])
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
        raise ValueError("The selected baseline contains no activity snapshots.")

    baseline_dependencies = [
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
    baseline_holidays = [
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
            "row_no": row["row_no"],
            "title": row["title"],
            "start_date": row["start_date"],
            "finish_date": row["finish_date"],
            "duration_days": row["duration_days"],
        }
        for row in snapshots
    ]
    baseline_cpm = analyze_critical_path(
        baseline_activities,
        baseline_dependencies,
        holidays=baseline_holidays,
    )
    if baseline_cpm.get("cycle"):
        return {
            "baseline_id": baseline_id,
            "baseline_name": baseline["name"],
            "as_of": as_of,
            "cycle": baseline_cpm["cycle"],
            "cycle_titles": baseline_cpm.get("cycle_titles", []),
            "activities": [],
            "project_finish_indeterminate": True,
            "responsibility_assessment": "NOT_ASSESSED",
        }

    dynamic = calculate_dynamic_critical_path(
        conn, project_id=project_id, as_of=as_of
    )
    if dynamic.get("cycle"):
        return {
            "baseline_id": baseline_id,
            "baseline_name": baseline["name"],
            "as_of": as_of,
            "cycle": dynamic["cycle"],
            "cycle_titles": dynamic.get("cycle_titles", []),
            "activities": [],
            "project_finish_indeterminate": True,
            "responsibility_assessment": "NOT_ASSESSED",
        }

    baseline_finish = max(
        (parse_date(row["finish_date"]) for row in snapshots),
        default=None,
    )
    baseline_network_finish = max(
        (parse_date(row.get("earliest_finish")) for row in baseline_cpm.get("activities", [])),
        default=None,
    )
    baseline_by_id = {row["activity_id"]: row for row in snapshots}
    baseline_cpm_by_id = {
        row["id"]: row for row in baseline_cpm.get("activities", [])
    }
    dynamic_by_id = {row["id"]: row for row in dynamic.get("activities", [])}

    results = []
    for activity_id, live in dynamic_by_id.items():
        snapshot = baseline_by_id.get(activity_id)
        if snapshot is None:
            results.append({
                **live,
                "baseline_start": None,
                "baseline_finish": None,
                "baseline_total_float_days": None,
                "finish_variance_calendar_days": None,
                "float_consumed_days": None,
                "remaining_baseline_float_days": None,
                "delay_signal": "ADDED_AFTER_BASELINE",
                "potential_project_impact": bool(live.get("critical") or live.get("critical_candidate")),
                "baseline_critical": False,
                "responsibility_assessment": "NOT_ASSESSED",
            })
            continue

        baseline_activity_finish = parse_date(snapshot["finish_date"])
        forecast_finish = parse_date(live.get("earliest_finish"))
        actual_finish = parse_date(live.get("actual_finish"))
        comparison_finish = actual_finish if live.get("forecast_status") == "COMPLETED" else forecast_finish
        variance_calendar = (
            (comparison_finish - baseline_activity_finish).days
            if comparison_finish and baseline_activity_finish else None
        )
        variance_workdays = (
            day_index(baseline_activity_finish, comparison_finish, baseline_holidays)
            if comparison_finish and baseline_activity_finish else None
        )
        baseline_float = baseline_cpm_by_id.get(activity_id, {}).get("total_float_days")
        float_consumed = max(0, variance_workdays) if variance_workdays is not None else None
        remaining_float = (
            baseline_float - float_consumed
            if baseline_float is not None and float_consumed is not None else None
        )
        baseline_critical = bool(
            baseline_cpm_by_id.get(activity_id, {}).get("critical")
        )

        if live.get("forecast_status") == "NOT_STARTED_OVERDUE":
            signal = "NOT_STARTED_OVERDUE"
        elif live.get("uncertain") or comparison_finish is None:
            signal = "FORECAST_UNCERTAIN"
        elif variance_calendar is not None and variance_calendar > 0:
            if live.get("forecast_status") == "COMPLETED":
                signal = "COMPLETED_LATE"
            elif live.get("forecast_status") == "IN_PROGRESS":
                signal = "REMAINING_WORK_FORECAST_LATE"
            else:
                signal = "PROJECTED_FINISH_LATE"
        elif live.get("dependency_violations"):
            signal = "DEPENDENCY_SEQUENCE_WARNING"
        else:
            signal = "NO_FINISH_DELAY_IDENTIFIED"

        results.append({
            **live,
            "baseline_start": parse_date(snapshot["start_date"]),
            "baseline_finish": baseline_activity_finish,
            "baseline_total_float_days": baseline_float,
            "baseline_critical": baseline_critical,
            "finish_variance_calendar_days": variance_calendar,
            "finish_variance_workdays": variance_workdays,
            "float_consumed_days": float_consumed,
            "remaining_baseline_float_days": remaining_float,
            "delay_signal": signal,
            "potential_project_impact": bool(
                live.get("critical")
                or live.get("critical_candidate")
                or (remaining_float is not None and remaining_float <= 0)
            ),
            "responsibility_assessment": "NOT_ASSESSED",
        })

    for activity_id, snapshot in baseline_by_id.items():
        if activity_id in dynamic_by_id:
            continue
        results.append({
            "id": activity_id,
            "row_no": snapshot["row_no"],
            "title": snapshot["title"],
            "forecast_status": "REMOVED",
            "baseline_start": parse_date(snapshot["start_date"]),
            "baseline_finish": parse_date(snapshot["finish_date"]),
            "baseline_total_float_days": baseline_cpm_by_id.get(activity_id, {}).get("total_float_days"),
            "baseline_critical": bool(baseline_cpm_by_id.get(activity_id, {}).get("critical")),
            "finish_variance_calendar_days": None,
            "finish_variance_workdays": None,
            "float_consumed_days": None,
            "remaining_baseline_float_days": None,
            "delay_signal": "REMOVED_AFTER_BASELINE",
            "potential_project_impact": bool(baseline_cpm_by_id.get(activity_id, {}).get("critical")),
            "responsibility_assessment": "NOT_ASSESSED",
        })

    project_delay_events = [
        dict(row)
        for row in conn.execute(
            """
            SELECT id, title, description, cause_category, responsible_party,
                   affected_activity_id, start_date, end_date, notice_date,
                   notice_reference, evidence_reference, claimed_impact_days,
                   assessed_impact_days, approved_eot_days, status
            FROM delay_event
            WHERE project_id=?
            ORDER BY start_date, id
            """,
            (project_id,),
        ).fetchall()
    ]
    events_by_activity = {}
    for event in project_delay_events:
        activity_id = event.get("affected_activity_id")
        if activity_id is not None:
            events_by_activity.setdefault(int(activity_id), []).append(event)
    for item in results:
        item["delay_events"] = events_by_activity.get(int(item["id"]), [])

    known_finish = parse_date(dynamic.get("known_project_finish"))
    project_finish = parse_date(dynamic.get("project_finish"))
    project_variance = (
        (project_finish - baseline_finish).days
        if project_finish and baseline_finish else None
    )
    known_variance = (
        (known_finish - baseline_finish).days
        if known_finish and baseline_finish else None
    )
    delayed = [
        row for row in results
        if row.get("finish_variance_calendar_days") is not None
        and row["finish_variance_calendar_days"] > 0
    ]
    delayed.sort(
        key=lambda row: row["finish_variance_calendar_days"],
        reverse=True,
    )

    return {
        "baseline_id": baseline_id,
        "baseline_name": baseline["name"],
        "as_of": as_of,
        "baseline_project_finish": baseline_finish,
        "baseline_network_finish": baseline_network_finish,
        "project_finish": project_finish,
        "known_project_finish": known_finish,
        "project_finish_variance_calendar_days": project_variance,
        "known_project_finish_variance_calendar_days": known_variance,
        "project_finish_indeterminate": bool(dynamic.get("project_finish_indeterminate")),
        "critical_activity_ids": dynamic.get("critical_activity_ids", []),
        "uncertain_activity_ids": dynamic.get("uncertain_activity_ids", []),
        "dependency_violations": dynamic.get("dependency_violations", []),
        "activities": results,
        "delayed_activities": delayed,
        "delay_events": project_delay_events,
        "responsibility_assessment": "NOT_ASSESSED",
        "responsibility_note": (
            "Schedule variance is not a contractual responsibility finding. "
            "Contractor/employer attribution requires documented responsibility, "
            "cause, notice, and approved extension records."
        ),
    }
