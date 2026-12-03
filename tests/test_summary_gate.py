"""Дневная сводка шлётся только при продажах или когда кто-то ждёт нашего ответа."""
import scheduler


def test_gate_sales(monkeypatch):
    monkeypatch.setattr(scheduler.db, "sales_summary", lambda a, b: {"count": 1})
    monkeypatch.setattr(scheduler.db, "pipeline_threads", lambda: [])
    assert scheduler._summary_worth_sending("2026-12-02")


def test_gate_waiting(monkeypatch):
    monkeypatch.setattr(scheduler.db, "sales_summary", lambda a, b: {"count": 0})
    monkeypatch.setattr(scheduler.db, "pipeline_threads", lambda: [{"last_event_kind": "in"}])
    assert scheduler._summary_worth_sending("2026-12-02")


def test_gate_nothing(monkeypatch):
    monkeypatch.setattr(scheduler.db, "sales_summary", lambda a, b: {"count": 0})
    monkeypatch.setattr(scheduler.db, "pipeline_threads", lambda: [{"last_event_kind": "out"}])
    assert not scheduler._summary_worth_sending("2026-12-02")
