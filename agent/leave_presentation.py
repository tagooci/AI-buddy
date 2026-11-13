"""Human-readable draft dates; offsets remain in the stored request."""

from datetime import datetime


def display_date(value):
    return datetime.fromisoformat(value).strftime("%d.%m.%Y %H:%M")
