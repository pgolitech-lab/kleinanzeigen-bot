"""Текущее время в формате, принятом в БД: naive-UTC.

`datetime.utcnow()` устарел с Python 3.12 (DeprecationWarning). Здесь — единая замена
с тем же результатом (datetime без tzinfo, в UTC), чтобы строки в БД и сравнения
с ними не изменились.
"""
from __future__ import annotations

from datetime import datetime, timezone


def utcnow() -> datetime:
    """Сейчас в UTC, без tzinfo — как прежний datetime.utcnow()."""
    return datetime.now(timezone.utc).replace(tzinfo=None)
