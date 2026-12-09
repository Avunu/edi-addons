# Copyright 2026 Avunu LLC (avu.nu)
# License AGPL-3.0 or later (https://www.gnu.org/licenses/agpl.html).
"""The few frappe.utils helpers the Frappe services call, with the same names and
results.

The services import them from here, so code copied from the Frappe app reads the same
and the parity check can compare it.
"""

import datetime
from email.utils import parseaddr
from typing import Any

from odoo.tools import html2plaintext


def cint(value: Any) -> int:
    """int(value), or 0 when value does not read as a number. Like frappe.utils.cint."""
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return 0


def flt(value: Any) -> float:
    """float(value), or 0.0 when value is not a number. Like frappe.utils.flt."""
    if isinstance(value, str):
        value = value.replace(",", "")
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def strip_html(text: str) -> str:
    return html2plaintext(text or "")


def parse_addr(text: str) -> tuple[str, str]:
    """(display name, address). Like frappe.utils.parse_addr."""
    return parseaddr(text or "")


def getdate(value: Any) -> datetime.date | None:
    """The date in value, or None when value is blank.

    Raises ValueError for a value that is not a year-month-day date.
    """
    if value in (None, ""):
        return None
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    text = str(value).strip()
    # Single-digit months and days, such as 2026-1-5, are read too.
    parts = text.split("-")
    if len(parts) != 3:
        raise ValueError(f"{text!r} is not a date")
    return datetime.date(*(int(part) for part in parts))
