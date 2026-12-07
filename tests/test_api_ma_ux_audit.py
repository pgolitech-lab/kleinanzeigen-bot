"""Аудит 2026-12 (находки ux-lazy): режим отправки виден фронту; «Обзор» считает
ответы клиентам отдельно от авто-приветствий и тестовых писем; «черновиков» — как в «Разборе»."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest


@pytest.fixture
def api(tmp_path, monkeypatch):
    import database as db_mod
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "ux.db")
    db_mod.init_db()
    import web.api_ma as api_ma
    api_ma.invalidate_pipeline_cache()
    with db_mod.get_conn() as conn:
        conn.execute("INSERT INTO accounts (id, name, gmail_email, gmail_app_password, created_at) "
                     "VALUES (1, 'a', 'a@x', 'p', '2026-01-01')")
    yield api_ma, db_mod
    api_ma.invalidate_pipeline_cache()


def _msg(db, thread, status, *, sent=False, ack=0, de_answer="Hallo"):
    now = datetime.now(timezone.utc).replace(tzinfo=None).isoformat()
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO messages (account_id, direction, status, gmail_thread_id, buyer_name, de_client, "
            "de_answer, is_auto_ack, created_at, sent_at) VALUES (1, 'in', ?, ?, 'k@x', 'q', ?, ?, ?, ?)",
            (status, thread, de_answer, ack, now, now if sent else None))


def test_dashboard_sent_today_counts_only_real_replies(api):
    api_ma, db = api
    _msg(db, "t1", "sent", sent=True)
    _msg(db, "t2", "sent", sent=True, ack=1)       # авто-приветствие
    _msg(db, "t3", "sent_debug", sent=True)        # ушло на тестовый адрес
    _msg(db, "t4", "sent_debug", sent=True)
    today = api_ma.ma_dashboard(user={})["today"]
    assert today["sent"] == 1
    assert today["sent_auto_ack"] == 1
    assert today["sent_test"] == 2


def test_dashboard_drafts_match_triage(api):
    """«Черновиков к разбору» на Обзоре = число карточек «Разбора» с черновиком."""
    api_ma, db = api
    _msg(db, "t1", "pending")
    _msg(db, "t2", "pending")
    _msg(db, "t3", "sent", sent=True)
    dash = api_ma.ma_dashboard(user={})["pipeline"]
    triage = api_ma.ma_triage(user={})
    with_draft = [t for t in triage["items"] if (t.get("draft") or {}).get("msg_id") is not None]
    assert dash["drafts"] == len(with_draft) == 2


def test_send_mode_exposed_to_frontend(api, monkeypatch):
    """Плашка «письма не уходят покупателям» строится по send_mode из /pipeline и /triage."""
    api_ma, db = api
    _msg(db, "t1", "pending")
    monkeypatch.setattr(api_ma.config, "send_mode", lambda: "redirect")
    assert api_ma.ma_triage(user={})["send_mode"] == "redirect"
    resp = api_ma.ma_pipeline(SimpleNamespace(headers={}), user={})
    assert json.loads(resp.body)["summary"]["send_mode"] == "redirect"
