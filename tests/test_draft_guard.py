"""Правка/регенерация не затирает уже отправленное письмо (аудит 2026-12).

LLM-вызов идёт десятки секунд; если за это время оператор нажал «Отправить», запись черновика
должна быть отклонена, а не вернуть sent → edited с чужим текстом.
"""
from datetime import datetime

import pytest
from modules.clock import utcnow


@pytest.fixture()
def tmp_db(tmp_path, monkeypatch):
    import database as db_mod
    monkeypatch.setattr(db_mod, "DB_PATH", tmp_path / "t.db")
    db_mod.init_db()
    with db_mod.get_conn() as c:
        c.execute("INSERT INTO accounts (id, name, gmail_email, gmail_app_password, is_active, created_at) "
                  "VALUES (1,'a','a@x','p',1,?)", (utcnow().isoformat(),))
    return db_mod


def _msg(db, status, **extra):
    with db.get_conn() as c:
        cur = c.execute("INSERT INTO messages (account_id, direction, status, gmail_thread_id, de_answer, created_at) "
                        "VALUES (1,'in',?,?,?,?)", (status, "t1", "Hallo alt", utcnow().isoformat()))
        mid = cur.lastrowid
    if extra:
        db.update_message(mid, **extra)
    return mid


@pytest.mark.parametrize("status", ["pending", "edited", "new", "approved", "skipped", "not_sent_disabled"])
def test_guarded_update_writes_draft(tmp_db, status):
    mid = _msg(tmp_db, status)
    assert tmp_db.update_draft_guarded(mid, de_answer="Hallo neu", status="edited") is True
    assert tmp_db.get_message(mid)["de_answer"] == "Hallo neu"


@pytest.mark.parametrize("status", ["sent", "sent_debug", "sending", "send_queued", "skipped_sold", "archived"])
def test_guarded_update_refuses_locked_status(tmp_db, status):
    mid = _msg(tmp_db, status)
    assert tmp_db.update_draft_guarded(mid, de_answer="Hallo neu", status="edited") is False
    row = tmp_db.get_message(mid)
    assert row["de_answer"] == "Hallo alt" and row["status"] == status


def test_guarded_update_refuses_row_with_sent_marker(tmp_db):
    """Статус испорчен старой регенерацией (edited), но SMTP Message-ID записан → письмо ушло."""
    mid = _msg(tmp_db, "edited", sent_message_id="<x@y>")
    assert tmp_db.update_draft_guarded(mid, de_answer="Hallo neu") is False


def test_regenerate_result_not_saved_after_send(tmp_db, monkeypatch):
    """Регенерация стартовала на черновике, пока шла — письмо ушло: запись пропущена, kind=error."""
    from modules import drafts, claude
    mid = _msg(tmp_db, "edited")

    def fake_regen(msg, **kw):
        tmp_db.update_message(mid, status="sent", de_answer="Hallo alt")  # «Отправить» во время LLM
        return {"ru_answer": "ру", "client_answer": "Hallo NEU", "ru_translation": "ру"}

    monkeypatch.setattr(claude, "regenerate_with_strategy", fake_regen)
    monkeypatch.setattr(drafts, "_regen_context", lambda m: ([], "", []))
    res = drafts.regenerate_draft(mid, "short")
    assert res["kind"] == "error" and res["message"] == drafts.DRAFT_GONE_MSG
    row = tmp_db.get_message(mid)
    assert row["status"] == "sent" and row["de_answer"] == "Hallo alt"


def test_single_truth_about_final_statuses():
    """Одна «истина» о финальности: claude.is_final, api_ma и update_draft_guarded смотрят в один список.
    «skipped» и «not_sent_disabled» — не финал: оператор может передумать, поправить и отправить."""
    import database
    from modules import claude
    from web import api_ma
    assert claude.FINAL_STATUSES is database.DRAFT_LOCKED_STATUSES
    assert api_ma._ANSWERED_STATUSES == frozenset(database.DRAFT_LOCKED_STATUSES)
    for st in ("skipped", "not_sent_disabled", "pending", "edited"):
        assert not claude.is_final({"status": st, "sent_message_id": None}), st
    for st in ("sent", "sent_debug", "sent_external", "sending", "send_queued", "skipped_sold", "archived"):
        assert claude.is_final({"status": st, "sent_message_id": None}), st
