"""Dynamic critical-path analysis based on actual progress and remaining work.

This module is deliberately read-only: it does not change the approved baseline,
activity dates, forecast_finish, or delay_days.
"""
from __future__ import annotations

import math
import sqlite3
from collections import defaultdict, deque
from datetime import date

from app.services.forecast import calculate_schedule
from app.services.work_calendar import (
    count_scheduled_days,
    day_index,
    finish_date,
    normalize_workday,
    parse_date,
    project_holidays,
    shift_days,
)


_RELATIONS = {
    "fs": "fs",
    "finish_to_start": "fs",
    "ss": "ss",
    "start_to_start": "ss",
    "ff": "ff",
    "finish_to_finish": "ff",
    "sf": "sf",
    "start_to_finish": "sf",
}
_UNKNOWN_STATUSES = {"NOT_STARTED_OVERDUE", "BLOCKED_BY_UNKNOWN_PREDECESSOR"}


def _planned_duration(row, holidays) -> int:
    start = parse_date(row["start_date"])
    finish = parse_date(row["finish_date"])
    if start is not None and finish is not None and finish >= start:
        return count_scheduled_days(start, finish, holidays)
    duration = int(row["duration_days"] or 0)
    if duration > 0:
        return duration
    quantity = max(0.0, float(row["quantity"] or 0))
    target = max(0.0, float(row["daily_target"] or 0))
    return max(1, math.ceil(quantity / target)) if target > 0 else 1


def _observed_rate(records, holidays, fallback):
    usable = [
        (parse_date(item["actual_date"]), max(0.0, float(item["quantity"] or 0)))
        for item in records
    ]
    usable = [(day, qty) for day, qty in usable if day is not None]
    productive = [(day, qty) for day, qty in usable if qty > 0]
    if productive:
        first = min(day for day, _ in productive)
        last = max(day for day, _ in usable)
        scheduled_days = count_scheduled_days(first, last, holidays)
        total = sum(qty for _, qty in usable)
        rate = total / scheduled_days if scheduled_days > 0 else 0.0
        if rate > 0:
            return rate
    return max(0.0, float(fallback or 0))


def _relation(raw):
    key = str(raw or "finish_to_start").lower().replace("-", "_")
    if key not in _RELATIONS:
        raise ValueError("unsupported dependency relation: " + key)
    return _RELATIONS[key]


def _topological_order(activities, dependencies):
    incoming = {key: [] for key in activities}
    outgoing = {key: [] for key in activities}
    indegree = {key: 0 for key in activities}
    for raw in dependencies:
        successor = raw["activity_id"]
        predecessor = raw["predecessor_activity_id"]
        if successor not in activities or predecessor not in activities:
            continue
        edge = {
            "predecessor": predecessor,
            "successor": successor,
            "relation": _relation(raw["relation_type"]),
            "lag": int(raw["lag_days"] or 0),
        }
        incoming[successor].append(edge)
        outgoing[predecessor].append(edge)
        indegree[successor] += 1

    def sort_key(key):
        row_no = activities[key]["row_no"]
        return (row_no is None, row_no if row_no is not None else 0, str(key))

    ready = sorted((key for key, value in indegree.items() if value == 0), key=sort_key)
    queue = deque(ready)
    order = []
    while queue:
        current = queue.popleft()
        order.append(current)
        for edge in outgoing[current]:
            successor = edge["successor"]
            indegree[successor] -= 1
            if indegree[successor] == 0:
                queue.append(successor)
                queue = deque(sorted(queue, key=sort_key))
    if len(order) != len(activities):
        cycle = [key for key, value in indegree.items() if value > 0]
        cycle.sort(key=sort_key)
        return order, incoming, outgoing, cycle
    return order, incoming, outgoing, []


def calculate_dynamic_critical_path(
    conn: sqlite3.Connection,
    project_id: int = 1,
    as_of: date | None = None,
) -> dict:
    """Calculate a remaining-work critical path without persisting any changes.

    Completed activities use their recorded actual finish as a milestone.
    In-progress activities use observed production to estimate remaining duration,
    anchored to the next project workday after the supplied as-of date (not the
    last actual date). Not-started activities retain a future baseline start or
    start no earlier than the next project workday. Unknown overdue work is kept
    out of the known network and propagated to unstarted successors.
    """
    as_of = parse_date(as_of) or date.today()
    holidays = project_holidays(conn, project_id)
    anchor = normalize_workday(as_of, holidays)
    next_workday = shift_days(as_of, 1, holidays)

    schedule = calculate_schedule(conn, project_id=project_id, as_of=as_of, persist=False)
    forecast_by_id = {item["id"]: item for item in schedule.get("activities", [])}
    rows = conn.execute(
        """
        SELECT id, row_no, title, start_date, finish_date, duration_days,
               quantity, daily_target, baseline_actual_qty
        FROM activity
        WHERE project_id=?
        ORDER BY row_no, id
        """,
        (project_id,),
    ).fetchall()
    raw_activities = {row["id"]: dict(row) for row in rows}
    if not raw_activities:
        return {
            "as_of": as_of,
            "activities": [],
            "cycle": [],
            "critical_activity_ids": [],
            "uncertain_activity_ids": [],
            "project_finish": None,
            "known_project_finish": None,
            "project_duration_days": 0,
            "project_finish_indeterminate": False,
            "dependency_violations": [],
        }
    if schedule.get("cycle"):
        return {
            "as_of": as_of,
            "activities": [],
            "cycle": schedule["cycle"],
            "cycle_titles": schedule.get("cycle_titles", []),
            "critical_activity_ids": [],
            "uncertain_activity_ids": [],
            "project_finish": None,
            "known_project_finish": None,
            "project_duration_days": None,
            "project_finish_indeterminate": True,
            "dependency_violations": [],
        }

    ids = list(raw_activities)
    placeholders = ",".join("?" for _ in ids)
    dependencies = [
        dict(row)
        for row in conn.execute(
            f"""
            SELECT activity_id, predecessor_activity_id, relation_type, lag_days
            FROM activity_dependency
            WHERE project_id=?
              AND activity_id IN ({placeholders})
              AND predecessor_activity_id IN ({placeholders})
            """,
            (project_id, *ids, *ids),
        ).fetchall()
    ]
    actual_rows = conn.execute(
        f"""
        SELECT activity_id, actual_date, quantity
        FROM activity_daily_actual
        WHERE activity_id IN ({placeholders})
          AND source='MANUAL' AND actual_date<=?
        ORDER BY activity_id, actual_date, id
        """,
        (*ids, as_of.isoformat()),
    ).fetchall()
    actual_by_id = defaultdict(list)
    for row in actual_rows:
        actual_by_id[row["activity_id"]].append(dict(row))

    order, incoming, outgoing, cycle = _topological_order(raw_activities, dependencies)
    if cycle:
        return {
            "as_of": as_of,
            "activities": [],
            "cycle": cycle,
            "cycle_titles": [
                raw_activities[key]["title"] or str(key) for key in cycle
            ],
            "critical_activity_ids": [],
            "uncertain_activity_ids": [],
            "project_finish": None,
            "known_project_finish": None,
            "project_duration_days": None,
            "project_finish_indeterminate": True,
            "dependency_violations": [],
        }

    def to_index(value):
        return day_index(anchor, value, holidays)

    def to_date(value):
        return shift_days(anchor, value, holidays)

    nodes = {}
    violations = []

    for activity_id, row in raw_activities.items():
        forecast = forecast_by_id.get(activity_id, {})
        status = forecast.get("forecast_status", "NOT_STARTED")
        remaining_qty = max(0.0, float(forecast.get("remaining_qty", row["quantity"] or 0)))
        records = actual_by_id.get(activity_id, [])
        productive_records = [
            item for item in records
            if float(item["quantity"] or 0) > 0
            and parse_date(item["actual_date"]) is not None
        ]
        actual_start = min(
            (parse_date(item["actual_date"]) for item in productive_records),
            default=None,
        )
        actual_finish = max(
            (parse_date(item["actual_date"]) for item in productive_records),
            default=None,
        )
        node = {
            "id": activity_id,
            "row_no": row["row_no"],
            "title": row["title"] or str(activity_id),
            "forecast_status": status,
            "remaining_qty": remaining_qty,
            "actual_start": actual_start,
            "actual_finish": actual_finish,
            "state": "not_started",
            "duration": _planned_duration(row, holidays),
            "early_start_idx": None,
            "early_finish_idx": None,
            "relation_start_idx": None,
            "early_start_date": None,
            "early_finish_date": None,
            "relation_start_date": None,
            "uncertain": False,
            "uncertainty_reason": None,
            "dependency_uncertain": False,
            "dependency_violations": [],
            "remaining_duration_days": None,
        }

        if status in _UNKNOWN_STATUSES:
            node["uncertain"] = True
            node["uncertainty_reason"] = (
                "OVERDUE_WITHOUT_ACTUAL_START"
                if status == "NOT_STARTED_OVERDUE"
                else "BLOCKED_BY_UNKNOWN_PREDECESSOR"
            )
        elif status == "COMPLETED" or remaining_qty <= 0:
            node["state"] = "completed"
            node["duration"] = 0
            node["remaining_duration_days"] = 0
            if actual_finish is None:
                node["uncertain"] = True
                node["uncertainty_reason"] = "COMPLETED_WITHOUT_ACTUAL_FINISH"
            else:
                node["early_start_date"] = actual_start or actual_finish
                node["early_finish_date"] = actual_finish
                node["relation_start_date"] = actual_start or actual_finish
                node["early_start_idx"] = to_index(node["early_start_date"])
                node["early_finish_idx"] = to_index(actual_finish)
                node["relation_start_idx"] = to_index(node["relation_start_date"])
        elif status == "IN_PROGRESS":
            node["state"] = "in_progress"
            if actual_start is None:
                node["uncertain"] = True
                node["uncertainty_reason"] = "ACTUAL_START_NOT_RECORDED"
            else:
                rate = _observed_rate(records, holidays, row["daily_target"])
                if rate <= 0:
                    node["uncertain"] = True
                    node["uncertainty_reason"] = "NO_PRODUCTIVITY_BASIS"
                else:
                    remaining_days = max(1, math.ceil(remaining_qty / rate))
                    node["duration"] = remaining_days
                    node["remaining_duration_days"] = remaining_days
                    node["early_start_date"] = next_workday
                    node["early_finish_date"] = finish_date(
                        next_workday, remaining_days, holidays
                    )
                    node["relation_start_date"] = actual_start
                    node["early_start_idx"] = to_index(node["early_start_date"])
                    node["early_finish_idx"] = to_index(node["early_finish_date"])
                    node["relation_start_idx"] = to_index(node["relation_start_date"])
        else:
            node["state"] = "not_started"
            node["remaining_duration_days"] = node["duration"]
            # Excel-imported cumulative actuals have no reliable start date in
            # this table. Do not silently schedule such work as not started.
            if float(row["baseline_actual_qty"] or 0) > 0 and actual_start is None:
                node["uncertain"] = True
                node["uncertainty_reason"] = "IMPORTED_ACTUAL_WITHOUT_DATED_HISTORY"
            else:
                baseline_start = parse_date(row["start_date"])
                baseline_start = (
                    normalize_workday(baseline_start, holidays)
                    if baseline_start is not None else None
                )
                if baseline_start is not None and baseline_start > anchor:
                    node["early_start_idx"] = to_index(baseline_start)
                else:
                    node["early_start_idx"] = to_index(next_workday)
                node["early_start_date"] = to_date(node["early_start_idx"])
                node["early_finish_date"] = finish_date(
                    node["early_start_date"], node["duration"], holidays
                )
                node["relation_start_date"] = node["early_start_date"]
                node["early_finish_idx"] = to_index(node["early_finish_date"])
                node["relation_start_idx"] = node["early_start_idx"]

        nodes[activity_id] = node

    for activity_id in order:
        node = nodes[activity_id]
        if node["uncertain"]:
            continue
        for edge in incoming[activity_id]:
            predecessor = nodes[edge["predecessor"]]
            if predecessor["uncertain"] or predecessor["early_finish_idx"] is None:
                if node["state"] == "not_started":
                    node["uncertain"] = True
                    node["uncertainty_reason"] = "UNKNOWN_PREDECESSOR"
                    node["forecast_status"] = "BLOCKED_BY_UNKNOWN_PREDECESSOR"
                else:
                    node["dependency_uncertain"] = True
                continue

            relation = edge["relation"]
            lag = edge["lag"]
            pred_start_date = predecessor["relation_start_date"]
            pred_finish_date = predecessor["early_finish_date"]
            required_finish_date = None
            if relation == "fs":
                required_start_date = shift_days(pred_finish_date, lag + 1, holidays)
            elif relation == "ss":
                required_start_date = shift_days(pred_start_date, lag, holidays)
            elif relation == "ff":
                required_finish_date = shift_days(pred_finish_date, lag, holidays)
                required_start_date = shift_days(
                    required_finish_date, -(max(1, node["duration"]) - 1), holidays
                )
            else:
                required_finish_date = shift_days(pred_start_date, lag, holidays)
                required_start_date = shift_days(
                    required_finish_date, -(max(1, node["duration"]) - 1), holidays
                )
            required_start = to_index(required_start_date)

            if node["state"] == "not_started":
                node["early_start_idx"] = max(node["early_start_idx"], required_start)
                node["early_start_date"] = to_date(node["early_start_idx"])
                node["early_finish_date"] = finish_date(
                    node["early_start_date"], node["duration"], holidays
                )
                node["early_finish_idx"] = to_index(node["early_finish_date"])
                node["relation_start_idx"] = node["early_start_idx"]
                node["relation_start_date"] = node["early_start_date"]
            elif node["state"] == "in_progress":
                if relation in ("fs", "ss") and required_start_date > node["actual_start"]:
                    violation = {
                        "activity_id": activity_id,
                        "predecessor_activity_id": edge["predecessor"],
                        "relation": relation.upper(),
                        "message": "فعالیت پیش از برآورده‌شدن رابطه پیش‌نیازی آغاز شده است.",
                    }
                    node["dependency_violations"].append(violation)
                    violations.append(violation)
                if relation in ("ff", "sf") and required_finish_date > node["early_finish_date"]:
                    node["early_finish_date"] = required_finish_date
                    node["early_finish_idx"] = to_index(required_finish_date)
                    node["duration"] = max(
                        1,
                        node["early_finish_idx"] - to_index(next_workday) + 1,
                    )
                    node["remaining_duration_days"] = node["duration"]
            else:
                actual_start_date = node["actual_start"] or node["actual_finish"]
                actual_finish_date = node["actual_finish"]
                violated = (
                    required_start_date > actual_start_date
                    if relation in ("fs", "ss")
                    else required_finish_date > actual_finish_date
                )
                if violated:
                    violation = {
                        "activity_id": activity_id,
                        "predecessor_activity_id": edge["predecessor"],
                        "relation": relation.upper(),
                        "message": "رابطه پیش‌نیازی با توالی واقعی اجرا منطبق نیست.",
                    }
                    node["dependency_violations"].append(violation)
                    violations.append(violation)

    known_ids = [
        key for key in order
        if not nodes[key]["uncertain"] and nodes[key]["early_finish_idx"] is not None
    ]
    uncertain_ids = [key for key in order if nodes[key]["uncertain"]]
    known_finish_idx = (
        max(nodes[key]["early_finish_idx"] for key in known_ids)
        if known_ids else None
    )
    project_finish_indeterminate = bool(uncertain_ids)
    latest_finish = {key: known_finish_idx for key in known_ids}

    for successor_id in reversed(order):
        successor = nodes[successor_id]
        if successor_id not in latest_finish or successor["state"] == "completed":
            continue
        successor_late_finish = latest_finish[successor_id]
        successor_late_start = (
            to_index(successor["actual_start"])
            if successor["state"] == "in_progress"
            else (
                successor_late_finish - successor["duration"] + 1
                if successor["duration"] > 0 else successor_late_finish
            )
        )
        for edge in incoming[successor_id]:
            predecessor_id = edge["predecessor"]
            predecessor = nodes[predecessor_id]
            if predecessor_id not in latest_finish or predecessor["state"] == "completed":
                continue
            relation = edge["relation"]
            lag = edge["lag"]
            if relation == "fs":
                allowed_pred_finish = successor_late_start - lag - 1
                latest_finish[predecessor_id] = min(
                    latest_finish[predecessor_id], allowed_pred_finish
                )
            elif relation == "ff":
                allowed_pred_finish = successor_late_finish - lag
                latest_finish[predecessor_id] = min(
                    latest_finish[predecessor_id], allowed_pred_finish
                )
            elif predecessor["state"] == "not_started":
                allowed_pred_start = (
                    successor_late_start - lag
                    if relation == "ss"
                    else successor_late_finish - lag
                )
                allowed_pred_finish = allowed_pred_start + predecessor["duration"] - 1
                latest_finish[predecessor_id] = min(
                    latest_finish[predecessor_id], allowed_pred_finish
                )

    results = []
    critical_ids = []
    for activity_id in order:
        node = nodes[activity_id]
        item = {
            "id": activity_id,
            "row_no": node["row_no"],
            "title": node["title"],
            "forecast_status": node["forecast_status"],
            "remaining_qty": node["remaining_qty"],
            "remaining_duration_days": node["remaining_duration_days"],
            "actual_start": node["actual_start"],
            "actual_finish": node["actual_finish"],
            "uncertain": node["uncertain"],
            "uncertainty_reason": node["uncertainty_reason"],
            "dependency_uncertain": node["dependency_uncertain"],
            "dependency_violations": node["dependency_violations"],
            "earliest_start": None,
            "earliest_finish": None,
            "latest_start": None,
            "latest_finish": None,
            "total_float_days": None,
            "critical": False,
            "critical_candidate": False,
        }
        if not node["uncertain"] and node["early_finish_idx"] is not None:
            early_start_idx = node["early_start_idx"]
            early_finish_idx = node["early_finish_idx"]
            if node["state"] == "completed":
                latest_finish_idx = early_finish_idx
                latest_start_idx = early_start_idx
                total_float = 0
            else:
                latest_finish_idx = latest_finish[activity_id]
                latest_start_idx = (
                    latest_finish_idx - node["duration"] + 1
                    if node["duration"] > 0 else latest_finish_idx
                )
                total_float = (
                    latest_finish_idx - early_finish_idx
                    if node["state"] == "in_progress"
                    else latest_start_idx - early_start_idx
                )
            item.update({
                "earliest_start": node["early_start_date"],
                "earliest_finish": node["early_finish_date"],
                "latest_start": (
                    node["early_start_date"]
                    if node["state"] == "completed" else to_date(latest_start_idx)
                ),
                "latest_finish": (
                    node["early_finish_date"]
                    if node["state"] == "completed" else to_date(latest_finish_idx)
                ),
                "total_float_days": total_float,
                "critical_candidate": total_float <= 0 and node["state"] != "completed",
                "critical": (
                    total_float <= 0
                    and node["state"] != "completed"
                    and not project_finish_indeterminate
                ),
            })
            if item["critical"]:
                critical_ids.append(activity_id)
        results.append(item)

    known_project_finish = (
        max(nodes[key]["early_finish_date"] for key in known_ids)
        if known_finish_idx is not None else None
    )
    return {
        "as_of": as_of,
        "activities": results,
        "cycle": [],
        "critical_activity_ids": critical_ids,
        "uncertain_activity_ids": uncertain_ids,
        "known_project_finish": known_project_finish,
        "project_finish": None if project_finish_indeterminate else known_project_finish,
        "project_duration_days": (
            count_scheduled_days(next_workday, known_project_finish, holidays)
            if known_project_finish is not None
            and known_project_finish >= next_workday
            else 0
        ),
        "project_finish_indeterminate": project_finish_indeterminate,
        "dependency_violations": violations,
        "holiday_count": len(holidays),
    }
