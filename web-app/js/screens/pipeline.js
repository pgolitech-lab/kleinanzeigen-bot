// 📥 Входящие (редизайн v3, вид A «премиум-мессенджер»).
// Сверху полоса-итог (бывший «Обзор»): ждут / ждём / продано сегодня, плашка
// найденных продаж. Фильтры одним рядом: статус + аккаунт «Все ▾» (на Flex и
// 280 px два ряда съедали пол-экрана). Строки — threadRow: термометр торга,
// пометки (🔥, 📌, мошенник, похожий покупатель, запоздалое, из приложения),
// свайп «Жду / Продано», долгое нажатие — выбор нескольких.
// Опрос каждые 20 с, устаревшие ответы отбрасываются (см. paint).
import { api } from "../api.js";
import { el, setLoading, setError, soldToday, plural, setSendMode, sendModeNote } from "../utils.js";
import { confirmSheet, menuSheet } from "../components/sheet.js";
import { threadRow, dealOf, shortTime } from "../components/thread-row.js";
import { icon, toast } from "../components/kit.js";
import { openSoldSheet } from "../components/sold-sheet.js";
import { setTabBadge } from "../components/tabbar.js";

const state = { account: "", status: "all" };
const sel = { active: false, ids: new Set() };
let _cachedData = null;   // последний ответ /pipeline (перерисовка без запроса)
let _detected = { n: null, at: 0 };  // найденные продажи — не чаще раза в 5 мин
let _soldToday = null;  // {count, eur} — из /sales, если api не прислал summary

let _timer = null, _visHandler = null, _hashHandler = null;
const REFRESH_MS = 20000;

function teardown() {
  if (_timer) { clearInterval(_timer); _timer = null; }
  if (_visHandler) { document.removeEventListener("visibilitychange", _visHandler); _visHandler = null; }
  if (_hashHandler) { window.removeEventListener("hashchange", _hashHandler); _hashHandler = null; }
}

function matchFilter(t, kind) {
  if (state.account && String(t.account_id) !== String(state.account)) return false;
  if (kind === "pinned") return true;
  if (state.status === "ap") return !!t.is_autopilot;
  if (state.status === "red") return kind === "red";
  if (state.status === "green") return kind === "green";
  return true;
}

// Горячие и с готовым черновиком — выше в «Ждут ответа»
function hotFirst(list) {
  const score = t => (t.is_hot ? 2 : 0) + (t.pending_drafts_count > 0 ? 1 : 0);
  return [...list].sort((a, b) => score(b) - score(a));
}

function openThread(t) {
  location.hash = `#/thread/${encodeURIComponent(t.thread_id)}`;
}

// ---------- полоса-итог и плашки ----------

// Одна строка вместо трёх плиток: «ждут/жду» уже есть в чипах-фильтрах со счётчиками,
// здесь остаётся то, чего там нет — продано сегодня и найденные продажи.
function metaRow(data) {
  const s = data.summary ?? {};
  const row = el(`<div class="inb-meta"></div>`);
  const sold = s.sold_today_count != null ? { count: s.sold_today_count, eur: s.sold_today_eur } : _soldToday;
  if (sold) {
    const a = el(`<a class="im-pill" href="#/sales/today"><span>Продано сегодня</span> <b></b></a>`);
    const sum = sold.eur ? ` · ${Math.round(sold.eur).toLocaleString("de-DE")} €` : "";
    a.querySelector("b").textContent = `${sold.count}${sum}`;
    if (Number(sold.count) > 0) a.classList.add("good");
    row.appendChild(a);
  }
  if (_detected.n) {
    const a = el(`<a class="im-pill im-det" href="#/detected"><span>💰 Найдено продаж</span> <b></b> ›</a>`);
    a.querySelector("b").textContent = String(_detected.n);
    row.appendChild(a);
  }
  return row.children.length ? row : null;
}

// «Что сделать сейчас»: сколько ждут и кто дольше всех
function nextUp(data) {
  const waiting = [...(data.pinned ?? []).filter(t => t.last_event_kind === "in"), ...(data.red ?? [])];
  if (!waiting.length) return null;
  const oldest = waiting.reduce((a, b) => ((b.last_event_at || "") < (a.last_event_at || "") ? b : a));
  const b = el(`<button class="nextup" type="button"><span class="nu-t"></span><span class="nu-go">Открыть ›</span></button>`);
  const when = shortTime(oldest.last_event_at);
  b.querySelector(".nu-t").textContent = `${waiting.length} ${plural(waiting.length, "ждёт", "ждут", "ждут")} ответа · самое старое — ${oldest.buyer_display_name || "покупатель"}${when ? `, ${when}` : ""}`;
  b.addEventListener("click", () => openThread(oldest));
  return b;
}

// Сколько найденных продаж ждут проверки (null — ещё не знаем); для сегмента «Найденные»
export function detectedCount() {
  return _detected.n;
}
// Экран «Найденные» сообщает актуальное число (после загрузки, принятия, отклонения) —
// бейдж сегмента и плашка во «Входящих» не расходятся со списком.
const _detectedSubs = new Set();
export function setDetectedCount(n) {
  _detected = { n, at: Date.now() };
  _detectedSubs.forEach(cb => { try { cb(n); } catch (e) { console.warn("[pipeline] detected sub failed:", e); } });
}
export function onDetectedCount(cb) {
  _detectedSubs.add(cb);
  return () => _detectedSubs.delete(cb);
}

// Счётчик найденных продаж: из summary, иначе отдельный запрос (раз в 5 мин)
async function refreshDetected(data, mount) {
  if (data.summary?.detected_pending != null) { setDetectedCount(data.summary.detected_pending); return; }
  // без summary — не чаще раза в 30 мин: /detected-sales на сервере переводит цитаты через LLM
  if (Date.now() - _detected.at < 1800000) return;
  _detected.at = Date.now();
  try {
    const r = await api("/api/ma/detected-sales");
    const items = Array.isArray(r) ? r : (r?.items ?? r?.detections ?? []);
    _detected.n = items.length;
    if (mount.isConnected && _cachedData) renderWith(mount, _cachedData);
  } catch (e) {
    console.warn("[pipeline] detected-sales failed:", e);  // плашка просто не покажется
  }
}

// ---------- фильтры ----------

function toolbar(data, mount, counts) {
  const bar = el(`<div class="tbar"><div class="fchips im-chips"></div><div class="tbar-r"></div></div>`);
  const chips = bar.querySelector(".fchips");
  [["all", "Все", counts.all], ["red", "Ждут ответа", counts.red], ["green", "Жду клиента", counts.green], ["ap", "Авто", counts.ap]]
    .forEach(([k, label, n]) => {
      if (k === "ap" && !n && state.status !== "ap") return;
      const c = el(`<button class="fchip"><span></span><b></b></button>`);
      c.querySelector("span").textContent = label;
      c.querySelector("b").textContent = String(n);
      c.classList.toggle("on", state.status === k);
      c.setAttribute("aria-pressed", state.status === k ? "true" : "false");
      c.addEventListener("click", () => { state.status = k; renderWith(mount, data); });
      chips.appendChild(c);
    });
  // чипы — одна строка с прокруткой; выбранный чип после перерисовки остаётся на виду
  // (только scrollLeft самого ряда: scrollIntoView дёрнул бы и вертикальную прокрутку списка)
  requestAnimationFrame(() => {
    const on = chips.querySelector(".fchip.on");
    if (!on) return;
    const over = on.offsetLeft + on.offsetWidth + 24 - chips.clientWidth;
    chips.scrollLeft = over > 0 ? over : 0;
  });
  const right = bar.querySelector(".tbar-r");
  // аккаунт — кнопка-иконка со списком; точка на иконке = фильтр включён
  const accs = data.accounts ?? [];
  if (accs.length > 1) {
    const cur = accs.find(a => String(a.id) === String(state.account));
    const ac = el(`<button class="ibtn acc-btn"></button>`);
    ac.appendChild(icon("acct"));
    ac.setAttribute("aria-label", cur ? `Аккаунт: ${cur.name}` : "Аккаунт: все");
    ac.title = cur ? cur.name : "Все аккаунты";
    ac.classList.toggle("on", !!cur);
    ac.addEventListener("click", () => menuSheet([
      { label: (cur ? "" : "✓ ") + "Все аккаунты", onClick: () => { state.account = ""; renderWith(mount, data); } },
      ...accs.map(a => ({
        label: (cur && String(a.id) === String(cur.id) ? "✓ " : "") + a.name,
        onClick: () => { state.account = a.id; renderWith(mount, data); },
      })),
    ], "Аккаунт"));
    right.appendChild(ac);
  }
  const triBtn = el(`<a class="ibtn tri-btn" href="#/triage" aria-label="Разбор по одной карточке"></a>`);
  triBtn.appendChild(icon("cards"));
  right.appendChild(triBtn);
  const selBtn = el(`<button class="ibtn" aria-label="Выбрать несколько"></button>`);
  selBtn.appendChild(icon("sel"));
  selBtn.addEventListener("click", () => { sel.active = true; sel.ids.clear(); renderWith(mount, data); });
  right.appendChild(selBtn);
  return bar;
}

// ---------- выбор нескольких ----------

const BULK = [
  ["pin", "📌 Закрепить"], ["unpin", "Открепить"], ["read", "Прочитано"],
  ["unread", "Непрочитано"], ["wait", "✋ Жду клиента"], ["close", "Закрыть"],
];

function selBar(data, mount) {
  const bar = el(`<div class="selbar"><button class="ibtn x" aria-label="Отменить выбор"></button><b class="sel-n"></b><span class="sel-l">выбрано</span></div>`);
  bar.querySelector(".x").appendChild(icon("x"));
  bar.querySelector(".sel-n").textContent = String(sel.ids.size);
  bar.querySelector(".x").addEventListener("click", () => { sel.active = false; sel.ids.clear(); renderWith(mount, data); });
  return bar;
}

function bulkDock(data, mount) {
  const dock = el(`<div class="bulkdock"></div>`);
  // Кнопка, которая для выбранных ничего не изменит, выключена — иначе «Готово» без видимого результата
  const picked = [...(data.pinned ?? []), ...(data.red ?? []), ...(data.green ?? [])].filter(t => sel.ids.has(t.thread_id));
  const useless = {
    read: !picked.some(t => t.operator_unread),
    unread: picked.every(t => t.operator_unread),
    pin: picked.every(t => t.is_pinned),
    unpin: !picked.some(t => t.is_pinned),
    wait: !picked.some(t => t.last_event_kind === "in"),
  };
  // «Прочитано» снимает только синюю точку; из «Ждут ответа» переписку убирают ответ, «Жду клиента» или «Закрыть»
  if (picked.some(t => t.last_event_kind === "in")) {
    const hint = el(`<p class="bulk-hint small"></p>`);
    hint.textContent = "Убрать из «Ждут ответа»: «Жду клиента» или «Закрыть». «Прочитано» снимает только синюю точку.";
    dock.appendChild(hint);
  }
  BULK.forEach(([action, label]) => {
    const b = el(`<button class="btn btn-sm"></button>`);
    b.textContent = label;
    if (action === "close") b.classList.add("btn-danger");
    b.disabled = sel.ids.size === 0 || !!useless[action];
    b.addEventListener("click", async () => {
      const ids = [...sel.ids];
      if (!ids.length) return;
      if (action === "close" && !(await confirmSheet(`Закрыть ${ids.length} ${plural(ids.length, "переписку", "переписки", "переписок")}?\nОни уйдут из Входящих. Если покупатель напишет снова — переписка вернётся.`, "Закрыть"))) return;
      dock.querySelectorAll("button").forEach(x => { x.disabled = true; });
      let done = 0;
      try {
        if (action === "wait") {
          // массового «Жду» у api нет — по одному; считаем выполненные, чтобы при сбое сказать правду
          for (const id of ids) {
            await api(`/api/ma/threads/${encodeURIComponent(id)}/wait`, { method: "POST" });
            done++;
          }
        } else {
          await api("/api/ma/threads/bulk-action", { method: "POST", body: { thread_ids: ids, action } });
          done = ids.length;
        }
        toast(`Готово: ${label.replace(/^[^\p{L}]+/u, "")} · ${ids.length}`, { level: "ok" });
      } catch (e) {
        const part = action === "wait" ? ` Выполнено ${done} из ${ids.length}.` : " Ничего не изменено.";
        toast(`Ошибка: ${e.message ?? e}.${part}`, { level: "bad", ms: 7000 });
      }
      sel.active = false;
      sel.ids.clear();
      _cachedData = null;
      await paint(mount);
    });
    dock.appendChild(b);
  });
  return dock;
}

// ---------- отрисовка ----------

// Подсказку про жесты показываем, пока оператор не нажал «Понятно» (на этом устройстве)
const GESTURE_HINT_KEY = "ma.hint.gestures";
function gestureHintSeen() {
  try { return localStorage.getItem(GESTURE_HINT_KEY) === "1"; } catch (e) { return true; }
}
function markGestureHintSeen() {
  try { localStorage.setItem(GESTURE_HINT_KEY, "1"); } catch (e) { /* хранилище недоступно — подсказка уйдёт до перезахода */ }
}

function renderWith(mount, data) {
  const pinnedAll = data.pinned ?? [], redAll = data.red ?? [], greenAll = data.green ?? [];
  setTabBadge("inbox", redAll.length + pinnedAll.filter(t => t.last_event_kind === "in").length);
  const inAcc = t => !state.account || String(t.account_id) === String(state.account);
  const all = [...pinnedAll, ...redAll, ...greenAll].filter(inAcc);
  const counts = {
    all: all.length,
    red: [...pinnedAll.filter(t => t.last_event_kind === "in"), ...redAll].filter(inAcc).length,
    green: [...pinnedAll.filter(t => t.last_event_kind !== "in"), ...greenAll].filter(inAcc).length,
    ap: all.filter(t => t.is_autopilot).length,
  };

  const container = el(`<div class="inbox"></div>`);
  if (sel.active) {
    container.appendChild(selBar(data, mount));
  } else {
    const mn = sendModeNote();
    if (mn) container.appendChild(mn);
    const nu = nextUp(data);
    if (nu) container.appendChild(nu);
    const meta = metaRow(data);
    if (meta) container.appendChild(meta);
    container.appendChild(toolbar(data, mount, counts));
  }

  const rowOpts = t => ({
    selecting: sel.active,
    picked: sel.ids.has(t.thread_id),
    onOpen: sel.active ? () => {
      if (sel.ids.has(t.thread_id)) sel.ids.delete(t.thread_id); else sel.ids.add(t.thread_id);
      renderWith(mount, data);
    } : openThread,
    onLongPress: () => { sel.active = true; sel.ids = new Set([t.thread_id]); renderWith(mount, data); },
    onWait: async th => {
      if (th._waitBusy) return;   // второй тап, пока идёт первый запрос
      th._waitBusy = true;
      try {
        await api(`/api/ma/threads/${encodeURIComponent(th.thread_id)}/wait`, { method: "POST" });
        toast(`✋ Жду клиента: ${th.buyer_display_name || "покупатель"} — убрано из «Ждут ответа»`, { level: "ok" });
        _cachedData = null;
        paint(mount);
      } catch (e) {
        toast(`Ошибка: ${e.message ?? e}`, { level: "bad", ms: 5000 });
      } finally {
        th._waitBusy = false;
      }
    },
    onSold: th => {
      const d = dealOf(th);
      openSoldSheet({
        threadId: th.thread_id, msgId: th.msg_id, title: th.ad_title,
        price: d.ours ?? d.offer ?? d.price, prices: [d.price, d.ours, d.offer],
        onDone: () => { _cachedData = null; paint(mount); },
      });
    },
  });

  const list = el(`<div class="tlist"></div>`);
  const section = (title, items, cls) => {
    if (!items.length) return;
    const h = el(`<div class="lsec"><span></span><i></i></div>`);
    if (cls) h.classList.add(cls);
    h.querySelector("span").textContent = title;
    h.querySelector("i").textContent = String(items.length);
    list.appendChild(h);
    items.forEach(t => list.appendChild(threadRow(t, rowOpts(t))));
  };
  const pinned = pinnedAll.filter(t => matchFilter(t, "pinned") && (state.status === "all" ||
    (state.status === "red" ? t.last_event_kind === "in" : state.status === "green" ? t.last_event_kind !== "in" : !!t.is_autopilot)));
  const red = hotFirst(redAll.filter(t => matchFilter(t, "red")));
  const green = greenAll.filter(t => matchFilter(t, "green"));
  if (sel.active) {
    // «Выбрать все» — то, что сейчас в списке (с учётом фильтра); «Ждут ответа» — разом весь хвост без ответа
    const bar = container.querySelector(".selbar");
    const pick = (label, items) => {
      if (!items.length) return;
      const ids = items.map(t => t.thread_id);
      const allIn = ids.every(id => sel.ids.has(id));
      const b = el(`<button class="btn btn-sm sel-pick" type="button"></button>`);
      b.textContent = allIn ? `Снять: ${label}` : `${label} · ${ids.length}`;
      b.addEventListener("click", () => {
        ids.forEach(id => { if (allIn) sel.ids.delete(id); else sel.ids.add(id); });
        renderWith(mount, data);
      });
      bar.appendChild(b);
    };
    const waitingVisible = [...pinned.filter(t => t.last_event_kind === "in"), ...red];
    pick("Все", [...pinned, ...red, ...green]);
    if (waitingVisible.length && waitingVisible.length < pinned.length + red.length + green.length) pick("Ждут ответа", waitingVisible);
  }
  section("Закреплённые", pinned, "pin");
  section("Ждут ответа", red, "hot");
  section("Жду клиента", green);
  if (!list.children.length) {
    const empty = el(`<div class="empty"><p></p></div>`);
    empty.prepend(icon("check"));
    empty.querySelector("p").textContent = state.status === "all" && !state.account
      ? "Пусто — на все письма ответили." : "Нет переписок по этому фильтру.";
    if (state.status !== "all" || state.account) {
      // фильтр переживает уход на другую вкладку — даём сбросить его прямо отсюда
      const reset = el(`<button class="btn btn-sm" type="button">Сбросить фильтр ✕</button>`);
      reset.addEventListener("click", () => { state.status = "all"; state.account = ""; renderWith(mount, data); });
      empty.appendChild(reset);
    }
    list.appendChild(empty);
  }
  // Разовая подсказка про жесты: свайп и долгое нажатие иначе не найти
  if (!sel.active && red.length + green.length + pinned.length && !gestureHintSeen()) {
    const hint = el(`<div class="ghint"><span>«⋯» или свайп строки влево — «Жду клиента» и «Продано». Долгое нажатие — выбрать несколько.</span><button type="button">Понятно</button></div>`);
    hint.querySelector("button").addEventListener("click", () => { markGestureHintSeen(); hint.remove(); });
    container.appendChild(hint);
  }
  container.appendChild(list);
  if (sel.active) container.appendChild(bulkDock(data, mount));
  mount.replaceChildren(container);
}

let _paintSeq = 0;

async function paint(mount) {
  if (!_cachedData) {
    const seq = ++_paintSeq;
    let data;
    try {
      data = await api("/api/ma/pipeline");
    } catch (e) {
      if (mount.isConnected && seq === _paintSeq) setError(mount, e.message ?? String(e));
      return;
    }
    // Ушли с экрана, пока шёл запрос, или уже ушёл более свежий запрос
    // (таймер + ручное обновление) — устаревший ответ не рисуем и не кэшируем.
    if (!mount.isConnected || seq !== _paintSeq) return;
    _cachedData = data;
    setSendMode(data.summary?.send_mode);
    refreshDetected(data, mount);
    if (data.summary?.sold_today_count == null) {
      soldToday(api).then(v => {
        const changed = !_soldToday || _soldToday.count !== v.count;
        _soldToday = v;
        if (changed && mount.isConnected && _cachedData && !sel.active) renderWith(mount, _cachedData);
      }).catch(e => {
        console.warn("[pipeline] sold today:", e);
        _soldToday = { count: "—", eur: 0 };  // не показываем старое число как «сегодня»
      });
    }
  }
  renderWith(mount, _cachedData);
}

export async function render(mount, params) {
  teardown();
  sel.active = false;
  sel.ids.clear();
  _cachedData = null;
  if (params?.filter) state.status = params.filter;   // пришли с плитки «Обзора»
  setLoading(mount, "Загружаю входящие…");
  await paint(mount);
  // Пока грузились, оператор ушёл на другой экран — таймеры не заводим
  if (!mount.isConnected) return;

  const refresh = async () => {
    if (!mount.isConnected) { teardown(); return; }
    // не дёргаем список, пока оператор выбирает карточки
    if (document.visibilityState === "visible" && !sel.active) {
      _cachedData = null;
      await paint(mount);
    }
  };
  _timer = setInterval(refresh, REFRESH_MS);
  _visHandler = refresh;
  document.addEventListener("visibilitychange", _visHandler);
  // Ушли с экрана — стоп. На Fold список живёт в левой панели и при открытии
  // треда остаётся в DOM: тогда опрос продолжается.
  _hashHandler = () => {
    if (!mount.isConnected) teardown();
  };
  window.addEventListener("hashchange", _hashHandler);
}
