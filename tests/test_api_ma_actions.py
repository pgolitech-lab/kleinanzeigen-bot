"""TestClient тесты для action endpoints под /api/ma/messages/{id}/*."""
from __future__ import annotations
from unittest.mock import patch, MagicMock, call

import pytest
from fastapi.testclient import TestClient

from tests.conftest import make_init_data, TEST_BOT_TOKEN


TEST_USER = {"id": 999, "first_name": "Pg", "username": "pgtest"}


def _row(**fields):
    row = MagicMock()
    row.__getitem__.side_effect = fields.__getitem__
    row.keys.return_value = list(fields.keys())
    return row


def _full_msg_row(**overrides):
    defaults = {
        "id": 123,
        "gmail_thread_id": "abc",
        "status": "pending",
        "direction": "in",
        "ad_title": "Sitzbank",
        "ad_price": "1500€",
        "ad_url": "https://x/2812",
        "ad_id": "2812",
        "buyer_display_name": "Osman",
        "buyer_name": "osman@gmx.de",
        "client_lang": "de",
        "de_client": "Hallo",
        "ru_client": "Привет",
        "ru_answer": "ответ",
        "de_answer": "Antwort",
        "ru_translation": "ответ-back",
        "deal_brief_json": None,
        "extra_notes": None,
        "is_auto_ack": 0,
    }
    defaults.update(overrides)
    return _row(**defaults)


@pytest.fixture
def client():
    with patch("modules.tg_init_data.config") as mc, \
         patch("web.api_ma.db") as mdb, \
         patch("web.api_ma.telegram_bot") as mtb, \
         patch("web.api_ma.operator_lock") as mol, \
         patch("web.api_ma.scheduler") as msched, \
         patch("web.api_ma.config.send_mode", return_value="disabled"), \
         patch("web.api_ma.claude") as mclaude:
        mc.telegram_bot_token.return_value = TEST_BOT_TOKEN
        mc.telegram_authorized_ids.return_value = {"999"}
        mdb.get_message.return_value = _full_msg_row()
        mdb.find_related_inquiries.return_value = []
        mdb.get_thread_autopilot.return_value = None
        mtb._claim_lock.return_value = None
        mtb._release_lock.return_value = None
        mol.state.return_value = ("@pgtest#999", 1700000000.0)
        mol.remaining_min.return_value = 5
        # db.get_conn() — контекст-менеджер; по умолчанию устаревших черновиков нет
        conn_cm = MagicMock()
        conn_cm.__enter__.return_value.execute.return_value.fetchall.return_value = []
        mdb.get_conn.return_value = conn_cm
        # серверный языковой guard: по умолчанию ИИ подтверждает язык клиента
        mclaude.detect_text_lang.return_value = {"lang": "de"}
        from web import api_ma as _api_ma
        _api_ma._lang_ok_cache.clear()
        from web.app import app
        yield TestClient(app), mdb, mtb, msched, mclaude


def test_send_success(client):
    c, mdb, mtb, msched, mclaude = client
    msched.send_one.return_value = {"kind": "ok", "message": "sent"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    msched.send_one.assert_called_once_with(123)
    mtb._release_lock.assert_called_once_with(123, "@pgtest#999")  # только свой лок


def test_send_learns_lesson_in_background_only_when_sent(client, monkeypatch):
    """После УСПЕШНОЙ отправки — learn_from_sent в фоне; не отправлено — урока нет."""
    from web import api_ma
    c, mdb, mtb, msched, mclaude = client
    msched.send_one.return_value = {"kind": "ok", "message": "sent"}
    h = {"X-Telegram-Init-Data": make_init_data(TEST_USER)}
    pool = MagicMock()
    monkeypatch.setattr(api_ma, "_LEARN_POOL", pool)
    pending, sent = _full_msg_row(), _full_msg_row(status="sent")
    mdb.get_message.side_effect = [pending, sent]
    assert c.post("/api/ma/messages/123/send", headers=h).status_code == 200
    pool.submit.assert_called_once_with(api_ma._learn_from_sent, 123)

    pool.submit.reset_mock()
    mdb.get_message.side_effect = [pending, _full_msg_row(status="not_sent_disabled")]
    assert c.post("/api/ma/messages/123/send", headers=h).status_code == 200
    pool.submit.assert_not_called()


def test_send_blocks_cyrillic_to_german_client(client):
    """Кириллический текст немецкому клиенту без force → 409, ничего не отправлено."""
    c, mdb, mtb, msched, mclaude = client
    mdb.get_message.return_value = _full_msg_row(
        de_answer="Здравствуйте, товар ещё в продаже")
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 409
    assert "языке клиента" in res.json()["detail"]["message"]
    assert res.json()["detail"]["code"] == "lang_guard"
    msched.send_one.assert_not_called()


def test_send_force_bypasses_lang_guard(client):
    """Оператор явно подтвердил «отправить как есть» → уходит несмотря на кириллицу."""
    c, mdb, mtb, msched, mclaude = client
    mdb.get_message.return_value = _full_msg_row(
        de_answer="Здравствуйте, товар ещё в продаже")
    msched.send_one.return_value = {"kind": "ok", "message": "sent"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 json={"mode": "as_is", "force": True},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    msched.send_one.assert_called_once_with(123)


def test_send_cyrillic_ok_for_ru_client(client):
    """Клиент пишет по-русски (client_lang=ru) → кириллица легитимна, guard молчит."""
    c, mdb, mtb, msched, mclaude = client
    mdb.get_message.return_value = _full_msg_row(
        client_lang="ru", de_answer="Здравствуйте, ещё продаётся")
    msched.send_one.return_value = {"kind": "ok", "message": "sent"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    msched.send_one.assert_called_once_with(123)


def test_send_translate_mode(client):
    """mode=translate: текст переводится на язык клиента, пишется в БД, потом send."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_only.return_value = {"translation": "Guten Tag, noch verfügbar"}
    msched.send_one.return_value = {"kind": "ok", "message": "sent"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 json={"mode": "translate", "text": "Здравствуйте, ещё доступно"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    mclaude.translate_only.assert_called_once_with(
        "Здравствуйте, ещё доступно", target_lang="de", source_lang="ru")
    mdb.update_draft_guarded.assert_called_once_with(
        123, de_answer="Guten Tag, noch verfügbar",
        ru_answer="Здравствуйте, ещё доступно",
        ru_translation="Здравствуйте, ещё доступно", status="edited")
    msched.send_one.assert_called_once_with(123)


def test_send_translate_mode_empty_translation_aborts(client):
    """Перевод вернулся пустым → 500, отправки нет."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_only.return_value = {"translation": "  "}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 json={"mode": "translate", "text": "Привет"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 500
    msched.send_one.assert_not_called()


def test_send_translate_result_in_wrong_language_aborts(client):
    """Перевод вернул кириллицу немецкому клиенту → 409, в БД и клиенту ничего не уходит."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_only.return_value = {"translation": "Здравствуйте, ещё доступно"}
    res = c.post("/api/ma/messages/123/send",
                 json={"mode": "translate", "text": "Здравствуйте, ещё доступно"},
                 headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    assert res.status_code == 409
    mdb.update_draft_guarded.assert_not_called()
    msched.send_one.assert_not_called()


def test_send_rejects_unknown_mode(client):
    c, mdb, mtb, msched, mclaude = client
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 json={"mode": "yolo"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 422
    msched.send_one.assert_not_called()


def test_send_409_when_locked_by_other(client):
    c, mdb, mtb, msched, mclaude = client
    mtb._claim_lock.return_value = "@other#222"
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 409
    msched.send_one.assert_not_called()


def test_send_500_on_smtp_failure(client):
    c, mdb, mtb, msched, mclaude = client
    msched.send_one.return_value = {"kind": "error", "message": "SMTP timeout"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 500
    body = res.json()
    assert "SMTP timeout" in body["detail"]
    # Lock не освобождаем при ошибке — оператор может попробовать ещё
    mtb._release_lock.assert_not_called()


def test_send_closes_stale_older_drafts(client):
    """После отправки старые pending-черновики треда закрываются (status='skipped')."""
    c, mdb, mtb, msched, mclaude = client
    msched.send_one.return_value = {"kind": "ok", "message": "sent"}
    conn_cm = MagicMock()
    conn = conn_cm.__enter__.return_value
    conn.execute.return_value.fetchall.return_value = [_row(id=2122), _row(id=2138)]
    mdb.get_conn.return_value = conn_cm

    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 json={"mode": "as_is"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    assert set(res.json()["closed_drafts"]) == {2122, 2138}
    # UPDATE ограничен тем же тредом и только более старыми id
    update_sql, update_args = conn.execute.call_args_list[-1][0]
    assert "UPDATE messages SET status='skipped'" in update_sql
    assert "id < ?" in update_sql
    assert update_args == ("abc", 123)


def test_send_without_stale_drafts_closes_nothing(client):
    c, mdb, mtb, msched, mclaude = client
    msched.send_one.return_value = {"kind": "ok", "message": "sent"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 json={"mode": "as_is"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    assert res.json()["closed_drafts"] == []


def test_send_failure_keeps_drafts_open(client):
    """SMTP упал → ничего не закрываем."""
    c, mdb, mtb, msched, mclaude = client
    msched.send_one.return_value = {"kind": "error", "message": "SMTP timeout"}
    conn_cm = MagicMock()
    conn_cm.__enter__.return_value.execute.return_value.fetchall.return_value = [_row(id=2122)]
    mdb.get_conn.return_value = conn_cm
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/send",
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 500
    mdb.get_conn.assert_not_called()


def test_translate_draft_cyrillic_source(client):
    """RU-текст → перевод на язык клиента, сохранение в de_answer + RU-зеркало. Отправки НЕТ."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_only.return_value = {"translation": "Guten Tag, noch verfügbar"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/translate-draft",
                 json={"text": "Здравствуйте, ещё доступно"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    mclaude.translate_only.assert_called_once_with(
        "Здравствуйте, ещё доступно", target_lang="de", source_lang="ru")
    mdb.update_draft_guarded.assert_called_once_with(
        123, de_answer="Guten Tag, noch verfügbar",
        status="edited",
        ru_answer="Здравствуйте, ещё доступно",
        ru_translation="Здравствуйте, ещё доступно")
    msched.send_one.assert_not_called()


def test_translate_draft_non_cyrillic_source(client):
    """Не-кириллический исходник: source_lang не форсится; RU-зеркало = обратный перевод итога
    (иначе осталось бы от прежнего текста)."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_only.side_effect = [{"translation": "Guten Tag"}, {"translation": "Добрый день"}]
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/translate-draft",
                 json={"text": "Hello, is it available?"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    assert mclaude.translate_only.call_args_list[0] == call(
        "Hello, is it available?", target_lang="de", source_lang=None)
    assert mclaude.translate_only.call_args_list[1] == call("Guten Tag", target_lang="ru", source_lang="de")
    mdb.update_draft_guarded.assert_called_once_with(
        123, de_answer="Guten Tag", status="edited", ru_answer="Добрый день", ru_translation="Добрый день")


def test_translate_draft_defaults_to_db_draft(client):
    """Без text в body переводится de_answer из БД."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_only.return_value = {"translation": "Antwort-DE"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/translate-draft",
                 json={},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    assert mclaude.translate_only.call_args_list[0] == call(
        "Antwort", target_lang="de", source_lang=None)


def test_translate_draft_empty_400(client):
    """Пустой текст и пустой de_answer в БД → 400."""
    c, mdb, mtb, msched, mclaude = client
    mdb.get_message.return_value = _full_msg_row(de_answer="")
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/translate-draft",
                 json={"text": "  "},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 400
    mclaude.translate_only.assert_not_called()


def test_translate_draft_empty_translation_500(client):
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_only.return_value = {"translation": ""}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/translate-draft",
                 json={"text": "Привет"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 500
    mdb.update_draft_guarded.assert_not_called()


def test_translate_draft_409_when_locked(client):
    c, mdb, mtb, msched, mclaude = client
    mtb._claim_lock.return_value = "@other#222"
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/translate-draft",
                 json={"text": "Привет"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 409
    mclaude.translate_only.assert_not_called()


def test_lang_check_match(client):
    """Haiku подтвердил язык клиента → match=true."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.detect_text_lang.return_value = {"lang": "de"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/lang-check",
                 json={"text": "Guten Tag, noch verfügbar"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    assert res.json() == {"detected_lang": "de", "client_lang": "de", "match": True}
    mclaude.detect_text_lang.assert_called_once_with("Guten Tag, noch verfügbar")


def test_lang_check_mismatch(client):
    """Английский текст немецкому клиенту → match=false (эвристика такое не ловит)."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.detect_text_lang.return_value = {"lang": "en"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/lang-check",
                 json={"text": "Hello, still available"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    assert res.json()["match"] is False
    assert res.json()["detected_lang"] == "en"


def test_lang_check_neutral_und_matches(client):
    """Языково-нейтральный текст (lang='und') не блокирует отправку."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.detect_text_lang.return_value = {"lang": "und"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/lang-check",
                 json={"text": "Ok, 100€"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    assert res.json()["match"] is True


def test_lang_check_defaults_to_db_draft(client):
    """Без text в body проверяется de_answer из БД."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.detect_text_lang.return_value = {"lang": "de"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/lang-check",
                 json={},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    mclaude.detect_text_lang.assert_called_once_with("Antwort")


def test_lang_check_empty_400(client):
    c, mdb, mtb, msched, mclaude = client
    mdb.get_message.return_value = _full_msg_row(de_answer="")
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/lang-check",
                 json={"text": " "},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 400
    mclaude.detect_text_lang.assert_not_called()


def test_lang_check_502_on_llm_failure(client):
    """Haiku недоступен → 502; фронт не разблокирует, эвристика и /send-guard остаются."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.detect_text_lang.side_effect = RuntimeError("API down")
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/lang-check",
                 json={"text": "Guten Tag"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 502


def test_skip_success(client):
    c, mdb, mtb, msched, mclaude = client
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/skip",
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    body = res.json()
    assert body["ok"] is True
    assert body["status"] == "skipped"
    mdb.update_message.assert_called_once_with(123, status="skipped")
    mtb._release_lock.assert_called_once_with(123)


def test_sold_success(client):
    c, mdb, mtb, msched, mclaude = client
    mdb.mark_thread_sold.return_value = {
        "thread_id": "t-abc", "ad_id": "a-1", "closed_other_threads": [],
    }
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/sold",
                 json={"price_eur": 1300, "close_other_threads_for_ad": False},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    body = res.json()
    assert body["status"] == "skipped_sold"
    assert body["sold_price_eur"] == 1300
    assert body["closed_other_threads"] == []
    mdb.mark_thread_sold.assert_called_once_with(
        123, sold_price_eur=1300.0, close_other_threads_for_ad=False,
    )


def test_sold_with_close_other(client):
    c, mdb, mtb, msched, mclaude = client
    mdb.mark_thread_sold.return_value = {
        "thread_id": "t-abc", "ad_id": "a-1", "closed_other_threads": ["t-x", "t-y"],
    }
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/sold",
                 json={"price_eur": 950, "close_other_threads_for_ad": True},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    body = res.json()
    assert body["closed_other_threads"] == ["t-x", "t-y"]
    mdb.mark_thread_sold.assert_called_once_with(
        123, sold_price_eur=950.0, close_other_threads_for_ad=True,
    )


def test_sold_rejects_negative_price(client):
    c, mdb, mtb, msched, mclaude = client
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/sold",
                 json={"price_eur": -10, "close_other_threads_for_ad": False},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 422


def test_action_endpoints_require_auth(client):
    c, mdb, mtb, msched, mclaude = client
    for path in ["/api/ma/messages/123/send", "/api/ma/messages/123/skip"]:
        res = c.post(path)
        assert res.status_code == 422
    # sold has required body — sends 422 either without auth or without body
    res = c.post("/api/ma/messages/123/sold")
    assert res.status_code == 422

def test_regenerate_valid_strategy(client):
    """Регенерация идёт через scheduler.regenerate_draft (контекст: история, бриф, уроки)."""
    c, mdb, mtb, msched, mclaude = client
    msched.regenerate_draft.return_value = {"kind": "regenerated", "result": {}}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/regenerate",
                 json={"strategy": "harsh"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    # Возвращается полный review payload (как GET /messages/{id})
    assert res.json()["msg_id"] == 123
    msched.regenerate_draft.assert_called_once_with(123, "harsh")
    mclaude.regenerate_with_strategy.assert_not_called()  # голый вызов без контекста — нет
    # Lock остаётся (intermediate)
    mtb._release_lock.assert_not_called()


def test_regenerate_error_returns_500(client):
    c, mdb, mtb, msched, mclaude = client
    msched.regenerate_draft.return_value = {"kind": "error", "message": "LLM упал"}
    res = c.post("/api/ma/messages/123/regenerate", json={"strategy": "harsh"},
                 headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    assert res.status_code == 500 and "LLM упал" in res.text


def test_regenerate_invalid_strategy_422(client):
    c, mdb, mtb, msched, mclaude = client
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/regenerate",
                 json={"strategy": "evil"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 422
    mclaude.regenerate_with_strategy.assert_not_called()


def test_regenerate_409_when_locked(client):
    c, mdb, mtb, msched, mclaude = client
    mtb._claim_lock.return_value = "@other#222"
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/regenerate",
                 json={"strategy": "harsh"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 409


def test_regenerate_all_5_valid_strategies(client):
    c, mdb, mtb, msched, mclaude = client
    mclaude.regenerate_with_strategy.return_value = {
        "ru_answer": "x", "client_answer": "y", "ru_translation": "z",
        "deal_summary_ru": "", "expected_next": "", "negotiated_price_eur": None,
        "client_assessment": "",
    }
    init = make_init_data(TEST_USER)
    for strategy in ["fest", "harsh", "friend", "short", "regen"]:
        res = c.post("/api/ma/messages/123/regenerate",
                     json={"strategy": strategy},
                     headers={"X-Telegram-Init-Data": init})
        assert res.status_code == 200, f"strategy={strategy} failed"


def test_edit_ru_success(client):
    c, mdb, mtb, msched, mclaude = client
    # перевод + обратный перевод — один вызов translate_with_back
    mclaude.translate_with_back.return_value = {
        "translation": "Neue DE Text", "back_translation": "Новый back", "target_lang": "de"}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/edit-ru",
                 json={"text": "Новый RU текст"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    body = res.json()
    assert body["msg_id"] == 123
    mclaude.translate_with_back.assert_called_once()
    mclaude.translate_only.assert_not_called()
    args, kwargs = mdb.update_draft_guarded.call_args
    assert kwargs["ru_answer"] == "Новый RU текст"
    assert kwargs["de_answer"] == "Neue DE Text"
    assert kwargs["ru_translation"] == "Новый back"
    assert kwargs["status"] == "edited"


def test_edit_de_success(client):
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_only.return_value = "Новый back-translation"
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/edit-de",
                 json={"text": "Neuer DE Text"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    # translate_only вызывается ОДИН раз — только back-translate
    assert mclaude.translate_only.call_count == 1
    args, kwargs = mdb.update_draft_guarded.call_args
    assert kwargs["de_answer"] == "Neuer DE Text"
    assert kwargs["ru_translation"] == "Новый back-translation"
    assert kwargs["ru_answer"] == "Новый back-translation"  # вкладка «По-русски» не отстаёт от DE
    assert kwargs["status"] == "edited"


def test_edit_de_llm_failure_is_502_not_500(client):
    from modules.claude_utils import LLMResponseError
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_only.side_effect = LLMResponseError("перевод: ответ не JSON: 'пришлите текст'")
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/edit-de",
                 json={"text": "Neuer DE Text"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 502
    assert "Черновик не изменён" in res.json()["detail"]
    mdb.update_draft_guarded.assert_not_called()


def test_edit_ru_llm_failure_is_502_not_500(client):
    from modules.claude_utils import LLMResponseError
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_with_back.side_effect = LLMResponseError("перевод: ответ не JSON")
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/edit-ru",
                 json={"text": "Новый RU текст"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 502
    mdb.update_draft_guarded.assert_not_called()


def test_edit_ru_empty_text_422(client):
    c, mdb, mtb, msched, mclaude = client
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/edit-ru",
                 json={"text": ""},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 422


def test_edit_ru_too_long_422(client):
    c, mdb, mtb, msched, mclaude = client
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/edit-ru",
                 json={"text": "x" * 5000},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 422


def test_price_success(client):
    c, mdb, mtb, msched, mclaude = client
    msched.regenerate_draft_with_price.return_value = {"kind": "regenerated", "result": {}}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/price",
                 json={"eur": 1400},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    msched.regenerate_draft_with_price.assert_called_once_with(123, 1400)


def test_price_invalid_negative_422(client):
    c, mdb, mtb, msched, mclaude = client
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/price",
                 json={"eur": -10},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 422


def test_price_invalid_too_high_422(client):
    c, mdb, mtb, msched, mclaude = client
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/price",
                 json={"eur": 999999},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 422


def test_instruction_success(client):
    c, mdb, mtb, msched, mclaude = client
    msched.regenerate_draft_with_instruction.return_value = {"kind": "regenerated", "result": {}}
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/instruction",
                 json={"text": "Скажи что доставим завтра"},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 200
    msched.regenerate_draft_with_instruction.assert_called_once_with(123, "Скажи что доставим завтра")


def test_instruction_empty_422(client):
    c, mdb, mtb, msched, mclaude = client
    init = make_init_data(TEST_USER)
    res = c.post("/api/ma/messages/123/instruction",
                 json={"text": ""},
                 headers={"X-Telegram-Init-Data": init})
    assert res.status_code == 422


def test_send_reports_kind_and_send_mode(client):
    """Фронт честно пишет, что произошло: kind от send_one + режим отправки."""
    c, mdb, mtb, msched, mclaude = client
    msched.send_one.return_value = {"kind": "skipped", "mode": "disabled", "message": "выключено"}
    body = c.post("/api/ma/messages/123/send", headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)}).json()
    assert body["kind"] == "skipped" and body["mode"] == "disabled"  # utils.sendOutcome читает res.mode


def test_price_llm_down_falls_back_to_template(client):
    """Чип цены не зависит от LLM: при отказе — шаблон на языке клиента с этой ценой, не 500."""
    c, mdb, mtb, msched, mclaude = client
    msched.regenerate_draft_with_price.return_value = {"kind": "error", "message": "❌ Перегенерация упала: x"}
    with patch("web.api_ma._client_lang", return_value="de"):
        res = c.post("/api/ma/messages/123/price", json={"eur": 430}, headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    assert res.status_code == 200 and res.json()["fallback"] is True
    kw = mdb.update_draft_guarded.call_args.kwargs
    assert "430 €" in kw["de_answer"] and kw["de_answer"].rstrip().endswith("Viele Grüße")
    with patch("web.api_ma._client_lang", return_value="tr"):  # шаблона на турецком нет — не шлём не на его языке
        res = c.post("/api/ma/messages/123/price", json={"eur": 430}, headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    assert res.status_code == 502


def test_edit_ru_409_when_sent_during_translation(client):
    """Пока шёл перевод, письмо ушло: правка отклонена 409, ушедший текст не затёрт."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_with_back.return_value = {"translation": "Neu", "back_translation": "Нов"}
    mdb.update_draft_guarded.return_value = False
    res = c.post("/api/ma/messages/123/edit-ru", json={"text": "Новый текст"},
                 headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    assert res.status_code == 409


def test_send_translate_non_russian_source_keeps_ru_mirror(client):
    """mode=translate с текстом не на русском: RU-зеркало (ru_answer/ru_translation) не затирается чужим языком."""
    c, mdb, mtb, msched, mclaude = client
    mclaude.translate_only.return_value = {"translation": "Guten Tag"}
    msched.send_one.return_value = {"kind": "ok", "message": "sent"}
    res = c.post("/api/ma/messages/123/send", json={"mode": "translate", "text": "Hello, still available?"},
                 headers={"X-Telegram-Init-Data": make_init_data(TEST_USER)})
    assert res.status_code == 200
    mclaude.translate_only.assert_called_once_with("Hello, still available?", target_lang="de", source_lang=None)
    mdb.update_draft_guarded.assert_called_once_with(123, de_answer="Guten Tag", status="edited")


# ── Серверный языковой guard: не только кириллица (аудит 2026-12) ──────────────

H = lambda: {"X-Telegram-Init-Data": make_init_data(TEST_USER)}  # noqa: E731


def test_send_blocks_english_to_german_client_by_heuristic(client):
    """Связный английский текст немецкому клиенту ловится без ИИ → 409 lang_guard."""
    c, mdb, mtb, msched, mclaude = client
    mdb.get_message.return_value = _full_msg_row(
        de_answer="Hello, the item is still available and you can pick it up at the weekend.")
    res = c.post("/api/ma/messages/123/send", headers=H())
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "lang_guard"
    mclaude.detect_text_lang.assert_not_called()
    msched.send_one.assert_not_called()


def test_send_blocks_when_llm_detects_other_lang(client):
    """Эвристика не уверена (короткий текст) → решает ИИ: другой язык → 409."""
    c, mdb, mtb, msched, mclaude = client
    mdb.get_message.return_value = _full_msg_row(de_answer="Sure, deal")
    mclaude.detect_text_lang.return_value = {"lang": "en"}
    res = c.post("/api/ma/messages/123/send", headers=H())
    assert res.status_code == 409
    assert "EN" in res.json()["detail"]["message"]
    msched.send_one.assert_not_called()


def test_send_fail_closed_when_lang_check_unavailable(client):
    """ИИ недоступен и эвристика не уверена → без force не отправляем; с force — уходит."""
    c, mdb, mtb, msched, mclaude = client
    mdb.get_message.return_value = _full_msg_row(de_answer="Sure, deal")
    mclaude.detect_text_lang.side_effect = RuntimeError("CLI down")
    msched.send_one.return_value = {"kind": "ok", "message": "sent"}
    res = c.post("/api/ma/messages/123/send", headers=H())
    assert res.status_code == 409
    assert res.json()["detail"]["code"] == "lang_guard"
    msched.send_one.assert_not_called()
    res = c.post("/api/ma/messages/123/send", json={"force": True}, headers=H())
    assert res.status_code == 200
    msched.send_one.assert_called_once_with(123)


def test_send_und_text_not_blocked(client):
    """Языково-нейтральный текст ('und': «Ok», числа) не блокируется."""
    c, mdb, mtb, msched, mclaude = client
    mdb.get_message.return_value = _full_msg_row(de_answer="Ok 👍")
    mclaude.detect_text_lang.return_value = {"lang": "und"}
    msched.send_one.return_value = {"kind": "ok", "message": "sent"}
    assert c.post("/api/ma/messages/123/send", headers=H()).status_code == 200


def test_send_reuses_lang_check_verdict(client):
    """/lang-check подтвердил язык → /send не зовёт ИИ второй раз на тот же текст."""
    c, mdb, mtb, msched, mclaude = client
    mdb.get_message.return_value = _full_msg_row(de_answer="Passt, bis dann")
    mclaude.detect_text_lang.return_value = {"lang": "de"}
    msched.send_one.return_value = {"kind": "ok", "message": "sent"}
    assert c.post("/api/ma/messages/123/lang-check", json={}, headers=H()).json()["match"] is True
    assert c.post("/api/ma/messages/123/send", headers=H()).status_code == 200
    assert mclaude.detect_text_lang.call_count == 1


def test_regenerate_allowed_on_skipped(client):
    """«Пропущено» — не финал: оператор передумал, регенерация идёт (раньше 500)."""
    c, mdb, mtb, msched, mclaude = client
    mdb.get_message.return_value = _full_msg_row(status="skipped")
    msched.regenerate_draft.return_value = {"kind": "regenerated", "message": "ok"}
    res = c.post("/api/ma/messages/123/regenerate", json={"strategy": "friend"}, headers=H())
    assert res.status_code == 200
    msched.regenerate_draft.assert_called_once()
