// Общие хелперы для всех экранов.

export function el(html) {
  // ВАЖНО: html здесь должен быть СТАТИЧЕСКИМ. Динамические данные —
  // через .textContent на named-узлах после el().
  const tmpl = document.createElement("template");
  tmpl.innerHTML = html.trim();
  return tmpl.content.firstChild;
}

export function esc(s) {
  return String(s ?? "")
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;");
}

export function berlinTime(iso, fmt = "short") {
  // UTC ISO → "DD.MM HH:MM" (Europe/Berlin) для оператора.
  if (!iso) return "";
  try {
    const d = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z");
    if (isNaN(d.getTime())) return iso;
    const opts = fmt === "full"
      ? { day: "2-digit", month: "2-digit", year: "numeric", hour: "2-digit", minute: "2-digit" }
      : { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" };
    return new Intl.DateTimeFormat("ru-RU", { ...opts, timeZone: "Europe/Berlin" }).format(d);
  } catch (e) {
    return iso;
  }
}

export function setLoading(mount, message = "Загрузка…") {
  mount.replaceChildren(el(`<p class="text-muted py-3">${esc(message)}</p>`));
}

export function setError(mount, message) {
  const card = el(`<div class="alert alert-danger" role="alert"><strong class="err-h">Ошибка:</strong> <span class="msg"></span></div>`);
  const text = String(message ?? "");
  // Нет связи — говорим по-человечески и сразу что делать; техническая причина — мелко
  if (/failed to fetch|networkerror|load failed|нет связи|не отвечает|timeout|таймаут/i.test(text)) {
    card.querySelector(".err-h").textContent = "Нет связи с сервером.";
    card.querySelector(".msg").textContent = "Проверьте интернет и нажмите «Повторить».";
    const tech = el(`<div class="err-tech"></div>`);
    tech.textContent = text;
    card.appendChild(tech);
  } else card.querySelector(".msg").textContent = text;
  // «Повторить» — перерисовать текущий экран (роутер слушает hashchange)
  const rb = el(`<button class="btn retry-btn" type="button">🔄 Повторить</button>`);
  rb.addEventListener("click", () => window.dispatchEvent(new HashChangeEvent("hashchange")));
  card.appendChild(el(`<div class="retry-row"></div>`)).appendChild(rb);
  mount.replaceChildren(card);
}


const _ACCT_COLORS = ["#0d6efd", "#198754", "#dc3545", "#fd7e14", "#6f42c1", "#20c997", "#d63384"];

export function accountColor(id) {
  const n = parseInt(id, 10);
  return _ACCT_COLORS[(isNaN(n) ? 0 : n) % _ACCT_COLORS.length];
}


// Чип состояния: kind ∈ red|grn|amb|blu|mut (см. .chip в app.css)
export function chip(kind, label) {
  const c = el(`<span class="chip"></span>`);
  c.classList.add(`c-${kind}`);
  c.textContent = label;
  return c;
}

// € с немецкой локалью; null → «—»
export function eur(n) {
  if (n == null) return "—";
  return n.toLocaleString("de-DE", { minimumFractionDigits: 0, maximumFractionDigits: 2 }) + " €";
}

// Расшифровка ответа /send и /compose: сервер отвечает 200 и когда письмо НЕ
// ушло (режим выключен, защита от повтора, redirect на тестовый адрес).
// res: {status?, kind?, mode?}. Без status/kind честно говорим «проверьте ленту».
// level: ok | warn | bad.
export function sendOutcome(res) {
  const st = res?.status, kind = res?.kind, mode = res?.mode;
  if (res?.queued || st === "send_queued") {
    return { level: "ok", text: "⏳ Письмо в очереди — уйдёт клиенту через несколько секунд" };
  }
  if (kind === "skipped" && mode !== "disabled" && st !== "not_sent_disabled") {
    return { level: "warn", text: "⚠️ Уже было отправлено — повторная отправка заблокирована" };
  }
  if (st === "not_sent_disabled" || mode === "disabled") {
    return { level: "bad", text: "⛔ Не отправлено — режим отправки выключен" };
  }
  if (st === "sent_debug" || mode === "redirect") {
    return { level: "warn", text: "🧪 Ушло на тестовый адрес (режим redirect) — клиенту НЕ отправлено" };
  }
  if (st === "sent" || (kind === "sent" && mode === "production")) {
    return { level: "ok", text: "✅ Сообщение отправлено клиенту" };
  }
  if (st === "sending") {
    return { level: "warn", text: "⏳ Письмо уже отправляется (защита от повтора) — проверьте ленту через минуту" };
  }
  if (kind === "error") {
    return { level: "bad", text: "❌ Ошибка отправки — проверьте ленту" };
  }
  if (st == null && kind == null) {
    return { level: "warn", text: "📨 Сервер принял письмо — итог отправки смотрите в ленте" };
  }
  return { level: "bad", text: `⚠️ Отправка не подтверждена (статус: ${st ?? kind}) — проверьте ленту` };
}

// «1.200 €», «1 200,50 €», «VB 950» → число евро; не разобрать → null
export function parseEur(v) {
  if (typeof v === "number") return Number.isFinite(v) ? v : null;
  if (v == null) return null;
  let s = String(v).replace(/[^\d.,]/g, "");
  if (!s) return null;
  // немецкий формат: точка — тысячи, запятая — дробь
  if (/,\d{1,2}$/.test(s)) s = s.replace(/\./g, "").replace(",", ".");
  else s = s.replace(/[.,](?=\d{3}(\D|$))/g, "").replace(",", ".");
  const n = parseFloat(s);
  return Number.isFinite(n) ? n : null;
}

// «Продано сегодня» — из того же /api/ma/sales, что и экран «Продажи»
// (одно число на всех экранах, день по Берлину). Кэш 2 мин.
let _soldToday = { at: 0, p: null, day: "" };
// после записи продажи — следующий показ «продано сегодня» берёт свежие данные
export function invalidateSoldToday() { _soldToday = { at: 0, p: null, day: "" }; }
// сегодняшняя дата по Берлину в формате YYYY-MM-DD (для полей <input type=date>)
export function berlinDateISO(d = new Date()) {
  return new Intl.DateTimeFormat("sv-SE", { timeZone: "Europe/Berlin" }).format(d);
}
export function soldToday(api) {
  const dayKey = berlinDateISO();
  if (_soldToday.p && _soldToday.day === dayKey && Date.now() - _soldToday.at < 120000) return _soldToday.p;
  const day = d => new Intl.DateTimeFormat("ru-RU", { timeZone: "Europe/Berlin", day: "2-digit", month: "2-digit", year: "numeric" }).format(d);
  const today = day(new Date());
  _soldToday.at = Date.now();
  _soldToday.day = dayKey;
  _soldToday.p = api("/api/ma/sales?period=week&group_by=day").then(r => {
    const sales = (r?.sales ?? []).filter(s => {
      if (!s.sold_at) return false;
      const iso = s.sold_at.length <= 10 ? `${s.sold_at}T12:00:00` : s.sold_at;
      const d = new Date(iso.endsWith("Z") || iso.includes("+") ? iso : iso + "Z");
      return !isNaN(d) && day(d) === today;
    });
    return { count: sales.length, eur: sales.reduce((a, s) => a + (Number(s.sold_price_eur) || 0), 0) };
  }).catch(e => { _soldToday.at = 0; throw e; });
  return _soldToday.p;
}

// Русское склонение по числу: plural(3, "товар", "товара", "товаров") → "товара"
export function plural(n, one, few, many) {
  const m10 = n % 10, m100 = n % 100;
  return m10 === 1 && m100 !== 11 ? one : m10 >= 2 && m10 <= 4 && (m100 < 10 || m100 >= 20) ? few : many;
}

// ---------- режим отправки ----------
// Сервер присылает send_mode вместе с Входящими и открытием треда. Пока режим не
// «production», письма покупателям НЕ уходят — оператор должен видеть это там,
// где отправляет, а не только в Настройках.
let _sendMode = null;
export function setSendMode(mode) { if (mode) _sendMode = mode; }
export function sendModeNote() {
  if (!_sendMode || _sendMode === "production") return null;
  const a = document.createElement("a");
  a.className = "mode-note";
  a.href = "#/settings";
  const b = document.createElement("b");
  b.textContent = "Письма НЕ уходят покупателям";
  const what = _sendMode === "redirect" ? "тестовый режим: всё идёт на тестовый адрес" : "отправка выключена";
  a.append(b, ` — ${what}. `);
  const go = document.createElement("span");
  go.textContent = "Настройки ›";
  a.appendChild(go);
  return a;
}


// Экран с несохранённым вводом (Настройки): fn() → текст вопроса или null.
// Роутер спрашивает перед уходом и сбрасывает guard при каждом переходе.
export const leaveGuard = { fn: null };
