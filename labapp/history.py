"""Finding old reports: per-day counts for the month calendar, and the matching cases.

Days are LOCAL calendar days. registered_at is stored in UTC, so SQLite converts it
with the 'localtime' modifier (the PC's own time zone).
"""

import calendar
import re
import sqlite3
from datetime import date

from .numbering import parse_case_no

_LOCAL_DAY = "date(c.registered_at, 'localtime')"
_ALL_DIGITS = re.compile(r"[0-9\s-]+")


def month_bounds(year: int, month: int) -> tuple[date, date]:
    """(first day of the month, first day of the next month)."""
    start = date(year, month, 1)
    end = date(year + (month == 12), month % 12 + 1, 1)
    return start, end


def calendar_weeks(year: int, month: int) -> list[list[date]]:
    """Weeks (Monday first) covering the month, including leading/trailing days."""
    return calendar.Calendar(firstweekday=0).monthdatescalendar(year, month)


def _filters(q: str, test_id: int | None) -> tuple[str, list]:
    """SQL WHERE fragments + params for the patient text and test filters."""
    sql, params = [], []
    q = (q or "").strip()
    if q:
        digits = re.sub(r"\D", "", q)
        try:
            reg_no, visit_no = parse_case_no(q)
            sql.append("p.reg_no = ? AND c.visit_no = ?")
            params += [reg_no, visit_no]
        except ValueError:
            if _ALL_DIGITS.fullmatch(q) and len(digits) == 9:
                sql.append("p.reg_no = ?")
                params.append(digits)
            else:
                escaped = q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
                sql.append("(p.name LIKE ? ESCAPE '\\' OR p.phone LIKE ? ESCAPE '\\')")
                params += [f"%{escaped}%", f"{escaped}%"]
    if test_id:
        sql.append("EXISTS (SELECT 1 FROM case_tests f WHERE f.case_id = c.id AND f.test_id = ?)")
        params.append(test_id)
    return "".join(f" AND {s}" for s in sql), params


def day_counts(conn: sqlite3.Connection, year: int, month: int,
               q: str = "", test_id: int | None = None) -> dict[str, int]:
    """{'2026-11-26': 6, ...} for cases in the month matching the filters."""
    start, end = month_bounds(year, month)
    where, params = _filters(q, test_id)
    rows = conn.execute(
        f"""
        SELECT {_LOCAL_DAY} AS day, count(*) AS n
        FROM cases c JOIN patients p ON p.id = c.patient_id
        WHERE {_LOCAL_DAY} >= ? AND {_LOCAL_DAY} < ? {where}
        GROUP BY day
        """,
        [start.isoformat(), end.isoformat(), *params],
    ).fetchall()
    return {r["day"]: r["n"] for r in rows}


def find_cases(conn: sqlite3.Connection, start: date, end: date,
               q: str = "", test_id: int | None = None, limit: int = 500) -> list[sqlite3.Row]:
    """Cases registered on local days start <= day < end, newest first, with the
    ordered test names and the latest saved PDF (if printed)."""
    where, params = _filters(q, test_id)
    return conn.execute(
        f"""
        SELECT c.id, c.visit_no, c.status, c.registered_at, c.consultant,
               p.reg_no, p.name, p.phone,
               (SELECT group_concat(name, ', ') FROM (
                    SELECT t.name FROM case_tests ct JOIN tests t ON t.id = ct.test_id
                    WHERE ct.case_id = c.id ORDER BY t.display_order)) AS test_names,
               (SELECT id FROM case_prints cp WHERE cp.case_id = c.id
                    ORDER BY cp.id DESC LIMIT 1) AS last_print_id
        FROM cases c JOIN patients p ON p.id = c.patient_id
        WHERE {_LOCAL_DAY} >= ? AND {_LOCAL_DAY} < ? {where}
        ORDER BY c.registered_at DESC, c.id DESC
        LIMIT ?
        """,
        [start.isoformat(), end.isoformat(), *params, limit],
    ).fetchall()
