"""QA «ленивый продажник»: продажа с любого треда (S-01), «сегодня» по Берлину одним источником (S-03),
принятие уверенных находок разом (S-04)."""
from __future__ import annotations
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_init_data, TEST_BOT_TOKEN

TEST_USER = {"id": 999, "first_name": "Pg", "username": "pgtest"}
H = lambda: {"X-Telegram-Init-Data": make_init_data(TEST_USER)}  # noqa: E731


def _row(**d):
    r = MagicMock()
    r.__getitem__.side_effect = d.__getitem__
    r.keys.return_value = d.keys()
    r.get.side_effect = d.get
    return r


@pytest.fixture
def client():
    with patch("modules.tg_init_data.config") as mc, patch("web.api_ma.db") as mdb, \
         patch("web.api_ma.telegram_bot") as mtb:
        mc.telegram_bot_token.return_value = TEST_BOT_TOKEN
        mc.telegram_authorized_ids.return_value = {"999"}
        mtb._claim_lock.return_value = None
        mdb.mark_thread_sold.return_value = {"thread_id": "t1", "ad_id": "a", "closed_other_threads": []}
        from web.app import app
        yield TestClient(app), mdb


def _thread(mdb, brief=None, ad_price="450 €", status="pending", sent_at=None):
    mdb.thread_history.return_value = [_row(id=7, direction="in", deal_brief_json=brief, ad_price=ad_price,
                                            extra_notes=None, status=status, sent_at=sent_at,
                                            sent_message_id=None, account_id=3, ad_title="Bank",
                                            buyer_display_name="Klaus", buyer_name="k@x")]
    conn = mdb.get_conn.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = None  # в очереди ничего


def test_sold_price_required_and_stock_from_db(client):
    c, mdb = client
    _thread(mdb)
    assert c.post("/api/ma/threads/t1/sold", json={}, headers=H()).status_code == 422
    assert c.post("/api/ma/threads/t1/sold", json={"price_eur": 0}, headers=H()).status_code == 422
    mdb.mark_thread_sold.return_value = {"thread_id": "t1", "ad_id": "a", "closed_other_threads": [],
                                         "stock": {"product_id": 5, "qty_after": 2, "stock_tracked": True}}
    with patch("modules.inventory.record_sale", return_value={"product_id": 5, "qty_after": 2,
                                                              "stock_tracked": True, "created": False}) as rs:
        r = c.post("/api/ma/threads/t1/sold", json={"price_eur": 300, "note": "забрал сам",
                                                    "close_other_threads_for_ad": True}, headers=H())
    assert r.status_code == 200
    assert r.json()["stock"] == {"product_id": 5, "qty_after": 2, "stock_tracked": True}
    assert r.json()["others_kept_stock_left"] == 2  # другие треды не закрыты — на складе ещё 2
    # повтор после db идемпотентен по треду, но с заголовком — находит товар и без привязки ad_id
    assert rs.call_args.kwargs["ad_title"] == "Bank" and rs.call_args.kwargs["gmail_thread_id"] == "t1"
    assert mdb.mark_thread_sold.call_args.kwargs["sold_price_eur"] == 300.0
    assert "забрал сам" in mdb.update_message.call_args.kwargs["extra_notes"]


def test_sold_product_not_found_reported(client):
    c, mdb = client
    _thread(mdb)
    mdb.mark_thread_sold.return_value = {"thread_id": "t1", "ad_id": "a", "closed_other_threads": [], "stock": None}
    with patch("modules.inventory.record_sale", return_value={"product_id": None, "qty_after": None,
                                                              "stock_tracked": False}):
        r = c.post("/api/ma/threads/t1/sold", json={"price_eur": 300}, headers=H())
    assert r.json()["stock"]["product_id"] is None  # фронт: «товар не найден на складе — привяжите»


def test_sold_on_answered_thread_keeps_sent_row(client):
    """Последнее письмо уже отвечено: наш отправленный ответ не превращается в skipped_sold —
    продажа отдельной строкой, тред закрыт."""
    c, mdb = client
    _thread(mdb, status="sent", sent_at="2026-10-19T10:00:00")
    mdb.add_manual_sale.return_value = {"msg_id": 99, "thread_id": "manual-x"}
    with patch("modules.inventory.record_sale", return_value={"product_id": None}) as rs:
        r = c.post("/api/ma/threads/t1/sold", json={"price_eur": 300}, headers=H())
    # склад — под синтетическим тредом продажи и как manual: sync_sales не спишет второй раз
    assert rs.call_args.kwargs["source"] == "manual"
    assert rs.call_args.kwargs["gmail_thread_id"] == "manual-x"
    assert r.status_code == 200 and r.json()["separate_sale"] == {"msg_id": 99, "thread_id": "manual-x"}
    mdb.mark_thread_sold.assert_not_called()
    assert mdb.add_manual_sale.call_args.kwargs["sold_price_eur"] == 300.0
    mdb.close_thread.assert_called_once()


def test_sold_refused_while_letter_queued(client):
    c, mdb = client
    _thread(mdb)
    mdb.get_conn.return_value.__enter__.return_value.execute.return_value.fetchone.return_value = {"id": 7}
    assert c.post("/api/ma/threads/t1/sold", json={"price_eur": 1}, headers=H()).status_code == 409
    mdb.mark_thread_sold.assert_not_called()


def test_accept_confident(client):
    c, mdb = client
    mdb.accept_detected_bulk.return_value = {"applied": [{"detection_id": 1}], "skipped": []}
    r = c.post("/api/ma/detected-sales/accept-confident", json={"min_confidence": "medium"}, headers=H())
    assert r.json()["applied"] == [{"detection_id": 1}]
    mdb.accept_detected_bulk.assert_called_once_with("medium")
    assert c.post("/api/ma/detected-sales/accept-confident", json={"min_confidence": "low"},
                  headers=H()).status_code == 422


def test_dashboard_sold_today_from_db_sales_summary(client):
    """«Продано сегодня» — db.sales_summary(сегодня по Берлину), как экран «Продажи» и бот."""
    c, mdb = client
    mdb.pipeline_threads.return_value = []
    conn = mdb.get_conn.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.return_value = {"c": 0, "s": 0}
    mdb.berlin_day_bounds_utc.return_value = ("2026-10-19T22:00:00", "2026-10-20T22:00:00")
    mdb.sales_summary.return_value = {"count": 2, "total_eur": 500.0}
    from web import api_ma
    from modules.db_sales import today_berlin
    api_ma.invalidate_pipeline_cache()
    with patch("web.api_ma.config") as mcfg:
        mcfg.get.return_value = ""
        body = c.get("/api/ma/dashboard", headers=H()).json()
    assert body["today"]["sold"] == 2
    assert mdb.sales_summary.call_args_list[0].args == (today_berlin(), today_berlin())


def test_detected_sales_evidence_translated_and_cached(client):
    c, mdb = client
    from web import api_ma
    api_ma._EVIDENCE_RU.clear()
    det = dict(id=11, gmail_thread_id="t", confidence="high", sold_price_eur=300, detected_ad_title="X",
               detected_sold_at=None, evidence="Ich nehme es für 300", thread_ad_title="X",
               thread_ad_price="350 €", buyer_display_name="B", buyer_name="b", account_name="a")
    det_ru = dict(det, id=12, evidence="Беру за 300")
    mdb.list_pending_detections.return_value = [_row(**det), _row(**det_ru)]
    with patch("web.api_ma.claude") as mcl:
        mcl.translate_only.return_value = {"translation": "Беру за 300"}
        items = c.get("/api/ma/detected-sales", headers=H()).json()["items"]
        c.get("/api/ma/detected-sales", headers=H())
    assert [i["evidence_ru"] for i in items] == ["Беру за 300", "Беру за 300"]
    assert mcl.translate_only.call_count == 1  # кириллица не переводится, повтор — из кэша


def test_detected_sales_slow_translation_does_not_block_screen(client, monkeypatch):
    """Медленный перевод цитат не держит экран: отдаём оригинал, перевод доезжает в кэш фоном."""
    import threading
    c, mdb = client
    from web import api_ma
    api_ma._EVIDENCE_RU.clear()
    api_ma._EVIDENCE_INFLIGHT.clear()
    monkeypatch.setattr(api_ma, "EVIDENCE_WAIT_SEC", 0.05)
    det = dict(id=21, gmail_thread_id="t", confidence="high", sold_price_eur=300, detected_ad_title="X",
               detected_sold_at=None, evidence="Ich nehme es", thread_ad_title="X",
               thread_ad_price="350 €", buyer_display_name="B", buyer_name="b", account_name="a")
    mdb.list_pending_detections.return_value = [_row(**det)]
    gate = threading.Event()

    def slow(*a, **k):
        gate.wait(5)
        return {"translation": "Беру"}
    with patch("web.api_ma.claude") as mcl:
        mcl.translate_only.side_effect = slow
        first = c.get("/api/ma/detected-sales", headers=H()).json()["items"][0]
        assert first["evidence_ru"] is None and first["evidence"] == "Ich nehme es"
        c.get("/api/ma/detected-sales", headers=H())          # повтор не плодит второй перевод
        assert mcl.translate_only.call_count == 1
        gate.set()
        for _ in range(100):
            if 21 in api_ma._EVIDENCE_RU:
                break
            threading.Event().wait(0.02)
        again = c.get("/api/ma/detected-sales", headers=H()).json()["items"][0]
    assert again["evidence_ru"] == "Беру" and mcl.translate_only.call_count == 1


def test_repeat_sold_on_answered_thread_is_idempotent(client):
    """Двойной тап «Продано» на отвеченном треде: вторая продажа не создаётся (already:true)."""
    c, mdb = client
    _thread(mdb, status="sent", sent_at="2026-10-19T10:00:00")
    conn = mdb.get_conn.return_value.__enter__.return_value
    conn.execute.return_value.fetchone.side_effect = [None, {"id": 99, "gmail_thread_id": "manual-x",
                                                             "sold_price_eur": 300.0}]
    r = c.post("/api/ma/threads/t1/sold", json={"price_eur": 300}, headers=H())
    assert r.status_code == 200 and r.json()["already"] is True
    assert r.json()["separate_sale"] == {"msg_id": 99, "thread_id": "manual-x"}
    mdb.add_manual_sale.assert_not_called()


def test_repeat_skip_is_409(client):
    c, mdb = client
    mdb.get_message.return_value = _row(id=7, status="skipped", sent_at=None, sent_message_id=None)
    assert c.post("/api/ma/messages/7/skip", headers=H()).status_code == 409
    mdb.get_message.return_value = _row(id=7, status="sent_debug", sent_at="x", sent_message_id="m")
    assert c.post("/api/ma/messages/7/skip", headers=H()).status_code == 409
    mdb.update_message.assert_not_called()
