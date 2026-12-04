"""Pure, local-date calculations for the manually reset progress counter.

Reading a summary never creates an event or changes the stored start date.
Only ``record_failure`` prepares a new configuration, for the caller to save
after the user has confirmed a reset.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping
from copy import deepcopy
from datetime import date, datetime, timedelta
import math
from typing import Any
from uuid import uuid4


_WEEKDAYS = ("Lundi", "Mardi", "Mercredi", "Jeudi", "Vendredi", "Samedi", "Dimanche")
_MONTHS = (
    "janvier", "février", "mars", "avril", "mai", "juin",
    "juillet", "août", "septembre", "octobre", "novembre", "décembre",
)


def format_french_date(value: date) -> str:
    """Format a calendar date in French without changing the process locale."""
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError("Choisis une date valide.")
    return f"{_WEEKDAYS[value.weekday()]} {value.day} {_MONTHS[value.month - 1]} {value.year}"


def _iso_date(value: Any) -> date | None:
    if not isinstance(value, str) or len(value) != 10:
        return None
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return None
    return parsed if parsed.isoformat() == value else None


def _reference_date(value: date | None) -> date:
    if value is None:
        return date.today()
    if not isinstance(value, date) or isinstance(value, datetime):
        raise ValueError("Choisis une date valide.")
    return value


def _installation_date(cfg: Mapping[str, Any], today: date) -> date:
    timestamp = cfg.get("install_ts")
    if isinstance(timestamp, bool) or not isinstance(timestamp, (int, float)):
        return today
    try:
        if timestamp <= 0 or not math.isfinite(timestamp):
            return today
        return datetime.fromtimestamp(timestamp).date()
    except (OSError, OverflowError, ValueError):
        return today


def _start_date(cfg: Mapping[str, Any], today: date) -> date:
    return _iso_date(cfg.get("streak_start_date")) or _installation_date(cfg, today)


def _normalise_history(cfg: Mapping[str, Any], today: date) -> list[dict[str, Any]]:
    source = cfg.get("failure_history", [])
    if not isinstance(source, list):
        return []
    history = []
    for event in source:
        if not isinstance(event, Mapping):
            continue
        failure_date = _iso_date(event.get("failure_date"))
        days = event.get("streak_days")
        stamp = event.get("recorded_at")
        if (failure_date is None or failure_date > today
                or isinstance(days, bool) or not isinstance(days, int) or days < 0
                or not isinstance(stamp, str) or len(stamp) <= 10):
            continue
        try:
            recorded = datetime.fromisoformat(stamp)
        except ValueError:
            continue
        history.append({
            "id": event.get("id") if isinstance(event.get("id"), str) else "",
            "failure_date": failure_date,
            "recorded_at": recorded.isoformat(),
            "previous_start_date": _iso_date(event.get("previous_start_date")),
            "streak_days": days,
        })
    # ISO timestamps are used only to order multiple entries on the same day;
    # calendar failure dates determine the progress and yearly statistics.
    history.sort(key=lambda event: (event["failure_date"], event["recorded_at"]), reverse=True)
    return history


def summary(cfg: Mapping[str, Any], *, today: date | None = None) -> dict[str, Any]:
    """Return progress and history without mutating or persisting anything."""
    today = _reference_date(today)
    start = _start_date(cfg, today)
    history = _normalise_history(cfg, today)
    current_days = max(0, (today - start).days)
    first_day = today - timedelta(days=364)
    installation = _installation_date(cfg, today)
    earliest_year = min([today.year, installation.year, start.year]
                        + [event["failure_date"].year for event in history])
    # A corrupt timestamp must not produce an enormous year selector.
    earliest_year = max(1, today.year - 99, earliest_year)
    return {
        "current_days": current_days,
        "best_days": max([current_days] + [event["streak_days"] for event in history]),
        "failures_last_year": sum(first_day <= event["failure_date"] <= today for event in history),
        "start_date": start,
        "history": history,
        "years": list(range(today.year, earliest_year - 1, -1)),
    }


def _period_best_days(totals: dict[str, Any], period_start: date,
                      period_end: date, today: date) -> int:
    """Clip reset-free intervals to the selected calendar period.

    The exclusive end is the next month's/year's first day, capped at today;
    a current month therefore counts only calendar days already elapsed.
    """
    end = min(period_end, today)
    if end <= period_start:
        return 0
    intervals = [(totals["start_date"], today)]
    for event in totals["history"]:
        failure_date = event["failure_date"]
        previous_start = event["previous_start_date"]
        if previous_start is None:
            safe_days = min(event["streak_days"], (failure_date - date.min).days)
            previous_start = failure_date - timedelta(days=safe_days)
        intervals.append((previous_start, failure_date))
    return max(0, *(max(0, (min(interval_end, end) - max(interval_start, period_start)).days)
                    for interval_start, interval_end in intervals))


def _period_summary(totals: dict[str, Any], history: list[dict[str, Any]], *,
                    period_start: date, period_end: date, today: date) -> dict[str, Any]:
    by_day = Counter(event["failure_date"] for event in history)
    cumulative = 0
    points = []
    for failure_date in sorted(by_day):
        cumulative += by_day[failure_date]
        points.append({"date": failure_date, "count": cumulative})
    return {
        "failure_count": len(history),
        "total": len(history),
        "history": history,
        "best_days": totals["best_days"],
        "period_best_days": _period_best_days(totals, period_start, period_end, today),
        "cumulative_points": points,
    }


def yearly_summary(cfg: Mapping[str, Any], year: int, *, today: date | None = None) -> dict[str, Any]:
    """Return an annual history, monthly totals and cumulative failure points."""
    if isinstance(year, bool) or not isinstance(year, int) or not 1 <= year <= 9999:
        raise ValueError("Choisis une année valide.")
    today = _reference_date(today)
    totals = summary(cfg, today=today)
    history = [event for event in totals["history"] if event["failure_date"].year == year]
    monthly_counts = [0] * 12
    for event in history:
        monthly_counts[event["failure_date"].month - 1] += 1
    period_end = date(year + 1, 1, 1) if year < 9999 else date.max
    return {"year": year, "monthly_counts": monthly_counts,
            **_period_summary(totals, history, period_start=date(year, 1, 1),
                              period_end=period_end, today=today)}


def monthly_summary(cfg: Mapping[str, Any], year: int, month: int, *,
                    today: date | None = None) -> dict[str, Any]:
    """Filter both the history and its cumulative curve to one calendar month."""
    if isinstance(year, bool) or not isinstance(year, int) or not 1 <= year <= 9999:
        raise ValueError("Choisis une année valide.")
    if isinstance(month, bool) or not isinstance(month, int) or not 1 <= month <= 12:
        raise ValueError("Choisis un mois valide.")
    today = _reference_date(today)
    totals = summary(cfg, today=today)
    history = [event for event in totals["history"]
               if event["failure_date"].year == year and event["failure_date"].month == month]
    period_end = (date(year, month + 1, 1) if month < 12 else
                  date(year + 1, 1, 1) if year < 9999 else date.max)
    return {"year": year, "month": month,
            **_period_summary(totals, history, period_start=date(year, month, 1),
                              period_end=period_end, today=today)}


def record_failure(cfg: Mapping[str, Any], failure_date: date, *,
                   recorded_at: datetime | None = None) -> dict[str, Any]:
    """Prepare one explicitly confirmed reset, preserving unrelated settings.

    ``recorded_at`` is injectable for deterministic tests; normal calls use the
    real local timestamp. A backdated failure retains that actual entry time.
    """
    if not isinstance(failure_date, date) or isinstance(failure_date, datetime):
        raise ValueError("Choisis une date valide.")
    now = recorded_at if recorded_at is not None else datetime.now().astimezone()
    if not isinstance(now, datetime):
        raise ValueError("L’horodatage est invalide.")
    if now.tzinfo is None:
        now = now.astimezone()
    if failure_date > now.date():
        raise ValueError("La date ne peut pas être dans le futur.")
    previous_start = _start_date(cfg, now.date())
    updated = deepcopy(dict(cfg))
    history = updated.get("failure_history")
    if not isinstance(history, list):
        history = []
    history.append({
        "id": str(uuid4()),
        "failure_date": failure_date.isoformat(),
        "recorded_at": now.isoformat(),
        "previous_start_date": previous_start.isoformat(),
        "streak_days": max(0, (failure_date - previous_start).days),
    })
    updated["failure_history"] = history
    updated["streak_start_date"] = failure_date.isoformat()
    return updated
