"""Периоды экрана «Продажи»: календарные по Берлину + скользящие 7/30 дней (как плитки Обзора)."""
from datetime import datetime

import web.api_ma as api_ma
from modules import db_sales


class _FakeDT(datetime):
    @classmethod
    def now(cls, tz=None):
        # 1 ноября 00:30 по Берлину (зимнее время, UTC+1) = 31 октября 23:30 UTC
        return datetime(2026, 10, 31, 23, 30, tzinfo=db_sales.timezone.utc).astimezone(tz)


def _win(period, monkeypatch):
    monkeypatch.setattr(api_ma, "_dt", _FakeDT)
    return api_ma._period_window(period, custom_from=None, custom_to=None)


def test_month_starts_at_berlin_midnight(monkeypatch):
    # По UTC ещё октябрь, по Берлину — уже ноябрь: месяц начинается 31.10 23:00 UTC
    assert _win("month", monkeypatch) == ("2026-10-31T23:00:00", None)


def test_rolling_7d_and_30d_include_today(monkeypatch):
    assert _win("7d", monkeypatch)[0] == "2026-10-25T23:00:00"    # 26.10 00:00 по Берлину (уже зимнее)
    assert _win("30d", monkeypatch)[0] == "2026-10-02T22:00:00"   # 03.10 00:00 по Берлину (летнее)


def test_year_and_week(monkeypatch):
    assert _win("year", monkeypatch)[0] == "2025-12-31T23:00:00"
    assert _win("week", monkeypatch)[0] == "2026-10-25T23:00:00"  # 1.11.2026 — воскресенье, неделя с пн 26.10


def test_unknown_period_is_unbounded(monkeypatch):
    assert _win("nonsense", monkeypatch) == (None, None)
