"""TestClient тесты для GET /api/ma/threads/{thread_id}."""
from __future__ import annotations
from unittest.mock import patch, MagicMock

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_init_data, TEST_BOT_TOKEN


TEST_USER = {"id": 999, "first_name": "Pg", "username": "pgtest"}


def _row(**fields):
    row = MagicMock()
    row.__getitem__.side_effect = fields.__getitem__
    row.keys.return_value = list(fields.keys())
    return row


@pytest.fixture
def client():
    with patch("web.api_ma.config.send_mode", return_value="disabled"), \
         patch("modules.tg_init_data.config") as mc, \
         patch("web.api_ma.db") as mdb:
        mc.telegram_bot_token.return_value = TEST_BOT_TOKEN
        mc.telegram_authorized_ids.return_value = {"999"}
        mdb.thread_history.return_value = []
        mdb.thread_events.return_value = []
        mdb.find_related_inquiries.return_value = []
        mdb.get_thread_autopilot.return_value = None
        mdb.get_account.return_value = _row(name="main", gmail_email="us@gmail.com")
        mdb.pipeline_threads.return_value = []
        mdb.get_client_profile.return_value = None
        mdb.get_dossier_for_email.return_value = None
        from web.app import app
        from web.api_ma import invalidate_pipeline_cache
        invalidate_pipeline_cache()
        yield TestClient(app), mdb


def test_thread_not_found_returns_404(client):
    c, mdb = client
    mdb.thread_history.return_value = []
    init = make_init_data(TEST_USER)
    res = c.get("/api/ma/threads/nonexistent", headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 404


def test_thread_returns_header_events_related(client):
    c, mdb = client
    last_in = _row(
        id=42, gmail_thread_id="t1", direction="in",
        ad_title="Sitzbank", ad_price="1500€",
        ad_url="https://kleinanzeigen.de/x/123",
        buyer_display_name="Osman", buyer_name="osman@x.com",
        account_id=1,
    )
    mdb.thread_history.return_value = [last_in]
    mdb.thread_events.return_value = [
        {"ts": "2026-05-10T10:00:00", "kind": "in", "text": "Hallo",
         "ru_text": "Привет", "is_auto_ack": False,
         "row": _row(id=42, status="pending")},
        {"ts": "2026-05-10T11:00:00", "kind": "out", "text": "MfG",
         "ru_text": None, "is_auto_ack": False,
         "row": _row(id=42, status="sent")},
    ]
    mdb.find_related_inquiries.return_value = [
        _row(gmail_thread_id="t2", ad_title="Other", ad_price="500€",
             sent_at="2026-05-09T10:00:00", created_at="2026-05-09T09:00:00"),
    ]
    init = make_init_data(TEST_USER)
    res = c.get("/api/ma/threads/t1", headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    body = res.json()

    assert body["header"]["thread_id"] == "t1"
    assert body["header"]["ad_title"] == "Sitzbank"
    assert body["header"]["ad_price"] == "1500€"
    assert body["header"]["buyer_display_name"] == "Osman"
    assert body["header"]["buyer_email"] == "osman@x.com"
    assert body["header"]["account_name"] == "main"
    assert body["header"]["account_email"] == "us@gmail.com"
    assert body["header"]["is_autopilot"] is False

    assert len(body["events"]) == 2
    assert body["events"][0]["kind"] == "in"
    assert body["events"][0]["text"] == "Hallo"
    assert body["events"][0]["ru_text"] == "Привет"
    assert body["events"][1]["kind"] == "out"

    assert body["related"]["buyer_display_name"] == "Osman"
    assert len(body["related"]["matches"]) == 1
    assert body["related"]["matches"][0]["thread_id"] == "t2"


def test_thread_autopilot_flag(client):
    c, mdb = client
    mdb.thread_history.return_value = [
        _row(id=1, direction="in", buyer_display_name="X", buyer_name="x@y.com",
             ad_title="A", ad_price="100", ad_url="u", account_id=1),
    ]
    mdb.thread_events.return_value = []
    autopilot = MagicMock()
    autopilot.__getitem__.side_effect = {"active": 1}.__getitem__
    autopilot.keys.return_value = ["active"]
    mdb.get_thread_autopilot.return_value = autopilot
    init = make_init_data(TEST_USER)
    res = c.get("/api/ma/threads/t1", headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    assert res.json()["header"]["is_autopilot"] is True


def test_thread_requires_auth(client):
    c, mdb = client
    res = c.get("/api/ma/threads/abc")
    assert res.status_code == 422


def _open_thread_setup(mdb, draft_status="pending", sent_at=None):
    last_in = _row(id=42, gmail_thread_id="t1", direction="in", ad_title="Sitzbank", ad_price="1500€",
                   ad_url=None, buyer_display_name="Osman", buyer_name="osman@x.com", account_id=3)
    mdb.thread_history.return_value = [last_in]
    mdb.thread_events.return_value = [
        {"ts": "2026-05-10T10:00:00", "kind": "in", "text": "Hallo", "ru_text": "Привет",
         "is_auto_ack": False, "row": _row(id=42, status=draft_status)},
    ]
    mdb.get_message.return_value = _row(
        id=42, gmail_thread_id="t1", status=draft_status, sent_at=sent_at, sent_message_id=None,
        ad_title="Sitzbank", ad_price="1500€", ad_url=None, ad_id=None, buyer_display_name="Osman",
        buyer_name="osman@x.com", client_lang="de", de_client="Hallo", ru_client="Привет",
        ru_answer="", de_answer="Guten Tag", ru_translation="", deal_brief_json=None,
        extra_notes=None, is_auto_ack=0, account_id=3)


def test_thread_header_has_account_id(client):
    c, mdb = client
    _open_thread_setup(mdb)
    res = c.get("/api/ma/threads/t1", headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    assert res.json()["header"]["account_id"] == 3
    assert "review" not in res.json()  # GET — прежний ответ, без лока


def test_open_thread_in_one_request(client):
    """thread + review + lock одним запросом; черновик выбирается сам, если focus не задан."""
    c, mdb = client
    _open_thread_setup(mdb)
    with patch("web.api_ma.telegram_bot") as mtb, patch("web.api_ma.operator_lock") as mol:
        mtb._claim_lock.return_value = None
        mol.remaining_min.return_value = 5
        mol.state.return_value = ("@pgtest#999", 0)
        res = c.post("/api/ma/threads/t1/open", json={},
                    headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    body = res.json()
    assert res.status_code == 200
    assert body["review"]["msg_id"] == 42
    assert body["lock"] == {"acquired": True, "holder": "@pgtest#999", "remaining_min": 5}
    mtb._claim_lock.assert_called_once_with(42, "@pgtest#999")


def test_open_thread_locked_by_other_is_read_only(client):
    c, mdb = client
    _open_thread_setup(mdb)
    with patch("web.api_ma.telegram_bot") as mtb, patch("web.api_ma.operator_lock") as mol:
        mtb._claim_lock.return_value = "@other#1"
        mol.remaining_min.return_value = 4
        mol.state.return_value = ("@other#1", 0)
        res = c.post("/api/ma/threads/t1/open", json={"focus": 42},
                    headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    assert res.status_code == 200
    assert res.json()["lock"] == {"acquired": False, "holder": "@other#1", "remaining_min": 4}


def test_open_thread_does_not_lock_sent_message(client):
    c, mdb = client
    _open_thread_setup(mdb, draft_status="sent", sent_at="2026-10-19T10:00:00")
    with patch("web.api_ma.telegram_bot") as mtb, patch("web.api_ma.operator_lock") as mol:
        mol.remaining_min.return_value = 0
        mol.state.return_value = None
        res = c.post("/api/ma/threads/t1/open", json={"focus": 42},
                    headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    assert res.json()["lock"]["acquired"] is False
    mtb._claim_lock.assert_not_called()


def test_open_thread_without_drafts(client):
    c, mdb = client
    _open_thread_setup(mdb, draft_status="sent", sent_at="x")
    res = c.post("/api/ma/threads/t1/open", json={}, headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    assert res.json()["review"] is None and res.json()["lock"] is None


def test_open_thread_rejects_message_from_other_thread(client):
    c, mdb = client
    _open_thread_setup(mdb)
    mdb.get_message.return_value = _row(id=99, gmail_thread_id="other")
    res = c.post("/api/ma/threads/t1/open", json={"focus": 99, "acquire": False},
                 headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    assert res.status_code == 404


def test_draft_not_shown_in_feed_as_sent(client):
    """QA B-02: неотправленный черновик не рисуется в ленте как «наш ответ»."""
    c, mdb = client
    _open_thread_setup(mdb)
    mdb.thread_events.return_value = [
        {"ts": "1", "kind": "in", "text": "Hallo", "ru_text": "Привет", "is_auto_ack": False,
         "row": _row(id=42, status="pending"), "status": "pending"},
        {"ts": "2", "kind": "out", "text": "Draft", "ru_text": "черновик", "is_auto_ack": False,
         "row": _row(id=42, status="pending"), "status": "pending"},
        {"ts": "3", "kind": "out", "text": "Sent", "ru_text": "ушло", "is_auto_ack": False,
         "row": _row(id=41, status="sent"), "status": "sent"},
        {"ts": "4", "kind": "out", "text": "Site", "ru_text": "с сайта", "is_auto_ack": False,
         "row": _row(id=40, status="sent_external"), "status": "sent_external"},
    ]
    ev = c.get("/api/ma/threads/t1", headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)}).json()["events"]
    assert [e["text"] for e in ev] == ["Hallo", "Sent", "Site"]


def test_open_header_has_deal_tags_note_dossier(client):
    """Шапка треда — в тех полях, что читает thread.js: числа торга, теги, заметка, досье-списком."""
    c, mdb = client
    _open_thread_setup(mdb)
    mdb.get_dossier_for_email.return_value = {"id": 1, "summary_md": "Постоянный клиент,\nторгуется",
                                              "facts_json": '[{"date": "2026-09", "text": "купил стол"}]'}
    mdb.get_client_profile.return_value = {"tags_json": '["Торгуется"]', "note": "звонить вечером"}
    res = c.post("/api/ma/threads/t1/open", json={"acquire": False},
                 headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)}).json()
    h = res["header"]
    assert h["dossier"] == ["Постоянный клиент, торгуется", {"date": "2026-09", "text": "купил стол"}]
    assert h["tags"] == ["Торгуется"] and h["client_note"] == "звонить вечером"
    assert h["ad_price_eur"] == 1500 and h["offer_eur"] is None and "floor_eur" in h
    mdb.get_dossier_for_email.assert_called_once_with("osman@x.com")
