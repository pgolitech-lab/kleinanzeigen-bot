"""TestClient тесты для GET /api/ma/pipeline."""
from __future__ import annotations
from unittest.mock import patch, MagicMock

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_init_data, TEST_BOT_TOKEN


TEST_USER = {"id": 999, "first_name": "Pg", "username": "pgtest"}


def _row(**overrides):
    """Helper: создать MagicMock что ведёт себя как sqlite3.Row для конкретных колонок."""
    defaults = {
        "id": 1,
        "gmail_thread_id": "thread_abc",
        "ad_title": "Sitzbank",
        "ad_price": "1500€",
        "ad_url": "https://www.kleinanzeigen.de/s-anzeige/x/123",
        "buyer_display_name": "Osman",
        "deal_brief_json": '{"summary_ru":"торгуется"}',
        "last_event_at": "2026-05-10T10:00:00",
        "last_event_kind": "in",
        "pending_drafts_count": 1,
        "any_sent_count": 0,
        "real_sent_count": 0,
        "autopilot_active": 0,  # LEFT JOIN thread_autopilot в db.pipeline_threads
    }
    defaults.update(overrides)
    row = MagicMock()
    row.__getitem__.side_effect = defaults.__getitem__
    row.keys.return_value = defaults.keys()
    return row


@pytest.fixture
def client():
    """TestClient + замоканные config + db."""
    with patch("web.api_ma.config.send_mode", return_value="disabled"), \
         patch("modules.tg_init_data.config") as mc, \
         patch("web.api_ma.db") as mdb:
        mc.telegram_bot_token.return_value = TEST_BOT_TOKEN
        mc.telegram_authorized_ids.return_value = {"999"}
        # Default: pipeline_threads пустой; per-test переопределяет.
        mdb.pipeline_threads.return_value = []
        mdb.list_accounts.return_value = []
        mdb.get_thread_autopilot.return_value = None
        mdb.get_message.return_value = None
        mdb.sales_summary.return_value = {"count": 1, "total_eur": 300.0}
        mdb.list_pending_detections.return_value = []
        mdb.norm_name.side_effect = lambda n: (n or "").lower() or None
        # Активные автопилоты — один запрос SELECT ... FROM thread_autopilot (по умолчанию нет)
        conn = MagicMock()
        conn.execute.return_value.fetchall.return_value = []
        mdb.get_conn.return_value.__enter__.return_value = conn
        from web.app import app
        from web.api_ma import invalidate_pipeline_cache
        invalidate_pipeline_cache()  # кэш pipeline_threads живёт между тестами
        yield TestClient(app), mdb


def test_pipeline_empty_returns_empty_sections(client):
    c, mdb = client
    init = make_init_data(TEST_USER)
    res = c.get("/api/ma/pipeline", headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    body = res.json()
    assert body == {"pinned": [], "red": [], "green": [], "accounts": [],
                    "summary": {"waiting": 0, "waiting_client": 0, "sold_today_count": 1,
                                "sold_today_eur": 300.0, "detected_pending": 0,
                                "send_mode": "disabled"}}


def test_pipeline_splits_by_last_event_kind(client):
    c, mdb = client
    mdb.pipeline_threads.return_value = [
        _row(id=1, gmail_thread_id="t1", last_event_kind="in", last_event_at="2026-05-10T10:00:00"),
        _row(id=2, gmail_thread_id="t2", last_event_kind="out", last_event_at="2026-05-10T11:00:00"),
        _row(id=3, gmail_thread_id="t3", last_event_kind="in", last_event_at="2026-05-10T09:00:00"),
    ]
    mdb.get_message.return_value = MagicMock()
    init = make_init_data(TEST_USER)
    res = c.get("/api/ma/pipeline", headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    body = res.json()
    assert len(body["red"]) == 2
    assert len(body["green"]) == 1
    # Сортировка DESC внутри красной — t1 (10:00) перед t3 (09:00)
    assert body["red"][0]["thread_id"] == "t1"
    assert body["red"][1]["thread_id"] == "t3"
    assert body["green"][0]["thread_id"] == "t2"


def test_pipeline_serialises_required_fields(client):
    c, mdb = client
    mdb.pipeline_threads.return_value = [
        _row(id=42, gmail_thread_id="abc", ad_title="Test", ad_price="1000€",
             buyer_display_name="Jane", pending_drafts_count=2),
    ]
    init = make_init_data(TEST_USER)
    res = c.get("/api/ma/pipeline", headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    item = res.json()["red"][0]
    assert item["thread_id"] == "abc"
    assert item["msg_id"] == 42
    assert item["ad_title"] == "Test"
    assert item["ad_price"] == "1000€"
    assert item["buyer_display_name"] == "Jane"
    assert item["pending_drafts_count"] == 2
    assert item["last_event_at"] == "2026-05-10T10:00:00"
    assert item["last_event_kind"] == "in"
    assert item["is_autopilot"] is False


def test_pipeline_autopilot_from_join_column(client):
    """Автопилот — из колонки autopilot_active (LEFT JOIN), без запроса на каждый тред."""
    c, mdb = client
    mdb.pipeline_threads.return_value = [_row(gmail_thread_id="ap", autopilot_active=1)]
    init = make_init_data(TEST_USER)
    res = c.get("/api/ma/pipeline", headers={"X-Telegram-Init-Data": init})
    assert res.json()["red"][0]["is_autopilot"] is True
    mdb.get_thread_autopilot.assert_not_called()  # автопилот — из строки pipeline


def test_pipeline_truncates_ru_client(client):
    c, mdb = client
    mdb.pipeline_threads.return_value = [_row(ru_client="слово  \n " * 200)]
    init = make_init_data(TEST_USER)
    preview = c.get("/api/ma/pipeline", headers={"X-Telegram-Init-Data": init}).json()["red"][0]["ru_client"]
    assert len(preview) <= 201 and preview.endswith("…") and "\n" not in preview


def test_pipeline_etag_304(client):
    c, mdb = client
    mdb.pipeline_threads.return_value = [_row()]
    h = {"X-Telegram-Init-Data": make_init_data(TEST_USER)}
    r1 = c.get("/api/ma/pipeline", headers=h)
    etag = r1.headers["etag"]
    r2 = c.get("/api/ma/pipeline", headers={**h, "If-None-Match": etag})
    assert r2.status_code == 304 and r2.content == b""
    # данные изменились (POST сбросил кэш) → новый ETag и 200
    mdb.pipeline_threads.return_value = [_row(ad_title="другое")]
    from web.api_ma import invalidate_pipeline_cache
    invalidate_pipeline_cache()
    r3 = c.get("/api/ma/pipeline", headers={**h, "If-None-Match": etag})
    assert r3.status_code == 200 and r3.headers["etag"] != etag


def test_dashboard_and_pipeline_share_one_query(client):
    c, mdb = client
    mdb.pipeline_threads.return_value = [_row()]
    h = {"X-Telegram-Init-Data": make_init_data(TEST_USER)}
    conn = mdb.get_conn.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = {"c": 0, "s": 0}
    mdb.list_sales.return_value = []
    mdb.berlin_day_bounds_utc.return_value = ("2026-10-19T22:00:00", "2026-10-20T22:00:00")
    mdb.sales_summary.return_value = {"count": 0, "total_eur": 0.0}
    with patch("web.api_ma.config") as mcfg:
        mcfg.get.return_value = ""
        mcfg.send_mode.return_value = "disabled"
        assert c.get("/api/ma/pipeline", headers=h).status_code == 200
        assert c.get("/api/ma/dashboard", headers=h).status_code == 200
    assert mdb.pipeline_threads.call_count == 1


def test_pipeline_requires_auth(client):
    c, mdb = client
    res = c.get("/api/ma/pipeline")  # no header
    assert res.status_code == 422


def test_pipeline_rejects_bad_hash(client):
    c, mdb = client
    res = c.get(
        "/api/ma/pipeline",
        headers={"X-Telegram-Init-Data": "user=%7B%22id%22%3A1%7D&auth_date=99&hash=fake"},
    )
    assert res.status_code == 401


def _row_with_flags(**overrides):
    """Как _row(), но включает is_pinned и operator_unread."""
    defaults = {
        "id": 1,
        "gmail_thread_id": "thread_abc",
        "ad_title": "Sitzbank",
        "ad_price": "1500€",
        "ad_url": None,
        "buyer_display_name": "Osman",
        "deal_brief_json": None,
        "last_event_at": "2026-05-10T10:00:00",
        "last_event_kind": "in",
        "pending_drafts_count": 0,
        "any_sent_count": 1,
        "real_sent_count": 1,
        "autopilot_active": 0,
        "is_pinned": 0,
        "operator_unread": 0,
    }
    defaults.update(overrides)
    row = MagicMock()
    row.__getitem__.side_effect = defaults.__getitem__
    row.keys.return_value = list(defaults.keys())
    return row


def test_pipeline_includes_is_pinned_and_operator_unread(client):
    c, mdb = client
    mdb.pipeline_threads.return_value = [
        _row_with_flags(gmail_thread_id="t1", is_pinned=0, operator_unread=1),
    ]
    init = make_init_data(TEST_USER)
    res = c.get("/api/ma/pipeline", headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    item = res.json()["red"][0]
    assert item["is_pinned"] is False
    assert item["operator_unread"] is True


def test_pipeline_pinned_thread_goes_to_pinned_section(client):
    c, mdb = client
    mdb.pipeline_threads.return_value = [
        _row_with_flags(gmail_thread_id="t1", is_pinned=1, last_event_kind="in"),
        _row_with_flags(gmail_thread_id="t2", is_pinned=0, last_event_kind="in"),
    ]
    init = make_init_data(TEST_USER)
    res = c.get("/api/ma/pipeline", headers={"X-Telegram-Init-Data": init})
    body = res.json()
    assert "pinned" in body
    assert len(body["pinned"]) == 1
    assert body["pinned"][0]["thread_id"] == "t1"
    assert len(body["red"]) == 1
    assert body["red"][0]["thread_id"] == "t2"


def test_pipeline_deal_numbers_tags_maybe_same(client):
    """Числа торга, теги, «возможно тот же» — пакетными запросами, без запроса на тред."""
    c, mdb = client
    mdb.pipeline_threads.return_value = [_row(gmail_thread_id="t1", buyer_name="osman@x", ad_id="AD1",
                                              account_id=3, client_lang="de", autopilot_floor_price_eur=None)]
    conn = mdb.get_conn.return_value.__enter__.return_value

    def execute(sql, *a):
        res = MagicMock()
        data = []
        if "negotiation_state" in sql:
            data = [{"gmail_thread_id": "t1", "floor_eur": 350, "our_last_offer_eur": 420,
                     "buyer_last_offer_eur": 300}]
        elif "ad_briefs" in sql:
            data = [{"ad_id": "AD1", "min_price_eur": 380}]
        elif "client_profiles" in sql:
            data = [{"buyer_email": "osman@x", "tags_json": '["Торгуется"]'}]
        elif "norm_name" in sql:
            data = [{"account_id": 3, "k": "osman"}]
        res.__iter__.return_value = iter(data)
        return res
    conn.execute.side_effect = execute
    init = make_init_data(TEST_USER)
    item = c.get("/api/ma/pipeline", headers={"X-Telegram-Init-Data": init}).json()["red"][0]
    assert (item["offer_eur"], item["our_last_eur"], item["floor_eur"]) == (300, 420, 380)
    assert item["tags"] == ["Торгуется"] and item["maybe_same"] is True and item["client_lang"] == "de"
    assert item["ad_price_eur"] == 1500
