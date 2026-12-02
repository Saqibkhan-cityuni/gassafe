import calendar
from datetime import date


def add_months(d: date, months: int) -> date:
    """Add calendar months, clamping the day (31 Jan + 1 month = 28/29 Feb)."""
    month_index = d.month - 1 + months
    year = d.year + month_index // 12
    month = month_index % 12 + 1
    day = min(d.day, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def normalise_postcode(pc: str) -> str:
    """'m145ab' -> 'M14 5AB'."""
    pc = (pc or "").upper().replace(" ", "")
    return f"{pc[:-3]} {pc[-3:]}" if len(pc) > 3 else pc


def pounds(pence: int) -> str:
    return f"£{pence / 100:,.2f}"
